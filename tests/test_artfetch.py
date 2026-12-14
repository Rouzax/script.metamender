"""Candidates for one art slot fetched outside a scan (service/artfetch):
both sites asked at once, each outcome classified, a slow or cancelled site
given up on without a circuit breaker."""
from __future__ import annotations

import threading
import time
from typing import Any
from unittest.mock import patch

import pytest

from resources.lib.constants import FANART_API_KEY
from resources.lib.data.media_types import MOVIE, SEASON, SET, TVSHOW
from resources.lib.engine.art import Poster
from resources.lib.engine.artsources import fanart_request
from resources.lib.engine.ids import known_ids
from resources.lib.engine.scan import image_languages, item_kodi_ids
from resources.lib.service import artfetch
from resources.lib.service.artfetch import (
    SITE_DOWN,
    SITE_KEY,
    SITE_NO_KEY,
    SITE_NONE,
    SITE_OK,
    PickIds,
    can_ask,
    fetch_candidates,
    pick_ids,
)
from resources.lib.utils import ApiKeyError, FanartAuthError, TransientProviderError

_TMDB = "resources.lib.service.artfetch.tmdb"
_FANART = "resources.lib.engine.artsources.fanart"
_LANGS = ("nl", "en")

_TMDB_POSTER = Poster("https://image.tmdb.org/t/p/original/a.jpg", "tmdb", "nl", (6.0, 20))
_SHOW_POSTER = Poster("https://image.tmdb.org/t/p/original/show.jpg", "tmdb", "nl", (5.0, 9))
_FANART_POSTER = Poster("https://assets.fanart.tv/fanart/movies/1/movieposter/b.jpg", "fanart", "nl", (3,))


def _never() -> bool:
    return False


def _fetch(media_type: Any, ids: PickIds, field: str = "poster", **kwargs: Any) -> Any:
    args: dict[str, Any] = {
        "image_languages": _LANGS, "tmdb_language": "nl-NL", "api_key": "k",
        "fanart_client_key": "", "should_stop": _never,
    }
    args.update(kwargs)
    return fetch_candidates(media_type, ids, field, **args)


_MOVIE_IDS = PickIds(tmdb="603", imdb="tt0133093", tvdb=None, season=None)
# The fakes block for a minute and the deadlines are a minute long, so a fetch
# that waited would take a minute; 10 seconds leaves room for a busy machine
# starting the worker threads without letting a real wait pass.
_WELL_BEFORE_THE_WAIT = 10


def _raise(exc: Exception) -> Any:
    def fn(*_args: Any, **_kwargs: Any) -> Any:
        raise exc
    return fn


@pytest.mark.parametrize("tmdb_effect, tmdb_status", [
    ({"posters": [_TMDB_POSTER]}, SITE_OK),
    (None, SITE_NONE),
    (TransientProviderError("boom"), SITE_DOWN),
    (ApiKeyError("tmdb"), SITE_KEY),
])
@pytest.mark.parametrize("fanart_effect, fanart_status", [
    ({"poster": [_FANART_POSTER]}, SITE_OK),
    (None, SITE_NONE),
    (TransientProviderError("boom"), SITE_DOWN),
    (FanartAuthError(), SITE_DOWN),
])
def test_classifies_each_outcome(
    tmdb_effect: Any, tmdb_status: str, fanart_effect: Any, fanart_status: str,
) -> None:
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        if isinstance(tmdb_effect, Exception):
            tmdb.fetch_movie.side_effect = tmdb_effect
        else:
            tmdb.fetch_movie.return_value = tmdb_effect
        if isinstance(fanart_effect, Exception):
            fanart.fetch_movie_art.side_effect = fanart_effect
        else:
            fanart.fetch_movie_art.return_value = fanart_effect
        result = _fetch(MOVIE, _MOVIE_IDS)
    assert result.tmdb.status == tmdb_status
    assert result.fanart.status == fanart_status
    assert result.cancelled is False
    if tmdb_status == SITE_OK:
        assert result.tmdb.record == tmdb_effect
    if fanart_status == SITE_OK:
        assert result.fanart.record == fanart_effect


