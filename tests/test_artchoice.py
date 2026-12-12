"""Tests for writing the image the user chose in the art picker."""
from __future__ import annotations

import sqlite3
from unittest.mock import patch

import pytest

from resources.lib.data.media_types import MOVIE, SEASON, SET, TVSHOW
from resources.lib.data.tracker import REASON_LOCKED, TrackerDB
from resources.lib.engine.protect import fingerprint
from resources.lib.service import artchoice
from resources.lib.service.artchoice import Opened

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


def test_pick_untracked_item_only_keep_row(db_path):
    tracker = TrackerDB(db_path)
    try:
        result, upd = _pick(tracker)
        assert result == artchoice.PICKED
        upd.assert_called_once()
        keep = tracker.get_keep("movie", IDENT)["poster"]
        assert keep["locked"] is True
        assert keep["written_fp"] == fingerprint(CHOSEN)
        assert keep["original"] == NOW
        assert tracker._conn.execute(
            "SELECT COUNT(*) FROM field_status").fetchone()[0] == 0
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


def test_season_identity_comes_from_its_show(db, db_path, monkeypatch):
    """A season's identity needs its show's TMDB id from the tracker, as
    Details reads it on load."""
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
