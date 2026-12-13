"""Tests for scan orchestrator."""
from __future__ import annotations

import os
from contextlib import ExitStack, contextmanager
from datetime import date, timedelta
from typing import Any, Dict  # noqa: F401 (used in type comments)
from unittest.mock import MagicMock, patch

import pytest

from resources.lib.constants import FALLBACK_RECHECK_DAYS, FALLBACK_RECHECKS
from resources.lib.data.identity import compute_identity
from resources.lib.data.localart import EXISTS
from resources.lib.data.media_types import EPISODE, MOVIE, SEASON, TVSHOW
from resources.lib.data.nfo import NFO, NO_NFO, UNREACHABLE
from resources.lib.engine.protect import fingerprint
from resources.lib.engine.scan import (
    Resolved,
    _extract_fields,
    extract_ids,
    item_title,
    _plan_writes,
    run_scan,
)
from tests.conftest import one_library, set_kodi_shows


# Every scan module logs through its own "scan" logger; one mock stands in for
# all of them, so a test sees an event whichever module emits it.
_SCAN_LOG_MODULES = ("scan", "scanctx", "ids", "fetch", "text")


@contextmanager
def _scan_log():
    mock_log = MagicMock()
    with ExitStack() as stack:
        for module in _SCAN_LOG_MODULES:
            stack.enter_context(patch("resources.lib.engine.%s.log" % module, mock_log))
        yield mock_log


@pytest.fixture(autouse=True)
def _listed_shows(kodi_shows):
    """Kodi's show listing for the season and episode passes."""
    yield kodi_shows


@pytest.fixture(autouse=True)
def _mock_secondary_providers():
    """Keep TVDB, the IMDb ratings store and the TMDB id lookups off the
    network: each answers "nothing" unless a test patches it. NFO detection
    reports a reachable item without an NFO, and local art files exist.
    """
    with patch("resources.lib.providers.imdb_ratings.lookup", return_value=None), \
         patch("resources.lib.engine.scan.nfo_state", return_value=NO_NFO), \
         patch("resources.lib.engine.scan.local_art_state", return_value=EXISTS), \
         patch("resources.lib.providers.tvdb.fetch_series", return_value=None), \
         patch("resources.lib.providers.tvdb.fetch_series_episodes", return_value=None), \
         patch("resources.lib.providers.tvdb.fetch_series_episode_numbers", return_value=None), \
         patch("resources.lib.providers.tmdb.fetch_tvshow_original_language", return_value=None), \
         patch("resources.lib.providers.tmdb.fetch_episode_external_ids", return_value=None), \
         patch("resources.lib.providers.tmdb.fetch_tvshow_external_ids", return_value=None), \
         patch("resources.lib.providers.tmdb.find_episode_by_tvdb", return_value=None), \
         patch("resources.lib.providers.tmdb.resolve_id", return_value=None):
        yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_tracker(tmp_path):
    """Create a real TrackerDB for testing."""
    from resources.lib.data.tracker import TrackerDB
    return TrackerDB(str(tmp_path / "test.db"))


def _make_source_config():
    # type: () -> Dict[str, Any]
    return {"sources": [], "default_language": "en-US"}


# Library options the tests set in their settings dict, as in 1.1 where
# they were global.
_LIBRARY_OPTIONS = ("rating_source", "text_source_order", "fallback_order", "title_mode",
                    "cert_replace_foreign", "cert_prefix_override", "cert_not_found")


# The fields of the "details" toggle, which switches them on together.
_DETAILS = frozenset({"genre", "studio", "country", "runtime", "firstaired"})


def _libs(fields, source_config=None, settings=None):
    """One library covering every test path, set up as a 1.1 source config
    (by default _make_source_config's) and global settings describe it: the
    config's default languages are the library's, its entries the library's
    subfolders, and the library options in ``settings`` the library's own.
    No cert_country means no country."""
    from resources.lib.constants import COUNTRY_CODES
    from resources.lib.data.libraries import NO_COUNTRY
    config = _make_source_config() if source_config is None else source_config
    settings = settings or {}
    fallback = str(config.get("fallback_language") or "")
    subfolders = []
    for entry in config.get("sources") or []:
        sub = {k: v for k, v in entry.items() if k != "language"}
        if entry.get("language"):
            sub["language"] = entry["language"]
            sub["fallback_language"] = str(entry.get("fallback_language", fallback) or "")
        subfolders.append(sub)
    overrides = {k: settings[k] for k in _LIBRARY_OPTIONS if k in settings}
    country = settings.get("cert_country")
    overrides["cert_country"] = (
        COUNTRY_CODES.index(country) + 1 if country in COUNTRY_CODES else NO_COUNTRY)
    return one_library(
        fields, language=str(config.get("default_language") or ""),
        fallback_language=fallback, subfolders=tuple(subfolders), **overrides,
    )


def _make_settings():
    # type: () -> Dict[str, Any]
    return {
        "min_votes_movie": 50,
        "min_votes_episode": 20,
        "stale_threshold_days": 365,
        "max_retries": 4,
        "rate_limit": 0.0,  # no delay in tests
        "imdb_ready": True,
    }


def _make_movie_item(
    title="Test Movie",
    tmdb_id="12345",
    rating=0,
    plot="",
    movie_id=1,
):
    # type: (...) -> Dict[str, Any]
    return {
        "movieid": movie_id,
        "title": title,
        "rating": rating,
        "votes": "0",
        "plot": plot,
        "uniqueid": {"tmdb": tmdb_id, "imdb": "tt0000001"},
        "file": "smb://server/movies/test.mkv",
        "dateadded": "2026-01-01 12:00:00",
        "premiered": "2025-06-15",
        "mpaa": "",
        "tagline": "",
        "director": [],
        "writer": [],
        "genre": ["Action"],
        "studio": [],
        "country": [],
        "trailer": "",
        "runtime": 0,
    }


# Identity the scan computes for the default movie fixture (tmdb uniqueid wins).
_MOVIE_IDENTITY = compute_identity(_make_movie_item(), MOVIE)


def _fp(field, media_type=MOVIE, language="en-US", settings=None):
    """Settings fingerprint of a field sampled under the test settings, for
    rows seeded as if an earlier scan had recorded them."""
    from resources.lib.engine.scan import settings_fingerprint
    return settings_fingerprint(field, settings or _make_settings(), language, media_type.name)


def _make_tvshow_item(title="Test Show", tmdb_id="99999"):
    # type: (...) -> Dict[str, Any]
    return {
        "tvshowid": 10,
        "title": title,
        "rating": 0,
        "votes": "0",
        "plot": "",
        "uniqueid": {"tmdb": tmdb_id},
        "file": "smb://server/shows/test/",
        "dateadded": "2026-01-01 12:00:00",
        "premiered": "2025-01-01",
        "mpaa": "",
        "genre": [],
    }


def _make_episode_item(
    showtitle="Test Show",
    season=1,
    episode=1,
    title="Episode 1",
    tmdb_id="99999",
):
    # type: (...) -> Dict[str, Any]
    return {
        "episodeid": 100,
        "tvshowid": 10,
        "title": title,
        "showtitle": showtitle,
        "season": season,
        "episode": episode,
        "rating": 0,
        "votes": "0",
        "plot": "",
        "uniqueid": {"tmdb": tmdb_id},
        "file": "smb://server/shows/test/S01E01.mkv",
        "dateadded": "2026-01-01 12:00:00",
        "firstaired": "",
        "director": [],
        "writer": [],
        "runtime": 0,
    }


def _ep_key(item, show_key="tmdb:55555"):
    """The identity the scan gives an episode of the show keyed ``show_key``."""
    return compute_identity(dict(item, show_key=show_key), EPISODE)


def _tmdb_movie_response(**overrides):
    # type: (...) -> Dict[str, Any]
    base = {
        "rating": 7.5,
        "votes": 1000,
        "plot": "Great movie",
        "tagline": "Wow",
        "directors": ["Nolan"],
        "writers": ["Nolan"],
        "genres": ["Action"],
        "studios": ["WB"],
        "countries": ["US"],
        "trailer": "plugin://plugin.video.youtube/?action=play_video&videoid=abc",
        "runtime": 120,
        "premiered": "2025-06-15",
        "original_title": "Test",
        "certifications": {},
    }
    base.update(overrides)
    return base


def _tmdb_tvshow_response(**overrides):
    # type: (...) -> Dict[str, Any]
    base = {
        "rating": 8.0,
        "votes": 5000,
        "plot": "Great show",
        "genres": ["Drama"],
        "certifications": {},
    }
    base.update(overrides)
    return base


def _tmdb_episode_data(**overrides):
    # type: (...) -> Dict[str, Any]
    base = {
        "tmdb_id": "99999",
        "episode_number": 1,
        "season_number": 1,
        "title": "Pilot",
        "rating": 8.5,
        "votes": 200,
        "plot": "The beginning",
        "directors": ["Director A"],
        "writers": ["Writer B"],
        "firstaired": "2025-01-15",
        "runtime": 45,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Unit tests: content_age_days
# ---------------------------------------------------------------------------


def test_content_age_days_old_content():
    from resources.lib.engine.scan import content_age_days
    item = {"premiered": "2000-01-01"}
    assert content_age_days(item, MOVIE, "2020-01-01") == (
        date.fromisoformat("2020-01-01") - date.fromisoformat("2000-01-01")
    ).days


def test_content_age_days_missing_date_is_none():
    from resources.lib.engine.scan import content_age_days
    assert content_age_days({"premiered": ""}, MOVIE, "2020-01-01") is None
    assert content_age_days({}, MOVIE, "2020-01-01") is None


def test_content_age_days_bare_year_is_none():
    from resources.lib.engine.scan import content_age_days
    assert content_age_days({"premiered": "2019"}, MOVIE, "2020-01-01") is None


# ---------------------------------------------------------------------------
# Unit tests: item_title
# ---------------------------------------------------------------------------


class TestItemTitle:
    def test_movie_uses_title(self):
        item = {"title": "My Movie"}
        assert item_title(item, MOVIE) == "My Movie"

    def test_tvshow_uses_title(self):
        item = {"title": "My Show"}
        assert item_title(item, TVSHOW) == "My Show"

    def test_episode_formats_season_episode(self):
        item = {"showtitle": "Breaking Bad", "season": 3, "episode": 7}
        assert item_title(item, EPISODE) == "Breaking Bad S03E07"

    def test_episode_pads_single_digits(self):
        item = {"showtitle": "Lost", "season": 1, "episode": 1}
        assert item_title(item, EPISODE) == "Lost S01E01"


# ---------------------------------------------------------------------------
# Unit tests: _extract_fields
# ---------------------------------------------------------------------------


class TestExtractFields:
    def test_extracts_requested_fields(self):
        tmdb_data = _tmdb_movie_response()
        fields = _extract_fields(tmdb_data, ["rating", "plot"])
        # rating is no longer emitted by _extract_fields; it goes through the
        # named-slot ratings path (build_ratings) instead.
        assert "rating" not in fields
        assert fields["plot"] == "Great movie"
        assert "tagline" not in fields

    def test_skips_empty_string(self):
        tmdb_data = _tmdb_movie_response(tagline="")
        fields = _extract_fields(tmdb_data, ["tagline"])
        assert "tagline" not in fields

    def test_skips_empty_list(self):
        tmdb_data = _tmdb_movie_response(directors=[])
        fields = _extract_fields(tmdb_data, ["director"])
        assert "director" not in fields

    def test_skips_none(self):
        tmdb_data = _tmdb_movie_response(trailer=None)
        fields = _extract_fields(tmdb_data, ["trailer"])
        assert "trailer" not in fields

    def test_skips_zero_runtime(self):
        tmdb_data = _tmdb_movie_response(runtime=0)
        fields = _extract_fields(tmdb_data, ["runtime"])
        assert "runtime" not in fields

    def test_does_not_emit_votes(self):
        # votes is no longer emitted by _extract_fields; it lives inside the
        # named-slot ratings map (build_ratings) instead.
        tmdb_data = _tmdb_movie_response(votes=1000)
        fields = _extract_fields(tmdb_data, ["votes"])
        assert "votes" not in fields

    def test_does_not_include_mpaa(self):
        # mpaa is not in _TMDB_TO_KODI, so even if requested it is not extracted
        tmdb_data = _tmdb_movie_response()
        fields = _extract_fields(tmdb_data, ["mpaa"])
        assert "mpaa" not in fields


def test_extract_fields_converts_runtime_minutes_to_seconds():
    out = _extract_fields({"runtime": 114}, ["runtime"])
    assert out["runtime"] == 114 * 60


def test_extract_fields_skips_rating_and_votes():
    out = _extract_fields({"rating": 7.5, "votes": 100}, ["rating", "votes"])
    assert "rating" not in out and "votes" not in out  # handled by ratings path


def test_extract_fields_skips_bare_year_firstaired():
    out = _extract_fields({"firstaired": "2019"}, ["firstaired"])
    assert "firstaired" not in out


def test_extract_fields_writes_full_firstaired():
    out = _extract_fields({"firstaired": "2019-06-04"}, ["firstaired"])
    assert out["firstaired"] == "2019-06-04"


# ---------------------------------------------------------------------------
# Unit tests: _plan_writes (overwrite-on-diff, NFO protection)
# ---------------------------------------------------------------------------


def _plan(values, item, nfo_managed=False, fs_map=None):
    # type: (Dict[str, Any], Dict[str, Any], bool, Any) -> Any
    return _plan_writes(values, item, nfo_managed, fs_map or {}, "id")


class TestPlanWrites:
    def test_episode_title_replaces_placeholder(self):
        to_write, _ = _plan({"title": "Real Title"}, {"title": "Episode 1"})
        assert to_write["title"] == "Real Title"

    def test_episode_title_overwrites_non_placeholder(self):
        # Maturity model: episode titles just take the latest provider value;
        # there is no placeholder gating any more.
        to_write, _ = _plan({"title": "Different Title"}, {"title": "Call Tracking"})
        assert to_write["title"] == "Different Title"

    def test_same_value_is_held_not_rewritten(self):
        to_write, held = _plan({"plot": "Same plot"}, {"plot": "Same plot"})
        assert to_write == {} and held == {"plot"}

    def test_runtime_same_value_skipped(self):
        # Kodi already has 114 min stored as 6840 s
        to_write, held = _plan({"runtime": 6840}, {"runtime": 6840})
        assert to_write == {} and held == {"runtime"}

    def test_overwrites_nonempty_plot_on_diff(self):
        to_write, _ = _plan({"plot": "English plot"}, {"plot": "Bestaande NL plot"})
        assert to_write["plot"] == "English plot"

    def test_overwrites_nonempty_list_field_on_diff(self):
        to_write, _ = _plan(
            {"director": ["TMDB Director"]}, {"director": ["Curated Director"]},
        )
        assert to_write["director"] == ["TMDB Director"]

    def test_nfo_value_is_neither_written_nor_held(self):
        to_write, held = _plan(
            {"plot": "English plot"}, {"plot": "NFO plot"}, nfo_managed=True,
        )
        assert to_write == {} and held == set()

    def test_nfo_placeholder_title_is_filled(self):
        to_write, _ = _plan(
            {"title": "Real Title"}, {"title": "Aflevering 3"}, nfo_managed=True,
        )
        assert to_write == {"title": "Real Title"}


@patch("resources.lib.data.kodi.update_item")
@patch("resources.lib.providers.tmdb.fetch_movie")
def test_refresh_overwrites_nonempty_plot_when_volatile(mock_fetch, mock_update, tmp_path, kodi_stubs):
    from resources.lib.data.tracker import TrackerDB
    from datetime import date
    item = _make_movie_item(plot="Old plot")
    item["premiered"] = date.today().isoformat()  # brand new -> volatile
    mock_fetch.return_value = _tmdb_movie_response(plot="Fresh plot")
    mock_update.return_value = True
    tracker = TrackerDB(str(tmp_path / "t.db"))
    run_scan(MOVIE, tracker, _libs(frozenset({"plot"})),
             "key", _make_settings(), items=[item])
    tracker.close()
    _, kwargs = mock_update.call_args
    assert kwargs.get("plot") == "Fresh plot"  # overwrote a non-empty value


@patch("resources.lib.data.kodi.update_item")
@patch("resources.lib.providers.tmdb.fetch_movie")
def test_old_content_finalizes_after_one_fetch(mock_fetch, mock_update, tmp_path, kodi_stubs):
    from resources.lib.data.tracker import TrackerDB
    item = _make_movie_item(plot="")
    item["premiered"] = "2000-01-01"  # old -> stable
    mock_fetch.return_value = _tmdb_movie_response(plot="A plot")
    mock_update.return_value = True
    tracker = TrackerDB(str(tmp_path / "t.db"))
    run_scan(MOVIE, tracker, _libs(frozenset({"plot"})),
             "key", _make_settings(), items=[item])
    # second scan: field is final (old content, sampled once) -> no second fetch
    mock_fetch.reset_mock()
    run_scan(MOVIE, tracker, _libs(frozenset({"plot"})),
             "key", _make_settings(), items=[item])
    tracker.close()
    assert not mock_fetch.called


@patch("resources.lib.data.kodi.get_all_items")
def test_run_scan_propagates_kodi_query_error(mock_get_all, tmp_path, kodi_stubs):
    """A failed Kodi query must abort the pass, not be treated as empty."""
    from resources.lib.utils import KodiQueryError

    mock_get_all.side_effect = KodiQueryError("rpc failed")

    tracker = _make_tracker(tmp_path)
    try:
        with pytest.raises(KodiQueryError):
            run_scan(
                MOVIE, tracker, _libs(frozenset({"rating"})),
                "fake_key", _make_settings(),
            )
    finally:
        tracker.close()


# ---------------------------------------------------------------------------
# Rate-limit pacing (characterization: sleep BEFORE a call only when armed)
# ---------------------------------------------------------------------------


@patch("resources.lib.data.kodi.update_item", return_value=True)
@patch("resources.lib.providers.tmdb.fetch_movie")
@patch("resources.lib.data.kodi.get_all_items")
def test_run_scan_paces_between_provider_calls(
    mock_get_all, mock_tmdb, _mock_update, tmp_path, kodi_stubs
):
    """Two movies make two TMDB calls. The first is not preceded by a sleep
    (pacer not yet armed); the second sleeps once. The IMDb ratings store is
    local and never paced."""
    mock_get_all.return_value = [
        _make_movie_item(), _make_movie_item(title="Other", tmdb_id="67890", movie_id=2),
    ]
    mock_tmdb.return_value = _tmdb_movie_response()
    settings = _make_settings()
    settings["rate_limit"] = 0.25

    tracker = _make_tracker(tmp_path)
    with patch("resources.lib.engine.scan.time.sleep") as mock_sleep:
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"}), settings=settings),
            "fake_key", settings,
        )
    tracker.close()

    assert mock_tmdb.call_count == 2
    mock_sleep.assert_called_once_with(0.25)


@patch("resources.lib.data.kodi.update_item", return_value=True)
@patch("resources.lib.providers.tmdb.fetch_movie")
@patch("resources.lib.data.kodi.get_all_items")
def test_run_scan_no_sleep_when_rate_limit_zero(
    mock_get_all, mock_tmdb, _mock_update, tmp_path, kodi_stubs
):
    """rate_limit=0 (the test default) never sleeps."""
    mock_get_all.return_value = [
        _make_movie_item(), _make_movie_item(title="Other", tmdb_id="67890", movie_id=2),
    ]
    mock_tmdb.return_value = _tmdb_movie_response()

    tracker = _make_tracker(tmp_path)
    with patch("resources.lib.engine.scan.time.sleep") as mock_sleep:
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
        )
    tracker.close()

    mock_sleep.assert_not_called()


# ---------------------------------------------------------------------------
# Integration tests: run_scan
# ---------------------------------------------------------------------------


