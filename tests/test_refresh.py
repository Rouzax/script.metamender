"""Tests for the show and season refresh (Update now on a show or season)."""
from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest

from resources.lib.data.libraries import Library, LibraryConfig
from resources.lib.data.media_types import EPISODE, SEASON, TVSHOW
from resources.lib.engine.showkeys import ShowContext
from resources.lib.service import refresh
from resources.lib.service.refresh import (
    RefreshProgress,
    Scope,
    resolve_scope,
    run_refresh,
    show_id_of,
)

_LOST = "smb://nas/Series/Lost/"
_SHOW = {"tvshowid": 7, "title": "Lost", "file": _LOST}
_SERIES = Library(path="smb://nas/Series/", label="Series", included=True, language="en-US",
                  fallback_language="", toggles=frozenset({"plots"}))


def test_resolve_scope_for_a_show():
    with patch.object(refresh, "get_item_by_id", return_value=_SHOW):
        assert resolve_scope("tvshow", 7) == Scope(7, None, "Lost", _LOST)


def test_resolve_scope_for_a_season():
    with patch.object(refresh, "get_season_info", return_value=(7, 2)), \
            patch.object(refresh, "get_item_by_id", return_value=_SHOW):
        assert resolve_scope("season", 31) == Scope(7, 2, "Lost", _LOST)


def test_resolve_scope_unknown_or_missing():
    with patch.object(refresh, "get_season_info", return_value=None):
        assert resolve_scope("season", 31) is None
    with patch.object(refresh, "get_item_by_id", return_value=None):
        assert resolve_scope("tvshow", 7) is None
    assert resolve_scope("movie", 5) is None


def test_show_id_of():
    with patch.object(refresh, "get_season_info", return_value=(7, 2)), \
            patch.object(refresh, "get_episode_show_id", return_value=7):
        assert show_id_of("tvshow", 7) == 7
        assert show_id_of("season", 31) == 7
        assert show_id_of("episode", 100) == 7
        assert show_id_of("movie", 5) is None
    with patch.object(refresh, "get_episode_show_id", return_value=None):
        assert show_id_of("episode", 100) is None


# --- progress model --------------------------------------------------------

_LANG = {
    32350: "Updated: {}",
    32351: "No changes: {}",
    32353: "Could not check now: {}",
    32474: "{} of {} episodes",
    32482: "Updated: {}, {} of {} changed",
    32483: "Stopped after {} of {} episodes: {}",
    32484: "Could not finish: {}",
    32788: "Kodi lists {} twice; MetaMender updates its other entry",
    32790: "Nothing to look up for {}: no TMDB, TheTVDB or IMDb id found",
}


@pytest.fixture
def strings(monkeypatch):
    monkeypatch.setattr(refresh, "lang", lambda i: _LANG.get(i, ""))


def _stats(updated=0, transient=0, unreachable=0, duplicate=0, no_ids=0, processed=0):
    return {"updated": updated, "transient": transient, "unreachable": unreachable,
            "duplicate": duplicate, "no_ids": no_ids, "processed": processed}


def test_items_are_classified_from_the_stats_delta():
    p = RefreshProgress()
    p.begin(3, now=0.0)
    p.item_finished(_stats(), _stats(updated=1))
    p.item_finished(_stats(updated=1), _stats(updated=1, transient=2))
    p.item_finished(_stats(updated=1, transient=2), _stats(updated=1, transient=2))
    assert (p.done, p.updated, p.unchecked, p.unchanged) == (3, 1, 1, 1)


def test_an_item_both_updated_and_partly_unchecked_counts_as_updated():
    p = RefreshProgress()
    p.begin(1, now=0.0)
    p.item_finished(_stats(), _stats(updated=1, unreachable=1))
    assert (p.updated, p.unchecked) == (1, 0)


def test_time_left_appears_after_three_items():
    p = RefreshProgress()
    p.begin(10, now=100.0)
    for n in range(2):
        p.item_finished(_stats(), _stats())
    assert p.seconds_left(now=120.0) is None
    p.item_finished(_stats(), _stats())
    assert p.seconds_left(now=130.0) == 70  # 10 s per item, 7 to go


