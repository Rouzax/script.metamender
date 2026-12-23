"""Tests for the per-show context (engine/showkeys.py)."""
from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import MagicMock, patch

import pytest

from resources.lib.data.tracker import TrackerDB
from resources.lib.engine import showkeys
from resources.lib.engine.showkeys import (
    ShowContext,
    context_for,
    load_show_contexts,
    show_contexts,
    show_key,
    tmdb_by_show,
    tvdb_by_show,
)
from resources.lib.utils import KodiQueryError

TODAY = "2026-12-13"
ALL_IDS = {"tmdb": "1", "tvdb": "2", "imdb": "tt3", "tvmaze": "4"}


def test_key_order():
    uid = dict(ALL_IDS)
    assert show_key(uid, {}, "T", "") == "tmdb:1"
    del uid["tmdb"]
    assert show_key(uid, {}, "T", "") == "tvdb:2"
    del uid["tvdb"]
    assert show_key(uid, {}, "T", "") == "imdb:tt3"
    del uid["imdb"]
    assert show_key(uid, {}, "T", "") == "tvmaze:4"


def test_themoviedb_counts_as_tmdb():
    assert show_key({"themoviedb": "5"}, {}, "T", "") == "tmdb:5"


@pytest.mark.parametrize("junk", ["", "0", "None", None])
def test_non_ids_are_ignored(junk):
    assert show_key({"tmdb": junk, "tvdb": "2"}, {}, "T", "") == "tvdb:2"


def test_unknown_uniqueid_is_ignored_but_recorded_tvdb_counts():
    assert show_key({"unknown": "9"}, {}, "T", "") == "T"
    assert show_key({"unknown": "9"}, {"tvdb": "9"}, "T", "") == "tvdb:9"


def test_kodi_wins_and_recorded_fills_a_missing_type():
    assert show_key({"tmdb": "1"}, {"tmdb": "9"}, "T", "") == "tmdb:1"
    assert show_key({"tvmaze": "4"}, {"tvdb": "2"}, "T", "") == "tvdb:2"


def test_no_ids_falls_back_to_title_and_year():
    assert show_key({}, {}, "DuckTales", "2017-08-12") == "DuckTales (2017)"
    assert show_key({}, {}, "DuckTales", "") == "DuckTales"


def _show(uniqueid, title="Show", premiered=""):
    return {"uniqueid": uniqueid, "title": title, "premiered": premiered}


def test_show_contexts_carry_the_ids_the_key_used():
    contexts = show_contexts(
        {1: _show({"tmdb": "1"}, "A", "2020-01-01")},
        {1: {"identity": "tmdb:1", "last_seen": "", "tmdb": "9", "tvdb": "2"}},
        TODAY,
    )
    assert contexts == {1: ShowContext("tmdb:1", "1", "2")}


def test_show_contexts_unknown_uniqueid_gives_no_tvdb():
    contexts = show_contexts({1: _show({"unknown": "9"})}, {}, TODAY)
    assert contexts[1].tvdb == ""


def test_show_contexts_maps_every_show():
    contexts = show_contexts({1: _show({"tmdb": "1"}), 2: _show({})}, {}, TODAY)
    assert set(contexts) == {1, 2}


def test_stale_recorded_row_lends_nothing():
    show = _show({"tvdb": "2"}, "New", "2020-05-05")
    year_ago = (date.fromisoformat(TODAY) - timedelta(days=365)).isoformat()
    stale = {"identity": "tmdb:7", "tmdb": "7", "last_seen": year_ago}
    assert show_contexts({1: show}, {1: stale}, TODAY)[1] == ShowContext("tvdb:2", "", "2")
    seen_today = dict(stale, last_seen=TODAY)
    assert show_contexts({1: show}, {1: seen_today}, TODAY)[1].show_key == "tmdb:7"
    same_identity = dict(stale, identity="New (2020)")
    assert show_contexts({1: show}, {1: same_identity}, TODAY)[1].show_key == "tmdb:7"


