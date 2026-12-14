"""Tests for writing the image the user chose in the art picker."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

import pytest

from resources.lib.data.libraries import Library, LibraryConfig
from resources.lib.data.media_types import EPISODE, MOVIE, SEASON, SET, TVSHOW
from resources.lib.data.nfo import NFO, NO_NFO, UNREACHABLE
from resources.lib.data.tracker import REASON_LOCKED, TrackerDB
from resources.lib.engine.art import Poster
from resources.lib.engine import scan
from resources.lib.engine.protect import fingerprint
from resources.lib.engine.showkeys import load_show_contexts
from resources.lib.service import artchoice, details
from resources.lib.service.artfetch import SITE_NONE, SITE_OK, Candidates, SiteAnswer
from resources.lib.service.artchoice import Opened
from resources.lib.ui import details_model
from resources.lib.ui.artpicker_model import PickerRow
from resources.lib.ui.details_model import ACTION_RESTORE, DetailRow
from tests import test_details_model as model_tests
from tests.conftest import set_kodi_shows

IDENT = "tmdb:949"
NOW = "https://image.tmdb.org/t/p/original/now.jpg"
CHOSEN = "https://image.tmdb.org/t/p/original/chosen.jpg"
USER_IMAGE = "https://example.org/users-own.jpg"


def _item(poster=NOW, **extra):
    item = {
        "movieid": 7, "title": "Heat", "file": "/movies/Heat.mkv",
        "uniqueid": {"tmdb": "949"}, "poster": poster,
    }
    item.update(extra)
    return item


def _opened(kodi_value=NOW, identity=IDENT):
    return Opened(MOVIE, 7, "poster", identity, identity, kodi_value, "Heat")


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "backfill.db")


@pytest.fixture
def db(db_path):
    tracker = TrackerDB(db_path)
    tracker.upsert_item("movie", IDENT, "Heat", kodi_id=7)
    tracker.commit()
    yield tracker
    tracker.close()


def _pick(db, *, item=None, opened=None, url=CHOSEN, provider="tmdb", write=True):
    item = _item() if item is None else item
    with patch.object(artchoice.kodi, "get_item_by_id", return_value=item), \
            patch.object(artchoice.kodi, "update_item", return_value=write) as upd:
        result = artchoice.write_pick(db, opened or _opened(), url, provider)
    return result, upd


def _committed_keep(db_path, identity=IDENT):
    """field_keep as another connection sees it: only what was committed."""
    other = TrackerDB(db_path)
    try:
        return other.get_keep("movie", identity).get("poster")
    finally:
        other.close()


def _slot(db):
    """Every column the pick sets, as committed."""
    keep = db.get_keep("movie", IDENT).get("poster") or {}
    fs = db.get_field_status_map("movie", IDENT).get("poster") or {}
    return {
        "locked": keep.get("locked"), "has_original": keep.get("has_original"),
        "original": keep.get("original"), "written_fp": keep.get("written_fp"),
        "written_value": fs.get("written_value"), "source": fs.get("source"),
        "last_reason": fs.get("last_reason"),
    }


def test_pick_writes_locks_and_records(db):
    db.record_field_fetch("movie", IDENT, "poster", "2027-01-01", source="tmdb",
                          written_value=fingerprint(NOW))
    db.commit()
    count = db.get_field_status_map("movie", IDENT)["poster"]["fetch_count"]

    result, upd = _pick(db)

    assert result == artchoice.PICKED
    upd.assert_called_once()
    assert upd.call_args.args[:3] == (7, MOVIE, "Heat")
    assert upd.call_args.kwargs == {"poster": CHOSEN}
    fp = fingerprint(CHOSEN)
    keep = db.get_keep("movie", IDENT)["poster"]
    assert keep["locked"] is True
    assert keep["written_fp"] == fp
    fs = db.get_field_status_map("movie", IDENT)["poster"]
    assert fs["source"] == "tmdb:user"
    assert fs["written_value"] == fp
    assert fs["fetch_count"] == count
    assert fs["next_retry"] == "2027-01-01"
    assert fs["last_reason"] == REASON_LOCKED


def test_pick_from_fanart_records_its_source(db):
    url = "https://assets.fanart.tv/fanart/movies/949/movieposter/heat.jpg"
    result, upd = _pick(db, url=url, provider="fanart")
    assert result == artchoice.PICKED
    assert upd.call_args.kwargs == {"poster": url}
    assert db.get_field_status_map("movie", IDENT)["poster"]["source"] == "fanart:user"


LOCAL_POSTER = "smb://nas/movies/Heat/poster.jpg"


def test_pick_on_an_untracked_item_creates_its_row(db_path, monkeypatch):
    """The pick creates the item row the scan has not made yet, with only
    what the scan would store from Kodi, and the slot's status row with the
    clock untouched: Details then names the pick and can restore the local
    original."""
    tracker = TrackerDB(db_path)
    try:
        result, upd = _pick(tracker, item=_item(LOCAL_POSTER, uniqueid={
            "tmdb": "949", "imdb": "tt0113277"}), opened=_opened(LOCAL_POSTER),
            provider="fanart")
    finally:
        tracker.close()
    assert result == artchoice.PICKED
    upd.assert_called_once()

    other = TrackerDB(db_path)
    try:
        row = other.get_item("movie", IDENT)
        fs_map = other.get_field_status_map("movie", IDENT)
        keep = other.get_keep("movie", IDENT)
    finally:
        other.close()
    assert row is not None
    assert (row["title"], row["tmdb_id"], row["imdb_id"], row["tvdb_id"]) == (
        "Heat", "949", "tt0113277", None)
    # Like an item the scan has never seen: no Kodi id (a library update
    # scan still selects it as new), never scanned. It is seen today, so
    # orphan pruning removes it once the item leaves Kodi.
    assert row["kodi_id"] is None
    assert row["last_scanned"] is None
    assert row["last_seen"] == date.today().isoformat()
    assert (row["status"], row["attempt_count"], row["cycle_processed"]) == ("pending", 0, 0)
    assert set(fs_map) == {"poster"}
    fs = fs_map["poster"]
    assert fs["fetch_count"] == 0
    assert fs["next_retry"] is None and fs["settings_fp"] is None
    assert fs["fallback_checks"] == 0
    assert fs["written_value"] == fingerprint(CHOSEN)
    assert fs["source"] == "fanart:user"
    assert fs["last_reason"] == REASON_LOCKED
    assert keep["poster"]["original"] == LOCAL_POSTER
    assert keep["poster"]["locked"] is True

    assert details.can_restore("poster", CHOSEN, fs, keep)
    monkeypatch.setattr(details_model, "lang", lambda i: model_tests._STRINGS.get(i, ""))
    rows = details_model.build_rows(MOVIE, _item(CHOSEN), row, fs_map, keep, "2026-12-12",
                      language="Dutch", fields=["poster"])
    poster = next(r for r in rows if r.key == "poster")
    assert dict(poster.lines)["From"] == "fanart.tv (chosen by you)"
    assert poster.actions[0] == ACTION_RESTORE
    assert details_model.header_line(row, fs_map, "").endswith("not checked by MetaMender yet")


def test_a_row_the_pick_made_is_pruned_with_its_keep_row(db_path):
    """An item removed from Kodi before any scan met it goes like any
    other orphan: its row, its status rows and its lock."""
    tracker = TrackerDB(db_path)
    try:
        assert _pick(tracker)[0] == artchoice.PICKED
        assert tracker.prune_orphans("movie", date.today().isoformat()) == 0
        later = (date.today() + timedelta(days=1)).isoformat()
        assert tracker.prune_orphans("movie", later) == 1
        assert tracker.get_item("movie", IDENT) is None
        assert tracker.get_keep("movie", IDENT) == {}
        assert tracker._conn.execute(
            "SELECT COUNT(*) FROM field_status").fetchone()[0] == 0
    finally:
        tracker.close()


def test_kodi_refusal_on_an_untracked_item_leaves_no_row(db_path):
    tracker = TrackerDB(db_path)
    try:
        result, upd = _pick(tracker, write=False)
    finally:
        tracker.close()
    assert result == artchoice.KODI_REFUSED
    upd.assert_called_once()
    other = TrackerDB(db_path)
    try:
        assert other.get_item("movie", IDENT) is None
        assert other.get_keep("movie", IDENT) == {}
        assert other._conn.execute(
            "SELECT COUNT(*) FROM field_status").fetchone()[0] == 0
    finally:
        other.close()


def test_a_failed_save_on_an_untracked_item_leaves_no_row(db_path):
    tracker = TrackerDB(db_path)
    try:
        with patch.object(tracker, "record_field_reason", return_value=False):
            result, upd = _pick(tracker)
        assert result == artchoice.SAVE_FAILED
        upd.assert_not_called()
        assert tracker.get_item("movie", IDENT) is None
    finally:
        tracker.close()


@pytest.mark.parametrize("kept, current, ours, expected", [
    # A kept original, and the user changed the image since: the user's
    # image becomes the original.
    ("https://example.org/before.jpg", USER_IMAGE, NOW, USER_IMAGE),
    # A kept original, and Kodi still holds MetaMender's own write: the
    # original from before that stays.
    ("https://example.org/before.jpg", NOW, NOW, "https://example.org/before.jpg"),
    # No kept original: the current image becomes it.
    (None, NOW, None, NOW),
    # An empty slot keeps "" so Restore can clear it.
    (None, "", None, ""),
])
def test_kept_original_rules(db, kept, current, ours, expected):
    if kept is not None:
        db.keep_original("movie", IDENT, "poster", kept)
    if ours is not None:
        db.set_written_fp("movie", IDENT, "poster", fingerprint(ours))
    db.commit()

    result, _ = _pick(db, item=_item(poster=current), opened=_opened(kodi_value=current))

    assert result == artchoice.PICKED
    keep = db.get_keep("movie", IDENT)["poster"]
    assert keep["has_original"] is True
    assert keep["original"] == expected


def test_kept_original_rule_falls_back_to_the_status_written_value(db):
    """After Reset tracker field_keep has no written_fp; field_status's
    written value still marks the image as MetaMender's own."""
    db.keep_original("movie", IDENT, "poster", "https://example.org/before.jpg")
    db.record_pick("movie", IDENT, "poster", fingerprint(NOW), "tmdb")
    db.commit()

    _pick(db)

    assert db.get_keep("movie", IDENT)["poster"]["original"] == \
        "https://example.org/before.jpg"