def test_empty_scope(strings):
    p = RefreshProgress()
    p.begin(0, now=0.0)
    assert p.bar_text() == "0 of 0 episodes"
    assert p.seconds_left(now=50.0) is None
    assert p.toast("Lost", stopped=False, could_not_finish=False) == "No changes: Lost"


@pytest.mark.parametrize("counts,stopped,failed,expected", [
    ((5, 2, 0), True, False, "Stopped after 5 of 10 episodes: Lost"),
    ((5, 2, 0), False, True, "Could not finish: Lost"),
    ((10, 3, 1), False, False, "Updated: Lost, 3 of 10 changed"),
    ((10, 0, 1), False, False, "Could not check now: Lost"),
    ((10, 0, 0), False, False, "No changes: Lost"),
])
def test_toast(strings, counts, stopped, failed, expected):
    p = RefreshProgress()
    p.begin(10, now=0.0)
    done, updated, unchecked = counts
    for n in range(done):
        if n < updated:
            p.item_finished(_stats(), _stats(updated=1))
        elif n < updated + unchecked:
            p.item_finished(_stats(), _stats(transient=1))
        else:
            p.item_finished(_stats(), _stats())
    assert p.toast("Lost", stopped=stopped, could_not_finish=failed) == expected


def test_stop_request_crosses_threads():
    p = RefreshProgress()
    worker = threading.Thread(target=p.request_stop)
    worker.start()
    worker.join()
    assert p.stop_requested is True


# --- runner ------------------------------------------------------------------

_SETTINGS = {"tmdb_api_key": "k"}


def _episode(n, season=1):
    return {"episodeid": 100 + n, "title": "Ep %d" % n, "season": season, "episode": n,
            "file": "{}S{:02d}/e{:02d}.mkv".format(_LOST, season, n)}


class FakeScan:
    """Stands in for run_scan: calls progress per item like the real loop and
    reports every item as updated."""

    def __init__(self, stop_after=None, aborted_on=None):
        self.calls = []
        self.stop_after = stop_after
        self.aborted_on = aborted_on

    def __call__(self, media_type, tracker, libraries, api_key, settings, **kw):
        self.calls.append((media_type, [i.get("title") for i in kw["items"]],
                           "show_id_map" in kw, kw.get("reset")))
        stats = {"updated": 0, "transient": 0, "unreachable": 0,
                 "stopped": False, "aborted": False}
        for index, item in enumerate(kw["items"]):
            if not kw["progress"](index, item, stats):
                stats["stopped"] = True
                break
            stats["updated"] += 1
        if self.aborted_on is media_type:
            stats["aborted"] = True
        return stats


class FakeContexts:
    """Stands in for load_show_contexts: show 7's context, noting how many
    passes had run when it was read."""

    def __init__(self, scan):
        self.scan = scan
        self.read_after: list[int] = []

    def __call__(self, tracker, tvshowids=None):
        self.read_after.append(len(self.scan.calls))
        assert list(tvshowids) == [7]
        return {7: ShowContext("tmdb:4607", "4607", "81")}


class Monitor:
    def __init__(self, abort=False):
        self.abort = abort

    def abortRequested(self):
        return self.abort


def _run(scope, scan, episodes, monitor=None, progress=None, strings_ok=True,
         libraries=None, seasons=None):
    """``seasons`` is the season listing, or a mock standing in for it."""
    progress = progress or RefreshProgress()
    if not isinstance(seasons, MagicMock):
        seasons = MagicMock(return_value=seasons or [])
    contexts = FakeContexts(scan)
    with patch.object(refresh, "run_scan", scan), \
            patch.object(refresh, "load_show_contexts", contexts), \
            patch.object(refresh, "get_all_items", return_value=episodes) as listing, \
            patch.object(refresh, "get_seasons_for_scan", seasons), \
            patch.object(refresh, "get_item_by_id", return_value=_SHOW), \
            patch.object(refresh, "lang", lambda i: {32472: "Show details",
                                                     32473: "Season {}, episode {}: {}"}.get(i, "")):
        outcome = run_refresh(scope, progress, _SETTINGS,
                              libraries or LibraryConfig([_SERIES]),
                              MagicMock(), monitor or Monitor())
    listing.contexts = contexts  # type: ignore[attr-defined]
    return outcome, progress, listing


