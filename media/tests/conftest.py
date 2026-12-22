"""Shared by the three levels (``unit``, ``component``, ``integration``).

Every test gets a private HOME, XDG folders and runtime folder (from the adapters' shared
fixtures). The system bus address points at a socket that does not exist, so nothing here can
reach the machine's Avahi or any other system service; the AirPlay tests that need a bus start
a private ``dbus-daemon`` and point the address at it.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
from couchloom_adapters.testing.pytest_fixtures import *  # noqa: F403


@pytest.fixture(autouse=True)
def no_system_bus(tmp_path, monkeypatch):
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", f"unix:path={tmp_path}/no-system-bus")


@pytest.fixture
def run_dir():
    """A short folder for unix sockets (paths are limited to about 100 bytes)."""
    path = Path(tempfile.mkdtemp(prefix="cl-mpv-", dir="/tmp" if sys.platform == "darwin" else None))
    yield path / "run"
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def stub_binary(tmp_path) -> Callable[[str, str], Path]:
    """``stub_binary(name, python_source)``: an executable Python script in ``tmp_path/bin``."""
    folder = tmp_path / "bin"

    def make(name: str, source: str) -> Path:
        folder.mkdir(exist_ok=True)
        script = folder / name
        script.write_text(f"#!{sys.executable}\n{source}")
        script.chmod(stat.S_IRWXU)
        return script

    return make


@pytest.fixture
def need() -> Callable[[bool, str], None]:
    """``need(ok, reason)``: skip locally; under CI a missing tool fails the test, never skips it."""

    def check(ok: bool, reason: str) -> None:
        if ok:
            return
        if os.environ.get("CI"):
            pytest.fail(f"{reason} (required in CI)")
        pytest.skip(reason)

    return check