def test_choosing_now_image_locks_and_keeps_old_original(db):
    """The user chooses the image Kodi already holds, MetaMender's own
    earlier write: it is locked and recorded as the user's choice, and the
    original from before that write stays."""
    before = "https://example.org/before.jpg"
    db.keep_original("movie", IDENT, "poster", before)
    db.set_written_fp("movie", IDENT, "poster", fingerprint(NOW))
    db.record_pick("movie", IDENT, "poster", fingerprint(NOW), "tmdb:english")
    db.commit()

    result, upd = _pick(db, url=NOW)

    assert result == artchoice.PICKED
    assert upd.call_args.kwargs == {"poster": NOW}
    keep = db.get_keep("movie", IDENT)["poster"]
    assert keep["locked"] is True
    assert keep["original"] == before
    assert keep["written_fp"] == fingerprint(NOW)
    fs = db.get_field_status_map("movie", IDENT)["poster"]
    assert fs["source"] == "tmdb:user"
    assert fs["last_reason"] == REASON_LOCKED


@pytest.mark.parametrize("url", ["smb://nas/a.jpg", "https://evil.example/a.jpg"])
def test_off_host_url_not_usable(db, url):
    result, upd = _pick(db, url=url)
    assert result == artchoice.NOT_USABLE
    upd.assert_not_called()
    assert "poster" not in db.get_keep("movie", IDENT)


