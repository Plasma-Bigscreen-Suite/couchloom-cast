"""The managed mpv child against a fake ``mpv`` (a small script speaking mpv's JSON IPC on its
socket): process handling, the argument and environment hardening and the state mapping, on any
machine. The real ``mpv`` is in ``tests/integration``."""

from __future__ import annotations

import asyncio
import json

import pytest

from couchloom_media.mpv import DirectPlayer, MpvError, MpvProcess

FAKE_MPV = r"""
import json, os, socket, sys
path = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--input-ipc-server=")][0]
with open(os.path.join(os.path.dirname(path), "fake-mpv.json"), "w") as f:
    json.dump({"argv": sys.argv[1:], "env": sorted(os.environ)}, f)
server = socket.socket(socket.AF_UNIX)
server.bind(path)
server.listen(1)
conn, _ = server.accept()
props = {"pause": False, "volume": 100, "mute": False}
start = "none"
def send(m):
    conn.sendall(json.dumps(m).encode() + b"\n")
def change(name, value):
    props[name] = value
    send({"event": "property-change", "name": name, "data": value})
buf = b""
while True:
    data = conn.recv(65536)
    if not data:
        break
    buf += data
    while b"\n" in buf:
        line, buf = buf.split(b"\n", 1)
        msg = json.loads(line)
        cmd = msg["command"]
        if cmd[0] == "set_property" and cmd[1] == "start":
            start = cmd[2]
        if cmd[0] == "get_property":
            value = props.get(cmd[1])
            error = "property unavailable" if value is None else "success"
            send({"request_id": msg["request_id"], "error": error, "data": value})
            continue
        send({"request_id": msg["request_id"], "error": "success", "data": None})
        if cmd[0] == "quit":
            sys.exit(0)
        if cmd[0] == "set_property" and cmd[1] in ("pause", "volume", "mute"):
            change(cmd[1], cmd[2])
        if cmd[0] == "loadfile":
            if "broken" in cmd[1]:
                send({"event": "end-file", "reason": "error", "file_error": "HTTP error 403 Forbidden"})
                continue
            if "crash" in cmd[1]:
                os._exit(9)
            # The real mpv's order: the file is open, then one property at a time.
            send({"event": "file-loaded"})
            props["duration"] = None if "live" in cmd[1] else 2707.0
            props["seekable"] = "live" not in cmd[1]
            for name, value in (
                ("path", cmd[1]),
                ("time-pos", 0.0 if start == "none" else float(start)),
                ("duration", props["duration"]),
                ("seekable", props["seekable"]),
            ):
                change(name, value)
        if cmd[0] == "seek":
            change("time-pos", float(cmd[1]))
        if cmd[0] == "stop":
            send({"event": "end-file", "reason": "stop"})
"""


async def until(player: DirectPlayer, check, timeout: float = 5.0):
    """Wait for the player's next announcements until ``check(state)`` holds."""
    changed = asyncio.Event()
    player.listeners.append(lambda _state: changed.set())
    async with asyncio.timeout(timeout):
        while not check(player.state()):
            changed.clear()
            await changed.wait()
    return player.state()


@pytest.fixture
def fake_mpv(stub_binary):
    return str(stub_binary("mpv", FAKE_MPV))


async def test_hardening_and_state_mapping(run_dir, fake_mpv, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://somewhere.example:3128")
    monkeypatch.setenv("SECRET_TOKEN", "never-passed-on")
    process = MpvProcess(run_dir, binary=fake_mpv, extra_args=("--vo=null",))
    states = []
    player = DirectPlayer(process, proxy_url=lambda: "http://cast:pw@127.0.0.1:1")
    player.listeners.append(states.append)
    assert player.state() is None
    await player.load(
        "http://media.example/alpine.mp4", item_key="k1", start=734, title="Alpine Light", network=True
    )
    await until(player, lambda s: s.status == "playing" and s.position is not None)
    seen = json.loads((run_dir / "fake-mpv.json").read_text())
    for arg in ("--no-config", "--ytdl=no", "--load-scripts=no", "--cookies=no", "--fs", "--vo=null"):
        assert arg in seen["argv"]
    assert "HTTP_PROXY" not in seen["env"] and "SECRET_TOKEN" not in seen["env"]
    assert (process.socket_path.stat().st_mode & 0o777) == 0o600
    state = player.state()
    assert state.position == 734.0 and state.duration == 2707.0 and not state.live
    assert state.title == "Alpine Light" and "seek" in state.capabilities
    playing = [s for s in states if s.status == "playing"]
    assert all(s.duration == 2707.0 and "seek" in s.capabilities and not s.live for s in playing)
    await player.control("pause")
    await player.control("volume_set", 0.4)
    await player.control("mute")
    await player.control("seek", 100)
    await until(player, lambda s: s.status == "paused" and s.position == 100.0)
    state = player.state()
    assert state.volume.level == 0.4 and state.volume.muted and state.rate == 0.0
    await player.load("http://media.example/live.m3u8", item_key="k2", start=50, live=True)
    await until(player, lambda s: s.status == "playing" and s.item_key == "k2" and s.position is not None)
    live = player.state()
    assert live.live and live.position == 0.0 and "seek" not in live.capabilities
    await player.load("http://media.example/broken.mp4", item_key="k3")
    await until(player, lambda s: s.status == "failed")
    assert player.state().problem.code == "expired"
    await player.control("stop")
    assert player.state().status == "ended" and states
    await process.stop()
    assert not process.running and not process.socket_path.exists()
    with pytest.raises(MpvError):
        await process.command("get_property", "pause")


async def test_crash_is_reported(tmp_path, run_dir, fake_mpv):
    process = MpvProcess(run_dir, binary=fake_mpv)
    player = DirectPlayer(process)
    await player.load(str(tmp_path / "crash.mp4"), item_key="k", network=False)
    await until(player, lambda s: s.status == "failed")
    assert player.state().problem.code == "internal"
    assert not process.running
    await process.stop()
    # The next item starts a new child.
    await player.load("http://media.example/alpine.mp4", item_key="k2", network=False)
    assert process.running and player.state().status in ("opening", "playing")
    await process.stop()


async def test_start_refusals(tmp_path, stub_binary, monkeypatch):
    monkeypatch.setattr("couchloom_media.mpv.find_mpv", lambda: None)
    with pytest.raises(MpvError) as info:
        await MpvProcess(tmp_path / "x").start()
    assert str(info.value) == "mpv is not installed"
    with pytest.raises(OSError):
        await MpvProcess(tmp_path / "y", binary=str(tmp_path / "nothing")).start()
    quits = stub_binary("quits", "import sys\nsys.exit(1)\n")
    process = MpvProcess(tmp_path / "z", binary=str(quits))
    with pytest.raises(MpvError) as info:
        await process.start()
    assert str(info.value) == "mpv did not open its control socket" and process.proc.returncode == 1


async def test_a_child_that_never_opens_its_socket_is_killed(run_dir, stub_binary):
    # A plain file where the socket should be (connecting to it fails), then nothing: no quit, no exit.
    stuck = stub_binary(
        "stuck",
        "import signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "path = [a.split('=', 1)[1] for a in sys.argv if a.startswith('--input-ipc-server=')][0]\n"
        "open(path, 'w').close()\n"
        "time.sleep(60)\n",
    )
    process = MpvProcess(run_dir, binary=str(stuck))
    process.start_attempts, process.quit_timeout = 20, 0.2
    with pytest.raises(MpvError):
        await process.start()
    assert process.proc.returncode == -9 and not process.running
    assert not process.socket_path.exists()