def test_site_without_images_for_the_field_is_none() -> None:
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        tmdb.fetch_movie.return_value = {"posters": [], "backdrops": [_TMDB_POSTER]}
        fanart.fetch_movie_art.return_value = {"poster": [], "fanart": [_FANART_POSTER]}
        result = _fetch(MOVIE, _MOVIE_IDS)
    assert (result.tmdb.status, result.fanart.status) == (SITE_NONE, SITE_NONE)


def test_unexpected_error_is_down() -> None:
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        tmdb.fetch_movie.side_effect = ValueError("bad")
        fanart.fetch_movie_art.return_value = {"poster": [_FANART_POSTER]}
        result = _fetch(MOVIE, _MOVIE_IDS)
    assert result.tmdb.status == SITE_DOWN
    assert result.fanart.status == SITE_OK


def test_tmdb_request_carries_the_scans_languages() -> None:
    languages = image_languages("nl-NL", "de-DE")
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        tmdb.fetch_movie.return_value = {"posters": [_TMDB_POSTER]}
        fanart.fetch_movie_art.return_value = None
        _fetch(MOVIE, _MOVIE_IDS, image_languages=languages)
    tmdb.fetch_movie.assert_called_once()
    _args, kwargs = tmdb.fetch_movie.call_args
    assert _args[:3] == ("603", "k", "nl-NL")
    assert kwargs["image_languages"] == languages


def test_slow_site_is_down_other_listed() -> None:
    release = threading.Event()
    entered = {"tmdb": threading.Event(), "fanart": threading.Event()}

    def fast(*_args: Any, **_kwargs: Any) -> Any:
        entered["tmdb"].set()
        return {"posters": [_TMDB_POSTER]}

    def slow(*_args: Any, **_kwargs: Any) -> Any:
        entered["fanart"].set()
        release.wait(timeout=60)
        return {"poster": [_FANART_POSTER]}

    # The patches stay until every fake has been entered and released, so
    # no worker thread can reach a real fetcher.
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        tmdb.fetch_movie.side_effect = fast
        fanart.fetch_movie_art.side_effect = slow
        try:
            started = time.monotonic()
            result = _fetch(MOVIE, _MOVIE_IDS, deadline=0.2)
            elapsed = time.monotonic() - started
        finally:
            release.set()
            assert all(event.wait(_WELL_BEFORE_THE_WAIT) for event in entered.values())
    assert result.tmdb.status == SITE_OK
    assert result.fanart.status == SITE_DOWN
    assert result.cancelled is False
    assert elapsed < _WELL_BEFORE_THE_WAIT


def test_cancel_ends_the_wait() -> None:
    release = threading.Event()
    entered = [threading.Event(), threading.Event()]
    calls = []

    def blocking(index: int) -> Any:
        def fake(*_args: Any, **_kwargs: Any) -> Any:
            entered[index].set()
            release.wait(timeout=60)
            return None
        return fake

    def should_stop() -> bool:
        calls.append(1)
        return len(calls) >= 2

    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        tmdb.fetch_movie.side_effect = blocking(0)
        fanart.fetch_movie_art.side_effect = blocking(1)
        try:
            started = time.monotonic()
            result = _fetch(MOVIE, _MOVIE_IDS, should_stop=should_stop, deadline=60)
            elapsed = time.monotonic() - started
        finally:
            release.set()
            assert all(event.wait(_WELL_BEFORE_THE_WAIT) for event in entered)
    assert result.cancelled is True
    assert (result.tmdb.status, result.fanart.status) == (SITE_DOWN, SITE_DOWN)
    assert elapsed < _WELL_BEFORE_THE_WAIT


