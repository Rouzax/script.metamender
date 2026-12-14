"""Tests for restoring an original value and unlocking a field."""
from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from resources.lib.data.libraries import Library, LibraryConfig
from resources.lib.data.media_types import MOVIE, SEASON, SET, TVSHOW
from resources.lib.data.tracker import REASON_LOCKED, TrackerDB
from resources.lib.engine.protect import fingerprint
from resources.lib.service import details
from resources.lib.service.actions import update_now as _REAL_UPDATE_NOW
from resources.lib.ui.details_model import long_date
from tests.conftest import set_kodi_shows

IDENT = "Heat (1995)"


@pytest.fixture
def db(tmp_path):
    tracker = TrackerDB(str(tmp_path / "backfill.db"))
    tracker.upsert_item("movie", IDENT, "Heat")
    yield tracker
    tracker.close()


def _setup(db, field, original, written):
    """An item whose `field` MetaMender replaced `original` with `written`."""
    db.keep_original("movie", IDENT, field, original)
    db.set_written_fp("movie", IDENT, field, fingerprint(written))
    db.commit()


def _run(db, field, current, *, write=True):
    item = {field: current, "title": "Heat"}
    with patch.object(details.kodi, "get_item_by_id", return_value=item), \
            patch.object(details.kodi, "update_item", return_value=write) as upd:
        result = details.restore_field(db, MOVIE, 7, IDENT, field)
    return result, upd


def test_restore_writes_the_original_and_locks(db):
    _setup(db, "plot", "old plot", "new plot")
    result, upd = _run(db, "plot", "new plot")
    assert result == "restored"
    upd.assert_called_once()
    # The title Kodi holds now, as update_item names the item in its log.
    assert upd.call_args.args[:3] == (7, MOVIE, "Heat")
    assert upd.call_args.kwargs["plot"] == "old plot"
    keep = db.get_keep("movie", IDENT)["plot"]
    assert keep["locked"] is True
    assert db.get_field_status_map("movie", IDENT)["plot"]["last_reason"] == REASON_LOCKED


def test_restore_refused_when_the_value_changed(db):
    _setup(db, "plot", "old plot", "new plot")
    result, upd = _run(db, "plot", "edited by the user")
    assert result == "changed"
    upd.assert_not_called()
    assert db.get_keep("movie", IDENT)["plot"]["locked"] is False


def test_restore_list_field_as_list_and_empty_as_empty(db):
    _setup(db, "genre", ["Drama", "Crime"], ["Action"])
    _setup(db, "tagline", "", "A tagline")
    result, upd = _run(db, "genre", ["Action"])
    assert result == "restored"
    assert upd.call_args.kwargs["genre"] == ["Drama", "Crime"]
    result, upd = _run(db, "tagline", "A tagline")
    assert result == "restored"
    assert upd.call_args.kwargs["tagline"] == ""


def test_ratings_are_never_restorable(db):
    for field in ("rating", "votes", "ratings"):
        _setup(db, field, 5.0, 7.0)
        keep = db.get_keep("movie", IDENT)
        assert details.can_restore(field, 7.0, {}, keep) is False
        result, upd = _run(db, field, 7.0)
        assert result == details.NOT_RESTORABLE
        upd.assert_not_called()
        assert db.get_keep("movie", IDENT)[field]["locked"] is False


def test_failed_write_does_not_lock(db):
    _setup(db, "plot", "old plot", "new plot")
    result, _ = _run(db, "plot", "new plot", write=False)
    assert result == "failed"
    assert db.get_keep("movie", IDENT)["plot"]["locked"] is False


def test_restore_after_reset_uses_written_value(db):
    db.keep_original("movie", IDENT, "plot", "old plot")
    db.commit()
    keep = db.get_keep("movie", IDENT)
    fs = {"written_value": fingerprint("new plot")}
    assert details.can_restore("plot", "new plot", fs, keep) is True
    assert details.can_restore("plot", "other", fs, keep) is False
    assert details.can_restore("plot", "new plot", {}, keep) is False


def test_no_restore_for_missing_local_original():
    """The kept original is a local file that no longer exists: putting the
    dead path back would only break the art again."""
    nl_poster = "https://image.tmdb.org/t/p/original/nl.jpg"
    fs = {"written_value": fingerprint(nl_poster)}
    local = {"poster": {"has_original": True, "original": "smb://h/p.jpg",
                        "written_fp": fingerprint(nl_poster)}}
    wrapped = {"poster": dict(local["poster"],
                              original="image://smb%3a%2f%2fh%2fp.jpg/")}
    web = {"poster": dict(local["poster"], original="https://example.org/p.jpg")}
    assert not details.can_restore("poster", nl_poster, fs, local)
    assert not details.can_restore("poster", nl_poster, fs, wrapped)
    assert details.can_restore("poster", nl_poster, fs, web)


def test_restore_offered_for_a_local_original_a_pick_replaced():
    """A pick keeps the image it replaced, an existing local file included:
    that file can come back. A scan never replaces an existing local file,
    so its kept local original is one that no longer exists."""
    picked = "https://image.tmdb.org/t/p/original/pick.jpg"
    keep = {"poster": {"has_original": True, "original": "smb://h/p.jpg",
                       "written_fp": fingerprint(picked)}}
    user = {"written_value": fingerprint(picked), "source": "tmdb:user"}
    scan = {"written_value": fingerprint(picked), "source": "tmdb"}
    assert details.can_restore("poster", picked, user, keep)
    assert not details.can_restore("poster", picked, scan, keep)


def _picked_over_local(db):
    picked = "https://image.tmdb.org/t/p/original/pick.jpg"
    db.set_locked("movie", IDENT, "poster", True)
    db.keep_original("movie", IDENT, "poster", "smb://h/Heat/poster.jpg")
    db.set_written_fp("movie", IDENT, "poster", fingerprint(picked))
    db.record_pick("movie", IDENT, "poster", fingerprint(picked), "tmdb:user")
    db.commit()
    return {"poster": picked, "title": "Heat", "file": "smb://h/Heat/Heat.mkv"}


def test_restore_puts_back_the_local_file_a_pick_replaced(db):
    item = _picked_over_local(db)
    with patch.object(details.kodi, "get_item_by_id", return_value=item), \
            patch.object(details, "local_art_state", return_value="exists") as state, \
            patch.object(details.kodi, "update_item", return_value=True) as upd:
        assert details.restore_field(db, MOVIE, 7, IDENT, "poster") == details.RESTORED
    state.assert_called_once_with("smb://h/Heat/poster.jpg", "smb://h/Heat/Heat.mkv")
    assert upd.call_args.kwargs["poster"] == "smb://h/Heat/poster.jpg"
    assert db.get_keep("movie", IDENT)["poster"]["locked"] is True


def test_restore_writes_nothing_when_the_local_original_is_gone(db):
    item = _picked_over_local(db)
    before = db.get_field_status_map("movie", IDENT)["poster"]
    with patch.object(details.kodi, "get_item_by_id", return_value=item), \
            patch.object(details, "local_art_state", return_value="missing"), \
            patch.object(details.kodi, "update_item", return_value=True) as upd:
        result = details.restore_field(db, MOVIE, 7, IDENT, "poster")
    assert result == details.ORIGINAL_GONE
    upd.assert_not_called()
    assert db.get_keep("movie", IDENT)["poster"]["locked"] is True
    assert db.get_field_status_map("movie", IDENT)["poster"] == before


def test_restore_of_web_art_does_not_check_files(db):
    _setup(db, "poster", "https://example.org/p.jpg",
           "https://image.tmdb.org/t/p/original/new.jpg")
    with patch.object(details, "local_art_state") as state:
        result, _ = _run(db, "poster", "https://image.tmdb.org/t/p/original/new.jpg")
    assert result == details.RESTORED
    state.assert_not_called()


def test_no_original_is_not_restorable(db):
    db.set_written_fp("movie", IDENT, "plot", fingerprint("new plot"))
    db.commit()
    keep = db.get_keep("movie", IDENT)
    assert details.can_restore("plot", "new plot", {}, keep) is False


def test_restore_commits_the_lock_before_writing_kodi(db, tmp_path):
    """A scan that starts after the Kodi write must already see the lock."""
    _setup(db, "plot", "old plot", "new plot")
    seen = []

    def kodi_write(*args, **kwargs):
        other = TrackerDB(str(tmp_path / "backfill.db"))
        seen.append(other.get_keep("movie", IDENT)["plot"]["locked"])
        other.close()
        return True

    with patch.object(details.kodi, "get_item_by_id", return_value={"plot": "new plot"}), \
            patch.object(details.kodi, "update_item", side_effect=kodi_write):
        assert details.restore_field(db, MOVIE, 7, IDENT, "plot") == "restored"
    assert seen == [True]


def test_restore_lock_not_saved_writes_nothing(db):
    _setup(db, "plot", "old plot", "new plot")
    with patch.object(db, "set_locked", return_value=False):
        result, upd = _run(db, "plot", "new plot")
    assert result == details.LOCK_FAILED
    upd.assert_not_called()