def test_show_refresh_runs_the_show_then_its_episodes():
    scan = FakeScan()
    outcome, progress, listing = _run(Scope(7, None, "Lost"), scan, [_episode(1), _episode(2)])
    assert [c[0] for c in scan.calls] == [TVSHOW, EPISODE]
    # The episode pass reads the show's ids itself (run_scan).
    assert not any(c[2] for c in scan.calls)
    assert all(c[3] is True for c in scan.calls)
    assert listing.call_args.kwargs == {"tvshowid": 7, "season": None, "art": False}
    # The show's own record is a step of its own, not an episode.
    assert (progress.total, progress.done, progress.updated) == (2, 2, 2)
    assert progress.show_updated is True
    assert not (outcome.stopped or outcome.could_not_finish or outcome.aborted)


def test_season_refresh_runs_only_its_episodes():
    scan = FakeScan()
    _, progress, listing = _run(Scope(7, 2, "Lost"), scan, [_episode(1, 2)])
    assert [c[0] for c in scan.calls] == [EPISODE]
    assert listing.call_args.kwargs == {"tvshowid": 7, "season": 2, "art": False}
    assert progress.current == "Season 2, episode 1: Ep 1"


_POSTERS = LibraryConfig([Library(**{**_SERIES.__dict__,
                                     "toggles": frozenset({"plots", "posters"})})])


def test_refresh_lists_episode_art_only_with_episode_thumbs():
    thumbs = LibraryConfig([Library(**{**_SERIES.__dict__,
                                       "toggles": frozenset({"plots", "episode_thumbs"})})])
    _, _, listing = _run(Scope(7, None, "Lost"), FakeScan(), [_episode(1)], libraries=thumbs)
    assert listing.call_args.kwargs["art"] is True
    _, _, listing = _run(Scope(7, None, "Lost"), FakeScan(), [_episode(1)], libraries=_POSTERS)
    assert listing.call_args.kwargs["art"] is False


def _season(n):
    return {"seasonid": 40 + n, "season": n, "tvshowid": 7, "title": "Season %d" % n,
            "file": _LOST, "show_tmdb_id": "4607"}


def test_update_now_on_season_scans_that_season_poster():
    scan = FakeScan()
    listing = MagicMock(return_value=[_season(1), _season(2)])
    _, progress, _ = _run(Scope(7, 2, "Lost"), scan, [_episode(1, 2)], seasons=listing,
                          libraries=_POSTERS)
    assert [c[0] for c in scan.calls] == [SEASON, EPISODE]
    assert scan.calls[0][1] == ["Season 2"]
    assert scan.calls[0][3] is True
    assert listing.call_args.args == ({7: "4607"},)
    assert listing.call_args.kwargs == {"tvshowid": 7, "show_tvdb_map": {7: "81"}}
    # Progress counts episodes; the season poster is reported with the show.
    assert (progress.total, progress.done, progress.updated) == (1, 1, 1)
    assert progress.show_updated is True


def test_update_now_on_show_scans_its_season_posters():
    scan = FakeScan()
    listing = MagicMock(return_value=[_season(0), _season(1)])
    _, progress, episodes = _run(Scope(7, None, "Lost"), scan, [_episode(1)], seasons=listing,
                                 libraries=_POSTERS)
    assert [c[0] for c in scan.calls] == [TVSHOW, SEASON, EPISODE]
    assert scan.calls[1][1] == ["Season 0", "Season 1"]
    # The seasons are listed with the show's context, read after the show
    # pass recorded its ids.
    assert episodes.contexts.read_after == [1]
    assert listing.call_args.args == ({7: "4607"},)
    assert (progress.total, progress.done) == (1, 1)


def test_seasons_outside_the_included_libraries_are_left_out():
    scan = FakeScan()
    elsewhere = dict(_season(1), file="smb://nas/Other/Lost/")
    _run(Scope(7, None, "Lost"), scan, [_episode(1)], seasons=[elsewhere], libraries=_POSTERS)
    assert [c[0] for c in scan.calls] == [TVSHOW, EPISODE]