def test_changed_value_refused(db):
    item = _item(poster="https://image.tmdb.org/t/p/original/someone-else.jpg")
    with patch.object(artchoice, "log") as log:
        result, upd = _pick(db, item=item)
    assert result == artchoice.CHANGED
    upd.assert_not_called()
    assert "poster" not in db.get_keep("movie", IDENT)
    assert log.info.call_args.kwargs["event"] == "details.pick_changed"


def test_changed_identity_refused(db):
    """A scan adopted the row under another identity while the picker was open."""
    result, upd = _pick(db, opened=_opened(identity="Heat (1995)"))
    assert result == artchoice.CHANGED
    upd.assert_not_called()
    assert db.get_keep("movie", IDENT) == {}
    assert db.get_keep("movie", "Heat (1995)") == {}


@pytest.mark.parametrize("entry", [details.ENTRY_SECOND, details.ENTRY_UNDECIDED])
def test_an_entry_that_may_not_own_the_row_is_refused_at_save(db, monkeypatch, entry):
    """Between open and the press Kodi stopped answering about the row's
    holder, or the item became a second entry: the pick writes nothing."""
    monkeypatch.setattr(artchoice.details, "_read_identity",
                        lambda *args, **kwargs: (IDENT, IDENT, entry))
    result, upd = _pick(db)
    assert result == artchoice.CHANGED
    upd.assert_not_called()
    assert "poster" not in db.get_keep("movie", IDENT)


def test_item_gone_refused(db):
    with patch.object(artchoice.kodi, "get_item_by_id", return_value=None), \
            patch.object(artchoice.kodi, "update_item") as upd:
        result = artchoice.write_pick(db, _opened(), CHOSEN, "tmdb")
    assert result == artchoice.CHANGED
    upd.assert_not_called()


def test_kept_original_is_reread_value(db):
    """Kodi's value moved to another TMDB size of the same file between open
    and the press: not a change, and the original kept is what Kodi holds now."""
    at_open = "https://image.tmdb.org/t/p/w500/now.jpg"
    result, _ = _pick(db, opened=_opened(kodi_value=at_open))
    assert result == artchoice.PICKED
    assert db.get_keep("movie", IDENT)["poster"]["original"] == NOW


def _prior_lock(db):
    db.keep_original("movie", IDENT, "poster", "https://example.org/before.jpg")
    db.set_locked("movie", IDENT, "poster", True)
    db.set_written_fp("movie", IDENT, "poster", fingerprint(NOW))
    db.record_pick("movie", IDENT, "poster", fingerprint(NOW), "tmdb")
    db.record_field_reason("movie", IDENT, "poster", "settled")
    db.commit()


@pytest.mark.parametrize("prior", [None, _prior_lock])
def test_kodi_refusal_rolls_back(db, db_path, prior):
    if prior is not None:
        prior(db)
    before = _slot(db)

    result, upd = _pick(db, write=False)

    assert result == artchoice.KODI_REFUSED
    upd.assert_called_once()
    assert _slot(db) == before
    if prior is None:
        assert _committed_keep(db_path) is None


@pytest.mark.parametrize("failing", [
    "set_locked", "keep_original", "set_written_fp", "record_pick", "record_field_reason", "commit",
])
def test_setter_failure_never_reaches_kodi(db, db_path, failing):
    if failing == "commit":
        failure = patch.object(db, "commit", side_effect=sqlite3.OperationalError("disk"))
    else:
        failure = patch.object(db, failing, return_value=False)
    with failure, patch.object(artchoice, "log") as log:
        result, upd = _pick(db)
    assert result == artchoice.SAVE_FAILED
    upd.assert_not_called()
    logged = log.warning if failing != "commit" else log.exception
    assert logged.call_args.kwargs["event"] == "details.pick_save_failed"
    assert _committed_keep(db_path) is None
    assert db.get_keep("movie", IDENT) == {}
    assert db.get_field_status_map("movie", IDENT) == {}


def test_rollback_failure_logs_and_stays_locked(db, db_path):
    with patch.object(db, "write_back_slot", side_effect=sqlite3.OperationalError("disk")), \
            patch.object(artchoice, "log") as log:
        result, _ = _pick(db, write=False)
    assert result == artchoice.KODI_REFUSED
    assert log.exception.call_args.kwargs["event"] == "details.error"
    assert _committed_keep(db_path)["locked"] is True


def test_write_back_refused_logs_and_stays_locked(db, db_path):
    with patch.object(db, "write_back_slot", return_value=False), \
            patch.object(artchoice, "log") as log:
        result, _ = _pick(db, write=False)
    assert result == artchoice.KODI_REFUSED
    assert log.error.call_args.kwargs["event"] == "details.error"
    assert _committed_keep(db_path)["locked"] is True


def test_pick_logs_the_field_and_provider(db):
    with patch.object(artchoice, "log") as log:
        _pick(db)
    kwargs = log.info.call_args.kwargs
    assert kwargs["event"] == "details.pick"
    assert kwargs["field"] == "poster" and kwargs["provider"] == "tmdb"


SEASON_ITEM = {
    "seasonid": 30, "tvshowid": 5, "season": 2, "showtitle": "Het gouden uur",
    "title": "Season 2", "poster": NOW,
}
SHOW_ITEM = {"tvshowid": 5, "title": "Het gouden uur", "file": "/series/Het gouden uur/"}


