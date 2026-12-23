"""Where the debug log goes: the per-scan file, or the activity log between scans."""
from __future__ import annotations

import os

import pytest

from resources.lib import utils
from resources.lib.utils import StructuredLogger


@pytest.fixture
def vfs(kodi_stubs, monkeypatch):
    # utils binds xbmcvfs at import, so the tmp_path-backed stub is set there.
    monkeypatch.setattr(utils, "xbmcvfs", kodi_stubs["xbmcvfs"])


@pytest.fixture
def log_dir(vfs, tmp_path):
    StructuredLogger.reconfigure(debug_enabled=True)
    yield os.path.join(str(tmp_path), "script.metamender", "logs")
    StructuredLogger.shutdown()


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def test_debug_outside_a_scan_goes_to_the_activity_log(log_dir):
    StructuredLogger("setup").debug("Wizard opened", step="key")
    text = _read(os.path.join(log_dir, "metamender.log"))
    assert "Wizard opened" in text and "step=key" in text and "[DEBUG]" in text


def test_info_outside_a_scan_also_reaches_the_activity_log(log_dir):
    StructuredLogger("setup").info("Setup saved", event="setup.finish")
    assert "Setup saved" in _read(os.path.join(log_dir, "metamender.log"))


def test_a_scan_log_takes_the_lines_while_it_is_open(log_dir):
    path = StructuredLogger.start_scan_log()
    StructuredLogger("scan").debug("Inside the scan")
    StructuredLogger.stop_scan_log()
    assert path and "Inside the scan" in _read(path)
    assert not os.path.exists(os.path.join(log_dir, "metamender.log"))


def test_nothing_is_written_with_debug_logging_off(vfs, tmp_path):
    StructuredLogger.reconfigure(debug_enabled=False)
    StructuredLogger("setup").debug("Hidden")
    StructuredLogger.shutdown()
    assert not os.path.exists(os.path.join(str(tmp_path), "script.metamender", "logs"))


def test_activity_log_rotates_at_its_size_limit(log_dir):
    active = os.path.join(log_dir, "metamender.log")
    with open(active, "w", encoding="utf-8") as handle:
        handle.write("x" * (600 * 1024))
    StructuredLogger("setup").debug("After rotation")
    assert "After rotation" in _read(active)
    assert os.path.getsize(os.path.join(log_dir, "metamender.1.log")) == 600 * 1024


def test_old_rotations_beyond_three_are_dropped(log_dir):
    for n in (1, 2, 3):
        with open(os.path.join(log_dir, "metamender.{}.log".format(n)), "w") as handle:
            handle.write(str(n))
    with open(os.path.join(log_dir, "metamender.log"), "w") as handle:
        handle.write("x" * (600 * 1024))
    StructuredLogger("setup").debug("Newest")
    names = sorted(os.listdir(log_dir))
    assert names == ["metamender.1.log", "metamender.2.log", "metamender.3.log",
                     "metamender.log"]
    assert _read(os.path.join(log_dir, "metamender.3.log")) == "2"