def test_no_season_pass_without_a_poster_library():
    scan = FakeScan()
    listing = MagicMock(return_value=[_season(1)])
    _run(Scope(7, 1, "Lost"), scan, [_episode(1)], seasons=listing)
    listing.assert_not_called()
    assert [c[0] for c in scan.calls] == [EPISODE]


def test_season_label_is_kodis_season_title(monkeypatch):
    monkeypatch.setattr(refresh, "lang", {32718: "Poster: {}"}.get)
    assert refresh._label(SEASON, {"season": 0, "title": "Specials"}) == "Poster: Specials"
    assert refresh._label(SEASON, {"season": 2}) == "Poster: 2"


def test_stop_ends_the_refresh_between_items():
    progress = RefreshProgress()
    scan = FakeScan()
    original = scan.__call__

    def stopping(*a, **kw):
        inner = kw["progress"]

        def wrapped(index, item, stats):
            if item.get("title") == "Ep 2":
                progress.request_stop()
            return inner(index, item, stats)
        kw["progress"] = wrapped
        return original(*a, **kw)

    stopping.calls = scan.calls  # type: ignore[attr-defined]  # FakeContexts reads it
    outcome, progress, _ = _run(Scope(7, None, "Lost"), stopping,
                                [_episode(1), _episode(2), _episode(3)], progress=progress)
    assert outcome.stopped is True
    assert progress.done == 1  # episode 1; the show record is not counted


def test_providers_down_means_could_not_finish():
    outcome, _, _ = _run(Scope(7, None, "Lost"), FakeScan(aborted_on=TVSHOW), [_episode(1)])
    assert outcome.could_not_finish is True and outcome.aborted is False


def test_kodi_shutdown_means_aborted():
    outcome, _, _ = _run(Scope(7, None, "Lost"), FakeScan(aborted_on=TVSHOW), [_episode(1)],
                         monitor=Monitor(abort=True))
    assert outcome.aborted is True and outcome.could_not_finish is False


def test_show_without_episodes_runs_one_pass():
    scan = FakeScan()
    _, progress, _ = _run(Scope(7, None, "Lost"), scan, [])
    assert [c[0] for c in scan.calls] == [TVSHOW]
    assert (progress.total, progress.done) == (0, 0)
    assert progress.show_updated is True


# --- views, signals and the whole flow ---------------------------------------


class FakeBar:
    def __init__(self, log):
        self.log = log

    def create(self, heading, message):
        self.log.append(("create", heading, message))

    def update(self, percent, heading, message):
        self.log.append(("update", percent))

    def close(self):
        self.log.append(("close",))


def _drive(choices, finish_after_window=None, reopen_at=None, finish_after_updates=2):
    """Run drive_views with a window that returns ``choices`` in turn and a
    worker that finishes after a given number of bar updates."""
    done = threading.Event()
    progress = RefreshProgress()
    progress.begin(4, now=0.0)
    log = []
    shown = []
    updates = {"n": 0}

    def show_window():
        choice = choices[len(shown)]
        shown.append(choice)
        if finish_after_window == len(shown):
            done.set()
        return choice

    class Bar(FakeBar):
        def update(self, percent, heading, message):
            super().update(percent, heading, message)
            updates["n"] += 1
            if updates["n"] >= finish_after_updates and (reopen_at is None or len(shown) > 1):
                done.set()

    def take_reopen():
        return reopen_at is not None and updates["n"] == reopen_at and len(shown) == 1

    refresh.drive_views(progress, done, "MetaMender: Lost", show_window,
                        lambda: Bar(log), take_reopen, poll=0.001)
    return shown, log, progress


def test_background_then_finish_closes_the_bar():
    shown, log, _ = _drive(["background"])
    assert shown == ["background"]
    assert log[0][0] == "create" and log[-1] == ("close",)


def test_reopen_request_shows_the_window_again():
    shown, log, _ = _drive(["background", "background"], reopen_at=1)
    assert shown == ["background", "background"]
    assert [e[0] for e in log].count("create") == 2


def test_stop_requests_stop_and_waits_in_the_bar():
    shown, log, progress = _drive(["stop"])
    assert progress.stop_requested is True
    assert shown == ["stop"] and log[-1] == ("close",)


def test_finished_while_the_window_is_open_shows_no_bar():
    shown, log, _ = _drive(["done"], finish_after_window=1)
    assert shown == ["done"] and log == []