def test_season_identity_comes_from_its_show(db, db_path, monkeypatch, kodi_shows):
    """A season's identity needs its show's TMDB id from its show's context,
    as Details reads it on load."""
    set_kodi_shows({5: "250000"}, "Het gouden uur")
    db.upsert_item("tvshow", "tmdb:250000", "Het gouden uur", kodi_id=5, tmdb_id="250000")
    db.commit()
    monkeypatch.setattr(artchoice.details, "_get_db_path", lambda: db_path)
    items = {SEASON: SEASON_ITEM, TVSHOW: SHOW_ITEM}
    opened = Opened(SEASON, 30, "poster", "tmdb:250000/S02", "tmdb:250000/S02", NOW,
                    "Season 2")
    with patch.object(artchoice.kodi, "get_item_by_id",
                      side_effect=lambda mt, i, art=True: dict(items[mt])), \
            patch.object(artchoice.kodi, "update_item", return_value=True) as upd:
        result = artchoice.write_pick(db, opened, CHOSEN, "tmdb")
    assert result == artchoice.PICKED
    assert upd.call_args.args[:3] == (30, SEASON, "Season 2")
    assert db.get_keep("season", "tmdb:250000/S02")["poster"]["locked"] is True


@pytest.mark.parametrize("keys, expected", [
    (("tmdb:10", "tmdb:10"), artchoice.PICKED),
    (("tmdb:11", "tmdb:11"), artchoice.CHANGED),
    (None, artchoice.CHANGED),
])
def test_set_identity_comes_from_the_set_planning(db, monkeypatch, keys, expected):
    libraries = object()
    seen = []

    def enrich(tracker, libs, item, setid):
        seen.append((tracker, libs, setid))
        return keys

    monkeypatch.setattr(artchoice.details, "_enrich_set", enrich)
    monkeypatch.setattr(artchoice.details, "_load_libraries", lambda: libraries)
    opened = Opened(SET, 3, "poster", "tmdb:10", "tmdb:10", NOW, "Heat Collection")
    item = {"setid": 3, "title": "Heat Collection", "poster": NOW}
    with patch.object(artchoice.kodi, "get_item_by_id", return_value=item), \
            patch.object(artchoice.kodi, "update_item", return_value=True) as upd:
        result = artchoice.write_pick(db, opened, CHOSEN, "tmdb")
    assert result == expected
    assert seen == [(db, libraries, 3)]
    assert upd.called is (expected == artchoice.PICKED)


def test_identity_less_items_are_refused(db):
    """Seasons of a show without a TMDB id (and sets left alone with no
    history row) have no tracker key; a lock would be one row they share."""
    with patch.object(artchoice.kodi, "get_item_by_id") as read, \
            patch.object(artchoice.kodi, "update_item") as upd, \
            patch.object(artchoice, "log") as log:
        for season_id in (30, 31):
            opened = Opened(SEASON, season_id, "poster", "", "", NOW, "Season")
            assert artchoice.write_pick(db, opened, CHOSEN, "tmdb") == \
                artchoice.NO_IDENTITY
    read.assert_not_called()
    upd.assert_not_called()
    assert log.info.call_args.kwargs["event"] == "details.pick_no_identity"
    assert db._conn.execute("SELECT COUNT(*) FROM field_keep").fetchone()[0] == 0


def test_lock_is_committed_before_kodi_is_written(db, db_path):
    seen = []

    def update(*args, **kwargs):
        seen.append(_committed_keep(db_path))
        return True

    with patch.object(artchoice.kodi, "get_item_by_id", return_value=_item()), \
            patch.object(artchoice.kodi, "update_item", side_effect=update):
        assert artchoice.write_pick(db, _opened(), CHOSEN, "tmdb") == artchoice.PICKED
    assert seen[0]["locked"] is True
    assert seen[0]["written_fp"] == fingerprint(CHOSEN)


@pytest.mark.parametrize("state, expected", [
    (artchoice.MISSING, "smb://nas/movies/Heat/poster.jpg"),
    ("exists", "https://example.org/before.jpg"),
])
def test_missing_local_file_is_kept_even_when_ours(db, monkeypatch, state, expected):
    """A local file that no longer exists is always kept as the original,
    as the scan keeps it: MetaMender never writes a local path, so a matching
    fingerprint is only the record of a refill that found nothing."""
    local = "smb://nas/movies/Heat/poster.jpg"
    db.keep_original("movie", IDENT, "poster", "https://example.org/before.jpg")
    db.set_written_fp("movie", IDENT, "poster", fingerprint(local))
    db.commit()
    asked = []
    monkeypatch.setattr(artchoice, "local_art_state",
                        lambda path, media: asked.append((path, media)) or state)

    result, _ = _pick(db, item=_item(poster=local), opened=_opened(kodi_value=local))

    assert result == artchoice.PICKED
    assert asked == [(local, "/movies/Heat.mkv")]
    assert db.get_keep("movie", IDENT)["poster"]["original"] == expected


# ---------------------------------------------------------------------------
# choose_image: the Choose image button from open to write
# ---------------------------------------------------------------------------

_PICK_STRINGS = {
    32344: "A scan is already running", 32345: "Item not found", 32719: "Poster",
    32733: "{} · Season {}", 32797: "Looking up images...",
    32573: "{} ({} votes)", 32624: "{} · {}", 32789: "Listed twice",
    32798: "image changed", 32799: "not saved", 32800: "Kodi refused",
    32801: "cannot be used", 32803: "No images", 32805: "no ids", 32814: "{} images from {}",
    32818: "went wrong", 32819: "not tracked", 32825: "Undecided",
}
POSTER_ROW = DetailRow("poster", "Poster", "art", "", "Poster", [("", "x")],
                       ("choose",), image=NOW)


def _chosen_row(url=CHOSEN, provider="tmdb"):
    return PickerRow(url, url, provider, "nl", "Dutch", "7.0 (20 votes)", "", False, False)


class _Session:
    def __init__(self, media_type=MOVIE, kodi_id=7):
        self.media_type = media_type
        self.kodi_id = kodi_id


