"""Scan tests for episode keys under the show's id and a show's age from its
newest episode. Shared builders live in test_scan."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict  # noqa: F401 (used in type comments)
from unittest.mock import patch

import pytest

from resources.lib.data.identity import compute_identity
from resources.lib.data.media_types import EPISODE, MOVIE, SEASON, TVSHOW
from resources.lib.engine.scan import (
    Resolved,
    run_scan,
)
from tests.conftest import set_kodi_shows
# The autouse fixtures that keep the secondary providers off the network
# and list Kodi's shows apply here only when imported into this module.
from tests.test_scan import (  # noqa: F401
    _listed_shows,
    _mock_secondary_providers,
)
from tests.test_scan import (
    _fp,
    _kids_excluded,
    _libs,
    _make_episode_item,
    _make_movie_item,
    _make_settings,
    _make_tracker,
    _make_tvshow_item,
    _scan_log,
    _tmdb_movie_response,
    _tmdb_tvshow_response,
    _today_minus,
    _today_plus,
)


def _show_ep(episodeid, tvshowid, showtitle, file, season=1, episode=1):
    item = _make_episode_item(showtitle=showtitle, season=season, episode=episode)
    item.update(episodeid=episodeid, tvshowid=tvshowid,
                file="smb://server/shows/" + file)
    return item


def _old_row(tracker, identity, item, kodi_id=None):
    """An episode row as an older version left it: plot locked, sampled
    once, with its file and Kodi id."""
    tracker.upsert_item("episode", identity,
                        kodi_id=item["episodeid"] if kodi_id is None else kodi_id,
                        source_path=item["file"])
    tracker.set_locked("episode", identity, "plot", True)
    tracker.record_field_fetch("episode", identity, "plot", next_retry="2099-01-01")
    tracker.commit()


def _episode_rows(tracker):
    return sorted(r[0] for r in tracker._conn.execute(
        "SELECT identity FROM items WHERE media_type = 'episode'"))


def _scan_listed(tracker, listed, fields=frozenset({"plot"}), libraries=None, **kwargs):
    """A full episode pass over Kodi's listing ``listed``."""
    with patch("resources.lib.data.kodi.get_all_items", return_value=listed), \
            patch("resources.lib.providers.tmdb.fetch_season", return_value=[]), \
            patch("resources.lib.data.kodi.update_item", return_value=True):
        return run_scan(EPISODE, tracker, libraries or _libs(frozenset(fields)), "k",
                        _make_settings(), **kwargs)


def _scan_items(tracker, items, fields=frozenset({"plot"}), **kwargs):
    with patch("resources.lib.providers.tmdb.fetch_season", return_value=[]), \
            patch("resources.lib.data.kodi.update_item", return_value=True):
        return run_scan(EPISODE, tracker, _libs(frozenset(fields)), "k",
                        _make_settings(), items=items, **kwargs)


