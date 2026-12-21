import os
import shutil
import stat
import tempfile
from pathlib import Path

import pytest

PACKAGING = Path(__file__).resolve().parents[1]


class Home(type(Path())):
    """The private HOME, with ``log``: what the stub systemctl was asked."""

    log: Path


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A private HOME and XDG folders, and a recording systemctl first on PATH."""
    home = Home(tmp_path / "home")
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    runtime = Path(tempfile.mkdtemp(prefix="clpk-", dir="/tmp"))  # socket paths stay short
    runtime.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "systemctl.log"
    script = stubs / "systemctl"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{log}"\n'
        'case "$*" in *is-active*) echo "${STUB_ACTIVE:-inactive}"; exit 3 ;; '
        '*is-enabled*) echo "${STUB_ENABLED:-disabled}"; exit 1 ;; esac\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{stubs}:{os.environ['PATH']}")
    home.log = log
    yield home
    shutil.rmtree(runtime, ignore_errors=True)
