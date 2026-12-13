"""The art decisions the scan and the Choose image picker share
(engine/artpick): the pick must be the scan's own on the same inputs."""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from resources.lib.data.media_types import MOVIE
from resources.lib.engine.art import (
    GATE_CHANGED,
    GATE_LOCAL,
    POSTER_SWITCH_MARGIN,
    Poster,
)
from resources.lib.engine.artpick import (
    GATE_PROTECTED,
    SlotInputs,
    choose_art,
    english_allowed,
    protected_refused,
    season_tie_break_for,
    slot_verdict,
    tile_url,
    written_fp_for,
)
from resources.lib.engine.artsources import resolve_art
from resources.lib.engine.breaker import CircuitBreaker
from resources.lib.engine.chain import TRANSIENT
from resources.lib.engine.fetch import _Primary
from resources.lib.engine.ids import _Ids
from resources.lib.engine.protect import fingerprint
from resources.lib.engine.scanctx import _Pacer, _ScanCtx
from resources.lib.engine.text import _TextSources

TMDB_EN = "https://image.tmdb.org/t/p/original/en.jpg"
TMDB_NL = "https://image.tmdb.org/t/p/original/nl.jpg"
TMDB_BLANK = "https://image.tmdb.org/t/p/original/blank.jpg"
TMDB_BACKDROP = "https://image.tmdb.org/t/p/original/backdrop.jpg"
FANART_NL = "https://assets.fanart.tv/fanart/movies/1/movieposter/nl.jpg"
FANART_BLANK = "https://assets.fanart.tv/fanart/movies/1/movieposter/blank.jpg"
FANART_BG = "https://assets.fanart.tv/fanart/movies/1/moviebackground/bg.jpg"


def _tmdb(url: str, lang: str | None, avg: float = 7.0, votes: int = 20) -> Poster:
    return Poster(url, "tmdb", lang, (avg, votes))


def _fanart(url: str, lang: str | None, likes: int = 3) -> Poster:
    return Poster(url, "fanart", lang, (likes,))


TMDB_RECORD = {
    "posters": [_tmdb(TMDB_EN, "en", avg=8.0), _tmdb(TMDB_NL, "nl"), _tmdb(TMDB_BLANK, None)],
    "backdrops": [_tmdb(TMDB_BACKDROP, None), _tmdb(TMDB_EN, "en")],
    "logos": [],
}
FANART_ANSWER = {
    "poster": [_fanart(FANART_NL, "nl", likes=5), _fanart(FANART_BLANK, None, likes=7)],
    "fanart": [_fanart(FANART_BG, None, likes=2)],
}


def _ctx(art_source: str, fanart_answer: dict[str, Any]) -> _ScanCtx:
    return _ScanCtx(
        media_type=MOVIE, tracker=MagicMock(), breaker=CircuitBreaker(), pacer=_Pacer(0.0),
        tmdb_api_key="k", enabled_fields=frozenset({"poster"}), show_id_map={},
        show_tvdb_map={}, checked_shows=frozenset(), season_cache={}, tvdb_cache={},
        logged_once=set(), counts={}, schedule=(7,), rating_pref=0, text_order=0,
        fallback_order=0, imdb_ready=True, art_source=art_source,
        # The answer is cached, so resolve_art reads it without a request.
        fanart_cache={("movie", "603"): fanart_answer},
    )


def _resolve(field: str, art_source: str, folder: str, fallback: str, english: bool,
             record: dict[str, Any], fanart_answer: dict[str, Any]) -> Any:
    ctx = _ctx(art_source, fanart_answer)
    primary = _Primary(record, "603", None, None, False)
    ids = _Ids("603", None, None, False)
    item: dict[str, Any] = {"title": "The Matrix"}
    sources = _TextSources(ctx, item, "tmdb:603", primary, ids, fallback)
    outcome, _provider = resolve_art(
        ctx, sources, primary, ids, "tmdb:603", field, folder, fallback, "", english,
    )
    return outcome.value


@pytest.mark.parametrize("field,art_source,folder,fallback,english", [
    ("poster", "tmdb", "nl-NL", "en-US", False),
    ("poster", "fanart", "nl-NL", "", False),
    ("poster", "tmdb", "de-DE", "", True),
    ("poster", "tmdb", "de-DE", "", False),
    ("fanart", "tmdb", "nl-NL", "", False),
    ("fanart", "fanart", "de-DE", "", True),
    ("keyart", "tmdb", "nl-NL", "", False),
    ("keyart", "fanart", "nl-NL", "", True),
])
def test_choose_art_matches_resolve_art(field, art_source, folder, fallback, english):
    slot = SlotInputs(field, art_source, folder, fallback, "", english)
    pick = choose_art(slot, TMDB_RECORD, lambda: FANART_ANSWER.get(
        "poster" if field == "keyart" else field, []))

    expected = _resolve(field, art_source, folder, fallback, english, TMDB_RECORD, FANART_ANSWER)
    assert (pick.url if pick else None) == expected