class TestRunScanMovies:
    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_processes_movie_with_gaps(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_movie_item()]
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert stats["processed"] >= 1
        assert stats["updated"] >= 1
        assert mock_fetch.called
        assert mock_update.called

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_skips_item_without_ids(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        item = _make_movie_item()
        item["uniqueid"] = {}
        mock_get_all.return_value = [item]

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert stats["skipped"] >= 1
        assert stats["no_ids"] == 1 and stats["transient"] == 0
        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_skips_disabled_source(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_movie_item()]
        source_config = {
            "sources": [{"path": "smb://server/movies/", "enabled": False, "language": "en-US"}],
            "default_language": "en-US",
        }

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"}), source_config),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert stats["skipped"] >= 1
        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_skips_item_when_all_fields_final(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        """Old content already sampled once is final -> no fetch this scan."""
        item = _make_movie_item(rating=7.5, plot="A great plot")
        item["premiered"] = "2000-01-01"  # old -> stable
        mock_get_all.return_value = [item]

        tracker = _make_tracker(tmp_path)
        # Pre-record one sample for each field: fetch_count 1 + old content = final.
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "rating", next_retry=None, settings_fp=_fp("rating"),
        )
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "plot", next_retry=None, settings_fp=_fp("plot"),
        )
        tracker.commit()

        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_abort_requested_stops_scan(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [
            _make_movie_item(),
            _make_movie_item(title="Movie 2", tmdb_id="99999"),
        ]
        monitor = MagicMock()
        monitor.abortRequested.return_value = True

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
            monitor=monitor,
        )
        tracker.close()

        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_stats_count_fields(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_movie_item()]
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert stats["fields"]["ratings"] >= 1
        assert stats["fields"]["plot"] >= 1

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_tmdb_returns_none_still_records_sample(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """A clean no-data answer is still a sample: fetch_count advances and a
        next_retry is scheduled (volatile content)."""
        item = _make_movie_item()
        item["premiered"] = date.today().isoformat()  # young -> volatile
        mock_get_all.return_value = [item]
        mock_fetch.return_value = None

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )

        field = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        assert field is not None
        assert field["fetch_count"] == 1
        assert field["next_retry"] is not None  # still volatile -> scheduled
        tracker.close()

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_update_failure_counts_error(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_movie_item()]
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = False

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert stats["errors"] >= 1
        assert stats["updated"] == 0

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_filled_fields_record_one_sample_each(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """A scan that fills every field records a fetch_count for each."""
        mock_get_all.return_value = [_make_movie_item()]
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
        )

        rating = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        plot = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        assert rating is not None and rating["fetch_count"] == 1
        assert plot is not None and plot["fetch_count"] == 1
        tracker.close()

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_each_field_sampled_independently(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """Both fields are sampled in one fetch even when one has no data."""
        mock_get_all.return_value = [_make_movie_item()]
        # TMDB returns rating but not plot
        mock_fetch.return_value = _tmdb_movie_response(plot="")
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
        )

        rating = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        assert rating is not None
        assert rating["fetch_count"] == 1
        plot = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        assert plot is not None
        assert plot["fetch_count"] == 1  # sampled even though no value was found
        tracker.close()

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_field_records_source_and_votes_for_rating(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_movie_item()]
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )

        field = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        assert field is not None
        assert field["fetch_count"] == 1
        # Rating carries the chosen named slot as its source (themoviedb),
        # and the vote_count comes from that slot (staleness provenance).
        assert field["source"] == "themoviedb"
        assert field["vote_count"] == 1000
        tracker.close()

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_final_fields_skip_fetch(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """Old content already sampled once is final -> no fetch."""
        item = _make_movie_item(rating=8.0, plot="Filled")
        item["premiered"] = "2000-01-01"
        mock_get_all.return_value = [item]

        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "rating", next_retry=None, settings_fp=_fp("rating"),
        )
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "plot", next_retry=None, settings_fp=_fp("plot"),
        )
        tracker.commit()

        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
        )

        assert not mock_fetch.called
        tracker.close()

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.resolve_id")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_resolves_tmdb_id_when_missing(
        self, mock_fetch, mock_update, mock_resolve, mock_get_all,
        tmp_path, kodi_stubs
    ):
        item = _make_movie_item(tmdb_id=None)
        item["uniqueid"] = {"imdb": "tt1234567"}
        mock_get_all.return_value = [item]
        mock_resolve.return_value = "55555"
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        mock_resolve.assert_called_once_with(
            "fake_key", "movie", tvdb_id=None, imdb_id="tt1234567",
        )
        mock_fetch.assert_called_once_with("55555", "fake_key", "en-US")

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_tmdb_returns_none_rating_from_imdb_store(
        self, mock_tmdb, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """TMDB has nothing; the IMDb ratings store supplies the rating."""
        mock_get_all.return_value = [_make_movie_item()]
        mock_tmdb.return_value = None
        mock_update.return_value = True

        with patch(
            "resources.lib.providers.imdb_ratings.lookup", return_value=(8.0, 5000),
        ):
            tracker = _make_tracker(tmp_path)
            stats = run_scan(
                MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
                "fake_key", _make_settings(),
            )

            field = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
            plot = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
            tracker.close()
        assert stats["updated"] == 1
        assert field is not None and field["source"] == "imdb"
        assert plot is not None and plot["fetch_count"] == 1

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_run_scan_writes_ratings_map_not_flat(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """Rating is written via the named-slot ratings map, not flat fields."""
        mock_get_all.return_value = [_make_movie_item()]
        mock_fetch.return_value = _tmdb_movie_response(rating=7.5, votes=1000)
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert mock_update.called
        _, kwargs = mock_update.call_args
        assert "ratings" in kwargs
        assert "themoviedb" in kwargs["ratings"]
        assert kwargs["ratings"]["themoviedb"]["rating"] == 7.5
        assert kwargs["ratings"]["themoviedb"]["votes"] == 1000
        assert kwargs["ratings"]["themoviedb"]["default"] is True
        # No flat rating/votes are emitted
        assert "rating" not in kwargs
        assert "votes" not in kwargs

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_run_scan_rating_unchanged_is_idempotent(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """An unchanged rating produces no ratings write on a second pass."""
        item = _make_movie_item(rating=7.28)
        item["ratings"] = {
            "themoviedb": {"rating": 7.28, "votes": 2331, "default": True},
        }
        mock_get_all.return_value = [item]
        mock_fetch.return_value = _tmdb_movie_response(rating=7.28, votes=2331)
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )

        # No update_item call should carry a ratings change
        for _, kwargs in mock_update.call_args_list:
            assert "ratings" not in kwargs
        # The rating was still sampled (a clean answer), confirming it unchanged.
        field = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        assert field is not None
        assert field["fetch_count"] == 1
        tracker.close()

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_run_scan_write_failure_counts_error(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """A failed Kodi write counts an error and is not counted as updated."""
        item = _make_movie_item()
        item["premiered"] = date.today().isoformat()  # young -> stays volatile
        mock_get_all.return_value = [item]
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = False

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
        )

        assert stats["errors"] >= 1
        assert stats["updated"] == 0
        tracker.close()


class TestRunScanTVShows:
    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_processes_tvshow(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_tvshow_item()]
        mock_fetch.return_value = _tmdb_tvshow_response()
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            TVSHOW, tracker, _libs(frozenset({"rating", "plot"}) | _DETAILS),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert stats["updated"] >= 1
        mock_fetch.assert_called_once()


class TestRunScanEpisodes:
    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_processes_episode(
        self, mock_fetch_season, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_episode_item()]
        mock_fetch_season.return_value = [_tmdb_episode_data()]
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        show_map = {10: "55555"}
        set_kodi_shows(show_map)
        stats = run_scan(
            EPISODE, tracker, _libs(frozenset({"rating", "plot", "title"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert stats["updated"] >= 1
        mock_fetch_season.assert_called_once()

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_caches_season_data(
        self, mock_fetch_season, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """Two episodes from the same season should only call fetch_season once."""
        ep1 = _make_episode_item(episode=1, title="Episode 1", tmdb_id="11111")
        ep1["episodeid"] = 100
        ep2 = _make_episode_item(episode=2, title="Episode 2", tmdb_id="22222")
        ep2["episodeid"] = 101

        mock_get_all.return_value = [ep1, ep2]
        mock_fetch_season.return_value = [
            _tmdb_episode_data(tmdb_id="11111", episode_number=1),
            _tmdb_episode_data(tmdb_id="22222", episode_number=2, title="Second"),
        ]
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        show_map = {10: "55555"}
        set_kodi_shows(show_map)
        run_scan(
            EPISODE, tracker, _libs(frozenset({"rating", "plot", "title"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        # fetch_season called only once for the same show+season
        assert mock_fetch_season.call_count == 1

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_episode_not_found_by_tmdb_id(
        self, mock_fetch_season, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """Episode with tmdb_id not matching any episode in season data."""
        ep = _make_episode_item(episode=1, tmdb_id="11111")
        mock_get_all.return_value = [ep]
        mock_fetch_season.return_value = [_tmdb_episode_data(tmdb_id="99999")]
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        show_map = {10: "55555"}
        set_kodi_shows(show_map)
        stats = run_scan(
            EPISODE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )

        item = tracker.get_item("episode", "tmdb:55555/S01E01")
        assert item is not None
        # Per-field model: the rating field still records the sample (clean,
        # the episode simply was not in the fetched season data).
        field = tracker.get_field_status("episode", "tmdb:55555/S01E01", "rating")
        assert field is not None
        assert field["fetch_count"] == 1
        assert stats["updated"] == 0
        tracker.close()

    @patch("resources.lib.data.kodi.get_all_items")
    def test_tvdb_only_episode_processed_not_skipped(
        self, mock_get_all, tmp_path, kodi_stubs
    ):
        """Episode with no tmdb/imdb id (tvdb only) is processed: its TMDB id
        is looked up by TVDB id, and a "not found" is an answer.

        No attempt recorded, no error, not exhausted.
        """
        ep = _make_episode_item(tmdb_id=None)
        ep["uniqueid"] = {"tvdb": "12345"}
        mock_get_all.return_value = [ep]

        tracker = _make_tracker(tmp_path)
        set_kodi_shows({10: "55555"})
        stats = run_scan(
            EPISODE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )

        assert stats["processed"] == 1
        assert stats["errors"] == 0

        # The item is upserted (it has a tvdb id) but no attempt was recorded
        # and it is not exhausted.
        item = tracker.get_item("episode", "tmdb:55555/S01E01")
        assert item is not None
        assert item["attempt_count"] == 0
        assert item["status"] != "exhausted"
        tracker.close()

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_episode_not_found_in_season_not_counted_as_error(
        self, mock_fetch_season, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """Episode has a tmdb id absent from the fetched season: safe skip.

        Not a provider error (data reality), so errors stays 0. A retry
        attempt may still be recorded (A11).
        """
        ep = _make_episode_item(episode=1, tmdb_id="00000")
        mock_get_all.return_value = [ep]
        mock_fetch_season.return_value = [_tmdb_episode_data(tmdb_id="99999")]
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        show_map = {10: "55555"}
        set_kodi_shows(show_map)
        stats = run_scan(
            EPISODE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )

        assert stats["errors"] == 0
        assert stats["updated"] == 0
        tracker.close()


class TestRunScanSourceLanguage:
    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_uses_source_language(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """Source language is passed to TMDB fetch."""
        mock_get_all.return_value = [_make_movie_item()]
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = True

        source_config = {
            "sources": [{"path": "smb://server/movies/", "enabled": True, "language": "nl-NL"}],
            "default_language": "en-US",
        }

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"}), source_config),
            "fake_key", _make_settings(),
        )
        tracker.close()

        mock_fetch.assert_called_with("12345", "fake_key", "nl-NL")


class TestRunScanApiKeyError:
    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_api_key_error_propagates(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        from resources.lib.utils import ApiKeyError

        mock_get_all.return_value = [
            _make_movie_item(title="Movie 1", tmdb_id="111", movie_id=1),
            _make_movie_item(title="Movie 2", tmdb_id="222", movie_id=2),
        ]
        mock_fetch.side_effect = ApiKeyError("tmdb")

        tracker = _make_tracker(tmp_path)
        # An invalid key is terminal: run_scan re-raises so the caller
        # (daemon/manual/actions) can surface it and hold the watermark,
        # instead of silently finishing the pass as a no-op.
        with pytest.raises(ApiKeyError):
            run_scan(
                MOVIE, tracker, _libs(frozenset({"rating"})),
                "bad_key", _make_settings(),
            )
        tracker.close()

        # The pass stops at the first item (second movie not attempted).
        assert mock_fetch.call_count == 1

    @patch("resources.lib.providers.tmdb.fetch_season")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_api_key_error_left_to_the_caller_to_log(
        self, mock_movie, mock_season, tmp_path, kodi_stubs
    ):
        # The caller that stops the scan logs the invalid key once; a scan
        # line as well would report the same failure twice.
        from resources.lib.utils import ApiKeyError

        mock_movie.side_effect = ApiKeyError("tmdb")
        mock_season.side_effect = ApiKeyError("tmdb")
        set_kodi_shows({10: "55555"})
        cases = (
            (MOVIE, [_make_movie_item()]),
            (EPISODE, [_make_episode_item()]),
        )
        for media_type, items in cases:
            (tmp_path / media_type.name).mkdir()
            tracker = _make_tracker(tmp_path / media_type.name)
            with _scan_log() as mock_log, pytest.raises(ApiKeyError):
                run_scan(
                    media_type, tracker, _libs(frozenset({"plot"})), "bad_key", _make_settings(),
                    items=items,
                )
            tracker.close()
        assert mock_season.called
        events = [c.kwargs.get("event") for c in mock_log.method_calls]
        assert "scan.apikey" not in events


class TestRunScanMultipleItems:
    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_processes_multiple_movies(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [
            _make_movie_item(title="Movie A", tmdb_id="111", movie_id=1),
            _make_movie_item(title="Movie B", tmdb_id="222", movie_id=2),
        ]
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert stats["processed"] == 2
        assert stats["updated"] == 2
        assert mock_fetch.call_count == 2


# ---------------------------------------------------------------------------
# Integration tests: maturity gating (due / not-due / final)
# ---------------------------------------------------------------------------


class TestRunScanMaturity:
    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_skips_final_old_sampled_field(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """Old content already sampled once is final -> not fetched again."""
        item = _make_movie_item()
        item["premiered"] = "2000-01-01"
        mock_get_all.return_value = [item]
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "rating", next_retry=None, settings_fp=_fp("rating"),
        )
        tracker.commit()

        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert stats["skipped"] >= 1
        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_skips_volatile_field_before_due_date(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """A young field whose next_retry is in the future is not resampled."""
        item = _make_movie_item()
        item["premiered"] = date.today().isoformat()  # young -> volatile
        mock_get_all.return_value = [item]
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        # Already sampled once with a far-future due date.
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "rating", next_retry="2099-01-01", settings_fp=_fp("rating"),
        )
        tracker.commit()

        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert stats["skipped"] >= 1
        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_resamples_volatile_field_past_due_date(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """A young field whose next_retry has passed is resampled."""
        item = _make_movie_item()
        item["premiered"] = date.today().isoformat()  # young -> volatile
        mock_get_all.return_value = [item]
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "rating", next_retry="2020-01-01", settings_fp=_fp("rating"),
        )
        tracker.commit()

        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert mock_fetch.called

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_first_encounter_always_fetches(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """A never-sampled field (fetch_count 0) is always due, any age."""
        item = _make_movie_item()
        item["premiered"] = "2000-01-01"  # old, but never sampled
        mock_get_all.return_value = [item]
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
        )

        field = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        assert field is not None and field["fetch_count"] == 1
        assert mock_fetch.called
        tracker.close()

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_fetch_count_increments_across_volatile_scans(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        """Each resample of a volatile field bumps fetch_count."""
        item = _make_movie_item()
        item["premiered"] = date.today().isoformat()  # young -> volatile
        mock_get_all.return_value = [item]
        mock_fetch.return_value = None

        tracker = _make_tracker(tmp_path)
        run_scan(MOVIE, tracker, _libs(frozenset({"rating"})), "fake_key", _make_settings())

        field = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        assert field["fetch_count"] == 1
        assert field["next_retry"] is not None

        # Back-date the field's next_retry so the next scan resamples it.
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "rating", next_retry="2020-01-01", settings_fp=_fp("rating"),
        )
        tracker.commit()

        tracker.start_new_cycle()
        run_scan(MOVIE, tracker, _libs(frozenset({"rating"})), "fake_key", _make_settings())

        field = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        # 1 (first scan) + 1 (manual record_field_fetch) + 1 (second scan).
        assert field["fetch_count"] == 3
        tracker.close()


class TestRunScanPerFieldRefresh:
    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_one_empty_field_does_not_block_a_good_field(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """A field with no data is still sampled while a sibling with data is
        written; both record a fetch."""
        mock_get_all.return_value = [_make_movie_item()]
        # TMDB provides plot but no tagline.
        mock_fetch.return_value = _tmdb_movie_response(tagline="")
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot", "tagline"})),
            "fake_key", _make_settings(),
        )

        plot = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        assert plot is not None and plot["fetch_count"] == 1
        tagline = tracker.get_field_status("movie", _MOVIE_IDENTITY, "tagline")
        assert tagline is not None and tagline["fetch_count"] == 1
        tracker.close()

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_transient_failure_does_not_advance_counter(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        """A transient provider failure is not a clean answer: fetch_count is
        not advanced, so the field is retried next scan."""
        from resources.lib.engine.breaker import CircuitBreaker
        from resources.lib.utils import TransientProviderError

        item = _make_movie_item()
        item["premiered"] = date.today().isoformat()
        mock_get_all.return_value = [item]
        mock_fetch.side_effect = TransientProviderError("boom")

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
            breaker=CircuitBreaker(threshold=5),
        )

        field = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        # No clean answer -> only the reason is recorded, never a sample.
        assert field["fetch_count"] == 0 and field["fetched_at"] is None
        assert field["last_reason"] == "unchecked"
        tracker.close()


# ---------------------------------------------------------------------------
# Tests: pre-built items parameter
# ---------------------------------------------------------------------------


class TestRunScanWithItems:
    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_items_param_skips_kodi_query(
        self, mock_fetch, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        """When items= is provided, get_all_items should NOT be called."""
        mock_fetch.return_value = _tmdb_movie_response()
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating", "plot"})),
            "fake_key", _make_settings(),
            items=[_make_movie_item()],
        )
        tracker.close()

        assert not mock_get_all.called
        assert stats["processed"] >= 1
        assert stats["updated"] >= 1

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_empty_items_list_processes_nothing(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
            items=[],
        )
        tracker.close()

        assert not mock_get_all.called
        assert not mock_fetch.called
        assert stats["processed"] == 0


class TestRunScanCircuitBreaker:
    """Provider-failure taxonomy + cycle-level breaker wiring."""

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_transient_error_does_not_count_as_error(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.breaker import CircuitBreaker
        from resources.lib.utils import TransientProviderError

        mock_get_all.return_value = [_make_movie_item()]
        mock_fetch.side_effect = TransientProviderError("boom")

        tracker = _make_tracker(tmp_path)
        breaker = CircuitBreaker(threshold=5)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
            breaker=breaker,
        )
        tracker.close()

        # A transient failure leaves both providers None -> no-data path:
        # the attempt is recorded but it is not an "error".
        assert stats["errors"] == 0
        assert stats["processed"] == 1

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_transient_error_trips_breaker_after_threshold(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.breaker import CircuitBreaker
        from resources.lib.utils import TransientProviderError

        # Three distinct movies all fail transiently.
        mock_get_all.return_value = [
            _make_movie_item(title="M1", tmdb_id="1", movie_id=1),
            _make_movie_item(title="M2", tmdb_id="2", movie_id=2),
            _make_movie_item(title="M3", tmdb_id="3", movie_id=3),
        ]
        mock_fetch.side_effect = TransientProviderError("boom")

        tracker = _make_tracker(tmp_path)
        breaker = CircuitBreaker(threshold=3)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
            breaker=breaker,
        )
        tracker.close()

        assert breaker.is_disabled("tmdb") is True
        # Breaker tripped on the 3rd failure, so all 3 fetches were attempted.
        assert mock_fetch.call_count == 3

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_none_return_does_not_trip_breaker(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.breaker import CircuitBreaker

        mock_get_all.return_value = [
            _make_movie_item(title="M1", tmdb_id="1", movie_id=1),
            _make_movie_item(title="M2", tmdb_id="2", movie_id=2),
            _make_movie_item(title="M3", tmdb_id="3", movie_id=3),
        ]
        mock_fetch.return_value = None  # no-data, not a failure

        tracker = _make_tracker(tmp_path)
        breaker = CircuitBreaker(threshold=1)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
            breaker=breaker,
        )
        tracker.close()

        assert breaker.is_disabled("tmdb") is False
        assert stats["errors"] == 0

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_tmdb_disabled_stops_pass(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.breaker import CircuitBreaker

        mock_get_all.return_value = [
            _make_movie_item(title="M1", tmdb_id="1", movie_id=1),
            _make_movie_item(title="M2", tmdb_id="2", movie_id=2),
        ]
        mock_fetch.return_value = _tmdb_movie_response()

        tracker = _make_tracker(tmp_path)
        breaker = CircuitBreaker(threshold=1)
        # Pre-disable TMDB: the pass must stop before any fetch.
        breaker.record_failure("tmdb")

        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
            breaker=breaker,
        )
        tracker.close()

        assert mock_fetch.call_count == 0

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_breaker_persists_across_two_run_scan_calls(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.breaker import CircuitBreaker
        from resources.lib.utils import TransientProviderError

        mock_fetch.side_effect = TransientProviderError("boom")

        tracker = _make_tracker(tmp_path)
        breaker = CircuitBreaker(threshold=2)

        # First pass: one failing movie -> 1 failure, not yet disabled.
        mock_get_all.return_value = [_make_movie_item(title="M1", tmdb_id="1", movie_id=1)]
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
            breaker=breaker,
        )
        assert breaker.is_disabled("tmdb") is False

        # Second pass sharing the SAME breaker: second failure trips it.
        mock_get_all.return_value = [_make_movie_item(title="M2", tmdb_id="2", movie_id=2)]
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "fake_key", _make_settings(),
            breaker=breaker,
        )
        tracker.close()

        assert breaker.is_disabled("tmdb") is True


def test_same_title_movies_get_separate_tracker_rows(tmp_path):
    # Two movies named "Dune", different years and tmdb ids
    from resources.lib.data.tracker import TrackerDB
    db = TrackerDB(str(tmp_path / "backfill.db"))
    a = {"title": "Dune", "year": 1984, "uniqueid": {"tmdb": "841"}}
    b = {"title": "Dune", "year": 2021, "uniqueid": {"tmdb": "438631"}}
    db.upsert_item("movie", compute_identity(a, MOVIE), title="Dune", kodi_id=1)
    db.upsert_item("movie", compute_identity(b, MOVIE), title="Dune", kodi_id=2)
    assert db.get_item("movie", "tmdb:841")["kodi_id"] == 1
    assert db.get_item("movie", "tmdb:438631")["kodi_id"] == 2
    db.close()


# ---------------------------------------------------------------------------
# run_scan reset path (D3 "Update now")
# ---------------------------------------------------------------------------


class TestRunScanReset:
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_reset_overwrites_nonempty_plot(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """A reset run overwrites an existing non-empty plot."""
        item = _make_movie_item(plot="Existing curated plot")
        mock_fetch.return_value = _tmdb_movie_response(plot="Fresh provider plot")
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
            items=[item], reset=True,
        )
        tracker.close()

        assert stats["updated"] >= 1
        _, kwargs = mock_update.call_args
        assert kwargs.get("plot") == "Fresh provider plot"

    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_reset_refetches_final_field(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """Reset ignores maturity: a field a normal scan would treat as final
        (old content, already sampled) is refetched and overwritten."""
        item = _make_movie_item(plot="Existing curated plot")
        item["premiered"] = "2000-01-01"  # old -> would be final after one sample
        mock_fetch.return_value = _tmdb_movie_response(plot="Recovered plot")
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "plot", next_retry=None, settings_fp=_fp("plot"),
        )
        tracker.commit()

        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
            items=[item], reset=True,
        )

        assert mock_fetch.called
        assert stats["updated"] >= 1
        _, kwargs = mock_update.call_args
        assert kwargs.get("plot") == "Recovered plot"
        tracker.close()

    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_normal_scan_skips_final_field(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """Control: without reset, a final field (old content, already sampled)
        is not fetched."""
        item = _make_movie_item(plot="Existing curated plot")
        item["premiered"] = "2000-01-01"
        mock_fetch.return_value = _tmdb_movie_response(plot="Recovered plot")
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "plot", next_retry=None, settings_fp=_fp("plot"),
        )
        tracker.commit()

        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
            items=[item],
        )
        tracker.close()

        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_reset_keeps_field_clock(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """A reset run (Update now) leaves the clock of a field with history
        as it was: a manual refresh is not a sample of the item's ageing."""
        from datetime import date as _date
        item = _make_movie_item(plot="")
        item["premiered"] = "2000-01-01"
        mock_fetch.return_value = _tmdb_movie_response(plot="Fresh plot")
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        # Several prior samples.
        for _ in range(3):
            tracker.record_field_fetch(
                "movie", _MOVIE_IDENTITY, "plot", next_retry="2099-01-01"
            )
        tracker.commit()

        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
            items=[item], reset=True,
        )

        field = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        assert field is not None
        assert (field["fetch_count"], field["next_retry"]) == (3, "2099-01-01")
        assert field["next_retry"] > _date.today().isoformat()
        tracker.close()

    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_reset_ignores_cycle_processed(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """Reset bypasses the cycle-processed resume skip."""
        item = _make_movie_item(plot="Old plot")
        mock_fetch.return_value = _tmdb_movie_response(plot="New plot")
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.mark_cycle_processed("movie", _MOVIE_IDENTITY)

        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
            items=[item], reset=True,
        )
        tracker.close()

        assert mock_fetch.called
        assert stats["updated"] >= 1

    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_reset_bypasses_disabled_source(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """Reset skips the disabled-source gate: Update now must run even when
        the item's source is toggled off in the source config."""
        item = _make_movie_item(plot="")
        item["file"] = "smb://disabled-share/movies/test.mkv"
        mock_fetch.return_value = _tmdb_movie_response(plot="Fetched plot")
        mock_update.return_value = True

        source_config = {
            "sources": [
                {
                    "path": "smb://disabled-share/",
                    "enabled": False,
                    "language": "en-US",
                }
            ],
            "default_language": "en-US",
        }

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), source_config),
            "fake_key", _make_settings(),
            items=[item], reset=True,
        )
        tracker.close()

        assert mock_fetch.called, "Provider should be called even with disabled source"
        assert stats["updated"] >= 1

    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_normal_scan_skips_disabled_source(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """Control: without reset, a disabled source causes the item to be
        skipped and the provider is not called."""
        item = _make_movie_item(plot="")
        item["file"] = "smb://disabled-share/movies/test.mkv"
        mock_fetch.return_value = _tmdb_movie_response(plot="Fetched plot")
        mock_update.return_value = True

        source_config = {
            "sources": [
                {
                    "path": "smb://disabled-share/",
                    "enabled": False,
                    "language": "en-US",
                }
            ],
            "default_language": "en-US",
        }

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), source_config),
            "fake_key", _make_settings(),
            items=[item],
        )
        tracker.close()

        assert not mock_fetch.called
        assert stats["skipped"] >= 1


class TestCycleCompletionReporting:
    """run_scan must tell the caller whether it reached the end of the library.

    The daemon may only mark a cycle complete when it did; otherwise the resume
    watermark advances over items the scan never visited.
    """

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_completed_scan_reports_not_aborted(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_movie_item()]
        mock_fetch.return_value = {"plot": "A plot"}
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
        )
        tracker.close()
        assert stats["aborted"] is False

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_aborted_scan_reports_aborted(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [
            _make_movie_item(),
            _make_movie_item(title="Movie 2", tmdb_id="99999"),
        ]
        monitor = MagicMock()
        monitor.abortRequested.return_value = True
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(), monitor=monitor,
        )
        tracker.close()
        assert stats["aborted"] is True


class TestFailedWriteLeavesClockAlone:
    """A field whose Kodi write failed was not filled, so its maturity clock
    must not advance: otherwise aged content goes FINAL and is abandoned."""

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_failed_write_does_not_advance_fetch_count(
        self, mock_tmdb, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_movie_item()]
        mock_tmdb.return_value = {"plot": "A plot"}
        mock_update.return_value = False  # Kodi rejected the write

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
        )
        fs_map = tracker.get_field_status_map(
            "movie", compute_identity(_make_movie_item(), MOVIE)
        )
        tracker.close()

        assert stats["errors"] == 1
        assert fs_map.get("plot", {}).get("fetch_count", 0) == 0

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_successful_write_does_advance_fetch_count(
        self, mock_tmdb, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_movie_item()]
        mock_tmdb.return_value = {"plot": "A plot"}
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
        )
        fs_map = tracker.get_field_status_map(
            "movie", compute_identity(_make_movie_item(), MOVIE)
        )
        tracker.close()

        assert fs_map["plot"]["fetch_count"] == 1


class TestEpisodeTransientDoesNotAdvanceClock:
    """A TMDB transient failure on the episode path is not an answer, so it
    must not advance the maturity clock (the _TRANSIENT sentinel contract)."""

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_season_transient_leaves_fetch_count_at_zero(
        self, mock_fetch_season, mock_update, mock_get_all,
        tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        mock_get_all.return_value = [_make_episode_item()]
        mock_fetch_season.side_effect = TransientProviderError("http 503")
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"rating", "plot", "title"})),
            "fake_key", _make_settings(),
        )
        fs_map = tracker.get_field_status_map(
            "episode", _ep_key(_make_episode_item())
        )
        tracker.close()

        assert fs_map and all(
            (r["fetch_count"], r["fetched_at"], r["last_reason"]) == (0, None, "unchecked")
            for r in fs_map.values()
        )


class TestTransientFieldsAreCounted:
    """Update now tells "could not check" from "no changes" by this count."""

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_transient_fetch_counts_each_unchecked_field(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        mock_fetch.side_effect = TransientProviderError("http 503")
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot", "tagline"})),
            "k", _make_settings(), items=[_make_movie_item()],
        )
        tracker.close()

        assert stats["transient"] == 2 and stats["updated"] == 0

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_answered_fields_count_nothing(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[_make_movie_item()],
        )
        tracker.close()

        assert stats["transient"] == 0


class TestReenabledFieldIsCheckedAgain:
    """A field switched off and on again is checked once more, even if it
    had finished, since Kodi's value may have changed meanwhile."""

    def _finished_plot(self, tracker):
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        for _ in range(8):
            tracker.record_field_fetch(
                "movie", _MOVIE_IDENTITY, "plot", next_retry=None,
                written_value=None, settings_fp=_fp("plot", MOVIE),
            )
        tracker.commit()

    @pytest.mark.parametrize("off_scan,fetched", [(False, False), (True, True)])
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_plot_off_then_on(
        self, mock_fetch, mock_update, off_scan, fetched, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        self._finished_plot(tracker)
        if off_scan:
            run_scan(MOVIE, tracker, _libs(frozenset({"tagline"})),
                     "k", _make_settings(), items=[_make_movie_item()])
        tracker.start_new_cycle()  # the field is switched on in a later cycle
        mock_fetch.reset_mock()
        run_scan(MOVIE, tracker, _libs(frozenset({"plot"})),
                 "k", _make_settings(), items=[_make_movie_item()])
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()

        assert mock_fetch.called is fetched
        if fetched:
            assert row["fetch_count"] == 1


class TestUpdateNowKeepsCadence:
    """Update now is a correction the user asked for, not a sample of the
    item's ageing: it records what it wrote but leaves the schedule alone."""

    def _seed(self, tracker, field="plot", count=4, next_retry="2030-01-01", fp=None):
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        for _ in range(count):
            tracker.record_field_fetch(
                "movie", _MOVIE_IDENTITY, field, next_retry=next_retry,
                settings_fp=fp if fp is not None else _fp(field, MOVIE),
            )
        tracker.commit()

    def _run(self, tracker, fields=("plot",), reset=True):
        return run_scan(MOVIE, tracker, _libs(frozenset(fields)),
                        "k", _make_settings(), items=[_make_movie_item(plot="Old")],
                        reset=reset)

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_field_with_history_keeps_its_clock(self, mock_fetch, mock_update, tmp_path, kodi_stubs):
        mock_fetch.return_value = _tmdb_movie_response(plot="New plot")
        tracker = _make_tracker(tmp_path)
        self._seed(tracker)
        self._run(tracker)
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()
        assert _written(mock_update, "plot") == "New plot"
        assert (row["fetch_count"], row["next_retry"]) == (4, "2030-01-01")
        assert row["written_value"] is not None

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_field_without_history_gets_a_first_sample(self, mock_fetch, mock_update, tmp_path, kodi_stubs):
        mock_fetch.return_value = _tmdb_movie_response(plot="New plot")
        tracker = _make_tracker(tmp_path)
        self._run(tracker)
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()
        assert row["fetch_count"] == 1 and row["next_retry"]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_transient_records_only_the_unchecked_reason(self, mock_fetch, mock_update, tmp_path, kodi_stubs):
        from resources.lib.utils import TransientProviderError
        mock_fetch.side_effect = TransientProviderError("http 503")
        tracker = _make_tracker(tmp_path)
        self._seed(tracker)
        before = dict(tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot"))
        self._run(tracker)
        after = dict(tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot"))
        tracker.close()
        assert after.pop("last_reason") == "unchecked"
        before.pop("last_reason")
        assert after == before

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_changed_settings_in_a_scheduled_scan_still_rebaseline(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="New plot")
        tracker = _make_tracker(tmp_path)
        self._seed(tracker, fp="old settings")
        self._run(tracker, reset=False)
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()
        assert row["fetch_count"] == 1


class TestProgressHook:
    """run_scan reports each item before it starts and can be stopped
    between items (a show or season refresh in a progress window)."""

    def _items(self):
        return [_make_movie_item(title=t, tmdb_id=str(100 + n), movie_id=n + 1, plot="")
                for n, t in enumerate("ABC")]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_progress_called_before_each_item_with_live_stats(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="New plot")
        seen = []

        def progress(index, item, stats):
            seen.append((index, item["title"], stats["updated"]))
            return True

        tracker = _make_tracker(tmp_path)
        run_scan(MOVIE, tracker, _libs(frozenset({"plot"})), "k",
                 _make_settings(), items=self._items(), reset=True, progress=progress)
        tracker.close()
        assert seen == [(0, "A", 0), (1, "B", 1), (2, "C", 2)]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_progress_false_stops_before_that_item(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="New plot")
        tracker = _make_tracker(tmp_path)
        items = self._items()
        stats = run_scan(MOVIE, tracker, _libs(frozenset({"plot"})), "k",
                         _make_settings(), items=items, reset=True,
                         progress=lambda index, item, stats: index < 1)
        second = tracker.get_field_status_map("movie", compute_identity(items[1], MOVIE))
        tracker.close()
        assert mock_fetch.call_count == 1
        assert stats["stopped"] is True and stats["aborted"] is False
        assert second == {}


class TestConsecutiveCycles:
    """End-to-end guard for the defect where the shipped default configuration
    never started a second cycle: cycle_processed stayed 1 for every item, so
    the whole library was skipped from cycle 2 on and last_seen froze."""

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_second_cycle_processes_the_library_again(
        self, mock_tmdb, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_movie_item()]
        mock_tmdb.return_value = {"plot": "A plot"}
        mock_update.return_value = True

        tracker = _make_tracker(tmp_path)
        fields = frozenset({"plot"})
        settings = _make_settings()

        # Cycle 1, run to completion.
        tracker.begin_cycle(resume_interrupted=True)
        first = run_scan(
            MOVIE, tracker, _libs(fields, settings=settings), "k", settings,
        )
        tracker.mark_cycle_complete()

        # Cycle 2, with resume_interrupted still at its shipped default.
        # Backdate last_seen so a refresh in cycle 2 is observable.
        identity = compute_identity(_make_movie_item(), MOVIE)
        tracker._conn.execute(
            "UPDATE items SET last_seen = ?", ("2000-01-01",),
        )
        tracker._conn.commit()

        tracker.begin_cycle(resume_interrupted=True)
        run_scan(
            MOVIE, tracker, _libs(fields, settings=settings), "k", settings,
        )
        last_seen_after_cycle_2 = tracker.get_item("movie", identity)["last_seen"]
        tracker.close()

        # Cycle 2 need not re-fetch (the field is not due yet), but it MUST
        # reach the item: with the cycle never reopening, the resume check
        # short-circuited above update_last_seen, last_seen froze at cycle 1,
        # and prune_orphans then deleted the rows of items still in the library.
        assert first["processed"] == 1
        assert last_seen_after_cycle_2 == date.today().isoformat()


def _tripped_breaker(provider):
    # type: (str) -> Any
    from resources.lib.engine.breaker import CircuitBreaker
    breaker = CircuitBreaker()
    while not breaker.is_disabled(provider):
        breaker.record_failure(provider)
    return breaker


class TestUnheardProviderDoesNotAdvanceClock:
    """A provider the item would have consulted but did not hear from, because
    its breaker was already open or an earlier step of the same provider failed
    transiently, is a missing answer, not an empty one. Recording it as a fetch
    would finalize old content on nothing (the maturity-clock invariant)."""

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_open_tmdb_breaker_leaves_movie_clock_at_zero(
        self, mock_tmdb, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        mock_get_all.return_value = [_make_movie_item()]

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot", "rating"})),
            "fake_key", _make_settings(), breaker=_tripped_breaker("tmdb"),
        )
        fs_map = tracker.get_field_status_map("movie", _MOVIE_IDENTITY)
        tracker.close()

        mock_tmdb.assert_not_called()
        assert all(row["fetch_count"] == 0 for row in fs_map.values())

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.providers.tmdb.resolve_id")
    def test_transient_resolve_id_leaves_clock_at_zero(
        self, mock_resolve, mock_tmdb, mock_update, mock_get_all,
        tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        item = _make_movie_item()
        item["uniqueid"] = {"imdb": "tt0000001"}
        mock_get_all.return_value = [item]
        mock_resolve.side_effect = TransientProviderError("http 503")

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot", "rating"})),
            "fake_key", _make_settings(),
        )
        fs_map = tracker.get_field_status_map("movie", compute_identity(item, MOVIE))
        tracker.close()

        mock_tmdb.assert_not_called()
        assert all(row["fetch_count"] == 0 for row in fs_map.values())


class TestEpisodeShowLookup:
    """Episodes reach their show through the Kodi tvshowid, never the title."""

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_episode_show_lookup_miss_is_transient_not_clean(
        self, mock_season, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        item = _make_episode_item()
        item["tvshowid"] = 99
        mock_get_all.return_value = [item]

        tracker = _make_tracker(tmp_path)
        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"plot", "title"})),
            "fake_key", _make_settings(),
        )
        fs_map = tracker.get_field_status_map("episode", compute_identity(item, EPISODE))
        tracker.close()

        mock_season.assert_not_called()
        assert all(row["fetch_count"] == 0 for row in fs_map.values())

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_episode_without_tvshowid_is_transient(
        self, mock_season, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        item = _make_episode_item()
        del item["tvshowid"]
        mock_get_all.return_value = [item]

        tracker = _make_tracker(tmp_path)
        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"plot", "title"})),
            "fake_key", _make_settings(),
        )
        fs_map = tracker.get_field_status_map("episode", compute_identity(item, EPISODE))
        tracker.close()

        mock_season.assert_not_called()
        assert all(row["fetch_count"] == 0 for row in fs_map.values())

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_episode_uses_its_own_show_when_titles_collide(
        self, mock_season, mock_update, mock_get_all, tmp_path, kodi_stubs
    ):
        item = _make_episode_item(showtitle="The Office")
        item["tvshowid"] = 2
        mock_get_all.return_value = [item]
        mock_season.return_value = [_tmdb_episode_data()]

        tracker = _make_tracker(tmp_path)
        set_kodi_shows({1: "2316", 2: "2996"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"plot", "title"})),
            "fake_key", _make_settings(),
        )
        tracker.close()

        assert mock_season.call_args[0][0] == "2996"


# ---------------------------------------------------------------------------
# Phase 7d: TMDB/TVDB text chain, IMDb ratings module, per-field verdict
# ---------------------------------------------------------------------------

_SHOWS = "smb://server/shows/"


def _nl_source_config():
    # type: () -> Dict[str, Any]
    return {
        "sources": [{"path": _SHOWS, "language": "nl-NL", "enabled": True}],
        "default_language": "en-US",
        "fallback_language": "en-US",
    }


def _nl_movie_source_config():
    # type: () -> Dict[str, Any]
    return {
        "sources": [{"path": "smb://server/movies/", "language": "nl-NL", "enabled": True}],
        "default_language": "en-US",
        "fallback_language": "en-US",
    }


def _tvdb_episode(title="", ep_id="888"):
    # type: (str, Any) -> Any
    """Build a fetch_series_episodes stand-in keyed by language code."""
    return {ep_id: {"title": title, "plot": ""}}


def _register_show(tracker, tvdb_id="777", tmdb_id="55555"):
    """Show 10's row as this cycle's show pass left it: its recorded ids
    fill what Kodi's listing lacks (engine/showkeys.py)."""
    tracker.upsert_item("tvshow", "show-10", kodi_id=10, tmdb_id=tmdb_id, tvdb_id=tvdb_id)
    tracker.update_last_seen("tvshow", "show-10", date.today().isoformat())
    tracker.commit()


def _nl_episode(**overrides):
    # type: (...) -> Dict[str, Any]
    item = _make_episode_item(title="Aflevering 1")
    item["uniqueid"] = {"tmdb": "99999", "tvdb": "888"}
    item.update(overrides)
    return item


def _season_by_lang(by_lang):
    # type: (Dict[str, str]) -> Any
    """tmdb.fetch_season stand-in: the episode title depends on the language."""
    def fetch(show_id, season, key, language):
        return [_tmdb_episode_data(title=by_lang.get(language, ""), plot="")]
    return fetch


def _fs(tracker, media_type, item):
    return tracker.get_field_status_map(
        media_type.name, compute_identity(item, media_type)
    )


def _count(fs_map, field):
    return int(fs_map.get(field, {}).get("fetch_count") or 0)


def _written(mock_update, field):
    for c in mock_update.call_args_list:
        if field in c.kwargs:
            return c.kwargs[field]
    return None