def test_scan_log_cleanup_keeps_the_activity_log(log_dir):
    from datetime import datetime, timedelta

    for hours in range(1, 13):
        stamp = (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d_%H%M%S")
        name = "metamender_{}.log".format(stamp)
        with open(os.path.join(log_dir, name), "w") as handle:
            handle.write("old")
    for name in ("metamender.log", "metamender.1.log"):
        with open(os.path.join(log_dir, name), "w") as handle:
            handle.write("activity")
    StructuredLogger.start_scan_log()
    StructuredLogger.stop_scan_log()
    names = os.listdir(log_dir)
    assert "metamender.log" in names and "metamender.1.log" in names
    assert len([n for n in names if n.startswith("metamender_")]) == 13


def test_url_credentials_are_redacted():
    line = utils._redact("file_path=smb://kodi:s3cret@nas/Series/x.mkv, other=nfs://h/x")
    assert "s3cret" not in line and "kodi:" not in line
    assert "smb://***@nas/Series/x.mkv" in line and "nfs://h/x" in line


def test_display_path_drops_credentials():
    assert utils.display_path("smb://kodi:s3cret@nas/Series/") == "smb://nas/Series/"
    assert utils.display_path("smb://user@nas/Series/") == "smb://nas/Series/"
    assert utils.display_path("/mnt/media/Series/") == "/mnt/media/Series/"


_RAR = "rar://smb%3a%2f%2fkodi%3as3cret%40nas%2fMovies%2ffilm.rar/film.mkv"
_MULTI = ("multipath://smb%3a%2f%2fkodi%3as3cret%40nas%2fA%2f/"
          "nfs%3a%2f%2fnas%2fB%2f/smb%3a%2f%2fOTHER%40nas%2fC%2f/")
# A path inside an archive inside a multipath source is encoded twice.
_NESTED = "multipath://rar%3a%2f%2fsmb%253a%252f%252fkodi%253as3cret%2540nas%252fx.rar%2f/"


def test_encoded_url_credentials_are_redacted():
    line = utils._redact("file_path=" + _RAR + ", source=" + _MULTI + ", n=" + _NESTED)
    assert "s3cret" not in line and "kodi" not in line and "OTHER" not in line
    assert "rar://smb%3a%2f%2f***%40nas%2fMovies%2ffilm.rar/film.mkv" in line
    assert "nfs%3a%2f%2fnas%2fB%2f" in line
    assert "%252f%252f***%2540nas" in line


def test_encoded_password_with_slash_and_at_is_redacted():
    # A / or @ in the password is encoded one level deeper than the URL's own.
    one = "rar://smb%3a%2f%2fkodi%3apa%252fss%2540wd%40nas%2fx.rar/x.mkv"
    two = ("multipath://rar%3a%2f%2fsmb%253a%252f%252fkodi%253apa%25252fss"
           "%252540wd%2540nas%252fx.rar%2f/")
    for path in (one, two):
        assert "wd" not in utils._redact(path) and "kodi" not in utils._redact(path)
        assert "wd" not in utils.display_path(path) and "kodi" not in utils.display_path(path)
    assert utils.display_path(one) == "rar://smb%3a%2f%2fnas%2fx.rar/x.mkv"
    assert utils.display_path(two) == "multipath://rar%3a%2f%2fsmb%253a%252f%252fnas%252fx.rar%2f/"


def test_display_path_drops_encoded_credentials():
    assert utils.display_path(_RAR) == "rar://smb%3a%2f%2fnas%2fMovies%2ffilm.rar/film.mkv"
    shown = utils.display_path(_MULTI)
    assert "s3cret" not in shown and "OTHER" not in shown
    assert shown.startswith("multipath://smb%3a%2f%2fnas%2fA%2f/nfs%3a%2f%2fnas%2fB%2f/")
    assert "s3cret" not in utils.display_path(_NESTED)
    # An encoded @ in a file name after the host is not a credential.
    plain = "rar://smb%3a%2f%2fnas%2fa%40b.rar/x.mkv"
    assert utils.display_path(plain) == plain


def test_scan_logs_kept_seven_days_max_thirty(log_dir):
    from datetime import datetime, timedelta

    now = datetime.now()

    def make(moment):
        name = "metamender_{}.log".format(moment.strftime("%Y-%m-%d_%H%M%S"))
        with open(os.path.join(log_dir, name), "w") as handle:
            handle.write("x")
        return name

    old = make(now - timedelta(days=8))
    recent = make(now - timedelta(days=6))
    StructuredLogger.start_scan_log()
    StructuredLogger.stop_scan_log()
    names = os.listdir(log_dir)
    assert old not in names and recent in names

    for hours in range(1, 41):
        make(now - timedelta(hours=hours, minutes=30))
    StructuredLogger.start_scan_log()
    StructuredLogger.stop_scan_log()
    scan_logs = [n for n in os.listdir(log_dir) if n.startswith("metamender_")]
    assert len(scan_logs) == 30