@pytest.mark.parametrize("running,clicked,expected", [
    (7, 7, "reopen"), (7, 8, "busy"), (7, None, "busy"), (None, 7, "busy"),
])
def test_bring_back_or_busy(running, clicked, expected):
    with patch.object(refresh, "refresh_running_show", return_value=running):
        assert refresh.bring_back_or_busy(clicked) == expected


class Home:
    """The home window's properties."""

    def __init__(self):
        self.props = {}

    def getProperty(self, name):
        return self.props.get(name, "")

    def setProperty(self, name, value):
        self.props[name] = value

    def clearProperty(self, name):
        self.props.pop(name, None)


@pytest.fixture
def flow(monkeypatch):
    """open_refresh with Kodi, the lock and the worker's pieces replaced."""
    home = Home()
    notes = []
    released = []
    state = {"outcome": refresh.RefreshOutcome(), "raise": None, "lock": True,
             "running_seen": None}
    monkeypatch.setattr(refresh, "_home_window", lambda: home)
    monkeypatch.setattr(refresh, "resolve_scope", lambda d, i: Scope(7, None, "Lost", _LOST))
    monkeypatch.setattr(refresh, "acquire_scan_lock", lambda: state["lock"])
    monkeypatch.setattr(refresh, "release_scan_lock", lambda: released.append(True))
    monkeypatch.setattr(refresh, "notify", notes.append)
    monkeypatch.setattr(refresh, "lang", lambda i: "#%d {}" % i)
    monkeypatch.setattr(refresh, "_load_settings", lambda: {"tmdb_api_key": "k"})
    store = state.setdefault("store", {})

    class _Tracker:
        def close(self):
            pass

        def get_scan_state(self, key):
            return store.get(key)

        def set_scan_state(self, key, value):
            store[key] = value

    monkeypatch.setattr(refresh, "TrackerDB", lambda path: _Tracker())
    monkeypatch.setattr(refresh, "_get_db_path", lambda: ":memory:")
    monkeypatch.setattr(refresh, "load_libraries", lambda p: state["libraries"])
    state["libraries"] = LibraryConfig([_SERIES])
    monkeypatch.setattr(refresh, "_get_sources_config_path", lambda: "x")
    monkeypatch.setattr(refresh, "_prepare_imdb_ratings", lambda s, m: False)
    monkeypatch.setattr(refresh.xbmc, "Monitor", lambda: Monitor())
    monkeypatch.setattr(refresh.StructuredLogger, "start_scan_log", lambda: None)
    monkeypatch.setattr(refresh.StructuredLogger, "stop_scan_log", lambda: None)

    def fake_run(scope, progress, settings, libraries, tracker, monitor, prepare=None):
        state["running_seen"] = home.getProperty(refresh._RUNNING_SHOW)
        state["libraries_passed"] = libraries
        if state["raise"]:
            raise state["raise"]
        return state["outcome"]

    def fake_window(progress, heading, done):
        done.wait(2)
        return "done"

    monkeypatch.setattr(refresh, "run_refresh", fake_run)
    monkeypatch.setattr(refresh, "show_progress_window", fake_window)
    return home, notes, released, state


def test_flow_reports_and_cleans_up(flow):
    home, notes, released, state = flow
    refresh.open_refresh("tvshow", 7)
    assert state["running_seen"] == "7"
    assert notes == ["#32351 Lost"]
    assert released == [True] and home.props == {}


def test_flow_worker_failure_still_cleans_up(flow):
    home, notes, released, state = flow
    state["raise"] = RuntimeError("boom")
    refresh.open_refresh("tvshow", 7)
    assert notes == ["#32347 {}"]
    assert released == [True] and home.props == {}


def test_flow_after_shutdown_shows_no_toast(flow):
    home, notes, released, state = flow
    state["outcome"] = refresh.RefreshOutcome(aborted=True)
    refresh.open_refresh("tvshow", 7)
    assert notes == [] and released == [True]


def test_flow_with_the_lock_held_reopens_or_says_busy(flow):
    home, notes, released, state = flow
    state["lock"] = False
    home.setProperty(refresh._RUNNING_SHOW, "7")
    refresh.open_refresh("season", 31)
    assert home.getProperty(refresh._REOPEN) == "1" and notes == [] and released == []
    home.props.clear()
    refresh.open_refresh("season", 31)
    assert notes == ["#32344 {}"]


