"""The managed mpv player.

Two layers:

- A fake ``mpv`` (a tiny script speaking mpv's JSON IPC) checks process handling, the argument
  hardening and the state mapping on any machine.
- The real ``mpv`` (skipped when not installed; run on the Linux build host) plays media made by
  ``ffmpeg`` with ``--vo=null --ao=null`` through the ``FilteringProxy`` and proves that the
  first URL, every HLS segment and every redirect hop go through the address rules: a playlist
  whose second segment points at ``127.0.0.1`` and a redirect to ``127.0.0.1`` never reach the
  local server.
"""

from __future__ import annotations

import asyncio
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from couchloom_adapters.testing.network import policy_for
from couchloom_adapters.testing.web import Sites

from couchloom_media.mpv import ARGS, DirectPlayer, MpvError, MpvProcess, _problem_for
from couchloom_media.proxy import FilteringProxy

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
            change("path", cmd[1])
            change("duration", None if "live" in cmd[1] else 2707.0)
            change("seekable", "live" not in cmd[1])
            send({"event": "file-loaded"})
            change("time-pos", 0.0 if start == "none" else float(start))
        if cmd[0] == "seek":
            change("time-pos", float(cmd[1]))
        if cmd[0] == "stop":
            send({"event": "end-file", "reason": "stop"})
