"""packaging/flatpak/stop-receiver.sh against real processes that a stand-in /proc describes, and who
calls it: the Flatpak's unit, install.sh and uninstall.sh. (The real /proc, flatpak and systemd:
packaging/tests/integration/test_flatpak_bundle.py, in the flatpak job.)"""

import os
import re
import subprocess
import threading
import time
from pathlib import Path

import pytest
from conftest import PACKAGING

SCRIPT = PACKAGING / "flatpak/stop-receiver.sh"
APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"
RECEIVER = ["/usr/bin/python", "/app/bin/couchloom-castd"]
STUBBORN = 'trap "" TERM; echo ready; while :; do sleep 0.1; done'
OLD_UNIT = f"[Service]\nExecStart=/usr/bin/flatpak run --command=couchloom-castd {APP_ID}\n"


class Processes:
    """Real processes, each with a folder in a stand-in /proc that says what it is."""

    def __init__(self, proc: Path):
        self.proc = proc
        self.started = []

    def start(self, command, *, comm="couchloom-castd", argv=RECEIVER, app=APP_ID, ready=False):
        process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        if ready:
            assert process.stdout.readline() == "ready\n"
        # Reaped at once, as bwrap does: a process that ended is gone, not a zombie.
        threading.Thread(target=process.wait, daemon=True).start()
        self.started.append(process)
        folder = self.proc / str(process.pid)
        (folder / "root").mkdir(parents=True)
        (folder / "comm").write_text(comm + "\n")
        (folder / "cmdline").write_text("".join(arg + "\0" for arg in argv))
        if app:
            (folder / "root/.flatpak-info").write_text(f"[Application]\nname={app}\n\n[Instance]\n")
        return process


@pytest.fixture
def processes(home):
    made = Processes(Path(os.environ["COUCHLOOM_CAST_PROC"]))
    yield made
    for process in made.started:
        process.kill()
        process.wait(5)


def stop(grace="10", **env):
    return subprocess.run(
        ["sh", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**os.environ, "COUCHLOOM_CAST_STOP_GRACE": grace, **env},
    )


def test_only_the_flatpaks_receiver_is_stopped_and_with_sigterm(processes):
    receiver = processes.start(["sleep", "60"])
    others = [
        processes.start(["sleep", "60"], comm="python", argv=["/usr/bin/python", "-m", "couchloom_cast_tv"]),
        processes.start(["sleep", "60"], comm="bwrap", argv=["bwrap", "--", "couchloom-castd"]),
        # a test's or a developer's receiver, with options of its own
        processes.start(["sleep", "60"], argv=[*RECEIVER, "--native-port", "0"]),
        # the per-user install's receiver (no sandbox), and one inside another Flatpak
        processes.start(["sleep", "60"], app=None),
        processes.start(["sleep", "60"], app=f"{APP_ID}.Devel"),
    ]
    done = stop()
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"Stopping the receiver (process {receiver.pid})\n"
    assert receiver.wait(5) == -15  # SIGTERM, not SIGKILL
    assert [process.poll() for process in others] == [None] * len(others)


def test_nothing_to_stop(home):
    done = stop()
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def test_a_receiver_that_does_not_stop_is_killed_with_its_player_but_not_the_tv_app(processes, tmp_path):
    for name in ("mpv", "couchloom-cast"):
        (tmp_path / name).symlink_to("/bin/sleep")
    pids = tmp_path / "pids"
    children = "; ".join(
        f'"{tmp_path}/{name}" 60 & echo $! >> "{pids}"' for name in ("mpv", "couchloom-cast")
    )
    receiver = processes.start(["sh", "-c", f"{children}; {STUBBORN}"], ready=True)
    player, tv_app = map(int, pids.read_text().split())
    try:
        started = time.monotonic()
        done = stop(grace="1")
        assert time.monotonic() - started >= 1
        assert done.returncode == 0 and "did not stop within 1 seconds; killing it" in done.stderr
        assert receiver.wait(5) == -9
        os.kill(tv_app, 0)
        deadline = time.monotonic() + 5
        with pytest.raises(ProcessLookupError):
            while time.monotonic() < deadline:
                os.kill(player, 0)
                time.sleep(0.05)
    finally:
        os.kill(tv_app, 9)