def test_unreadable_record_is_down_at_once() -> None:
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart, \
            patch("resources.lib.service.artfetch.log") as log:
        tmdb.fetch_movie.return_value = ["not", "a", "record"]
        fanart.fetch_movie_art.return_value = "not an answer"
        started = time.monotonic()
        result = _fetch(MOVIE, _MOVIE_IDS, deadline=60)
        elapsed = time.monotonic() - started
    assert (result.tmdb.status, result.fanart.status) == (SITE_DOWN, SITE_DOWN)
    assert elapsed < _WELL_BEFORE_THE_WAIT
    assert [call.kwargs.get("event") for call in log.exception.call_args_list] == [
        "artpick.fetch_error", "artpick.fetch_error"]


def test_season_without_a_number_asks_neither_site() -> None:
    ids = PickIds(tmdb="1399", imdb=None, tvdb="81189", season=None)
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        result = _fetch(SEASON, ids)
    tmdb.fetch_tvshow.assert_not_called()
    fanart.fetch_show_art.assert_not_called()
    assert result.tmdb == (SITE_NONE, None)
    assert result.fanart == (SITE_NONE, None)


def test_no_breaker() -> None:
    with patch("resources.lib.engine.breaker.CircuitBreaker") as breaker, \
            patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        tmdb.fetch_movie.return_value = {"posters": [_TMDB_POSTER]}
        fanart.fetch_movie_art.return_value = {"poster": [_FANART_POSTER]}
        _fetch(MOVIE, _MOVIE_IDS)
    breaker.assert_not_called()
    assert not hasattr(artfetch, "CircuitBreaker")


def test_imdb_only_movie() -> None:
    ids = PickIds(tmdb=None, imdb="tt0133093", tvdb=None, season=None)
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        fanart.fetch_movie_art.return_value = {"poster": [_FANART_POSTER]}
        result = _fetch(MOVIE, ids)
    tmdb.fetch_movie.assert_not_called()
    assert result.tmdb.status == SITE_NONE
    assert fanart.fetch_movie_art.call_args[0][:2] == (None, "tt0133093")
    assert result.fanart.status == SITE_OK


def test_season_without_tvdb() -> None:
    copy = Poster("https://image.tmdb.org/t/p/w500/show.jpg", "tmdb", "nl", (4.0, 3))
    ids = PickIds(tmdb="1399", imdb=None, tvdb=None, season=2)
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        tmdb.fetch_tvshow.return_value = {"posters": [_SHOW_POSTER]}
        tmdb.fetch_season_posters.return_value = [_TMDB_POSTER, copy]
        result = _fetch(SEASON, ids)
    fanart.fetch_show_art.assert_not_called()
    assert result.fanart.status == SITE_NONE
    assert tmdb.fetch_tvshow.call_args[1]["image_languages"] == _LANGS
    assert tmdb.fetch_season_posters.call_args[0] == ("1399", 2, "k", _LANGS)
    assert result.tmdb.status == SITE_OK
    assert result.tmdb.record == {"posters": [_TMDB_POSTER]}


def test_season_keeps_fanarts_whole_answer() -> None:
    answer = {"show": {"poster": []}, "seasons": {2: [_FANART_POSTER]}}
    ids = PickIds(tmdb=None, imdb=None, tvdb="81189", season=2)
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        fanart.fetch_show_art.return_value = answer
        result = _fetch(SEASON, ids)
    tmdb.fetch_tvshow.assert_not_called()
    assert fanart.fetch_show_art.call_args[0][0] == "81189"
    assert result.fanart == (SITE_OK, answer)
    assert result.tmdb.status == SITE_NONE


def test_set_asks_by_collection_id() -> None:
    ids = PickIds(tmdb="2344", imdb=None, tvdb=None, season=None)
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        tmdb.fetch_collection.return_value = {"posters": [_TMDB_POSTER]}
        fanart.fetch_movie_art.return_value = {"poster": [_FANART_POSTER]}
        result = _fetch(SET, ids)
    assert tmdb.fetch_collection.call_args[0] == ("2344", "k", _LANGS)
    assert fanart.fetch_movie_art.call_args[0][:2] == ("2344", None)
    assert (result.tmdb.status, result.fanart.status) == (SITE_OK, SITE_OK)