"""


@pytest.fixture
def run_dir():
    # Unix socket paths are limited to about 100 bytes; pytest's tmp_path can be longer.
    path = Path(tempfile.mkdtemp(prefix="cl-mpv-", dir="/tmp" if sys.platform == "darwin" else None))
    yield path / "run"
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def fake_mpv(tmp_path):
    script = tmp_path / "bin" / "mpv"
    script.parent.mkdir()
    script.write_text(f"#!{sys.executable}\n{FAKE_MPV}")
    script.chmod(stat.S_IRWXU)
    return str(script)


async def test_hardening_and_state_mapping(run_dir, fake_mpv, monkeypatch):
    import json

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
    async with asyncio.timeout(5):
        while player.state().status != "playing" or player.state().position is None:
            await asyncio.sleep(0.02)
    seen = json.loads((run_dir / "fake-mpv.json").read_text())
    for arg in ("--no-config", "--ytdl=no", "--load-scripts=no", "--cookies=no", "--vo=null"):
        assert arg in seen["argv"]
    assert "HTTP_PROXY" not in seen["env"] and "SECRET_TOKEN" not in seen["env"]
    assert (process.socket_path.stat().st_mode & 0o777) == 0o600
    state = player.state()
    assert state.position == 734.0 and state.duration == 2707.0 and not state.live
    assert state.title == "Alpine Light" and "seek" in state.capabilities
    await player.control("pause")
    await player.control("volume_set", 0.4)
    await player.control("mute")
    await player.control("seek", 100)
    async with asyncio.timeout(5):
        while player.state().status != "paused" or player.state().position != 100.0:
            await asyncio.sleep(0.02)
    state = player.state()
    assert state.volume.level == 0.4 and state.volume.muted and state.rate == 0.0
    await player.load("http://media.example/live.m3u8", item_key="k2", start=50, live=True)
    async with asyncio.timeout(5):
        while player.state().position is None or player.state().item_key != "k2":
            await asyncio.sleep(0.02)
    live = player.state()
    assert live.live and live.position == 0.0 and "seek" not in live.capabilities
    await player.load("http://media.example/broken.mp4", item_key="k3")
    async with asyncio.timeout(5):
        while player.state().status != "failed":
            await asyncio.sleep(0.02)
    assert player.state().problem.code == "expired"
    await player.control("stop")
    assert player.state().status == "ended" and states
    await process.stop()
    assert not process.running and not process.socket_path.exists()
    with pytest.raises(MpvError):
        await process.command("get_property", "pause")


async def test_crash_is_reported(tmp_path, run_dir, fake_mpv, monkeypatch):
    process = MpvProcess(run_dir, binary=fake_mpv)
    player = DirectPlayer(process)
    await player.load(str(tmp_path / "crash.mp4"), item_key="k", network=False)
    async with asyncio.timeout(5):
        while player.state().status != "failed":
            await asyncio.sleep(0.02)
    assert player.state().problem.code == "internal"
    await process.stop()
    monkeypatch.setattr("couchloom_media.mpv.find_mpv", lambda: None)
    with pytest.raises(MpvError):
        await MpvProcess(tmp_path / "x", binary="").start()
    missing = MpvProcess(tmp_path / "y", binary=str(tmp_path / "nothing"))
    with pytest.raises(OSError):
        await missing.start()
    quits = tmp_path / "bin" / "quits"
    quits.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n")
    quits.chmod(stat.S_IRWXU)
    with pytest.raises(MpvError):
        await MpvProcess(tmp_path / "z", binary=str(quits)).start()


def test_problem_mapping():
    assert _problem_for("HTTP error 401 Unauthorized").code == "expired"
    assert _problem_for("Unrecognized file format").code == "unsupported_media"
    assert _problem_for(None).code == "unsupported_media"
    assert any(a.startswith("--demuxer-lavf-o=protocol_whitelist=") and "file" not in a for a in ARGS)


# -- the real mpv ------------------------------------------------------------------------------------
REAL = shutil.which("mpv") and shutil.which("ffmpeg")
needs_mpv = pytest.mark.skipif(not REAL, reason="mpv and ffmpeg are needed (run on the Linux build host)")


@pytest.fixture(scope="module")
def real_media(tmp_path_factory):
    root = tmp_path_factory.mktemp("real")
    common = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    source = ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25", "-f", "lavfi", "-i", "sine=f=440"]
    subprocess.run(
        [*common, *source, "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
         "-movflags", "+faststart", "-shortest", str(root / "clip.mp4")],
        check=True,
    )  # fmt: skip
    subprocess.run(
        [*common, "-i", str(root / "clip.mp4"), "-c", "copy", "-f", "hls", "-hls_time", "4",
         "-hls_playlist_type", "vod", "-hls_segment_filename", str(root / "seg%d.ts"),
         str(root / "index.m3u8")],
        check=True,
    )  # fmt: skip
    return root


@pytest.fixture
async def real_sites(network, real_media):
    async with Sites(network, real_dir=real_media) as sites:
        playlist = (real_media / "index.m3u8").read_text()
        # Second segment moved to the "private" server: the proxy must refuse it.
        evil = playlist.replace("seg1.ts", f"http://127.0.0.1:{sites.local_port}/alpine.mp4", 1)
        (real_media / "evil.m3u8").write_text(evil)
        # Every segment is a local file: FFmpeg's protocol allow-list has no ``file``.
        local = playlist.replace("seg0.ts", "file:///etc/hostname").replace("seg1.ts", "file:///etc/hostname")
        (real_media / "local.m3u8").write_text(local.replace("seg2.ts", "file:///etc/hostname"))
        yield sites


@pytest.fixture
async def real_player(run_dir, network):
    proxy = FilteringProxy(policy_for(network))
    await proxy.start()
    process = MpvProcess(run_dir, extra_args=("--vo=null", "--ao=null", "--cache-secs=2"))
    player = DirectPlayer(process, proxy_url=lambda: proxy.url)
    yield player, proxy
    await process.stop()
    await proxy.close()


async def wait_for(player: DirectPlayer, check, timeout: float = 20.0):
    async with asyncio.timeout(timeout):
        while not check(player.state()):
            await asyncio.sleep(0.1)
    return player.state()


@needs_mpv
async def test_real_mpv_plays_through_the_proxy_from_the_start_time(real_player, real_sites):
    player, proxy = real_player
    await player.load(real_sites.url("/real/clip.mp4"), item_key="clip", start=12, title="Clip")
    state = await wait_for(player, lambda s: s.status == "playing" and (s.position or 0) >= 12)
    assert 12 <= state.position < 19 and abs(state.duration - 20) < 1 and "seek" in state.capabilities
    await player.control("seek", 3)
    await player.control("pause")
    state = await wait_for(player, lambda s: s.status == "paused" and (s.position or 99) < 6)
    assert any(d.allowed and d.host == "media.example" for d in proxy.decisions)
    assert "/real/clip.mp4" in real_sites.media.paths()


@needs_mpv
async def test_real_mpv_hls_segment_to_private_address_is_refused(real_player, real_sites):
    player, proxy = real_player
    await player.load(real_sites.url("/real/evil.m3u8"), item_key="evil")
    await asyncio.sleep(1)
    await wait_for(player, lambda s: s.status in ("ended", "failed") or (s.position or 0) > 4.5, 30)
    assert "/real/seg0.ts" in real_sites.media.paths()
    assert not real_sites.local.requests  # nothing reached the "private" server
    assert any(not d.allowed and d.host == "127.0.0.1" for d in proxy.decisions)


@needs_mpv
async def test_real_mpv_redirect_to_private_address_is_refused(real_player, real_sites):
    player, proxy = real_player
    await player.load(real_sites.url("/to-local"), item_key="redirect")
    state = await wait_for(player, lambda s: s.status in ("failed", "ended"))
    assert state.status == "failed"
    assert not real_sites.local.requests
    assert any(not d.allowed and d.host == "127.0.0.1" for d in proxy.decisions)


@needs_mpv
async def test_real_mpv_playlist_cannot_read_local_files(real_player, real_sites):
    player, _proxy = real_player
    await player.load(real_sites.url("/real/local.m3u8"), item_key="local")
    state = await wait_for(player, lambda s: s.status in ("failed", "ended"))
    assert state.status == "failed" and state.position is None