def test_restore_lock_commit_failure_writes_nothing(db):
    _setup(db, "plot", "old plot", "new plot")
    with patch.object(db, "commit", side_effect=sqlite3.OperationalError("database is locked")):
        result, upd = _run(db, "plot", "new plot")
    assert result == details.LOCK_FAILED
    upd.assert_not_called()


def test_failed_write_keeps_an_earlier_lock(db):
    _setup(db, "plot", "old plot", "new plot")
    db.set_locked("movie", IDENT, "plot", True)
    db.commit()
    result, _ = _run(db, "plot", "new plot", write=False)
    assert result == "failed"
    assert db.get_keep("movie", IDENT)["plot"]["locked"] is True


def _episode_rows(tracker):
    return [tuple(r) for r in tracker._conn.execute(
        "SELECT identity, kodi_id FROM items WHERE media_type = 'episode' ORDER BY identity")]


def test_restore_show_title_leaves_the_episode_rows_alone(tmp_path):
    """Episodes are keyed on their show's ids: a restored show title moves
    no episode row, and the restore is the plain one."""
    tracker = TrackerDB(str(tmp_path / "backfill.db"))
    tracker.upsert_item("tvshow", "tmdb:1", "Kwak")
    tracker.keep_original("tvshow", "tmdb:1", "title", "Alfred J. Kwak")
    tracker.set_written_fp("tvshow", "tmdb:1", "title", fingerprint("Alfred Jodocus Kwak"))
    for identity in ("tmdb:1/S01E01", "Alfred Jodocus Kwak S01E02"):
        tracker.upsert_item("episode", identity, kodi_id=3)
        tracker.set_locked("episode", identity, "plot", True)
    tracker.commit()
    before = _episode_rows(tracker)
    with patch.object(details.kodi, "get_item_by_id",
                      return_value={"title": "Alfred Jodocus Kwak"}), \
            patch.object(details.kodi, "update_item", return_value=True) as upd:
        assert details.restore_field(tracker, TVSHOW, 5, "tmdb:1", "title") == details.RESTORED
    assert upd.call_args.kwargs == {"title": "Alfred J. Kwak"}
    assert _episode_rows(tracker) == before
    assert tracker.get_keep("episode", "Alfred Jodocus Kwak S01E02")["plot"]["locked"] is True
    assert tracker.get_keep("tvshow", "tmdb:1")["title"]["locked"] is True
    tracker.close()


def test_restore_refused_show_title_keeps_the_episode_rows(tmp_path):
    tracker = TrackerDB(str(tmp_path / "backfill.db"))
    tracker.upsert_item("tvshow", "tmdb:1", "Kwak")
    tracker.keep_original("tvshow", "tmdb:1", "title", "Alfred J. Kwak")
    tracker.set_written_fp("tvshow", "tmdb:1", "title", fingerprint("Alfred Jodocus Kwak"))
    tracker.upsert_item("episode", "Alfred Jodocus Kwak S01E01", kodi_id=3)
    tracker.commit()
    with patch.object(details.kodi, "get_item_by_id",
                      return_value={"title": "Alfred Jodocus Kwak"}), \
            patch.object(details.kodi, "update_item", return_value=False):
        assert details.restore_field(tracker, TVSHOW, 5, "tmdb:1", "title") == "failed"
    assert tracker.get_item("episode", "Alfred Jodocus Kwak S01E01") is not None
    tracker.close()


def test_unlock(db):
    db.set_locked("movie", IDENT, "plot", True)
    db.commit()
    assert details.unlock_field(db, MOVIE, IDENT, "plot") is True
    assert db.get_keep("movie", IDENT)["plot"]["locked"] is False


def test_unlock_failure_is_reported_not_logged_as_done(db):
    db.set_locked("movie", IDENT, "plot", True)
    db.commit()
    with patch.object(db, "set_locked", return_value=False), \
            patch.object(details, "log") as log:
        assert details.unlock_field(db, MOVIE, IDENT, "plot") is False
    assert "details.unlocked" not in [c.kwargs.get("event") for c in log.info.call_args_list]
    assert db.get_keep("movie", IDENT)["plot"]["locked"] is True


# ---------------------------------------------------------------------------
# open_details and the window's session
# ---------------------------------------------------------------------------

_PO = (Path(__file__).resolve().parent.parent
       / "resources/language/resource.language.en_gb/strings.po").read_text()
_PO_STRINGS = {int(k): v for k, v in re.findall(r'msgctxt "#(\d+)"\nmsgid "(.*)"', _PO)}

_LANG = {
    32342: "Cannot update this item type",
    32343: "Invalid item",
    32344: "A scan is already running",
    32345: "Item not found",
    32585: "{} · Season {}, episode {}",
    32590: _PO_STRINGS[32590],
    32591: "Kodi did not accept the restore.",
    32592: "Could not read this item's details.",
    32595: _PO_STRINGS[32595],
    32596: _PO_STRINGS[32596],
}

MOVIE_ITEM = {
    "movieid": 7, "title": "Heat", "file": "/movies/Heat.mkv",
    "uniqueid": {"tmdb": "949"}, "plot": "new plot", "genre": ["Crime"],
}
EPISODE_ITEM = {
    "episodeid": 12, "tvshowid": 5, "title": "Amsterdam Centraal",
    "showtitle": "Het gouden uur", "season": 1, "episode": 1,
    "file": "/series/Het gouden uur/s01e01.mkv", "plot": "Agenten", "uniqueid": {},
}
SHOW_ITEM = {
    "tvshowid": 5, "title": "Het gouden uur", "file": "/series/Het gouden uur/",
    "uniqueid": {"tmdb": "250000"}, "plot": "Show plot",
}


@pytest.fixture
def opened(tmp_path, monkeypatch, kodi_shows):
    """open_details with a real tracker, fake Kodi, settings and window. Kodi
    lists show 5 with SHOW_ITEM's ids (kodi_shows)."""
    db_path = str(tmp_path / "backfill.db")
    items = {7: MOVIE_ITEM, 12: EPISODE_ITEM, 5: SHOW_ITEM}
    set_kodi_shows({5: "250000"}, "Het gouden uur")
    shown = []
    notes = []
    calls = {"update_now": [], "acquire": 0, "release": 0}
    opened_settings = {
        "toggles": frozenset({"plots", "episode_titles", "main_titles", "details",
                              "certifications"}),
        "cert_country": "NL",
    }

    def libraries(path):
        def lib(folder, language, label=""):
            return Library(path=folder, label=label, included=True, language=language,
                           fallback_language="", toggles=opened_settings["toggles"])
        return LibraryConfig([lib("/movies/", "", "Films"), lib("/series/", "nl-NL")])

    def get_item(media_type, kodi_id):
        item = items.get(kodi_id)
        return dict(item) if item else None

    def lookup_item(media_type, kodi_id, art=False):
        # Answers from whatever get_item_by_id a test sets up; an item it
        # does not have is gone.
        item = details.kodi.get_item_by_id(media_type, kodi_id)
        return (details.kodi.ITEM_FOUND, item) if item else (details.kodi.ITEM_GONE, None)

    def acquire():
        calls["acquire"] += 1
        return calls.get("lock_free", True)

    def release():
        calls["release"] += 1

    monkeypatch.setattr(details, "lang", lambda i: _LANG.get(i, _PO_STRINGS.get(i, "")))
    from resources.lib.ui import details_model
    monkeypatch.setattr(details_model, "lang", lambda i: _PO_STRINGS.get(i, ""))
    monkeypatch.setattr(details, "notify", notes.append)
    monkeypatch.setattr(details.kodi, "get_item_by_id", get_item)
    monkeypatch.setattr(details.kodi, "lookup_item", lookup_item)
    monkeypatch.setattr(details.kodi, "file_runtime",
                        lambda media_type, kodi_id: calls.get("file_runtime"))
    monkeypatch.setattr(details, "_get_db_path", lambda: db_path)
    monkeypatch.setattr(details, "_get_sources_config_path", lambda: str(tmp_path / "s.json"))
    monkeypatch.setattr(details, "load_libraries", libraries)
    monkeypatch.setattr(details, "resolve_country",
                        lambda lib, ui: opened_settings["cert_country"])
    monkeypatch.setattr(details, "_load_settings", lambda: {
        "stale_threshold_days": 365, "ui_language": "en-US",
    })
    monkeypatch.setattr(details, "language_name", lambda code: {"nl-NL": "Dutch"}.get(code, code))
    monkeypatch.setattr(details, "_init_logging", lambda: None)
    monkeypatch.setattr(details, "acquire_scan_lock", acquire)
    monkeypatch.setattr(details, "release_scan_lock", release)
    monkeypatch.setattr(details.actions, "update_now",
                        lambda dbtype, dbid: calls["update_now"].append((dbtype, dbid)))
    from resources.lib.ui import details_window
    monkeypatch.setattr(details_window, "show_details_window",
                        lambda session, view: shown.append((session, view)))
    return {"db_path": db_path, "shown": shown, "notes": notes, "calls": calls,
            "settings": opened_settings, "shows": kodi_shows}


def _keys(view):
    return [r.key for r in view.rows]


