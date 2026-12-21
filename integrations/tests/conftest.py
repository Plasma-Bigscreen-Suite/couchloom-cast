"""Shared fixtures. Tests never touch the machine's own session bus, home or services: the bus is
a private dbus-daemon per test, HOME and XDG folders are temporary."""

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
for path in (ROOT / "protocol" / "src", HERE.parent / "src"):
    if path.is_dir() and str(path) not in sys.path:
        sys.path.insert(0, str(path))

from couchloom_integrations.testing import PrivateBus  # noqa: E402


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch):
    """No test may reach the real session bus or the real home folder."""
    home = tmp_path / "home"
    # Unix socket paths are limited to about 100 bytes: the runtime folder gets a short path.
    runtime = Path(tempfile.mkdtemp(prefix="clrt-", dir="/tmp" if Path("/tmp").is_dir() else None))
    for name, folder in {
        "HOME": home,
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_DATA_HOME": home / ".local/share",
        "XDG_CACHE_HOME": home / ".cache",
        "XDG_STATE_HOME": home / ".local/state",
        "XDG_RUNTIME_DIR": runtime,
    }.items():
        folder.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(folder))
    os.chmod(runtime, 0o700)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    yield home
    shutil.rmtree(runtime, ignore_errors=True)


@pytest.fixture
def private_bus():
    if not PrivateBus.available():
        if os.environ.get("CI"):
            pytest.fail("dbus-daemon is required in CI")
        pytest.skip("needs dbus-daemon")
    with PrivateBus() as bus:
        yield bus
