"""Update now, end to end on one machine: the real couchloom-castd (test mode, private folders) and
the real updater with GitHub as a stand-in. The TV's request goes through the receiver into the
shared folder, the updater asks the receiver whether something plays over ui.sock, installs the
release with its own install.sh, and the receiver tells the TV the result. systemctl is a stub."""

import hashlib
import io
import json
import os
import socket
import subprocess
import tarfile
import time
from pathlib import Path

import couchloom_cast_update as up
from conftest import PACKAGING
from test_doctor_with_castd import castd  # noqa: F401 - the real receiver, as the doctor's tests start it

# The release's install.sh: what the real one does to the per-user install, without Python.
INSTALL_SH = """#!/bin/sh
set -eu
share=${XDG_DATA_HOME:-$HOME/.local/share}/couchloom-cast
mkdir -p "$share/releases/$4-20270101000000"
ln -sfn "releases/$4-20270101000000" "$share/current"
echo "$*" > "$share/installed-with"
"""


def release_files():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        data = INSTALL_SH.encode()
        info = tarfile.TarInfo("couchloom-cast-0.4.0/packaging/install.sh")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    tarball = buffer.getvalue()
    sums = f"{hashlib.sha256(tarball).hexdigest()}  couchloom-cast-0.4.0.tar.gz\n".encode()
    return {"couchloom-cast-0.4.0.tar.gz": tarball, "SHA256SUMS": sums}


class Tv:
    """The TV app's end of ui.sock: commands and the events that come back."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(10)
        self.sock.connect(str(path))
        self.lines = self.sock.makefile("rb")
        self.snapshot = json.loads(self.lines.readline())
        self.counter = 0

    def call(self, command, **args):
        self.counter += 1
        self.sock.sendall(json.dumps({"id": self.counter, "command": command, **args}).encode() + b"\n")
        while True:
            message = json.loads(self.lines.readline())
            if message.get("id") == self.counter:
                return message

    def until(self, test, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            message = json.loads(self.lines.readline())
            if message.get("event") == "update" and test(message["data"]):
                return message["data"]
        raise AssertionError("no such update event")


def test_update_now_from_the_tv_to_the_host_and_back(home, tmp_path, castd):  # noqa: F811
    data = home / ".local/share/couchloom-cast"
    install = subprocess.run(
        [
            "sh",
            str(PACKAGING / "install.sh"),
            "--source",
            str(PACKAGING.parent),
            "--skip-python",
            "--no-start",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert install.returncode == 0, install.stderr
    # install.sh named the release 0.0.0-dev (a checkout); make it a release the updater can compare
    os.remove(data / "current")
    (data / "releases/0.3.2-20261221030000").mkdir(parents=True)
    os.symlink("releases/0.3.2-20261221030000", data / "current")
    assert (
        subprocess.run([str(home / ".local/bin/couchloom-cast-update"), "--init"], check=False).returncode
        == 0
    )

    tv = Tv(Path(os.environ["XDG_RUNTIME_DIR"]) / "couchloom-cast/ui.sock")
    # the receiver looks at state.json every 2 seconds
    deadline = time.monotonic() + 15
    while (status := tv.call("update.status")["result"])["update"]["version"] != "0.3.2":
        assert time.monotonic() < deadline, status
        time.sleep(0.5)
    assert status["busy"] is None and status["update"]["available"] and status["update"]["install"] == "user"

    requested = tv.call("update.request")
    assert requested["ok"] and requested["result"]["phase"] == "requested"
    assert (data / "update/request").exists()

    # the host's path unit starts the updater; here it is run as that unit would run it
    files = release_files()
    asked = []

    def github(url, accept=None):
        asked.append(url)
        if url == up.LATEST:
            assets = [{"name": n, "browser_download_url": f"{up.DOWNLOADS}v0.4.0/{n}"} for n in files]
            return json.dumps({"tag_name": "v0.4.0", "assets": assets}).encode()
        return files[url.rsplit("/", 1)[1]]

    said = []
    world = up.World(
        get=github, say=said.append
    )  # the real ui.sock check, flatpak-less runner, stub systemctl
    assert up.main([], world=world) == 0, said
    assert not (data / "update/request").exists()
    assert os.readlink(data / "current") == "releases/0.4.0-20270101000000"
    assert (data / "installed-with").read_text().split()[-3:] == ["--version", "0.4.0", "--no-start"]
    assert "restart couchloom-castd.service" in home.log.read_text()

    done = tv.until(lambda update: update["phase"] == "idle" and (update["last"] or {}).get("outcome"))
    assert done["version"] == "0.4.0"
    assert done["last"]["outcome"] == "updated" and done["last"]["trigger"] == "request"
    assert (done["last"]["from"], done["last"]["to"]) == ("0.3.2", "0.4.0")
    assert all(url == up.LATEST or url.startswith(f"{up.DOWNLOADS}v0.4.0/") for url in asked)


class SteppedClock:
    """The receiver's clock, moved on by the test instead of a minute's wait."""

    ahead = 0.0

    def time(self):
        return time.time() + self.ahead

    def monotonic(self):
        return time.monotonic() + self.ahead


def test_a_failed_night_is_made_good_after_the_next_start(home, monkeypatch):
    """The receiver's own request, as its code writes it, taken by the real updater: no network at
    night, then the TV is started and the release goes in without anyone pressing anything."""
    # here, not above: the flatpak job collects this file without the receiver installed
    from couchloom_receiver.updates import STARTUP_SECONDS, Updates

    data = home / ".local/share/couchloom-cast"
    (data / "releases/0.3.2-20261221030000").mkdir(parents=True)
    os.symlink("releases/0.3.2-20261221030000", data / "current")
    unit = home / ".config/systemd/user/couchloom-castd.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=%h/.local/share/couchloom-cast/current/bin/couchloom-castd\n")
    files = release_files()

    def no_network(url, accept=None):
        raise up.Unreachable("offline", "GitHub unreachable (URLError)")

    def github(url, accept=None):
        if url == up.LATEST:
            assets = [{"name": n, "browser_download_url": f"{up.DOWNLOADS}v0.4.0/{n}"} for n in files]
            return json.dumps({"tag_name": "v0.4.0", "assets": assets}).encode()
        return files[url.rsplit("/", 1)[1]]

    monkeypatch.setenv("STUB_ENABLED", "enabled")  # the host's nightly timer is on
    quiet = {"sleep": lambda seconds: None, "say": lambda line: None, "busy": lambda sock: None}
    long_ago = time.time() - 8 * 3600
    assert up.main([], world=up.World(get=no_network, clock=lambda: long_ago, **quiet)) == 1

    clock = SteppedClock()
    updates = Updates(data / "update", "0.3.2", clock)  # the receiver starts
    assert updates.view()["last"]["reason"] == "offline" and not updates.after_startup(True)
    clock.ahead = STARTUP_SECONDS
    assert updates.after_startup(True) and (data / "update/request").exists()
    assert up.main([], world=up.World(get=github, **quiet)) == 0
    assert os.readlink(data / "current") == "releases/0.4.0-20270101000000"
    updates.refresh()
    assert updates.view()["last"]["outcome"] == "updated" and updates.view()["last"]["trigger"] == "timer"
