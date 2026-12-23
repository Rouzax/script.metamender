"""Tests for SQLite tracker."""
from __future__ import annotations

import os
import sqlite3
from unittest.mock import patch

from resources.lib.constants import SCHEMA_VERSION
from resources.lib.data import tracker as tracker_mod
from resources.lib.data.tracker import SlotState, TrackerDB


def test_create_db(tmp_path):
    db_path = str(tmp_path / "backfill.db")
    db = TrackerDB(db_path)
    assert os.path.exists(db_path)
    db.close()


def test_schema_has_items_table(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    cursor = db._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='items'"
    )
    assert cursor.fetchone() is not None
    db.close()


def test_schema_has_field_status_table(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    cursor = db._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='field_status'"
    )
    assert cursor.fetchone() is not None
    db.close()


def test_schema_has_scan_state_table(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    cursor = db._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='scan_state'"
    )
    assert cursor.fetchone() is not None
    db.close()


def test_upsert_item_creates_new(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Test Movie", kodi_id=1, tmdb_id="12345")
    item = db.get_item("movie", "Test Movie")
    assert item is not None
    assert item["tmdb_id"] == "12345"
    assert item["status"] == "pending"
    assert item["attempt_count"] == 0
    db.close()


def test_upsert_item_updates_existing(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Test Movie", kodi_id=1, tmdb_id="12345")
    db.upsert_item("movie", "Test Movie", kodi_id=2)
    item = db.get_item("movie", "Test Movie")
    assert item["kodi_id"] == 2
    assert item["tmdb_id"] == "12345"  # preserved from first insert
    db.close()


def test_upsert_returns_id(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    item_id = db.upsert_item("movie", "Test Movie", kodi_id=1)
    assert isinstance(item_id, int)
    assert item_id > 0
    db.close()


def test_get_item_not_found(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert db.get_item("movie", "Nonexistent") is None
    db.close()


# --- Task 2.3: Field status ---

def test_record_field_fetch_sets_facts(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Test Movie", kodi_id=1, tmdb_id="1")
    db.record_field_fetch("movie", "Test Movie", "rating",
                          next_retry="2026-12-01", source="tmdb", vote_count=500)
    db.commit()
    field = db.get_field_status("movie", "Test Movie", "rating")
    assert field is not None
    assert field["fetch_count"] == 1
    assert field["source"] == "tmdb"
    assert field["vote_count"] == 500
    assert field["next_retry"] == "2026-12-01"
    assert field["fetched_at"] is not None
    db.close()


def test_record_field_fetch_coalesces_metadata(tmp_path):
    # A later fetch with None source/vote_count keeps the previously recorded
    # values (COALESCE), preserving staleness provenance.
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="A")
    db.record_field_fetch("movie", "tmdb:1", "rating",
                          next_retry="2026-12-01", source="themoviedb", vote_count=12)
    db.commit()
    first = db.get_field_status("movie", "tmdb:1", "rating")
    db.record_field_fetch("movie", "tmdb:1", "rating", next_retry="2027-01-01")
    db.commit()
    fs = db.get_field_status("movie", "tmdb:1", "rating")
    assert fs["fetch_count"] == 2
    assert fs["vote_count"] == 12
    assert fs["source"] == "themoviedb"
    assert fs["fetched_at"] >= first["fetched_at"]
    db.close()


def test_get_field_status_not_found(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Test Movie", kodi_id=1, tmdb_id="1")
    assert db.get_field_status("movie", "Test Movie", "rating") is None
    db.close()


def test_get_field_status_map(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="A")
    db.record_field_fetch("movie", "tmdb:1", "plot", next_retry=None, source="tmdb")
    db.record_field_fetch("movie", "tmdb:1", "tagline", next_retry="2026-12-01")
    db.commit()
    m = db.get_field_status_map("movie", "tmdb:1")
    assert set(m.keys()) == {"plot", "tagline"}
    assert m["plot"]["source"] == "tmdb"
    assert m["tagline"]["next_retry"] == "2026-12-01"
    assert db.get_field_status_map("movie", "unknown") == {}
    db.close()


# --- Task 2.4: Cycle tracking ---

def test_start_new_cycle_resets_processed(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Movie A", kodi_id=1, tmdb_id="1")
    db.mark_cycle_processed("movie", "Movie A")
    item = db.get_item("movie", "Movie A")
    assert item["cycle_processed"] == 1
    db.start_new_cycle()
    item = db.get_item("movie", "Movie A")
    assert item["cycle_processed"] == 0
    db.close()


def test_scan_state_persistence(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.set_scan_state("omdb_calls_today", "42")
    assert db.get_scan_state("omdb_calls_today") == "42"
    db.close()


def test_scan_state_update(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.set_scan_state("omdb_calls_today", "42")
    db.set_scan_state("omdb_calls_today", "99")
    assert db.get_scan_state("omdb_calls_today") == "99"
    db.close()


def test_scan_state_not_found(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert db.get_scan_state("nonexistent") is None
    db.close()


# ----------------------------------------------------------------------
# Task 3: new schema (columns, version, busy_timeout)
# ----------------------------------------------------------------------


def test_items_has_identity_column(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    cols = {r["name"] for r in db._conn.execute("PRAGMA table_info(items)")}
    assert "identity" in cols
    assert "last_seen" in cols
    db.close()


def test_field_status_has_maturity_columns(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    cols = {r["name"] for r in db._conn.execute("PRAGMA table_info(field_status)")}
    assert "fetch_count" in cols
    assert "next_retry" in cols
    # The legacy status machine columns were removed (Phase 7c).
    assert "status" not in cols
    assert "attempt_count" not in cols
    db.close()


def test_identity_is_unique_key(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    idx = db._conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='items'"
    ).fetchone()["sql"]
    assert "UNIQUE(media_type, identity)" in idx
    db.close()


def test_schema_version_recorded(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert db.get_scan_state("schema_version") == str(SCHEMA_VERSION)
    db.close()


def test_busy_timeout_set(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    val = db._conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert val >= 5000
    db.close()


# ----------------------------------------------------------------------
# Task 4: identity-keyed item CRUD (backward-compatible)
# ----------------------------------------------------------------------


def test_upsert_with_distinct_identity_and_title(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:438631", title="Dune", tmdb_id="438631")
    item = db.get_item("movie", "tmdb:438631")
    assert item is not None
    assert item["identity"] == "tmdb:438631"
    assert item["title"] == "Dune"
    db.close()


def test_remakes_do_not_collide(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Dune (1984)", title="Dune", kodi_id=1)
    db.upsert_item("movie", "Dune (2021)", title="Dune", kodi_id=2)
    a = db.get_item("movie", "Dune (1984)")
    b = db.get_item("movie", "Dune (2021)")
    assert a["kodi_id"] == 1
    assert b["kodi_id"] == 2
    db.close()


def test_upsert_does_not_clobber_title_when_omitted(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="Real Title", kodi_id=1)
    db.upsert_item("movie", "tmdb:1", imdb_id="tt9")  # no title -> keep existing
    item = db.get_item("movie", "tmdb:1")
    assert item["title"] == "Real Title"
    assert item["imdb_id"] == "tt9"
    db.close()


def test_title_defaults_to_identity_when_omitted_on_insert(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Some Title", kodi_id=1)  # legacy-style call
    item = db.get_item("movie", "Some Title")
    assert item["title"] == "Some Title"
    db.close()


def test_update_last_seen(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="A", kodi_id=1)
    db.update_last_seen("movie", "tmdb:1", "2026-06-08")
    assert db.get_item("movie", "tmdb:1")["last_seen"] == "2026-06-08"


# ----------------------------------------------------------------------
# Task 6: orphan pruning
# ----------------------------------------------------------------------


def test_prune_orphans_removes_long_absent(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="A")
    db.update_last_seen("movie", "tmdb:1", "2026-01-01")  # long ago
    removed = db.prune_orphans("movie", cutoff="2026-06-01")
    assert removed == 1
    assert db.get_item("movie", "tmdb:1") is None
    db.close()


def test_prune_orphans_keeps_recent(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="A")
    db.update_last_seen("movie", "tmdb:1", "2026-06-07")
    removed = db.prune_orphans("movie", cutoff="2026-06-01")
    assert removed == 0
    assert db.get_item("movie", "tmdb:1") is not None
    db.close()


def test_prune_orphans_keeps_null_last_seen(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="A")  # never stamped
    removed = db.prune_orphans("movie", cutoff="2026-06-01")
    assert removed == 0
    db.close()


def test_prune_orphans_cascades_field_status(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="A")
    db.record_field_fetch("movie", "tmdb:1", "plot", next_retry=None)
    db.commit()
    db.update_last_seen("movie", "tmdb:1", "2026-01-01")
    item_id = db._get_item_id("movie", "tmdb:1")
    db.prune_orphans("movie", cutoff="2026-06-01")
    rows = db._conn.execute(
        "SELECT COUNT(*) c FROM field_status WHERE item_id = ?", (item_id,)
    ).fetchone()["c"]
    assert rows == 0
    db.close()


def test_prune_orphans_multiple_items(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="A")
    db.upsert_item("movie", "tmdb:2", title="B")
    db.upsert_item("movie", "tmdb:3", title="C")
    db.update_last_seen("movie", "tmdb:1", "2026-01-01")
    db.update_last_seen("movie", "tmdb:2", "2026-01-02")
    db.update_last_seen("movie", "tmdb:3", "2026-06-07")  # recent, kept
    removed = db.prune_orphans("movie", cutoff="2026-06-01")
    assert removed == 2
    assert db.get_item("movie", "tmdb:1") is None
    assert db.get_item("movie", "tmdb:2") is None
    assert db.get_item("movie", "tmdb:3") is not None
    db.close()


def test_clear_field_status_removes_all_rows(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="A")
    db.record_field_fetch("movie", "tmdb:1", "plot", next_retry=None)
    db.record_field_fetch("movie", "tmdb:1", "tagline", next_retry="2026-12-01")
    db.commit()
    n = db.clear_field_status()
    assert n == 2
    assert db.get_field_status_map("movie", "tmdb:1") == {}
    db.close()


def test_fresh_db_stamps_current_schema_version(tmp_path):
    db = TrackerDB(str(tmp_path / "fresh.db"))
    row = db._conn.execute(
        "SELECT value FROM scan_state WHERE key='schema_version'"
    ).fetchone()
    db.close()
    assert int(row["value"]) == SCHEMA_VERSION


def test_newer_schema_db_is_not_downgraded(tmp_path):
    """Opening a DB from a newer addon must not re-stamp it to an older version."""
    path = str(tmp_path / "newer.db")
    db = TrackerDB(path)
    db._conn.execute(
        "INSERT OR REPLACE INTO scan_state (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION + 1),),
    )
    db._conn.commit()
    db.close()

    db2 = TrackerDB(path)  # must leave the newer version intact
    row = db2._conn.execute(
        "SELECT value FROM scan_state WHERE key='schema_version'"
    ).fetchone()
    db2.close()
    assert int(row["value"]) == SCHEMA_VERSION + 1


# ----------------------------------------------------------------------
# Task 3: maturity-fact recording (fetch_count, record_field_fetch, etc.)
# ----------------------------------------------------------------------

from datetime import date


def test_record_field_fetch_increments_count(tmp_path, kodi_stubs):
    t = TrackerDB(str(tmp_path / "t.db"))
    t.upsert_item("movie", "Air", kodi_id=1, tmdb_id="1")
    t.record_field_fetch("movie", "Air", "plot", next_retry="2026-07-01", source="tmdb")
    t.record_field_fetch("movie", "Air", "plot", next_retry="2026-08-01", source="tmdb")
    row = t.get_field_status_map("movie", "Air")["plot"]
    t.close()
    assert row["fetch_count"] == 2
    assert row["fetched_at"] == date.today().isoformat()
    assert row["next_retry"] == "2026-08-01"


def test_reset_field_clock(tmp_path, kodi_stubs):
    t = TrackerDB(str(tmp_path / "t.db"))
    t.upsert_item("movie", "Air", kodi_id=1, tmdb_id="1")
    t.record_field_fetch("movie", "Air", "plot", next_retry="2026-07-01")
    t.record_field_fetch("movie", "Air", "plot", next_retry="2026-08-01")
    t.reset_field_clock("movie", "Air", "plot", next_retry="2026-09-15")
    row = t.get_field_status_map("movie", "Air")["plot"]
    t.close()
    assert row["fetch_count"] == 1
    assert row["next_retry"] == "2026-09-15"


def test_reset_field_clock_records_written_value_and_keeps_old(tmp_path, kodi_stubs):
    t = TrackerDB(str(tmp_path / "t.db"))
    t.upsert_item("movie", "Air", kodi_id=1, tmdb_id="1")
    t.record_field_fetch("movie", "Air", "plot", next_retry="2026-07-01", written_value="a")
    t.reset_field_clock("movie", "Air", "plot", "2026-09-15")
    kept = t.get_field_status_map("movie", "Air")["plot"]["written_value"]
    t.reset_field_clock("movie", "Air", "plot", "2026-09-15", written_value="b")
    replaced = t.get_field_status_map("movie", "Air")["plot"]["written_value"]
    t.reset_field_clock("movie", "Air", "tagline", "2026-09-15", written_value="c")
    inserted = t.get_field_status_map("movie", "Air")["tagline"]["written_value"]
    t.close()
    assert (kept, replaced, inserted) == ("a", "b", "c")


# --- Cycle lifecycle: begin_cycle / mark_cycle_complete ---

def test_begin_cycle_starts_fresh_cycle_on_first_run(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Movie A", kodi_id=1, tmdb_id="1")
    db.mark_cycle_processed("movie", "Movie A")
    assert db.begin_cycle(resume_interrupted=True) is True
    assert db.get_item("movie", "Movie A")["cycle_processed"] == 0
    db.close()


def test_begin_cycle_starts_fresh_cycle_after_previous_completed(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Movie A", kodi_id=1, tmdb_id="1")
    db.begin_cycle(resume_interrupted=True)
    db.mark_cycle_processed("movie", "Movie A")
    db.mark_cycle_complete()
    # resume_interrupted must NOT hold the previous completed cycle open.
    assert db.begin_cycle(resume_interrupted=True) is True
    assert db.get_item("movie", "Movie A")["cycle_processed"] == 0
    db.close()


def test_begin_cycle_resumes_interrupted_cycle(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Movie A", kodi_id=1, tmdb_id="1")
    db.begin_cycle(resume_interrupted=True)
    db.mark_cycle_processed("movie", "Movie A")
    # No mark_cycle_complete: the cycle was interrupted.
    assert db.begin_cycle(resume_interrupted=True) is False
    assert db.get_item("movie", "Movie A")["cycle_processed"] == 1
    db.close()


def test_begin_cycle_restarts_interrupted_cycle_when_resume_disabled(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Movie A", kodi_id=1, tmdb_id="1")
    db.begin_cycle(resume_interrupted=False)
    db.mark_cycle_processed("movie", "Movie A")
    assert db.begin_cycle(resume_interrupted=False) is True
    assert db.get_item("movie", "Movie A")["cycle_processed"] == 0
    db.close()


def test_upsert_none_id_keeps_stored_id(tmp_path):
    tracker = TrackerDB(str(tmp_path / "t.db"))
    tracker.upsert_item("tvshow", "s1", tmdb_id="123", tvdb_id="80767")
    tracker.upsert_item("tvshow", "s1", tmdb_id=None, tvdb_id=None, kodi_id=7)
    row = tracker.get_item("tvshow", "s1")
    tracker.close()
    assert row["tmdb_id"] == "123" and row["tvdb_id"] == "80767" and row["kodi_id"] == 7


def test_ids_checked_stored_and_kept(tmp_path):
    tracker = TrackerDB(str(tmp_path / "t.db"))
    tracker.upsert_item("tvshow", "a", title="A", kodi_id=1, ids_checked="2026-11-01")
    tracker.upsert_item("tvshow", "a", title="A", kodi_id=1, tmdb_id="5")
    row = tracker.get_item("tvshow", "a")
    tracker.close()
    assert row["ids_checked"] == "2026-11-01"
    assert row["tmdb_id"] == "5"


def test_checked_show_ids_keyed_by_kodi_id(tmp_path):
    tracker = TrackerDB(str(tmp_path / "t.db"))
    tracker.upsert_item("tvshow", "a", title="A", kodi_id=1, ids_checked="2026-11-01")
    tracker.upsert_item("tvshow", "b", title="B", kodi_id=2, tmdb_id="2996")
    tracker.upsert_item("episode", "c", title="C", kodi_id=3, ids_checked="2026-11-01")
    result = tracker.get_checked_show_ids()
    tracker.close()
    assert result == frozenset({1})


# --- Schema v3: provenance columns and settings fingerprint ---

_V2_SCHEMA_SQL = """\
CREATE TABLE items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_type TEXT NOT NULL,
    identity TEXT NOT NULL,
    title TEXT NOT NULL,
    kodi_id INTEGER, tmdb_id TEXT, imdb_id TEXT, tvdb_id TEXT,
    source_path TEXT, premiered TEXT, date_added TEXT, last_scanned TEXT,
    last_seen TEXT, next_retry TEXT,
    attempt_count INTEGER DEFAULT 0,
    status TEXT DEFAULT 'pending',
    cycle_processed INTEGER DEFAULT 0,
    UNIQUE(media_type, identity)
);
CREATE TABLE field_status (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES items(id),
    field TEXT NOT NULL,
    source TEXT, vote_count INTEGER,
    fetch_count INTEGER DEFAULT 0,
    next_retry TEXT, fetched_at TEXT,
    UNIQUE(item_id, field)
);
CREATE TABLE scan_state (key TEXT PRIMARY KEY, value TEXT);
"""


def test_older_schema_is_recreated(tmp_path, monkeypatch):
    path = str(tmp_path / "v2.db")
    conn = sqlite3.connect(path)
    conn.executescript(_V2_SCHEMA_SQL)
    conn.execute("INSERT INTO scan_state VALUES ('schema_version', '2')")
    conn.execute("INSERT INTO items (media_type, identity, title) VALUES ('movie', 'a', 'A')")
    conn.execute("INSERT INTO field_status (item_id, field) VALUES (1, 'plot')")
    conn.commit()
    conn.close()

    warnings = []
    monkeypatch.setattr(
        tracker_mod.log, "warning", lambda *a, **k: warnings.append((a, k))
    )
    db = TrackerDB(path)
    cols = {r["name"] for r in db._conn.execute("PRAGMA table_info(field_status)")}
    item_cols = {r["name"] for r in db._conn.execute("PRAGMA table_info(items)")}
    n_items = db._conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    n_fields = db._conn.execute("SELECT COUNT(*) FROM field_status").fetchone()[0]
    version = db._conn.execute(
        "SELECT value FROM scan_state WHERE key='schema_version'"
    ).fetchone()["value"]
    db.close()

    assert {"written_value", "from_fallback", "fallback_checks", "settings_fp"} <= cols
    assert {"orig_title", "orig_aired", "number_matched"} <= item_cols
    assert n_items == 0 and n_fields == 0
    assert version == str(SCHEMA_VERSION)
    assert [k.get("event") for _, k in warnings] == ["tracker.schema_reset"]


def _tracker_with_item(tmp_path):
    t = TrackerDB(str(tmp_path / "t.db"))
    t.upsert_item("movie", "Air", kodi_id=1, tmdb_id="1")
    return t


def test_record_written_value_and_fallback(tmp_path):
    t = _tracker_with_item(tmp_path)
    t.record_field_fetch(
        "movie", "Air", "plot", next_retry=None, source="imdb",
        written_value="A plot", from_fallback=True, settings_fp="fp1",
    )
    row = t.get_field_status("movie", "Air", "plot")
    assert row["written_value"] == "A plot"
    assert row["from_fallback"] == 1
    assert row["fallback_checks"] == 0
    assert row["settings_fp"] == "fp1"
    # None keeps the stored provenance
    t.record_field_fetch("movie", "Air", "plot", next_retry=None, settings_fp="fp1")
    row = t.get_field_status("movie", "Air", "plot")
    t.close()
    assert row["written_value"] == "A plot"
    assert row["source"] == "imdb"


def test_fallback_checks_increment_and_reset(tmp_path):
    t = _tracker_with_item(tmp_path)
    t.record_field_fetch("movie", "Air", "plot", None, from_fallback=False)
    row = t.get_field_status("movie", "Air", "plot")
    assert (row["from_fallback"], row["fallback_checks"]) == (0, 0)
    t.record_field_fetch("movie", "Air", "plot", None, from_fallback=True)
    row = t.get_field_status("movie", "Air", "plot")
    assert (row["from_fallback"], row["fallback_checks"]) == (1, 0)
    t.record_field_fetch(
        "movie", "Air", "plot", None, from_fallback=True, fallback_recheck=True,
    )
    t.record_field_fetch("movie", "Air", "plot", None, fallback_recheck=True)
    row = t.get_field_status("movie", "Air", "plot")
    assert (row["from_fallback"], row["fallback_checks"]) == (1, 2)
    # A sample that was not a recheck (young content on its schedule)
    # leaves the count alone.
    t.record_field_fetch("movie", "Air", "plot", None, from_fallback=True)
    t.record_field_fetch("movie", "Air", "plot", None)
    row = t.get_field_status("movie", "Air", "plot")
    assert (row["from_fallback"], row["fallback_checks"]) == (1, 2)
    t.record_field_fetch("movie", "Air", "plot", None, from_fallback=False)
    row = t.get_field_status("movie", "Air", "plot")
    t.close()
    assert (row["from_fallback"], row["fallback_checks"]) == (0, 0)


def test_settings_fp_overwritten(tmp_path):
    t = _tracker_with_item(tmp_path)
    t.record_field_fetch("movie", "Air", "plot", None, settings_fp="a")
    t.record_field_fetch("movie", "Air", "plot", None, settings_fp="b")
    assert t.get_field_status("movie", "Air", "plot")["settings_fp"] == "b"
    t.record_field_fetch("movie", "Air", "plot", None)
    assert t.get_field_status("movie", "Air", "plot")["settings_fp"] is None
    t.reset_field_clock("movie", "Air", "plot", "2026-09-15", settings_fp="c")
    row = t.get_field_status("movie", "Air", "plot")
    t.close()
    assert row["settings_fp"] == "c"
    assert row["fetch_count"] == 1


def test_reset_field_clock_restarts_fallback_checks_and_keeps_provenance(tmp_path):
    """Update now re-baselines the recheck count; the value is still the
    fallback value metamender wrote, so flag and fingerprint stay."""
    t = _tracker_with_item(tmp_path)
    t.record_field_fetch("movie", "Air", "plot", None, written_value="fp", from_fallback=True)
    t.record_field_fetch("movie", "Air", "plot", None, fallback_recheck=True)
    t.record_field_fetch("movie", "Air", "plot", None, fallback_recheck=True)
    assert t.get_field_status("movie", "Air", "plot")["fallback_checks"] == 2
    t.reset_field_clock("movie", "Air", "plot", "2026-09-15")
    row = t.get_field_status("movie", "Air", "plot")
    t.close()
    assert (row["from_fallback"], row["fallback_checks"]) == (1, 0)
    assert row["written_value"] == "fp"


def test_reset_field_clock_records_source_votes_and_fallback(tmp_path):
    t = _tracker_with_item(tmp_path)
    t.record_field_fetch("movie", "Air", "plot", None, source="tmdb", vote_count=5)
    t.reset_field_clock(
        "movie", "Air", "plot", "2026-09-15", source="tvdb", from_fallback=True,
    )
    row = t.get_field_status("movie", "Air", "plot")
    assert (row["source"], row["vote_count"], row["from_fallback"]) == ("tvdb", 5, 1)
    t.reset_field_clock("movie", "Air", "plot", "2026-09-15", vote_count=9)
    row = t.get_field_status("movie", "Air", "plot")
    assert (row["source"], row["vote_count"], row["from_fallback"]) == ("tvdb", 9, 1)
    t.reset_field_clock("movie", "Air", "plot", "2026-09-15", from_fallback=False)
    row = t.get_field_status("movie", "Air", "plot")
    t.reset_field_clock("movie", "Air", "tagline", "2026-09-15", from_fallback=True)
    inserted = t.get_field_status("movie", "Air", "tagline")
    t.close()
    assert row["from_fallback"] == 0
    assert (inserted["from_fallback"], inserted["fallback_checks"]) == (1, 0)


# ======================================================================
# Tests: adopt_identity
# =============================================================================


def _row_count(db):
    return db._conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]


def test_adopt_identity_renames_the_same_kodi_items_row(tmp_path):
    # metamender wrote an IMDb id to a show keyed on "title (year)"; the
    # next scan computes imdb:<id> for the same Kodi item.
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("tvshow", "De Snorkels (1984)", kodi_id=7, imdb_id="tt0086798")
    db.record_field_fetch("tvshow", "De Snorkels (1984)", "plot", next_retry=None, source="tmdb")
    db.commit()

    assert db.adopt_identity("tvshow", "imdb:tt0086798", 7) == "De Snorkels (1984)"

    assert db.get_item("tvshow", "De Snorkels (1984)") is None
    assert db.get_item("tvshow", "imdb:tt0086798")["kodi_id"] == 7
    assert db.get_field_status("tvshow", "imdb:tt0086798", "plot")["fetch_count"] == 1
    assert _row_count(db) == 1
    db.close()


def test_adopt_identity_matches_tmdb_ids(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Foo (2001)", kodi_id=3, tmdb_id="170")
    assert db.adopt_identity("movie", "tmdb:170", 3) == "Foo (2001)"
    assert db.get_item("movie", "tmdb:170") is not None
    db.close()


def test_adopt_identity_moves_the_set_move(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Foo (2001)", kodi_id=3, tmdb_id="170")
    db.record_set_move("Foo (2001)", 3, "Foo Collection", 9, "2026-11-01")
    db.lock_set_move("Foo (2001)")
    assert db.adopt_identity("movie", "tmdb:170", 3) == "Foo (2001)"
    assert db.get_set_move("Foo (2001)") is None
    move = db.get_set_move("tmdb:170")
    assert (move["kodi_id"], move["to_setid"], move["locked"]) == (3, 9, 1)
    db.close()


def test_adopt_identity_noop_when_identity_exists(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "imdb:tt1", kodi_id=3, imdb_id="tt1")
    db.upsert_item("movie", "Foo (2001)", kodi_id=3, imdb_id="tt1")
    assert db.adopt_identity("movie", "imdb:tt1", 3) is None
    assert db.get_item("movie", "Foo (2001)") is not None
    db.close()


def test_adopt_identity_needs_the_same_kodi_item(tmp_path):
    # Another Kodi item that resolved to the same id keeps its own row.
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Foo (2001)", kodi_id=3, imdb_id="tt1")
    assert db.adopt_identity("movie", "imdb:tt1", 4) is None
    assert db.get_item("movie", "Foo (2001)") is not None
    db.close()


def test_adopt_identity_needs_the_matching_id(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Foo (2001)", kodi_id=3, imdb_id="tt2")
    assert db.adopt_identity("movie", "imdb:tt1", 3) is None
    db.close()


def test_adopt_identity_ignores_identities_without_an_id(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("episode", "Show S01E01", kodi_id=3)
    assert db.adopt_identity("episode", "Show S01E02", 3) is None
    assert db.adopt_identity("movie", "Bar (1999)", 3) is None
    db.close()


def test_known_kodi_ids_per_media_type(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", kodi_id=3)
    db.upsert_item("movie", "tmdb:2", kodi_id=5)
    db.upsert_item("movie", "Foo (2001)")
    db.upsert_item("tvshow", "tmdb:9", kodi_id=4)
    assert db.known_kodi_ids("movie") == {3, 5}
    assert db.known_kodi_ids("episode") == set()
    db.close()


def test_forget_item_fields_only_touches_that_item(tmp_path):
    t = _tracker_with_item(tmp_path)
    t.upsert_item("movie", "Other", kodi_id=3)
    t.upsert_item("episode", "Air", kodi_id=2)
    t.record_field_fetch("movie", "Air", "plot", None, settings_fp="a")
    t.record_field_fetch("movie", "Air", "tagline", None, settings_fp="b")
    t.record_field_fetch("movie", "Other", "plot", None, settings_fp="c")
    t.record_field_fetch("episode", "Air", "plot", None, settings_fp="d")
    assert t.forget_item_fields("movie", "Air", ["tagline"]) == 1
    assert t.forget_item_fields("movie", "Air", ["tagline"]) == 0
    fps = (t.get_field_status("movie", "Air", "plot")["settings_fp"],
           t.get_field_status("movie", "Air", "tagline")["settings_fp"],
           t.get_field_status("movie", "Other", "plot")["settings_fp"],
           t.get_field_status("episode", "Air", "plot")["settings_fp"])
    t.close()
    assert fps == (None, "b", "c", "d")


def test_forget_item_fields_with_nothing_enabled_clears_every_field(tmp_path):
    t = _tracker_with_item(tmp_path)
    t.record_field_fetch("movie", "Air", "plot", None, settings_fp="a")
    assert t.forget_item_fields("movie", "Air", []) == 1
    fp = t.get_field_status("movie", "Air", "plot")["settings_fp"]
    t.close()
    assert fp is None


def test_record_manual_check_keeps_the_clock(tmp_path):
    t = _tracker_with_item(tmp_path)
    for _ in range(3):
        t.record_field_fetch("movie", "Air", "plot", "2027-01-01", settings_fp="a")
    t.record_manual_check("movie", "Air", "plot", settings_fp="b",
                          written_value="P", source="tmdb", from_fallback=True)
    row = t.get_field_status("movie", "Air", "plot")
    t.close()
    assert (row["fetch_count"], row["next_retry"]) == (3, "2027-01-01")
    assert (row["settings_fp"], row["written_value"], row["source"],
            row["from_fallback"]) == ("b", "P", "tmdb", 1)


# Number-matched episodes (engine/numbermatch.py)

def test_number_match_columns_round_trip(tmp_path):
    db = TrackerDB(str(tmp_path / "t.db"))
    db.upsert_item("episode", "Show S01E03", orig_title="Aflevering 3",
                   orig_aired="2019-11-12", number_matched=1)
    row = db.get_item("episode", "Show S01E03")
    assert row["orig_title"] == "Aflevering 3"
    assert row["orig_aired"] == "2019-11-12"
    assert row["number_matched"] == 1


def test_clear_number_match_drops_ids_keeps_originals(tmp_path):
    db = TrackerDB(str(tmp_path / "t.db"))
    db.upsert_item("episode", "Show S01E03", tmdb_id="11", tvdb_id="22",
                   imdb_id="tt3", tmdb_season=1, orig_title="Real title",
                   orig_aired="2019-11-12", number_matched=1)
    db.clear_number_match("episode", "Show S01E03")
    row = db.get_item("episode", "Show S01E03")
    assert (row["tmdb_id"], row["tvdb_id"], row["imdb_id"], row["tmdb_season"]) == (
        None, None, None, None)
    assert row["number_matched"] == 0
    assert (row["orig_title"], row["orig_aired"]) == ("Real title", "2019-11-12")


def test_tracked_show_ids(tmp_path):
    db = TrackerDB(str(tmp_path / "t.db"))
    db.upsert_item("tvshow", "tmdb:1", kodi_id=10)
    db.upsert_item("tvshow", "tmdb:2")
    db.upsert_item("episode", "Show S01E01", kodi_id=11)
    assert db.get_tracked_show_ids() == frozenset({10})


# ---------------------------------------------------------------------------
# Reasons, kept originals, locks and match notes (item details window)
# ---------------------------------------------------------------------------

def _db_with_movie(tmp_path, identity="Heat (1995)"):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", identity, kodi_id=7)
    return db


def test_keep_round_trip_preserves_lists_and_empty(tmp_path):
    db = _db_with_movie(tmp_path)
    db.keep_original("movie", "Heat (1995)", "genre", ["Drama", "Crime"])
    db.keep_original("movie", "Heat (1995)", "tagline", "")
    keep = db.get_keep("movie", "Heat (1995)")
    assert keep["genre"] == {
        "original": ["Drama", "Crime"], "has_original": True, "locked": False,
        "written_fp": None,
    }
    assert keep["tagline"]["original"] == ""
    assert keep["tagline"]["has_original"] is True
    assert db.get_keep("movie", "Other (2000)") == {}
    db.close()


def test_lock_and_unlock(tmp_path):
    db = _db_with_movie(tmp_path)
    db.set_locked("movie", "Heat (1995)", "plot", True)
    assert db.locked_fields("movie", "Heat (1995)") == frozenset({"plot"})
    keep = db.get_keep("movie", "Heat (1995)")["plot"]
    assert keep["locked"] is True and keep["has_original"] is False
    # Keeping an original leaves the lock alone.
    db.keep_original("movie", "Heat (1995)", "plot", "old plot")
    assert db.locked_fields("movie", "Heat (1995)") == frozenset({"plot"})
    # Locking leaves a kept original alone.
    db.set_locked("movie", "Heat (1995)", "plot", False)
    assert db.locked_fields("movie", "Heat (1995)") == frozenset()
    keep = db.get_keep("movie", "Heat (1995)")["plot"]
    assert keep["original"] == "old plot" and keep["has_original"] is True
    db.close()


def test_reset_tracker_keeps_originals_and_locks(tmp_path):
    db = _db_with_movie(tmp_path)
    db.record_field_fetch("movie", "Heat (1995)", "plot", "2030-01-01")
    db.keep_original("movie", "Heat (1995)", "plot", "old plot")
    db.set_locked("movie", "Heat (1995)", "plot", True)
    db.set_written_fp("movie", "Heat (1995)", "plot", "fp-of-ours")
    assert db.clear_field_status() == 1
    assert db.get_field_status("movie", "Heat (1995)", "plot") is None
    keep = db.get_keep("movie", "Heat (1995)")["plot"]
    assert keep == {"original": "old plot", "has_original": True, "locked": True,
                    "written_fp": "fp-of-ours"}
    db.close()


def test_adopt_carries_keep_rows(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Heat (1995)", kodi_id=7, imdb_id="tt0113277")
    db.keep_original("movie", "Heat (1995)", "plot", "old plot")
    assert db.adopt_identity("movie", "imdb:tt0113277", 7) == "Heat (1995)"
    keep = db.get_keep("movie", "imdb:tt0113277")
    assert keep["plot"]["original"] == "old plot"
    assert db.get_keep("movie", "Heat (1995)") == {}
    db.close()


def test_prune_drops_keep_rows_of_pruned_items(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Old", kodi_id=1)
    db.upsert_item("movie", "Fresh", kodi_id=2)
    db.update_last_seen("movie", "Old", "2020-01-01")
    db.update_last_seen("movie", "Fresh", "2030-01-01")
    db.set_locked("movie", "Old", "plot", True)
    db.set_locked("movie", "Fresh", "plot", True)
    assert db.prune_orphans("movie", "2025-01-01") == 1
    rows = db._conn.execute("SELECT COUNT(*) FROM field_keep").fetchone()[0]
    assert rows == 1
    assert db.locked_fields("movie", "Fresh") == frozenset({"plot"})
    db.close()


def test_reason_recorded_with_a_fetch_and_alone(tmp_path):
    db = _db_with_movie(tmp_path)
    ident = "Heat (1995)"
    db.record_field_fetch("movie", ident, "plot", "2030-01-01", reason="updated")
    row = db.get_field_status("movie", ident, "plot")
    assert row["last_reason"] == "updated" and row["fetch_count"] == 1

    # A fetch without a reason keeps the stored one.
    db.record_field_fetch("movie", ident, "plot", "2030-01-01")
    assert db.get_field_status("movie", ident, "plot")["last_reason"] == "updated"

    db.record_manual_check("movie", ident, "plot", "fp", reason="unchanged")
    assert db.get_field_status("movie", ident, "plot")["last_reason"] == "unchanged"

    db.reset_field_clock("movie", ident, "plot", "2030-01-01", reason="nfo")
    assert db.get_field_status("movie", ident, "plot")["last_reason"] == "nfo"

    # A reason alone creates a row without advancing any clock.
    db.record_field_reason("movie", ident, "tagline", "locked")
    row = db.get_field_status("movie", ident, "tagline")
    assert row["last_reason"] == "locked"
    assert row["fetch_count"] == 0 and row["fetched_at"] is None
    db.record_field_reason("movie", ident, "tagline", "unchecked")
    row = db.get_field_status("movie", ident, "tagline")
    assert row["last_reason"] == "unchecked" and row["fetch_count"] == 0
    # An unknown item is a no-op.
    db.record_field_reason("movie", "Nope", "plot", "locked")
    db.close()


def test_match_note_round_trip(tmp_path):
    db = _db_with_movie(tmp_path)
    db.upsert_item("movie", "Heat (1995)", match_note='{"by": "number"}')
    assert db.get_item("movie", "Heat (1995)")["match_note"] == '{"by": "number"}'
    db.upsert_item("movie", "Heat (1995)", kodi_id=8)
    assert db.get_item("movie", "Heat (1995)")["match_note"] == '{"by": "number"}'
    db.close()


def test_written_fp_leaves_original_and_lock_alone(tmp_path):
    db = _db_with_movie(tmp_path)
    db.set_written_fp("movie", "Heat (1995)", "plot", "fp1")
    keep = db.get_keep("movie", "Heat (1995)")["plot"]
    assert keep == {"original": None, "has_original": False, "locked": False,
                    "written_fp": "fp1"}
    db.keep_original("movie", "Heat (1995)", "plot", "old plot")
    db.set_locked("movie", "Heat (1995)", "plot", True)
    db.set_written_fp("movie", "Heat (1995)", "plot", "fp2")
    keep = db.get_keep("movie", "Heat (1995)")["plot"]
    assert keep == {"original": "old plot", "has_original": True, "locked": True,
                    "written_fp": "fp2"}
    db.close()


def test_adoptable_identity_finds_the_row_without_renaming(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Foo (2001)", kodi_id=3, imdb_id="tt1")
    db.keep_original("movie", "Foo (2001)", "plot", "old")
    db.commit()
    assert db.adoptable_identity("movie", "imdb:tt1", 3) == "Foo (2001)"
    assert db.get_item("movie", "Foo (2001)") is not None
    assert db.get_item("movie", "imdb:tt1") is None
    # Same rules as adopt_identity: another Kodi item, a different id, an
    # identity that already has a row, an identity without an id.
    assert db.adoptable_identity("movie", "imdb:tt1", 4) is None
    assert db.adoptable_identity("movie", "imdb:tt2", 3) is None
    assert db.adoptable_identity("movie", "Foo (2001)", 3) is None
    db.upsert_item("movie", "imdb:tt1", kodi_id=9, imdb_id="tt1")
    assert db.adoptable_identity("movie", "imdb:tt1", 3) is None
    db.close()


def test_adopt_identity_carries_the_kept_original_and_lock(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Foo (2001)", kodi_id=3, imdb_id="tt1")
    db.keep_original("movie", "Foo (2001)", "plot", "old")
    db.set_locked("movie", "Foo (2001)", "genre", True)
    db.commit()
    assert db.adopt_identity("movie", "imdb:tt1", 3) == "Foo (2001)"
    keep = db.get_keep("movie", "imdb:tt1")
    assert keep["plot"]["original"] == "old" and keep["genre"]["locked"] is True
    assert db.get_keep("movie", "Foo (2001)") == {}
    db.close()


def test_open_does_not_wait_for_another_connections_write(tmp_path):
    """A scan holds the write lock from upsert_item until its commit, across
    provider calls; opening a second tracker (the details window) must not
    need it once the schema is current."""
    import threading

    path = str(tmp_path / "backfill.db")
    scan = TrackerDB(path)
    scan.upsert_item("movie", "Heat (1995)", "Heat")  # uncommitted write
    result: dict[str, object] = {}

    def open_second():
        try:
            other = TrackerDB(path)
            result["item"] = other.get_item("movie", "Heat (1995)")
            other.close()
        except Exception as exc:  # pragma: no cover - the failure path
            result["error"] = exc

    worker = threading.Thread(target=open_second, daemon=True)
    worker.start()
    worker.join(timeout=2)
    try:
        assert not worker.is_alive(), "TrackerDB() waited for the write lock"
        assert "error" not in result
        assert result["item"] is None  # the uncommitted row is not visible
    finally:
        scan.commit()
        worker.join()
        scan.close()


def test_set_locked_and_forget_fingerprint_report_a_failed_write(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Heat (1995)", "Heat")
    db.commit()
    assert db.set_locked("movie", "Heat (1995)", "plot", True) is True
    assert db.forget_field_fingerprint("movie", "Heat (1995)", "plot") is True
    assert db.forget_first_fp("movie", "Heat (1995)", "poster") is True
    db.commit()
    db._conn.execute("PRAGMA query_only = ON")
    assert db.set_locked("movie", "Heat (1995)", "plot", False) is False
    assert db.forget_field_fingerprint("movie", "Heat (1995)", "plot") is False
    assert db.forget_first_fp("movie", "Heat (1995)", "poster") is False
    db.close()


def test_move_keep_replaces_stray_rows_at_the_destination(tmp_path):
    # A field_keep row can outlive its items row (a pruned or reset item);
    # the moved rows are the item now at that identity, so they win.
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Heat (1995)", kodi_id=7, imdb_id="tt0113277")
    db.keep_original("movie", "Heat (1995)", "plot", "old plot")
    db.set_locked("movie", "imdb:tt0113277", "plot", True)
    db.keep_original("movie", "imdb:tt0113277", "plot", "stray plot")
    db.set_locked("movie", "imdb:tt0113277", "tagline", True)
    assert db.adopt_identity("movie", "imdb:tt0113277", 7) == "Heat (1995)"
    keep = db.get_keep("movie", "imdb:tt0113277")
    assert keep["plot"] == {"original": "old plot", "has_original": True,
                            "locked": False, "written_fp": None}
    # A stray row for a field the item has no row for is left as it was.
    assert keep["tagline"]["locked"] is True
    db.close()


# ---------------------------------------------------------------------------
# art_seen: the art URL fingerprint MetaMender first saw on an item
# ---------------------------------------------------------------------------


def test_first_fp_round_trip(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert db.get_first_fp("movie", "tmdb:1", "poster") is None
    db.set_first_fp("movie", "tmdb:1", "poster", "fp-a")
    db.commit()
    assert db.get_first_fp("movie", "tmdb:1", "poster") == "fp-a"
    assert db.get_first_fp("movie", "tmdb:1", "thumb") is None
    db.forget_first_fp("movie", "tmdb:1", "poster")
    db.commit()
    assert db.get_first_fp("movie", "tmdb:1", "poster") is None
    db.close()


def test_art_seen_table_created_on_existing_v5_db(tmp_path):
    """A database from before art_seen existed keeps its progress and gains
    the table, without a schema bump."""
    path = str(tmp_path / "backfill.db")
    db = TrackerDB(path)
    db.upsert_item("movie", "tmdb:1", title="M", kodi_id=1)
    db.record_field_fetch("movie", "tmdb:1", "plot", next_retry="2030-01-01")
    db.commit()
    db._conn.execute("DROP TABLE IF EXISTS art_seen")
    db._conn.commit()
    db.close()

    db = TrackerDB(path)
    assert db.get_scan_state("schema_version") == str(SCHEMA_VERSION)
    assert db.get_field_status_map("movie", "tmdb:1")["plot"]["fetch_count"] == 1
    db.set_first_fp("movie", "tmdb:1", "poster", "fp-a")
    db.commit()
    assert db.get_first_fp("movie", "tmdb:1", "poster") == "fp-a"
    db.close()


def test_art_seen_survives_reset_tracker(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.set_first_fp("movie", "tmdb:1", "poster", "fp-a")
    db.commit()
    db.clear_field_status()
    assert db.get_first_fp("movie", "tmdb:1", "poster") == "fp-a"
    db.close()


def test_prune_removes_art_seen(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="Gone", kodi_id=1)
    db.update_last_seen("movie", "tmdb:1", "2020-01-01")
    db.upsert_item("movie", "tmdb:2", title="Here", kodi_id=2)
    db.update_last_seen("movie", "tmdb:2", "2030-01-01")
    db.set_first_fp("movie", "tmdb:1", "poster", "fp-gone")
    db.set_first_fp("movie", "tmdb:2", "poster", "fp-here")
    db.commit()
    assert db.prune_orphans("movie", "2025-01-01") == 1
    assert db.get_first_fp("movie", "tmdb:1", "poster") is None
    assert db.get_first_fp("movie", "tmdb:2", "poster") == "fp-here"
    db.close()


def test_adopted_identity_keeps_first_fp(tmp_path):
    """The first-seen poster moves with the item's rows when its identity
    changes, so a later change is still told from the first one."""
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Film (2020)", title="Film", kodi_id=7, imdb_id="tt1")
    db.set_first_fp("movie", "Film (2020)", "poster", "fp-a")
    db.commit()
    assert db.adopt_identity("movie", "imdb:tt1", 7) == "Film (2020)"
    assert db.get_first_fp("movie", "imdb:tt1", "poster") == "fp-a"
    assert db.get_first_fp("movie", "Film (2020)", "poster") is None
    db.close()


# ---------------------------------------------------------------------------
# art_checks: when a local art file was last found to exist
# ---------------------------------------------------------------------------


def test_art_check_round_trip(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert db.get_art_check("movie", "tmdb:1", "poster") is None
    db.set_art_check("movie", "tmdb:1", "poster", "fp-a", "2026-11-01")
    db.commit()
    assert db.get_art_check("movie", "tmdb:1", "poster") == ("fp-a", "2026-11-01")
    db.set_art_check("movie", "tmdb:1", "poster", "fp-b", "2026-11-08")
    db.commit()
    assert db.get_art_check("movie", "tmdb:1", "poster") == ("fp-b", "2026-11-08")
    assert db.get_art_check("movie", "tmdb:1", "fanart") is None
    db.close()


def test_art_checks_table_created_on_existing_db(tmp_path):
    """A database from before art_checks existed keeps its progress and gains
    the table, without a schema bump."""
    path = str(tmp_path / "backfill.db")
    db = TrackerDB(path)
    db.upsert_item("movie", "tmdb:1", title="M", kodi_id=1)
    db.record_field_fetch("movie", "tmdb:1", "plot", next_retry="2030-01-01")
    db.commit()
    db._conn.execute("DROP TABLE IF EXISTS art_checks")
    db._conn.commit()
    db.close()

    db = TrackerDB(path)
    assert db.get_scan_state("schema_version") == str(SCHEMA_VERSION)
    assert db.get_field_status_map("movie", "tmdb:1")["plot"]["fetch_count"] == 1
    db.set_art_check("movie", "tmdb:1", "poster", "fp-a", "2026-11-01")
    db.commit()
    assert db.get_art_check("movie", "tmdb:1", "poster") == ("fp-a", "2026-11-01")
    db.close()


def test_prune_removes_art_checks(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "tmdb:1", title="Gone", kodi_id=1)
    db.update_last_seen("movie", "tmdb:1", "2020-01-01")
    db.upsert_item("movie", "tmdb:2", title="Here", kodi_id=2)
    db.update_last_seen("movie", "tmdb:2", "2030-01-01")
    db.set_art_check("movie", "tmdb:1", "poster", "fp-gone", "2026-11-01")
    db.set_art_check("movie", "tmdb:2", "poster", "fp-here", "2026-11-01")
    db.commit()
    assert db.prune_orphans("movie", "2025-01-01") == 1
    assert db.get_art_check("movie", "tmdb:1", "poster") is None
    assert db.get_art_check("movie", "tmdb:2", "poster") == ("fp-here", "2026-11-01")
    db.close()


def test_adopted_identity_keeps_art_check(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Film (2020)", title="Film", kodi_id=7, imdb_id="tt1")
    db.set_art_check("movie", "Film (2020)", "poster", "fp-a", "2026-11-01")
    db.commit()
    assert db.adopt_identity("movie", "imdb:tt1", 7) == "Film (2020)"
    assert db.get_art_check("movie", "imdb:tt1", "poster") == ("fp-a", "2026-11-01")
    assert db.get_art_check("movie", "Film (2020)", "poster") is None
    db.close()


# ---------------------------------------------------------------------------
# Movie sets: member collections, set names and set moves
# ---------------------------------------------------------------------------


def test_movie_collection_round_trip(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert db.get_movie_collection("603") is None
    db.set_movie_collection("603", "2344", "2026-11-01")
    db.set_movie_collection("550", "", "2026-11-01")
    db.commit()
    assert db.get_movie_collection("603") == "2344"
    assert db.get_movie_collection("550") == ""
    db.set_movie_collection("603", "9999", "2026-11-08")
    db.commit()
    assert db.get_movie_collection("603") == "9999"
    assert db.get_movie_collection_row("603") == {
        "collection_id": "9999", "checked_on": "2026-11-08"}
    assert db.get_movie_collection_row("1") is None
    db.close()


def test_movie_collection_row_reads_null_columns_as_empty(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db._conn.execute(
        "INSERT INTO movie_collections (tmdb_id, collection_id, checked_on)"
        " VALUES ('7', '', NULL)")
    db._conn.commit()
    assert db.get_movie_collection_row("7") == {"collection_id": "", "checked_on": ""}
    db.close()


def test_set_names_round_trip(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert db.get_set_names("collection:86066") == frozenset()
    db.add_set_names("collection:86066",
                     ["Despicable Me Collection", "  Verschrikkelijke Ikke Collectie ", "", "   "])
    db.add_set_names("collection:86066", ["DESPICABLE ME COLLECTION"])
    db.add_set_names("collection:2150", ["Shrek Collection"])
    db.commit()
    assert db.get_set_names("collection:86066") == frozenset({
        "despicable me collection", "verschrikkelijke ikke collectie"})
    db.close()


def test_set_move_round_trip_and_lock(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert db.get_set_move("tmdb:1") is None
    db.record_set_move("tmdb:1", 7, "Despicable Me Collection", 4, "2026-11-01")
    db.record_set_move("tmdb:2", 8, "Despicable Me Collection", 4, "2026-11-02")
    db.record_set_move("tmdb:3", 9, "Shrek Collection", 5, "2026-11-01")
    db.commit()
    assert db.get_set_move("tmdb:1") == {
        "kodi_id": 7, "from_name": "Despicable Me Collection", "to_setid": 4,
        "moved_on": "2026-11-01", "locked": 0}
    assert [m["identity"] for m in db.moves_into(4)] == ["tmdb:1", "tmdb:2"]
    # A movie Kodi re-added is moved again: the record follows it.
    db.record_set_move("tmdb:1", 70, "Despicable Me", 4, "2026-11-09")
    db.commit()
    assert db.get_set_move("tmdb:1")["kodi_id"] == 70
    db.lock_set_move("tmdb:1")
    db.record_set_move("tmdb:1", 71, "Other", 6, "2026-11-10")
    db.commit()
    move = db.get_set_move("tmdb:1")
    assert move["locked"] == 1 and move["kodi_id"] == 70 and move["to_setid"] == 4
    db.close()


def test_merged_set_names_round_trip(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.add_merged_set_names("collection:1", [" My Mario ", "", "Super Mario"])
    db.add_set_names("collection:1", ["SUPER MARIO"])
    # Known names are both kinds; merged names leave out a name TMDB's
    # (or MetaMender's) set_names also holds, so that one stays a target.
    assert db.get_set_names("collection:1") == frozenset({"my mario", "super mario"})
    assert db.get_merged_set_names("collection:1") == frozenset({"my mario"})
    assert db.get_merged_set_names("collection:2") == frozenset()


def test_prune_clears_merged_names(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    for identity, seen in (("collection:1", "2020-01-01"), ("collection:2", "2030-01-01")):
        db.upsert_item("set", identity, title=identity, kodi_id=1)
        db.update_last_seen("set", identity, seen)
    db.add_merged_set_names("collection:1", ["Gone"])
    db.add_merged_set_names("collection:2", ["Here"])
    db.commit()
    assert db.prune_orphans("set", "2025-01-01") == 1
    assert db.get_merged_set_names("collection:1") == frozenset()
    assert db.get_merged_set_names("collection:2") == frozenset({"here"})


def test_prune_removes_set_names_and_moves(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    for media_type, identity, seen in (
            ("set", "collection:1", "2020-01-01"), ("set", "collection:2", "2030-01-01"),
            ("movie", "tmdb:1", "2020-01-01"), ("movie", "tmdb:2", "2030-01-01")):
        db.upsert_item(media_type, identity, title=identity, kodi_id=1)
        db.update_last_seen(media_type, identity, seen)
    db.add_set_names("collection:1", ["Gone"])
    db.add_set_names("collection:2", ["Here"])
    db.record_set_move("tmdb:1", 1, "Gone", 3, "2026-11-01")
    db.record_set_move("tmdb:2", 2, "Here", 3, "2026-11-01")
    db.record_set_seen([("tmdb:1", 1, 3), ("tmdb:2", 2, 3)], "2026-11-01")
    db.set_movie_collection("1", "86066", "2020-01-01")
    db.commit()
    assert db.prune_orphans("set", "2025-01-01") == 1
    assert db.get_set_names("collection:1") == frozenset()
    assert db.get_set_names("collection:2") == frozenset({"here"})
    assert db.get_set_move("tmdb:1") is not None
    assert db.prune_orphans("movie", "2025-01-01") == 1
    assert db.get_set_move("tmdb:1") is None
    assert db.get_set_move("tmdb:2") is not None
    assert db.get_set_seen("tmdb:1") is None
    assert db.get_set_seen("tmdb:2") is not None
    # Member collections are never pruned.
    assert db.get_movie_collection("1") == "86066"
    db.close()


def test_set_tables_created_on_existing_db(tmp_path):
    """A database from before the set tables existed gains them, keeping its
    progress, without a schema bump."""
    path = str(tmp_path / "backfill.db")
    db = TrackerDB(path)
    db.upsert_item("movie", "tmdb:1", title="Kept", kodi_id=1)
    db.commit()
    for table in ("movie_collections", "set_names", "set_moves", "set_seen"):
        db._conn.execute("DROP TABLE {}".format(table))
    db.commit()
    db.close()
    db = TrackerDB(path)
    assert db.get_item("movie", "tmdb:1") is not None
    db.set_movie_collection("603", "2344", "2026-11-01")
    db.add_set_names("collection:2344", ["The Matrix Collection"])
    db.record_set_move("tmdb:1", 1, "Matrix", 4, "2026-11-01")
    db.record_set_seen([("tmdb:1", 1, 4)], "2026-11-01")
    db.commit()
    assert db.get_movie_collection("603") == "2344"
    assert db.get_set_seen("tmdb:1")["setid"] == 4
    db.close()


def test_set_seen_is_replaced_until_locked(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.record_set_seen([("tmdb:1", 70, 4)], "2026-11-01")
    db.record_set_seen([("tmdb:1", 71, 6)], "2026-11-02")
    assert db.get_set_seen("tmdb:1") == {
        "kodi_id": 71, "setid": 6, "seen_on": "2026-11-02", "locked": 0}
    db.lock_set_seen("tmdb:1")
    db.record_set_seen([("tmdb:1", 72, 8)], "2026-11-03")
    assert db.get_set_seen("tmdb:1") == {
        "kodi_id": 71, "setid": 6, "seen_on": "2026-11-02", "locked": 1}
    db.close()


# ----------------------------------------------------------------------
# Setter success reporting, pick provenance and slot write-back
# ----------------------------------------------------------------------


class _FailingConn:
    """Connection stand-in whose execute raises, as a locked database does."""

    def __init__(self, real):
        self._real = real

    def execute(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    def __getattr__(self, name):
        return getattr(self._real, name)


def _tracked(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("movie", "Heat (1995)", kodi_id=1, tmdb_id="1")
    return db


def _fail_writes(db):
    db._conn = _FailingConn(db._conn)


def test_keep_original_reports_success(tmp_path):
    db = _tracked(tmp_path)
    assert db.keep_original("movie", "Heat (1995)", "poster", "a") is True
    _fail_writes(db)
    assert db.keep_original("movie", "Heat (1995)", "poster", "b") is False


def test_set_written_fp_reports_success(tmp_path):
    db = _tracked(tmp_path)
    assert db.set_written_fp("movie", "Heat (1995)", "poster", "fp") is True
    _fail_writes(db)
    assert db.set_written_fp("movie", "Heat (1995)", "poster", "fp2") is False


def test_record_field_reason_reports_success(tmp_path):
    db = _tracked(tmp_path)
    assert db.record_field_reason("movie", "Heat (1995)", "poster", "r") is True
    db._conn = _FailingConn(db._conn)
    db._get_item_id = lambda *a: 1
    assert db.record_field_reason("movie", "Heat (1995)", "poster", "r2") is False


def test_record_field_reason_untracked_is_success(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert db.record_field_reason("movie", "Nope", "poster", "r") is True
    assert db._conn.execute("SELECT COUNT(*) FROM field_status").fetchone()[0] == 0


def test_record_pick_sets_value_and_source(tmp_path):
    db = _tracked(tmp_path)
    assert db.record_pick("movie", "Heat (1995)", "poster", "fp1", "fanart:user")
    db.commit()
    row = db.get_field_status_map("movie", "Heat (1995)")["poster"]
    assert row["written_value"] == "fp1"
    assert row["source"] == "fanart:user"
    assert row["fetch_count"] == 0


def test_record_pick_leaves_the_clock_alone(tmp_path):
    db = _tracked(tmp_path)
    db.record_field_fetch("movie", "Heat (1995)", "poster", next_retry="2027-01-01",
                          source="tmdb", settings_fp="sfp", fallback_recheck=True)
    db.record_field_fetch("movie", "Heat (1995)", "poster", next_retry="2027-01-01",
                          source="tmdb", settings_fp="sfp", fallback_recheck=True)
    db.record_field_fetch("movie", "Heat (1995)", "poster", next_retry="2027-01-01",
                          source="tmdb", settings_fp="sfp")
    db._conn.execute("UPDATE field_status SET fetch_count = 3, fallback_checks = 2")
    db.commit()
    cols = ("fetch_count", "next_retry", "settings_fp", "fallback_checks")
    before = {c: db.get_field_status_map("movie", "Heat (1995)")["poster"][c] for c in cols}
    db.record_pick("movie", "Heat (1995)", "poster", "fp1", "fanart:user")
    db.commit()
    after = {c: db.get_field_status_map("movie", "Heat (1995)")["poster"][c] for c in cols}
    assert after == before
    assert before["fetch_count"] == 3 and before["fallback_checks"] == 2


def test_record_pick_untracked_fails_and_writes_nothing(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert db.record_pick("movie", "Nope", "poster", "fp1", "x") is False
    assert db._conn.execute("SELECT COUNT(*) FROM field_status").fetchone()[0] == 0


def test_read_slot_tells_whether_the_item_is_tracked(tmp_path):
    db = _tracked(tmp_path)
    assert db.read_slot("movie", "Heat (1995)", "poster").tracked is True
    assert db.read_slot("movie", "Nope", "poster").tracked is False


def test_read_slot_of_an_untracked_item_keeps_its_keep_row(tmp_path):
    """An item without a row can still have a field_keep row (keep rows are
    keyed by identity); the snapshot carries it and no status."""
    db = _tracked(tmp_path)
    assert db.read_slot("movie", "Nope", "poster") == SlotState(None, None, False)
    db.set_locked("movie", "Nope", "poster", True)
    saved = db.read_slot("movie", "Nope", "poster")
    assert saved.tracked is False and saved.status is None
    assert saved.keep is not None and saved.keep["locked"] is True


def test_record_pick_reports_a_failed_write(tmp_path):
    db = _tracked(tmp_path)
    _fail_writes(db)
    db._get_item_id = lambda *a: 1
    with patch.object(tracker_mod, "log") as log:
        assert db.record_pick("movie", "Heat (1995)", "poster", "fp1", "fanart:user") is False
    log.exception.assert_called_once()
    assert log.exception.call_args.kwargs["event"] == "tracker.error"


def test_write_back_slot_reports_a_failed_write(tmp_path):
    db = _tracked(tmp_path)
    saved = db.read_slot("movie", "Heat (1995)", "poster")
    _fail_writes(db)
    with patch.object(tracker_mod, "log") as log:
        assert db.write_back_slot("movie", "Heat (1995)", "poster", saved) is False
    log.exception.assert_called_once()
    assert log.exception.call_args.kwargs["event"] == "tracker.error"


def test_write_back_removes_an_item_row_the_pick_created(tmp_path):
    db = _tracked(tmp_path)
    saved = db.read_slot("movie", "New (2020)", "poster")
    db.upsert_item("movie", "New (2020)", "New")
    db.set_locked("movie", "New (2020)", "poster", True)
    db.record_pick("movie", "New (2020)", "poster", "fp1", "fanart:user")
    db.record_field_reason("movie", "New (2020)", "poster", "locked")
    assert db.write_back_slot("movie", "New (2020)", "poster", saved) is True
    db.commit()
    assert db.get_item("movie", "New (2020)") is None
    assert db.get_keep("movie", "New (2020)") == {}
    assert db._conn.execute(
        "SELECT COUNT(*) FROM field_status").fetchone()[0] == len(
        db.get_field_status_map("movie", "Heat (1995)"))
    assert db.get_item("movie", "Heat (1995)") is not None


def test_write_back_removes_a_created_keep_row(tmp_path):
    db = _tracked(tmp_path)
    saved = db.read_slot("movie", "Heat (1995)", "poster")
    assert saved.keep is None and saved.status is None
    db.set_locked("movie", "Heat (1995)", "poster", True)
    db.keep_original("movie", "Heat (1995)", "poster", "old")
    db.set_written_fp("movie", "Heat (1995)", "poster", "fp")
    db.record_pick("movie", "Heat (1995)", "poster", "fp1", "fanart:user")
    db.record_field_reason("movie", "Heat (1995)", "poster", "picked")
    assert db.write_back_slot("movie", "Heat (1995)", "poster", saved) is True
    db.commit()
    assert "poster" not in db.get_keep("movie", "Heat (1995)")
    row = db.get_field_status_map("movie", "Heat (1995)")["poster"]
    assert row["written_value"] is None
    assert row["source"] is None
    assert row["last_reason"] is None
    assert row["fetch_count"] == 0


def test_write_back_restores_lock_original_and_has_original(tmp_path):
    db = _tracked(tmp_path)
    db.set_written_fp("movie", "Heat (1995)", "poster", "a")
    db.record_field_fetch("movie", "Heat (1995)", "poster", next_retry="2027-01-01",
                          source="tmdb", written_value="v0", reason="r0")
    db.set_locked("movie", "Heat (1995)", "poster", True)
    db.commit()
    raw = "SELECT original, has_original, locked, written_fp FROM field_keep"
    start_keep = tuple(db._conn.execute(raw).fetchone())
    assert start_keep[1] == 0
    saved = db.read_slot("movie", "Heat (1995)", "poster")
    db.set_locked("movie", "Heat (1995)", "poster", False)
    db.keep_original("movie", "Heat (1995)", "poster", ["x", "y"])
    db.set_written_fp("movie", "Heat (1995)", "poster", "b")
    db.record_pick("movie", "Heat (1995)", "poster", "fp1", "fanart:user")
    db.record_field_reason("movie", "Heat (1995)", "poster", "picked")
    db.write_back_slot("movie", "Heat (1995)", "poster", saved)
    db.commit()
    assert tuple(db._conn.execute(raw).fetchone()) == start_keep
    row = db.get_field_status_map("movie", "Heat (1995)")["poster"]
    assert (row["written_value"], row["source"], row["last_reason"]) == ("v0", "tmdb", "r0")


def test_write_back_round_trips_a_kept_original(tmp_path):
    db = _tracked(tmp_path)
    db.keep_original("movie", "Heat (1995)", "poster", ["é", ""])
    db.commit()
    raw = "SELECT original, has_original FROM field_keep"
    start = tuple(db._conn.execute(raw).fetchone())
    saved = db.read_slot("movie", "Heat (1995)", "poster")
    db.keep_original("movie", "Heat (1995)", "poster", "other")
    db.write_back_slot("movie", "Heat (1995)", "poster", saved)
    assert tuple(db._conn.execute(raw).fetchone()) == start


def test_show_ids_by_kodi_id(tmp_path):
    tracker = TrackerDB(str(tmp_path / "t.db"))
    tracker.upsert_item("tvshow", "tmdb:1", title="A", kodi_id=1, tmdb_id="1",
                        tvdb_id="2")
    tracker.update_last_seen("tvshow", "tmdb:1", "2026-12-13")
    tracker.upsert_item("tvshow", "B (2020)", title="B", kodi_id=2, imdb_id="tt3")
    tracker.upsert_item("tvshow", "no id", title="C")
    tracker.upsert_item("episode", "ep", title="E", kodi_id=9, tmdb_id="5")
    result = tracker.get_show_ids_by_kodi_id()
    tracker.close()
    assert result == {
        1: {"identity": "tmdb:1", "last_seen": "2026-12-13", "tmdb": "1", "tvdb": "2"},
        2: {"identity": "B (2020)", "last_seen": "", "imdb": "tt3"},
    }


def test_show_ids_by_kodi_id_leaves_out_a_shared_kodi_id(tmp_path):
    tracker = TrackerDB(str(tmp_path / "t.db"))
    tracker.upsert_item("tvshow", "old", title="Old", kodi_id=4, tmdb_id="7")
    tracker.upsert_item("tvshow", "new", title="New", kodi_id=4, tmdb_id="8")
    tracker.upsert_item("tvshow", "other", title="Other", kodi_id=5, tmdb_id="9")
    result = tracker.get_show_ids_by_kodi_id()
    tracker.close()
    assert set(result) == {5}


# ---------------------------------------------------------------------------
# Episode key: moving an episode's old row to its new key
# ---------------------------------------------------------------------------


def _episode_names(db):
    return {r[0] for r in db._conn.execute(
        "SELECT identity FROM items WHERE media_type = 'episode'")}


def _old_episode(db, identity, kodi_id, source_path, last_seen=None):
    db.upsert_item("episode", identity, kodi_id=kodi_id, source_path=source_path)
    if last_seen is not None:
        db.update_last_seen("episode", identity, last_seen)


def test_episode_key_moves_the_row_with_its_keep_art_and_clock(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02", 5, "f")
    db.keep_original("episode", "Show S01E02", "plot", "old plot")
    db.set_locked("episode", "Show S01E02", "title", True)
    db.set_first_fp("episode", "Show S01E02", "thumb", "fp-a")
    db.set_art_check("episode", "Show S01E02", "thumb", "pfp", "2026-12-01")
    db.record_field_fetch("episode", "Show S01E02", "plot", "2027-01-01", source="tmdb")
    db.commit()
    before = db.get_field_status("episode", "Show S01E02", "plot")

    assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") == "Show S01E02"

    assert _episode_names(db) == {"tmdb:1/S01E02"}
    keep = db.get_keep("episode", "tmdb:1/S01E02")
    assert keep["plot"]["original"] == "old plot"
    assert keep["title"]["locked"] is True
    assert db.get_keep("episode", "Show S01E02") == {}
    assert db.get_first_fp("episode", "tmdb:1/S01E02", "thumb") == "fp-a"
    assert db.get_art_check("episode", "tmdb:1/S01E02", "thumb") == ("pfp", "2026-12-01")
    after = db.get_field_status("episode", "tmdb:1/S01E02", "plot")
    assert (after["fetch_count"], after["next_retry"]) == (
        before["fetch_count"], before["next_retry"])
    db.close()


def test_episode_key_duplicate_row_moves_to_the_duplicate_key(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02|f2", 6, "f2")
    _old_episode(db, "Show S01E02", 5, "f")
    assert db.adopt_episode_key("tmdb:1/S01E02|f2", 6, "f2") == "Show S01E02|f2"
    assert _episode_names(db) == {"tmdb:1/S01E02|f2", "Show S01E02"}
    db.close()


def test_episode_key_with_a_bar_in_the_show_title_moves_as_plain(tmp_path):
    """A "|" in a title is part of the title, not a duplicate's file."""
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Love | Hate S01E02", 5, "f")
    assert db.adopt_episode_key("Love | Hate (2020)/S01E02", 5, "f") == "Love | Hate S01E02"
    assert _episode_names(db) == {"Love | Hate (2020)/S01E02"}
    db.close()


def test_episode_key_with_a_bar_in_the_show_title_keeps_the_duplicate(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Love | Hate S01E02|f2", 6, "f2")
    _old_episode(db, "Love | Hate S01E02", 5, "f")
    assert db.adopt_episode_key("tmdb:1/S01E02|f2", 6, "f2") == "Love | Hate S01E02|f2"
    assert _episode_names(db) == {"tmdb:1/S01E02|f2", "Love | Hate S01E02"}
    db.close()


def test_episode_key_reused_kodi_id_of_another_file_is_not_moved(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02", 5, "other")
    assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") is None
    assert _episode_names(db) == {"Show S01E02"}
    db.close()


def test_episode_key_row_without_file_moves_on_its_kodi_id(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02", 5, "")
    assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") == "Show S01E02"
    assert _episode_names(db) == {"tmdb:1/S01E02"}
    db.close()


def test_episode_key_other_numbers_are_not_moved(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E03", 5, "f")
    _old_episode(db, "Show S01E12", 5, "f")
    assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") is None
    db.close()


def test_episode_key_stale_and_live_rows_of_one_file(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Old S01E02", 3, "f", last_seen="2025-12-13")
    _old_episode(db, "New S01E02", 5, "f", last_seen="2026-12-12")
    assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") == "New S01E02"
    db.close()

    db = TrackerDB(str(tmp_path / "second.db"))
    _old_episode(db, "Old S01E02", 5, "f", last_seen="2026-12-12")
    _old_episode(db, "New S01E02", 5, "f", last_seen="2025-12-13")
    assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") == "Old S01E02"
    db.close()

    db = TrackerDB(str(tmp_path / "tie.db"))
    _old_episode(db, "Old S01E02", 5, "f", last_seen="2026-12-12")
    _old_episode(db, "New S01E02", 5, "f", last_seen="2026-12-12")
    assert db.adoptable_episode_key("tmdb:1/S01E02", 5, "f") is None
    assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") is None
    assert _episode_names(db) == {"Old S01E02", "New S01E02"}
    db.close()


def test_episode_key_sole_duplicate_row_moves_to_the_plain_key(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "DuckTales S01E01|fB", 7, "fB")
    assert db.adopt_episode_key("tmdb:20/S01E01|fB", 7, "fB", sole=True) is None
    assert db.adopt_episode_key("tmdb:20/S01E01", 7, "fB", sole=True) == "DuckTales S01E01|fB"
    assert _episode_names(db) == {"tmdb:20/S01E01"}
    db.close()


def test_episode_key_duplicate_row_without_sole_stays_a_duplicate(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "DuckTales S01E01|fB", 7, "fB")
    assert db.adopt_episode_key("tmdb:20/S01E01|fB", 7, "fB") == "DuckTales S01E01|fB"
    assert db.adopt_episode_key("tmdb:20/S01E01", 7, "fB") is None
    assert _episode_names(db) == {"tmdb:20/S01E01|fB"}
    db.close()


def test_episode_key_sole_with_a_taken_plain_key_stays_a_duplicate(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "tmdb:20/S01E01", 8, "fA")
    _old_episode(db, "DuckTales S01E01|fB", 7, "fB")
    assert db.adopt_episode_key("tmdb:20/S01E01|fB", 7, "fB", sole=True) == "DuckTales S01E01|fB"
    assert _episode_names(db) == {"tmdb:20/S01E01", "tmdb:20/S01E01|fB"}
    db.close()


def test_episode_key_one_show_in_two_libraries(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "tmdb:71446/S01E05", 10, "fEN")  # Money Heist, moved already
    _old_episode(db, "La casa de papel S01E05", 20, "fES")
    db.set_locked("episode", "La casa de papel S01E05", "plot", True)
    assert db.adopt_episode_key("tmdb:71446/S01E05|fES", 20, "fES") == "La casa de papel S01E05"
    assert db.locked_fields("episode", "tmdb:71446/S01E05|fES") == frozenset({"plot"})
    assert _episode_names(db) == {"tmdb:71446/S01E05", "tmdb:71446/S01E05|fES"}
    db.close()


def test_episode_key_own_key_is_a_noop_when_the_plain_row_is_this_file(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "tmdb:71446/S01E05", 20, "fES")
    _old_episode(db, "La casa de papel S01E05", 20, "fES")
    assert db.adopt_episode_key("tmdb:71446/S01E05|fES", 20, "fES") is None
    assert _episode_names(db) == {"tmdb:71446/S01E05", "La casa de papel S01E05"}
    db.close()


def test_episode_key_orphan(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02", 5, "f")
    assert db.episode_key_orphan(["Show S01E02", "tvdb:2/S01E02"]) == ("Show S01E02", 5)
    assert db.episode_key_orphan(["Nothing S01E02"]) is None
    _old_episode(db, "tvdb:2/S01E02", 6, "g")
    assert db.episode_key_orphan(["Show S01E02", "tvdb:2/S01E02"]) is None
    db.close()


def test_episode_key_moves_a_caller_verified_old_identity(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02", 5, "f")
    db.set_locked("episode", "Show S01E02", "plot", True)
    assert db.adopt_episode_key(
        "tmdb:1/S01E02", 9, "f2", old_identity="Show S01E02") == "Show S01E02"
    row = db.get_item("episode", "tmdb:1/S01E02")
    assert (row["kodi_id"], row["source_path"]) == (5, "f")
    assert db.locked_fields("episode", "tmdb:1/S01E02") == frozenset({"plot"})
    # Not when the target has a row, or the named row is gone.
    _old_episode(db, "Show S01E03", 6, "g")
    _old_episode(db, "tmdb:1/S01E03", 7, "h")
    assert db.adopt_episode_key("tmdb:1/S01E03", 7, "h", old_identity="Show S01E03") is None
    assert db.adopt_episode_key("tmdb:1/S01E04", 8, "i", old_identity="Show S01E04") is None
    db.close()


def test_episode_key_move_to_a_verified_key_keeps_the_locks_saved_there(tmp_path):
    """Keep this value on an episode whose file was replaced saves its lock
    under the new key while the old row is still under the old one."""
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02", 5, "f")
    db.keep_original("episode", "Show S01E02", "title", "Episode 2")
    db.set_locked("episode", "Show S01E02", "plot", True)
    db.set_locked("episode", "tmdb:1/S01E02", "title", True)
    db.set_locked("episode", "tmdb:1/S01E02", "director", True)
    assert db.adopt_episode_key(
        "tmdb:1/S01E02", 9, "f2", old_identity="Show S01E02") == "Show S01E02"
    keep = db.get_keep("episode", "tmdb:1/S01E02")
    assert db.locked_fields("episode", "tmdb:1/S01E02") == {"title", "plot", "director"}
    assert keep["title"]["original"] == "Episode 2"
    db.close()


def test_episode_key_target_exists(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "tmdb:1/S01E02", 5, "f")
    _old_episode(db, "Show S01E02", 5, "f")
    assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") is None
    assert _episode_names(db) == {"tmdb:1/S01E02", "Show S01E02"}
    db.close()


def test_episode_key_follows_a_translated_title(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Alfred J. Kwak/S01E02", 5, "f")
    assert db.adopt_episode_key("Alfred Jodocus Kwak/S01E02", 5, "f") == "Alfred J. Kwak/S01E02"
    assert _episode_names(db) == {"Alfred Jodocus Kwak/S01E02"}
    db.close()


def test_adoptable_episode_key_changes_nothing(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02", 5, "f")
    db.set_locked("episode", "Show S01E02", "plot", True)
    db.commit()
    assert db.adoptable_episode_key("tmdb:1/S01E02", 5, "f") == "Show S01E02"
    db._conn.rollback()
    assert _episode_names(db) == {"Show S01E02"}
    assert db.locked_fields("episode", "Show S01E02") == frozenset({"plot"})
    db.close()


def test_adopt_identity_leaves_episodes_alone(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    db.upsert_item("episode", "Show S01E02", kodi_id=5, tmdb_id="1/S01E02")
    assert db.adopt_identity("episode", "tmdb:1/S01E02", 5) is None
    assert _episode_names(db) == {"Show S01E02"}
    db.close()


def test_episode_key_searches_no_candidates_when_nothing_moves(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "tmdb:1/S01E02", 5, "f")
    with patch.object(db, "_episode_key_candidates",
                      wraps=db._episode_key_candidates) as spy:
        assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") is None
        assert db.adopt_episode_key("tmdb:1/S01E02|f", 5, "f") is None
    assert spy.call_count == 0
    db.close()

    db = TrackerDB(str(tmp_path / "other.db"))
    _old_episode(db, "tmdb:1/S01E02", 4, "f-other")
    with patch.object(db, "_episode_key_candidates",
                      wraps=db._episode_key_candidates) as spy:
        assert db.adopt_episode_key("tmdb:1/S01E02|f", 5, "f") is None
    assert spy.call_count == 1
    db.close()


def test_failed_episode_key_move_is_undone_and_keeps_pending_writes(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02", 5, "f")
    db.set_locked("episode", "Show S01E02", "plot", True)
    db.commit()
    db.upsert_item("movie", "tmdb:9", kodi_id=9)  # the caller's pending write
    with patch.object(db, "_move_keep",
                      side_effect=sqlite3.OperationalError("database is locked")):
        assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") is None
    db.commit()
    assert _episode_names(db) == {"Show S01E02"}
    assert db.locked_fields("episode", "Show S01E02") == frozenset({"plot"})
    assert db.get_keep("episode", "tmdb:1/S01E02") == {}
    assert db.get_item("movie", "tmdb:9") is not None
    db.close()


class _FailingRollbackTo:
    """A connection whose ROLLBACK TO fails, everything else delegated."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, *args):
        if sql.startswith("ROLLBACK TO"):
            raise sqlite3.OperationalError("disk I/O error")
        return self._conn.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def test_failed_episode_key_undo_rolls_back_the_whole_transaction(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02", 5, "f")
    db.set_locked("episode", "Show S01E02", "plot", True)
    db.commit()
    db.upsert_item("movie", "tmdb:9", kodi_id=9)
    real = db._conn
    db._conn = _FailingRollbackTo(real)
    try:
        with patch.object(db, "_move_keep",
                          side_effect=sqlite3.OperationalError("database is locked")):
            assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") is None
    finally:
        db._conn = real
    db.commit()
    assert _episode_names(db) == {"Show S01E02"}
    assert db.get_keep("episode", "tmdb:1/S01E02") == {}
    # The caller's pending write went with it, rather than half a move.
    assert db.get_item("movie", "tmdb:9") is None
    db.close()


class _FailingFirstCommit(_FailingRollbackTo):
    """Statements work; the first commit fails as a busy database would."""

    def __init__(self, conn):
        super().__init__(conn)
        self.commits = 0

    def commit(self):
        self.commits += 1
        if self.commits == 1:
            raise sqlite3.OperationalError("database is locked")
        self._conn.commit()


def test_failed_episode_key_commit_leaves_the_move_pending(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "Show S01E02", 5, "f")
    db.commit()
    # A caller's pending write keeps the transaction open, so the move joins
    # it and only the final commit writes it.
    db.upsert_item("movie", "tmdb:9", kodi_id=9)
    real = db._conn
    db._conn = _FailingFirstCommit(real)
    try:
        assert db.adopt_episode_key("tmdb:1/S01E02", 5, "f") == "Show S01E02"
    finally:
        db._conn = real
    assert db._conn.in_transaction
    db.commit()
    db.close()
    db = TrackerDB(str(tmp_path / "backfill.db"))
    assert _episode_names(db) == {"tmdb:1/S01E02"}
    assert db.get_item("movie", "tmdb:9") is not None
    db.close()


def test_episode_key_own_new_row_is_not_moved_to_the_plain_key(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    _old_episode(db, "tmdb:20/S01E01|fB", 7, "fB")
    assert db.adopt_episode_key("tmdb:20/S01E01", 7, "fB", sole=True) is None
    assert _episode_names(db) == {"tmdb:20/S01E01|fB"}
    db.close()


def test_episode_key_indexes(tmp_path):
    db = TrackerDB(str(tmp_path / "backfill.db"))
    by_file = " ".join(str(r[-1]) for r in db._conn.execute(
        "EXPLAIN QUERY PLAN " + tracker_mod._CANDIDATES_BY_FILE_SQL, ("f",)))
    by_kodi_id = " ".join(str(r[-1]) for r in db._conn.execute(
        "EXPLAIN QUERY PLAN " + tracker_mod._CANDIDATES_BY_KODI_ID_SQL, (5,)))
    db.close()
    assert "idx_items_source_path" in by_file
    assert "idx_items_kodi_id" in by_kodi_id

    # A database from before the indexes gains them without a schema bump.
    path = str(tmp_path / "old.db")
    schema = "\n".join(
        line for line in tracker_mod._SCHEMA_SQL.splitlines()
        if "idx_items_source_path" not in line and "idx_items_kodi_id" not in line)
    conn = sqlite3.connect(path)
    conn.executescript(schema)
    conn.execute("INSERT INTO scan_state (key, value) VALUES ('schema_version', ?)",
                 (str(SCHEMA_VERSION),))
    conn.execute("INSERT INTO items (media_type, identity, title) "
                 "VALUES ('episode', 'Show S01E02', 'Show S01E02')")
    conn.commit()
    conn.close()
    db = TrackerDB(path)
    names = {r[0] for r in db._conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"idx_items_source_path", "idx_items_kodi_id"} <= names
    assert _episode_names(db) == {"Show S01E02"}
    db.close()