def test_open_details_movie_shows_its_rows_and_writes_nothing(opened):
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.keep_original("movie", "tmdb:949", "plot", "old plot")
    tracker.set_written_fp("movie", "tmdb:949", "plot", fingerprint("new plot"))
    tracker.commit()
    before = tracker._conn.execute("SELECT COUNT(*) FROM field_status").fetchone()[0]
    tracker.close()

    details.open_details("movie", "7")

    session, view = opened["shown"][0]
    assert view.heading == "Heat"
    assert view.sub.startswith("No folder language")
    assert _keys(view)[0] == "ids"
    assert set(_keys(view)) == {"ids", "plot", "title", "genre", "studio", "country",
                                "runtime", "mpaa"}
    assert next(r for r in view.rows if r.key == "plot").actions == ("restore",)
    assert session.identity == "tmdb:949"
    assert opened["notes"] == []
    tracker = TrackerDB(opened["db_path"])
    assert tracker._conn.execute("SELECT COUNT(*) FROM field_status").fetchone()[0] == before
    tracker.close()


def test_open_details_runtime_is_the_file_length_kodi_shows(opened):
    opened["calls"]["file_runtime"] = 3424
    details.open_details("movie", "7")
    _session, view = opened["shown"][0]
    runtime = next(r for r in view.rows if r.key == "runtime")
    assert dict(runtime.lines)[""] == "57 min"
    assert runtime.group == "left"


def test_open_details_episode_heading_and_folder_language(opened):
    details.open_details("episode", "12")
    session, view = opened["shown"][0]
    assert view.heading == "Het gouden uur · Season 1, episode 1"
    assert view.sub.startswith("Dutch folder")
    # Episodes have no certification; an episode title is managed as "title".
    assert set(_keys(view)) == {"ids", "plot", "title", "runtime", "firstaired"}
    # The key the scan uses: the show's best id, not its title.
    assert session.identity == "tmdb:250000/S01E01"
    session.update_now()
    assert opened["calls"]["update_now"] == [("episode", "12")]


def test_open_details_tvshow_update_now_opens_the_show_refresh(opened):
    details.open_details("tvshow", "5")
    session, view = opened["shown"][0]
    assert view.heading == "Het gouden uur"
    assert "mpaa" in _keys(view)
    session.update_now()
    assert opened["calls"]["update_now"] == [("tvshow", "5")]


def test_open_details_unsupported_type_says_so(opened):
    details.open_details("collection", "3")
    assert opened["shown"] == []
    assert opened["notes"] == ["Cannot update this item type"]


def test_open_details_invalid_or_missing_item(opened):
    details.open_details("movie", "abc")
    details.open_details("movie", "99")
    assert opened["shown"] == []
    assert opened["notes"] == ["Invalid item", "Item not found"]


def test_duplicate_item_reads_its_own_row(opened, monkeypatch):
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    own = "tmdb:949|/movies/Heat (copy).mkv"
    tracker.upsert_item("movie", own, "Heat", kodi_id=8)
    tracker.commit()
    tracker.close()
    copy = dict(MOVIE_ITEM, movieid=8, file="/movies/Heat (copy).mkv")
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(copy) if i == 8 else dict(MOVIE_ITEM))
    details.open_details("movie", "8")
    session, _ = opened["shown"][0]
    assert session.identity == own


def _second_entry(opened, monkeypatch, own_row_holder=None):
    """Kodi lists Heat's file twice, as movie 7 (which holds the row, with a
    restorable plot) and movie 8. With ``own_row_holder``, the plain row is
    another file's and 7 holds Heat's ``<identity>|<file>`` row."""
    identity = "tmdb:949"
    tracker = TrackerDB(opened["db_path"])
    if own_row_holder is not None:
        tracker.upsert_item("movie", identity, "Heat", kodi_id=own_row_holder)
        identity = "tmdb:949|/movies/Heat.mkv"
    tracker.upsert_item("movie", identity, "Heat", kodi_id=7)
    tracker.keep_original("movie", identity, "plot", "old plot")
    tracker.set_written_fp("movie", identity, "plot", fingerprint("new plot"))
    tracker.commit()
    tracker.close()
    entries = {7: MOVIE_ITEM, 8: dict(MOVIE_ITEM, movieid=8),
               40: dict(MOVIE_ITEM, movieid=40, file="/movies/Heat (copy).mkv")}
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(entries[i]) if i in entries else None)
    return identity


@pytest.mark.parametrize("own_row_holder", [None, 40], ids=["plain_row", "file_row"])
def test_details_on_the_second_entry_of_a_file_is_read_only(
        opened, monkeypatch, own_row_holder):
    _second_entry(opened, monkeypatch, own_row_holder)

    details.open_details("movie", "8")

    session, view = opened["shown"][0]
    assert [r.key for r in view.rows if r.actions] == []
    assert ("", _PO_STRINGS[32789]) in view.rows[0].lines
    with patch.object(details.kodi, "update_item", return_value=True) as upd:
        for row in view.rows:
            for action in row.actions:
                session.run_action(row, action)
    upd.assert_not_called()
    assert opened["calls"]["acquire"] == 0


@pytest.mark.parametrize("own_row_holder", [None, 40], ids=["plain_row", "file_row"])
def test_details_on_the_entry_that_holds_the_row_is_unchanged(
        opened, monkeypatch, own_row_holder):
    identity = _second_entry(opened, monkeypatch, own_row_holder)

    details.open_details("movie", "7")

    session, view = opened["shown"][0]
    assert session.identity == identity
    assert next(r for r in view.rows if r.key == "plot").actions == ("restore",)
    assert ("", _PO_STRINGS[32789]) not in view.rows[0].lines


def test_details_whose_row_holder_is_gone_reads_the_row_without_a_warning(
        opened, monkeypatch):
    """Kodi re-added the movie: the row's recorded entry is gone, an answer
    Details expects, so it is not asked through the call that warns."""
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=6)
    tracker.commit()
    tracker.close()
    asked = []
    real = details.kodi.get_item_by_id
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: asked.append(i) or real(mt, i))
    monkeypatch.setattr(details.kodi, "lookup_item",
                        lambda mt, i, art=False: ((details.kodi.ITEM_GONE, None) if i == 6
                                                  else (details.kodi.ITEM_FOUND, real(mt, i))))

    details.open_details("movie", "7")

    session, view = opened["shown"][0]
    assert session.identity == "tmdb:949"
    assert 6 not in asked
    assert ("", _PO_STRINGS[32789]) not in view.rows[0].lines


def test_details_when_kodi_does_not_answer_about_the_holder_shows_the_row(
        opened, monkeypatch):
    _second_entry(opened, monkeypatch)
    monkeypatch.setattr(details.kodi, "lookup_item",
                        lambda mt, i, art=False: (details.kodi.ITEM_FAILED, None))
    before = _all_rows(opened["db_path"])

    details.open_details("movie", "8")

    session, view = opened["shown"][0]
    assert session.identity == "tmdb:949"
    assert ("", _PO_STRINGS[32789]) not in view.rows[0].lines
    assert ("", _PO_STRINGS[32825]) in view.rows[0].lines
    assert all(r.actions == () for r in view.rows[1:])
    assert _all_rows(opened["db_path"]) == before


@pytest.mark.parametrize("state", ["second", "undecided"])
@pytest.mark.parametrize("field", ["plot", "genre", "studio"],
                         ids=["restore", "unlock", "keep"])
def test_action_on_an_entry_that_is_no_longer_its_own_writes_nothing(
        opened, monkeypatch, field, state):
    """The window opened on movie 7 as the row's own entry; before the press
    the row came to record movie 8, the same file. A press on 7 then writes
    nothing and says Kodi could not tell whose the row is; the reload that
    follows shows the rows read-only."""
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.keep_original("movie", "tmdb:949", "plot", "old plot")
    tracker.set_written_fp("movie", "tmdb:949", "plot", fingerprint("new plot"))
    tracker.set_locked("movie", "tmdb:949", "genre", True)
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    row = next(r for r in view.rows if r.key == field)
    assert row.actions == ({"plot": "restore", "genre": "unlock",
                            "studio": "keep"}[field],)
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", kodi_id=8)
    tracker.commit()
    tracker.close()
    entries = {7: MOVIE_ITEM, 8: dict(MOVIE_ITEM, movieid=8)}
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(entries[i]) if i in entries else None)
    if state == "undecided":
        monkeypatch.setattr(details.kodi, "lookup_item",
                            lambda mt, i, art=False: (details.kodi.ITEM_FAILED, None))
    before = _all_rows(opened["db_path"])

    with patch.object(details.kodi, "update_item", return_value=True) as upd:
        session.run_action(row, row.actions[0])

    upd.assert_not_called()
    assert opened["notes"] == [_PO_STRINGS[32789 if state == "second" else 32825]]
    assert _all_rows(opened["db_path"]) == before
    assert opened["calls"]["acquire"] == 1 and opened["calls"]["release"] == 1
    assert all(r.actions == () for r in session.reload().rows[1:])