class TestTextChain:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_tvdb_down_does_not_write_english_over_dutch(
        self, mock_season, mock_tvdb_eps, mock_update, tmp_path, kodi_stubs
    ):
        item = _nl_episode()
        mock_season.side_effect = _season_by_lang(
            {"nl-NL": "Aflevering 1", "en-US": "Pilot"}
        )
        mock_tvdb_eps.return_value = _tvdb_episode("Pilot EN")
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"}), _nl_source_config()),
            "k", _make_settings(), items=[item],
            breaker=_tripped_breaker("tvdb"),
        )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        assert _written(mock_update, "title") is None
        assert _count(fs_map, "title") == 0
        mock_tvdb_eps.assert_not_called()

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_text_order_tvdb_first(
        self, mock_tmdb, mock_tvdb, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_tvshow_item()
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "777"}
        mock_tmdb.return_value = _tmdb_tvshow_response(plot="TMDB plot")
        mock_tvdb.return_value = {"name": "Show", "overview": "TVDB plot", "names": []}
        settings = _make_settings()
        settings["text_source_order"] = 1

        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}), settings=settings),
            "k", settings, items=[item],
        )
        fs_map = _fs(tracker, TVSHOW, item)
        tracker.close()

        assert _written(mock_update, "plot") == "TVDB plot"
        assert fs_map["plot"]["source"] == "tvdb"
        assert fs_map["plot"]["fetch_count"] == 1
        mock_tvdb.assert_called_once_with("777", "eng")

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_text_order_default_tmdb_first_skips_tvdb(
        self, mock_tmdb, mock_tvdb, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_tvshow_item()
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "777"}
        mock_tmdb.return_value = _tmdb_tvshow_response(plot="TMDB plot")

        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert _written(mock_update, "plot") == "TMDB plot"
        mock_tvdb.assert_not_called()

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_fallback_order_default_tvdb_first(
        self, mock_season, mock_tvdb_eps, mock_update, tmp_path, kodi_stubs
    ):
        item = _nl_episode()
        mock_season.side_effect = _season_by_lang({"en-US": "Pilot TMDB"})
        mock_tvdb_eps.side_effect = lambda tid, lang: (
            _tvdb_episode("Pilot TVDB") if lang == "eng" else _tvdb_episode("")
        )
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"}), _nl_source_config()),
            "k", _make_settings(), items=[item],
        )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        assert _written(mock_update, "title") == "Pilot TVDB"
        assert fs_map["title"]["from_fallback"] == 1
        assert fs_map["title"]["source"] == "tvdb"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_fallback_order_tmdb_first(
        self, mock_season, mock_tvdb_eps, mock_update, tmp_path, kodi_stubs
    ):
        item = _nl_episode()
        mock_season.side_effect = _season_by_lang({"en-US": "Pilot TMDB"})
        mock_tvdb_eps.side_effect = lambda tid, lang: (
            _tvdb_episode("Pilot TVDB") if lang == "eng" else _tvdb_episode("")
        )
        settings = _make_settings()
        settings["fallback_order"] = 1
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"}), _nl_source_config(), settings),
            "k", settings, items=[item],
        )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        assert _written(mock_update, "title") == "Pilot TMDB"
        assert fs_map["title"]["source"] == "tmdb"
        assert [c.args[1] for c in mock_tvdb_eps.call_args_list] == ["nld"]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_folder_fallback_language_used(
        self, mock_season, mock_tvdb_eps, mock_update, tmp_path, kodi_stubs
    ):
        item = _nl_episode()
        mock_season.side_effect = _season_by_lang({})
        mock_tvdb_eps.side_effect = lambda tid, lang: (
            _tvdb_episode("Die Folge") if lang == "deu" else _tvdb_episode("")
        )
        config = _nl_source_config()
        config["fallback_language"] = "de-DE"
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"}), config),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert _written(mock_update, "title") == "Die Folge"
        langs = [c.args[1] for c in mock_tvdb_eps.call_args_list]
        assert langs == ["nld", "deu"]
        assert "en-US" not in [c.args[3] for c in mock_season.call_args_list]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_movies_text_tmdb_only(
        self, mock_tmdb, mock_tvdb, mock_tvdb_eps, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_movie_item(plot="")
        item["uniqueid"] = {"tmdb": "12345", "imdb": "tt0000001", "tvdb": "5"}
        mock_tmdb.side_effect = lambda tid, key, language: _tmdb_movie_response(
            plot="English plot" if language == "en-US" else "",
        )

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[item],
        )
        fs_map = _fs(tracker, MOVIE, item)
        tracker.close()

        assert _written(mock_update, "plot") == "English plot"
        assert fs_map["plot"]["from_fallback"] == 1
        assert [c.args[2] for c in mock_tmdb.call_args_list] == ["nl-NL", "en-US"]
        mock_tvdb.assert_not_called()
        mock_tvdb_eps.assert_not_called()

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_tvdb_auth_error_disables_tvdb_not_scan(
        self, mock_tmdb, mock_tvdb, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.breaker import CircuitBreaker
        from resources.lib.utils import TvdbAuthError

        item = _make_tvshow_item()
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "777"}
        mock_tmdb.return_value = _tmdb_tvshow_response(plot="TMDB plot")
        mock_tvdb.side_effect = TvdbAuthError("rejected")
        settings = _make_settings()
        settings["text_source_order"] = 1
        breaker = CircuitBreaker()

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}) | _DETAILS, settings=settings),
            "k", settings, items=[item], breaker=breaker,
        )
        fs_map = _fs(tracker, TVSHOW, item)
        tracker.close()

        assert breaker.is_disabled("tvdb")
        assert not breaker.is_disabled("tmdb")
        assert stats["tvdb_auth_failed"] is True
        assert _written(mock_update, "genre") == ["Drama"]
        assert _written(mock_update, "plot") is None
        assert _count(fs_map, "plot") == 0
        assert _count(fs_map, "genre") == 1
        assert stats["aborted"] is False

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_scan_stops_when_all_needed_providers_down(
        self, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        breaker = _tripped_breaker("tmdb")
        while not breaker.is_disabled("tvdb"):
            breaker.record_failure("tvdb")
        item = _make_tvshow_item()
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "777"}

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}) | _DETAILS),
            "k", _make_settings(), items=[item], breaker=breaker,
        )
        tracker.close()

        assert stats["aborted"] is True
        mock_tmdb.assert_not_called()

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_scan_continues_on_tvdb_when_tmdb_down(
        self, mock_tmdb, mock_tvdb, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_tvshow_item()
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "777"}
        mock_tvdb.return_value = {"name": "Show", "overview": "TVDB plot", "names": []}
        settings = _make_settings()
        settings["text_source_order"] = 1

        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}) | _DETAILS, settings=settings),
            "k", settings, items=[item], breaker=_tripped_breaker("tmdb"),
        )
        fs_map = _fs(tracker, TVSHOW, item)
        tracker.close()

        assert stats["aborted"] is False
        assert _written(mock_update, "plot") == "TVDB plot"
        assert _count(fs_map, "plot") == 1
        assert _count(fs_map, "genre") == 0

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_movie_pass_stops_when_tmdb_down(
        self, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[_make_movie_item()],
            breaker=_tripped_breaker("tmdb"),
        )
        tracker.close()

        assert stats["aborted"] is True


class TestRatingsVerdict:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_imdb_store_not_loaded_holds_only_rating(
        self, mock_season, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_episode_item(title="")
        item["uniqueid"] = {"tmdb": "99999", "imdb": "tt0000002"}
        mock_season.return_value = [_tmdb_episode_data()]
        settings = _make_settings()
        settings["imdb_ready"] = False

        tracker = _make_tracker(tmp_path)
        with patch("resources.lib.providers.imdb_ratings.lookup") as mock_lookup:
            set_kodi_shows({10: "55555"})
            run_scan(
                EPISODE, tracker, _libs(frozenset({"rating", "plot", "title"}), settings=settings),
                "k", settings, items=[item],
            )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        mock_lookup.assert_not_called()
        assert _written(mock_update, "ratings") is None
        assert _count(fs_map, "rating") == 0
        assert _count(fs_map, "votes") == 0
        assert _count(fs_map, "plot") == 1
        assert _count(fs_map, "title") == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_imdb_lookup_transient_holds_only_rating(
        self, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        with patch(
            "resources.lib.providers.imdb_ratings.lookup",
            side_effect=TransientProviderError("store not loaded"),
        ):
            run_scan(
                MOVIE, tracker, _libs(frozenset({"plot", "rating"})),
                "k", _make_settings(), items=[_make_movie_item()],
            )
        fs_map = _fs(tracker, MOVIE, _make_movie_item())
        tracker.close()

        assert _count(fs_map, "rating") == 0
        assert _count(fs_map, "plot") == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_imdb_not_consulted_cannot_hold_rating(
        self, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        mock_tmdb.return_value = _tmdb_movie_response()
        settings = _make_settings()
        settings["rating_source"] = 2  # TMDB only
        settings["imdb_ready"] = False

        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"}), settings=settings),
            "k", settings, items=[_make_movie_item()],
        )
        fs_map = _fs(tracker, MOVIE, _make_movie_item())
        tracker.close()

        assert _count(fs_map, "rating") == 1
        assert "themoviedb" in _written(mock_update, "ratings")

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_episode_enrichment_transient_holds_rating(
        self, mock_season, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        item = _make_episode_item()
        mock_season.return_value = [_tmdb_episode_data()]

        tracker = _make_tracker(tmp_path)
        with patch(
            "resources.lib.providers.tmdb.fetch_episode_external_ids",
            side_effect=TransientProviderError("http 503"),
        ):
            set_kodi_shows({10: "55555"})
            run_scan(
                EPISODE, tracker, _libs(frozenset({"rating", "plot"})),
                "k", _make_settings(), items=[item],
            )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        assert _written(mock_update, "ratings") is None
        assert _count(fs_map, "rating") == 0
        assert _count(fs_map, "plot") == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_rating_pref_imdb_only_uses_ratings_module(
        self, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        mock_tmdb.return_value = _tmdb_movie_response(rating=6.0, votes=10)
        settings = _make_settings()
        settings["rating_source"] = 3  # IMDb only

        tracker = _make_tracker(tmp_path)
        with patch(
            "resources.lib.providers.imdb_ratings.lookup", return_value=(8.1, 12345),
        ) as mock_lookup:
            run_scan(
                MOVIE, tracker, _libs(frozenset({"rating"}), settings=settings),
                "k", settings, items=[_make_movie_item()],
            )
        fs_map = _fs(tracker, MOVIE, _make_movie_item())
        tracker.close()

        mock_lookup.assert_called_once_with("tt0000001")
        ratings = _written(mock_update, "ratings")
        assert ratings["imdb"] == {"rating": 8.1, "votes": 12345, "default": True}
        assert "themoviedb" not in ratings
        assert fs_map["rating"]["source"] == "imdb"
        assert fs_map["rating"]["vote_count"] == 12345


class TestTextChainIds:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_placeholder_never_written_and_answered_empty(
        self, mock_season, mock_tvdb_eps, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_episode_item(title="")
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "888"}
        mock_season.return_value = [_tmdb_episode_data(title="Episode 1")]
        mock_tvdb_eps.return_value = _tvdb_episode("")
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"})),
            "k", _make_settings(), items=[item],
        )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        assert _written(mock_update, "title") is None
        assert _count(fs_map, "title") == 1
        mock_tvdb_eps.assert_called_once_with("777", "eng")

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_episode_without_show_tvdb_id_answers_nothing(
        self, mock_season, mock_tvdb_eps, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_episode_item(title="")
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "888"}
        mock_season.return_value = [_tmdb_episode_data(title="")]
        tracker = _make_tracker(tmp_path)
        # The show's lookups answered and found no TVDB id.
        _register_checked_show(tracker, tvdb_id=None, tmdb_id="55555")

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"})),
            "k", _make_settings(), items=[item],
        )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        mock_tvdb_eps.assert_not_called()
        assert _count(fs_map, "title") == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_tvdb_unsupported_language_answers_nothing(
        self, mock_tmdb, mock_tvdb, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_tvshow_item()
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "777"}
        mock_tmdb.return_value = _tmdb_tvshow_response(plot="TMDB plot")
        settings = _make_settings()
        settings["text_source_order"] = 1
        config = {
            "sources": [{"path": _SHOWS, "language": "xx-XX", "enabled": True}],
            "default_language": "en-US",
        }

        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}), config, settings),
            "k", settings, items=[item],
        )
        fs_map = _fs(tracker, TVSHOW, item)
        tracker.close()

        mock_tvdb.assert_not_called()
        assert _written(mock_update, "plot") == "TMDB plot"
        assert _count(fs_map, "plot") == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_tvdb_episode_list_fetched_once_per_show_and_language(
        self, mock_season, mock_tvdb_eps, mock_update, tmp_path, kodi_stubs
    ):
        first = _make_episode_item(title="")
        first["uniqueid"] = {"tmdb": "1", "tvdb": "888"}
        second = _make_episode_item(title="", episode=2)
        second["episodeid"] = 101
        second["uniqueid"] = {"tmdb": "2", "tvdb": "889"}
        mock_season.return_value = []
        mock_tvdb_eps.return_value = {
            "888": {"title": "One", "plot": ""}, "889": {"title": "Two", "plot": ""},
        }
        settings = _make_settings()
        settings["text_source_order"] = 1
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"}), settings=settings),
            "k", settings, items=[first, second],
        )
        tracker.close()

        mock_tvdb_eps.assert_called_once_with("777", "eng")
        titles = [c.kwargs.get("title") for c in mock_update.call_args_list]
        assert titles == ["One", "Two"]


# ---------------------------------------------------------------------------
# Phase 7d: unknown-type TVDB ids and TMDB cross-references
# ---------------------------------------------------------------------------

_BUURMAN_NAMES = ["Pat a Mat", "Buurman en Buurman"]


def _today_minus(days):
    # type: (int) -> str
    from datetime import timedelta
    return (date.today() - timedelta(days=days)).isoformat()


def _nl_show(title="Buurman en Buurman", uniqueid=None):
    # type: (str, Any) -> Dict[str, Any]
    item = _make_tvshow_item(title=title)
    item["uniqueid"] = uniqueid if uniqueid is not None else {"unknown": "80767"}
    return item


def _register_checked_show(tracker, tvdb_id="80767", tmdb_id=None, checked=True):
    tracker.upsert_item(
        "tvshow", "show-10", kodi_id=10, tmdb_id=tmdb_id, tvdb_id=tvdb_id,
        ids_checked=date.today().isoformat() if checked else None,
    )
    tracker.update_last_seen("tvshow", "show-10", date.today().isoformat())
    tracker.commit()


def _episode(ep_id, uniqueid, season=1, episode=1, title=""):
    # type: (int, Dict[str, str], int, int, str) -> Dict[str, Any]
    item = _make_episode_item(season=season, episode=episode, title=title)
    item["episodeid"] = ep_id
    item["uniqueid"] = uniqueid
    return item


def _row(tracker, media_type, item):
    return tracker.get_item(media_type.name, compute_identity(item, media_type))


class TestUnknownIds:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.resolve_id", return_value=None)
    @patch("resources.lib.providers.tvdb.fetch_series")
    def test_unknown_show_id_accepted_and_stored_as_tvdb(
        self, mock_tvdb, mock_resolve, mock_update, tmp_path, kodi_stubs
    ):
        item = _nl_show()
        mock_tvdb.return_value = {
            "name": "Buurman en Buurman", "overview": "Twee buren klussen.",
            "names": _BUURMAN_NAMES,
        }
        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}), _nl_source_config()),
            "k", _make_settings(), items=[item],
        )
        row = _row(tracker, TVSHOW, item)
        fs_map = _fs(tracker, TVSHOW, item)
        tracker.close()

        assert row["tvdb_id"] == "80767"
        assert row["ids_checked"] == date.today().isoformat()
        assert mock_resolve.call_args.kwargs["tvdb_id"] == "80767"
        assert _written(mock_update, "plot") == "Twee buren klussen."
        assert fs_map["plot"]["source"] == "tvdb"
        assert fs_map["plot"]["fetch_count"] == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.resolve_id", return_value=None)
    @patch("resources.lib.providers.tvdb.fetch_series")
    def test_unknown_show_id_rejected_when_name_differs(
        self, mock_tvdb, mock_resolve, mock_update, tmp_path, kodi_stubs
    ):
        item = _nl_show()
        mock_tvdb.return_value = {
            "name": "", "overview": "Something else.", "names": ["Pat a Mat", "Pat & Mat"],
        }
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}), _nl_source_config()),
            "k", _make_settings(), items=[item],
        )
        row = _row(tracker, TVSHOW, item)
        fs_map = _fs(tracker, TVSHOW, item)
        tracker.close()

        assert row["tvdb_id"] is None
        mock_resolve.assert_not_called()
        mock_update.assert_not_called()
        assert stats["skipped"] == 1 and stats["processed"] == 0
        assert _count(fs_map, "plot") == 0

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    def test_unknown_show_verification_transient_skips_without_answer(
        self, mock_tvdb, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        item = _nl_show()
        mock_tvdb.side_effect = TransientProviderError("503")
        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}), _nl_source_config()),
            "k", _make_settings(), items=[item],
        )
        row = _row(tracker, TVSHOW, item)
        fs_map = _fs(tracker, TVSHOW, item)
        tracker.close()

        assert row["ids_checked"] is None
        assert _count(fs_map, "plot") == 0
        mock_update.assert_not_called()

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb")
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    def test_unknown_episode_accepted_only_if_in_series_list(
        self, mock_eps, mock_find, mock_update, tmp_path, kodi_stubs
    ):
        listed = _episode(100, {"unknown": "340249"}, episode=1)
        unlisted = _episode(101, {"unknown": "999"}, episode=2)
        mock_eps.return_value = {"340249": {"title": "Het schilderij", "plot": ""}}
        tracker = _make_tracker(tmp_path)
        _register_checked_show(tracker)

        set_kodi_shows({10: ""})
        stats = run_scan(
            EPISODE, tracker, _libs(frozenset({"title"}), _nl_source_config()),
            "k", _make_settings(), items=[listed, unlisted],
        )
        listed_row = _row(tracker, EPISODE, listed)
        unlisted_row = _row(tracker, EPISODE, unlisted)
        tracker.close()

        assert listed_row["tvdb_id"] == "340249"
        assert unlisted_row["tvdb_id"] is None
        assert [c.args[0] for c in mock_update.call_args_list] == [100]
        assert _written(mock_update, "title") == "Het schilderij"
        assert stats["processed"] == 1 and stats["skipped"] == 1
        # One episode list for the show serves both verifications.
        assert mock_eps.call_count == 1
        # The show answered "not on TMDB": no per-episode /find.
        mock_find.assert_not_called()

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_episode_external_ids")
    @patch("resources.lib.providers.tmdb.fetch_season")
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb")
    def test_tvdb_only_episode_gets_tmdb_and_imdb_via_find(
        self, mock_find, mock_season, mock_ep_ids, mock_update, tmp_path, kodi_stubs
    ):
        item = _episode(100, {"tvdb": "888"})
        mock_find.return_value = {
            "tmdb_id": "99999", "show_tmdb_id": "55555", "season": 1, "episode": 1,
        }
        mock_season.return_value = [_tmdb_episode_data()]
        mock_ep_ids.return_value = {"imdb_id": "tt0777", "tvdb_id": "888"}
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"})),
            "k", _make_settings(), items=[item],
        )
        row = _row(tracker, EPISODE, item)
        tracker.close()

        mock_find.assert_called_once_with("k", "888")
        assert mock_ep_ids.call_args.args[:3] == ("55555", 1, 1)
        assert row["tmdb_id"] == "99999"
        assert row["imdb_id"] == "tt0777"
        assert row["ids_checked"] == date.today().isoformat()
        assert _written(mock_update, "title") == "Pilot"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow_external_ids")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_tmdb_only_show_gets_tvdb_via_external_ids(
        self, mock_tmdb, mock_ids, mock_tvdb, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_tvshow_item()
        mock_tmdb.return_value = _tmdb_tvshow_response(plot="")
        mock_ids.return_value = {"tvdb_id": "777"}
        mock_tvdb.return_value = {"name": "Show", "overview": "TVDB plot", "names": []}
        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[item],
        )
        row = _row(tracker, TVSHOW, item)
        tracker.close()

        mock_ids.assert_called_once_with("k", "99999")
        assert row["tvdb_id"] == "777"
        mock_tvdb.assert_called_once_with("777", "eng")
        assert _written(mock_update, "plot") == "TVDB plot"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    @patch("resources.lib.providers.tmdb.fetch_season")
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb")
    def test_cross_reference_transient_holds_dependent_fields(
        self, mock_find, mock_season, mock_eps, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        item = _episode(100, {"tvdb": "888"})
        mock_find.side_effect = TransientProviderError("503")
        mock_eps.return_value = {"888": {"title": "", "plot": "TVDB plot"}}
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker,
            _libs(frozenset({"title", "plot"}) | _DETAILS, settings={"text_source_order": 0}),
            "k", _make_settings(), items=[item],
        )
        fs_map = _fs(tracker, EPISODE, item)
        row = _row(tracker, EPISODE, item)
        tracker.close()

        mock_season.assert_not_called()
        mock_update.assert_not_called()
        assert _count(fs_map, "title") == 0
        assert _count(fs_map, "plot") == 0
        assert _count(fs_map, "runtime") == 0
        assert row["ids_checked"] is None

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow_external_ids")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    @patch("resources.lib.providers.tmdb.resolve_id", return_value="99999")
    def test_verified_ids_not_written_to_kodi(
        self, mock_resolve, mock_tmdb, mock_ids, mock_tvdb, mock_update,
        tmp_path, kodi_stubs
    ):
        accepted = _nl_show()
        accepted["tvshowid"] = 10
        crossref = _make_tvshow_item(title="Other", tmdb_id="12")
        crossref["tvshowid"] = 11
        mock_tvdb.return_value = {
            "name": "Buurman en Buurman", "overview": "", "names": _BUURMAN_NAMES,
        }
        mock_tmdb.return_value = _tmdb_tvshow_response(imdb_id="tt0009")
        mock_ids.return_value = {"tvdb_id": "777"}
        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}) | _DETAILS, _nl_source_config()),
            "k", _make_settings(), items=[accepted, crossref],
        )
        tracker.close()

        uids = [c.kwargs["uniqueid"] for c in mock_update.call_args_list if "uniqueid" in c.kwargs]
        assert uids, "the IMDb id write-back still happens"
        for uid in uids:
            assert "tvdb" not in uid and "thetvdb" not in uid
            assert "777" not in uid.values()
        assert {"unknown": "80767", "imdb": "tt0009"} in uids
        assert {"tmdb": "12", "imdb": "tt0009"} in uids


class TestIdResolutionOrder:
    """Episodes depend on their show's ids; the rulings that keep a show that
    is not on TMDB from blocking TVDB text forever."""

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb")
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    def test_show_answered_no_tmdb_id_episode_falls_through_to_tvdb(
        self, mock_eps, mock_find, mock_update, tmp_path, kodi_stubs
    ):
        item = _episode(100, {"tvdb": "340249"})
        mock_eps.return_value = {"340249": {"title": "Het schilderij", "plot": ""}}
        tracker = _make_tracker(tmp_path)
        _register_checked_show(tracker)

        set_kodi_shows({10: ""})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"}) | _DETAILS, _nl_source_config()),
            "k", _make_settings(), items=[item],
        )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        mock_find.assert_not_called()
        assert _written(mock_update, "title") == "Het schilderij"
        assert fs_map["title"]["source"] == "tvdb"
        assert _count(fs_map, "title") == 1
        assert _count(fs_map, "runtime") == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb")
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    def test_show_not_resolved_holds_episode_tmdb_steps(
        self, mock_eps, mock_find, mock_update, tmp_path, kodi_stubs
    ):
        item = _episode(100, {"tvdb": "340249"})
        mock_eps.return_value = {"340249": {"title": "Het schilderij", "plot": ""}}
        tracker = _make_tracker(tmp_path)
        _register_checked_show(tracker, checked=False)

        set_kodi_shows({10: ""})
        run_scan(
            EPISODE, tracker,
            _libs(frozenset({"title"}) | _DETAILS, _nl_source_config(), {"text_source_order": 0}),
            "k", dict(_make_settings(), text_source_order=0), items=[item],
        )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        mock_find.assert_not_called()
        mock_update.assert_not_called()
        assert _count(fs_map, "title") == 0
        assert _count(fs_map, "runtime") == 0

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_show_without_tvdb_not_resolved_holds_episode_tvdb_step(
        self, mock_season, mock_update, tmp_path, kodi_stubs
    ):
        item = _episode(100, {"tmdb": "99999", "tvdb": "888"})
        mock_season.return_value = [_tmdb_episode_data(title="")]
        tracker = _make_tracker(tmp_path)
        _register_checked_show(tracker, tvdb_id=None, tmdb_id="55555", checked=False)

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"})),
            "k", _make_settings(), items=[item],
        )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        assert _count(fs_map, "title") == 0

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    @patch("resources.lib.providers.tmdb.fetch_tvshow_external_ids")
    @patch("resources.lib.providers.tmdb.resolve_id", return_value=None)
    @patch("resources.lib.providers.tvdb.fetch_series")
    def test_show_ids_resolved_even_when_no_field_due(
        self, mock_tvdb, mock_resolve, mock_ids, mock_tmdb, mock_update,
        tmp_path, kodi_stubs
    ):
        from resources.lib.engine.scan import settings_fingerprint

        unknown = _nl_show()
        tmdb_only = _make_tvshow_item(title="Other", tmdb_id="12")
        tmdb_only["tvshowid"] = 11
        mock_tvdb.return_value = {"name": "", "overview": "", "names": _BUURMAN_NAMES}
        mock_ids.return_value = None
        tracker = _make_tracker(tmp_path)
        # The plot of each show is final: old content sampled once under
        # the current settings, so nothing is due.
        fp = settings_fingerprint("plot", {}, "nl-NL", "tvshow", "en-US")
        for show in (unknown, tmdb_only):
            show["premiered"] = "2000-01-01"
            identity = compute_identity(show, TVSHOW)
            tracker.upsert_item("tvshow", identity, kodi_id=show["tvshowid"])
            tracker.record_field_fetch("tvshow", identity, "plot", None, settings_fp=fp)
        tracker.commit()
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}), _nl_source_config()),
            "k", _make_settings(), items=[unknown, tmdb_only],
        )
        unknown_row = _row(tracker, TVSHOW, unknown)
        tmdb_row = _row(tracker, TVSHOW, tmdb_only)
        checked = tracker.get_checked_show_ids()
        tracker.close()

        assert unknown_row["tvdb_id"] == "80767"
        mock_resolve.assert_called_once()
        mock_ids.assert_called_once_with("k", "12")
        assert tmdb_row["tvdb_id"] is None
        assert checked == frozenset({10, 11})
        mock_tmdb.assert_not_called()
        mock_update.assert_not_called()


class TestCrossReferenceRecheck:
    @pytest.mark.parametrize("age_days,expect_call", [(10, False), (29, False), (30, True)])
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb", return_value=None)
    def test_answered_empty_find_rechecked_after_30_days(
        self, mock_find, mock_update, age_days, expect_call, tmp_path, kodi_stubs
    ):
        item = _episode(100, {"tvdb": "888"})
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)
        tracker.upsert_item(
            "episode", _ep_key(item), kodi_id=100,
            ids_checked=_today_minus(age_days),
        )
        tracker.commit()

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(_DETAILS),
            "k", _make_settings(), items=[item],
        )
        fs_map = _fs(tracker, EPISODE, item)
        row = _row(tracker, EPISODE, item)
        tracker.close()

        assert mock_find.called is expect_call
        # Either way TMDB has answered "no such episode": the field advances.
        assert _count(fs_map, "runtime") == 1
        expected = date.today().isoformat() if expect_call else _today_minus(age_days)
        assert row["ids_checked"] == expected

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb", return_value=None)
    def test_update_now_repeats_answered_empty_find(
        self, mock_find, mock_update, tmp_path, kodi_stubs
    ):
        """Update now asks again although the last answer is a day old; a
        scheduled scan waits (test_answered_empty_find_rechecked_after_30_days)."""
        item = _episode(100, {"tvdb": "888"})
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)
        for _ in range(2):
            tracker.start_new_cycle()
            set_kodi_shows({10: "55555"})
            run_scan(
                EPISODE, tracker, _libs(_DETAILS),
                "k", _make_settings(), items=[item],
                reset=True,
            )
        tracker.close()

        assert mock_find.call_count == 2

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow", return_value=None)
    @patch("resources.lib.providers.tmdb.fetch_tvshow_external_ids")
    def test_recently_checked_show_not_looked_up(
        self, mock_ids, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_tvshow_item()
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item(
            "tvshow", compute_identity(item, TVSHOW), kodi_id=10,
            ids_checked=_today_minus(3),
        )
        tracker.commit()
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        mock_ids.assert_not_called()


class TestImdbStoreErrorLogging:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.providers.imdb_ratings.lookup")
    def test_store_error_logged_once_per_scan(
        self, mock_lookup, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        mock_lookup.side_effect = RuntimeError("store broken")
        mock_tmdb.return_value = _tmdb_movie_response()
        items = []
        for n in range(3):
            movie = _make_movie_item(tmdb_id=str(100 + n), movie_id=n + 1)
            items.append(movie)
        settings = _make_settings()
        settings["rating_source"] = 3  # IMDb only

        tracker = _make_tracker(tmp_path)
        with _scan_log() as mock_log:
            run_scan(
                MOVIE, tracker, _libs(frozenset({"rating"}), settings=settings),
                "k", settings, items=items,
            )
        tracker.close()

        failures = [
            c for c in mock_log.exception.call_args_list
            if c.kwargs.get("event") == "scan.imdb_lookup_failed"
        ]
        assert len(failures) == 1
        assert mock_lookup.call_count == 3


class TestDeferredLookupsNotRecorded:
    """A lookup deferred because the show is not resolved yet did not answer,
    so it must not close the 30-day gate (ids_checked)."""

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb", return_value=None)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    def test_tmdb_deferred_for_unresolved_show_is_retried_next_scan(
        self, mock_eps, mock_find, mock_update, tmp_path, kodi_stubs
    ):
        item = _episode(100, {"unknown": "340249"})
        mock_eps.return_value = {"340249": {"title": "", "plot": ""}}
        tracker = _make_tracker(tmp_path)
        _register_checked_show(tracker, checked=False)

        set_kodi_shows({10: ""})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"}) | _DETAILS, _nl_source_config()),
            "k", _make_settings(), items=[item],
        )
        after_first = _row(tracker, EPISODE, item)
        first_counts = _fs(tracker, EPISODE, item)

        # The show resolves between the scans.
        _register_checked_show(tracker, tmdb_id="55555")
        tracker.start_new_cycle()
        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"}) | _DETAILS, _nl_source_config()),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert after_first["tvdb_id"] == "340249"
        assert after_first["ids_checked"] is None
        assert _count(first_counts, "runtime") == 0
        mock_find.assert_called_once_with("k", "340249")

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_unknown_verification_deferred_keeps_gate_open(
        self, mock_season, mock_update, tmp_path, kodi_stubs
    ):
        item = _episode(100, {"tmdb": "99999", "unknown": "340249"})
        mock_season.return_value = [_tmdb_episode_data()]
        tracker = _make_tracker(tmp_path)
        _register_checked_show(tracker, tvdb_id=None, tmdb_id="55555", checked=False)

        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(_DETAILS),
            "k", _make_settings(), items=[item],
        )
        row = _row(tracker, EPISODE, item)
        tracker.close()

        assert row["ids_checked"] is None