@pytest.fixture
def picker(db, db_path, monkeypatch):
    """choose_image with a real tracker and fake Kodi, sites, dialog and window."""
    state = {
        "item": _item(), "lock_free": True, "locked": False, "fetches": [],
        "windows": [], "notes": [], "row": _chosen_row(), "nfo": NO_NFO,
        "candidates": Candidates(
            SiteAnswer(SITE_OK, {"posters": [Poster(CHOSEN, "tmdb", "nl", (7.0, 20))]}),
            SiteAnswer(SITE_NONE, None), False),
        "dialog": MagicMock(), "updates": [], "toggles": frozenset({"posters", "movie_sets"}),
    }
    state["dialog"].iscanceled.return_value = False

    def acquire():
        if not state["lock_free"] or state["locked"]:
            return False
        state["locked"] = True
        return True

    def release():
        state["locked"] = False

    def fetch(*args, **kwargs):
        state["fetches"].append((args, kwargs))
        result = state["candidates"]
        if isinstance(result, Exception):
            raise result
        if callable(result):
            return result(kwargs.get("should_stop") or args[7])
        return result

    def window(view):
        state["windows"].append((view, state["locked"]))
        return state["row"]

    def update(kodi_id, media_type, title, **fields):
        state["updates"].append(fields)
        return True

    gui = MagicMock()
    gui.DialogProgress.return_value = state["dialog"]
    monkeypatch.setattr(artchoice, "xbmcgui", gui)
    monkeypatch.setattr(artchoice, "acquire_scan_lock", acquire)
    monkeypatch.setattr(artchoice, "release_scan_lock", release)
    monkeypatch.setattr(artchoice, "fetch_candidates", fetch)
    monkeypatch.setattr(artchoice, "show_picker_window", window)
    monkeypatch.setattr(artchoice, "notify", state["notes"].append)
    monkeypatch.setattr(artchoice, "lang", lambda i: _PICK_STRINGS.get(i, "#%d" % i))
    # Details' heading names a season, as the picker's heading does.
    monkeypatch.setattr(artchoice.details, "lang", lambda i: _PICK_STRINGS.get(i, "#%d" % i))
    monkeypatch.setattr(artchoice, "language_name", lambda code: {"nl": "Dutch"}.get(code, ""))
    monkeypatch.setattr(scan, "nfo_state", lambda kind, path: state["nfo"])
    monkeypatch.setattr(artchoice.kodi, "get_item_by_id",
                        lambda mt, kodi_id, art=False: dict(state["item"]))
    monkeypatch.setattr(artchoice.kodi, "update_item", update)
    monkeypatch.setattr(artchoice.details, "_get_db_path", lambda: db_path)
    monkeypatch.setattr(artchoice.details, "_load_settings", lambda: {
        "ui_language": "en-US", "tmdb_api_key": "key", "fanart_client_key": "",
    })
    monkeypatch.setattr(artchoice.details, "_load_libraries", lambda: LibraryConfig([Library(
        path="/movies/", label="Films", included=True, language="nl-NL",
        fallback_language="", toggles=state["toggles"])]))
    return state


def _choose(media_type=MOVIE, kodi_id=7, row=POSTER_ROW):
    return artchoice.choose_image(_Session(media_type, kodi_id), row)


def _table_rows(db_path):
    other = TrackerDB(db_path)
    try:
        return {table: other._conn.execute(
            "SELECT COUNT(*) FROM {}".format(table)).fetchone()[0]
            for table in ("field_keep", "field_status", "art_checks", "items")}
    finally:
        other.close()


def test_choose_writes_the_chosen_image(picker, db_path):
    with patch.object(artchoice, "log") as log:
        assert _choose() == artchoice.PICKED
    assert picker["updates"] == [{"poster": CHOSEN}]
    assert picker["notes"] == []
    assert not picker["locked"]
    assert _committed_keep(db_path)["locked"] is True
    events = [c.kwargs.get("event") for c in log.info.call_args_list]
    assert events[0] == "details.pick_open"
    assert log.info.call_args_list[0].kwargs["field"] == "poster"
    assert log.info.call_args_list[0].kwargs["media_type"] == "movie"


def test_choose_asks_the_sites_in_the_folder_language(picker):
    _choose()
    args, kwargs = picker["fetches"][0]
    call = dict(zip(("media_type", "ids", "field", "image_languages", "tmdb_language",
                     "api_key", "fanart_client_key", "should_stop"), args), **kwargs)
    assert call["media_type"] is MOVIE and call["field"] == "poster"
    assert call["ids"].tmdb == "949"
    assert call["image_languages"] == ("nl", "en")
    assert call["tmdb_language"] == "nl-NL"
    assert call["api_key"] == "key"


def test_the_window_shows_the_candidates_with_markers(picker):
    _choose()
    view, _locked = picker["windows"][0]
    rows = [row for group in view.groups for row in group.rows]
    assert [r.url for r in rows] == [CHOSEN]
    assert rows[0].pick
    assert view.heading == "Poster · Heat"


def test_gathering_the_inputs_writes_nothing(picker, db_path):
    picker["row"] = None
    before = _table_rows(db_path)
    picker["item"] = _item(poster="smb://nas/movies/Heat/poster.jpg")
    with patch.object(artchoice, "local_art_state", return_value=artchoice.MISSING):
        assert _choose() == artchoice.CANCELLED
    assert _table_rows(db_path) == before


def test_a_scan_running_at_open_fetches_nothing(picker):
    picker["lock_free"] = False
    with patch.object(artchoice, "log") as log:
        assert _choose() == artchoice.SCAN_RUNNING
    assert picker["fetches"] == [] and picker["windows"] == []
    assert picker["notes"] == ["A scan is already running"]
    assert log.info.call_args.kwargs["event"] == "details.locked"


def test_the_scan_lock_is_not_held_while_the_window_is_open(picker):
    _choose()
    assert picker["windows"][0][1] is False