def _restore_unlock_keep(opened):
    """Movie 7 holds the row, with a restorable plot, a locked genre and a
    studio to keep; the window is open on it. Returns the session and the
    rows by field."""
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.keep_original("movie", "tmdb:949", "plot", "old plot")
    tracker.set_written_fp("movie", "tmdb:949", "plot", fingerprint("new plot"))
    tracker.set_locked("movie", "tmdb:949", "genre", True)
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    return session, {r.key: r for r in view.rows}


@pytest.mark.parametrize("field", ["plot", "genre", "studio"],
                         ids=["restore", "unlock", "keep"])
def test_action_when_kodi_does_not_answer_about_the_item_writes_nothing(
        opened, monkeypatch, field):
    session, rows = _restore_unlock_keep(opened)
    monkeypatch.setattr(details.kodi, "lookup_item",
                        lambda mt, i, art=False: (details.kodi.ITEM_FAILED, None))
    before = _all_rows(opened["db_path"])

    with patch.object(details.kodi, "update_item", return_value=True) as upd:
        session.run_action(rows[field], rows[field].actions[0])

    upd.assert_not_called()
    assert opened["notes"] == [_PO_STRINGS[32825]]
    assert _all_rows(opened["db_path"]) == before
    assert opened["calls"]["release"] == 1


@pytest.mark.parametrize("field", ["genre", "studio"], ids=["unlock", "keep"])
def test_lock_action_after_the_item_resolves_to_another_key_writes_nothing(
        opened, monkeypatch, field):
    """At the press the item's rows are found under another key than the
    window read (its file-qualified row now exists), while the old row is
    still there: nothing is written under the old key and the window
    reloads."""
    session, rows = _restore_unlock_keep(opened)
    own = "tmdb:949|/movies/Heat.mkv"
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", own, "Heat", kodi_id=7)
    tracker.upsert_item("movie", "tmdb:949", kodi_id=8)
    tracker.commit()
    tracker.close()
    entries = {7: MOVIE_ITEM, 8: dict(MOVIE_ITEM, movieid=8, file="/movies/Heat (copy).mkv")}
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(entries[i]) if i in entries else None)
    before = _all_rows(opened["db_path"])

    session.run_action(rows[field], rows[field].actions[0])

    assert opened["notes"] == [_PO_STRINGS[32821]]
    assert _all_rows(opened["db_path"]) == before
    session.reload()
    assert session.identity == own


def test_restore_after_the_item_resolves_to_another_key_writes_nothing(
        opened, monkeypatch):
    session, rows = _restore_unlock_keep(opened)
    own = "tmdb:949|/movies/Heat.mkv"
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", own, "Heat", kodi_id=7)
    tracker.upsert_item("movie", "tmdb:949", kodi_id=8)
    tracker.commit()
    tracker.close()
    entries = {7: MOVIE_ITEM, 8: dict(MOVIE_ITEM, movieid=8, file="/movies/Heat (copy).mkv")}
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(entries[i]) if i in entries else None)
    before = _all_rows(opened["db_path"])

    with patch.object(details.kodi, "update_item", return_value=True) as upd:
        session.run_action(rows["plot"], rows["plot"].actions[0])

    upd.assert_not_called()
    assert opened["notes"] == [_PO_STRINGS[32590]]
    assert _all_rows(opened["db_path"]) == before


def _restorable(opened):
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.keep_original("movie", "tmdb:949", "plot", "old plot")
    tracker.set_written_fp("movie", "tmdb:949", "plot", fingerprint("new plot"))
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    return session, next(r for r in view.rows if r.key == "plot")


def test_session_restore_takes_the_scan_lock(opened):
    session, row = _restorable(opened)
    with patch.object(details.kodi, "update_item", return_value=True) as upd:
        session.run_action(row, row.actions[0])
    assert upd.call_args.kwargs["plot"] == "old plot"
    assert opened["calls"]["acquire"] == 1 and opened["calls"]["release"] == 1
    tracker = TrackerDB(opened["db_path"])
    assert tracker.get_keep("movie", "tmdb:949")["plot"]["locked"] is True
    tracker.close()
    assert opened["notes"] == []


def test_session_restore_changed_value_tells_the_user(opened):
    session, row = _restorable(opened)
    edited = dict(MOVIE_ITEM, plot="edited")
    with patch.object(details.kodi, "get_item_by_id", return_value=edited), \
            patch.object(details.kodi, "update_item") as upd:
        session.run_action(row, row.actions[0])
    upd.assert_not_called()
    assert opened["notes"] == [_LANG[32590]]


def test_session_restore_while_a_scan_runs_writes_nothing(opened):
    session, row = _restorable(opened)
    opened["calls"]["lock_free"] = False
    with patch.object(details.kodi, "update_item") as upd:
        session.run_action(row, row.actions[0])
    upd.assert_not_called()
    assert opened["notes"] == ["A scan is already running"]
    assert opened["calls"]["release"] == 0


def test_session_unlock(opened):
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.set_locked("movie", "tmdb:949", "genre", True)
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    row = next(r for r in view.rows if r.key == "genre")
    assert row.actions[0] == "unlock"
    session.run_action(row, row.actions[0])
    view = session.load()
    assert next(r for r in view.rows if r.key == "genre").actions == ("keep",)


def test_session_runs_the_action_pressed_not_the_first(opened):
    """A locked restorable row offers Restore original and Unlock; the
    press decides which runs."""
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.keep_original("movie", "tmdb:949", "plot", "old plot")
    tracker.set_written_fp("movie", "tmdb:949", "plot", fingerprint("new plot"))
    tracker.set_locked("movie", "tmdb:949", "plot", True)
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    row = next(r for r in view.rows if r.key == "plot")
    assert row.actions == ("restore", "unlock")
    with patch.object(details.kodi, "update_item") as upd:
        session.run_action(row, "unlock")
    upd.assert_not_called()
    plot = next(r for r in session.load().rows if r.key == "plot")
    assert plot.actions == ("restore",) and not plot.locked


def test_session_choose_image_opens_the_picker(opened):
    from resources.lib.service import artchoice

    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    with patch.object(artchoice, "choose_image", return_value=artchoice.PICKED) as choose:
        assert session.choose_image(view.rows[1]) is None
    choose.assert_called_once_with(session, view.rows[1])


@pytest.mark.parametrize("failure", ["refused", "raised"])
def test_session_unlock_failure_tells_the_user(opened, failure):
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.set_locked("movie", "tmdb:949", "genre", True)
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    row = next(r for r in view.rows if r.key == "genre")
    patched = ({"return_value": False} if failure == "refused"
               else {"side_effect": sqlite3.OperationalError("database is locked")})
    with patch.object(TrackerDB, "set_locked", **patched):
        session.run_action(row, row.actions[0])
    assert opened["notes"] == [_PO_STRINGS[32596]]
    view = session.load()
    assert next(r for r in view.rows if r.key == "genre").actions == ("unlock",)


def test_lock_action_failure_while_reading_the_row_tells_the_user(opened):
    session, row = _locked_genre(opened)
    with patch.object(TrackerDB, "get_item",
                      side_effect=sqlite3.OperationalError("database is locked")):
        session.run_action(row, row.actions[0])
    assert opened["notes"] == [_PO_STRINGS[32596]]
    assert opened["calls"]["acquire"] == 1 and opened["calls"]["release"] == 1


def test_session_restore_lock_failure_tells_the_user(opened):
    session, row = _restorable(opened)
    with patch.object(TrackerDB, "set_locked", return_value=False), \
            patch.object(details.kodi, "update_item") as upd:
        session.run_action(row, row.actions[0])
    upd.assert_not_called()
    assert opened["notes"] == [_PO_STRINGS[32595]]


def test_open_details_reads_the_row_a_scan_would_adopt(opened):
    # MetaMender wrote back the tmdb id, so the item now computes tmdb:949
    # while its row is still keyed on its title.
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "Heat", "Heat", kodi_id=7, tmdb_id="949")
    tracker.keep_original("movie", "Heat", "plot", "old plot")
    tracker.set_written_fp("movie", "Heat", "plot", fingerprint("new plot"))
    tracker.commit()
    tracker.close()

    details.open_details("movie", "7")

    session, view = opened["shown"][0]
    assert session.identity == "Heat"
    assert next(r for r in view.rows if r.key == "plot").actions == ("restore",)
    tracker = TrackerDB(opened["db_path"])
    assert tracker.get_item("movie", "tmdb:949") is None
    assert tracker.get_item("movie", "Heat") is not None
    tracker.close()


def test_open_details_read_error_logs_and_tells_the_user(opened, monkeypatch):
    def broken(media_type, kodi_id):
        raise RuntimeError("json-rpc down")

    monkeypatch.setattr(details.kodi, "get_item_by_id", broken)
    details.open_details("movie", "7")
    assert opened["shown"] == []
    assert opened["notes"] == [_LANG[32592]]


def test_reload_error_returns_none_and_tells_the_user(opened, monkeypatch):
    details.open_details("movie", "7")
    session, _ = opened["shown"][0]
    monkeypatch.setattr(details, "TrackerDB", lambda path: (_ for _ in ()).throw(
        __import__("sqlite3").OperationalError("database is locked")))
    assert session.reload() is None
    assert opened["notes"] == [_LANG[32592]]


