"""The real ``mpv`` (``--vo=null --ao=null``, no display or sound card) playing media made by
``ffmpeg``, through the ``FilteringProxy``: the first URL, every HLS segment and every redirect
hop go through the address rules. A playlist whose second segment points at ``127.0.0.1`` and a
redirect to ``127.0.0.1`` never reach the local server, and a playlist cannot read local files.
Also the mirroring window: the Y4M stream the sink writes is decoded by the real mpv."""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess

import pytest
from couchloom_adapters.testing.network import policy_for
from couchloom_adapters.testing.web import Sites

from couchloom_media.mirror import MpvY4MSink
from couchloom_media.mpv import DirectPlayer, MpvProcess
from couchloom_media.proxy import FilteringProxy

FFMPEG = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
SOURCE = ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25", "-f", "lavfi", "-i", "sine=f=440"]


@pytest.fixture(scope="module")
def real_media(tmp_path_factory):
    root = tmp_path_factory.mktemp("real")
    subprocess.run(
        [*FFMPEG, *SOURCE, "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
         "-movflags", "+faststart", "-shortest", str(root / "clip.mp4")],
        check=True,
    )  # fmt: skip
    subprocess.run(
        [*FFMPEG, *SOURCE, "-t", "2", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
         "-shortest", str(root / "short.mp4")],
        check=True,
    )  # fmt: skip
    subprocess.run(
        [*FFMPEG, "-i", str(root / "clip.mp4"), "-c", "copy", "-f", "hls", "-hls_time", "4",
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
    """Wait for the player's announcements until ``check(state)`` holds."""
    changed = asyncio.Event()
    player.listeners.append(lambda _state: changed.set())
    async with asyncio.timeout(timeout):
        while not check(player.state()):
            changed.clear()
            await changed.wait()
    return player.state()


async def test_plays_through_the_proxy_from_the_start_time(real_player, real_sites):
    player, proxy = real_player
    await player.load(real_sites.url("/real/clip.mp4"), item_key="clip", start=12, title="Clip")
    state = await wait_for(player, lambda s: s.status == "playing" and (s.position or 0) >= 12)
    assert 12 <= state.position < 19 and abs(state.duration - 20) < 1 and "seek" in state.capabilities
    assert state.title == "Clip" and state.volume.level is not None
    await player.control("seek", 3)
    await player.control("pause")
    state = await wait_for(player, lambda s: s.status == "paused" and (s.position or 99) < 6)
    assert state.rate == 0.0
    await player.control("volume_set", 0.3)
    await player.control("mute")
    state = await wait_for(player, lambda s: s.volume.level == 0.3 and s.volume.muted)
    assert any(d.allowed and d.host == "media.example" for d in proxy.decisions)
    assert "/real/clip.mp4" in real_sites.media.paths()
    await player.control("stop")
    assert player.state().status == "ended"


async def test_a_local_transfer_plays_to_its_end_without_the_proxy(real_player, real_media):
    player, proxy = real_player
    await player.load(str(real_media / "short.mp4"), item_key="transfer", network=False)
    state = await wait_for(player, lambda s: s.status in ("ended", "failed"))
    assert state.status == "ended" and state.problem is None
    assert proxy.decisions == []  # nothing went to the network


async def test_hls_segment_to_private_address_is_refused(real_player, real_sites):
    player, proxy = real_player
    await player.load(real_sites.url("/real/evil.m3u8"), item_key="evil")
    await wait_for(player, lambda s: s.status in ("ended", "failed") or (s.position or 0) > 4.5, 30)
    assert "/real/seg0.ts" in real_sites.media.paths()
    assert not real_sites.local.requests  # nothing reached the "private" server
    assert any(not d.allowed and d.host == "127.0.0.1" for d in proxy.decisions)


async def test_redirect_to_private_address_is_refused(real_player, real_sites):
    player, proxy = real_player
    await player.load(real_sites.url("/to-local"), item_key="redirect")
    state = await wait_for(player, lambda s: s.status in ("failed", "ended"))
    assert state.status == "failed"
    assert not real_sites.local.requests
    assert any(not d.allowed and d.host == "127.0.0.1" for d in proxy.decisions)


async def test_playlist_cannot_read_local_files(real_player, real_sites):
    player, _proxy = real_player
    await player.load(real_sites.url("/real/local.m3u8"), item_key="local")
    state = await wait_for(player, lambda s: s.status in ("failed", "ended"))
    assert state.status == "failed" and state.position is None


async def test_mirroring_window_decodes_every_frame(tmp_path):
    import av

    log = tmp_path / "mpv.log"
    sink = MpvY4MSink(shutil.which("mpv"), extra_args=("--vo=null", "--ao=null", f"--log-file={log}"))
    # A portrait size whose chroma lines FFmpeg pads (24 bytes wide, stored 32): padding written
    # into the stream breaks the Y4M framing ("error reading packet: Invalid data").
    for _ in range(5):
        await sink.video(av.VideoFrame(width=48, height=64, format="rgb24"))
    proc = sink.proc
    await sink.close()
    assert proc.returncode == 0
    text = log.read_text()
    # mpv 0.35 writes "Video --vid=1 (rawvideo 48x64 ..." and "video EOF reached"; 0.41 pads the
    # track line with spaces and ends the stream with "[vf] filter output EOF".
    assert re.search(r"Video\s+--vid=1\s+\(rawvideo 48x64", text)
    assert re.search(r"video EOF reached|\[vf\] filter output EOF", text)
    assert "error reading packet" not in text and "Invalid data" not in text
