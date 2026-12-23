"""couchloom-cast-doctor and the privacy check as processes, against the real couchloom-castd.

The receiver runs in test mode with this test's private HOME, XDG and runtime folders (the
``home`` fixture) and no session bus; systemctl and mpv are stubs on PATH. Nothing of the
machine's own receiver, services or home is read.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import time

import pytest
from conftest import PACKAGING, stub

DOCTOR = PACKAGING / "doctor" / "couchloom_cast_doctor.py"
PRIVACY = PACKAGING / "checks" / "privacy.py"


def environment(**extra):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("DBUS_", "DISPLAY"))}
    env.update(extra)
    return env


@pytest.fixture
def castd(home, tmp_path):
    ready = tmp_path / "ready.json"
    log_path = tmp_path / "castd.log"
    code = "import sys; from couchloom_receiver.daemon import main; sys.exit(main())"
    arguments = ["--native-port", "0", "--browser-port", "0", "--native-host", "127.0.0.1", "--no-mdns"]
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-c", code, *arguments, "--ready-file", str(ready)],
            env=environment(COUCHLOOM_CAST_TEST="1", PYTHONUNBUFFERED="1"),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    deadline = time.monotonic() + 40
    while not ready.exists():
        if process.poll() is not None or time.monotonic() > deadline:
            process.kill()
            pytest.fail("couchloom-castd did not start:\n" + log_path.read_text()[-4000:])
        time.sleep(0.1)
    process.ready = json.loads(ready.read_text())
    process.log_path = log_path
    yield process
    if process.poll() is None:
        process.send_signal(signal.SIGTERM)  # only the receiver this test started
        try:
            process.wait(15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)


def doctor(*args, **env):
    return subprocess.run(
        [sys.executable, str(DOCTOR), "--offline", *args],
        env=environment(**env),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_the_doctor_reads_a_running_receiver_then_a_stopped_one(home, tmp_path, castd):
    players = stub(tmp_path / "players", "mpv", "exit 0\n").parent
    path = f"{players}:{os.environ['PATH']}"
    ports = [
        "--native-port",
        str(castd.ready["native_port"]),
        "--browser-port",
        str(castd.ready["browser_port"]),
    ]

    healthy = doctor(*ports, "--json", STUB_ACTIVE="active", STUB_ENABLED="enabled", PATH=path)
    assert healthy.returncode == 0, healthy.stdout + healthy.stderr
    findings = {f["what"]: f["level"] for f in json.loads(healthy.stdout)}
    assert findings["The receiver (couchloom-castd) is running"] == "ok"
    assert findings[f"Phones can connect: TLS on port {castd.ready['native_port']}"] == "ok"
    assert findings[f"The browser upstream listens on 127.0.0.1:{castd.ready['browser_port']}"] == "ok"
    assert findings["The TV app's local socket is private"] == "ok"
    assert findings["mpv is installed (direct videos, files and mirroring)"] == "ok"
    assert findings["Browser access is off (iPhone and guests need it: Settings, Browser access)"] == "ok"
    made = [what for what, level in findings.items() if what.startswith("The TV's certificate is valid for")]
    assert len(made) == 1 and findings[made[0]] == "ok"  # the receiver made its identity at start
    assert set(findings.values()) <= {"ok", "warn"}
    # The mirroring checks as a process: this receiver listens on loopback only, which is said.
    assert "UDP ports for mirroring can be opened on every address" in findings
    alone = f"Port {castd.ready['native_port']} answers on this TV only, not on its network address"
    lan = [what for what in findings if what.startswith("Mirroring offers phones ") and "IPv4 " in what]
    assert findings.get(alone) == ("warn" if any(" IPv4 " in what for what in lan) else None)
    assert "is-active couchloom-castd.service" in home.log.read_text()

    castd.send_signal(signal.SIGTERM)
    assert castd.wait(15) == 0
    stopped = doctor(*ports, STUB_ACTIVE="inactive", STUB_ENABLED="enabled", PATH=path)
    assert stopped.returncode == 1
    assert "fail  The receiver is not running (inactive)" in stopped.stdout
    assert f"fail  Nothing listens on port {castd.ready['native_port']} (phones)" in stopped.stdout
    assert "warn  The TV app's local socket is missing" in stopped.stdout


def test_the_receiver_log_passes_the_privacy_check(castd, tmp_path):
    castd.send_signal(signal.SIGTERM)
    castd.wait(15)
    done = subprocess.run(
        [sys.executable, str(PRIVACY), "--log", str(castd.log_path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stdout
    assert done.stdout.strip() == "No secrets, signed URLs, private paths or real host names."
    leaky = tmp_path / "leaky.log"
    leaky.write_text(castd.log_path.read_text() + "INFO peer 192.168.1.44 connected\n")
    flagged = subprocess.run(
        [sys.executable, str(PRIVACY), "--log", str(leaky)], capture_output=True, text=True, check=False
    )
    assert flagged.returncode == 1 and "leaky.log: LAN address: 192.168.1.44" in flagged.stdout


def ask(castd, **command):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(10)
        client.connect(castd.ready["ui_socket"])
        client.sendall(json.dumps({"id": 1, **command}).encode() + b"\n")
        for line in client.makefile("rb"):
            message = json.loads(line)
            if message.get("id") == 1:
                return message


def test_the_doctor_runs_the_receivers_browser_test_and_prints_the_proxy_configuration(home, castd):
    script = [sys.executable, str(DOCTOR)]

    def run(*args):
        return subprocess.run(
            [*script, *args], env=environment(), capture_output=True, text=True, timeout=90, check=False
        )

    assert run("--proxy-config", "caddy").returncode == 1  # no address yet
    origin = "https://cast.home.example"  # .example never resolves
    assert ask(castd, command="settings.set", key="browser.origin", value=origin)["ok"]
    assert "reverse_proxy 127.0.0.1:" in run("--proxy-config", "caddy").stdout
    ports = [f"--{name}-port={castd.ready[f'{name}_port']}" for name in ("native", "browser")]
    findings = {f["what"]: f["level"] for f in json.loads(run("--json", *ports).stdout)}
    assert findings[f"{origin}: the name does not resolve on this network (cast.home.example)"] == "fail"
