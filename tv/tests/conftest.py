"""Shared test set-up. Run through `tools/tv-run.sh python -m pytest tests/<level>` (private HOME,
XDG dirs and D-Bus session, offscreen Qt), so nothing of the machine's own session is touched.

The levels: `unit` (pure logic, in memory), `component` (the model on a real local socket against
a fake receiver, the app offscreen on KDE Bigscreen UI) and `integration` (the model and the app
against the real couchloom-castd process). `tools/ci-tests.sh LEVEL` runs one of them."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

TV = Path(__file__).resolve().parents[1]
PROTOCOL_FIXTURES = TV.parent / "protocol" / "fixtures"
sys.path.insert(0, str(TV / "src"))
os.environ["COUCHLOOM_CAST_TEST"] = "1"
os.environ["TZ"] = "UTC"  # the fixtures' times are UTC; the tests' answers must not depend on the machine
time.tzset()
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_FORCE_STDERR_LOGGING", "1")


def pytest_configure(config):
    # Under tools/tv-run.sh, temporary files go into the run's private folder (removed after).
    private = os.environ.get("COUCHLOOM_CAST_PRIVATE")
    if private and config.option.basetemp is None:
        config.option.basetemp = str(Path(private) / "t")


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication(["couchloom-cast-tests"])
    yield app


def owner_snapshot() -> dict:
    """The protocol's owner snapshot fixture (Living Room TV, Alpine Light playing)."""
    snap = json.loads((PROTOCOL_FIXTURES / "household-owner.json").read_text(encoding="utf-8"))
    snap.pop("_comment", None)
    return snap


def pump(seconds: float = 0.05, until=None) -> bool:
    """Run the event loop for `seconds`, or until `until()` is true; returns whether it was."""
    from PySide6.QtCore import QCoreApplication

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.005)
    return bool(until()) if until is not None else True


@pytest.fixture
def wait():
    return pump
