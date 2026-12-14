"""Pytest configuration with Kodi API stubs."""
from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Any, Dict, Generator
from unittest.mock import MagicMock

import pytest

if TYPE_CHECKING:
    from resources.lib.data.libraries import LibraryConfig


# ---------------------------------------------------------------------------
# Kodi module stubs - must be injected before any addon code is imported
# ---------------------------------------------------------------------------

def _make_xbmc_stub() -> MagicMock:
    stub = MagicMock()
    stub.LOGDEBUG = 0
    stub.LOGINFO = 1
    stub.LOGWARNING = 3
    stub.LOGERROR = 4
    stub.LOGFATAL = 6
    stub.log = MagicMock()
    stub.executeJSONRPC = MagicMock(return_value="{}")
    stub.getCondVisibility = MagicMock(return_value=False)
    # Nobody at the remote for an hour: no browse hold unless a test says so.
    stub.getGlobalIdleTime = MagicMock(return_value=3600)
    stub.Monitor = MagicMock

    class FakeMonitor:
        def abortRequested(self) -> bool:
            return False
        def waitForAbort(self, timeout: float = 0) -> bool:
            return False
        def onScanFinished(self, library: str) -> None:
            pass
        def onCleanFinished(self, library: str) -> None:
            pass

    stub.Monitor = FakeMonitor
    return stub


def _make_xbmcaddon_stub() -> MagicMock:
    _project_root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _addon_info = {"id": "script.metamender", "path": _project_root_dir}

    stub = MagicMock()
    addon_mock = MagicMock()
    addon_mock.getSetting = MagicMock(return_value="")
    addon_mock.getAddonInfo = MagicMock(
        side_effect=lambda key: _addon_info.get(key, "script.metamender")
    )
    addon_mock.getLocalizedString = MagicMock(return_value="")
    stub.Addon = MagicMock(return_value=addon_mock)
    return stub


def _make_xbmcgui_stub() -> MagicMock:
    stub = MagicMock()
    dialog_mock = MagicMock()
    dialog_mock.notification = MagicMock()
    stub.Dialog = MagicMock(return_value=dialog_mock)
    # Names tests monkeypatch are set here, not created on first access:
    # pytest 9.2 undoes a monkeypatch of a name the stub did not hold by
    # deleting it, and a mock answers a deleted name with AttributeError for
    # every later test.
    stub.Window = MagicMock()
    stub.DialogProgressBG = MagicMock()
    return stub


def _listdir(path: str) -> Any:
    """xbmcvfs.listdir shape: (directory names, file names)."""
    entries = sorted(os.listdir(path))
    dirs = [e for e in entries if os.path.isdir(os.path.join(path, e))]
    files = [e for e in entries if not os.path.isdir(os.path.join(path, e))]
    return dirs, files


def _make_xbmcvfs_stub(tmp_path: str) -> MagicMock:
    stub = MagicMock()
    stub.translatePath = MagicMock(side_effect=lambda p: os.path.join(
        tmp_path, p.replace("special://profile/addon_data/", "")
    ))
    stub.exists = MagicMock(side_effect=lambda p: os.path.exists(p))
    stub.mkdirs = MagicMock(side_effect=lambda p: os.makedirs(p, exist_ok=True))
    stub.delete = MagicMock(side_effect=lambda p: os.remove(p) if os.path.exists(p) else None)
    stub.rename = MagicMock(side_effect=lambda s, d: os.rename(s, d))
    stub.listdir = MagicMock(side_effect=_listdir)
    stat_mock = MagicMock()
    stat_mock.st_size = MagicMock(return_value=0)
    stub.Stat = MagicMock(return_value=stat_mock)
    return stub


# Inject stubs before addon imports
_xbmc = _make_xbmc_stub()
_xbmcaddon = _make_xbmcaddon_stub()
_xbmcgui = _make_xbmcgui_stub()

sys.modules.setdefault("xbmc", _xbmc)
sys.modules.setdefault("xbmcaddon", _xbmcaddon)
sys.modules.setdefault("xbmcgui", _xbmcgui)
sys.modules.setdefault("xbmcvfs", MagicMock())
# script.module.imdbratings is a Kodi add-on module, not installed under pytest.
# The default stand-in reads as a store that is not loaded and has no ratings,
# so a test that needs a loaded store must say so (see imdbratings_stub).
# StoreError must be a real exception class: a MagicMock attribute cannot be
# named in an except clause.


class _StoreError(Exception):
    """Stand-in for imdbratings.StoreError."""


_imdbratings = MagicMock()
_imdbratings.StoreError = _StoreError
_imdbratings.dataset_date.return_value = None
_imdbratings.lookup.side_effect = _StoreError("no dataset loaded yet")
sys.modules.setdefault("imdbratings", _imdbratings)

# Add project root to path so `resources.lib` resolves
_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)