class TestShowWithCompleteIdsIsChecked:
    """A show whose TMDB and TVDB ids are both known after the id step has
    nothing left to look up, so its id-less episodes are matched by number
    instead of waiting for a lookup that will never run."""

    def _scan_show(self, tracker, item):
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[item],
        )
        return _row(tracker, TVSHOW, item)

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow", return_value=None)
    def test_show_with_kodi_ids_is_stamped_checked(
        self, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_tvshow_item()
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "80767"}
        tracker = _make_tracker(tmp_path)
        row = self._scan_show(tracker, item)
        tracker.close()

        assert row["ids_checked"] == date.today().isoformat()

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow", return_value=None)
    @patch("resources.lib.providers.tmdb.fetch_tvshow_external_ids")
    def test_failed_lookup_still_not_stamped(
        self, mock_ext, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        mock_ext.side_effect = TransientProviderError("503")
        item = _make_tvshow_item()
        tracker = _make_tracker(tmp_path)
        row = self._scan_show(tracker, item)
        tracker.close()

        assert row["ids_checked"] is None

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow", return_value=None)
    def test_idless_episode_of_such_show_is_matched_by_number(
        self, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.ids import _show_checked
        from resources.lib.engine.scanctx import _ScanCtx

        item = _make_tvshow_item()
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "80767"}
        tracker = _make_tracker(tmp_path)
        self._scan_show(tracker, item)
        checked = tracker.get_checked_show_ids()
        tracker.close()

        ctx = MagicMock(spec=_ScanCtx)
        ctx.checked_shows = checked
        assert _show_checked(ctx, {"tvshowid": 10})


class TestFoundEpisodeSeason:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_episode_external_ids")
    @patch("resources.lib.providers.tmdb.fetch_season")
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb")
    def test_found_episode_fetched_by_tmdb_numbering(
        self, mock_find, mock_season, mock_ep_ids, mock_update, tmp_path, kodi_stubs
    ):
        item = _episode(100, {"tvdb": "888"}, season=1, episode=1)
        mock_find.return_value = {
            "tmdb_id": "99999", "show_tmdb_id": "55555", "season": 2, "episode": 5,
        }
        mock_season.side_effect = lambda show, season, key, lang: (
            [_tmdb_episode_data(episode_number=5, season_number=2)] if season == 2 else []
        )
        mock_ep_ids.return_value = {"imdb_id": "tt0777"}
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        for _ in range(2):
            tracker.start_new_cycle()
            set_kodi_shows({10: "55555"})
            run_scan(
                EPISODE, tracker, _libs(frozenset({"title"})),
                "k", _make_settings(), items=[item],
                reset=True,
            )
        row = _row(tracker, EPISODE, item)
        tracker.close()

        assert mock_find.call_count == 1
        assert {c.args[1] for c in mock_season.call_args_list} == {2}
        assert mock_ep_ids.call_args.args[:3] == ("55555", 2, 5)
        assert row["tmdb_season"] == 2
        assert _written(mock_update, "title") == "Pilot"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season", return_value=[])
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb")
    def test_found_episode_missing_from_its_season_answers_nothing(
        self, mock_find, mock_season, mock_update, tmp_path, kodi_stubs
    ):
        item = _episode(100, {"tvdb": "888"})
        mock_find.return_value = {
            "tmdb_id": "99999", "show_tmdb_id": "55555", "season": 2, "episode": 5,
        }
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)
        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(_DETAILS),
            "k", _make_settings(), items=[item],
        )
        fs_map = _fs(tracker, EPISODE, item)
        tracker.close()

        assert mock_season.call_args.args[1] == 2
        assert _count(fs_map, "runtime") == 1


class TestShowYearVerification:
    @pytest.mark.parametrize("premiered,tvdb_year,accepted", [
        ("1976-06-01", 1976, True),
        ("2025-01-01", 1976, False),
        ("", 1976, True),
        ("2025-01-01", None, True),
    ])
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    def test_show_year_must_match_when_both_known(
        self, mock_tvdb, mock_update, premiered, tvdb_year, accepted,
        tmp_path, kodi_stubs
    ):
        item = _nl_show()
        item["premiered"] = premiered
        mock_tvdb.return_value = {
            "name": "", "overview": "", "names": _BUURMAN_NAMES, "year": tvdb_year,
        }
        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}), _nl_source_config()),
            "k", _make_settings(), items=[item],
        )
        row = _row(tracker, TVSHOW, item)
        tracker.close()

        assert (row["tvdb_id"] == "80767") is accepted


# ---------------------------------------------------------------------------
# NFO protection: NFO values are never changed; metamender fills empty fields
# and keeps refreshing what it wrote itself.
# ---------------------------------------------------------------------------


def _young_movie(**overrides):
    # type: (...) -> Dict[str, Any]
    item = _make_movie_item(**overrides)
    item["premiered"] = date.today().isoformat()  # volatile: re-sampled when due
    return item


def _seed_field(
    tracker, field, written_value, media_type=MOVIE, identity=_MOVIE_IDENTITY, settings=None,
):
    """A field sampled once before, now due again, with the given provenance."""
    tracker.upsert_item(media_type.name, identity, kodi_id=1, tmdb_id="12345")
    tracker.record_field_fetch(
        media_type.name, identity, field, next_retry="2020-01-01",
        written_value=written_value, settings_fp=_fp(field, media_type, settings=settings),
    )
    tracker.commit()


class TestNfoProtection:
    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_nfo_title_never_overwritten(
        self, mock_season, mock_update, _mock_nfo, tmp_path, kodi_stubs
    ):
        item = _make_episode_item(title="De Eerste Aflevering")
        mock_season.return_value = [_tmdb_episode_data(title="Pilot")]
        tracker = _make_tracker(tmp_path)
        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"title"})),
            "k", _make_settings(), items=[item],
        )
        fs = _fs(tracker, EPISODE, item)
        tracker.close()

        assert _written(mock_update, "title") is None
        # Answered and protected for good: the clock advances, no provenance.
        assert _count(fs, "title") == 1
        assert fs["title"]["written_value"] is None
        assert fs["title"]["source"] is None

    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_nfo_empty_plot_filled(
        self, mock_fetch, mock_update, _mock_nfo, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.protect import fingerprint

        mock_fetch.return_value = _tmdb_movie_response(plot="Een mooie film")
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[_make_movie_item(plot="")],
        )
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()

        assert _written(mock_update, "plot") == "Een mooie film"
        assert row["written_value"] == fingerprint("Een mooie film")
        assert row["source"] == "tmdb"

    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_nfo_field_we_wrote_is_refreshed(
        self, mock_fetch, mock_update, _mock_nfo, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.protect import fingerprint

        mock_fetch.return_value = _tmdb_movie_response(plot="Fresh plot")
        tracker = _make_tracker(tmp_path)
        _seed_field(tracker, "plot", fingerprint("Old plot"))
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[_young_movie(plot="Old plot")],
        )
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()

        assert _written(mock_update, "plot") == "Fresh plot"
        assert row["written_value"] == fingerprint("Fresh plot")
        assert row["fetch_count"] == 2

    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_nfo_field_changed_after_our_write_is_left(
        self, mock_fetch, mock_update, _mock_nfo, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.protect import fingerprint

        mock_fetch.return_value = _tmdb_movie_response(plot="Fresh plot")
        tracker = _make_tracker(tmp_path)
        _seed_field(tracker, "plot", fingerprint("Old plot"))
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[_young_movie(plot="Edited by the user")],
        )
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()

        assert _written(mock_update, "plot") is None
        assert not mock_update.called
        assert row["fetch_count"] == 2
        assert row["written_value"] == fingerprint("Old plot")

    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.providers.imdb_ratings.lookup", return_value=(7.0, 80))
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_nfo_ratings_imdb_slot_refreshed_default_kept(
        self, mock_fetch, mock_update, _mock_imdb, _mock_nfo, tmp_path, kodi_stubs
    ):
        import json

        from resources.lib.engine.resolve import slot_fingerprint

        nfo_slot = {"rating": 7.2, "votes": 300, "default": True}
        our_slot = {"rating": 6.5, "votes": 50, "default": False}
        item = _young_movie()
        item["ratings"] = {"themoviedb": nfo_slot, "imdb": our_slot}
        mock_fetch.return_value = _tmdb_movie_response(rating=7.5, votes=1000)
        tracker = _make_tracker(tmp_path)
        _seed_field(tracker, "rating", json.dumps({"imdb": slot_fingerprint(our_slot)}))
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "k", _make_settings(), items=[item],
        )
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        tracker.close()

        ratings = _written(mock_update, "ratings")
        assert ratings["imdb"] == {"rating": 7.0, "votes": 80, "default": False}
        assert ratings["themoviedb"] == nfo_slot
        owned = json.loads(row["written_value"])
        assert owned == {"imdb": slot_fingerprint({"rating": 7.0, "votes": 80})}
        assert row["fetch_count"] == 2

    @patch("resources.lib.engine.scan.nfo_state", return_value=UNREACHABLE)
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_unreachable_media_skips_item_without_clock_advance(
        self, mock_fetch, mock_update, _mock_nfo, tmp_path, kodi_stubs
    ):
        item = _make_movie_item()
        del item["uniqueid"]["tmdb"]  # would trigger an id lookup if processed
        mock_fetch.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        with patch("resources.lib.providers.tmdb.resolve_id") as mock_resolve:
            stats = run_scan(
                MOVIE, tracker, _libs(frozenset({"plot", "rating"})),
                "k", _make_settings(), items=[item],
            )
        fs = _fs(tracker, MOVIE, item)
        row = _row(tracker, MOVIE, item)
        tracker.close()

        assert not mock_fetch.called and not mock_resolve.called
        assert not mock_update.called
        assert fs == {}
        assert row["ids_checked"] is None
        assert not row["cycle_processed"]
        assert stats["unreachable"] == 1 and stats["skipped"] == 1

    @patch("resources.lib.engine.scan.media_gone", return_value=True)
    @patch("resources.lib.engine.scan.nfo_state", return_value=UNREACHABLE)
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_scan_counts_gone_not_unreachable(
        self, mock_fetch, mock_update, _mock_nfo, _mock_gone, tmp_path, kodi_stubs
    ):
        item = _make_movie_item()
        mock_fetch.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot", "rating"})),
            "k", _make_settings(), items=[item],
        )
        row = _row(tracker, MOVIE, item)
        tracker.close()

        assert not mock_fetch.called and not mock_update.called
        assert not row["cycle_processed"]
        assert stats["gone"] == 1 and stats["skipped"] == 1
        assert stats["unreachable"] == 0
        # The climb is bounded by the item's library folder (_libs' one
        # library covers every smb:// path).
        _mock_gone.assert_called_once_with(item["file"], root="smb://")

    @pytest.mark.parametrize("media_type", [TVSHOW, SEASON])
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season_posters")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_show_whose_folder_is_gone_counts_gone(
        self, mock_show, mock_posters, mock_update, media_type, tmp_path, kodi_stubs,
        monkeypatch,
    ):
        """A deleted show folder beside other shows is gone, for the show and
        its seasons alike, with xbmcvfs.exists checking a path as a folder
        only when it ends in a separator, as Kodi does."""
        from resources.lib.data import localart, nfo
        vfs = kodi_stubs["xbmcvfs"]
        vfs.exists.side_effect = lambda p: (
            os.path.isdir(p) if p.endswith(os.sep) else os.path.isfile(p))
        monkeypatch.setattr(nfo, "xbmcvfs", vfs)
        monkeypatch.setattr(localart, "xbmcvfs", vfs)
        # The real VFS checks, not the reachable item the autouse fixture gives.
        monkeypatch.setattr("resources.lib.engine.scan.nfo_state", nfo.nfo_state)
        monkeypatch.setattr("resources.lib.engine.scan.local_art_state",
                            localart.local_art_state)
        shows = tmp_path / "TV"
        (shows / "Other Show").mkdir(parents=True)
        (shows / "Other Show" / "S01E01.mkv").write_text("x")
        folder = str(shows / "Gone Show") + os.sep
        if media_type is TVSHOW:
            item = dict(_make_tvshow_item(), file=folder)
            fields = frozenset({"plot"})
        else:
            item = {"seasonid": 51, "season": 1, "showtitle": "Gone Show",
                    "tvshowid": 10, "title": "Season 1", "poster": "", "art": {},
                    "file": folder, "show_tmdb_id": "99999"}
            fields = frozenset({"poster"})
        tracker = _make_tracker(tmp_path)
        set_kodi_shows({10: "99999"})
        stats = run_scan(
            media_type, tracker, one_library(fields, path=str(tmp_path) + os.sep),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert stats["gone"] == 1 and stats["unreachable"] == 0
        assert not mock_update.called

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_nfo_detection_cached_per_scan(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        due_a = _make_movie_item(tmdb_id="1", movie_id=1)
        due_b = _make_movie_item(tmdb_id="2", movie_id=2)
        due_b["file"] = "smb://server/movies/b.mkv"
        final = _make_movie_item(tmdb_id="3", movie_id=3)
        final["premiered"] = "2000-01-01"
        mock_fetch.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        fields = frozenset({"plot", "rating"})
        run_scan(
            MOVIE, tracker, _libs(fields),
            "k", _make_settings(), items=[final],
        )
        final["plot"] = "Great movie"  # what Kodi now holds
        tracker.start_new_cycle()
        with patch("resources.lib.engine.scan.nfo_state", return_value=NO_NFO) as mock_nfo:
            run_scan(
                MOVIE, tracker, _libs(fields),
                "k", _make_settings(), items=[due_a, due_b, final],
            )
        tracker.close()

        # One check per item with work to do; the fully final item is not
        # looked at, so a sleeping share is not woken for it.
        assert sorted(c.args for c in mock_nfo.call_args_list) == [
            ("movie", "smb://server/movies/b.mkv"),
            ("movie", "smb://server/movies/test.mkv"),
        ]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_written_value_recorded_without_nfo_as_written_to_kodi(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """Provenance exists for every write, so an NFO added later still
        lets metamender refresh its own values. Runtime is fingerprinted in
        the seconds Kodi stores, not the provider's minutes."""
        import json

        from resources.lib.engine.protect import fingerprint
        from resources.lib.engine.resolve import slot_fingerprint

        mock_fetch.return_value = _tmdb_movie_response(runtime=120, rating=7.5, votes=1000)
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"}) | _DETAILS),
            "k", _make_settings(), items=[_make_movie_item()],
        )
        fs = _fs(tracker, MOVIE, _make_movie_item())
        tracker.close()

        assert _written(mock_update, "runtime") == 7200
        assert fs["runtime"]["written_value"] == fingerprint(7200)
        expected = {"themoviedb": slot_fingerprint({"rating": 7.5, "votes": 1000})}
        assert json.loads(fs["rating"]["written_value"]) == expected

    @patch("resources.lib.data.kodi.update_item", return_value=False)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_rejected_write_records_no_provenance(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="A plot")
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[_young_movie()],
        )
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()

        assert mock_update.called
        assert row is None

    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.providers.imdb_ratings.lookup", return_value=(7.0, 80))
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_nfo_ratings_unreadable_provenance_protects_slot(
        self, mock_fetch, mock_update, _mock_imdb, _mock_nfo, tmp_path, kodi_stubs
    ):
        item = _young_movie()
        item["ratings"] = {"imdb": {"rating": 6.5, "votes": 50, "default": True}}
        mock_fetch.return_value = _tmdb_movie_response(rating=0, votes=0)
        tracker = _make_tracker(tmp_path)
        _seed_field(tracker, "rating", "not json")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "k", _make_settings(), items=[item],
        )
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        tracker.close()

        assert _written(mock_update, "ratings") is None
        assert row["fetch_count"] == 2
        assert row["written_value"] == "not json"

    @patch("resources.lib.providers.imdb_ratings.lookup", return_value=(7.0, 80))
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_rating_provenance_keeps_slots_not_written_this_scan(
        self, mock_fetch, mock_update, _mock_imdb, tmp_path, kodi_stubs
    ):
        """A slot metamender owns stays owned when only another slot changed."""
        import json

        from resources.lib.engine.resolve import slot_fingerprint

        tmdb_slot = {"rating": 7.5, "votes": 1000, "default": True}
        item = _young_movie()
        item["ratings"] = {
            "themoviedb": tmdb_slot,
            "imdb": {"rating": 6.5, "votes": 50, "default": False},
        }
        mock_fetch.return_value = _tmdb_movie_response(rating=7.5, votes=1000)
        tracker = _make_tracker(tmp_path)
        settings = _make_settings()
        settings["rating_source"] = 3  # IMDb only: the TMDB slot is not written
        _seed_field(tracker, "rating", json.dumps({
            "themoviedb": slot_fingerprint(tmdb_slot),
            "imdb": slot_fingerprint({"rating": 6.5, "votes": 50}),
        }), settings=settings)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"}), settings=settings),
            "k", settings, items=[item],
        )
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        tracker.close()

        assert _written(mock_update, "ratings")["imdb"]["rating"] == 7.0
        assert json.loads(row["written_value"]) == {
            "themoviedb": slot_fingerprint(tmdb_slot),
            "imdb": slot_fingerprint({"rating": 7.0, "votes": 80}),
        }

    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_update_now_keeps_nfo_protection_and_records_provenance(
        self, mock_fetch, mock_update, _mock_nfo, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.protect import fingerprint

        item = _young_movie(plot="")
        item["tagline"] = "Van het NFO"
        mock_fetch.return_value = _tmdb_movie_response(plot="A plot", tagline="From TMDB")
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot", "tagline"})),
            "k", _make_settings(), items=[item], reset=True,
        )
        fs = _fs(tracker, MOVIE, item)
        tracker.close()

        assert _written(mock_update, "plot") == "A plot"
        assert _written(mock_update, "tagline") is None
        assert fs["plot"]["written_value"] == fingerprint("A plot")
        assert fs["tagline"]["written_value"] is None


class TestSourceFromWrittenValue:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_bare_year_firstaired_records_no_source(
        self, mock_season, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_episode_item()
        mock_season.return_value = [_tmdb_episode_data(firstaired="2025")]
        tracker = _make_tracker(tmp_path)
        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(_DETAILS),
            "k", _make_settings(), items=[item],
        )
        fs = _fs(tracker, EPISODE, item)
        tracker.close()

        assert _written(mock_update, "firstaired") is None
        assert _count(fs, "firstaired") == 1
        assert fs["firstaired"]["source"] is None
        assert fs["firstaired"]["written_value"] is None

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_value_already_in_kodi_records_source_not_provenance(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="Same plot")
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[_make_movie_item(plot="Same plot")],
        )
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()

        assert not mock_update.called
        assert row["source"] == "tmdb"
        assert row["written_value"] is None


class TestKodiStoredForm:
    def test_extract_fields_trims_text_like_kodi(self):
        out = _extract_fields({"plot": "  Een film.\n", "tagline": " \n"}, ["plot", "tagline"])
        assert out == {"plot": "Een film."}

    def test_extract_fields_list_padded_and_empty_entries(self):
        out = _extract_fields(
            {"genres": [" Drama ", "", "Actie / Avontuur", "  "]}, ["genre"],
        )
        assert out["genre"] == ["Drama", "Actie", "Avontuur"]

    def test_extract_fields_list_of_only_empty_entries_dropped(self):
        assert _extract_fields({"directors": ["", " "]}, ["director"]) == {}

    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_padded_overview_written_trimmed_and_recognised_next_scan(
        self, mock_fetch, mock_update, _mock_nfo, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.protect import fingerprint

        mock_fetch.return_value = _tmdb_movie_response(plot="Een film.\n")
        tracker = _make_tracker(tmp_path)
        item = _young_movie(plot="")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[item],
        )
        first = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        assert _written(mock_update, "plot") == "Een film."
        assert first["written_value"] == fingerprint("Een film.")

        def rescan(provider_plot):
            # Kodi returns the trimmed value it stored; the field is due again.
            tracker._conn.execute("UPDATE field_status SET next_retry = '2020-01-01'")
            tracker.start_new_cycle()
            mock_update.reset_mock()
            mock_fetch.return_value = _tmdb_movie_response(plot=provider_plot)
            run_scan(
                MOVIE, tracker, _libs(frozenset({"plot"})),
                "k", _make_settings(), items=[_young_movie(plot="Een film.")],
            )

        rescan("Een film.\n")
        assert not mock_update.called  # same-value skip matches
        rescan("Een betere film.\n")  # still recognised as ours, so refreshed
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()
        assert _written(mock_update, "plot") == "Een betere film."
        assert row["written_value"] == fingerprint("Een betere film.")

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_list_written_and_fingerprinted_in_kodi_form(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.protect import fingerprint

        mock_fetch.return_value = _tmdb_movie_response(genres=[" Drama ", "", "Komedie"])
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(_DETAILS),
            "k", _make_settings(), items=[_make_movie_item()],
        )
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "genre")
        tracker.close()

        assert _written(mock_update, "genre") == ["Drama", "Komedie"]
        assert row["written_value"] == fingerprint(["Drama", "Komedie"])


class TestRatingProvenanceRows:
    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.providers.imdb_ratings.lookup", return_value=(7.0, 80))
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_newer_votes_row_provenance_wins_over_stale_rating_row(
        self, mock_fetch, mock_update, _mock_imdb, _mock_nfo, tmp_path, kodi_stubs
    ):
        """The votes row holds the JSON of the last write and the rating row
        older JSON; the older JSON must not protect the slot metamender
        wrote."""
        import json

        from resources.lib.engine.resolve import slot_fingerprint

        our_slot = {"rating": 6.5, "votes": 50, "default": False}
        item = _young_movie()
        item["ratings"] = {"imdb": our_slot}
        mock_fetch.return_value = _tmdb_movie_response(rating=0, votes=0)
        tracker = _make_tracker(tmp_path)
        _seed_field(tracker, "rating", json.dumps(
            {"imdb": slot_fingerprint({"rating": 6.0, "votes": 10})},
        ))
        _seed_field(tracker, "votes", json.dumps({"imdb": slot_fingerprint(our_slot)}))
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "k", _make_settings(), items=[item],
        )
        rating = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        tracker.close()

        assert _written(mock_update, "ratings")["imdb"]["rating"] == 7.0
        assert json.loads(rating["written_value"]) == {
            "imdb": slot_fingerprint({"rating": 7.0, "votes": 80}),
        }

    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.providers.imdb_ratings.lookup", return_value=(7.0, 80))
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_no_row_matching_kodi_slot_protects_it(
        self, mock_fetch, mock_update, _mock_imdb, _mock_nfo, tmp_path, kodi_stubs
    ):
        import json

        from resources.lib.engine.resolve import slot_fingerprint

        item = _young_movie()
        item["ratings"] = {"imdb": {"rating": 6.5, "votes": 50, "default": True}}
        mock_fetch.return_value = _tmdb_movie_response(rating=0, votes=0)
        tracker = _make_tracker(tmp_path)
        stale = json.dumps({"imdb": slot_fingerprint({"rating": 6.0, "votes": 10})})
        _seed_field(tracker, "rating", stale)
        _seed_field(tracker, "votes", "not json")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"rating"})),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert _written(mock_update, "ratings") is None


# ---------------------------------------------------------------------------
# Fallback recheck (spec section 8) and settings fingerprint (section 9)
# ---------------------------------------------------------------------------

_MOVIES = "smb://server/movies/"


def _today_plus(days):
    # type: (int) -> str
    from datetime import timedelta
    return (date.today() + timedelta(days=days)).isoformat()


def _old_movie(plot="", **overrides):
    # type: (str, Any) -> Dict[str, Any]
    """Content past the stability age: final after one answered sample."""
    item = _make_movie_item(plot=plot, **overrides)
    item["premiered"] = "2000-01-01"
    return item


def _plot_by_lang(by_lang):
    # type: (Dict[str, str]) -> Any
    """tmdb.fetch_movie stand-in: the plot depends on the language."""
    return lambda tid, key, language: _tmdb_movie_response(plot=by_lang.get(language, ""))


def _seed_fallback_plot(tracker, value, checks=0, next_retry="2020-01-01", settings=None):
    """A plot metamender wrote from the fallback language, sampled since
    ``checks`` times, stamped with the current settings."""
    from resources.lib.engine.protect import fingerprint
    from resources.lib.engine.scan import settings_fingerprint

    tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
    fp = settings_fingerprint("plot", settings or _make_settings(), "nl-NL", "movie", "en-US")
    tracker.record_field_fetch(
        "movie", _MOVIE_IDENTITY, "plot", next_retry=next_retry, source="tmdb",
        written_value=fingerprint(value), from_fallback=True, settings_fp=fp,
    )
    tracker._conn.execute("UPDATE field_status SET fallback_checks = ?", (checks,))
    tracker.commit()


def _plot_row(tracker):
    return tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")


class TestFallbackRecheck:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_fallback_write_schedules_monthly_recheck(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"en-US": "English plot"})
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie()],
        )
        row = _plot_row(tracker)
        tracker.start_new_cycle()
        mock_fetch.reset_mock()
        # Old content would be final after one sample; a fallback value is not.
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        tracker.close()

        assert _written(mock_update, "plot") == "English plot"
        assert (row["from_fallback"], row["fallback_checks"]) == (1, 0)
        assert row["next_retry"] == _today_plus(FALLBACK_RECHECK_DAYS)
        assert not mock_fetch.called  # not due yet: skipped, not final

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_due_recheck_without_native_value_counts_once(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"en-US": "English plot"})
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot", checks=3)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        row = _plot_row(tracker)
        tracker.close()

        assert not mock_update.called
        # Fill-only: the fallback language is not asked for a filled field.
        assert [c.args[2] for c in mock_fetch.call_args_list] == ["nl-NL"]
        assert row["fetch_count"] == 2
        assert (row["from_fallback"], row["fallback_checks"]) == (1, 4)
        assert row["next_retry"] == _today_plus(FALLBACK_RECHECK_DAYS)

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_fallback_recheck_not_due_is_skipped(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot", next_retry=_today_plus(5))
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        row = _plot_row(tracker)
        tracker.close()

        assert not mock_fetch.called
        assert row["fetch_count"] == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_fallback_after_limit_is_final_in_scan(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot", checks=FALLBACK_RECHECKS)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        tracker.close()

        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_native_value_replaces_fallback_and_clears_flag(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.protect import fingerprint

        mock_fetch.side_effect = _plot_by_lang(
            {"nl-NL": "Nederlandse plot", "en-US": "English plot"},
        )
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot", checks=4)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        row = _plot_row(tracker)
        tracker.start_new_cycle()
        mock_fetch.reset_mock()
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie(plot="Nederlandse plot")],
        )
        tracker.close()

        assert _written(mock_update, "plot") == "Nederlandse plot"
        assert (row["from_fallback"], row["fallback_checks"]) == (0, 0)
        assert row["written_value"] == fingerprint("Nederlandse plot")
        assert row["fetch_count"] == 2
        # Normal maturity from here: old content is final.
        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_native_value_equal_to_fallback_value_clears_flag(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """The folder language now has the same text: nothing to write, but
        the value is no longer fallback-only, so the rechecks stop."""
        mock_fetch.side_effect = _plot_by_lang({"nl-NL": "Same plot"})
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "Same plot", checks=2)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie(plot="Same plot")],
        )
        row = _plot_row(tracker)
        tracker.close()

        assert not mock_update.called
        assert row["fetch_count"] == 2
        assert (row["from_fallback"], row["fallback_checks"]) == (0, 0)
        assert row["source"] == "tmdb"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_transient_recheck_records_nothing(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.breaker import CircuitBreaker
        from resources.lib.utils import TransientProviderError

        mock_fetch.side_effect = TransientProviderError("boom")
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot", checks=3)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
            breaker=CircuitBreaker(threshold=5),
        )
        row = _plot_row(tracker)
        tracker.close()

        assert mock_fetch.called
        assert row["fetch_count"] == 1
        assert (row["from_fallback"], row["fallback_checks"]) == (1, 3)
        assert row["next_retry"] == "2020-01-01"

    @patch("resources.lib.data.kodi.update_item", return_value=False)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_failed_write_of_fallback_value_records_nothing(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"en-US": "English plot"})
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie()],
        )
        row = _plot_row(tracker)
        tracker.close()

        assert _written(mock_update, "plot") == "English plot"
        assert row is None

    @patch("resources.lib.data.kodi.update_item", return_value=False)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_failed_write_of_native_value_keeps_fallback_flag(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"nl-NL": "Nederlandse plot"})
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot", checks=3)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        row = _plot_row(tracker)
        tracker.close()

        assert row["fetch_count"] == 1
        assert (row["from_fallback"], row["fallback_checks"]) == (1, 3)

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_update_now_keeps_recheck_count_and_provenance(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.protect import fingerprint
        from resources.lib.engine.scan import settings_fingerprint

        mock_fetch.side_effect = _plot_by_lang({"en-US": "English plot"})
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot", checks=7)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")], reset=True,
        )
        row = _plot_row(tracker)
        tracker.close()

        assert not mock_update.called
        assert (row["fetch_count"], row["next_retry"]) == (1, "2020-01-01")
        assert (row["from_fallback"], row["fallback_checks"]) == (1, 7)
        assert row["written_value"] == fingerprint("English plot")
        assert row["settings_fp"] == settings_fingerprint(
            "plot", _make_settings(), "nl-NL", "movie", "en-US",
        )

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_update_now_fallback_write_is_flagged(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"en-US": "English plot"})
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie()], reset=True,
        )
        row = _plot_row(tracker)
        tracker.close()

        assert _written(mock_update, "plot") == "English plot"
        assert (row["from_fallback"], row["source"]) == (1, "tmdb")


def _two_folder_config(lang_a, lang_b):
    # type: (str, str) -> Dict[str, Any]
    return {
        "sources": [
            {"path": _MOVIES + "a/", "language": lang_a, "enabled": True},
            {"path": _MOVIES + "b/", "language": lang_b, "enabled": True},
        ],
        "default_language": "en-US",
    }


def _settled(item):
    """The movie holding the details _tmdb_movie_response gives, so a
    details field has nothing to write and no fill to lose."""
    item.update(studio=["WB"], country=["US"], runtime=7200)
    return item


def _movie_in(folder, movie_id, tmdb_id):
    item = _settled(_old_movie(plot="Plot", tmdb_id=tmdb_id, movie_id=movie_id))
    item["file"] = _MOVIES + folder + "/film.mkv"
    item["genre"] = ["Drama"]
    item["uniqueid"] = {"tmdb": tmdb_id}
    return item