def test_cancel_during_the_fetch_opens_no_window(picker):
    def cancelled(should_stop):
        picker["dialog"].iscanceled.return_value = True
        assert should_stop()
        return Candidates(SiteAnswer(SITE_NONE, None), SiteAnswer(SITE_NONE, None), True)

    picker["candidates"] = cancelled
    assert _choose() == artchoice.CANCELLED
    assert picker["windows"] == [] and picker["updates"] == []
    assert not picker["locked"]
    picker["dialog"].close.assert_called_once()


def test_kodi_shutting_down_stops_the_fetch(picker, monkeypatch):
    seen = []
    shutting_down = [False]

    class Aborting:
        def abortRequested(self):
            return shutting_down[0]

    monkeypatch.setattr(artchoice.xbmc, "Monitor", Aborting)

    def stopped(should_stop):
        shutting_down[0] = True
        seen.append(should_stop())
        return Candidates(SiteAnswer(SITE_NONE, None), SiteAnswer(SITE_NONE, None), True)

    picker["candidates"] = stopped
    assert _choose() == artchoice.CANCELLED
    assert seen == [True] and picker["windows"] == []


def test_a_scan_running_at_use_writes_nothing(picker, db_path):
    def window(view):
        picker["lock_free"] = False
        return picker["row"]

    with patch.object(artchoice, "show_picker_window", window), \
            patch.object(artchoice, "log") as log:
        assert _choose() == artchoice.SCAN_RUNNING
    assert picker["updates"] == []
    assert _committed_keep(db_path) is None
    assert log.info.call_args.kwargs["event"] == "details.locked"
    assert picker["notes"] == ["A scan is already running"]


def test_closing_the_window_writes_nothing(picker):
    picker["row"] = None
    assert _choose() == artchoice.CANCELLED
    assert picker["updates"] == [] and picker["notes"] == []


def test_a_fetch_error_is_logged_told_and_closes_the_dialog(picker):
    picker["candidates"] = RuntimeError("boom")
    with patch.object(artchoice, "log") as log:
        assert _choose() == artchoice.SAVE_FAILED
    assert log.exception.call_args.kwargs["event"] == "details.error"
    assert log.exception.call_args.kwargs["field"] == "poster"
    assert picker["notes"] == ["went wrong"]
    picker["dialog"].close.assert_called_once()
    assert picker["windows"] == [] and not picker["locked"]


def test_an_error_in_the_write_releases_the_lock(picker, monkeypatch):
    monkeypatch.setattr(artchoice, "write_pick", MagicMock(side_effect=sqlite3.OperationalError))
    closed = []
    monkeypatch.setattr(TrackerDB, "close", lambda self: closed.append(self))
    assert _choose() == artchoice.SAVE_FAILED
    assert not picker["locked"]
    assert closed
    assert picker["notes"] == ["went wrong"]


def test_a_message_from_the_model_opens_no_window(picker):
    picker["candidates"] = Candidates(
        SiteAnswer(SITE_NONE, None), SiteAnswer(SITE_NONE, None), False)
    assert _choose() == artchoice.CANCELLED
    assert picker["windows"] == []
    assert picker["notes"] == ["No images"]


def test_an_item_without_ids_fetches_nothing(picker):
    picker["item"] = _item(uniqueid={})
    assert _choose() == artchoice.CANCELLED
    assert picker["fetches"] == [] and picker["windows"] == []
    assert picker["notes"] == ["no ids"]


def test_an_item_without_a_tracker_key_is_refused_at_open(picker, monkeypatch):
    monkeypatch.setattr(artchoice.details, "_read_identity",
                        lambda *args, **kwargs: ("", "", details.ENTRY_OWN))
    assert _choose() == artchoice.NO_IDENTITY
    assert picker["fetches"] == [] and picker["windows"] == []
    assert picker["notes"] == ["not tracked"]


@pytest.mark.parametrize("outcome, note", [
    (artchoice.CHANGED, "image changed"),
    (artchoice.NOT_USABLE, "cannot be used"),
    (artchoice.SAVE_FAILED, "not saved"),
    (artchoice.KODI_REFUSED, "Kodi refused"),
    (artchoice.NO_IDENTITY, "not tracked"),
    (artchoice.PICKED, None),
])
def test_each_outcome_is_told(picker, monkeypatch, outcome, note):
    monkeypatch.setattr(artchoice, "write_pick", lambda *args: outcome)
    assert _choose() == outcome
    assert picker["notes"] == ([note] if note else [])


@pytest.mark.parametrize("nfo, verdict_note", [
    (NFO, "#32812"),
    (UNREACHABLE, "#32813"),
])
def test_the_nfo_state_reaches_the_view(picker, nfo, verdict_note):
    picker["nfo"] = nfo
    _choose()
    view, _locked = picker["windows"][0]
    assert verdict_note in view.notes


def test_a_locked_slot_shows_no_pick(picker, db):
    db.set_locked("movie", IDENT, "poster", True)
    db.commit()
    _choose()
    view, _locked = picker["windows"][0]
    assert "#32809" in view.notes
    assert not any(r.pick for g in view.groups for r in g.rows)