def test_reload_of_a_removed_item_says_not_found(opened, monkeypatch):
    details.open_details("movie", "7")
    session, _ = opened["shown"][0]
    monkeypatch.setattr(details.kodi, "get_item_by_id", lambda mt, i: None)
    assert session.reload() is None
    assert opened["notes"] == ["Item not found"]


def _locked_genre(opened):
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.set_locked("movie", "tmdb:949", "genre", True)
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    return session, next(r for r in view.rows if r.key == "genre")


def test_session_restore_of_a_gone_local_file_says_so(opened, monkeypatch):
    session, row = _restorable(opened)
    monkeypatch.setattr(details, "restore_field",
                        lambda *a, **k: details.ORIGINAL_GONE)
    session.run_action(row, row.actions[0])
    assert opened["notes"] == [_PO_STRINGS[32820]]


def test_session_restore_of_a_rating_is_a_plain_no(opened, monkeypatch):
    session, row = _restorable(opened)
    monkeypatch.setattr(details, "restore_field",
                        lambda *a, **k: details.NOT_RESTORABLE)
    session.run_action(row, row.actions[0])
    assert opened["notes"] == [_PO_STRINGS[32606]]


def test_session_unlock_while_a_scan_runs_says_so_without_waiting(opened):
    session, row = _locked_genre(opened)
    opened["calls"]["lock_free"] = False
    with patch.object(details, "unlock_field") as unlock:
        session.run_action(row, row.actions[0])
    unlock.assert_not_called()
    assert opened["notes"] == ["A scan is already running"]
    assert opened["calls"]["release"] == 0


def test_session_unlock_holds_the_scan_lock(opened):
    session, row = _locked_genre(opened)
    session.run_action(row, row.actions[0])
    assert opened["calls"]["acquire"] == 1 and opened["calls"]["release"] == 1
    assert opened["notes"] == []


def test_certification_listed_only_with_a_usable_country_preset(opened):
    opened["settings"]["cert_country"] = None
    details.open_details("movie", "7")
    _session, view = opened["shown"][0]
    assert "mpaa" not in _keys(view)
    opened["settings"]["cert_country"] = "XX"
    details.open_details("movie", "7")
    _session, view = opened["shown"][1]
    assert "mpaa" not in _keys(view)


def test_adoptable_title_keyed_row_lists_the_title_the_scan_manages(opened):
    """The scan adopts the row under tmdb:949 first, and then manages the
    title, which a title-keyed identity would not."""
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "Heat (1995)", "Heat", kodi_id=7, tmdb_id="949")
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    assert session.identity == "Heat (1995)"
    assert "title" in _keys(view)


def test_locked_field_of_a_switched_off_group_is_listed_without_a_next_scan(opened):
    opened["settings"]["toggles"] = frozenset({"plots"})
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    # Locked while the group was on: the scans then recorded the lock.
    tracker.set_locked("movie", "tmdb:949", "genre", True)
    tracker.record_field_reason("movie", "tmdb:949", "genre", "locked")
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    assert set(_keys(view)) == {"ids", "plot", "genre"}
    row = next(r for r in view.rows if r.key == "genre")
    assert row.actions[0] == "unlock"
    session.run_action(row, row.actions[0])
    row = next(r for r in session.load().rows if r.key == "genre")
    assert row.actions == ()
    assert row.hint == _PO_STRINGS[32602]


def test_stale_identity_after_an_adoption_is_resolved_on_reload(opened):
    """A scan adopted the row under a new identity while the window was
    open: the press finds nothing under the old one and says so neutrally,
    and the reload that follows finds the row, so the next press works."""
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "Heat", "Heat", kodi_id=7, tmdb_id="949")
    tracker.keep_original("movie", "Heat", "plot", "old plot")
    tracker.set_written_fp("movie", "Heat", "plot", fingerprint("new plot"))
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    row = next(r for r in view.rows if r.key == "plot")
    tracker = TrackerDB(opened["db_path"])
    assert tracker.adopt_identity("movie", "tmdb:949", 7) == "Heat"
    tracker.close()
    with patch.object(details.kodi, "update_item", return_value=True) as upd:
        session.run_action(row, row.actions[0])
        upd.assert_not_called()
        assert opened["notes"] == [_PO_STRINGS[32590]]
        assert "changed" not in _PO_STRINGS[32590].split(":")[0]
        view = session.reload()
        assert session.identity == "tmdb:949"
        plot = next(r for r in view.rows if r.key == "plot")
        session.run_action(plot, plot.actions[0])
    assert upd.call_args.kwargs["plot"] == "old plot"


def test_refilled_placeholder_is_not_restorable(db):
    _setup(db, "title", "Episode 5", "Episode 5")
    keep = db.get_keep("movie", IDENT)
    assert details.can_restore("title", "Episode 5", {}, keep) is False


def test_unknown_cert_country_logs_no_error_on_open(opened):
    from resources.lib.data import presets

    opened["settings"]["cert_country"] = "XX"
    with patch.object(presets, "log") as log:
        details.open_details("movie", "7")
    assert not log.error.called and not log.exception.called
    _session, view = opened["shown"][0]
    assert "mpaa" not in _keys(view)


def test_keep_locks_the_field_and_records_why(db):
    assert details.keep_field(db, MOVIE, IDENT, "genre") == details.KEPT
    assert db.get_keep("movie", IDENT)["genre"]["locked"] is True
    assert db.get_field_status_map("movie", IDENT)["genre"]["last_reason"] == REASON_LOCKED


def test_keep_lock_failure_keeps_nothing(db):
    with patch.object(db, "set_locked", return_value=False):
        assert details.keep_field(db, MOVIE, IDENT, "genre") == details.LOCK_FAILED
    assert "genre" not in db.get_keep("movie", IDENT)


def test_ratings_cannot_be_kept(db):
    assert details.keep_field(db, MOVIE, IDENT, "rating") == details.NOT_RESTORABLE
    assert "rating" not in db.get_keep("movie", IDENT)


def test_session_keep_this_value(opened):
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    row = next(r for r in view.rows if r.key == "genre")
    assert row.actions == ("keep",)
    session.run_action(row, row.actions[0])
    assert opened["notes"] == []
    assert opened["calls"]["release"] == 1
    genre = next(r for r in session.load().rows if r.key == "genre")
    assert genre.actions == ("unlock",) and genre.group == "left"


def test_session_keep_failure_tells_the_user(opened):
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    session, view = opened["shown"][0]
    row = next(r for r in view.rows if r.key == "genre")
    with patch.object(TrackerDB, "set_locked", return_value=False):
        session.run_action(row, row.actions[0])
    assert opened["notes"] == [_PO_STRINGS[32627]]


def test_details_of_an_item_in_no_library_lists_no_managed_fields(opened):
    MOVIE_ELSEWHERE = dict(MOVIE_ITEM, file="/elsewhere/Heat.mkv")
    with patch.object(details.kodi, "get_item_by_id", return_value=MOVIE_ELSEWHERE):
        details.open_details("movie", "7")
    _session, view = opened["shown"][0]
    assert _keys(view) == ["ids"]
    assert view.sub.startswith("No folder language")


def test_update_now_on_excluded_library_shows_message_and_changes_nothing(opened, monkeypatch):
    from resources.lib.service import actions, refresh

    details.open_details("movie", "7")
    session, _view = opened["shown"][0]
    run_scan, tracker_cls = MagicMock(), MagicMock()
    monkeypatch.setattr(actions, "update_now", _REAL_UPDATE_NOW)
    monkeypatch.setattr(actions, "_init_logging", lambda: None)
    monkeypatch.setattr(actions, "is_setup_complete", lambda: True)
    monkeypatch.setattr(actions, "acquire_scan_lock", lambda: True)
    monkeypatch.setattr(actions, "release_scan_lock", lambda: None)
    monkeypatch.setattr(actions, "get_item_by_id", lambda mt, i: dict(MOVIE_ITEM))
    monkeypatch.setattr(actions, "run_scan", run_scan)
    monkeypatch.setattr(actions, "TrackerDB", tracker_cls)
    monkeypatch.setattr(actions.StructuredLogger, "start_scan_log", lambda: None)
    monkeypatch.setattr(actions.StructuredLogger, "stop_scan_log", lambda: None)
    monkeypatch.setattr(refresh, "_get_sources_config_path", lambda: "s.json")
    monkeypatch.setattr(refresh, "load_libraries", lambda path: LibraryConfig([Library(
        path="/movies/", label="", included=False, language="en-US",
        fallback_language="", toggles=frozenset({"plots"}))]))
    monkeypatch.setattr(refresh, "notify", opened["notes"].append)
    monkeypatch.setattr(refresh, "lang", lambda i: _PO_STRINGS.get(i, ""))
    session.update_now()
    assert opened["notes"] == [_PO_STRINGS[32650]]
    run_scan.assert_not_called()
    tracker_cls.assert_not_called()