def test_tvshow_keyart_reads_fanarts_textless_posters() -> None:
    ids = PickIds(tmdb="1399", imdb=None, tvdb="81189", season=None)
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        tmdb.fetch_tvshow.return_value = {"posters": [_TMDB_POSTER]}
        fanart.fetch_show_art.return_value = {"show": {"poster": [_FANART_POSTER]}, "seasons": {}}
        result = _fetch(TVSHOW, ids, field="keyart")
    assert (result.tmdb.status, result.fanart.status) == (SITE_OK, SITE_OK)


def test_fanart_only_field_skips_tmdb() -> None:
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        fanart.fetch_movie_art.return_value = {"banner": [_FANART_POSTER]}
        result = _fetch(MOVIE, _MOVIE_IDS, field="banner")
    tmdb.fetch_movie.assert_not_called()
    assert result.tmdb == (SITE_NONE, None)
    assert result.fanart.status == SITE_OK


def test_no_tmdb_key_skips_tmdb() -> None:
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        fanart.fetch_movie_art.return_value = {"poster": [_FANART_POSTER]}
        result = _fetch(MOVIE, _MOVIE_IDS, api_key="")
    tmdb.fetch_movie.assert_not_called()
    assert result.tmdb == (SITE_NO_KEY, None)
    assert result.fanart.status == SITE_OK


def test_no_tmdb_key_builds_no_tmdb_request() -> None:
    with patch.object(artfetch, "_tmdb_fetch") as build, patch(_FANART):
        result = _fetch(MOVIE, _MOVIE_IDS, api_key="")
    build.assert_not_called()
    assert result.tmdb == (SITE_NO_KEY, None)


def test_no_tmdb_key_is_not_reported_for_a_fanart_only_field() -> None:
    with patch(_TMDB), patch(_FANART) as fanart:
        fanart.fetch_movie_art.return_value = {"banner": [_FANART_POSTER]}
        result = _fetch(MOVIE, _MOVIE_IDS, field="banner", api_key="")
    assert result.tmdb == (SITE_NONE, None)


def test_pick_ids_fills_missing_ids_from_the_tracker() -> None:
    item = {"uniqueid": {"tmdb": "603"}}
    tracked = {"tmdb_id": "999", "imdb_id": "tt0133093", "tvdb_id": None}
    assert pick_ids(MOVIE, item, tracked) == PickIds("603", "tt0133093", None, None)
    assert pick_ids(TVSHOW, {"uniqueid": {"tvdb": "81189"}}, None) == PickIds(
        None, None, "81189", None)


def test_pick_ids_takes_a_shows_untyped_id_as_tvdb() -> None:
    item = {"uniqueid": {"tmdb": "1399", "unknown": "121361"}}
    assert pick_ids(TVSHOW, item, None).tvdb == "121361"
    assert pick_ids(TVSHOW, item, {"tvdb_id": "81189"}).tvdb == "81189"
    typed = {"uniqueid": {"tvdb": "81189", "unknown": "121361"}}
    assert pick_ids(TVSHOW, typed, None).tvdb == "81189"
    assert pick_ids(MOVIE, item, None).tvdb is None


def test_pick_ids_season_and_set() -> None:
    season = {"show_tmdb_id": "1399", "show_tvdb_id": None, "season": 2}
    assert pick_ids(SEASON, season, None) == PickIds("1399", None, None, 2)
    assert pick_ids(SEASON, season, {"tvdb_id": "81189"}) == PickIds("1399", None, "81189", 2)
    assert pick_ids(SET, {"collection_id": "2344"}, None) == PickIds("2344", None, None, None)
    assert pick_ids(SET, {"collection_id": None}, None) == PickIds(None, None, None, None)
    assert pick_ids(SET, {"collection_id": None}, {"tmdb_id": 2344}) == PickIds(
        "2344", None, None, None)


