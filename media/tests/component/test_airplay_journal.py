"""The journal entry, on a stand-in for journald's socket (never this machine's journal)."""

import logging
import shutil
import socket
import tempfile
from pathlib import Path

import pytest

from couchloom_media.airplay_log import AirPlayLog, to_journal


@pytest.fixture
def journald():
    folder = Path(tempfile.mkdtemp(prefix="cl-journal-", dir="/tmp"))  # socket paths are short
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:
        server.bind(str(folder / "socket"))
        server.settimeout(5)
        yield server, folder / "socket"
    shutil.rmtree(folder)


def test_an_entry_has_its_own_tag(journald):
    server, path = journald
    assert to_journal("UxPlay ended", True, path) and to_journal("UxPlay started", False, path)
    ended = server.recv(4096).decode().splitlines()
    assert ended == ["SYSLOG_IDENTIFIER=couchloom-uxplay", "PRIORITY=4", "MESSAGE=UxPlay ended"]
    assert "PRIORITY=6" in server.recv(4096).decode()


def test_without_a_journal_the_receivers_own_log_has_it(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    log = AirPlayLog(journal=lambda text, warning: to_journal(text, warning, tmp_path / "none"))
    log.note("UxPlay started")
    log.note("UxPlay ended", warning=True)
    assert [(r.levelname, r.message) for r in caplog.records] == [
        ("INFO", "AirPlay: UxPlay started"),
        ("WARNING", "AirPlay: UxPlay ended"),
    ]