SEASON_ITEM = {
    "seasonid": 30, "tvshowid": 5, "season": 2, "showtitle": "Het gouden uur",
    "title": "Season 2", "poster": "",
}


def _open_season(opened, monkeypatch, *, show_tmdb="250000", show_tvdb=None):
    opened["settings"]["toggles"] = frozenset({"posters"})
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("tvshow", "tmdb:250000" if show_tmdb else "Het gouden uur", "Het gouden uur",
                        kodi_id=5, tmdb_id=show_tmdb, tvdb_id=show_tvdb)
    tracker.commit()
    tracker.close()
    set_kodi_shows({5: show_tmdb or ""}, "Het gouden uur")
    real = details.kodi.get_item_by_id
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(SEASON_ITEM) if mt is SEASON else real(mt, i))
    details.open_details("season", "30")


def test_details_opens_for_season(opened, monkeypatch):
    _open_season(opened, monkeypatch)
    session, view = opened["shown"][0]
    assert view.heading == "Het gouden uur · Season 2"
    assert _keys(view) == ["ids", "poster"]
    assert session.identity == "tmdb:250000/S02"
    ids = view.rows[0]
    assert ("TMDB", "250000") in [(n, t.split(",")[0]) for n, t in ids.lines]


def test_details_of_an_unscanned_season_shows_its_show_tvdb_id(opened, monkeypatch):
    _open_season(opened, monkeypatch, show_tvdb="81189")
    _session, view = opened["shown"][0]
    assert ("TheTVDB", "81189") in view.rows[0].lines


def test_details_of_a_season_of_a_show_without_tmdb_id_has_no_fields(opened, monkeypatch):
    _open_season(opened, monkeypatch, show_tmdb=None)
    _session, view = opened["shown"][0]
    assert _keys(view) == ["ids"]
    assert opened["notes"] == []


def test_unlock_poster_forgets_first_seen(db):
    db.set_first_fp("movie", IDENT, "poster", "fp1")
    db.set_locked("movie", IDENT, "poster", True)
    db.commit()
    assert details.unlock_field(db, MOVIE, IDENT, "poster") is True
    assert db.get_first_fp("movie", IDENT, "poster") is None


def test_unlock_reports_a_failed_first_seen_forget(db):
    db.set_first_fp("movie", IDENT, "poster", "fp1")
    db.set_locked("movie", IDENT, "poster", True)
    db.commit()
    with patch.object(db, "forget_first_fp", return_value=False):
        assert details.unlock_field(db, MOVIE, IDENT, "poster") is False
    assert db.get_keep("movie", IDENT)["poster"]["locked"] is True
    assert db.get_first_fp("movie", IDENT, "poster") == "fp1"


def test_restore_poster_writes_art(db):
    original = "image://video@smb%3a%2f%2fnas%2fm.mkv"
    _setup(db, "poster", original, "https://image.tmdb.org/t/p/original/a.jpg")
    result, upd = _run(db, "poster", "https://image.tmdb.org/t/p/original/a.jpg")
    assert result == "restored"
    assert upd.call_args.kwargs["poster"] == original


def test_duplicate_season_reads_its_own_row(opened, monkeypatch):
    """The season holding the shared row is told apart through its show's id."""
    opened["settings"]["toggles"] = frozenset({"posters"})
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("tvshow", "tmdb:250000", "Het gouden uur", kodi_id=5,
                        tmdb_id="250000")
    tracker.upsert_item("season", "tmdb:250000/S02", "Season 2", kodi_id=31)
    own = "tmdb:250000/S02|/series/Het gouden uur/"
    tracker.commit()
    tracker.close()
    real = details.kodi.get_item_by_id
    seasons = {30: SEASON_ITEM, 31: dict(SEASON_ITEM, seasonid=31)}
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(seasons[i]) if mt is SEASON else real(mt, i))
    details.open_details("season", "30")
    session, _ = opened["shown"][0]
    assert session.identity == own


# ---------------------------------------------------------------------------
# Movie sets
# ---------------------------------------------------------------------------

SET_ITEM = {"setid": 40, "title": "Heat Collection", "plot": "Set plot", "poster": ""}
SETS = {40: SET_ITEM, 41: {"setid": 41, "title": "Favourites", "plot": "", "poster": ""}}
HEAT_MEMBER = {"movieid": 7, "title": "Heat", "set": "Heat Collection", "setid": 40,
               "file": "/movies/Heat.mkv", "uniqueid": {"tmdb": "949"},
               "premiered": "1995-12-15"}


def _with_sets(opened, monkeypatch, *, collection="1001", members=None, setid_of_heat=40):
    """Kodi with the sets above; Heat (movie 7) sits in set 40 (or the setid
    given) and TMDB's answer for it, when given, is stored."""
    opened["settings"]["toggles"] = frozenset({"movie_sets", "plots", "posters"})
    tracker = TrackerDB(opened["db_path"])
    if collection is not None:
        tracker.set_movie_collection("949", collection, "2026-11-01")
    tracker.commit()
    tracker.close()
    real = details.kodi.get_item_by_id
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(SETS[i]) if mt is SET and i in SETS
                        else (None if mt is SET else real(mt, i)))
    monkeypatch.setattr(details.kodi, "get_all_items",
                        lambda mt, **kw: [dict(s) for s in SETS.values()])
    members = [dict(HEAT_MEMBER, setid=setid_of_heat)] if members is None else members
    monkeypatch.setattr(details.kodi, "get_movies_for_sets", lambda: [dict(m) for m in members])
    monkeypatch.setattr(details.kodi, "get_movie_setid", lambda movieid: setid_of_heat)


def _ids_texts(view):
    return [text for _, text in view.rows[0].lines]


def test_set_details_rows_name_plot_art(opened, monkeypatch):
    _with_sets(opened, monkeypatch)
    details.open_details("set", "40")
    session, view = opened["shown"][0]
    assert view.heading == "Heat Collection"
    assert set(_keys(view)) == {"ids", "title", "plot", "poster"}
    assert session.identity == "collection:1001"
    assert ("TMDB collection", "1001") in view.rows[0].lines
    assert opened["notes"] == []
    session.update_now()
    assert opened["calls"]["update_now"] == [("set", "40")]


def test_set_details_shows_reason_when_left_alone(opened, monkeypatch):
    _with_sets(opened, monkeypatch, collection="")
    details.open_details("set", "40")
    session, view = opened["shown"][0]
    assert _keys(view) == ["ids"]
    assert session.identity == ""
    assert "Left alone: TMDB has no collection for its movies" in _ids_texts(view)


def test_set_details_reason_names_the_library_without_the_tick(opened, monkeypatch):
    _with_sets(opened, monkeypatch)
    opened["settings"]["toggles"] = frozenset({"plots"})
    details.open_details("set", "40")
    _session, view = opened["shown"][0]
    assert _keys(view) == ["ids"]
    assert "Left alone: Movie sets is not ticked for Films" in _ids_texts(view)


def test_set_details_of_a_previously_managed_set_keeps_its_history(opened, monkeypatch):
    """A set left alone now still shows the fields it holds a lock on."""
    _with_sets(opened, monkeypatch)
    opened["settings"]["toggles"] = frozenset({"plots"})
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("set", "collection:1001", "Heat Collection", kodi_id=40,
                        tmdb_id="1001")
    tracker.set_locked("set", "collection:1001", "title", True)
    tracker.commit()
    tracker.close()
    details.open_details("set", "40")
    session, view = opened["shown"][0]
    assert session.identity == "collection:1001"
    assert _keys(view) == ["ids", "title"]
    assert view.rows[1].actions == ("unlock",)


def test_set_details_lists_moves(opened, monkeypatch):
    _with_sets(opened, monkeypatch)
    tracker = TrackerDB(opened["db_path"])
    tracker.record_set_move("tmdb:949", 7, "Heat Collectie", 40, "2026-11-10")
    tracker.commit()
    tracker.close()
    details.open_details("set", "40")
    _session, view = opened["shown"][0]
    assert "Heat: moved here from Heat Collectie on 10 Nov 2026" in _ids_texts(view)


def test_movie_details_shows_its_move(opened, monkeypatch):
    _with_sets(opened, monkeypatch)
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.record_set_move("tmdb:949", 7, "Heat Collectie", 40, "2026-11-10")
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    _session, view = opened["shown"][0]
    assert "Moved by MetaMender from the set Heat Collectie on 10 Nov 2026" in _ids_texts(view)


def test_movie_details_says_the_user_moved_it(opened, monkeypatch):
    _with_sets(opened, monkeypatch, setid_of_heat=41)
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.record_set_move("tmdb:949", 7, "Heat Collectie", 40, "2026-11-10")
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    _session, view = opened["shown"][0]
    assert "Left in the set Favourites: you moved it there" in _ids_texts(view)