def test_flow_window_failure_stops_the_worker_before_releasing_the_lock(flow, monkeypatch):
    home, notes, released, state = flow
    events = []

    def slow_run(scope, progress, settings, libraries, tracker, monitor, prepare=None):
        for _ in range(200):
            if progress.stop_requested:
                break
            threading.Event().wait(0.01)
        events.append(("worker done", progress.stop_requested))
        return refresh.RefreshOutcome(stopped=True)

    def broken_window(progress, heading, done):
        raise RuntimeError("skin could not load the window")

    monkeypatch.setattr(refresh, "run_refresh", slow_run)
    monkeypatch.setattr(refresh, "show_progress_window", broken_window)
    monkeypatch.setattr(refresh, "release_scan_lock", lambda: events.append(("released",)))
    refresh.open_refresh("tvshow", 7)
    assert events == [("worker done", True), ("released",)]
    assert home.props == {} and notes == ["#32347 {}"]



# --- smaller cases -------------------------------------------------------------

def test_toast_when_only_the_show_record_changed(strings):
    p = RefreshProgress()
    p.begin(2, now=0.0)
    p.item_finished(_stats(), _stats(updated=1), counted=False)
    p.item_finished(_stats(updated=1), _stats(updated=1))
    p.item_finished(_stats(updated=1), _stats(updated=1))
    assert (p.done, p.updated) == (2, 0)
    assert p.toast("Lost", stopped=False, could_not_finish=False) == "Updated: Lost"


def test_toast_when_the_show_is_a_second_entry_of_its_folder(strings):
    """Kodi lists the show twice: the scan skips this entry's record and
    episodes as duplicates, so the toast says so instead of "No changes"."""
    p = RefreshProgress()
    p.begin(1, now=0.0)
    p.item_finished(_stats(), _stats(duplicate=1), counted=False)
    p.item_finished(_stats(duplicate=1), _stats(duplicate=2))
    assert (p.done, p.updated, p.unchecked) == (1, 0, 0)
    assert p.toast("Lost", stopped=False, could_not_finish=False) == (
        "Kodi lists Lost twice; MetaMender updates its other entry")


def test_toast_when_a_duplicate_episode_was_skipped(strings):
    p = RefreshProgress()
    p.begin(2, now=0.0)
    p.item_finished(_stats(), _stats())
    p.item_finished(_stats(), _stats(duplicate=1))
    assert p.toast("Lost", stopped=False, could_not_finish=False) == (
        "Kodi lists Lost twice; MetaMender updates its other entry")


def test_toast_when_no_episode_and_not_the_show_has_ids(strings):
    p = RefreshProgress()
    p.begin(2, now=0.0)
    p.item_finished(_stats(), _stats(no_ids=1), counted=False)  # the show itself
    p.item_finished(_stats(no_ids=1), _stats(no_ids=2))
    p.item_finished(_stats(no_ids=2), _stats(no_ids=3))
    assert p.toast("Lost", stopped=False, could_not_finish=False) == (
        "Nothing to look up for Lost: no TMDB, TheTVDB or IMDb id found")


def test_toast_no_changes_when_only_some_items_lack_ids(strings):
    p = RefreshProgress()
    p.begin(2, now=0.0)
    p.item_finished(_stats(), _stats(no_ids=1))
    p.item_finished(_stats(no_ids=1), _stats(no_ids=1, processed=1))
    assert p.toast("Lost", stopped=False, could_not_finish=False) == "No changes: Lost"


def test_toast_no_changes_when_the_show_itself_was_looked_up(strings):
    p = RefreshProgress()
    p.begin(1, now=0.0)
    p.item_finished(_stats(), _stats(processed=1), counted=False)
    p.item_finished(_stats(processed=1), _stats(processed=1, no_ids=1))
    assert p.toast("Lost", stopped=False, could_not_finish=False) == "No changes: Lost"