@pytest.mark.parametrize("media_type, item, row", [
    (MOVIE, {"uniqueid": {"tmdb": "603", "unknown": "x"}}, {"imdb_id": "tt0133093"}),
    (TVSHOW, {"uniqueid": {"tmdb": "1399"}}, {"tvdb_id": "81189", "imdb_id": "tt0944947"}),
    (SEASON, {"show_tmdb_id": "1399", "show_tvdb_id": "81189", "season": 1}, None),
    (SET, {"collection_id": "2344"}, {"tmdb_id": "9"}),
])
def test_pick_ids_are_the_ids_the_scan_starts_from(media_type, item, row) -> None:
    expected = known_ids(item_kodi_ids(item, media_type), row or {})
    assert pick_ids(media_type, item, row)[:3] == expected


@pytest.mark.parametrize("media_type, ids, key", [
    ("set", ("2344", None, None), ("collection", "2344")),
    ("movie", (None, "tt0133093", None), ("movie", "tt0133093")),
    ("movie", ("603", "tt0133093", None), ("movie", "603")),
    ("tvshow", ("1399", None, "81189"), ("tv", "81189")),
    ("season", ("1399", None, "81189"), ("tv", "81189")),
    ("set", (None, None, None), None),
    ("movie", (None, None, None), None),
    ("tvshow", ("1399", "tt0944947", None), None),
    ("episode", ("1", None, "81189"), None),
])
def test_fanart_request_is_shared_with_the_scan(media_type, ids, key) -> None:
    """The picker asks fanart.tv the way the scan does
    (artsources._fanart_images), through one helper."""
    with patch(_FANART) as fanart:
        request = fanart_request(media_type, *ids, client_key="c")
        if key is None:
            assert request is None
            return
        assert request is not None and request[0] == key
        request[1]()
    called = fanart.method_calls[0]
    tmdb_id, imdb_id, tvdb_id = ids
    if key[0] == "tv":
        assert called == ("fetch_show_art", (tvdb_id, FANART_API_KEY, "c"), {})
    elif key[0] == "collection":
        assert called == ("fetch_movie_art", (tmdb_id, None, FANART_API_KEY, "c"), {})
    else:
        assert called == ("fetch_movie_art", (tmdb_id, imdb_id, FANART_API_KEY, "c"), {})


@pytest.mark.parametrize("media_type, ids, field, expected", [
    (MOVIE, PickIds(None, "tt0133093", None, None), "poster", True),
    (MOVIE, PickIds("603", None, None, None), "banner", True),
    (MOVIE, PickIds(None, None, None, None), "poster", False),
    (TVSHOW, PickIds("1399", None, None, None), "poster", True),
    (TVSHOW, PickIds("1399", None, None, None), "banner", False),
    (SEASON, PickIds("1399", None, None, None), "poster", False),
    (SEASON, PickIds("1399", None, None, 2), "poster", True),
    (SET, PickIds(None, None, None, None), "poster", False),
])
def test_can_ask_when_a_site_has_an_id(media_type, ids, field, expected) -> None:
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart:
        assert can_ask(media_type, ids, field) is expected
    assert not tmdb.mock_calls and not fanart.mock_calls


def test_fetch_error_is_logged() -> None:
    with patch(_TMDB) as tmdb, patch(_FANART) as fanart, \
            patch("resources.lib.service.artfetch.log") as log:
        tmdb.fetch_movie.side_effect = ValueError("bad")
        fanart.fetch_movie_art.return_value = None
        _fetch(MOVIE, _MOVIE_IDS)
    assert any(
        call.kwargs.get("event") == "artpick.fetch_error"
        for call in log.exception.call_args_list
    )