def test_movie_details_after_a_readd_does_not_say_the_user_moved_it(opened, monkeypatch):
    _with_sets(opened, monkeypatch, setid_of_heat=41)
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("movie", "tmdb:949", "Heat", kodi_id=7)
    tracker.record_set_move("tmdb:949", 5, "Heat Collectie", 40, "2026-11-10")
    tracker.lock_set_move("tmdb:949")
    tracker.commit()
    tracker.close()
    details.open_details("movie", "7")
    _session, view = opened["shown"][0]
    texts = _ids_texts(view)
    assert "Left in the set Favourites: MetaMender no longer moves this movie" in texts
    assert "Left in the set Favourites: you moved it there" not in texts


def test_movie_details_without_a_move_asks_kodi_nothing_about_sets(opened, monkeypatch):
    asked = []
    monkeypatch.setattr(details.kodi, "get_movie_setid", asked.append)
    details.open_details("movie", "7")
    assert asked == []
    _session, view = opened["shown"][0]
    assert not any("set" in text.lower() for text in _ids_texts(view))


def test_restore_set_name_writes_title(tmp_path, monkeypatch):
    ident = "collection:1001"
    tracker = TrackerDB(str(tmp_path / "backfill.db"))
    tracker.upsert_item("set", ident, "Heat Collection", kodi_id=40, tmdb_id="1001")
    tracker.keep_original("set", ident, "title", "Heat Collectie")
    tracker.set_written_fp("set", ident, "title", fingerprint("Heat Collection"))
    tracker.commit()
    sent = []

    def rpc(raw):
        import json
        query = json.loads(raw)
        sent.append(query)
        if query["method"] == "VideoLibrary.GetMovieSetDetails":
            return json.dumps({"result": {"setdetails": dict(SET_ITEM)}})
        return json.dumps({"result": "OK"})

    monkeypatch.setattr(details.kodi.xbmc, "executeJSONRPC", rpc)
    try:
        assert details.restore_field(tracker, SET, 40, ident, "title") == "restored"
        assert tracker.get_keep("set", ident)["title"]["locked"] is True
    finally:
        tracker.close()
    write = sent[-1]
    assert write["method"] == "VideoLibrary.SetMovieSetDetails"
    assert write["params"] == {"setid": 40, "title": "Heat Collectie"}


# ---------------------------------------------------------------------------
# Episode keys and show ages as the scan uses them
# ---------------------------------------------------------------------------

SHOW_EPISODE = {
    "episodeid": 12, "tvshowid": 5, "title": "Pilot", "showtitle": "Show",
    "season": 1, "episode": 2, "file": "/series/Show/s01e02.mkv", "plot": "Plot",
    "uniqueid": {},
}


def _all_rows(db_path):
    """Every row of the tables a window action writes, to prove none did."""
    tracker = TrackerDB(db_path)
    try:
        return {table: [tuple(r) for r in tracker._conn.execute(
            "SELECT * FROM {} ORDER BY 1, 2, 3".format(table))]
            for table in ("items", "field_keep", "field_status")}
    finally:
        tracker.close()


def _show_episode(opened, monkeypatch, row=None, locked=()):
    """Kodi lists show 5 ("Show", TMDB 1) and its episode 12, S01E02; with
    ``row``, the tracker holds the episode under that key with ``locked``
    fields locked."""
    set_kodi_shows({5: "1"}, "Show")
    real = details.kodi.get_item_by_id
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(SHOW_EPISODE) if i == 12 else real(mt, i))
    if row is None:
        return
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("episode", row, "Show S01E02", kodi_id=12,
                        source_path=SHOW_EPISODE["file"])
    for field in locked:
        tracker.set_locked("episode", row, field, True)
    tracker.commit()
    tracker.close()


def test_episode_with_an_old_format_row_is_read_under_its_old_key(opened, monkeypatch):
    _show_episode(opened, monkeypatch, "Show S01E02", locked=("plot",))
    before = _all_rows(opened["db_path"])

    details.open_details("episode", "12")

    session, view = opened["shown"][0]
    assert session.identity == "Show S01E02"
    assert session.tracked is True
    plot = next(r for r in view.rows if r.key == "plot")
    assert plot.locked and plot.actions == ("unlock",)
    assert _all_rows(opened["db_path"]) == before


def test_episode_whose_show_kodi_does_not_list_has_no_key(opened, monkeypatch):
    _show_episode(opened, monkeypatch)
    set_kodi_shows({})

    details.open_details("episode", "12")

    session, view = opened["shown"][0]
    assert session.identity == ""
    assert _keys(view) == ["ids"]


def test_episode_whose_show_cannot_be_read_fails_to_load(opened, monkeypatch):
    _show_episode(opened, monkeypatch, "Show S01E02", locked=("plot",))
    before = _all_rows(opened["db_path"])
    monkeypatch.setattr(details.kodi, "get_show_ids", MagicMock(
        side_effect=details.KodiQueryError("no answer")))
    session = details.DetailsSession("episode", details.EPISODE, 12)

    assert session.reload() is None

    assert opened["notes"] == [_LANG[32592]]
    assert _all_rows(opened["db_path"]) == before


def test_copy_in_a_second_library_reads_its_own_key_not_the_other_copys_row(
        opened, monkeypatch):
    """One show in two libraries (Money Heist, La casa de papel): copy A
    holds the plain row. Details on copy B asks for A's show on demand,
    finds it computes the same key for another file, and reads B's own
    ``|<file>`` key; A's row keeps its Kodi id and lock."""
    copy_a = dict(SHOW_EPISODE, episodeid=20, tvshowid=1, showtitle="Money Heist",
                  season=1, episode=5, file="/series/EN/s01e05.mkv")
    copy_b = dict(copy_a, episodeid=21, tvshowid=2, showtitle="La casa de papel",
                  file="/series/ES/s01e05.mkv")
    opened["shows"].shows = {
        1: {"uniqueid": {"tmdb": "71446"}, "title": "Money Heist", "premiered": ""},
        2: {"uniqueid": {"tmdb": "71446"}, "title": "La casa de papel", "premiered": ""},
    }
    entries = {20: copy_a, 21: copy_b}
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(entries[i]) if i in entries else None)
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("episode", "tmdb:71446/S01E05", kodi_id=20, source_path=copy_a["file"])
    tracker.set_locked("episode", "tmdb:71446/S01E05", "plot", True)
    tracker.commit()
    tracker.close()
    before = _all_rows(opened["db_path"])

    details.open_details("episode", "21")

    session, _view = opened["shown"][0]
    assert session.identity == "tmdb:71446/S01E05|/series/ES/s01e05.mkv"
    assert session.tracked is False
    assert opened["shows"].calls == [2, 1]
    assert _all_rows(opened["db_path"]) == before
    tracker = TrackerDB(opened["db_path"])
    assert tracker.get_item("episode", "tmdb:71446/S01E05")["kodi_id"] == 20
    assert tracker.get_keep("episode", "tmdb:71446/S01E05")["plot"]["locked"] is True
    tracker.close()


def _press(session, view, field):
    row = next(r for r in view.rows if r.key == field)
    session.run_action(row, row.actions[0])


def test_keep_after_a_scan_moved_the_row_writes_nothing_and_reloads(opened, monkeypatch):
    _show_episode(opened, monkeypatch, "Show S01E02")
    details.open_details("episode", "12")
    session, view = opened["shown"][0]
    assert session.identity == "Show S01E02"
    tracker = TrackerDB(opened["db_path"])
    assert tracker.adopt_episode_key(
        "tmdb:1/S01E02", 12, SHOW_EPISODE["file"]) == "Show S01E02"
    tracker.close()
    before = _all_rows(opened["db_path"])

    with patch.object(details, "log") as log:
        _press(session, view, "plot")

    assert opened["notes"] == [_PO_STRINGS[32821]]
    assert _all_rows(opened["db_path"]) == before
    assert "details.identity_changed" in [c.kwargs.get("event") for c in log.info.call_args_list]
    view = session.reload()
    assert session.identity == "tmdb:1/S01E02"
    _press(session, view, "plot")
    tracker = TrackerDB(opened["db_path"])
    assert tracker.get_keep("episode", "tmdb:1/S01E02")["plot"]["locked"] is True
    assert tracker.get_keep("episode", "Show S01E02") == {}
    tracker.close()


def test_unlock_after_a_scan_moved_the_row_writes_nothing_and_reloads(opened, monkeypatch):
    _show_episode(opened, monkeypatch, "Show S01E02", locked=("plot",))
    details.open_details("episode", "12")
    session, view = opened["shown"][0]
    tracker = TrackerDB(opened["db_path"])
    assert tracker.adopt_episode_key(
        "tmdb:1/S01E02", 12, SHOW_EPISODE["file"]) == "Show S01E02"
    tracker.close()
    before = _all_rows(opened["db_path"])

    _press(session, view, "plot")

    assert opened["notes"] == [_PO_STRINGS[32821]]
    assert _all_rows(opened["db_path"]) == before
    tracker = TrackerDB(opened["db_path"])
    assert tracker.get_keep("episode", "tmdb:1/S01E02")["plot"]["locked"] is True
    tracker.close()
    view = session.reload()
    assert session.identity == "tmdb:1/S01E02"
    _press(session, view, "plot")
    tracker = TrackerDB(opened["db_path"])
    assert tracker.get_keep("episode", "tmdb:1/S01E02")["plot"]["locked"] is False
    tracker.close()