@pytest.fixture
def kodi_stubs(tmp_path: Any) -> Generator[Dict[str, MagicMock], None, None]:
    """Provide fresh Kodi stubs with tmp_path-backed xbmcvfs.

    The xbmc stub is shared by every test on a worker, so a JSON-RPC answer
    a test installs is put back afterwards: left in place, it answers the
    next test's calls."""
    xbmcvfs = _make_xbmcvfs_stub(str(tmp_path))
    sys.modules["xbmcvfs"] = xbmcvfs
    json_rpc = _xbmc.executeJSONRPC
    try:
        yield {
            "xbmc": _xbmc,
            "xbmcaddon": _xbmcaddon,
            "xbmcgui": _xbmcgui,
            "xbmcvfs": xbmcvfs,
        }
    finally:
        _xbmc.executeJSONRPC = json_rpc
        sys.modules["xbmcvfs"] = MagicMock()


@pytest.fixture
def settings_mock() -> Generator[MagicMock, None, None]:
    """Mock addon settings. Set return values via .side_effect or .return_value."""
    addon_mock = _xbmcaddon.Addon.return_value
    original = addon_mock.getSetting.side_effect
    yield addon_mock.getSetting
    addon_mock.getSetting.side_effect = original


@pytest.fixture
def imdbratings_stub() -> Generator[MagicMock, None, None]:
    """A fresh stand-in for script.module.imdbratings, restored on teardown."""
    stub = MagicMock()
    stub.StoreError = _StoreError
    previous = sys.modules.get("imdbratings")
    sys.modules["imdbratings"] = stub
    yield stub
    if previous is None:
        sys.modules.pop("imdbratings", None)
    else:
        sys.modules["imdbratings"] = previous


# Covers every file path the scan tests use.
ONE_LIBRARY_PATH = "smb://"


def one_library(fields: set[str] | frozenset[str], **overrides: Any) -> LibraryConfig:
    """A LibraryConfig with one included library covering every test path,
    language en-US and no fallback. ``fields`` are Kodi field names as the
    scan manages them ("main_title" for a show's or movie's title); they must
    be exactly the fields of some set of toggles. ``overrides`` set any other
    Library attribute."""
    from resources.lib.data.libraries import FIELD_TOGGLES, Library, LibraryConfig

    wanted = frozenset(fields)
    toggles = frozenset(name for name, own in FIELD_TOGGLES.items() if own <= wanted)
    covered = frozenset().union(*(FIELD_TOGGLES[t] for t in toggles))
    if covered != wanted:
        raise ValueError("no toggles give exactly the fields {}".format(sorted(wanted)))
    values: dict[str, Any] = {
        "path": ONE_LIBRARY_PATH,
        "label": "Test",
        "included": True,
        "language": "en-US",
        "fallback_language": "",
        "toggles": toggles,
    }
    values.update(overrides)
    return LibraryConfig([Library(**values)])


class KodiShows:
    """Stands in for kodi.get_show_ids (and an empty kodi.newest_episode_dates)
    in scan tests: the shows Kodi lists, by tvshowid. Season and episode
    passes read their shows' contexts from it (engine/showkeys.py)."""

    def __init__(self) -> None:
        self.shows: dict[int, dict[str, Any]] = {}
        self.calls: list[int | None] = []

    def set(self, ids: Any, title: str = "Test Show", premiered: str = "") -> None:
        """List these shows. A value is the show's TMDB id ("" or None for
        none) or its whole uniqueid map."""
        self.shows = {
            int(tvshowid): {
                "uniqueid": dict(value) if isinstance(value, dict)
                else ({"tmdb": str(value)} if value else {}),
                "title": title,
                "premiered": premiered,
            }
            for tvshowid, value in ids.items()
        }

    def __call__(self, tvshowid: int | None = None) -> dict[int, dict[str, Any]]:
        self.calls.append(tvshowid)
        if tvshowid is None:
            return {k: dict(v) for k, v in self.shows.items()}
        return {tvshowid: dict(self.shows[tvshowid])} if tvshowid in self.shows else {}


# The listing the kodi_shows fixture installs; module level so a test can
# set it without taking the fixture.
KODI_SHOWS = KodiShows()


def set_kodi_shows(ids: Any, title: str = "Test Show", premiered: str = "") -> None:
    """The shows the kodi_shows fixture lists (KodiShows.set)."""
    KODI_SHOWS.set(ids, title, premiered)


@pytest.fixture
def kodi_shows(monkeypatch: pytest.MonkeyPatch) -> KodiShows:
    """Kodi lists show 10 ("Test Show", no ids) unless the test sets other
    shows (set_kodi_shows), and no episode dates.

    The fakes go on monkeypatch's undo stack, not a ``patch`` context: a test
    that monkeypatches the same names on top is then undone first. With two
    separate undo mechanisms the outer one restores the fake, which then
    answers every later test on the worker."""
    from resources.lib.data import kodi

    KODI_SHOWS.set({10: ""})
    KODI_SHOWS.calls = []
    monkeypatch.setattr(kodi, "get_show_ids", MagicMock(side_effect=KODI_SHOWS))
    monkeypatch.setattr(kodi, "newest_episode_dates", MagicMock(return_value={}))
    return KODI_SHOWS


class HomeWindow:
    """A xbmcgui.Window stand-in that only keeps string properties."""

    def __init__(self) -> None:
        self.props: dict[str, str] = {}

    def getProperty(self, name: str) -> str:
        return self.props.get(name, "")

    def setProperty(self, name: str, value: str) -> None:
        self.props[name] = value

    def clearProperty(self, name: str) -> None:
        self.props.pop(name, None)