def test_a_stop_during_the_start_waits_for_the_receiver_to_appear(processes):
    """As ExecStop=: the sandbox (MAINPID) runs, and the receiver inside comes up a moment later."""
    sandbox = subprocess.Popen(["sleep", "60"])
    late = []

    def appear():
        time.sleep(0.7)
        late.append(processes.start(["sleep", "60"]))
        late[0].wait()
        sandbox.kill()  # bwrap ends with the receiver
        sandbox.wait()

    thread = threading.Thread(target=appear)
    thread.start()
    try:
        done = stop(MAINPID=str(sandbox.pid))
        thread.join(5)
        assert done.returncode == 0 and done.stdout.startswith("Stopping the receiver")
        assert late[0].wait(5) == -15
    finally:
        sandbox.kill()


def test_a_sandbox_without_a_receiver_is_left_to_systemd_after_the_wait(home):
    sandbox = subprocess.Popen(["sleep", "60"])
    try:
        done = stop(grace="1", MAINPID=str(sandbox.pid))
        assert (done.returncode, done.stdout) == (0, "") and sandbox.poll() is None
    finally:
        sandbox.kill()
        sandbox.wait()


def test_the_unit_runs_the_installed_flatpaks_script_before_a_start_and_to_stop(processes, tmp_path):
    unit = (PACKAGING / "flatpak/couchloom-castd.service").read_text()
    commands = dict(re.findall(r"^(ExecStartPre|ExecStop)=-/bin/sh -c '(.*)'$", unit, re.M))
    assert set(commands) == {"ExecStartPre", "ExecStop"}
    location = tmp_path / "installed"
    share = location / "files/share/couchloom-cast"
    share.mkdir(parents=True)
    (share / SCRIPT.name).write_text(SCRIPT.read_text())
    flatpak = tmp_path / "bin/flatpak"
    flatpak.parent.mkdir()
    flatpak.write_text(f'#!/bin/sh\n[ "$*" = "info --show-location {APP_ID}" ] && echo "{location}"\n')
    flatpak.chmod(0o755)
    env = {**os.environ, "PATH": f"{flatpak.parent}:{os.environ['PATH']}"}
    for command in commands.values():
        receiver = processes.start(["sleep", "60"])
        # systemd turns $$ into $ and passes the rest on
        subprocess.run(["/bin/sh", "-c", command.replace("$$", "$")], env=env, check=True, timeout=30)
        assert receiver.wait(5) == -15


def test_the_per_user_install_and_the_uninstall_stop_the_flatpaks_receiver(processes, home):
    """Over the unit of 0.3.0, which cannot stop its receiver."""
    unit = home / ".config/systemd/user/couchloom-castd.service"
    install = [str(PACKAGING / "install.sh"), "--source", str(PACKAGING.parent), "--skip-python"]
    for command in (install, [str(PACKAGING / "uninstall.sh"), "--flatpak"]):
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(OLD_UNIT)
        receiver = processes.start(["sleep", "60"])
        done = subprocess.run(["sh", *command], capture_output=True, text=True, timeout=120, check=False)
        assert done.returncode == 0, done.stderr
        assert receiver.wait(5) == -15
    # A per-user install over a per-user install leaves another receiver alone.
    assert subprocess.run(["sh", *install], capture_output=True, timeout=120).returncode == 0
    bystander = processes.start(["sleep", "60"])
    assert subprocess.run(["sh", *install], capture_output=True, timeout=120).returncode == 0
    assert bystander.poll() is None
    calls = home.log.read_text().splitlines()
    assert calls.index("--user stop couchloom-castd.service") < calls.index("--user daemon-reload")