class TestSettingsFingerprint:
    def test_inputs_per_field(self):
        from resources.lib.engine.scan import settings_fingerprint as sfp

        base = {"rating_source": 0, "text_source_order": 0, "fallback_order": 0}

        def changed(field, media, key, value):
            if key == "fallback_language":
                return (sfp(field, base, "nl-NL", media, "en-US")
                        != sfp(field, base, "nl-NL", media, value))
            other = dict(base)
            other[key] = value
            return sfp(field, base, "nl-NL", media) != sfp(field, other, "nl-NL", media)

        assert changed("rating", "movie", "rating_source", 1)
        assert not changed("rating", "movie", "text_source_order", 1)
        assert not changed("votes", "episode", "fallback_language", "de-DE")
        assert sfp("rating", base, "nl-NL", "movie") == sfp("rating", base, "de-DE", "movie")
        for media in ("tvshow", "episode"):
            assert changed("plot", media, "text_source_order", 1)
            assert changed("plot", media, "fallback_order", 1)
            assert changed("title", media, "fallback_language", "de-DE")
            assert sfp("plot", base, "nl-NL", media) != sfp("plot", base, "de-DE", media)
        assert not changed("plot", "movie", "text_source_order", 1)
        assert not changed("plot", "movie", "fallback_order", 1)
        assert changed("plot", "movie", "fallback_language", "de-DE")
        assert sfp("plot", base, "nl-NL", "movie") != sfp("plot", base, "de-DE", "movie")
        # Single-step TMDB fields depend only on the folder language.
        assert not changed("genre", "episode", "text_source_order", 1)
        assert not changed("genre", "episode", "fallback_language", "de-DE")
        assert sfp("genre", base, "nl-NL", "movie") != sfp("genre", base, "de-DE", "movie")

    def test_missing_settings_use_scan_defaults(self):
        from resources.lib.engine.scan import settings_fingerprint as sfp

        explicit = {"rating_source": 4, "text_source_order": 2, "fallback_order": 0}
        for field in ("rating", "plot", "genre"):
            assert sfp(field, {}, "nl-NL", "episode") == sfp(field, explicit, "nl-NL", "episode")

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_unchanged_settings_do_not_refetch(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="Plot")
        tracker = _make_tracker(tmp_path)
        fields = frozenset({"plot", "rating"}) | _DETAILS
        run_scan(MOVIE, tracker, _libs(fields, _nl_movie_source_config()), "k",
                 _make_settings(), items=[_settled(_old_movie(plot="Plot"))])
        assert mock_fetch.called
        tracker.start_new_cycle()
        mock_fetch.reset_mock()
        run_scan(MOVIE, tracker, _libs(fields, _nl_movie_source_config()), "k",
                 _make_settings(), items=[_settled(_old_movie(plot="Plot"))])
        tracker.close()

        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_rating_source_change_refetches_ratings_only(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.scan import settings_fingerprint

        mock_fetch.return_value = _tmdb_movie_response(plot="Plot")
        tracker = _make_tracker(tmp_path)
        fields = frozenset({"plot", "rating"}) | _DETAILS
        run_scan(MOVIE, tracker, _libs(fields, _nl_movie_source_config()), "k",
                 _make_settings(), items=[_settled(_old_movie(plot="Plot"))])
        before = _fs(tracker, MOVIE, _old_movie())
        tracker.start_new_cycle()
        mock_fetch.reset_mock()
        settings = _make_settings()
        settings["rating_source"] = 2  # TMDB only
        run_scan(MOVIE, tracker, _libs(fields, _nl_movie_source_config(), settings), "k",
                 settings, items=[_settled(_old_movie(plot="Plot"))])
        after = _fs(tracker, MOVIE, _old_movie())
        tracker.start_new_cycle()
        mock_fetch.reset_mock()
        run_scan(MOVIE, tracker, _libs(fields, _nl_movie_source_config(), settings), "k",
                 settings, items=[_settled(_old_movie(plot="Plot"))])
        tracker.close()

        assert after["rating"]["settings_fp"] == settings_fingerprint(
            "rating", settings, "nl-NL", "movie",
        )
        assert after["rating"]["settings_fp"] != before["rating"]["settings_fp"]
        assert after["rating"]["fetched_at"] == date.today().isoformat()
        assert after["rating"]["fetch_count"] == 1  # re-baselined
        for f in ("plot", "genre"):
            assert after[f] == before[f]
        # Once re-checked, the new settings are the baseline.
        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_folder_language_change_refetches_text_in_folder_only(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="Plot", genres=["Drama"])
        tracker = _make_tracker(tmp_path)
        fields = frozenset({"plot", "rating"}) | _DETAILS
        movie_a = _movie_in("a", 1, "111")
        movie_b = _movie_in("b", 2, "222")
        run_scan(MOVIE, tracker, _libs(fields, _two_folder_config("nl-NL", "en-US")), "k",
                 _make_settings(), items=[movie_a, movie_b])
        before_b = _fs(tracker, MOVIE, movie_b)
        rating_a = _fs(tracker, MOVIE, movie_a)["rating"]
        tracker.start_new_cycle()
        mock_fetch.reset_mock()
        run_scan(MOVIE, tracker, _libs(fields, _two_folder_config("de-DE", "en-US")), "k",
                 _make_settings(), items=[movie_a, movie_b])
        after_a = _fs(tracker, MOVIE, movie_a)
        after_b = _fs(tracker, MOVIE, movie_b)
        tracker.close()

        assert [(c.args[0], c.args[2]) for c in mock_fetch.call_args_list] == [
            ("111", "de-DE"),
        ]
        assert after_a["plot"]["fetch_count"] == 1
        assert after_a["genre"]["settings_fp"] != rating_a["settings_fp"]
        assert after_a["rating"] == rating_a
        assert after_b == before_b

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_text_order_change_refetches_show_text_not_movies(
        self, mock_show, mock_movie, mock_update, tmp_path, kodi_stubs
    ):
        mock_show.return_value = _tmdb_tvshow_response(plot="Plot", genres=["Drama"])
        mock_movie.return_value = _tmdb_movie_response(plot="Plot")
        show = _make_tvshow_item()
        show.update(plot="Plot", genre=["Drama"], premiered="2000-01-01")
        movie = _settled(_old_movie(plot="Plot"))
        fields = frozenset({"plot"}) | _DETAILS
        tracker = _make_tracker(tmp_path)

        def scan_both(settings):
            run_scan(TVSHOW, tracker, _libs(fields, settings=settings), "k",
                     settings, items=[show])
            run_scan(MOVIE, tracker, _libs(fields, settings=settings), "k",
                     settings, items=[movie])

        scan_both(_make_settings())
        genre_before = _fs(tracker, TVSHOW, show)["genre"]
        tracker.start_new_cycle()
        mock_show.reset_mock()
        mock_movie.reset_mock()
        settings = _make_settings()
        settings["text_source_order"] = 1
        scan_both(settings)
        after = _fs(tracker, TVSHOW, show)
        tracker.close()

        assert mock_show.called
        assert not mock_movie.called
        assert after["plot"]["fetch_count"] == 1
        assert after["plot"]["fetched_at"] == date.today().isoformat()
        assert after["genre"] == genre_before

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_settings_change_transient_keeps_old_fingerprint(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        fields = frozenset({"rating"})
        run_scan(MOVIE, tracker, _libs(fields), "k",
                 _make_settings(), items=[_old_movie()])
        before = _fs(tracker, MOVIE, _old_movie())["rating"]
        tracker.start_new_cycle()
        settings = _make_settings()
        settings["rating_source"] = 3  # IMDb only, store not loaded: transient
        settings["imdb_ready"] = False
        run_scan(MOVIE, tracker, _libs(fields, settings=settings), "k",
                 settings, items=[_old_movie()])
        held = _fs(tracker, MOVIE, _old_movie())["rating"]
        tracker.start_new_cycle()
        settings["imdb_ready"] = True
        run_scan(MOVIE, tracker, _libs(fields, settings=settings), "k",
                 settings, items=[_old_movie()])
        after = _fs(tracker, MOVIE, _old_movie())["rating"]
        tracker.close()

        assert held.pop("last_reason") == "unchecked"
        before.pop("last_reason")
        assert held == before
        assert after["settings_fp"] != before["settings_fp"]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_row_without_fingerprint_is_rechecked_once(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="Plot")
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.record_field_fetch("movie", _MOVIE_IDENTITY, "plot", next_retry=None)
        tracker.commit()
        run_scan(MOVIE, tracker, _libs(frozenset({"plot"})), "k",
                 _make_settings(), items=[_old_movie(plot="Plot")])
        first = mock_fetch.called
        row = _plot_row(tracker)
        tracker.start_new_cycle()
        mock_fetch.reset_mock()
        run_scan(MOVIE, tracker, _libs(frozenset({"plot"})), "k",
                 _make_settings(), items=[_old_movie(plot="Plot")])
        tracker.close()

        assert first
        assert row["settings_fp"] is not None
        assert not mock_fetch.called

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_settings_change_restarts_young_field_schedule(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """Re-baselined like Update now: the refetch schedule starts over
        instead of continuing at the settle date."""
        mock_fetch.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        for _ in range(3):
            tracker.record_field_fetch(
                "movie", _MOVIE_IDENTITY, "rating", next_retry="2099-01-01",
                settings_fp=_fp("rating"),
            )
        tracker.commit()
        settings = _make_settings()
        settings["rating_source"] = 2
        run_scan(MOVIE, tracker, _libs(frozenset({"rating"}), settings=settings), "k",
                 settings, items=[_young_movie()])
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "rating")
        tracker.close()

        assert row["fetch_count"] == 1
        # First schedule step (7 days plus jitter), not the settle date.
        assert row["next_retry"] in (_today_plus(7), _today_plus(8))


class TestExtractIds:
    """Kodi uniqueid values that cannot be an id are dropped, so they are
    never stored in the tracker or sent to a provider."""

    def test_valid_ids_kept(self):
        item = {"uniqueid": {
            "tmdb": "123", "imdb": "tt0012345", "tvdb": "80767", "unknown": "42",
        }}
        assert extract_ids(item) == ("123", "tt0012345", "80767", "42")

    @pytest.mark.parametrize("bogus", [
        "", "None", "0", "none", "abc", "12a", " ", "-1", "00",
        # Non-ASCII digits: str.isdigit accepts them, int() raises on "²"
        # and reads "١٢" as 12; neither is an id.
        "²", "١٢", "①",
        # Far longer than any provider id; int() on it raises ValueError
        # on Python 3.11+ (integer string conversion limit).
        "9" * 5000,
    ])
    def test_bogus_numeric_ids_dropped(self, bogus):
        item = {"uniqueid": {"tmdb": bogus, "tvdb": bogus, "unknown": bogus}}
        assert extract_ids(item) == (None, None, None, None)

    @pytest.mark.parametrize("bogus", ["", "None", "0", "12345", "nm0000001", "tt", "ttabc", "tt١٢"])
    def test_bogus_imdb_ids_dropped(self, bogus):
        assert extract_ids({"uniqueid": {"imdb": bogus}})[1] is None

    def test_alternate_keys_and_surrounding_space(self):
        item = {"uniqueid": {"themoviedb": " 77 ", "thetvdb": "88"}}
        assert extract_ids(item) == ("77", None, "88", None)

    def test_bogus_primary_key_falls_back_to_alternate(self):
        item = {"uniqueid": {"tmdb": "None", "themoviedb": "77"}}
        assert extract_ids(item)[0] == "77"

    def test_integer_ids_accepted(self):
        assert extract_ids({"uniqueid": {"tmdb": 77}})[0] == "77"

    def test_no_uniqueid(self):
        assert extract_ids({}) == (None, None, None, None)
        assert extract_ids({"uniqueid": None}) == (None, None, None, None)

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_show_with_only_none_strings_is_skipped(
        self, mock_fetch, mock_get_all, tmp_path, kodi_stubs,
    ):
        show = {
            "tvshowid": 7, "title": "De 12 van Schouwendam", "premiered": "2019-01-01",
            "plot": "", "rating": 0, "votes": "0", "file": "smb://s/shows/x/",
            "uniqueid": {"imdb": "None", "tvdb": "None", "tvmaze": "1234"},
        }
        mock_get_all.return_value = [show]
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
        )
        assert stats["skipped"] == 1
        assert "tvdb" not in tracker.get_show_ids_by_kodi_id().get(7, {})
        assert not mock_fetch.called
        tracker.close()


class TestUnmappedLanguage:
    """A folder language TVDB has no id for is logged once per code per scan."""

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    @patch("resources.lib.providers.tmdb.fetch_season", return_value=[])
    def test_logged_once_per_code_per_scan(
        self, mock_season, mock_tvdb_eps, mock_update, tmp_path, kodi_stubs,
    ):
        first = _make_episode_item(title="")
        first["uniqueid"] = {"tmdb": "1", "tvdb": "888"}
        second = _make_episode_item(title="", episode=2)
        second["episodeid"] = 101
        second["uniqueid"] = {"tmdb": "2", "tvdb": "889"}
        config = {
            "sources": [{"path": _SHOWS, "language": "dutch", "enabled": True}],
            "default_language": "en-US",
            "fallback_language": "dutch",
        }
        settings = _make_settings()
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        with _scan_log() as mock_log:
            for _ in range(2):
                tracker.start_new_cycle()
                set_kodi_shows({10: "55555"})
                run_scan(
                    EPISODE, tracker, _libs(frozenset({"title"}), config, settings),
                    "k", settings, items=[first, second],
                    reset=True,
                )
        tracker.close()

        def warnings():
            return [
                c for c in mock_log.warning.call_args_list
                if c.kwargs.get("event") == "scan.language_unmapped"
            ]

        mock_tvdb_eps.assert_not_called()
        logged = warnings()
        assert len(logged) == 2  # once in each scan
        assert all(c.kwargs["language"] == "dutch" for c in logged)


def _complete_kwargs(mock_log):
    calls = [
        c for c in mock_log.info.call_args_list
        if c.kwargs.get("event") == "scan.complete"
    ]
    assert len(calls) == 1
    return calls[0].kwargs


class TestPerItemOutcomeCounts:
    """Per-item id outcomes log at DEBUG and are counted in scan.complete."""

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series_episodes")
    def test_unknown_ids_accepted_counted(
        self, mock_eps, mock_update, tmp_path, kodi_stubs
    ):
        items = [
            _episode(100, {"unknown": "340249"}, episode=1),
            _episode(101, {"unknown": "340250"}, episode=2),
        ]
        mock_eps.return_value = {
            "340249": {"title": "A", "plot": ""}, "340250": {"title": "B", "plot": ""},
        }
        tracker = _make_tracker(tmp_path)
        _register_checked_show(tracker)

        with _scan_log() as mock_log:
            set_kodi_shows({10: ""})
            run_scan(
                EPISODE, tracker, _libs(frozenset({"title"}), _nl_source_config()),
                "k", _make_settings(), items=items,
            )
        tracker.close()

        assert _complete_kwargs(mock_log)["unknown_ids_accepted"] == 2
        assert not [
            c for c in mock_log.info.call_args_list
            if c.kwargs.get("event") == "scan.unknown_id_accepted"
        ]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    @patch("resources.lib.providers.tmdb.find_episode_by_tvdb")
    def test_episodes_found_by_tvdb_counted(
        self, mock_find, mock_season, mock_update, tmp_path, kodi_stubs
    ):
        mock_find.return_value = {
            "tmdb_id": "99999", "show_tmdb_id": "55555", "season": 1, "episode": 1,
        }
        mock_season.return_value = [_tmdb_episode_data()]
        tracker = _make_tracker(tmp_path)
        _register_show(tracker)

        with _scan_log() as mock_log:
            set_kodi_shows({10: "55555"})
            run_scan(
                EPISODE, tracker, _libs(frozenset({"title"})),
                "k", _make_settings(), items=[_episode(100, {"tvdb": "888"})],
            )
        tracker.close()

        assert _complete_kwargs(mock_log)["episodes_found_by_tvdb"] == 1


class TestTvdbAuthStats:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_auth_failure_from_an_earlier_pass_is_reported(
        self, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        """The flag reflects the cycle's breaker, so a pass that never called
        TVDB itself still reports a rejection an earlier pass hit."""
        from resources.lib.engine.breaker import CircuitBreaker

        breaker = CircuitBreaker()
        breaker.disable("tvdb", auth=True)
        mock_tmdb.return_value = _tmdb_tvshow_response()
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            TVSHOW, tracker, _libs(_DETAILS),
            "k", _make_settings(), items=[_make_tvshow_item()], breaker=breaker,
        )
        tracker.close()
        assert stats["tvdb_auth_failed"] is True

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_tripped_tvdb_is_not_an_auth_failure(
        self, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        breaker = _tripped_breaker("tvdb")
        mock_tmdb.return_value = _tmdb_tvshow_response()
        tracker = _make_tracker(tmp_path)
        stats = run_scan(
            TVSHOW, tracker, _libs(_DETAILS),
            "k", _make_settings(), items=[_make_tvshow_item()], breaker=breaker,
        )
        tracker.close()
        assert stats["tvdb_auth_failed"] is False


class TestFallbackSettingChange:
    """A changed fallback setting reopens a value metamender filled from the
    old fallback, so the new setting can replace it; nothing else."""

    @staticmethod
    def _german_config():
        config = _nl_movie_source_config()
        config["fallback_language"] = "de-DE"
        return config

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_new_fallback_language_replaces_old_fallback_value(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang(
            {"en-US": "English plot", "de-DE": "Deutsche Handlung"},
        )
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), self._german_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        row = _plot_row(tracker)
        tracker.close()

        assert _written(mock_update, "plot") == "Deutsche Handlung"
        assert row["from_fallback"] == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_edited_fallback_value_is_not_reopened(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang(
            {"en-US": "English plot", "de-DE": "Deutsche Handlung"},
        )
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), self._german_config()),
            "k", _make_settings(), items=[_old_movie(plot="My own plot")],
        )
        tracker.close()

        assert _written(mock_update, "plot") is None
        assert [c.args[2] for c in mock_fetch.call_args_list] == ["nl-NL"]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_native_value_is_not_reopened(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.protect import fingerprint
        from resources.lib.engine.scan import settings_fingerprint

        mock_fetch.side_effect = _plot_by_lang({"de-DE": "Deutsche Handlung"})
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "plot", next_retry="2020-01-01", source="tmdb",
            written_value=fingerprint("Nederlandse plot"), from_fallback=False,
            settings_fp=settings_fingerprint("plot", _make_settings(), "nl-NL", "movie", "en-US"),
        )
        tracker.commit()
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), self._german_config()),
            "k", _make_settings(), items=[_old_movie(plot="Nederlandse plot")],
        )
        tracker.close()

        assert _written(mock_update, "plot") is None
        assert [c.args[2] for c in mock_fetch.call_args_list] == ["nl-NL"]

    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_nfo_item_fallback_value_written_by_metamender_is_replaced(
        self, mock_fetch, mock_update, _mock_nfo, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"de-DE": "Deutsche Handlung"})
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), self._german_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        tracker.close()

        assert _written(mock_update, "plot") == "Deutsche Handlung"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_untrimmed_kodi_value_still_counts_as_written(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"de-DE": "Deutsche Handlung"})
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), self._german_config()),
            "k", _make_settings(), items=[_old_movie(plot=" English plot ")],
        )
        tracker.close()

        assert _written(mock_update, "plot") == "Deutsche Handlung"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_transient_fallback_step_keeps_value_and_old_settings(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        def fetch(tid, key, language):
            if language == "de-DE":
                raise TransientProviderError("http 503")
            return _tmdb_movie_response(plot="")

        mock_fetch.side_effect = fetch
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot")
        before = _plot_row(tracker)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), self._german_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        after = _plot_row(tracker)
        tracker.close()

        assert _written(mock_update, "plot") is None
        # Not an answer: the field stays reopened for the next scan.
        assert after["settings_fp"] == before["settings_fp"]
        assert after["fetch_count"] == before["fetch_count"]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_no_answer_under_new_setting_clears_old_fallback_value(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        # The value was only there because of the old fallback language.
        from resources.lib.engine.protect import fingerprint
        from resources.lib.engine.scan import settings_fingerprint

        mock_fetch.side_effect = _plot_by_lang({})
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), self._german_config()),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        row = _plot_row(tracker)
        tracker.close()

        assert _written(mock_update, "plot") == ""
        assert row["settings_fp"] == settings_fingerprint(
            "plot", _make_settings(), "nl-NL", "movie", "de-DE",
        )
        assert row["from_fallback"] == 0
        assert row["written_value"] == fingerprint("")

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_removed_fallback_clears_its_value(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"en-US": "English plot"})
        config = _nl_movie_source_config()
        del config["fallback_language"]
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), config),
            "k", _make_settings(), items=[_old_movie(plot="English plot")],
        )
        tracker.close()

        assert _written(mock_update, "plot") == ""
        assert [c.args[2] for c in mock_fetch.call_args_list] == ["nl-NL"]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_removed_fallback_keeps_an_edited_value(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"en-US": "English plot"})
        config = _nl_movie_source_config()
        del config["fallback_language"]
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), config),
            "k", _make_settings(), items=[_old_movie(plot="My own plot")],
        )
        tracker.close()

        assert _written(mock_update, "plot") is None

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_source_fallback_overrides_the_default(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"de-DE": "Deutsche Handlung",
                                               "en-US": "English plot"})
        config = _nl_movie_source_config()
        config["sources"][0]["fallback_language"] = "de-DE"
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), config),
            "k", _make_settings(), items=[_old_movie(plot="")],
        )
        tracker.close()

        assert _written(mock_update, "plot") == "Deutsche Handlung"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_no_fallback_by_default(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"en-US": "English plot"})
        config = _nl_movie_source_config()
        del config["fallback_language"]
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), config),
            "k", _make_settings(), items=[_old_movie(plot="")],
        )
        tracker.close()

        assert _written(mock_update, "plot") is None
        assert [c.args[2] for c in mock_fetch.call_args_list] == ["nl-NL"]


class TestFallbackRecheckCounting:
    """Only a monthly recheck (a sample that replaced a FINAL verdict) spends
    one of a fallback value's FALLBACK_RECHECKS; ordinary samples of young
    content on the refetch schedule do not."""

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_dense_schedule_does_not_spend_rechecks(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.side_effect = _plot_by_lang({"en-US": "English plot"})
        settings = _make_settings()
        settings["refetch_schedule"] = "1,1,1,1,1,1,1,1"
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot", checks=0, settings=settings)
        for _ in range(4):
            tracker._conn.execute("UPDATE field_status SET next_retry = '2020-01-01'")
            tracker.commit()
            tracker.start_new_cycle()
            run_scan(
                MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config(), settings),
                "k", settings, items=[_young_movie(plot="English plot")],
            )
        row = _plot_row(tracker)
        tracker.close()

        assert row["fetch_count"] == 5  # every scheduled sample was taken
        assert (row["from_fallback"], row["fallback_checks"]) == (1, 0)

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_young_fallback_write_keeps_count(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """A young item whose fallback value changes is rewritten from the
        fallback again; that is a schedule sample, not a recheck."""
        mock_fetch.side_effect = _plot_by_lang({"en-US": "New English plot"})
        tracker = _make_tracker(tmp_path)
        _seed_fallback_plot(tracker, "English plot", checks=2)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_young_movie(plot="")],
        )
        row = _plot_row(tracker)
        tracker.close()

        assert _written(mock_update, "plot") == "New English plot"
        assert (row["from_fallback"], row["fallback_checks"]) == (1, 2)


class TestSettingsChangeWrites:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_settings_change_recheck_writes_differing_answer(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        """Old content is final, but a changed folder language re-checks it,
        and an answer that differs from Kodi's value is written."""
        mock_fetch.side_effect = _plot_by_lang({
            "nl-NL": "Nederlandse plot", "de-DE": "Deutsche Handlung",
        })
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[_old_movie()],
        )
        tracker.start_new_cycle()
        mock_update.reset_mock()
        german = {
            "sources": [{"path": "smb://server/movies/", "language": "de-DE", "enabled": True}],
            "default_language": "en-US",
        }
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), german),
            "k", _make_settings(), items=[_old_movie(plot="Nederlandse plot")],
        )
        row = _plot_row(tracker)
        tracker.close()

        assert _written(mock_update, "plot") == "Deutsche Handlung"
        assert row["fetch_count"] == 1
        assert row["source"] == "tmdb"
        assert row["from_fallback"] == 0


def _buurman_show():
    # type: () -> Dict[str, Any]
    """Buurman en Buurman as the library holds it: an untyped TVDB id and a
    Kodi year (1976) TVDB does not share (1979)."""
    item = _nl_show()
    item["premiered"] = "1976-01-01"
    return item


def _kodi_episodes(unknown_ids):
    # type: (Any) -> Any
    return [
        _episode(200 + n, {"unknown": uid}, episode=n + 1)
        for n, uid in enumerate(unknown_ids)
    ]


def _tvdb_list(ids):
    # type: (Any) -> Dict[str, Dict[str, str]]
    return {i: {"title": "", "plot": ""} for i in ids}


_BUURMAN_SERIES = {
    "name": "Buurman en Buurman", "overview": "Twee buren klussen.",
    "names": _BUURMAN_NAMES, "year": 1979,
}


class TestShowIdConfirmedByEpisodes:
    """A show id whose names or year do not match the Kodi show is accepted
    when the show's own untyped episode ids are in that series' episode
    list."""

    def _scan(self, tmp_path, kodi_episodes, tvdb_episodes, item=None):
        tracker = _make_tracker(tmp_path)
        with patch("resources.lib.providers.tvdb.fetch_series",
                   return_value=_BUURMAN_SERIES), \
                patch("resources.lib.providers.tvdb.fetch_series_episodes",
                      **tvdb_episodes) as mock_eps, \
                patch("resources.lib.data.kodi.get_all_items",
                      **kodi_episodes) as mock_kodi, \
                patch("resources.lib.data.kodi.update_item", return_value=True), \
                _scan_log() as mock_log:
            stats = run_scan(
                TVSHOW, tracker, _libs(frozenset({"plot"}), _nl_source_config()),
                "k", _make_settings(), items=[item or _buurman_show()],
            )
        row = _row(tracker, TVSHOW, item or _buurman_show())
        fs_map = _fs(tracker, TVSHOW, item or _buurman_show())
        tracker.close()
        return stats, row, fs_map, mock_eps, mock_kodi, mock_log

    @staticmethod
    def _reasons(mock_log, event):
        return [
            c.kwargs.get("reason")
            for level in (mock_log.info, mock_log.debug)
            for c in level.call_args_list
            if c.kwargs.get("event") == event
        ]

    def test_accepted_when_episode_ids_confirm(self, tmp_path, kodi_stubs):
        stats, row, fs_map, mock_eps, mock_kodi, mock_log = self._scan(
            tmp_path,
            {"return_value": _kodi_episodes(["1", "2", "3"])},
            {"return_value": _tvdb_list(["1", "2", "3", "4"])},
        )

        assert row["tvdb_id"] == "80767"
        assert mock_kodi.call_args.kwargs == {"tvshowid": 10, "art": False}
        assert mock_kodi.call_args.args[0] is EPISODE
        assert mock_eps.call_args.args == ("80767", "nld")
        assert self._reasons(mock_log, "scan.unknown_id_accepted") == ["accepted_by_episodes"]
        assert fs_map["plot"]["source"] == "tvdb"

    def test_rejected_when_only_one_episode_confirms(self, tmp_path, kodi_stubs):
        _stats, row, _fs_map, _eps, _kodi, mock_log = self._scan(
            tmp_path,
            {"return_value": _kodi_episodes(["1"])},
            {"return_value": _tvdb_list(["1", "2"])},
        )

        assert row["tvdb_id"] is None
        assert self._reasons(mock_log, "scan.unknown_id_rejected") == ["year_mismatch"]

    def test_rejected_without_a_majority(self, tmp_path, kodi_stubs):
        _stats, row, _fs_map, _eps, _kodi, _log = self._scan(
            tmp_path,
            {"return_value": _kodi_episodes(["1", "2", "8", "9"])},
            {"return_value": _tvdb_list(["1", "2", "3"])},
        )

        assert row["tvdb_id"] is None

    def test_rejected_when_show_has_no_unknown_episode_ids(self, tmp_path, kodi_stubs):
        _stats, row, _fs_map, mock_eps, _kodi, mock_log = self._scan(
            tmp_path,
            {"return_value": [_episode(200, {"tvdb": "1"})]},
            {"return_value": _tvdb_list(["1"])},
        )

        assert row["tvdb_id"] is None
        assert row["ids_checked"] == date.today().isoformat()
        mock_eps.assert_not_called()
        assert self._reasons(mock_log, "scan.unknown_id_rejected") == ["year_mismatch"]

    def test_transient_episode_list_is_not_a_rejection(self, tmp_path, kodi_stubs):
        from resources.lib.utils import TransientProviderError

        _stats, row, fs_map, _eps, _kodi, mock_log = self._scan(
            tmp_path,
            {"return_value": _kodi_episodes(["1", "2"])},
            {"side_effect": TransientProviderError("503")},
        )

        assert row["tvdb_id"] is None
        assert row["ids_checked"] is None  # retried next scan
        assert _count(fs_map, "plot") == 0
        assert self._reasons(mock_log, "scan.unknown_id_rejected") == []

    def test_kodi_query_failure_is_transient(self, tmp_path, kodi_stubs):
        from resources.lib.utils import KodiQueryError

        _stats, row, _fs_map, mock_eps, _kodi, mock_log = self._scan(
            tmp_path,
            {"side_effect": KodiQueryError("rpc")},
            {"return_value": _tvdb_list(["1", "2"])},
        )

        assert row["tvdb_id"] is None
        assert row["ids_checked"] is None
        mock_eps.assert_not_called()
        assert self._reasons(mock_log, "scan.unknown_id_rejected") == []

    def test_name_mismatch_confirmed_by_episodes(self, tmp_path, kodi_stubs):
        # TheTVDB names the show "Buurman en Buurman"; Kodi has a title none
        # of its names match. The show's own episode ids settle it.
        item = _nl_show(title="Buurman & Buurman de klusjesmannen")
        _stats, row, _fs_map, mock_eps, mock_kodi, mock_log = self._scan(
            tmp_path,
            {"return_value": _kodi_episodes(["1", "2", "3"])},
            {"return_value": _tvdb_list(["1", "2", "3"])},
            item=item,
        )

        assert row["tvdb_id"] == "80767"
        assert mock_kodi.call_args.kwargs == {"tvshowid": 10, "art": False}
        assert self._reasons(mock_log, "scan.unknown_id_accepted") == ["accepted_by_episodes"]

    def test_name_mismatch_rejected_without_episode_evidence(self, tmp_path, kodi_stubs):
        item = _nl_show(title="Alfred Jodocus Kwak")
        item["premiered"] = "1976-01-01"
        _stats, row, _fs_map, _eps, _kodi, mock_log = self._scan(
            tmp_path,
            {"return_value": _kodi_episodes(["1"])},
            {"return_value": _tvdb_list(["1", "2", "3"])},
            item=item,
        )

        assert row["tvdb_id"] is None
        assert self._reasons(mock_log, "scan.unknown_id_rejected") == ["name_mismatch"]

    def test_matching_year_needs_no_episode_fetch(self, tmp_path, kodi_stubs):
        item = _nl_show()
        item["premiered"] = "1979-03-01"
        _stats, row, _fs_map, _eps, mock_kodi, _log = self._scan(
            tmp_path, {"return_value": []}, {"return_value": None}, item=item,
        )

        assert row["tvdb_id"] == "80767"
        mock_kodi.assert_not_called()