def test_a_season_is_read_through_its_show(picker, db, monkeypatch, kodi_shows):
    set_kodi_shows({5: "250000"}, "Het gouden uur")
    db.upsert_item("tvshow", "tmdb:250000", "Het gouden uur", kodi_id=5, tmdb_id="250000",
                   tvdb_id="81189")
    db.commit()
    items = {SEASON: SEASON_ITEM, TVSHOW: SHOW_ITEM}
    monkeypatch.setattr(artchoice.kodi, "get_item_by_id",
                        lambda mt, kodi_id, art=False: dict(items[mt]))
    asked = {}
    monkeypatch.setattr(artchoice.kodi, "get_seasons_for_scan", lambda show_id_map, tvshowid:
                        asked.setdefault("seasons", tvshowid) and [
                            {"season": 1, "show_seasons": [1, 2]},
                            {"season": 2, "show_seasons": [1, 2, 3]}])
    monkeypatch.setattr(scan, "nfo_state",
                        lambda kind, path: asked.setdefault("nfo", (kind, path)) and NO_NFO)
    monkeypatch.setattr(artchoice, "season_tie_break_for", lambda answer, season, seasons:
                        asked.setdefault("tie", (answer, season, seasons)) and (lambda p: 0))
    fanart_answer = {"seasons": {2: []}}
    # The show folder is in no library: Kodi's language (en-US) is asked.
    picker["candidates"] = Candidates(
        SiteAnswer(SITE_OK, {"posters": [Poster(CHOSEN, "tmdb", "en", (7.0, 20))]}),
        SiteAnswer(SITE_OK, fanart_answer), False)
    picker["row"] = None
    assert _choose(SEASON, 30) == artchoice.CANCELLED
    args, _kwargs = picker["fetches"][0]
    assert args[3] == ("en",)
    assert args[1].tmdb == "250000" and args[1].tvdb == "81189" and args[1].season == 2
    assert asked["seasons"] == 5
    assert asked["nfo"] == ("tvshow", "/series/Het gouden uur/")
    assert asked["tie"] == (fanart_answer, 2, [1, 2, 3])
    assert picker["notes"] == []
    view, _locked = picker["windows"][0]
    assert view.heading == "Poster · Het gouden uur · Season 2"


def test_show_seasons_unknown_when_kodi_fails(monkeypatch):
    def fail(show_id_map, tvshowid):
        raise artchoice.KodiQueryError("no answer")

    monkeypatch.setattr(artchoice.kodi, "get_seasons_for_scan", fail)
    assert artchoice._show_seasons({"tvshowid": 5, "season": 2}) == []


def test_a_set_is_read_through_its_planning(picker, monkeypatch):
    def enrich(tracker, libs, item, setid):
        item.update(file="/movies/Heat.mkv", collection_id="10",
                    member_files=("/movies/Heat.mkv",))
        return "tmdb:10", "tmdb:10"

    asked = []
    monkeypatch.setattr(artchoice.details, "_enrich_set", enrich)
    monkeypatch.setattr(scan, "set_nfo_state", lambda files: asked.append(files) or NO_NFO)
    picker["item"] = {"setid": 3, "title": "Heat Collection", "poster": NOW}
    picker["row"] = None
    assert _choose(SET, 3) == artchoice.CANCELLED
    assert asked == [("/movies/Heat.mkv",)]
    args, _kwargs = picker["fetches"][0]
    assert args[1].tmdb == "10"


def test_an_art_type_the_library_does_not_tick_has_no_pick(picker):
    picker["toggles"] = frozenset({"fanart"})
    picker["row"] = None
    _choose()
    view, _locked = picker["windows"][0]
    assert view.notes == ["#32817"]
    assert not any(r.pick for g in view.groups for r in g.rows)


@pytest.mark.parametrize("included, subfolders", [
    (False, ()),
    (True, ({"path": "/movies/", "enabled": False},)),
])
def test_an_excluded_library_or_folder_has_no_pick(picker, monkeypatch, included, subfolders):
    monkeypatch.setattr(artchoice.details, "_load_libraries", lambda: LibraryConfig([Library(
        path="/movies/", label="Films", included=included, language="nl-NL",
        fallback_language="", toggles=frozenset({"posters"}), subfolders=subfolders)]))
    picker["row"] = None
    _choose()
    assert "#32817" in picker["windows"][0][0].notes


def test_a_set_the_scan_leaves_alone_has_no_pick(picker, monkeypatch):
    def enrich(tracker, libs, item, setid):
        item.update(file="/movies/Heat.mkv", collection_id="10", member_files=())
        return "tmdb:10", ""

    monkeypatch.setattr(artchoice.details, "_enrich_set", enrich)
    picker["item"] = {"setid": 3, "title": "Heat Collection", "poster": NOW}
    picker["row"] = None
    _choose(SET, 3)
    view, _locked = picker["windows"][0]
    assert "#32817" in view.notes
    assert not any(r.pick for g in view.groups for r in g.rows)


def test_a_second_kodi_entry_is_refused_at_open(picker, monkeypatch):
    monkeypatch.setattr(artchoice.details, "_read_identity",
                        lambda *args, **kwargs: (IDENT, IDENT, details.ENTRY_SECOND))
    assert _choose() == artchoice.NO_IDENTITY
    assert picker["fetches"] == [] and picker["windows"] == []
    assert picker["notes"] == ["Listed twice"]


def test_an_undecided_entry_is_refused_at_open(picker, monkeypatch):
    monkeypatch.setattr(artchoice.details, "_read_identity",
                        lambda *args, **kwargs: (IDENT, IDENT, details.ENTRY_UNDECIDED))
    assert _choose() == artchoice.NO_IDENTITY
    assert picker["fetches"] == [] and picker["windows"] == []
    assert picker["notes"] == ["Undecided"]


def test_an_unknown_entry_state_is_refused_at_open(picker, monkeypatch):
    monkeypatch.setattr(artchoice.details, "_read_identity",
                        lambda *args, **kwargs: (IDENT, IDENT, "third"))
    assert _choose() == artchoice.NO_IDENTITY
    assert picker["fetches"] == [] and picker["windows"] == []
    assert picker["notes"] == ["Undecided"]


def test_a_gone_item_is_refused_at_open(picker):
    picker["item"] = {}
    assert _choose() == artchoice.CHANGED
    assert picker["fetches"] == [] and picker["notes"] == ["Item not found"]


def test_a_gone_set_is_refused_at_open(picker, monkeypatch):
    monkeypatch.setattr(artchoice.details, "_enrich_set", lambda *args: None)
    picker["item"] = {"setid": 3, "title": "Heat Collection", "poster": NOW}
    assert _choose(SET, 3) == artchoice.CHANGED
    assert picker["fetches"] == [] and picker["notes"] == ["Item not found"]