def test_keep_on_an_untracked_episode_locks_under_the_scans_key(opened, monkeypatch):
    _show_episode(opened, monkeypatch)
    details.open_details("episode", "12")
    session, view = opened["shown"][0]
    assert session.identity == "tmdb:1/S01E02"
    assert session.tracked is False

    _press(session, view, "plot")

    assert opened["notes"] == []
    tracker = TrackerDB(opened["db_path"])
    assert tracker.get_keep("episode", "tmdb:1/S01E02")["plot"]["locked"] is True
    tracker.close()


def _old_running_show(opened, monkeypatch, newest):
    """Show 5, first aired 2010, whose plot was sampled four times and left
    without a next sample date, and whose genre waits for a date ahead."""
    show = dict(SHOW_ITEM, premiered="2010-01-01")
    real = details.kodi.get_item_by_id
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(show) if mt is TVSHOW else real(mt, i))
    monkeypatch.setattr(details.kodi, "newest_episode_dates", newest)
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("tvshow", "tmdb:250000", "Het gouden uur", kodi_id=5,
                        tmdb_id="250000")
    for _ in range(4):
        tracker.record_field_fetch("tvshow", "tmdb:250000", "plot", next_retry=None)
    ahead = (date.today() + timedelta(days=20)).isoformat()
    tracker.record_field_fetch("tvshow", "tmdb:250000", "genre", next_retry=ahead)
    tracker.commit()
    tracker.close()
    details.open_details("tvshow", "5")
    _session, view = opened["shown"][0]
    return {r.key: r for r in view.rows}, ahead


def test_running_old_show_is_sampled_as_the_scan_samples_it(opened, monkeypatch):
    newest = (date.today() - timedelta(days=12)).isoformat()
    rows, ahead = _old_running_show(opened, monkeypatch, lambda tvshowid: {5: newest})
    plot, genre = dict(rows["plot"].lines), dict(rows["genre"].lines)
    # NULL next_retry on a young show: due (maturity.apply_running_show).
    assert rows["plot"].hint != _PO_STRINGS[32547]
    assert plot[_PO_STRINGS[32530]] == _PO_STRINGS[32539]
    # Young by its newest episode: not settled, waits for its next date.
    assert rows["genre"].hint != _PO_STRINGS[32547]
    assert genre[_PO_STRINGS[32530]] == long_date(ahead)


def test_show_whose_newest_episode_cannot_be_read_ages_from_its_first_air_date(
        opened, monkeypatch):
    def fail(tvshowid):
        raise details.KodiQueryError("no answer")

    with patch.object(details, "log") as log:
        rows, _ahead = _old_running_show(opened, monkeypatch, fail)
    assert opened["notes"] == []
    assert "details.decorate_failed" in [
        c.kwargs.get("event") for c in log.warning.call_args_list]
    # Aired in 2010: settled, as without a newest episode date.
    for field in ("plot", "genre"):
        assert rows[field].hint == _PO_STRINGS[32547]
        assert dict(rows[field].lines)[_PO_STRINGS[32530]] == _PO_STRINGS[32538]


def test_season_takes_the_show_tmdb_id_kodi_holds_now(opened, monkeypatch):
    """The scan lists seasons with the show context's TMDB id, Kodi's first."""
    opened["settings"]["toggles"] = frozenset({"posters"})
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("tvshow", "tmdb:99", "Het gouden uur", kodi_id=5, tmdb_id="99")
    tracker.commit()
    tracker.close()
    set_kodi_shows({5: "10"}, "Het gouden uur")
    real = details.kodi.get_item_by_id
    monkeypatch.setattr(details.kodi, "get_item_by_id",
                        lambda mt, i: dict(SEASON_ITEM) if mt is SEASON else real(mt, i))

    details.open_details("season", "30")

    session, view = opened["shown"][0]
    assert session.identity == "tmdb:10/S02"
    assert ("TMDB", "10") in [(n, t.split(",")[0]) for n, t in view.rows[0].lines]


def test_episode_duplicate_row_is_read_under_its_old_own_key(opened, monkeypatch):
    """An old ``<key>|<file>`` row of this file is the episode's own row:
    read before the plain key, as the scan moves it."""
    old_own = "Show S01E02|" + SHOW_EPISODE["file"]
    _show_episode(opened, monkeypatch, old_own, locked=("plot",))
    before = _all_rows(opened["db_path"])

    details.open_details("episode", "12")

    session, view = opened["shown"][0]
    assert session.identity == old_own
    assert next(r for r in view.rows if r.key == "plot").locked
    tracker = TrackerDB(opened["db_path"])
    try:
        keys = details._read_identity(tracker, details.EPISODE, dict(SHOW_EPISODE), 12, {})
    finally:
        tracker.close()
    assert keys == (old_own, "tmdb:1/S01E02|" + SHOW_EPISODE["file"], details.ENTRY_OWN)
    assert _all_rows(opened["db_path"]) == before


def _two_library_seasons(opened, monkeypatch):
    """One show in two libraries (Kodi shows 1 and 2, one TMDB id); copy
    A's season 30 holds the plain season row with a locked poster."""
    opened["settings"]["toggles"] = frozenset({"posters"})
    opened["shows"].shows = {
        1: {"uniqueid": {"tmdb": "71446"}, "title": "Money Heist", "premiered": ""},
        2: {"uniqueid": {"tmdb": "71446"}, "title": "La casa de papel", "premiered": ""},
    }
    seasons = {30: dict(SEASON_ITEM, seasonid=30, tvshowid=1, season=1),
               31: dict(SEASON_ITEM, seasonid=31, tvshowid=2, season=1)}
    shows = {1: dict(SHOW_ITEM, tvshowid=1, file="/series/EN/"),
             2: dict(SHOW_ITEM, tvshowid=2, file="/series/ES/")}
    monkeypatch.setattr(details.kodi, "get_item_by_id", lambda mt, i: dict(
        (seasons if mt is SEASON else shows)[i]))
    tracker = TrackerDB(opened["db_path"])
    tracker.upsert_item("season", "tmdb:71446/S01", kodi_id=30)
    tracker.set_locked("season", "tmdb:71446/S01", "poster", True)
    tracker.commit()
    tracker.close()


def test_season_of_a_second_library_copy_reads_its_own_key(opened, monkeypatch):
    _two_library_seasons(opened, monkeypatch)
    before = _all_rows(opened["db_path"])

    details.open_details("season", "31")

    session, view = opened["shown"][0]
    assert session.identity == "tmdb:71446/S01|/series/ES/"
    assert session.tracked is False
    assert opened["shows"].calls == [2, 1]
    assert not next(r for r in view.rows if r.key == "poster").locked
    assert _all_rows(opened["db_path"]) == before
    tracker = TrackerDB(opened["db_path"])
    assert tracker.get_item("season", "tmdb:71446/S01")["kodi_id"] == 30
    assert tracker.get_keep("season", "tmdb:71446/S01")["poster"]["locked"] is True
    tracker.close()


@pytest.mark.parametrize("failure", ["raises", "unlisted"])
def test_season_whose_holder_show_cannot_be_read_shows_the_row(opened, monkeypatch, failure):
    """The scan leaves the season unchecked when the holder's show cannot be
    read or Kodi does not list it: Details shows the row read-only and says
    why, and changes nothing."""
    _two_library_seasons(opened, monkeypatch)
    if failure == "raises":
        real = opened["shows"]

        def shows(tvshowid=None):
            if tvshowid == 1:
                raise details.KodiQueryError("no answer")
            return real(tvshowid)

        monkeypatch.setattr(details.kodi, "get_show_ids", shows)
    else:
        del opened["shows"].shows[1]
    before = _all_rows(opened["db_path"])

    details.open_details("season", "31")

    session, view = opened["shown"][0]
    assert session.identity == "tmdb:71446/S01"
    assert ("", _PO_STRINGS[32825]) in view.rows[0].lines
    assert all(r.actions == () for r in view.rows[1:])
    assert _all_rows(opened["db_path"]) == before


def test_action_when_kodi_cannot_read_the_holders_show_writes_nothing(opened, monkeypatch):
    """A season press reads the season's show again; Kodi not answering
    about it is told as not knowing whose the row is, with nothing written
    and no error trace."""
    _two_library_seasons(opened, monkeypatch)
    details.open_details("season", "30")
    session, view = opened["shown"][0]
    row = next(r for r in view.rows if r.key == "poster")
    assert row.actions[0] == "unlock"
    real = details.kodi.get_item_by_id

    def get_item(mt, i):
        if mt is details.TVSHOW:
            raise details.KodiQueryError("no answer")
        return real(mt, i)

    monkeypatch.setattr(details.kodi, "get_item_by_id", get_item)
    before = _all_rows(opened["db_path"])

    with patch.object(details.log, "exception") as trace:
        session.run_action(row, row.actions[0])

    trace.assert_not_called()
    assert opened["notes"] == [_PO_STRINGS[32825]]
    assert _all_rows(opened["db_path"]) == before
    assert opened["calls"]["release"] == 1