def test_toast_an_update_wins_over_a_skipped_duplicate(strings):
    p = RefreshProgress()
    p.begin(2, now=0.0)
    p.item_finished(_stats(), _stats(updated=1))
    p.item_finished(_stats(updated=1), _stats(updated=1, duplicate=1))
    assert p.toast("Lost", stopped=False, could_not_finish=False) == (
        "Updated: Lost, 1 of 2 changed")


def test_fanart_rejection_is_part_of_the_outcome():
    class AuthScan(FakeScan):
        def __call__(self, *a, **kw):
            stats = super().__call__(*a, **kw)
            stats["fanart_auth_failed"] = True
            return stats
    outcome, _, _ = _run(Scope(7, None, "Lost"), AuthScan(), [_episode(1)])
    assert outcome.fanart_auth_failed is True
    outcome, _, _ = _run(Scope(7, None, "Lost"), FakeScan(), [_episode(1)])
    assert outcome.fanart_auth_failed is False


def test_tvdb_rejection_is_part_of_the_outcome():
    class AuthScan(FakeScan):
        def __call__(self, *a, **kw):
            stats = super().__call__(*a, **kw)
            stats["tvdb_auth_failed"] = True
            return stats
    outcome, _, _ = _run(Scope(7, None, "Lost"), AuthScan(), [_episode(1)])
    assert outcome.tvdb_auth_failed is True
    outcome, _, _ = _run(Scope(7, None, "Lost"), FakeScan(), [_episode(1)])
    assert outcome.tvdb_auth_failed is False


def test_preparation_shows_the_real_count_and_honours_stop():
    progress = RefreshProgress()
    seen = {}

    def prepare():
        seen["total"], seen["current"] = progress.total, progress.current
        progress.request_stop()
        return True

    scan = FakeScan()
    with patch.object(refresh, "run_scan", scan), \
            patch.object(refresh, "get_all_items", return_value=[_episode(1), _episode(2)]), \
            patch.object(refresh, "get_item_by_id", return_value={"tvshowid": 7, "title": "Lost"}), \
            patch.object(refresh, "lang", lambda i: {32486: "Preparing IMDb ratings"}.get(i, "")):
        settings = dict(_SETTINGS)
        outcome = run_refresh(Scope(7, None, "Lost"), progress, settings, LibraryConfig([_SERIES]),
                              MagicMock(), Monitor(), prepare=prepare)
    assert seen == {"total": 2, "current": "Preparing IMDb ratings"}
    assert settings["imdb_ready"] is True
    assert outcome.stopped is True and scan.calls == []


@pytest.mark.parametrize("key, text", [("mine", "#32742 {}"), ("", "#32743 {}")])
def test_flow_reports_a_fanart_rejection(flow, monkeypatch, key, text):
    home, notes, released, state = flow
    monkeypatch.setattr(refresh, "_load_settings",
                        lambda: {"tmdb_api_key": "k", "fanart_client_key": key})
    state["outcome"] = refresh.RefreshOutcome(fanart_auth_failed=True)
    refresh.open_refresh("tvshow", 7)
    assert notes == ["#32351 Lost", text]


def test_flow_reports_a_tvdb_rejection(flow):
    home, notes, released, state = flow
    state["outcome"] = refresh.RefreshOutcome(tvdb_auth_failed=True)
    refresh.open_refresh("tvshow", 7)
    assert notes == ["#32351 Lost", "#32352 {}"]


def test_flow_failure_during_shutdown_shows_no_toast(flow, monkeypatch):
    home, notes, released, state = flow
    state["raise"] = RuntimeError("Kodi is going away")
    monkeypatch.setattr(refresh.xbmc, "Monitor", lambda: Monitor(abort=True))
    refresh.open_refresh("tvshow", 7)
    assert notes == [] and released == [True]