def test_the_dialog_is_up_while_the_share_is_read(picker, monkeypatch):
    seen = []
    monkeypatch.setattr(scan, "nfo_state", lambda kind, path: seen.append(
        picker["dialog"].create.called and not picker["dialog"].close.called) or NO_NFO)
    _choose()
    assert seen == [True]
    picker["dialog"].close.assert_called_once()


def test_cancel_while_the_share_is_read_opens_no_window(picker, monkeypatch):
    def slow_share(kind, path):
        picker["dialog"].iscanceled.return_value = True
        return NO_NFO

    monkeypatch.setattr(scan, "nfo_state", slow_share)
    assert _choose() == artchoice.CANCELLED
    assert picker["fetches"] == [] and picker["windows"] == []
    picker["dialog"].close.assert_called_once()
    assert not picker["locked"]


def test_the_tracker_is_closed_when_releasing_the_lock_raises(picker, monkeypatch):
    closed = []
    monkeypatch.setattr(TrackerDB, "close", lambda self: closed.append(self))
    monkeypatch.setattr(artchoice, "write_pick", lambda *args: artchoice.PICKED)

    def release():
        if picker["windows"]:
            raise RuntimeError("window property gone")
        picker["locked"] = False

    monkeypatch.setattr(artchoice, "release_scan_lock", release)
    assert _choose() == artchoice.SAVE_FAILED
    assert len(closed) >= 2  # the gather's tracker and the write's


# ---------------------------------------------------------------------------
# Episodes and seasons under the scan's show keys
# ---------------------------------------------------------------------------

EPISODE_ITEM = {
    "episodeid": 12, "tvshowid": 5, "title": "Pilot", "showtitle": "Show",
    "season": 1, "episode": 2, "file": "/series/Show/s01e02.mkv", "thumb": NOW,
    "uniqueid": {},
}
THUMB_ROW = DetailRow("thumb", "Thumb", "art", "", "Thumb", [("", "x")],
                      ("choose",), image=NOW)


def test_pick_on_an_untracked_episode_locks_under_the_scans_key(
        db, db_path, monkeypatch, kodi_shows):
    set_kodi_shows({5: "1"}, "Show")
    monkeypatch.setattr(artchoice.details, "_get_db_path", lambda: db_path)
    monkeypatch.setattr(artchoice.details, "_load_settings", lambda: {"ui_language": "en-US"})
    monkeypatch.setattr(artchoice.details, "_load_libraries", lambda: LibraryConfig([]))
    with patch.object(artchoice.kodi, "get_item_by_id",
                      side_effect=lambda mt, i, art=True: dict(EPISODE_ITEM)), \
            patch.object(artchoice.kodi, "update_item", return_value=True):
        target = artchoice._gather(EPISODE, 12, "thumb")
        assert target.opened.identity == target.opened.scan_identity == "tmdb:1/S01E02"
        assert artchoice.write_pick(db, target.opened, CHOSEN, "tmdb") == artchoice.PICKED
    assert db.get_keep("episode", "tmdb:1/S01E02")["thumb"]["locked"] is True
    # The next scan reads the same row.
    item = dict(EPISODE_ITEM, show_key="tmdb:1")
    contexts = load_show_contexts(db, [5])
    assert scan._resolve_identity(db, EPISODE, item, 12, contexts, {}).identity == \
        "tmdb:1/S01E02"


def test_pick_on_an_episode_whose_show_kodi_does_not_list_is_refused(
        picker, db_path, kodi_shows):
    set_kodi_shows({})
    picker["item"] = dict(EPISODE_ITEM)
    before = _table_rows(db_path)
    assert _choose(EPISODE, 12, THUMB_ROW) == artchoice.NO_IDENTITY
    assert picker["notes"] == ["not tracked"]
    assert picker["fetches"] == [] and picker["windows"] == []
    assert _table_rows(db_path) == before


def test_pick_on_an_episode_whose_show_cannot_be_read_fails(
        picker, db_path, monkeypatch):
    monkeypatch.setattr(artchoice.kodi, "get_show_ids", MagicMock(
        side_effect=artchoice.KodiQueryError("no answer")))
    picker["item"] = dict(EPISODE_ITEM)
    before = _table_rows(db_path)
    assert _choose(EPISODE, 12, THUMB_ROW) == artchoice.SAVE_FAILED
    assert picker["notes"] == ["went wrong"]
    assert picker["fetches"] == [] and picker["windows"] == []
    assert _table_rows(db_path) == before


def test_a_season_asks_for_the_show_tmdb_id_kodi_holds_now(
        picker, db, monkeypatch, kodi_shows):
    db.upsert_item("tvshow", "tmdb:99", "Het gouden uur", kodi_id=5, tmdb_id="99")
    db.commit()
    set_kodi_shows({5: "10"}, "Het gouden uur")
    items = {SEASON: SEASON_ITEM, TVSHOW: SHOW_ITEM}
    monkeypatch.setattr(artchoice.kodi, "get_item_by_id",
                        lambda mt, kodi_id, art=False: dict(items[mt]))
    monkeypatch.setattr(artchoice.kodi, "get_seasons_for_scan", lambda show_id_map, tvshowid: [])
    picker["row"] = None
    assert _choose(SEASON, 30) == artchoice.CANCELLED
    args, _kwargs = picker["fetches"][0]
    assert args[1].tmdb == "10" and args[1].season == 2


def test_a_pick_on_a_show_does_not_ask_for_its_newest_episode(picker, monkeypatch):
    """A key never depends on a show's age, so Choose image reads none."""
    newest = MagicMock(return_value={5: "2026-11-01"})
    monkeypatch.setattr(artchoice.kodi, "newest_episode_dates", newest)
    picker["item"] = dict(SHOW_ITEM, uniqueid={"tmdb": "250000"})
    _choose(TVSHOW, 5, POSTER_ROW)
    assert picker["fetches"]
    newest.assert_not_called()