class TestEpisodeShowKey:
    def test_same_title_shows_get_their_own_rows(self, tmp_path, kodi_stubs, kodi_shows):
        set_kodi_shows({1: "10", 2: "20"}, title="DuckTales")
        listed = [_show_ep(11, 1, "DuckTales", "a.mkv"), _show_ep(21, 2, "DuckTales", "b.mkv")]
        tracker = _make_tracker(tmp_path)
        with patch("resources.lib.engine.scan.lookup_item") as lookup:
            _scan_listed(tracker, listed)
        rows = _episode_rows(tracker)
        tracker.close()

        assert rows == ["tmdb:10/S01E01", "tmdb:20/S01E01"]
        lookup.assert_not_called()

    def test_old_rows_convert_on_the_first_full_scan(self, tmp_path, kodi_stubs, kodi_shows):
        set_kodi_shows({1: "10", 2: "20", 3: "30"})
        a = _show_ep(11, 1, "DuckTales", "a.mkv")
        b = _show_ep(21, 2, "DuckTales", "b.mkv")
        f1 = _show_ep(31, 3, "Show", "f1.mkv", episode=2)
        f2 = _show_ep(32, 3, "Show", "f2.mkv", episode=2)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "DuckTales S01E01", a)
        _old_row(tracker, "DuckTales S01E01|" + b["file"], b)
        _old_row(tracker, "Show S01E02", f1)
        _old_row(tracker, "Show S01E02|" + f2["file"], f2)

        stats = _scan_listed(tracker, [a, b, f1, f2])
        rows = _episode_rows(tracker)
        kept = {r: (tracker.locked_fields("episode", r),
                    tracker.get_field_status("episode", r, "plot")["fetch_count"])
                for r in rows}
        tracker.close()

        assert rows == ["tmdb:10/S01E01", "tmdb:20/S01E01",
                        "tmdb:30/S01E02", "tmdb:30/S01E02|" + f2["file"]]
        assert all(v == ({"plot"}, 1) for v in kept.values())
        assert stats["errors"] == 0

    def test_update_now_keeps_a_duplicate_row_a_duplicate(self, tmp_path, kodi_stubs, kodi_shows):
        """Update now sees one entry, so it cannot tell the old "|<file>" row
        was only a same-title collision."""
        set_kodi_shows({1: "10", 2: "20"})
        b = _show_ep(21, 2, "DuckTales", "b.mkv")
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "DuckTales S01E01|" + b["file"], b)

        _scan_items(tracker, [b], reset=True)
        rows = _episode_rows(tracker)
        tracker.close()

        assert rows == ["tmdb:20/S01E01|" + b["file"]]

    def test_one_show_in_two_libraries_keeps_both_rows(self, tmp_path, kodi_stubs, kodi_shows):
        set_kodi_shows({1: "71446", 2: "71446"})
        en = _show_ep(15, 1, "Money Heist", "en.mkv", episode=5)
        es = _show_ep(25, 2, "La casa de papel", "es.mkv", episode=5)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "Money Heist S01E05", en)
        _old_row(tracker, "La casa de papel S01E05", es)

        _scan_listed(tracker, [en, es])
        rows = _episode_rows(tracker)
        locks = [tracker.locked_fields("episode", r) for r in rows]
        tracker.close()

        assert rows == ["tmdb:71446/S01E05", "tmdb:71446/S01E05|" + es["file"]]
        assert locks == [{"plot"}, {"plot"}]

    def test_holder_in_another_kodi_show_is_not_a_readd(self, tmp_path, kodi_stubs, kodi_shows):
        from resources.lib.data.kodi import ITEM_FOUND

        set_kodi_shows({1: "71446", 2: "71446"})
        en = _show_ep(11, 1, "Money Heist", "en6.mkv", episode=6)
        es = _show_ep(26, 2, "La casa de papel", "es6.mkv", episode=6)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "tmdb:71446/S01E06", en)

        with patch("resources.lib.engine.scan.lookup_item",
                   return_value=(ITEM_FOUND, dict(en))) as lookup:
            _scan_items(tracker, [es])
        plain = tracker.get_item("episode", "tmdb:71446/S01E06")
        locks = tracker.locked_fields("episode", "tmdb:71446/S01E06")
        rows = _episode_rows(tracker)
        tracker.close()

        assert kodi_shows.calls == [2, 1]
        lookup.assert_called_once_with(EPISODE, 11)
        assert rows == ["tmdb:71446/S01E06", "tmdb:71446/S01E06|" + es["file"]]
        assert plain["kodi_id"] == 11 and locks == {"plot"}

    def test_holder_whose_show_cannot_be_read_leaves_the_item_unchecked(
        self, tmp_path, kodi_stubs, kodi_shows
    ):
        from resources.lib.data.kodi import ITEM_FOUND
        from resources.lib.utils import KodiQueryError

        set_kodi_shows({1: "71446", 2: "71446"})
        en = _show_ep(11, 1, "Money Heist", "en6.mkv", episode=6)
        es = _show_ep(26, 2, "La casa de papel", "es6.mkv", episode=6)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "tmdb:71446/S01E06", en)

        def shows(tvshowid=None):
            if tvshowid == 1:
                raise KodiQueryError("rpc")
            return kodi_shows(tvshowid)

        with patch("resources.lib.engine.scan.lookup_item",
                   return_value=(ITEM_FOUND, dict(en))), \
                patch("resources.lib.data.kodi.get_show_ids", side_effect=shows):
            stats = _scan_items(tracker, [es])
        rows = _episode_rows(tracker)
        tracker.close()

        assert stats["transient"] == 1 and stats["processed"] == 0
        assert rows == ["tmdb:71446/S01E06"]

    def test_episode_of_an_unlisted_show_is_skipped(self, tmp_path, kodi_stubs, kodi_shows):
        set_kodi_shows({1: "10"})
        stray = _show_ep(99, 9, "Gone Show", "gone.mkv")
        tracker = _make_tracker(tmp_path)
        with _scan_log() as log:
            stats = _scan_listed(tracker, [stray])
        rows = _episode_rows(tracker)
        tracker.close()

        assert rows == [] and stats["skipped"] == 1 and stats["processed"] == 0
        assert "scan.episode_no_show" in [c.kwargs.get("event")
                                          for c in log.debug.call_args_list]

    def test_replaced_file_follows_its_old_row(self, tmp_path, kodi_stubs, kodi_shows):
        set_kodi_shows({10: "1"})
        new = _show_ep(9, 10, "Show", "f2.mkv", episode=2)
        old = _show_ep(5, 10, "Show", "f.mkv", episode=2)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "Show S01E02", old)

        _scan_listed(tracker, [new])
        row = tracker.get_item("episode", "tmdb:1/S01E02")
        locks = tracker.locked_fields("episode", "tmdb:1/S01E02")
        rows = _episode_rows(tracker)
        tracker.close()

        assert rows == ["tmdb:1/S01E02"]
        assert row["kodi_id"] == 9 and row["source_path"] == new["file"]
        assert locks == {"plot"}

    def test_keep_on_a_replaced_file_survives_the_next_scan(
        self, tmp_path, kodi_stubs, kodi_shows
    ):
        from resources.lib.service.details import KEPT, keep_field

        set_kodi_shows({10: "1"})
        new = _show_ep(9, 10, "Show", "f2.mkv", episode=2)
        old = _show_ep(5, 10, "Show", "f.mkv", episode=2)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "Show S01E02", old)
        tracker.keep_original("episode", "Show S01E02", "title", "Episode 2")
        tracker.set_written_fp("episode", "Show S01E02", "title", _fp("MetaMender's title"))
        tracker.commit()
        assert keep_field(tracker, EPISODE, "tmdb:1/S01E02", "title") == KEPT

        with patch("resources.lib.data.kodi.get_all_items", return_value=[new]), \
                patch("resources.lib.providers.tmdb.fetch_season", return_value=[
                    {"episode_number": 2, "name": "MetaMender's title"}]), \
                patch("resources.lib.data.kodi.update_item", return_value=True) as write:
            run_scan(EPISODE, tracker, _libs(frozenset({"title", "plot"})), "k",
                     _make_settings())
        locks = tracker.locked_fields("episode", "tmdb:1/S01E02")
        rows = _episode_rows(tracker)
        tracker.close()

        assert rows == ["tmdb:1/S01E02"]
        assert locks == {"plot", "title"}
        assert not [c for c in write.call_args_list if "title" in c.kwargs]

    @pytest.mark.parametrize("full", [True, False])
    def test_file_changed_under_the_same_kodi_id_keeps_its_row(
        self, full, tmp_path, kodi_stubs
    ):
        """Kodi kept the entry's id while its file changed: the old row is
        this entry's, so it moves without a Kodi call and is no re-add."""
        from resources.lib.engine.scan import _EpisodeKeys, _resolve_identity
        from resources.lib.engine.showkeys import ShowContext

        contexts = {10: ShowContext("tmdb:1", "1", "")}
        new = dict(_show_ep(5, 10, "Show", "f2.mkv", episode=2), show_key="tmdb:1")
        old = _show_ep(5, 10, "Show", "f.mkv", episode=2)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "Show S01E02", old)
        keys = _EpisodeKeys(frozenset({5}), frozenset()) if full else None

        with patch("resources.lib.engine.scan.lookup_item") as lookup:
            resolved = _resolve_identity(tracker, EPISODE, new, 5, contexts, {},
                                         episode_keys=keys)
        rows = _episode_rows(tracker)
        locks = tracker.locked_fields("episode", "tmdb:1/S01E02")
        count = tracker.get_field_status("episode", "tmdb:1/S01E02", "plot")["fetch_count"]
        tracker.close()

        lookup.assert_not_called()
        assert rows == ["tmdb:1/S01E02"]
        assert (locks, count) == ({"plot"}, 1)
        assert resolved == Resolved("tmdb:1/S01E02")

    def test_replaced_file_resolves_as_a_readd(self, tmp_path, kodi_stubs):
        from resources.lib.engine.scan import _EpisodeKeys, _resolve_identity
        from resources.lib.engine.showkeys import ShowContext

        contexts = {10: ShowContext("tmdb:1", "1", "")}
        new = dict(_show_ep(9, 10, "Show", "f2.mkv", episode=2), show_key="tmdb:1")
        old = _show_ep(5, 10, "Show", "f.mkv", episode=2)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "Show S01E02", old)

        with patch("resources.lib.engine.scan.lookup_item") as lookup:
            resolved = _resolve_identity(
                tracker, EPISODE, new, 9, contexts, {},
                episode_keys=_EpisodeKeys(frozenset({9}), frozenset()))
        tracker.close()

        lookup.assert_not_called()
        assert (resolved.identity, resolved.readded_from) == ("tmdb:1/S01E02", 5)

    def test_replaced_file_left_alone_while_its_old_entry_is_listed(self, tmp_path, kodi_stubs):
        from resources.lib.engine.scan import _EpisodeKeys, _resolve_identity
        from resources.lib.engine.showkeys import ShowContext

        contexts = {10: ShowContext("tmdb:1", "1", "")}
        new = dict(_show_ep(9, 10, "Show", "f2.mkv", episode=2), show_key="tmdb:1")
        old = _show_ep(5, 10, "Show", "f.mkv", episode=2)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "Show S01E02", old)

        resolved = _resolve_identity(
            tracker, EPISODE, new, 9, contexts, {},
            episode_keys=_EpisodeKeys(frozenset({5, 9}), frozenset()))
        rows = _episode_rows(tracker)
        tracker.close()

        assert rows == ["Show S01E02"]
        assert resolved.readded_from is None

    @pytest.mark.parametrize("answer,expected", [("gone", "tmdb:1/S01E02"),
                                                 ("failed", "Show S01E02")])
    def test_replaced_file_on_a_targeted_scan_asks_kodi(
        self, answer, expected, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.scan import _resolve_identity
        from resources.lib.engine.showkeys import ShowContext

        contexts = {10: ShowContext("tmdb:1", "1", "")}
        new = dict(_show_ep(9, 10, "Show", "f2.mkv", episode=2), show_key="tmdb:1")
        old = _show_ep(5, 10, "Show", "f.mkv", episode=2)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "Show S01E02", old)

        with patch("resources.lib.engine.scan.lookup_item",
                   return_value=(answer, None)) as lookup:
            resolved = _resolve_identity(tracker, EPISODE, new, 9, contexts, {})
        rows = _episode_rows(tracker)
        tracker.close()

        lookup.assert_called_once_with(EPISODE, 5)
        assert rows == [expected]
        assert resolved.unchecked is (answer == "failed")
        if answer == "gone":
            assert resolved.readded_from == 5

    def test_excluded_old_row_moves_and_survives_pruning(self, tmp_path, kodi_stubs, kodi_shows):
        set_kodi_shows({10: "55555"})
        episode = _make_episode_item(showtitle="DuckTales")
        episode["file"] = "smb://server/kids/ducktales/S01E01.mkv"
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "DuckTales S01E01", episode)
        tracker.update_last_seen("episode", "DuckTales S01E01", "2020-01-01")
        tracker.commit()

        _scan_listed(tracker, [episode], libraries=_kids_excluded())
        tracker.commit()
        tracker.prune_orphans("episode", (date.today() - timedelta(days=30)).isoformat())
        row = tracker.get_item("episode", "tmdb:55555/S01E01")
        locks = tracker.locked_fields("episode", "tmdb:55555/S01E01")
        rows = _episode_rows(tracker)
        tracker.close()

        assert rows == ["tmdb:55555/S01E01"]
        assert row["last_seen"] == date.today().isoformat()
        assert locks == {"plot"}

    def test_update_now_uses_the_full_scans_identity(self, tmp_path, kodi_stubs, kodi_shows):
        set_kodi_shows({1: "10", 2: "20"}, title="DuckTales")
        listed = [_show_ep(11, 1, "DuckTales", "a.mkv"), _show_ep(21, 2, "DuckTales", "b.mkv")]
        (tmp_path / "full").mkdir()
        (tmp_path / "one").mkdir()
        full = _make_tracker(tmp_path / "full")
        _scan_listed(full, [dict(i) for i in listed])
        one = _make_tracker(tmp_path / "one")
        _scan_items(one, [dict(listed[1])], reset=True)
        full_rows, one_rows = _episode_rows(full), _episode_rows(one)
        full.close()
        one.close()

        assert one_rows == ["tmdb:20/S01E01"] and set(one_rows) <= set(full_rows)

    def test_converted_rows_need_no_candidate_search(self, tmp_path, kodi_stubs, kodi_shows):
        from resources.lib.data.tracker import TrackerDB

        set_kodi_shows({1: "10", 2: "20", 3: "30"})
        a = _show_ep(11, 1, "DuckTales", "a.mkv")
        b = _show_ep(21, 2, "DuckTales", "b.mkv")
        f1 = _show_ep(31, 3, "Show", "f1.mkv", episode=2)
        f2 = _show_ep(32, 3, "Show", "f2.mkv", episode=2)
        tracker = _make_tracker(tmp_path)
        _old_row(tracker, "DuckTales S01E01", a)
        _old_row(tracker, "Show S01E02", f1)
        _old_row(tracker, "Show S01E02|" + f2["file"], f2)
        listed = [a, b, f1, f2]
        _scan_listed(tracker, [dict(i) for i in listed])
        before = _episode_rows(tracker)
        tracker.start_new_cycle()

        with patch.object(TrackerDB, "_episode_key_candidates",
                          autospec=True, side_effect=TrackerDB._episode_key_candidates) as spy:
            _scan_listed(tracker, [dict(i) for i in listed])
        after = _episode_rows(tracker)
        tracker.close()

        assert spy.call_count == 0
        assert after == before

    @pytest.mark.parametrize("media_type", [EPISODE, SEASON])
    def test_failed_show_listing_fails_the_pass(self, media_type, tmp_path, kodi_stubs):
        from resources.lib.utils import KodiQueryError

        tracker = _make_tracker(tmp_path)
        with patch("resources.lib.data.kodi.get_show_ids",
                   side_effect=KodiQueryError("rpc")), \
                patch("resources.lib.data.kodi.get_all_items",
                      return_value=[_make_episode_item()]) as listing, \
                patch("resources.lib.data.kodi.get_seasons_for_scan") as seasons, \
                pytest.raises(KodiQueryError):
            run_scan(media_type, tracker, _libs(frozenset({"plot", "poster"})), "k",
                     _make_settings())
        rows = tracker._conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        tracker.close()

        assert rows == 0
        listing.assert_not_called()
        seasons.assert_not_called()

    def test_kodis_show_id_wins_over_the_recorded_one(self, tmp_path, kodi_stubs, kodi_shows):
        set_kodi_shows({1: "10"})
        episode = _show_ep(11, 1, "Show", "a.mkv")
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("tvshow", "tmdb:10", kodi_id=1, tmdb_id="99")
        tracker.update_last_seen("tvshow", "tmdb:10", date.today().isoformat())
        tracker.commit()

        with patch("resources.lib.data.kodi.get_all_items", return_value=[episode]), \
                patch("resources.lib.data.kodi.update_item", return_value=True), \
                patch("resources.lib.providers.tmdb.fetch_season",
                      return_value=[]) as fetch:
            run_scan(EPISODE, tracker, _libs(frozenset({"plot"})), "k", _make_settings())
        with patch("resources.lib.data.kodi.get_seasons_for_scan",
                   return_value=[]) as seasons:
            run_scan(SEASON, tracker, _libs(frozenset({"poster"})), "k", _make_settings())
        rows = _episode_rows(tracker)
        tracker.close()

        assert rows == ["tmdb:10/S01E01"]
        assert fetch.call_args.args[0] == "10"
        assert seasons.call_args.args == ({1: "10"},)

    def test_full_pass_lists_the_shows_once(self, tmp_path, kodi_stubs, kodi_shows):
        set_kodi_shows({1: "10", 2: "20"})
        listed = [_show_ep(11, 1, "A", "a.mkv"), _show_ep(12, 1, "A", "a2.mkv", episode=2),
                  _show_ep(21, 2, "B", "b.mkv")]
        tracker = _make_tracker(tmp_path)
        _scan_listed(tracker, listed)
        tracker.close()

        assert kodi_shows.calls == [None]

    def test_update_now_reads_only_its_show(self, tmp_path, kodi_stubs, kodi_shows):
        set_kodi_shows({1: "10", 2: "20"})
        tracker = _make_tracker(tmp_path)
        _scan_items(tracker, [_show_ep(21, 2, "B", "b.mkv")], reset=True)
        tracker.close()

        assert kodi_shows.calls == [2]


