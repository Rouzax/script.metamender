"""Tests for the script.module.imdbratings adapter."""
from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import pytest

from resources.lib.providers import imdb_ratings
from resources.lib.utils import TransientProviderError


@pytest.fixture(autouse=True)
def _reset_warning_flag() -> None:
    imdb_ratings._unavailable_logged = False


def test_prepare_false_before_first_load(imdbratings_stub: MagicMock) -> None:
    imdbratings_stub.dataset_date.return_value = None
    assert imdb_ratings.prepare(lambda: False) is False


def test_prepare_true_after_load(imdbratings_stub: MagicMock) -> None:
    imdbratings_stub.dataset_date.return_value = "Tue, 03 Nov 2026 07:00:00 GMT"
    assert imdb_ratings.prepare(lambda: False) is True


def test_prepare_passes_abort(imdbratings_stub: MagicMock) -> None:
    def abort() -> bool:
        return False

    imdbratings_stub.dataset_date.return_value = "x"
    imdb_ratings.prepare(abort)
    imdbratings_stub.refresh.assert_called_once_with(abort=abort)


def test_prepare_refresh_error_falls_back_to_dataset(imdbratings_stub: MagicMock) -> None:
    imdbratings_stub.refresh.side_effect = RuntimeError("boom")
    imdbratings_stub.dataset_date.return_value = "old"
    with patch.object(imdb_ratings, "log") as log:
        assert imdb_ratings.prepare(lambda: False) is True
    log.exception.assert_called_once()
    assert log.exception.call_args.kwargs["event"] == "imdb_ratings.refresh_failed"
    imdbratings_stub.dataset_date.return_value = None
    assert imdb_ratings.prepare(lambda: False) is False


def test_imdb_prepare_logs_start_and_end(imdbratings_stub: MagicMock) -> None:
    imdbratings_stub.dataset_date.return_value = "x"
    with patch.object(imdb_ratings, "log") as log:
        imdb_ratings.prepare(lambda: False)
    calls = [c.kwargs for c in log.info.call_args_list]
    assert [c["event"] for c in calls] == ["imdb.prepare", "imdb.prepare"]
    assert [c["phase"] for c in calls] == ["start", "end"]
    assert calls[1]["outcome"] == "success" and "duration_ms" in calls[1]

    imdbratings_stub.refresh.side_effect = RuntimeError("boom")
    with patch.object(imdb_ratings, "log") as log:
        imdb_ratings.prepare(lambda: False)
    assert log.info.call_args_list[-1].kwargs["outcome"] == "error"


def test_prepare_outcome_is_error_when_dataset_date_raises(
        imdbratings_stub: MagicMock) -> None:
    imdbratings_stub.dataset_date.side_effect = RuntimeError("store gone")
    with patch.object(imdb_ratings, "log") as log, pytest.raises(RuntimeError):
        imdb_ratings.prepare(lambda: False)
    assert log.info.call_args_list[-1].kwargs["outcome"] == "error"


def test_imdb_prepare_without_the_module_is_skipped() -> None:
    with patch.object(imdb_ratings, "_module", return_value=None), \
            patch.object(imdb_ratings, "log") as log:
        assert imdb_ratings.prepare(lambda: False) is False
    assert log.info.call_args_list[-1].kwargs["outcome"] == "skipped"


def test_lookup_absent_is_none(imdbratings_stub: MagicMock) -> None:
    imdbratings_stub.lookup.return_value = None
    assert imdb_ratings.lookup("tt0000001") is None
    imdbratings_stub.lookup.assert_called_once_with("tt0000001")
    imdbratings_stub.dataset_date.assert_not_called()


def test_lookup_store_error_is_transient(imdbratings_stub: MagicMock) -> None:
    imdbratings_stub.lookup.side_effect = imdbratings_stub.StoreError("no dataset loaded yet")
    with pytest.raises(TransientProviderError):
        imdb_ratings.lookup("tt0000001")


def test_lookup_returns_rating_and_votes(imdbratings_stub: MagicMock) -> None:
    imdbratings_stub.lookup.return_value = (7.4, 1234)
    assert imdb_ratings.lookup("tt0000001") == (7.4, 1234)
    imdbratings_stub.dataset_date.assert_not_called()


def test_lookup_never_updates_the_store(imdbratings_stub: MagicMock) -> None:
    """A lookup inside a scan must not start a download it cannot abort."""
    imdbratings_stub.lookup.return_value = (7.4, 1234)
    imdb_ratings.lookup("tt0000001")
    imdbratings_stub.get_rating.assert_not_called()
    imdbratings_stub.refresh.assert_not_called()


@pytest.fixture
def module_1_0(imdbratings_stub: MagicMock) -> MagicMock:
    """The module before 1.1.0: no lookup() and no StoreError."""
    del imdbratings_stub.lookup
    del imdbratings_stub.StoreError
    return imdbratings_stub


def test_module_1_0_returns_rating_and_votes(module_1_0: MagicMock) -> None:
    module_1_0.get_rating.return_value = (7.4, 1234)
    assert imdb_ratings.lookup("tt0000001") == (7.4, 1234)
    module_1_0.dataset_date.assert_not_called()


def test_module_1_0_absent_is_none_while_loaded(module_1_0: MagicMock) -> None:
    module_1_0.get_rating.return_value = None
    module_1_0.dataset_date.return_value = "loaded"
    assert imdb_ratings.lookup("tt0000001") is None


def test_module_1_0_unloaded_store_is_transient(module_1_0: MagicMock) -> None:
    """1.0.0 answers None for a store error too; an unloaded store must not read as 'no rating'."""
    module_1_0.get_rating.return_value = None
    module_1_0.dataset_date.return_value = None
    with pytest.raises(TransientProviderError):
        imdb_ratings.lookup("tt0000001")


def test_module_missing_is_unavailable_not_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "imdbratings", None)
    with patch.object(imdb_ratings, "log") as log:
        assert imdb_ratings.prepare(lambda: False) is False
        assert imdb_ratings.prepare(lambda: False) is False
    log.warning.assert_called_once()
    assert log.warning.call_args.kwargs["event"] == "imdb_ratings.unavailable"
    with pytest.raises(TransientProviderError):
        imdb_ratings.lookup("tt0000001")