def test_flow_after_stop_says_it_is_stopping(flow, monkeypatch):
    """Stop was pressed: a second Update now in the show says the refresh
    is stopping instead of saying nothing."""
    home, notes, released, state = flow
    gate = threading.Event()

    def slow_run(scope, progress, settings, libraries, tracker, monitor, prepare=None):
        gate.wait(2)
        return refresh.RefreshOutcome(stopped=True)

    def stopping_window(progress, heading, done):
        return "stop"

    class Bar:
        def create(self, *a): pass
        def update(self, *a): pass
        def close(self):
            pass

    monkeypatch.setattr(refresh, "run_refresh", slow_run)
    monkeypatch.setattr(refresh, "show_progress_window", stopping_window)
    monkeypatch.setattr(refresh.xbmcgui, "DialogProgressBG", Bar)
    runner = threading.Thread(target=refresh.open_refresh, args=("tvshow", 7))
    runner.start()
    for _ in range(200):
        if home.getProperty(refresh._STOPPING):
            break
        threading.Event().wait(0.01)
    state["lock"] = False
    second: list = []
    monkeypatch.setattr(refresh, "notify", second.append)
    refresh.open_refresh("episode", 101)
    gate.set()
    runner.join()
    assert second[0] == "#32487 {}"
    assert home.getProperty(refresh._REOPEN) == ""


@pytest.mark.parametrize("running,clicked,stopping,expected", [
    (7, 7, True, "stopping"), (7, 7, False, "reopen"), (7, 8, True, "busy"),
])
def test_bring_back_or_busy_while_stopping(running, clicked, stopping, expected):
    with patch.object(refresh, "refresh_running_show", return_value=running), \
            patch.object(refresh, "_refresh_stopping", return_value=stopping):
        assert refresh.bring_back_or_busy(clicked) == expected



def _open_problems(store):
    import json
    return set(json.loads(store.get("attention", "{}")).get("open", {}))


def test_flow_rejected_key_is_recorded(flow):
    from resources.lib.utils import ApiKeyError
    home, notes, released, state = flow
    state["raise"] = ApiKeyError("tmdb")
    refresh.open_refresh("tvshow", 7)
    assert "key_rejected" in _open_problems(state["store"])
    assert notes == ["#32341 {}"]


def test_flow_working_key_clears_the_problem(flow):
    home, notes, released, state = flow
    state["store"]["attention"] = '{"open": {"key_rejected": ""}}'
    refresh.open_refresh("tvshow", 7)
    assert "key_rejected" in _open_problems(state["store"])  # TMDB was never asked
    state["outcome"] = refresh.RefreshOutcome(tmdb_answered=True)
    refresh.open_refresh("tvshow", 7)
    assert "key_rejected" not in _open_problems(state["store"])



def test_tmdb_answer_is_part_of_the_outcome():
    class Answering(FakeScan):
        def __call__(self, *a, **kw):
            stats = super().__call__(*a, **kw)
            stats["tmdb_answered"] = kw["items"][0].get("title") == "Ep 1"
            return stats
    outcome, _, _ = _run(Scope(7, None, "Lost"), Answering(), [_episode(1)])
    assert outcome.tmdb_answered is True
    outcome, _, _ = _run(Scope(7, None, "Lost"), FakeScan(), [_episode(1)])
    assert outcome.tmdb_answered is False


@pytest.mark.parametrize("libraries", [
    LibraryConfig([Library(**{**_SERIES.__dict__, "included": False})]),
    LibraryConfig([Library(**{**_SERIES.__dict__, "subfolders": (
        {"path": _LOST, "enabled": False},)})]),
    LibraryConfig([]),
    None,
], ids=["library_left_out", "subfolder_left_out", "no_library", "no_file"])
def test_update_now_on_excluded_library_shows_message_and_changes_nothing(flow, libraries):
    home, notes, released, state = flow
    state["libraries"] = libraries
    refresh.open_refresh("tvshow", 7)
    assert notes == ["#32650 {}"]
    assert state["running_seen"] is None  # no refresh ran
    assert released == [] and home.props == {}


def test_flow_refreshes_with_the_show_library(flow):
    home, notes, released, state = flow
    refresh.open_refresh("tvshow", 7)
    assert state["libraries_passed"] == LibraryConfig([_SERIES])


def test_episodes_in_an_excluded_subfolder_are_left_out():
    libraries = LibraryConfig([Library(**{**_SERIES.__dict__, "subfolders": (
        {"path": _LOST + "S02/", "enabled": False},)})])
    scan = FakeScan()
    _, progress, _ = _run(Scope(7, None, "Lost"), scan,
                          [_episode(1), _episode(1, season=2)], libraries=libraries)
    assert scan.calls[1][1] == ["Ep 1"]
    assert progress.total == 1
