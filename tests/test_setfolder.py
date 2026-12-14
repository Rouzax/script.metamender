from __future__ import annotations

from unittest.mock import MagicMock

from resources.lib.data import setfolder
from resources.lib.data.setfolder import SetFolders, legal_name


def test_legal_name_matches_kodi():
    assert legal_name('Star Wars: Saga') == 'Star Wars_ Saga'
    assert legal_name('What? "Now" <x>|y*') == 'What_ _Now_ _x__y_'
    assert legal_name('Ocean...  ') == 'Ocean'


def _share(kodi_stubs, *present, monkeypatch):
    """A share holding the folders ``present`` (full paths with a trailing
    separator): exists answers for them, listdir lists the root's."""
    monkeypatch.setattr(setfolder, "xbmcvfs", kodi_stubs["xbmcvfs"])
    vfs = kodi_stubs["xbmcvfs"]
    vfs.exists = MagicMock(side_effect=lambda p: p in present)

    def listdir(path):
        dirs = [p[len(path):].rstrip("/\\") for p in present if p.startswith(path)]
        return [d for d in dirs if d and "/" not in d and "\\" not in d], []
    vfs.listdir = MagicMock(side_effect=listdir)
    return vfs


def test_first_existing_name(kodi_stubs, monkeypatch):
    _share(kodi_stubs, "smb://nas/sets/Alien Collection/", monkeypatch=monkeypatch)
    names = ["Alien - Filmreihe", "Alien Collection"]
    assert SetFolders("smb://nas/sets").first(names) == "Alien Collection"
    assert SetFolders("smb://nas/sets/").first(names) == "Alien Collection"


def test_uses_legal_name(kodi_stubs, monkeypatch):
    _share(kodi_stubs, "smb://nas/sets/Star Wars_ Saga/", monkeypatch=monkeypatch)
    assert SetFolders("smb://nas/sets/").first(["Star Wars: Saga"]) == "Star Wars: Saga"


def test_none(kodi_stubs, monkeypatch):
    vfs = _share(kodi_stubs, monkeypatch=monkeypatch)
    assert SetFolders("").first(["Alien Collection"]) is None
    assert SetFolders("smb://nas/sets").first([]) is None
    assert SetFolders("smb://nas/sets").first(["Alien Collection"]) is None
    vfs.listdir = MagicMock(side_effect=OSError("down"))
    vfs.exists = MagicMock(side_effect=OSError("down"))
    assert SetFolders("smb://nas/sets").first(["Alien Collection"]) is None


def test_windows_root_joins_with_backslashes(kodi_stubs, monkeypatch):
    _share(kodi_stubs, "D:\\Sets\\Star Wars_ Saga\\", monkeypatch=monkeypatch)
    assert SetFolders("D:\\Sets\\").first(["Star Wars: Saga"]) == "Star Wars: Saga"
    assert SetFolders("D:\\Sets").first(["Star Wars: Saga"]) == "Star Wars: Saga"


def test_mixed_root_joins_with_slashes(kodi_stubs, monkeypatch):
    _share(kodi_stubs, "smb://nas/a\\b/Alien Collection/", monkeypatch=monkeypatch)
    assert SetFolders("smb://nas/a\\b/").first(["Alien Collection"]) == "Alien Collection"


def test_set_folders_lists_the_root_once(kodi_stubs, monkeypatch):
    vfs = _share(kodi_stubs, "smb://nas/sets/Alien Collection/", monkeypatch=monkeypatch)
    folders = SetFolders("smb://nas/sets/")
    assert folders.first(["Alien - Filmreihe", "Alien Collection"]) == "Alien Collection"
    assert folders.first(["Toy Story Collection"]) is None
    assert vfs.listdir.call_count == 1
    assert vfs.exists.call_count == 0


def test_set_folders_case_only_match_asks_the_share(kodi_stubs, monkeypatch):
    """A share that ignores case (SMB, Windows) finds "Alien Collection" in
    a folder listed as "alien collection": the share answers, once."""
    vfs = _share(kodi_stubs, "smb://nas/sets/alien collection/", monkeypatch=monkeypatch)
    vfs.exists = MagicMock(return_value=True)
    folders = SetFolders("smb://nas/sets/")
    assert folders.first(["Alien Collection"]) == "Alien Collection"
    assert folders.first(["Alien Collection"]) == "Alien Collection"
    assert vfs.exists.call_count == 1
    vfs.exists.assert_called_once_with("smb://nas/sets/Alien Collection/")
    vfs.exists = MagicMock(return_value=False)
    assert SetFolders("smb://nas/sets/").first(["Alien Collection"]) is None


def test_failed_listing_asks_each_name_once(kodi_stubs, monkeypatch):
    vfs = _share(kodi_stubs, "smb://nas/sets/Alien Collection/", monkeypatch=monkeypatch)
    vfs.listdir = MagicMock(side_effect=OSError("down"))
    log = MagicMock()
    monkeypatch.setattr(setfolder, "log", log)
    folders = SetFolders("smb://nas/sets/")
    assert folders.first(["Alien - Filmreihe", "Alien Collection"]) == "Alien Collection"
    assert folders.first(["Alien - Filmreihe", "Alien Collection"]) == "Alien Collection"
    assert vfs.listdir.call_count == 1
    assert vfs.exists.call_count == 2
    assert [c.kwargs["event"] for c in log.exception.call_args_list] == ["setfolder.list_failed"]
