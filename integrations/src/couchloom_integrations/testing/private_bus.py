"""A private ``dbus-daemon`` in a temporary folder, with no service files: nothing is activated
and nothing of the machine's own session is reachable from it."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={socket}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


class RealBusRefused(RuntimeError):
    """A fake was asked to use a bus that is not a private one of this process."""


_PRIVATE: set[str] = set()


def is_private(address: str | None) -> bool:
    return address is not None and address in _PRIVATE


def require_private(address: str | None) -> str:
    if not is_private(address):
        raise RealBusRefused(
            "Fakes run only on a PrivateBus; refusing to own suite names on another bus "
            "(it could be the television's real session)."
        )
    assert address is not None
    return address


class PrivateBus:
    """``with PrivateBus() as bus: bus.address`` (also an ``env`` for child processes)."""

    stop_timeout_s = 5.0  # how long ``stop`` waits after SIGTERM before it kills the daemon

    def __init__(self) -> None:
        self.daemon = shutil.which("dbus-daemon")
        self.folder: Path | None = None
        self.process: subprocess.Popen | None = None
        self.address: str | None = None

    @staticmethod
    def available() -> bool:
        return shutil.which("dbus-daemon") is not None

    def start(self) -> PrivateBus:
        if self.daemon is None:
            raise FileNotFoundError("dbus-daemon is not installed")
        # A short path: unix socket paths are limited to about 100 bytes.
        self.folder = Path(tempfile.mkdtemp(prefix="clbus-", dir="/tmp" if Path("/tmp").is_dir() else None))
        socket = self.folder / "bus"
        config = self.folder / "bus.conf"
        config.write_text(CONFIG.format(socket=socket), encoding="utf-8")
        environment = {key: value for key, value in os.environ.items() if not key.startswith("DBUS_")}
        self.process = subprocess.Popen(
            [self.daemon, f"--config-file={config}", "--nofork", "--print-address=1", "--nopidfile"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
            text=True,
        )
        assert self.process.stdout is not None
        line = self.process.stdout.readline().strip()
        if not line.startswith("unix:"):
            self.stop()
            raise RuntimeError("the private dbus-daemon did not start")
        self.address = line
        _PRIVATE.add(line)
        return self

    def env(self) -> dict[str, str]:
        assert self.address is not None
        return {"DBUS_SESSION_BUS_ADDRESS": self.address}

    def stop(self) -> None:
        if self.address is not None:
            _PRIVATE.discard(self.address)
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(self.stop_timeout_s)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            if self.process.stdout is not None:
                self.process.stdout.close()
            self.process = None
        if self.folder is not None:
            shutil.rmtree(self.folder, ignore_errors=True)
            self.folder = None

    def __enter__(self) -> PrivateBus:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