class TestIdentitySurvivesIdWriteBack:
    """A show keyed on "title (year)" gets an IMDb id written back to Kodi;
    the next scan computes imdb:<id> and must keep the same tracker row, or
    its clocks restart and its provenance is orphaned."""

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow_external_ids", return_value={})
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    @patch("resources.lib.providers.tmdb.resolve_id", return_value="99999")
    def test_second_scan_keeps_the_tracker_row(
        self, mock_resolve, mock_tmdb, mock_ids, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_tvshow_item(title="De Snorkels")
        item["uniqueid"] = {"tvdb": "777"}
        item["premiered"] = "1984-09-15"
        mock_tmdb.return_value = _tmdb_tvshow_response(imdb_id="tt0086798")
        tracker = _make_tracker(tmp_path)
        fields = frozenset({"plot"})
        assert compute_identity(item, TVSHOW) == "De Snorkels (1984)"

        run_scan(TVSHOW, tracker, _libs(fields), "k",
                 _make_settings(), items=[item])
        written = [c.kwargs["uniqueid"] for c in mock_update.call_args_list
                   if "uniqueid" in c.kwargs]
        assert written == [{"tvdb": "777", "imdb": "tt0086798"}]

        item["uniqueid"] = dict(written[0])
        item["plot"] = "Great show"  # what Kodi now holds
        tracker.begin_cycle(resume_interrupted=False)
        run_scan(TVSHOW, tracker, _libs(fields), "k",
                 _make_settings(), items=[item])

        rows = tracker._conn.execute(
            "SELECT identity FROM items WHERE media_type = 'tvshow'"
        ).fetchall()
        fs = tracker.get_field_status("tvshow", "imdb:tt0086798", "plot")
        tracker.close()
        assert [r[0] for r in rows] == ["imdb:tt0086798"]
        assert fs is not None and fs["fetch_count"] == 1

class TestNewOnlyScan:
    """The library-event scan processes the items the tracker has not seen
    under their current Kodi id. Kodi's dateadded is the file's date, so a
    file older than the last scan is still new to the library."""

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.get_item_by_id")
    @patch("resources.lib.data.kodi.get_all_items")
    def test_only_unknown_kodi_ids_are_processed(
        self, mock_all, mock_by_id, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        known = _make_movie_item(movie_id=1, tmdb_id="11")
        new = _make_movie_item(movie_id=2, tmdb_id="22")
        new["dateadded"] = "2001-01-01 00:00:00"
        mock_all.return_value = [{"movieid": 1}, {"movieid": 2}, {"movieid": 3}]
        mock_by_id.side_effect = lambda mt, i, art=True: {2: new}.get(i)
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", compute_identity(known, MOVIE), kodi_id=1)
        tracker.commit()

        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})), "k",
            _make_settings(), new_only=True,
        )
        tracker.close()

        assert mock_all.call_args.kwargs == {"ids_only": True}
        assert sorted(c.args[1] for c in mock_by_id.call_args_list) == [2, 3]
        assert stats["processed"] == 1
        assert [c.args[0] for c in mock_tmdb.call_args_list] == ["22"]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    @patch("resources.lib.engine.scan.get_item_by_id")
    @patch("resources.lib.data.kodi.get_all_items")
    def test_targeted_scan_processes_a_row_marked_processed(
        self, mock_all, mock_by_id, mock_lookup, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        """A movie removed and added again gets a new Kodi id; its row may
        already be processed in the open full cycle, and the library event
        scan still processes it (and marks it, so the full cycle does not
        redo it)."""
        readded = _make_movie_item(movie_id=7, tmdb_id="22")
        identity = compute_identity(readded, MOVIE)
        mock_all.return_value = [{"movieid": 7}]
        mock_by_id.side_effect = lambda mt, i, art=True: {7: readded}.get(i)
        # Kodi no longer has id 3, the one the row records: a re-add.
        mock_lookup.side_effect = _kodi_answers({7: readded})
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", identity, kodi_id=3)
        tracker.mark_cycle_processed("movie", identity)
        tracker.commit()

        stats = run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})), "k",
            _make_settings(), new_only=True,
        )
        row = tracker.get_item("movie", identity)
        tracker.close()

        assert stats["processed"] == 1
        assert [c.args[0] for c in mock_tmdb.call_args_list] == ["22"]
        assert row is not None and row["cycle_processed"]


def _kodi_answers(items):
    """A lookup_item stand-in: Kodi has the items given by id, and no other."""
    from resources.lib.data.kodi import ITEM_FOUND, ITEM_GONE

    def answer(media_type, kodi_id, art=False):
        if kodi_id in items:
            return ITEM_FOUND, dict(items[kodi_id])
        return ITEM_GONE, None
    return answer


def _kids_excluded(toggles=("plots",)):
    """An included library for every server path but kids/, which is a
    library of its own that is not included."""
    from resources.lib.data.libraries import Library, LibraryConfig
    main = Library(path="smb://server/", label="Main", included=True, language="en-US",
                   fallback_language="", toggles=frozenset(toggles))
    kids = Library(path="smb://server/kids/", label="Kids", included=False,
                   language="en-US", fallback_language="", toggles=frozenset(toggles))
    return LibraryConfig([main, kids])


class TestExcludedBeforeLookup:
    """An item in an excluded library costs no Kodi lookup: a library-event
    scan drops it from the listing before the details call, and the item
    loop skips it before it resolves the item's identity."""

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.get_item_by_id")
    @patch("resources.lib.data.kodi.get_all_items")
    def test_new_items_makes_no_details_call_for_excluded_items(
        self, mock_all, mock_by_id, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        new = _make_movie_item(movie_id=1, tmdb_id="11")
        new["file"] = "smb://server/movies/new.mkv"
        mock_all.return_value = [
            {"movieid": 1, "file": new["file"]},
            {"movieid": 2, "file": "smb://server/kids/a.mkv"},
            {"movieid": 3, "file": "smb://server/kids/b.mkv"},
        ]
        mock_by_id.side_effect = lambda mt, i, art=True: {1: new}.get(i)
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)

        stats = run_scan(MOVIE, tracker, _kids_excluded(), "k",
                         _make_settings(), new_only=True)
        tracker.close()

        assert [c.args[1] for c in mock_by_id.call_args_list] == [1]
        assert stats["excluded"] == 2 and stats["processed"] == 1

    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.get_item_by_id")
    @patch("resources.lib.data.kodi.get_all_items")
    def test_new_items_keeps_items_in_no_library_on_todays_path(
        self, mock_all, mock_by_id, mock_tmdb, tmp_path, kodi_stubs
    ):
        stray = _make_movie_item(movie_id=4, tmdb_id="44")
        stray["file"] = "nfs://elsewhere/stray.mkv"
        bare = _make_movie_item(movie_id=5, tmdb_id="55")
        bare["file"] = ""
        mock_all.return_value = [{"movieid": 4, "file": stray["file"]}, {"movieid": 5}]
        mock_by_id.side_effect = lambda mt, i, art=True: {4: stray, 5: bare}.get(i)
        tracker = _make_tracker(tmp_path)

        stats = run_scan(MOVIE, tracker, _kids_excluded(), "k",
                         _make_settings(), new_only=True)
        tracker.close()

        assert sorted(c.args[1] for c in mock_by_id.call_args_list) == [4, 5]
        assert stats["unmatched"] == 2 and stats["excluded"] == 0
        assert not mock_tmdb.called

    @patch("resources.lib.engine.scan.lookup_item")
    def test_excluded_item_never_resolves_identity(self, mock_by_id, tmp_path, kodi_stubs):
        """An episode in an excluded library whose identity an episode of an
        included library holds is not checked against that holder."""
        episode = _make_episode_item(showtitle="DuckTales")
        episode["file"] = "smb://server/kids/ducktales/S01E01.mkv"
        set_kodi_shows({10: "55555"})
        identity = _ep_key(episode)
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("episode", identity, kodi_id=999)
        tracker.commit()
        holder = _make_episode_item(showtitle="DuckTales")
        holder.update(episodeid=999, file="smb://server/shows/ducktales/S01E01.mkv")
        mock_by_id.side_effect = _kodi_answers({999: holder})

        with patch("resources.lib.engine.scan.log") as log:
            stats = run_scan(EPISODE, tracker, _kids_excluded(), "k",
                             _make_settings(), items=[episode])
        tracker.close()

        assert not mock_by_id.called
        events = [c.kwargs.get("event") for c in log.debug.call_args_list]
        assert "scan.duplicate_identity" not in events
        assert stats["excluded"] == 1

    @pytest.mark.parametrize("has_file_row", [True, False])
    @patch("resources.lib.engine.scan.lookup_item")
    def test_excluded_item_last_seen_kept(
        self, mock_by_id, has_file_row, tmp_path, kodi_stubs
    ):
        episode = _make_episode_item(showtitle="DuckTales")
        episode["file"] = "smb://server/kids/ducktales/S01E01.mkv"
        set_kodi_shows({10: "55555"})
        identity = _ep_key(episode)
        own = "{}|{}".format(identity, episode["file"])
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("episode", identity, kodi_id=999 if has_file_row else 100)
        tracker.update_last_seen("episode", identity, "2020-01-01")
        if has_file_row:
            tracker.upsert_item("episode", own, kodi_id=100)
            tracker.update_last_seen("episode", own, "2020-01-01")
        tracker.commit()

        run_scan(EPISODE, tracker, _kids_excluded(), "k",
                 _make_settings(), items=[episode])
        plain = tracker.get_item("episode", identity)
        by_file = tracker.get_item("episode", own)
        tracker.close()

        today = date.today().isoformat()
        assert not mock_by_id.called
        if has_file_row:
            assert by_file["last_seen"] == today
            assert plain["last_seen"] == "2020-01-01"
        else:
            assert by_file is None
            assert plain["last_seen"] == today


class TestDuplicateIdentities:
    """Two Kodi items that compute the same identity (two files of one movie,
    each with tmdb 170) need their own tracker rows: with one shared row the
    second is skipped as already processed in this cycle."""

    @staticmethod
    def _pair():
        a = _make_movie_item(title="A Monster in Paris", tmdb_id="170", movie_id=5)
        a["file"] = "smb://server/movies/nl/monster.mkv"
        b = _make_movie_item(title="A Monster in Paris", tmdb_id="170", movie_id=9)
        b["file"] = "smb://server/movies/en/monster.mkv"
        return a, b

    def _scan(self, tracker, items, **kw):
        return run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})), "k",
            _make_settings(), items=items, **kw,
        )

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    def test_both_items_processed_and_stable(
        self, mock_by_id, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        a, b = self._pair()
        mock_by_id.side_effect = _kodi_answers({5: a, 9: b})
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)

        stats = self._scan(tracker, [a, b])
        assert stats["processed"] == 2
        assert sorted(c.args[0] for c in mock_update.call_args_list) == [5, 9]

        tracker.begin_cycle(resume_interrupted=False)
        self._scan(tracker, [b, a])
        rows = dict(tracker._conn.execute(
            "SELECT identity, kodi_id FROM items"
        ).fetchall())
        tracker.close()
        assert rows == {
            "tmdb:170": 5,
            "tmdb:170|smb://server/movies/en/monster.mkv": 9,
        }

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    def test_single_item_update_keeps_the_duplicate_row(
        self, mock_by_id, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        a, b = self._pair()
        mock_by_id.side_effect = _kodi_answers({5: a, 9: b})
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        self._scan(tracker, [a, b])

        self._scan(tracker, [b], reset=True)
        rows = dict(tracker._conn.execute(
            "SELECT identity, kodi_id FROM items"
        ).fetchall())
        tracker.close()
        assert rows["tmdb:170"] == 5
        assert rows["tmdb:170|smb://server/movies/en/monster.mkv"] == 9

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    def test_replaced_file_takes_over_the_row(
        self, mock_by_id, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        # The old file is gone (its Kodi id no longer exists): the new item
        # with the same identity keeps the row and its clocks.
        a, _b = self._pair()
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        mock_by_id.side_effect = _kodi_answers({5: a})
        self._scan(tracker, [a])

        upgraded = _make_movie_item(title="A Monster in Paris", tmdb_id="170", movie_id=12)
        mock_by_id.side_effect = _kodi_answers({12: upgraded})
        tracker.begin_cycle(resume_interrupted=False)
        self._scan(tracker, [upgraded])
        rows = dict(tracker._conn.execute(
            "SELECT identity, kodi_id FROM items"
        ).fetchall())
        tracker.close()
        assert rows == {"tmdb:170": 12}

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    def test_rebuilt_library_keeps_rows(
        self, mock_by_id, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        # After a library rebuild the old Kodi id belongs to another movie.
        a, _b = self._pair()
        other = _make_movie_item(title="Other", tmdb_id="999", movie_id=5)
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        mock_by_id.side_effect = _kodi_answers({5: a})
        self._scan(tracker, [a])

        a["movieid"] = 40
        mock_by_id.side_effect = _kodi_answers({5: other, 40: a})
        tracker.begin_cycle(resume_interrupted=False)
        self._scan(tracker, [other, a])
        rows = dict(tracker._conn.execute(
            "SELECT identity, kodi_id FROM items"
        ).fetchall())
        tracker.close()
        assert rows == {"tmdb:170": 40, "tmdb:999": 5}


class TestRecordedKodiId:
    """Which tracker row an item uses: the row's recorded Kodi id is checked
    against the item's for a plain row and a ``<identity>|<file>`` row alike.
    A second Kodi entry for one file is skipped, a Kodi re-add (the recorded
    id gone or naming another item) is reported, and a failed query changes
    nothing."""

    _FILE = "smb://server/movies/coco.mkv"

    def _movie(self, movie_id, file_path=None):
        item = _make_movie_item(title="Coco", tmdb_id="354912", movie_id=movie_id)
        item["file"] = file_path or self._FILE
        return item

    def _scan(self, tracker, items):
        return run_scan(MOVIE, tracker, _libs(frozenset({"plot"})), "k",
                        _make_settings(), items=items)

    @staticmethod
    def _rows(tracker):
        return dict(tracker._conn.execute(
            "SELECT identity, kodi_id FROM items").fetchall())

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    def test_duplicate_file_keeps_the_recorded_entry(
        self, mock_lookup, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        first, second = self._movie(5570), self._movie(5571)
        mock_lookup.side_effect = _kodi_answers({5570: first, 5571: second})
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=5570)
        tracker.commit()

        for order in ([first, second], [second, first]):
            with patch("resources.lib.engine.scan.log") as log:
                stats = self._scan(tracker, [dict(i) for i in order])
            assert stats["duplicate"] == 1 and stats["processed"] == 1
            assert self._rows(tracker) == {"tmdb:354912": 5570}
            dup = [c.kwargs for c in log.debug.call_args_list
                   if c.kwargs.get("event") == "scan.duplicate_file"]
            assert dup == [{"event": "scan.duplicate_file", "identity": "tmdb:354912",
                            "kodi_id": 5571, "kept_kodi_id": 5570}]
            assert _complete_kwargs(log)["duplicate"] == 1
            tracker.begin_cycle(resume_interrupted=False)
        tracker.close()
        assert 5571 not in [c.args[0] for c in mock_update.call_args_list]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    def test_duplicate_file_keeps_the_recorded_file_row(
        self, mock_lookup, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        """Both entries resolve to one ``<identity>|<file>`` row (another
        file holds the plain row): the row stops flipping between them."""
        holder = self._movie(40, "smb://server/movies/other/coco.mkv")
        first, second = self._movie(5570), self._movie(5571)
        own = "tmdb:354912|" + self._FILE
        mock_lookup.side_effect = _kodi_answers({40: holder, 5570: first, 5571: second})
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=40)
        tracker.upsert_item("movie", own, kodi_id=5571)
        tracker.commit()

        for _ in range(2):
            stats = self._scan(tracker, [dict(first), dict(second)])
            assert stats["duplicate"] == 1
            assert self._rows(tracker)[own] == 5571
            tracker.begin_cycle(resume_interrupted=False)
        tracker.close()

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    def test_update_now_on_the_second_entry_reports_a_duplicate(
        self, mock_lookup, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        """Update now passes the one entry, so the scan finds the duplicate
        through the row's recorded id and says so in its stats."""
        first, second = self._movie(5570), self._movie(5571)
        mock_lookup.side_effect = _kodi_answers({5570: first, 5571: second})
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=5570)
        tracker.commit()

        stats = run_scan(MOVIE, tracker, _libs(frozenset({"plot"})), "k",
                         _make_settings(), items=[dict(second)], reset=True)
        tracker.close()

        assert stats["duplicate"] == 1 and stats["updated"] == 0
        assert not mock_tmdb.called and not mock_update.called

    @pytest.mark.parametrize("reverse", [False, True])
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    def test_duplicate_file_lowest_id_takes_over_when_recorded_gone(
        self, mock_lookup, mock_tmdb, mock_update, reverse, tmp_path, kodi_stubs
    ):
        first, second = self._movie(5570), self._movie(5571)
        mock_lookup.side_effect = _kodi_answers({5570: first, 5571: second})
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=5569)
        tracker.commit()
        items = [second, first] if reverse else [first, second]

        for _ in range(2):
            stats = self._scan(tracker, [dict(i) for i in items])
            assert stats["duplicate"] == 1 and stats["processed"] == 1
            assert self._rows(tracker) == {"tmdb:354912": 5570}
            tracker.begin_cycle(resume_interrupted=False)
        tracker.close()

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    def test_holder_lookup_cached_within_one_scan(
        self, mock_lookup, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        holder = self._movie(40, "smb://server/movies/a/coco.mkv")
        copies = [self._movie(50 + n, "smb://server/movies/{}/coco.mkv".format(n))
                  for n in range(3)]
        mock_lookup.side_effect = _kodi_answers({40: holder})
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=40)
        tracker.commit()

        stats = self._scan(tracker, copies)
        tracker.close()

        assert stats["processed"] == 3
        assert [c.args[1] for c in mock_lookup.call_args_list] == [40]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.lookup_item")
    def test_failed_holder_lookup_skips_the_item_this_scan(
        self, mock_lookup, mock_tmdb, mock_update, tmp_path, kodi_stubs
    ):
        """Kodi did not answer about the recorded id: whether this is a
        re-add is unknown, so the item waits for the next scan untouched."""
        from resources.lib.data.kodi import ITEM_FAILED
        mock_lookup.return_value = (ITEM_FAILED, None)
        mock_tmdb.return_value = _tmdb_movie_response()
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=405)
        tracker.commit()

        with patch("resources.lib.engine.scan.log") as log:
            stats = self._scan(tracker, [self._movie(433)])
        rows = self._rows(tracker)
        tracker.close()

        assert rows == {"tmdb:354912": 405}
        assert (stats["processed"], stats["skipped"], stats["transient"]) == (0, 1, 1)
        mock_tmdb.assert_not_called()
        mock_update.assert_not_called()
        skips = [c.kwargs for c in log.debug.call_args_list
                 if c.kwargs.get("event") == "scan.skip"]
        assert [s["reason"] for s in skips] == ["holder_unchecked"]


class TestResolveIdentity:
    """_resolve_identity's answer for one item: the row, and whether Kodi
    re-added the item or listed a second entry for its file."""

    _FILE = "smb://server/movies/coco.mkv"

    def _movie(self, movie_id, file_path=None, tmdb_id="354912"):
        item = _make_movie_item(title="Coco", tmdb_id=tmdb_id, movie_id=movie_id)
        item["file"] = file_path or self._FILE
        return item

    @staticmethod
    def _resolve(tracker, item, answers=None, side_effect=None, cache=None):
        from resources.lib.engine.scan import _resolve_identity
        with patch("resources.lib.engine.scan.lookup_item",
                   side_effect=side_effect or _kodi_answers(answers or {})) as lookup:
            resolved = _resolve_identity(tracker, MOVIE, item, item["movieid"], {},
                                         {} if cache is None else cache)
        return resolved, lookup

    def test_same_id_needs_no_lookup(self, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=7)
        resolved, lookup = self._resolve(tracker, self._movie(7))
        tracker.close()
        assert (resolved.identity, resolved.readded_from, resolved.duplicate_of) == (
            "tmdb:354912", None, None)
        assert not lookup.called

    def test_readd_detected_for_plain_row(self, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=405)
        resolved, _lookup = self._resolve(tracker, self._movie(433))
        tracker.close()
        assert (resolved.identity, resolved.readded_from, resolved.duplicate_of) == (
            "tmdb:354912", 405, None)

    def test_readd_detected_for_file_row(self, tmp_path, kodi_stubs):
        holder = self._movie(40, "smb://server/movies/other/coco.mkv")
        own = "tmdb:354912|" + self._FILE
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=40)
        tracker.upsert_item("movie", own, kodi_id=405)
        resolved, _lookup = self._resolve(tracker, self._movie(433), {40: holder})
        tracker.close()
        assert (resolved.identity, resolved.readded_from, resolved.duplicate_of) == (
            own, 405, None)

    def test_id_reused_by_another_item_counts_as_readd(self, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=405)
        other = self._movie(405, "smb://server/movies/up.mkv", tmdb_id="14160")
        resolved, _lookup = self._resolve(tracker, self._movie(433), {405: other})
        tracker.close()
        assert (resolved.identity, resolved.readded_from, resolved.duplicate_of) == (
            "tmdb:354912", 405, None)

    @pytest.mark.parametrize("file_row", [False, True])
    def test_failed_lookup_is_not_a_readd(self, file_row, tmp_path, kodi_stubs):
        from resources.lib.data.kodi import ITEM_FAILED
        holder = self._movie(40, "smb://server/movies/other/coco.mkv")
        own = "tmdb:354912|" + self._FILE
        tracker = _make_tracker(tmp_path)
        if file_row:
            tracker.upsert_item("movie", "tmdb:354912", kodi_id=40)
            tracker.upsert_item("movie", own, kodi_id=405)
        else:
            tracker.upsert_item("movie", "tmdb:354912", kodi_id=405)

        def answer(media_type, kodi_id, art=False):
            if kodi_id == 40:
                return _kodi_answers({40: holder})(media_type, kodi_id)
            return ITEM_FAILED, None
        resolved, _lookup = self._resolve(tracker, self._movie(433), side_effect=answer)
        tracker.close()
        assert (resolved.identity, resolved.readded_from, resolved.duplicate_of,
                resolved.unchecked) == (own if file_row else "tmdb:354912", None, None, True)

    def test_recorded_gone_lowest_twin_is_the_readd(self, tmp_path, kodi_stubs):
        """The recorded id is gone and Kodi lists the file twice: the lowest
        entry carries the re-add, the other is its duplicate."""
        from resources.lib.engine.scan import _resolve_identity
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=5569)
        twins = {("tmdb:354912", self._FILE): [5571, 5570]}
        answers = {}
        with patch("resources.lib.engine.scan.lookup_item", side_effect=_kodi_answers({})):
            for kodi_id in (5571, 5570):
                answers[kodi_id] = _resolve_identity(
                    tracker, MOVIE, self._movie(kodi_id), kodi_id, {}, {}, twins)
        tracker.close()
        assert (answers[5570].readded_from, answers[5570].duplicate_of) == (5569, None)
        assert (answers[5571].readded_from, answers[5571].duplicate_of) == (None, 5570)

    def test_second_file_of_the_identity_gets_its_own_row(self, tmp_path, kodi_stubs):
        holder = self._movie(40, "smb://server/movies/other/coco.mkv")
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=40)
        with patch("resources.lib.engine.scan.log") as log:
            resolved, _lookup = self._resolve(tracker, self._movie(433), {40: holder})
        tracker.close()
        assert (resolved.identity, resolved.readded_from, resolved.duplicate_of) == (
            "tmdb:354912|" + self._FILE, None, None)
        assert [c.kwargs["event"] for c in log.debug.call_args_list] == [
            "scan.duplicate_identity"]

    def test_second_entry_for_the_file_outside_the_listing(self, tmp_path, kodi_stubs):
        """A library-event scan lists only the new entry; the recorded one
        Kodi still has for the same file keeps the row."""
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=5570)
        resolved, _lookup = self._resolve(tracker, self._movie(5571),
                                          {5570: self._movie(5570)})
        tracker.close()
        assert (resolved.identity, resolved.readded_from, resolved.duplicate_of) == (
            "tmdb:354912", None, 5570)

    def test_answers_cached_by_kodi_id(self, tmp_path, kodi_stubs):
        from resources.lib.data.kodi import ITEM_GONE
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "tmdb:354912", kodi_id=405)
        cache = {405: (ITEM_GONE, None)}
        resolved, lookup = self._resolve(tracker, self._movie(433), cache=cache)
        tracker.close()
        assert resolved.readded_from == 405
        assert not lookup.called


class TestUnconfiguredLanguage:
    """A folder no sources.json entry and no default_language configure has
    no known language: its text is fetched in Kodi's UI language and only
    fills empty fields, so a first scan cannot replace a library's text with
    another language's."""

    @staticmethod
    def _item():
        item = _make_movie_item(plot="Een Nederlandse plot")
        item["genre"] = ["Avontuur"]
        item["runtime"] = 5400
        return item

    @patch("resources.lib.engine.scan.kodi_ui_language", return_value="nl-NL")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_text_fills_only_in_ui_language(
        self, mock_tmdb, mock_update, _ui, tmp_path, kodi_stubs
    ):
        mock_tmdb.return_value = _tmdb_movie_response(
            plot="An English plot", genres=["Adventure"], runtime=100,
        )
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot", "tagline"}) | _DETAILS, {"sources": []}),
            "k", _make_settings(), items=[self._item()],
        )
        tracker.close()

        assert mock_tmdb.call_args.args[2] == "nl-NL"
        written = mock_update.call_args.kwargs
        assert "plot" not in written
        assert "genre" not in written
        assert written["tagline"] == "Wow"
        assert written["runtime"] == 6000

    @patch("resources.lib.engine.scan.kodi_ui_language", return_value="nl-NL")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_configured_folder_still_replaces_text(
        self, mock_tmdb, mock_update, _ui, tmp_path, kodi_stubs
    ):
        mock_tmdb.return_value = _tmdb_movie_response(plot="An English plot")
        config = {"sources": [
            {"path": "smb://server/movies/", "enabled": True, "language": "en-US"},
        ]}
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), config),
            "k", _make_settings(), items=[self._item()],
        )
        tracker.close()

        assert mock_tmdb.call_args.args[2] == "en-US"
        assert mock_update.call_args.kwargs["plot"] == "An English plot"

    @patch("resources.lib.engine.scan.kodi_ui_language", return_value="nl-NL")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_explicit_default_language_counts_as_configured(
        self, mock_tmdb, mock_update, _ui, tmp_path, kodi_stubs
    ):
        mock_tmdb.return_value = _tmdb_movie_response(plot="An English plot")
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), {"sources": [], "default_language": "en-US"}),
            "k", _make_settings(), items=[self._item()],
        )
        tracker.close()

        assert mock_tmdb.call_args.args[2] == "en-US"
        assert mock_update.call_args.kwargs["plot"] == "An English plot"

    @patch("resources.lib.engine.scan.kodi_ui_language", return_value="nl-NL")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_own_earlier_fill_is_refreshed(
        self, mock_tmdb, mock_update, _ui, tmp_path, kodi_stubs
    ):
        # A value metamender itself filled may still be refreshed.
        from resources.lib.engine.protect import fingerprint

        item = self._item()
        item["plot"] = "Oude plot van metamender"
        tracker = _make_tracker(tmp_path)
        identity = compute_identity(item, MOVIE)
        tracker.upsert_item("movie", identity, kodi_id=1)
        tracker.record_field_fetch(
            "movie", identity, "plot", next_retry="2000-01-01", source="tmdb",
            written_value=fingerprint("Oude plot van metamender"),
        )
        tracker.commit()
        mock_tmdb.return_value = _tmdb_movie_response(plot="Nieuwe plot")
        run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"}), {"sources": []}),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert mock_update.call_args.kwargs["plot"] == "Nieuwe plot"


@patch("resources.lib.data.kodi.update_item", return_value=True)
@patch("resources.lib.providers.tmdb.fetch_movie")
def test_empty_source_fallback_turns_off_the_default(
    mock_fetch, mock_update, tmp_path, kodi_stubs
):
    mock_fetch.side_effect = _plot_by_lang({"en-US": "English plot"})
    config = _nl_movie_source_config()
    config["sources"][0]["fallback_language"] = ""
    tracker = _make_tracker(tmp_path)
    run_scan(
        MOVIE, tracker, _libs(frozenset({"plot"}), config),
        "k", _make_settings(), items=[_old_movie(plot="")],
    )
    tracker.close()

    assert _written(mock_update, "plot") is None
    assert [c.args[2] for c in mock_fetch.call_args_list] == ["nl-NL"]