class TestShowAgeDate:
    @staticmethod
    def _shows(*ids):
        items = []
        for tvshowid in ids:
            item = _make_tvshow_item(tmdb_id=str(tvshowid * 100))
            item["tvshowid"] = tvshowid
            items.append(item)
        return items

    @staticmethod
    def _scan(tracker, libraries=None, **kwargs):
        with patch("resources.lib.providers.tmdb.fetch_tvshow",
                   return_value=_tmdb_tvshow_response()), \
                patch("resources.lib.data.kodi.update_item", return_value=True):
            return run_scan(TVSHOW, tracker, libraries or _libs(frozenset({"plot"})), "k",
                            _make_settings(), **kwargs)

    def test_shows_carry_their_newest_episode_date(self, tmp_path, kodi_stubs):
        shows = self._shows(1, 2)
        tracker = _make_tracker(tmp_path)
        with patch("resources.lib.data.kodi.get_all_items", return_value=shows), \
                patch("resources.lib.data.kodi.newest_episode_dates",
                      return_value={1: "2026-11-01"}) as dates:
            self._scan(tracker)
        tracker.close()

        dates.assert_called_once_with(None)
        assert shows[0]["age_date"] == "2026-11-01"
        assert "age_date" not in shows[1]

    def test_update_now_reads_its_own_shows_dates(self, tmp_path, kodi_stubs):
        shows = self._shows(10)
        tracker = _make_tracker(tmp_path)
        with patch("resources.lib.data.kodi.newest_episode_dates",
                   return_value={10: "2026-11-01"}) as dates:
            self._scan(tracker, items=shows, reset=True)
        tracker.close()

        dates.assert_called_once_with(10)
        assert shows[0]["age_date"] == "2026-11-01"

    def test_failed_dates_fall_back_to_the_first_air_date(self, tmp_path, kodi_stubs):
        from resources.lib.utils import KodiQueryError

        shows = self._shows(1, 2)
        tracker = _make_tracker(tmp_path)
        with patch("resources.lib.data.kodi.get_all_items", return_value=shows), \
                patch("resources.lib.data.kodi.newest_episode_dates",
                      side_effect=KodiQueryError("rpc")) as dates, \
                _scan_log() as log:
            stats = self._scan(tracker)
        tracker.close()

        dates.assert_called_once_with(None)
        warnings = [c.kwargs.get("event") for c in log.warning.call_args_list]
        assert warnings.count("scan.decorate_failed") == 1
        assert stats["processed"] == 2
        assert not any("age_date" in s for s in shows)

    def test_no_dates_without_a_show_field(self, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        with patch("resources.lib.data.kodi.get_all_items", return_value=self._shows(1, 2)), \
                patch("resources.lib.data.kodi.newest_episode_dates") as dates:
            self._scan(tracker, libraries=_libs(frozenset({"thumb"})))
        tracker.close()

        dates.assert_not_called()

    def test_no_dates_when_every_show_is_done_this_cycle(self, tmp_path, kodi_stubs):
        shows = self._shows(1, 2)
        tracker = _make_tracker(tmp_path)
        for show in shows:
            identity = compute_identity(show, TVSHOW)
            tracker.upsert_item("tvshow", identity, kodi_id=show["tvshowid"])
            tracker.mark_cycle_processed("tvshow", identity)
        tracker.commit()
        with patch("resources.lib.data.kodi.get_all_items", return_value=shows), \
                patch("resources.lib.data.kodi.newest_episode_dates") as dates:
            stats = self._scan(tracker)
        tracker.close()

        dates.assert_not_called()
        assert stats["processed"] == 0


class TestShowAge:
    """A show's age counts from its newest episode, and a show still airing
    keeps being sampled every last schedule step until it settles."""

    def test_age_date_counts_from_the_newest_episode(self):
        from resources.lib.engine.maturity import FETCH_NOW, FINAL, decide_field
        from resources.lib.engine.scan import content_age_days

        show = {"premiered": "2010-01-01", "age_date": "2026-12-01"}
        age = content_age_days(show, TVSHOW, "2026-12-13")
        assert age == 12
        assert decide_field(age, 1, "2026-12-01", "2026-12-13", 365) == FETCH_NOW
        del show["age_date"]
        age = content_age_days(show, TVSHOW, "2026-12-13")
        assert decide_field(age, 1, "2026-12-01", "2026-12-13", 365) == FINAL

    def test_age_date_must_be_a_full_date(self):
        from resources.lib.engine.scan import age_date

        assert age_date({"premiered": "2010-01-01", "age_date": "2026"}, TVSHOW) == "2010-01-01"
        assert age_date({"premiered": "2010-01-01", "age_date": ""}, TVSHOW) == "2010-01-01"
        assert age_date({"premiered": "2010-01-01"}, TVSHOW) == "2010-01-01"
        assert age_date({}, TVSHOW) == ""

    def test_future_age_date_is_young(self):
        from resources.lib.engine.maturity import compute_next_due
        from resources.lib.engine.scan import age_date, content_age_days

        show = {"premiered": "2010-01-01", "age_date": "2027-02-01"}
        assert content_age_days(show, TVSHOW, "2026-12-13") == -50
        assert compute_next_due(
            4, (7, 30, 90), age_date(show, TVSHOW), 365, "2026-12-13",
            jitter=0, repeat_last=True,
        ) == "2027-03-13"

    @staticmethod
    def _seed(tracker, item, media_type, count, next_retry):
        identity = compute_identity(item, media_type)
        kodi_id = item["tvshowid"] if media_type is TVSHOW else item["movieid"]
        tracker.upsert_item(media_type.name, identity, kodi_id=kodi_id,
                            tmdb_id=item["uniqueid"]["tmdb"])
        for _ in range(count):
            tracker.record_field_fetch(
                media_type.name, identity, "plot", next_retry=next_retry,
                settings_fp=_fp("plot", media_type),
            )
        tracker.commit()
        return identity

    def _scan_show(self, tracker, item, newest):
        with patch("resources.lib.providers.tmdb.fetch_tvshow",
                   return_value=_tmdb_tvshow_response()) as fetch, \
                patch("resources.lib.data.kodi.newest_episode_dates", return_value=newest), \
                patch("resources.lib.data.kodi.update_item", return_value=True), \
                patch("resources.lib.engine.maturity.random.randint", return_value=0):
            run_scan(TVSHOW, tracker, _libs(frozenset({"plot"})), "k", _make_settings(),
                     items=[item])
        return fetch

    def test_running_show_age_date_samples_an_undated_field(self, tmp_path, kodi_stubs):
        item = _make_tvshow_item()
        item["premiered"] = "2010-01-01"
        tracker = _make_tracker(tmp_path)
        identity = self._seed(tracker, item, TVSHOW, 4, None)
        fetch = self._scan_show(tracker, item, {10: _today_minus(12)})
        row = tracker.get_field_status("tvshow", identity, "plot")
        tracker.close()

        assert fetch.called
        assert row["fetch_count"] == 5
        assert row["next_retry"] == _today_plus(90)

    def test_running_show_rule_needs_an_age_date(self, tmp_path, kodi_stubs):
        item = _make_tvshow_item()
        item["premiered"] = "2010-01-01"
        tracker = _make_tracker(tmp_path)
        identity = self._seed(tracker, item, TVSHOW, 4, None)
        fetch = self._scan_show(tracker, item, {})
        row = tracker.get_field_status("tvshow", identity, "plot")
        tracker.close()

        assert not fetch.called
        assert row["fetch_count"] == 4
        assert row["next_retry"] is None

    def test_young_show_past_its_schedule_repeats_the_last_step(self, tmp_path, kodi_stubs):
        item = _make_tvshow_item()
        item["premiered"] = _today_minus(30)
        tracker = _make_tracker(tmp_path)
        identity = self._seed(tracker, item, TVSHOW, 3, "2020-01-01")
        self._scan_show(tracker, item, {})
        row = tracker.get_field_status("tvshow", identity, "plot")
        tracker.close()

        assert row["fetch_count"] == 4
        assert row["next_retry"] == _today_plus(90)

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_young_movie_past_its_schedule_waits_for_the_settle_date(
        self, mock_fetch, _mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response()
        item = _make_movie_item()
        item["premiered"] = _today_minus(30)
        tracker = _make_tracker(tmp_path)
        identity = self._seed(tracker, item, MOVIE, 3, "2020-01-01")
        with patch("resources.lib.engine.maturity.random.randint", return_value=0):
            run_scan(MOVIE, tracker, _libs(frozenset({"plot"})), "k", _make_settings(),
                     items=[item])
        row = tracker.get_field_status("movie", identity, "plot")
        tracker.close()

        assert row["fetch_count"] == 4
        assert row["next_retry"] == _today_plus(335)


_SEASON_COPY_A = {"seasonid": 30, "tvshowid": 1, "season": 1}
_SEASON_COPY_B = {"seasonid": 31, "tvshowid": 2, "season": 1, "show_tmdb_id": "71446",
                  "file": "/es/La casa de papel/"}


class TestSeasonHolderInAnotherShow:
    """One show in two libraries: copy A's season holds the plain season
    key. A targeted pass over copy B's season holds only B's show, so the
    holder's show is read on demand and compares equal."""

    def _seed(self, tmp_path):
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("season", "tmdb:71446/S01", kodi_id=30)
        tracker.set_locked("season", "tmdb:71446/S01", "poster", True)
        tracker.commit()
        return tracker

    def _resolve(self, tracker):
        from resources.lib.data.kodi import ITEM_FOUND
        from resources.lib.engine.scan import _resolve_identity
        from resources.lib.engine.showkeys import load_show_contexts

        contexts = load_show_contexts(tracker, [2])
        with patch("resources.lib.engine.scan.lookup_item",
                   return_value=(ITEM_FOUND, dict(_SEASON_COPY_A))):
            return _resolve_identity(tracker, SEASON, dict(_SEASON_COPY_B), 31, contexts, {})

    def test_copy_b_keeps_its_own_key(self, tmp_path, kodi_shows):
        set_kodi_shows({1: "71446", 2: "71446"})
        tracker = self._seed(tmp_path)
        resolved = self._resolve(tracker)
        row = tracker.get_item("season", "tmdb:71446/S01")
        locks = tracker.locked_fields("season", "tmdb:71446/S01")
        tracker.close()

        assert resolved.identity == "tmdb:71446/S01|/es/La casa de papel/"
        assert resolved.readded_from is None and not resolved.unchecked
        assert kodi_shows.calls == [2, 1]
        assert row["kodi_id"] == 30 and locks == {"poster"}

    def test_holder_whose_show_cannot_be_read_leaves_the_season_unchecked(
            self, tmp_path, kodi_shows):
        from resources.lib.utils import KodiQueryError

        set_kodi_shows({1: "71446", 2: "71446"})
        tracker = self._seed(tmp_path)

        def shows(tvshowid=None):
            if tvshowid == 1:
                raise KodiQueryError("rpc")
            return kodi_shows(tvshowid)

        with patch("resources.lib.data.kodi.get_show_ids", side_effect=shows):
            resolved = self._resolve(tracker)
        tracker.close()

        assert resolved.unchecked