def test_row_sharing_an_id_with_kodi_lends_its_ids():
    """The first scan writes an IMDb id to Kodi, which changes the identity
    the show computes; the next day its row still lends the TMDB id."""
    show = _show({"tvdb": "2", "imdb": "tt3"}, "Show", "2020-05-05")
    row = {"identity": "Show (2020)", "last_seen": "2026-12-12",
           "tmdb": "1", "tvdb": "2", "imdb": "tt3"}
    assert show_contexts({1: show}, {1: row}, TODAY)[1] == ShowContext("tmdb:1", "1", "2")


def test_row_with_a_contradicting_id_lends_nothing():
    """One id agrees but another names a different show."""
    show = _show({"tvdb": "2", "imdb": "tt9"}, "Show", "2020-05-05")
    row = {"identity": "Show (2020)", "last_seen": "2026-12-12",
           "tmdb": "1", "tvdb": "2", "imdb": "tt3"}
    assert show_contexts({1: show}, {1: row}, TODAY)[1] == ShowContext("tvdb:2", "", "2")


def test_last_seen_compares_by_date_part():
    show = _show({"tvdb": "2"}, "New", "2020-05-05")
    entry = {"identity": "x", "tmdb": "7", "last_seen": TODAY + "T10:00:00"}
    assert show_contexts({1: show}, {1: entry}, TODAY)[1].tmdb == "7"


@pytest.fixture
def tracker(tmp_path):
    db = TrackerDB(str(tmp_path / "t.db"))
    yield db
    db.close()


def test_load_all_makes_one_listing(tracker):
    with patch.object(showkeys.kodi, "get_show_ids",
                      return_value={1: _show({"tmdb": "1"})}) as listing:
        contexts = load_show_contexts(tracker)
    listing.assert_called_once_with()
    assert contexts[1].show_key == "tmdb:1"


def test_load_given_shows_asks_once_per_distinct_id(tracker):
    with patch.object(showkeys.kodi, "get_show_ids",
                      side_effect=lambda i: {i: _show({"tmdb": str(i)})}) as listing:
        contexts = load_show_contexts(tracker, [3, 3, 5])
    assert [c.args for c in listing.call_args_list] == [(3,), (5,)]
    assert set(contexts) == {3, 5}


def test_load_uses_recorded_ids_from_the_tracker(tracker):
    tracker.upsert_item("tvshow", "Show", title="Show", kodi_id=1, tvdb_id="2")
    with patch.object(showkeys.kodi, "get_show_ids", return_value={1: _show({})}):
        contexts = load_show_contexts(tracker)
    assert contexts[1] == ShowContext("tvdb:2", "", "2")


def test_load_propagates_a_kodi_failure(tracker):
    with patch.object(showkeys.kodi, "get_show_ids", side_effect=KodiQueryError("x")), \
            pytest.raises(KodiQueryError):
        load_show_contexts(tracker)


def test_by_show_maps_leave_out_missing_ids():
    contexts = {1: ShowContext("tmdb:1", "1", ""), 2: ShowContext("tvdb:2", "", "2")}
    assert tmdb_by_show(contexts) == {1: "1"}
    assert tvdb_by_show(contexts) == {2: "2"}


def test_context_for_held_show_makes_no_call():
    held = ShowContext("tmdb:1", "1", "")
    with patch.object(showkeys.kodi, "get_show_ids") as listing:
        assert context_for(MagicMock(), {1: held}, 1) is held
    listing.assert_not_called()


def test_context_for_loads_once_and_keeps_the_result(tracker):
    contexts: dict[int, ShowContext] = {}
    with patch.object(showkeys.kodi, "get_show_ids",
                      return_value={7: _show({"tmdb": "7"})}) as listing:
        first = context_for(tracker, contexts, 7)
        second = context_for(tracker, contexts, 7)
    assert first == second == ShowContext("tmdb:7", "7", "")
    assert 7 in contexts
    listing.assert_called_once_with(7)


def test_context_for_a_show_kodi_does_not_list(tracker):
    with patch.object(showkeys.kodi, "get_show_ids", return_value={}):
        assert context_for(tracker, {}, 9) is None