class TestRefillBlankedFinal:
    """A FINAL field Kodi now holds blank, although metamender wrote a value
    there (a Kodi refresh or rescrape wiped it), gets one fetch and is FINAL
    again. A field that was always blank stays final."""

    @staticmethod
    def _seed(tracker, written, field="plot"):
        from resources.lib.engine.protect import fingerprint

        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, field, next_retry="2020-01-01", source="tmdb",
            written_value=None if written is None else fingerprint(written),
            settings_fp=_fp(field),
        )
        tracker.commit()

    def _scan(self, tracker):
        return run_scan(
            MOVIE, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[_old_movie(plot="")],
        )

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_blanked_value_is_refilled_once(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="The plot")
        tracker = _make_tracker(tmp_path)
        self._seed(tracker, "The plot")
        self._scan(tracker)
        row = _plot_row(tracker)
        tracker.close()

        assert _written(mock_update, "plot") == "The plot"
        assert row["fetch_count"] == 2

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_no_answer_does_not_loop(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="")
        tracker = _make_tracker(tmp_path)
        self._seed(tracker, "The plot")
        self._scan(tracker)
        tracker.begin_cycle(resume_interrupted=False)
        self._scan(tracker)
        row = _plot_row(tracker)
        tracker.close()

        assert mock_fetch.call_count == 1
        assert row["fetch_count"] == 2

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_always_blank_field_stays_final(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        tracker = _make_tracker(tmp_path)
        self._seed(tracker, None)
        self._scan(tracker)
        tracker.close()

        mock_fetch.assert_not_called()

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_value_metamender_cleared_stays_final(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        # A value metamender cleared itself (a removed fallback) is blank by
        # design, not wiped.
        tracker = _make_tracker(tmp_path)
        self._seed(tracker, "")
        self._scan(tracker)
        tracker.close()

        mock_fetch.assert_not_called()


class TestFollowTheScraper:
    """text_source_order "follow the scraper" asks first the provider whose
    scraper made the item, so a TheTVDB library keeps TheTVDB's wording."""

    def test_scraper_provider_signals(self):
        from resources.lib.engine.text import _scraper_provider

        show = _make_tvshow_item()
        show["episodeguide"] = '<episodeguide>{"tmdb": "1570", "tvdb": "72668"}</episodeguide>'
        assert _scraper_provider(show, TVSHOW) == "tmdb"
        show["episodeguide"] = '<episodeguide>{"tvdb": "72668"}</episodeguide>'
        assert _scraper_provider(show, TVSHOW) == "tvdb"
        # Both scrapers list every id they know, their own first.
        show["episodeguide"] = ('<episodeguide>{"tvdb": "349946", "imdb": "tt10081702",'
                                ' "tmdb": "95347"}</episodeguide>')
        assert _scraper_provider(show, TVSHOW) == "tvdb"
        show["episodeguide"] = ('<episodeguide>{"imdb": "tt1", "tmdb": "1570",'
                                ' "tvdb": "72668"}</episodeguide>')
        assert _scraper_provider(show, TVSHOW) == "tmdb"
        show["episodeguide"] = ""
        show["ratings"] = {"tvdb": {"rating": 7.0, "votes": 3, "default": True}}
        assert _scraper_provider(show, TVSHOW) == "tvdb"
        show["ratings"] = {"tmdb": {"rating": 7.0, "votes": 3, "default": True}}
        assert _scraper_provider(show, TVSHOW) == "tmdb"
        show["ratings"] = {}
        show["episodeguide"] = "not json"
        assert _scraper_provider(show, TVSHOW) is None

        ep = _make_episode_item()
        ep["uniqueid"] = {"tmdb": "1", "tvdb": "2", "imdb": "tt1"}
        assert _scraper_provider(ep, EPISODE) == "tmdb"
        ep["uniqueid"] = {"tvdb": "2", "imdb": "tt1"}
        assert _scraper_provider(ep, EPISODE) == "tvdb"
        ep["uniqueid"] = {"unknown": "2"}
        assert _scraper_provider(ep, EPISODE) is None

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_tvdb_scraped_show_asks_tvdb_first_by_default(
        self, mock_tmdb, mock_tvdb, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_tvshow_item()
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "777"}
        item["episodeguide"] = '<episodeguide>{"tvdb": "777"}</episodeguide>'
        mock_tmdb.return_value = _tmdb_tvshow_response(plot="TMDB plot")
        mock_tvdb.return_value = {"name": "Show", "overview": "TVDB plot", "names": []}
        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"})),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert _written(mock_update, "plot") == "TVDB plot"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_fixed_order_overrides_the_scraper(
        self, mock_tmdb, mock_tvdb, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_tvshow_item()
        item["uniqueid"] = {"tmdb": "99999", "tvdb": "777"}
        item["episodeguide"] = '<episodeguide>{"tvdb": "777"}</episodeguide>'
        mock_tmdb.return_value = _tmdb_tvshow_response(plot="TMDB plot")
        settings = _make_settings()
        settings["text_source_order"] = 0
        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"plot"}), settings=settings),
            "k", settings, items=[item],
        )
        tracker.close()

        assert _written(mock_update, "plot") == "TMDB plot"
        mock_tvdb.assert_not_called()


class TestMainTitles:
    """Show and movie titles, under their own toggle ("main_title"): fetched
    in the folder language only, and only for items keyed on a provider id."""

    def test_candidates(self):
        from resources.lib.engine.scan import candidate_fields

        assert "title" not in candidate_fields(MOVIE, frozenset({"title"}))
        assert "title" in candidate_fields(MOVIE, frozenset({"main_title"}))
        assert "title" in candidate_fields(TVSHOW, frozenset({"main_title"}))
        assert "title" in candidate_fields(EPISODE, frozenset({"title"}))
        assert "title" not in candidate_fields(EPISODE, frozenset({"main_title"}))

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_movie_title_in_folder_language(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(title="Het Monster van Parijs")
        item = _make_movie_item(title="A Monster in Paris")
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"main_title"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert _written(mock_update, "title") == "Het Monster van Parijs"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_no_fallback_for_main_titles(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        # No Dutch title: the English fallback would only be worse than the
        # scraper's title, so nothing is written.
        mock_fetch.side_effect = lambda tid, key, lang: _tmdb_movie_response(
            title="" if lang == "nl-NL" else "A Monster in Paris")
        item = _make_movie_item(title="")
        tracker = _make_tracker(tmp_path)
        run_scan(
            MOVIE, tracker, _libs(frozenset({"main_title"}), _nl_movie_source_config()),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert _written(mock_update, "title") is None
        assert [c.args[2] for c in mock_fetch.call_args_list] == ["nl-NL"]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.resolve_id", return_value="99999")
    @patch("resources.lib.providers.tmdb.fetch_tvshow_external_ids", return_value={})
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_title_keyed_show_is_left_alone(
        self, mock_tmdb, _ids, _resolve, mock_update, tmp_path, kodi_stubs
    ):
        # Keyed on "title (year)": a new title would be a new tracker item.
        item = _make_tvshow_item(title="De Snorkels")
        item["uniqueid"] = {"tvdb": "777"}
        mock_tmdb.return_value = _tmdb_tvshow_response(title="The Snorks", plot="P")
        tracker = _make_tracker(tmp_path)
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"main_title", "plot"})),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert _written(mock_update, "title") is None
        assert _written(mock_update, "plot") == "P"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season", return_value=[])
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_show_title_change_keeps_episode_rows(
        self, mock_tmdb, _season, mock_update, tmp_path, kodi_stubs
    ):
        """Episode keys name the show's id, not its title: after the scan
        writes a show title, the next episode pass finds the episode's row
        (here still under the key a show title gave it) and keeps its lock."""
        item = _make_tvshow_item(title="Test Show")
        mock_tmdb.return_value = _tmdb_tvshow_response(title="Testserie")
        episode = _make_episode_item(showtitle="Testserie")
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("episode", "Test Show S01E01", kodi_id=100,
                            source_path=episode["file"])
        tracker.set_locked("episode", "Test Show S01E01", "plot", True)
        tracker.commit()
        run_scan(
            TVSHOW, tracker, _libs(frozenset({"main_title"})),
            "k", _make_settings(), items=[item],
        )
        set_kodi_shows({10: "99999"}, title="Testserie")
        run_scan(EPISODE, tracker, _libs(frozenset({"plot"})), "k", _make_settings(),
                 items=[episode])
        names = [r[0] for r in tracker._conn.execute(
            "SELECT identity FROM items WHERE media_type = 'episode'")]
        locked = tracker.locked_fields("episode", "tmdb:99999/S01E01")
        tracker.close()

        assert _written(mock_update, "title") == "Testserie"
        assert names == ["tmdb:99999/S01E01"]
        assert locked == {"plot"}


