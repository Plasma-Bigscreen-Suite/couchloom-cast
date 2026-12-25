"""The updater against real sockets and as a process: the receiver's UI socket (a stand-in that
speaks its newline-delimited JSON), GitHub as a loopback HTTPS site trusted through
SSL_CERT_FILE, and the command line in a private HOME with stub flatpak and systemctl."""

import http.server
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import couchloom_cast_update as up
import pytest
from conftest import PACKAGING, make_cert, stub

UPDATER = PACKAGING / "update" / "couchloom_cast_update.py"


class FakeReceiver:
    """ui.sock: sends a snapshot line, then answers `update.status` with `reply` (or closes)."""

    def __init__(self, reply):
        self.folder = Path(tempfile.mkdtemp(prefix="clup-", dir="/tmp"))
        self.path = self.folder / "ui.sock"
        self.reply = reply
        self.asked = []
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(self.path))
        self.server.listen(1)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        connection, _ = self.server.accept()
        with connection:
            connection.sendall(json.dumps({"type": "snapshot", "revision": 1}).encode() + b"\n")
            line = connection.makefile("rb").readline()
            self.asked.append(json.loads(line))
            if self.reply is not None:
                connection.sendall(b'{"type": "event", "event": "revision"}\n' + self.reply + b"\n")

    def close(self):
        self.server.close()
        self.thread.join(5)
        self.path.unlink(missing_ok=True)
        self.folder.rmdir()


@pytest.mark.parametrize(
    "reply, busy",
    [
        (b'{"id": "updater", "ok": true, "result": {"busy": "playing", "update": {}}}', "playing"),
        (b'{"id": "updater", "ok": true, "result": {"busy": null, "update": {}}}', None),
        (b'{"id": "updater", "ok": false, "error": {"code": "not_found"}}', None),  # an older receiver
        (b'{"id": "updater", "ok": true, "result": {"busy": 3}}', None),
        (b"not json", None),
        (None, None),  # it closed without answering
    ],
)
def test_the_receiver_is_asked_over_its_ui_socket(reply, busy):
    receiver = FakeReceiver(reply)
    try:
        assert up.receiver_busy(receiver.path) == busy
    finally:
        receiver.close()
    assert receiver.asked == [{"id": "updater", "command": "update.status"}]


def test_a_receiver_that_is_not_running_is_not_busy(tmp_path):
    assert up.receiver_busy(tmp_path / "none.sock") is None


def test_a_receiver_that_hangs_is_not_taken_for_an_idle_one():
    folder = Path(tempfile.mkdtemp(prefix="clup-", dir="/tmp"))
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(folder / "ui.sock"))
        server.listen(1)  # it takes the connection and never answers
        assert up.receiver_busy(folder / "ui.sock", timeout=0.2) == up.UNKNOWN
    (folder / "ui.sock").unlink()
    folder.rmdir()


# -- GitHub, as a loopback HTTPS site ----------------------------------------------------------------


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/plain", "/hop"):  # GitHub sends downloads on to another address
            scheme = "http" if self.path == "/plain" else "https"
            self.send_response(302)
            self.send_header("Location", f"{scheme}://localhost:{self.server.server_port}/ok")
            self.end_headers()
            return
        if self.path == "/cut":  # the TV fell asleep, or the network went, half way through
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"half")
            return
        code = {"/ok": 200, "/missing": 404, "/limited": 403, "/broken": 500}[self.path]
        body = json.dumps({"agent": self.headers["User-Agent"], "accept": self.headers["Accept"]}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def github(tmp_path, monkeypatch):
    cert, key = tmp_path / "site.pem", tmp_path / "site.key"
    make_cert(cert, 30, host="localhost", key_path=key)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    yield f"https://localhost:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_github_answers_and_refusals(github):
    body = json.loads(up.fetch(f"{github}/ok", "application/octet-stream"))
    assert body == {"agent": "couchloom-cast-update", "accept": "application/octet-stream"}
    assert json.loads(up.fetch(f"{github}/hop"))["agent"] == "couchloom-cast-update"
    for path, reason in (
        ("/missing", "no_release"),
        ("/limited", "rate_limited"),
        ("/broken", "offline"),
        ("/cut", "offline"),
        ("/plain", "no_release"),  # a redirect away from HTTPS is refused
    ):
        with pytest.raises(up.UpdateError) as error:
            up.fetch(f"{github}{path}")
        assert error.value.reason == reason, path


def test_only_https_and_an_unreachable_github(github):
    with pytest.raises(up.UpdateError, match="not HTTPS"):
        up.fetch("http://localhost/ok")
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    port = closed.getsockname()[1]
    closed.close()
    with pytest.raises(up.UpdateError) as error:
        up.fetch(f"https://localhost:{port}/ok")
    assert error.value.reason == "offline" and "unreachable" in error.value.detail


# -- the command line ------------------------------------------------------------------------------


def updater(*args, env=None):
    return subprocess.run(
        [sys.executable, str(UPDATER), *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=env or os.environ.copy(),
        check=False,
    )


def receiver_unit(home, exec_start):
    unit = home / ".config/systemd/user/couchloom-castd.service"
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(f"[Service]\nExecStart={exec_start}\n")


def test_without_a_receiver_unit_there_is_nothing_to_update(home):
    done = updater("--init")
    assert done.returncode == 1 and "not installed; nothing to update" in done.stderr


def test_init_records_the_flatpaks_version(home, tmp_path):
    receiver_unit(home, f"/usr/bin/flatpak run --command=couchloom-castd {up.APP_ID}")
    folder = stub(tmp_path / "fp", "flatpak", 'echo "Version: 0.3.2"\n').parent
    env = os.environ.copy()
    env["PATH"] = f"{folder}:{env['PATH']}"
    assert updater("--init", env=env).returncode == 0
    state = json.loads((home / f".var/app/{up.APP_ID}/data/couchloom-cast/update/state.json").read_text())
    assert state["version"] == "0.3.2" and state["install"] == "flatpak" and state["phase"] == "idle"
    # a second --init keeps what the last run recorded
    path = home / f".var/app/{up.APP_ID}/data/couchloom-cast/update/state.json"
    path.write_text(json.dumps({**state, "phase": "checking", "last": {"outcome": "up_to_date"}}))
    assert updater("--init", env=env).returncode == 0
    again = json.loads(path.read_text())
    assert again["phase"] == "checking" and again["last"] == {"outcome": "up_to_date"}


def test_a_run_from_the_command_line(home, tmp_path, monkeypatch):
    """main() as the timer runs it, with GitHub, the receiver and the machine as stand-ins."""
    receiver_unit(home, "%h/.local/share/couchloom-cast/current/bin/couchloom-castd")
    data = home / ".local/share/couchloom-cast"
    (data / "releases/0.4.0-20261221030000").mkdir(parents=True)
    os.symlink("releases/0.4.0-20261221030000", data / "current")
    monkeypatch.setenv("STUB_ENABLED", "enabled")  # the nightly timer
    release = {"tag_name": "v0.4.0", "assets": []}
    said = []
    world = up.World(
        get=lambda url, accept=None: json.dumps(release).encode(),
        busy=lambda sock: None,
        sleep=lambda s: None,
        say=said.append,
    )
    assert up.main([], env={"HOME": str(home), "XDG_RUNTIME_DIR": str(tmp_path)}, world=world) == 0
    assert said == ["Couchloom Cast 0.4.0 is up to date (latest release: 0.4.0)"]
    state = json.loads((data / "update/state.json").read_text())
    assert state["last"]["outcome"] == "up_to_date" and state["last"]["trigger"] == "timer"