@pytest.mark.parametrize("english,expected", [(True, TMDB_EN), (False, None)])
def test_choose_art_matches_resolve_art_english_last_resort(english, expected):
    # No textless image and none in the folder language: only the English
    # last resort has a candidate.
    record = {"posters": [_tmdb(TMDB_EN, "en")]}
    slot = SlotInputs("poster", "tmdb", "de-DE", "", "", english)

    pick = choose_art(slot, record, list)

    assert (pick.url if pick else None) == expected
    assert _resolve("poster", "tmdb", "de-DE", "", english, record, {}) == expected


def test_choose_art_transient_tmdb():
    fanart = MagicMock(return_value=[])

    slot = SlotInputs("poster", "tmdb", "en-US", "", "", False)

    assert choose_art(slot, TRANSIENT, fanart) is TRANSIENT
    fanart.assert_not_called()


def test_current_kept_by_switch_margin():
    better = "https://image.tmdb.org/t/p/original/better.jpg"
    held = "https://image.tmdb.org/t/p/original/held.jpg"
    # With equal vote counts the prior shrinks the gap in averages to two
    # thirds of it, inside the margin.
    gap = POSTER_SWITCH_MARGIN["tmdb"]
    record = {"posters": [_tmdb(better, "en", avg=7.0 + gap), _tmdb(held, "en", avg=7.0)]}
    slot = SlotInputs("poster", "tmdb", "en-US", "", held, False)

    pick = choose_art(slot, record, list)

    assert pick.url == held
    assert choose_art(slot._replace(current=""), record, list).url == better


def _season_url(name: str, seconds: int) -> str:
    return "https://assets.fanart.tv/fanart/tv/1/seasonposter/{}-{:08x}abcde.jpg".format(
        name, seconds)


def test_season_tie_break_for_prefers_batch_with_other_seasons():
    # fanart.tv's uniqid holds the upload second: a poster uploaded with
    # another library season's poster belongs to the same batch.
    base = 0x60000000
    with_season_2 = _season_url("a", base)
    alone = _season_url("b", base + 30 * 86400)
    answer = {"show": {}, "seasons": {
        1: [_fanart(alone, "en"), _fanart(with_season_2, "en")],
        2: [_fanart(_season_url("c", base + 100), "en")],
    }}
    tie_break = season_tie_break_for(answer, 1, [1, 2])
    slot = SlotInputs("poster", "fanart", "en-US", "", "", False, tie_break)

    pick = choose_art(slot, {"posters": []}, lambda: answer["seasons"][1])

    assert pick.url == with_season_2
    assert season_tie_break_for(None, 1, [1, 2])(_fanart(alone, "en")) == 0


def test_slot_verdict():
    web = TMDB_EN
    other = TMDB_NL
    assert slot_verdict("poster", "smb://nas/poster.jpg", None, None, False, False) == GATE_LOCAL
    assert slot_verdict("poster", web, fingerprint(other), None, False, False) == GATE_CHANGED
    assert slot_verdict("poster", web, None, None, False, True) == GATE_PROTECTED
    assert slot_verdict("poster", "", None, None, False, True) is None
    assert slot_verdict("poster", web, fingerprint(other), fingerprint(web), False, True) is None
    # A local file that no longer exists counts as empty, also when protected.
    assert slot_verdict("poster", "smb://nas/poster.jpg", None, None, True, True) is None


def test_protected_refused():
    assert protected_refused(TMDB_EN, None, False)
    assert not protected_refused(TMDB_EN, fingerprint(TMDB_EN), False)
    assert not protected_refused(TMDB_EN, None, True)


def test_written_fp_for_prefers_field_keep():
    assert written_fp_for({"written_fp": "a"}, {"written_value": "b"}) == "a"
    assert written_fp_for({}, {"written_value": "b"}) == "b"
    assert written_fp_for({}, {}) is None


def test_english_not_allowed_after_unlock_of_a_pick():
    fs = {"source": "fanart:user", "written_value": fingerprint(FANART_NL)}

    assert not english_allowed("poster", {"poster": FANART_NL}, fs, {}, set())


@pytest.mark.parametrize("field,url,expected", [
    ("poster", "https://image.tmdb.org/t/p/original/a.jpg",
     "https://image.tmdb.org/t/p/w342/a.jpg"),
    ("keyart", "https://image.tmdb.org/t/p/original/a.jpg",
     "https://image.tmdb.org/t/p/w342/a.jpg"),
    ("fanart", "https://image.tmdb.org/t/p/original/a.jpg",
     "https://image.tmdb.org/t/p/w300/a.jpg"),
    ("clearlogo", "https://image.tmdb.org/t/p/original/a.png",
     "https://image.tmdb.org/t/p/w185/a.png"),
    ("clearlogo", "https://assets.fanart.tv/fanart/movies/1/hdmovielogo/b.png",
     "https://assets.fanart.tv/preview/movies/1/hdmovielogo/b.png"),
    ("poster", "https://image.tmdb.org/t/p/w500/a.jpg",
     "https://image.tmdb.org/t/p/w500/a.jpg"),
    ("banner", "https://example.com/fanart/c.jpg", "https://example.com/fanart/c.jpg"),
])
def test_tile_url(field, url, expected):
    assert tile_url(Poster(url, "tmdb", None, (0, 0)), field) == expected