class TestKeepOriginalTitle:
    """Library title_mode "original": a show's or movie's title is TMDB's
    original title whatever the library's language; episodes are untouched."""

    @staticmethod
    def _lib(**overrides):
        return one_library(frozenset({"main_title"}), title_mode="original", **overrides)

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_original_mode_sets_original_title_movie(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(
            title="Tummy Tom", original_title="Dikkie Dik")
        tracker = _make_tracker(tmp_path)
        run_scan(MOVIE, tracker, self._lib(), "k", _make_settings(),
                 items=[_make_movie_item(title="Old")])
        fs = _fs(tracker, MOVIE, _make_movie_item(title="Old"))
        tracker.close()

        assert _written(mock_update, "title") == "Dikkie Dik"
        assert _count(fs, "title") == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_original_mode_show(self, mock_fetch, mock_update, tmp_path, kodi_stubs):
        mock_fetch.return_value = _tmdb_tvshow_response(
            title="Tummy Tom", original_title="Dikkie Dik")
        tracker = _make_tracker(tmp_path)
        run_scan(TVSHOW, tracker, self._lib(), "k", _make_settings(),
                 items=[_make_tvshow_item(title="Old")])
        tracker.close()

        assert _written(mock_update, "title") == "Dikkie Dik"

    @patch("resources.lib.engine.scan.nfo_state", return_value=NFO)
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_original_mode_keeps_nfo_title(
        self, mock_fetch, mock_update, _nfo, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(
            title="Tummy Tom", original_title="Dikkie Dik")
        item = _make_movie_item(title="Mijn Titel")
        tracker = _make_tracker(tmp_path)
        run_scan(MOVIE, tracker, self._lib(), "k", _make_settings(), items=[item])
        fs = _fs(tracker, MOVIE, item)
        tracker.close()

        assert _written(mock_update, "title") is None
        assert fs["title"]["written_value"] is None

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_original_mode_no_tmdb_id_keeps_title(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        item = _make_movie_item(title="Old", tmdb_id="")
        item["uniqueid"] = {}
        tracker = _make_tracker(tmp_path)
        run_scan(MOVIE, tracker, self._lib(), "k", _make_settings(), items=[item])
        tracker.close()

        mock_fetch.assert_not_called()
        assert _written(mock_update, "title") is None

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_original_mode_leaves_episode_titles_in_language(
        self, mock_season, mock_update, tmp_path, kodi_stubs
    ):
        mock_season.return_value = [_tmdb_episode_data(title="Pilot")]
        item = _make_episode_item(title="Episode 1")
        tracker = _make_tracker(tmp_path)
        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, one_library(frozenset({"title"}), title_mode="original"),
            "k", _make_settings(), items=[item],
        )
        tracker.close()

        assert _written(mock_update, "title") == "Pilot"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_original_mode_transient_tmdb_is_transient(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        mock_fetch.side_effect = TransientProviderError("http 503")
        item = _make_movie_item(title="Old")
        tracker = _make_tracker(tmp_path)
        run_scan(MOVIE, tracker, self._lib(), "k", _make_settings(), items=[item])
        fs = _fs(tracker, MOVIE, item)
        tracker.close()

        assert _written(mock_update, "title") is None
        assert fs["title"]["fetch_count"] == 0
        assert fs["title"]["last_reason"] == "unchecked"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_original_mode_transient_tmdb_show_keeps_the_clock(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.utils import TransientProviderError

        mock_fetch.side_effect = TransientProviderError("http 503")
        item = _make_tvshow_item(title="Old")
        tracker = _make_tracker(tmp_path)
        run_scan(TVSHOW, tracker, self._lib(), "k", _make_settings(), items=[item])
        fs = _fs(tracker, TVSHOW, item)
        tracker.close()

        assert _written(mock_update, "title") is None
        assert fs["title"]["fetch_count"] == 0
        assert fs["title"]["last_reason"] == "unchecked"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_original_mode_show_without_original_name_writes_nothing(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        # fetch_tvshow gives "" when TMDB has no original_name.
        mock_fetch.return_value = _tmdb_tvshow_response(title="Tummy Tom", original_title="")
        item = _make_tvshow_item(title="Old")
        tracker = _make_tracker(tmp_path)
        run_scan(TVSHOW, tracker, self._lib(), "k", _make_settings(), items=[item])
        tracker.close()

        assert _written(mock_update, "title") is None


class TestCertifications:
    """mpaa for movies and TV shows: TMDB first, sites only when due, the
    configured country's system and prefix, and its own maturity rule."""

    @staticmethod
    def _settings(**overrides):
        settings = _make_settings()
        settings.update({
            "cert_country": "NL", "cert_prefix_override": None,
            "cert_sites": frozenset({"fsk", "bbfc", "medieraadet"}),
            "cert_replace_foreign": True, "cert_not_found": None,
        })
        settings.update(overrides)
        return settings

    @staticmethod
    def _fake_sites(monkeypatch, answers=None):
        from types import SimpleNamespace

        from resources.lib.engine import certchain

        calls = []

        def make(name, media):
            def lookup(title, original_title, year, media_type, imdb_id=None, pace=None):
                if pace is not None:
                    pace()
                calls.append(name)
                return (answers or {}).get(name)
            return SimpleNamespace(SITE=name, MEDIA_TYPES=frozenset(media), lookup=lookup)

        monkeypatch.setattr(certchain, "SITES", {
            "fsk": make("fsk", ("movie", "tvshow")), "bbfc": make("bbfc", ("movie", "tvshow")),
            "medieraadet": make("medieraadet", ("movie",)),
        })
        return calls

    def _scan(self, tracker, item, certs, fields=("mpaa",), settings=None, nfo=False,
              media=MOVIE, gate=None):
        from resources.lib.data.nfo import NFO, NO_NFO
        from resources.lib.engine.breaker import CircuitBreaker
        from resources.lib.engine.certchain import SiteGate

        settings = settings or self._settings()
        if gate is None:
            gate = SiteGate(settings["cert_sites"], CircuitBreaker(), None, min_interval=0.0)
        fetch = ("fetch_movie", _tmdb_movie_response) if media is MOVIE else (
            "fetch_tvshow", _tmdb_tvshow_response)
        with patch("resources.lib.providers.tmdb." + fetch[0],
                   return_value=fetch[1](certifications=certs, plot="P")), \
                patch("resources.lib.data.kodi.update_item", return_value=True) as upd, \
                patch("resources.lib.engine.scan.nfo_state", return_value=NFO if nfo else NO_NFO):
            stats = run_scan(media, tracker, _libs(frozenset(fields), settings=settings), "k",
                             settings, items=[item], cert_gate=gate)
        return upd, stats, gate

    def _row(self, tracker, item, media=MOVIE):
        return tracker.get_field_status(media.name, compute_identity(item, media), "mpaa")

    def test_us_rated_movie_gets_nl_rating_from_tmdb(self, tmp_path, kodi_stubs, monkeypatch):
        calls = self._fake_sites(monkeypatch)
        item = _make_movie_item()
        item["mpaa"] = "Rated PG-13"
        tracker = _make_tracker(tmp_path)
        upd, _stats, _gate = self._scan(tracker, item, {"NL": "12", "US": "PG-13"})
        row = self._row(tracker, item)
        assert _written(upd, "mpaa") == "NL:12"
        assert (row["from_fallback"], row["source"]) == (0, "tmdb")
        item["mpaa"] = "NL:12"
        tracker.start_new_cycle()
        upd, _stats, gate = self._scan(tracker, item, {"NL": "12"}, fields=("mpaa", "plot"))
        again = self._row(tracker, item)
        tracker.close()
        assert _written(upd, "mpaa") is None and calls == [] and gate.requests == 0
        assert row["fetch_count"] == again["fetch_count"] == 1  # FINAL: not sampled again

    def test_own_value_kept_prefix_normalized(self, tmp_path, kodi_stubs, monkeypatch):
        calls = self._fake_sites(monkeypatch)
        item = _make_movie_item()
        item["mpaa"] = "12"
        tracker = _make_tracker(tmp_path)
        upd, _s, _g = self._scan(tracker, item, {})
        row = self._row(tracker, item)
        tracker.close()
        assert _written(upd, "mpaa") == "NL:12" and calls == []
        assert row["source"] == "kodi" and row["from_fallback"] == 0

    def test_equal_bare_not_rewritten(self, tmp_path, kodi_stubs, monkeypatch):
        self._fake_sites(monkeypatch)
        item = _make_movie_item()
        item["mpaa"] = "NL:12"
        tracker = _make_tracker(tmp_path)
        upd, stats, _g = self._scan(tracker, item, {"NL": "12"})
        tracker.close()
        assert _written(upd, "mpaa") is None and stats["updated"] == 0

    def test_nfo_certification_never_replaced(self, tmp_path, kodi_stubs, monkeypatch):
        self._fake_sites(monkeypatch)
        item = _make_movie_item()
        item["mpaa"] = "Rated R"
        tracker = _make_tracker(tmp_path)
        upd, _s, _g = self._scan(tracker, item, {"NL": "16"}, nfo=True)
        tracker.close()
        assert _written(upd, "mpaa") is None

    def test_foreign_kept_when_replace_off(self, tmp_path, kodi_stubs, monkeypatch):
        calls = self._fake_sites(monkeypatch)
        item = _make_movie_item()
        item["mpaa"] = "Rated R"
        tracker = _make_tracker(tmp_path)
        upd, _s, _g = self._scan(tracker, item, {"NL": "16"},
                                 settings=self._settings(cert_replace_foreign=False))
        row = self._row(tracker, item)
        tracker.close()
        assert _written(upd, "mpaa") is None and calls == []
        assert row["from_fallback"] == 0  # answered, final

    def test_sites_only_when_mpaa_due(self, tmp_path, kodi_stubs, monkeypatch):
        from resources.lib.engine.protect import fingerprint
        from resources.lib.engine.scan import settings_fingerprint

        calls = self._fake_sites(monkeypatch, {"fsk": "16"})
        item = _make_movie_item(plot="")
        tracker = _make_tracker(tmp_path)
        identity = compute_identity(item, MOVIE)
        tracker.upsert_item("movie", identity, kodi_id=1)
        settings = self._settings()
        tracker.record_field_fetch(
            "movie", identity, "mpaa", next_retry="2999-01-01", source=None,
            written_value=fingerprint(""), from_fallback=True,
            settings_fp=settings_fingerprint("mpaa", settings, "en-US", "movie"),
        )
        tracker.commit()
        upd, _s, gate = self._scan(tracker, item, {}, fields=("mpaa", "plot"), settings=settings)
        tracker.close()
        assert _written(upd, "plot") == "P"
        assert calls == [] and gate.requests == 0

    def test_site_rating_when_tmdb_has_none(self, tmp_path, kodi_stubs, monkeypatch):
        calls = self._fake_sites(monkeypatch, {"fsk": "16"})
        item = _make_movie_item()
        tracker = _make_tracker(tmp_path)
        upd, _s, _g = self._scan(tracker, item, {})
        row = self._row(tracker, item)
        tracker.close()
        assert _written(upd, "mpaa") == "NL:16" and calls == ["fsk"]
        assert (row["from_fallback"], row["source"]) == (1, "fsk")

    def test_derived_rechecked_monthly_then_final(self, tmp_path, kodi_stubs, monkeypatch):
        from resources.lib.constants import FALLBACK_RECHECKS

        self._fake_sites(monkeypatch)
        item = _make_movie_item()
        tracker = _make_tracker(tmp_path)
        identity = compute_identity(item, MOVIE)
        self._scan(tracker, item, {"US": "PG-13"})
        item["mpaa"] = "NL:12"
        for _ in range(FALLBACK_RECHECKS):
            tracker._conn.execute(
                "UPDATE field_status SET next_retry = '2000-01-01' WHERE field = 'mpaa'")
            tracker.start_new_cycle()
            self._scan(tracker, item, {"US": "PG-13"})
        row = tracker.get_field_status("movie", identity, "mpaa")
        tracker._conn.execute("UPDATE field_status SET next_retry = '2000-01-01'")
        tracker.start_new_cycle()
        upd, _s, _g = self._scan(tracker, item, {"US": "PG-13"})
        after = tracker.get_field_status("movie", identity, "mpaa")
        tracker.close()
        assert row["fallback_checks"] == FALLBACK_RECHECKS
        assert after["fetch_count"] == row["fetch_count"]  # FINAL now

    def test_not_found_value_after_last_clean_recheck(self, tmp_path, kodi_stubs, monkeypatch):
        from resources.lib.constants import FALLBACK_RECHECKS

        self._fake_sites(monkeypatch)
        item = _make_movie_item()
        tracker = _make_tracker(tmp_path)
        identity = compute_identity(item, MOVIE)
        settings = self._settings(cert_not_found="NR")
        upd, _s, _g = self._scan(tracker, item, {}, settings=settings)
        assert _written(upd, "mpaa") is None
        for _ in range(FALLBACK_RECHECKS):
            tracker._conn.execute(
                "UPDATE field_status SET next_retry = '2000-01-01' WHERE field = 'mpaa'")
            tracker.start_new_cycle()
            upd, _s, _g = self._scan(tracker, item, {}, settings=settings)
        row = tracker.get_field_status("movie", identity, "mpaa")
        tracker.close()
        assert _written(upd, "mpaa") == "NR"
        assert (row["source"], row["from_fallback"]) == ("fallback", 0)

    def test_transient_cert_records_nothing(self, tmp_path, kodi_stubs, monkeypatch):
        from resources.lib.engine import certchain

        self._fake_sites(monkeypatch)

        def down(*args, **kwargs):
            from resources.lib.utils import TransientProviderError
            raise TransientProviderError("http 503", status=503)

        certchain.SITES["fsk"].lookup = down
        item = _make_movie_item()
        tracker = _make_tracker(tmp_path)
        upd, _s, _g = self._scan(tracker, item, {})
        row = self._row(tracker, item)
        tracker.close()
        assert _written(upd, "mpaa") is None
        assert (row["fetch_count"], row["last_reason"]) == (0, "unchecked")
        # No clock started: the next scan asks again as if never asked.
        assert (row["fetched_at"], row["next_retry"], row["settings_fp"]) == (None, None, None)

    def test_tvshow_gets_mpaa(self, tmp_path, kodi_stubs, monkeypatch):
        self._fake_sites(monkeypatch)
        item = _make_tvshow_item()
        tracker = _make_tracker(tmp_path)
        upd, _s, _g = self._scan(tracker, item, {"NL": "16"}, media=TVSHOW)
        tracker.close()
        assert _written(upd, "mpaa") == "NL:16"

    def test_episode_never_gets_mpaa(self):
        from resources.lib.engine.scan import candidate_fields

        assert "mpaa" not in candidate_fields(EPISODE, frozenset({"mpaa", "plot"}))

    def test_changed_country_rebaselines_mpaa_only(self):
        from resources.lib.engine.scan import settings_fingerprint as sfp

        a, b = self._settings(), self._settings(cert_country="DE")
        assert sfp("mpaa", a, "nl-NL", "movie") != sfp("mpaa", b, "nl-NL", "movie")
        assert sfp("plot", a, "nl-NL", "movie") == sfp("plot", b, "nl-NL", "movie")
        c = self._settings(cert_sites=frozenset({"fsk"}))
        assert sfp("mpaa", a, "nl-NL", "movie") != sfp("mpaa", c, "nl-NL", "movie")

    def test_unknown_auto_country_turns_certs_off(self, tmp_path, kodi_stubs, monkeypatch):
        self._fake_sites(monkeypatch)
        item = _make_movie_item(plot="")
        tracker = _make_tracker(tmp_path)
        with _scan_log() as log:
            upd, _s, _g = self._scan(tracker, item, {"NL": "12"}, fields=("mpaa", "plot"),
                                     settings=self._settings(cert_country=None))
        tracker.close()
        assert _written(upd, "mpaa") is None and _written(upd, "plot") == "P"
        errors = [c for c in log.error.call_args_list
                  if c.kwargs.get("event") == "scan.cert_unavailable"]
        assert len(errors) == 1

    def test_custom_prefix(self, tmp_path, kodi_stubs, monkeypatch):
        self._fake_sites(monkeypatch)
        item = _make_movie_item()
        tracker = _make_tracker(tmp_path)
        upd, _s, _g = self._scan(tracker, item, {"NL": "12"},
                                 settings=self._settings(cert_prefix_override=""))
        tracker.close()
        assert _written(upd, "mpaa") == "12"


class TestCertificationReviewFixes:
    """Findings from the Phase 8 review: NFO items spend no lookups, the
    not-found value never replaces a rating, and a placeholder follows a
    change of the not-found setting."""

    _helper = TestCertifications()

    def _seed(self, tracker, item, value, source, from_fallback, checks, settings):
        from resources.lib.engine.protect import fingerprint
        from resources.lib.engine.scan import settings_fingerprint

        identity = compute_identity(item, MOVIE)
        tracker.upsert_item("movie", identity, kodi_id=1)
        tracker.record_field_fetch(
            "movie", identity, "mpaa", next_retry="2000-01-01", source=source,
            written_value=fingerprint(value), from_fallback=from_fallback,
            settings_fp=settings_fingerprint("mpaa", settings, "en-US", "movie"),
        )
        tracker._conn.execute(
            "UPDATE field_status SET fallback_checks = ? WHERE field = 'mpaa'", (checks,))
        tracker.commit()
        return identity

    def test_nfo_foreign_rating_spends_no_lookups(self, tmp_path, kodi_stubs, monkeypatch):
        calls = self._helper._fake_sites(monkeypatch, {"fsk": "16"})
        item = _make_movie_item()
        item["mpaa"] = "Rated PG-13"
        tracker = _make_tracker(tmp_path)
        upd, _s, gate = self._helper._scan(tracker, item, {}, nfo=True)
        row = self._helper._row(tracker, item)
        tracker.close()
        assert _written(upd, "mpaa") is None and calls == [] and gate.requests == 0
        assert (row["fetch_count"], row["from_fallback"]) == (1, 0)  # answered, final

    def test_nfo_blank_certification_is_filled(self, tmp_path, kodi_stubs, monkeypatch):
        self._helper._fake_sites(monkeypatch)
        item = _make_movie_item()
        tracker = _make_tracker(tmp_path)
        upd, _s, _g = self._helper._scan(tracker, item, {"NL": "12"}, nfo=True)
        tracker.close()
        assert _written(upd, "mpaa") == "NL:12"

    def test_not_found_never_replaces_a_rating(self, tmp_path, kodi_stubs, monkeypatch):
        from resources.lib.constants import FALLBACK_RECHECKS

        self._helper._fake_sites(monkeypatch)
        settings = self._helper._settings(cert_not_found="NR")
        item = _make_movie_item()
        item["mpaa"] = "NL:16"
        tracker = _make_tracker(tmp_path)
        self._seed(tracker, item, "NL:16", "tmdb-us", True, FALLBACK_RECHECKS - 1, settings)
        upd, _s, _g = self._helper._scan(tracker, item, {}, settings=settings)
        tracker.close()
        assert _written(upd, "mpaa") is None

    def test_placeholder_cleared_when_not_found_turned_off(self, tmp_path, kodi_stubs,
                                                         monkeypatch):
        self._helper._fake_sites(monkeypatch)
        item = _make_movie_item()
        item["mpaa"] = "NR"
        tracker = _make_tracker(tmp_path)
        self._seed(tracker, item, "NR", "fallback", False, 12,
                   self._helper._settings(cert_not_found="NR"))
        upd, _s, _g = self._helper._scan(tracker, item, {}, settings=self._helper._settings())
        tracker.close()
        assert _written(upd, "mpaa") == ""

    def test_placeholder_follows_a_new_not_found_value(self, tmp_path, kodi_stubs,
                                                       monkeypatch):
        self._helper._fake_sites(monkeypatch)
        item = _make_movie_item()
        item["mpaa"] = "NR"
        tracker = _make_tracker(tmp_path)
        self._seed(tracker, item, "NR", "fallback", False, 12,
                   self._helper._settings(cert_not_found="NR"))
        upd, _s, _g = self._helper._scan(
            tracker, item, {}, settings=self._helper._settings(cert_not_found="Unrated"))
        tracker.close()
        assert _written(upd, "mpaa") == "Unrated"


class TestFollowScraperRatings:
    def _scan(self, tmp_path, ratings, rating_source):
        item = _make_movie_item()
        item["ratings"] = ratings
        settings = _make_settings()
        if rating_source is not None:
            settings["rating_source"] = rating_source
        tmp_path.mkdir(exist_ok=True)
        tracker = _make_tracker(tmp_path)
        with patch("resources.lib.data.kodi.update_item", return_value=True) as upd, \
                patch("resources.lib.providers.tmdb.fetch_movie",
                      return_value=_tmdb_movie_response()), \
                patch("resources.lib.providers.imdb_ratings.lookup",
                      return_value=(7.9, 2000)):
            run_scan(
                MOVIE, tracker, _libs(frozenset({"rating"}), settings=settings),
                "k", settings, items=[item],
            )
            written = _written(upd, "ratings")
        tracker.close()
        return written

    def test_follow_is_the_default_and_keeps_trakt_default(self, tmp_path, kodi_stubs):
        written = self._scan(
            tmp_path, {"trakt": {"rating": 8.0, "votes": 3, "default": True}}, None)
        assert written["trakt"]["default"] is True
        assert written["themoviedb"]["default"] is False
        assert written["imdb"]["default"] is False

    def test_follow_imdb_default_matches_prefer_imdb(self, tmp_path, kodi_stubs):
        cur = {"imdb": {"rating": 7.0, "votes": 10, "default": True}}
        follow = self._scan(tmp_path / "a", dict(cur), 4)
        fixed = self._scan(tmp_path / "b", dict(cur), 1)
        assert follow == fixed

    def test_follow_tmdb_default_matches_prefer_tmdb(self, tmp_path, kodi_stubs):
        cur = {"themoviedb": {"rating": 6.0, "votes": 10, "default": True}}
        follow = self._scan(tmp_path / "a", dict(cur), 4)
        fixed = self._scan(tmp_path / "b", dict(cur), 0)
        assert follow == fixed


class TestEpisodesWithoutUsableIds:
    """Episodes carrying only ids metamender does not use (a TVmaze scrape)
    are matched by number instead of skipped."""

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_episode_without_any_id_reaches_resolution(
        self, mock_season, mock_update, mock_get_all, tmp_path, kodi_stubs,
    ):
        ep = _make_episode_item(title="Pilot")
        ep["uniqueid"] = {"tvmaze": "1"}
        ep["firstaired"] = "2025-01-15"
        mock_get_all.return_value = [ep]
        mock_season.return_value = [_tmdb_episode_data(plot="Matched plot")]
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("tvshow", "tmdb:55555", kodi_id=10, tmdb_id="55555",
                            ids_checked="2026-01-01")
        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
        )
        row = tracker.get_item("episode", "tmdb:55555/S01E01")
        tracker.close()
        assert row["tmdb_id"] == "99999" and row["number_matched"] == 1
        written = [c for c in mock_update.call_args_list if c.kwargs.get("plot")]
        assert written and written[0].kwargs["plot"] == "Matched plot"

    @patch("resources.lib.data.kodi.get_all_items")
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_transient_match_leaves_clock_and_gate(
        self, mock_season, mock_update, mock_get_all, tmp_path, kodi_stubs,
    ):
        ep = _make_episode_item(title="Pilot")
        ep["uniqueid"] = {"tvmaze": "1"}
        mock_get_all.return_value = [ep]
        from resources.lib.utils import TransientProviderError
        mock_season.side_effect = TransientProviderError("down")
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("tvshow", "tmdb:55555", kodi_id=10, tmdb_id="55555",
                            ids_checked="2026-01-01")
        set_kodi_shows({10: "55555"})
        run_scan(
            EPISODE, tracker, _libs(frozenset({"plot"})),
            "fake_key", _make_settings(),
        )
        row = tracker.get_item("episode", "tmdb:55555/S01E01")
        fs = tracker.get_field_status_map("episode", "tmdb:55555/S01E01")
        tracker.close()
        assert row["ids_checked"] is None and row["tmdb_id"] is None
        assert not fs.get("plot", {}).get("fetch_count")
        assert not mock_update.called


class TestUpdateNowReasksEmptyLookups:
    """Update now asks again at once for lookups that answered empty, instead
    of waiting out FALLBACK_RECHECK_DAYS."""

    @staticmethod
    def _yesterday():
        return (date.today() - timedelta(days=1)).isoformat()

    @pytest.mark.parametrize("reset", [True, False])
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    def test_update_now_retries_empty_find_within_recheck_window(
        self, mock_update, reset, tmp_path, kodi_stubs,
    ):
        item = _make_movie_item(plot="Old")
        item["uniqueid"] = {"imdb": "tt0000001"}
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", "imdb:tt0000001", kodi_id=item["movieid"],
                            imdb_id="tt0000001", ids_checked=self._yesterday())
        with patch("resources.lib.providers.tmdb.resolve_id", return_value=None) as find:
            run_scan(MOVIE, tracker, _libs(frozenset({"plot"})),
                     "k", _make_settings(), items=[item], reset=reset)
        tracker.close()
        assert find.called is reset

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_season")
    def test_update_now_rechecks_number_match(
        self, mock_season, mock_update, tmp_path, kodi_stubs,
    ):
        """A stored match that no longer passes is dropped on Update now,
        although its lookups answered only yesterday."""
        ep = _make_episode_item(title="Pilot")
        ep["uniqueid"] = {"tvmaze": "1"}
        mock_season.return_value = [
            _tmdb_episode_data(title="Something else", firstaired="2025-01-15"),
        ]
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("tvshow", "tmdb:55555", kodi_id=10, tmdb_id="55555",
                            ids_checked="2026-01-01")
        tracker.upsert_item("episode", "tmdb:55555/S01E01", tmdb_id="99999",
                            tmdb_season=1, number_matched=1, orig_title="Pilot",
                            orig_aired="2020-01-01", ids_checked=self._yesterday())
        set_kodi_shows({10: "55555"})
        run_scan(EPISODE, tracker, _libs(frozenset({"plot"})),
                 "k", _make_settings(), items=[ep],
                 reset=True)
        row = tracker.get_item("episode", "tmdb:55555/S01E01")
        tracker.close()
        assert (row["number_matched"], row["tmdb_id"]) == (0, None)



class TestProviderAnswers:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_stats_say_whether_tmdb_answered(self, mock_fetch, mock_update, tmp_path, kodi_stubs):
        mock_fetch.return_value = _tmdb_movie_response(plot="New")
        tracker = _make_tracker(tmp_path)
        stats = run_scan(MOVIE, tracker, _libs(frozenset({"plot"})),
                         "k", _make_settings(), items=[_make_movie_item(plot="Old")], reset=True)
        assert stats["tmdb_answered"] is True and stats["tvdb_answered"] is False
        stats = run_scan(MOVIE, tracker, _libs(frozenset({"plot"})),
                         "k", _make_settings(), items=[])
        tracker.close()
        assert stats["tmdb_answered"] is False
        assert stats["fanart_answered"] is False and stats["fanart_auth_failed"] is False


class TestEnrichImdbIdLeavesTheItemAlone:
    def test_the_items_uniqueid_is_not_changed_in_place(self, tmp_path, kodi_stubs):
        from resources.lib.engine.ids import _enrich_imdb_id

        item = _make_movie_item()
        item["uniqueid"] = {"tmdb": "12345"}
        before = compute_identity(item, MOVIE)
        ctx = MagicMock()
        ctx.media_type = MOVIE
        with patch("resources.lib.data.kodi.update_item", return_value=True) as update:
            _enrich_imdb_id(ctx, item, 7, "Air", before, "tt0000001")
        assert item["uniqueid"] == {"tmdb": "12345"}
        assert update.call_args.kwargs["uniqueid"] == {"tmdb": "12345", "imdb": "tt0000001"}
        assert compute_identity(item, MOVIE) == before


class TestFieldReasonsAndKeep:
    """Every sampled field records why it is as it is; a value MetaMender
    replaces is kept as the original unless it was MetaMender's own; a
    locked field is left out of the scan entirely."""

    @staticmethod
    def _scan(tracker, item, fields, tmdb=None, reset=False, nfo=False,
              source_config=None, update=True, settings=None):
        with patch("resources.lib.providers.tmdb.fetch_movie",
                   return_value=tmdb if tmdb is not None else _tmdb_movie_response()) as fetch, \
                patch("resources.lib.data.kodi.update_item", return_value=update) as upd, \
                patch("resources.lib.engine.scan.nfo_state", return_value=NFO if nfo else NO_NFO):
            run_scan(
                MOVIE, tracker, _libs(frozenset(fields), source_config, settings),
                "k", settings or _make_settings(), items=[item], reset=reset,
            )
        return upd, fetch

    @staticmethod
    def _reason(tracker, field):
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, field)
        return row["last_reason"] if row else None

    @staticmethod
    def _keep(tracker):
        return tracker.get_keep("movie", _MOVIE_IDENTITY)

    def test_written_field_records_updated_and_keeps_the_original(self, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        item = _make_movie_item(plot="Scraper plot")
        upd, _f = self._scan(
            tracker, item, _DETAILS | {"plot", "tagline", "director", "writer", "rating"},
            tmdb=_tmdb_movie_response(plot="Fresh plot", genres=["Drama"]),
        )
        keep = self._keep(tracker)
        reasons = {f: self._reason(tracker, f)
                   for f in ("plot", "genre", "tagline", "director", "rating")}
        tracker.close()

        assert _written(upd, "plot") == "Fresh plot"
        assert set(reasons.values()) == {"updated"}
        assert keep["plot"]["original"] == "Scraper plot"
        assert keep["genre"]["original"] == ["Action"]
        # MetaMender filled these from empty: the original is "empty".
        assert keep["tagline"]["original"] == "" and keep["tagline"]["has_original"]
        assert keep["director"]["original"] == []
        # The rating slots get no original.
        assert not {"rating", "votes", "ratings"} & set(keep)

    def test_metamenders_own_value_is_not_kept_as_original(self, tmp_path, kodi_stubs):
        from resources.lib.engine.protect import fingerprint

        tracker = _make_tracker(tmp_path)
        _seed_field(tracker, "plot", fingerprint("Fresh plot"))
        tracker.keep_original("movie", _MOVIE_IDENTITY, "plot", "Scraper plot")
        upd, _f = self._scan(tracker, _young_movie(plot="Fresh plot"), ("plot",),
                             tmdb=_tmdb_movie_response(plot="Newer plot"))
        keep = self._keep(tracker)
        tracker.close()

        assert _written(upd, "plot") == "Newer plot"
        assert keep["plot"]["original"] == "Scraper plot"

    def test_rescrape_value_refreshes_the_original(self, tmp_path, kodi_stubs):
        from resources.lib.engine.protect import fingerprint

        tracker = _make_tracker(tmp_path)
        _seed_field(tracker, "plot", fingerprint("Fresh plot"))
        tracker.keep_original("movie", _MOVIE_IDENTITY, "plot", "Scraper plot")
        upd, _f = self._scan(tracker, _young_movie(plot="Rescraped plot"), ("plot",),
                             tmdb=_tmdb_movie_response(plot="Newer plot"))
        keep = self._keep(tracker)
        tracker.close()

        assert _written(upd, "plot") == "Newer plot"
        assert keep["plot"]["original"] == "Rescraped plot"

    def test_failed_write_keeps_no_original(self, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        self._scan(tracker, _make_movie_item(plot="Scraper plot"), ("plot",),
                   tmdb=_tmdb_movie_response(plot="Fresh plot"), update=False)
        keep = self._keep(tracker)
        tracker.close()

        assert keep == {}

    def test_nfo_protected_field_records_nfo(self, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        upd, _f = self._scan(tracker, _make_movie_item(plot="NFO plot"), ("plot",),
                             tmdb=_tmdb_movie_response(plot="Fresh plot"), nfo=True)
        reason = self._reason(tracker, "plot")
        keep = self._keep(tracker)
        tracker.close()

        assert _written(upd, "plot") is None
        assert reason == "nfo" and keep == {}

    @patch("resources.lib.engine.scan.kodi_ui_language", return_value="nl-NL")
    def test_fill_only_field_records_fill_only(self, _ui, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        upd, _f = self._scan(tracker, _make_movie_item(plot="Een plot"), ("plot",),
                             tmdb=_tmdb_movie_response(plot="A plot"),
                             source_config={"sources": []})
        reason = self._reason(tracker, "plot")
        tracker.close()

        assert _written(upd, "plot") is None and reason == "fill_only"

    def test_unchanged_and_nothing_reasons(self, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        upd, _f = self._scan(tracker, _make_movie_item(plot="Great movie"),
                             ("plot", "tagline"), tmdb=_tmdb_movie_response(tagline=""))
        reasons = (self._reason(tracker, "plot"), self._reason(tracker, "tagline"))
        tracker.close()

        assert upd.call_count == 0
        assert reasons == ("unchanged", "nothing")

    def test_transient_field_records_unchecked_and_keeps_its_clock(self, tmp_path, kodi_stubs):
        from resources.lib.utils import TransientProviderError

        tracker = _make_tracker(tmp_path)
        _seed_field(tracker, "plot", None)
        before = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        with patch("resources.lib.providers.tmdb.fetch_movie",
                   side_effect=TransientProviderError("http 503")), \
                patch("resources.lib.data.kodi.update_item", return_value=True):
            run_scan(MOVIE, tracker, _libs(frozenset({"plot"})), "k",
                     _make_settings(), items=[_young_movie(plot="Old")])
        after = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()

        assert after["last_reason"] == "unchecked"
        for col in ("fetch_count", "fetched_at", "next_retry", "settings_fp", "written_value"):
            assert after[col] == before[col], col

    @pytest.mark.parametrize("path", ["update_now", "settings_changed"])
    def test_locked_field_is_never_fetched_or_written(self, path, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "plot", next_retry="2099-01-01",
            settings_fp="older settings",
        )
        tracker.set_locked("movie", _MOVIE_IDENTITY, "plot", True)
        tracker.commit()
        before = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        upd, fetch = self._scan(tracker, _young_movie(plot="Mine"), ("plot",),
                                tmdb=_tmdb_movie_response(plot="Fresh plot"),
                                reset=path == "update_now")
        after = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()

        assert not fetch.called and upd.call_count == 0
        assert after["last_reason"] == "locked"
        for col in ("fetch_count", "fetched_at", "next_retry", "settings_fp"):
            assert after[col] == before[col], col

    def test_unlocked_settled_field_is_checked_at_the_next_scan(self, tmp_path, kodi_stubs):
        from resources.lib.service.details import unlock_field

        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        # Settled: sampled under the current settings, nothing left to sample.
        tracker.record_field_fetch(
            "movie", _MOVIE_IDENTITY, "plot", next_retry=None, source="tmdb",
            settings_fp=_fp("plot"),
        )
        tracker.set_locked("movie", _MOVIE_IDENTITY, "plot", True)
        tracker.commit()
        old = _make_movie_item(plot="Scraper plot")
        old["premiered"] = "1995-01-01"
        tmdb = _tmdb_movie_response(plot="Fresh plot")

        # A bare lock flag off is not enough: the settled field stays put.
        tracker.set_locked("movie", _MOVIE_IDENTITY, "plot", False)
        tracker.commit()
        _upd, fetch = self._scan(tracker, old, ("plot",), tmdb=tmdb)
        assert not fetch.called

        tracker.set_locked("movie", _MOVIE_IDENTITY, "plot", True)
        tracker.commit()
        unlock_field(tracker, MOVIE, _MOVIE_IDENTITY, "plot")
        tracker.start_new_cycle()
        upd, fetch = self._scan(tracker, old, ("plot",), tmdb=tmdb)
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()

        assert fetch.called
        assert _written(upd, "plot") == "Fresh plot"
        assert row["settings_fp"] == _fp("plot") and row["last_reason"] == "updated"

    def test_restored_show_title_keeps_its_episode_locks(self, tmp_path, kodi_stubs):
        """A locked episode field stays locked after its show's title is
        restored, under the episode's key from the show's id."""
        from resources.lib.service.details import restore_field

        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("tvshow", "tmdb:99999", kodi_id=10, tmdb_id="99999")
        tracker.keep_original("tvshow", "tmdb:99999", "title", "Original Show")
        tracker.set_written_fp("tvshow", "tmdb:99999", "title", fingerprint("Test Show"))
        tracker.upsert_item("episode", "Test Show S01E01", kodi_id=100)
        tracker.set_locked("episode", "Test Show S01E01", "plot", True)
        tracker.commit()
        with patch("resources.lib.data.kodi.get_item_by_id",
                   return_value=_make_tvshow_item(title="Test Show")), \
                patch("resources.lib.data.kodi.update_item", return_value=True):
            assert restore_field(tracker, TVSHOW, 10, "tmdb:99999", "title") == "restored"

        episode = _make_episode_item(showtitle="Original Show")
        with patch("resources.lib.providers.tmdb.fetch_season",
                   return_value=[_tmdb_episode_data()]), \
                patch("resources.lib.data.kodi.update_item", return_value=True) as upd:
            set_kodi_shows({10: "99999"}, title="Original Show")
            run_scan(EPISODE, tracker, _libs(frozenset({"plot"})),
                     "k", _make_settings(), items=[episode],
                     reset=True)
        reason = tracker.get_field_status("episode", "tmdb:99999/S01E01", "plot")
        tracker.close()

        assert _written(upd, "plot") is None
        assert reason["last_reason"] == "locked"

    @pytest.mark.parametrize("path", ["update_now", "settings_changed"])
    def test_locked_field_beside_a_due_field_is_left_alone(self, path, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        for f in ("plot", "tagline"):
            tracker.record_field_fetch(
                "movie", _MOVIE_IDENTITY, f, next_retry="2099-01-01",
                settings_fp="older settings",
            )
        tracker.set_locked("movie", _MOVIE_IDENTITY, "plot", True)
        tracker.commit()
        before = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        upd, _f = self._scan(tracker, _young_movie(plot="Mine"),
                             ("plot", "tagline"),
                             tmdb=_tmdb_movie_response(plot="Fresh plot"),
                             reset=path == "update_now")
        row = tracker.get_field_status("movie", _MOVIE_IDENTITY, "plot")
        tracker.close()

        assert _written(upd, "plot") is None and _written(upd, "tagline") == "Wow"
        assert row["last_reason"] == "locked"
        for col in ("fetch_count", "fetched_at", "next_retry", "settings_fp"):
            assert row[col] == before[col], col

    def test_locked_after_reset_tracker_stays_locked(self, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.keep_original("movie", _MOVIE_IDENTITY, "plot", "Scraper plot")
        tracker.set_locked("movie", _MOVIE_IDENTITY, "plot", True)
        tracker.commit()
        tracker.clear_field_status()
        upd, _f = self._scan(tracker, _make_movie_item(plot="Scraper plot"), ("plot", "tagline"),
                             tmdb=_tmdb_movie_response(plot="Fresh plot"))
        keep = self._keep(tracker)
        reason = self._reason(tracker, "plot")
        tracker.close()

        assert _written(upd, "plot") is None
        assert (keep["plot"]["original"], keep["plot"]["has_original"],
                keep["plot"]["locked"]) == ("Scraper plot", True, True)
        assert reason == "locked"

    def test_locked_mpaa_skips_certification(self, tmp_path, kodi_stubs, monkeypatch):
        from resources.lib.engine.breaker import CircuitBreaker
        from resources.lib.engine.certchain import SiteGate

        calls = TestCertifications._fake_sites(monkeypatch, {"fsk": "12"})
        settings = TestCertifications._settings()
        gate = SiteGate(settings["cert_sites"], CircuitBreaker(), None, min_interval=0.0)
        item = _make_movie_item()
        item["mpaa"] = "Rated R"
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.set_locked("movie", _MOVIE_IDENTITY, "mpaa", True)
        tracker.commit()
        with patch("resources.lib.providers.tmdb.fetch_movie",
                   return_value=_tmdb_movie_response(certifications={"NL": "16"})), \
                patch("resources.lib.data.kodi.update_item", return_value=True) as upd, \
                patch("resources.lib.engine.scan._resolve_cert") as resolve:
            run_scan(MOVIE, tracker, _libs(frozenset({"mpaa", "plot"}), settings=settings), "k",
                     settings, items=[item], cert_gate=gate, reset=True)
        reason = self._reason(tracker, "mpaa")
        tracker.close()

        assert not resolve.called and calls == [] and gate.requests == 0
        assert _written(upd, "mpaa") is None
        assert reason == "locked"

    def test_own_value_after_reset_tracker_does_not_replace_the_original(
        self, tmp_path, kodi_stubs,
    ):
        tracker = _make_tracker(tmp_path)
        self._scan(tracker, _make_movie_item(plot="Scraper plot"), ("plot",),
                   tmdb=_tmdb_movie_response(plot="Fresh plot"))
        tracker.clear_field_status()
        tracker.start_new_cycle()
        upd, _f = self._scan(tracker, _make_movie_item(plot="Fresh plot"), ("plot",),
                             tmdb=_tmdb_movie_response(plot="Newer plot"))
        keep = self._keep(tracker)
        tracker.close()

        assert _written(upd, "plot") == "Newer plot"
        assert keep["plot"]["original"] == "Scraper plot"


# ---------------------------------------------------------------------------
# Per-library settings: each item is scanned with its own library's options
# ---------------------------------------------------------------------------


def _two_libraries(a_toggles, b_toggles, **a_overrides):
    from resources.lib.data.libraries import Library, LibraryConfig
    a = Library(path="smb://server/movies/", label="A", included=True, language="en-US",
                fallback_language="", toggles=frozenset(a_toggles), **a_overrides)
    b = Library(path="smb://server/films/", label="B", included=True, language="en-US",
                fallback_language="", toggles=frozenset(b_toggles))
    return LibraryConfig([a, b])


def _movie_under(folder, movie_id, tmdb_id, **kw):
    item = _make_movie_item(movie_id=movie_id, tmdb_id=tmdb_id, **kw)
    item["file"] = folder + "m{}.mkv".format(movie_id)
    item["uniqueid"] = {"tmdb": tmdb_id}
    return item


class TestPerLibrarySettings:
    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_items_use_their_own_library_fields(
        self, mock_fetch, mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response(plot="New plot", tagline="New tagline")
        items = [_movie_under("smb://server/movies/", 1, "1"),
                 _movie_under("smb://server/films/", 2, "2")]
        tracker = _make_tracker(tmp_path)
        run_scan(MOVIE, tracker, _two_libraries({"plots"}, {"taglines"}),
                 "key", _make_settings(), items=items)
        tracker.close()
        written = {c.args[0]: set(c.kwargs) for c in mock_update.call_args_list}
        assert written == {1: {"plot"}, 2: {"tagline"}}

    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_item_in_excluded_library_is_skipped_and_stamped(
        self, mock_fetch, tmp_path, kodi_stubs
    ):
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", _MOVIE_IDENTITY, kodi_id=1, tmdb_id="12345")
        tracker.update_last_seen("movie", _MOVIE_IDENTITY, "2020-01-01")
        tracker.commit()
        stats = run_scan(MOVIE, tracker, one_library({"plot"}, included=False),
                         "key", _make_settings(), items=[_make_movie_item()])
        row = tracker.get_item("movie", _MOVIE_IDENTITY)
        tracker.close()
        assert not mock_fetch.called
        assert stats["excluded"] == 1 and stats["unmatched"] == 0
        assert row["last_seen"] == date.today().isoformat()

    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_excluded_subfolder_is_skipped(self, mock_fetch, tmp_path, kodi_stubs):
        item = _make_movie_item()
        item["file"] = "smb://server/movies/kids/test.mkv"
        libs = one_library({"plot"}, subfolders=(
            {"path": "smb://server/movies/kids/", "enabled": False},))
        tracker = _make_tracker(tmp_path)
        stats = run_scan(MOVIE, tracker, libs,
                         "key", _make_settings(), items=[item])
        tracker.close()
        assert not mock_fetch.called
        assert stats["excluded"] == 1

    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_item_in_no_library_is_skipped(self, mock_fetch, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        stats = run_scan(MOVIE, tracker, one_library({"plot"}, path="smb://other/"),
                         "key", _make_settings(), items=[_make_movie_item()])
        row = tracker.get_item("movie", _MOVIE_IDENTITY)
        tracker.close()
        assert not mock_fetch.called
        assert stats["unmatched"] == 1 and stats["excluded"] == 0
        assert row is None

    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_library_with_no_fields_writes_nothing(self, mock_fetch, tmp_path, kodi_stubs):
        tracker = _make_tracker(tmp_path)
        stats = run_scan(MOVIE, tracker, one_library(set()),
                         "key", _make_settings(),
                         items=[_make_movie_item()])
        fs = tracker.get_field_status_map("movie", _MOVIE_IDENTITY)
        tracker.close()
        assert not mock_fetch.called
        assert fs == {}
        assert stats["skipped"] == 1

    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    @patch("resources.lib.providers.tmdb.resolve_id", return_value=None)
    def test_show_in_library_with_no_fields_is_not_looked_up(
        self, mock_resolve, mock_tmdb, mock_tvdb, tmp_path, kodi_stubs
    ):
        # An unchecked show is normally resolved even with nothing due; with
        # no fields switched on there is nothing to resolve it for.
        item = _make_tvshow_item()
        item["uniqueid"] = {"tvdb": "777"}
        identity = compute_identity(item, TVSHOW)
        tracker = _make_tracker(tmp_path)
        stats = run_scan(TVSHOW, tracker, one_library(set()),
                         "key", _make_settings(), items=[item])
        row = tracker.get_item("tvshow", identity)
        tracker.close()
        assert not (mock_resolve.called or mock_tmdb.called or mock_tvdb.called)
        assert row is None
        assert stats["skipped"] == 1

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tvdb.fetch_series")
    @patch("resources.lib.providers.tmdb.fetch_tvshow")
    def test_library_whose_providers_are_down_does_not_stop_the_pass(
        self, mock_tmdb, mock_tvdb, mock_update, tmp_path, kodi_stubs
    ):
        from resources.lib.data.libraries import Library, LibraryConfig
        a = Library(path="smb://server/a/", label="A", included=True, language="en-US",
                    fallback_language="", toggles=frozenset({"ratings"}))
        b = Library(path="smb://server/b/", label="B", included=True, language="en-US",
                    fallback_language="", toggles=frozenset({"plots"}), text_source_order=1)
        show_a = _make_tvshow_item(tmdb_id="1")
        show_a.update(tvshowid=1, file="smb://server/a/show/")
        show_a["uniqueid"] = {"tmdb": "1", "tvdb": "11"}
        show_b = _make_tvshow_item(tmdb_id="2")
        show_b.update(tvshowid=2, file="smb://server/b/show/")
        show_b["uniqueid"] = {"tmdb": "2", "tvdb": "22"}
        mock_tvdb.return_value = {"name": "Show", "overview": "TVDB plot", "names": []}
        tracker = _make_tracker(tmp_path)
        stats = run_scan(TVSHOW, tracker, LibraryConfig([a, b]), "k", _make_settings(),
                         items=[show_a, show_b], breaker=_tripped_breaker("tmdb"))
        fs_a = _fs(tracker, TVSHOW, show_a)
        fs_b = _fs(tracker, TVSHOW, show_b)
        tracker.close()
        assert stats["aborted"] is False
        assert stats["transient"] == 1 and stats["processed"] == 1
        assert fs_a == {}
        assert _count(fs_b, "plot") == 1
        assert mock_update.call_args.args[0] == 2
        assert _written(mock_update, "plot") == "TVDB plot"

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_fingerprint_changes_only_for_changed_library(
        self, mock_fetch, _mock_update, tmp_path, kodi_stubs
    ):
        mock_fetch.return_value = _tmdb_movie_response()
        items = [_movie_under("smb://server/movies/", 1, "1", rating=7.5),
                 _movie_under("smb://server/films/", 2, "2", rating=7.5)]
        for item in items:
            item["premiered"] = "2000-01-01"  # old: final after one sample
        tracker = _make_tracker(tmp_path)
        run_scan(MOVIE, tracker, _two_libraries({"ratings"}, {"ratings"}),
                 "key", _make_settings(), items=items)
        tracker.start_new_cycle()
        mock_fetch.reset_mock()
        run_scan(MOVIE, tracker, _two_libraries({"ratings"}, {"ratings"}, rating_source=2),
                 "key", _make_settings(), items=items)
        tracker.close()
        assert [c.args[0] for c in mock_fetch.call_args_list] == ["1"]

    @patch("resources.lib.data.kodi.update_item", return_value=True)
    @patch("resources.lib.providers.tmdb.fetch_movie")
    def test_reset_ignores_inclusion(self, mock_fetch, mock_update, tmp_path, kodi_stubs):
        mock_fetch.return_value = _tmdb_movie_response(plot="Fetched plot")
        tracker = _make_tracker(tmp_path)
        stats = run_scan(MOVIE, tracker, one_library({"plot"}, included=False),
                         "key", _make_settings(), items=[_make_movie_item()], reset=True)
        tracker.close()
        assert mock_fetch.called
        assert mock_update.call_args.kwargs == {"plot": "Fetched plot"}
        assert stats["excluded"] == 0

    def test_title_fingerprint_includes_title_mode(self):
        import json
        from resources.lib.engine.scan import settings_fingerprint as sfp
        for media in ("movie", "tvshow"):
            assert (sfp("title", {"title_mode": "original"}, "en-US", media)
                    != sfp("title", {"title_mode": "language"}, "en-US", media))
        assert (sfp("title", {"title_mode": "original"}, "en-US", "episode")
                == sfp("title", {"title_mode": "language"}, "en-US", "episode"))
        # The library-language mode keeps the fingerprint titles already have.
        assert sfp("title", {"title_mode": "language"}, "en-US", "movie") == json.dumps(
            {"fallback_language": "", "folder_language": "en-US"}, sort_keys=True)


class TestDuplicateBeforeLookup:
    """A library-event scan does not fetch a second Kodi entry of a file the
    tracker already follows under another listed id."""

    @patch("resources.lib.engine.scan.lookup_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.get_item_by_id")
    @patch("resources.lib.data.kodi.get_all_items")
    def test_new_items_skips_a_second_entry_of_a_known_file(
        self, mock_all, mock_by_id, mock_tmdb, mock_lookup, tmp_path, kodi_stubs
    ):
        kept = _make_movie_item(movie_id=10, tmdb_id="11")
        kept["file"] = "smb://server/movies/film.mkv"
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", compute_identity(kept, MOVIE), title="Film", kodi_id=10)
        tracker.commit()
        mock_all.return_value = [
            {"movieid": 10, "file": kept["file"], "uniqueid": {"tmdb": "11"}},
            {"movieid": 11, "file": kept["file"], "uniqueid": {"tmdb": "11"}},
        ]

        stats = run_scan(MOVIE, tracker, _kids_excluded(), "k",
                         _make_settings(), new_only=True)
        tracker.close()

        assert not mock_by_id.called
        assert stats["duplicate"] == 1 and stats["skipped"] == 1

    @patch("resources.lib.engine.scan.lookup_item")
    @patch("resources.lib.providers.tmdb.fetch_movie")
    @patch("resources.lib.engine.scan.get_item_by_id")
    @patch("resources.lib.data.kodi.get_all_items")
    def test_new_items_fetches_a_readded_item_with_the_same_file(
        self, mock_all, mock_by_id, mock_tmdb, mock_lookup, tmp_path, kodi_stubs
    ):
        from resources.lib.data.kodi import ITEM_GONE
        readded = _make_movie_item(movie_id=12, tmdb_id="11")
        readded["file"] = "smb://server/movies/film.mkv"
        tracker = _make_tracker(tmp_path)
        tracker.upsert_item("movie", compute_identity(readded, MOVIE), title="Film",
                            kodi_id=10)
        tracker.commit()
        # Kodi re-added the movie: id 10 is no longer listed.
        mock_all.return_value = [{"movieid": 12, "file": readded["file"],
                                  "uniqueid": {"tmdb": "11"}}]
        mock_by_id.side_effect = lambda mt, i, art=True: {12: readded}.get(i)
        mock_lookup.return_value = (ITEM_GONE, None)
        mock_tmdb.return_value = _tmdb_movie_response()

        stats = run_scan(MOVIE, tracker, _kids_excluded(), "k",
                         _make_settings(), new_only=True)
        tracker.close()

        assert [c.args[1] for c in mock_by_id.call_args_list] == [12]
        assert stats["duplicate"] == 0

    @patch("resources.lib.engine.scan.get_item_by_id")
    @patch("resources.lib.data.kodi.get_all_items")
    def test_new_items_fetches_the_second_episode_of_a_multi_episode_file(
        self, mock_all, mock_by_id, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.scan import _new_items
        tracker = _make_tracker(tmp_path)
        first = _make_episode_item()
        tracker.upsert_item("episode", _ep_key(first), title="E1",
                            kodi_id=20)
        tracker.commit()
        shared = "smb://server/tv/show/S01E01-E02.mkv"
        mock_all.return_value = [
            {"episodeid": 20, "file": shared, "season": 1, "episode": 1},
            {"episodeid": 21, "file": shared, "season": 1, "episode": 2},
        ]
        mock_by_id.side_effect = lambda mt, i, art=True: {"episodeid": i}
        stats = {"skipped": 0, "excluded": 0, "duplicate": 0}

        items = _new_items(tracker, EPISODE, False, _kids_excluded(), stats)
        tracker.close()

        assert [it["episodeid"] for it in items] == [21]
        assert stats["duplicate"] == 0

    @patch("resources.lib.engine.scan.get_item_by_id")
    @patch("resources.lib.data.kodi.get_all_items")
    def test_new_items_fetches_a_second_scrape_of_a_file_under_another_id(
        self, mock_all, mock_by_id, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.scan import _new_items
        tracker = _make_tracker(tmp_path)
        kept = _make_movie_item(movie_id=10, tmdb_id="11")
        tracker.upsert_item("movie", compute_identity(kept, MOVIE), title="Film", kodi_id=10)
        tracker.commit()
        shared = "smb://server/movies/film.mkv"
        mock_all.return_value = [
            {"movieid": 10, "file": shared, "uniqueid": {"tmdb": "11"}},
            {"movieid": 11, "file": shared, "uniqueid": {"tmdb": "99"}},
            {"movieid": 12, "file": shared, "uniqueid": {}},
        ]
        mock_by_id.side_effect = lambda mt, i, art=True: {"movieid": i}
        stats = {"skipped": 0, "excluded": 0, "duplicate": 0}

        items = _new_items(tracker, MOVIE, False, _kids_excluded(), stats)
        tracker.close()

        # Another id is another item; no id cannot be told apart here.
        assert [it["movieid"] for it in items] == [11, 12]
        assert stats["duplicate"] == 0

    @patch("resources.lib.engine.scan.get_item_by_id")
    @patch("resources.lib.data.kodi.get_all_items")
    def test_new_items_counts_an_excluded_duplicate_as_excluded(
        self, mock_all, mock_by_id, tmp_path, kodi_stubs
    ):
        from resources.lib.engine.scan import _new_items
        tracker = _make_tracker(tmp_path)
        kept = _make_movie_item(movie_id=10, tmdb_id="11")
        tracker.upsert_item("movie", compute_identity(kept, MOVIE), title="Film", kodi_id=10)
        tracker.commit()
        shared = "smb://server/kids/film.mkv"
        mock_all.return_value = [
            {"movieid": 10, "file": shared, "uniqueid": {"tmdb": "11"}},
            {"movieid": 11, "file": shared, "uniqueid": {"tmdb": "11"}},
        ]
        stats = {"skipped": 0, "excluded": 0, "duplicate": 0}

        assert _new_items(tracker, MOVIE, False, _kids_excluded(), stats) == []
        tracker.close()

        assert stats["excluded"] == 1 and stats["duplicate"] == 0


# ---------------------------------------------------------------------------
# Episode keys under the show's id, and a show's newest episode date
# ---------------------------------------------------------------------------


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
