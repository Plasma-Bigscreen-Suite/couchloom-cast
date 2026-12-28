"""The real ``mpv`` (``--vo=null --ao=null``, no display or sound card) playing media made by
``ffmpeg``, through the ``FilteringProxy``: the first URL, every HLS segment and every redirect
hop go through the address rules. A playlist whose second segment points at ``127.0.0.1`` and a
redirect to ``127.0.0.1`` never reach the local server, and a playlist cannot read local files.
Also the mirroring window: the pictures it writes are shown by the real mpv, each as it arrives."""

from __future__ import annotations

import asyncio
import random
import re
import shutil
import subprocess
import time

import pytest
from couchloom_adapters.testing.network import policy_for
from couchloom_adapters.testing.web import Sites

from couchloom_media.mirror_video import MpvWindow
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
    for name, source, seconds in (
        ("still.png", "testsrc2=size=320x180:rate=1", "1"),
        ("still.jpg", "testsrc2=size=320x180:rate=1", "1"),
        ("moving.gif", "testsrc2=size=64x36:rate=10", "0.5"),
    ):
        subprocess.run([*FFMPEG, "-f", "lavfi", "-i", source, "-t", seconds, str(root / name)], check=True)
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


async def window_closed(player: DirectPlayer) -> None:
    """mpv answers ``stop`` first and closes its window right after."""
    async with asyncio.timeout(10):
        while await player.process.command("get_property", "vo-configured"):
            await asyncio.sleep(0.05)


async def test_plays_through_the_proxy_from_the_start_time(real_player, real_sites):
    player, proxy = real_player
    states = []
    player.listeners.append(states.append)
    await player.load(real_sites.url("/real/clip.mp4"), item_key="clip", start=12, title="Clip")
    state = await wait_for(player, lambda s: s.status == "playing" and (s.position or 0) >= 12)
    assert 12 <= state.position < 19 and abs(state.duration - 20) < 1 and "seek" in state.capabilities
    assert state.title == "Clip" and state.volume.level is not None
    # Never announced as playing without them, not even for a moment.
    playing = [s for s in states if s and s.status == "playing"]
    assert all(s.duration and "seek" in s.capabilities and not s.live for s in playing)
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
    # Full screen, so its last picture must not stay over everything else on the TV.
    assert await player.process.command("get_property", "fullscreen") is True
    await window_closed(player)


@pytest.mark.parametrize("name", ["still.png", "still.jpg", "moving.gif"])
async def test_a_photo_stays_until_it_is_stopped(real_player, real_media, name):
    player, _proxy = real_player
    states = []
    player.listeners.append(states.append)
    await player.load(str(real_media / name), item_key="photo", network=False, image=True)
    await wait_for(player, lambda s: s.status == "playing")
    await asyncio.sleep(6.5)  # mpv's own time for a still picture is 5 seconds
    assert {s.status for s in states if s} == {"opening", "playing"}
    state = player.state()
    assert state.capabilities == ("stop",) and state.duration is None and not state.live
    assert await player.process.command("get_property", "vo-configured") is True
    await player.control("stop")
    assert player.state().status == "ended"
    await window_closed(player)


async def test_the_next_item_is_announced_with_its_own_duration(real_player, real_media):
    player, _proxy = real_player
    await player.load(str(real_media / "clip.mp4"), item_key="first", network=False)
    await wait_for(player, lambda s: s.status == "playing")
    states = []
    player.listeners.append(states.append)
    await player.load(str(real_media / "short.mp4"), item_key="second", network=False)
    await wait_for(player, lambda s: s.status == "ended")
    second = [s for s in states if s.item_key == "second"]
    assert all(s.duration is None or abs(s.duration - 2) < 1 for s in second)
    playing = [s for s in second if s.status == "playing"]
    assert playing and all(s.duration and "seek" in s.capabilities for s in playing)


async def test_hls_segment_to_private_address_is_refused(real_player, real_sites):
    player, proxy = real_player
    await player.load(real_sites.url("/real/evil.m3u8"), item_key="evil")

    def refused() -> bool:
        return any(not d.allowed and d.host == "127.0.0.1" for d in proxy.decisions)

    await wait_for(
        player, lambda s: s.status in ("ended", "failed") or (refused() and (s.position or 0) > 4.5), 30
    )
    assert "/real/seg0.ts" in real_sites.media.paths()
    assert not real_sites.local.requests  # nothing reached the "private" server
    assert refused()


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


def picture(width: int, height: int, shade: int = 90):
    import av

    frame = av.VideoFrame(width, height, "yuv420p")
    for plane, value in zip(frame.planes, (shade, 128, 128), strict=True):
        plane.update(bytes([value]) * plane.buffer_size)
    return frame


def flips(stats) -> list[float]:
    """When mpv put a picture on the screen, from ``--dump-stats``."""
    return [int(line.split()[0]) / 1e9 for line in stats.read_text().splitlines() if "end video-flip" in line]


def mirroring_window(folder, *arguments: str) -> MpvWindow:
    extra = ("--vo=null", f"--log-file={folder}/mpv.log", f"--dump-stats={folder}/stats", *arguments)
    return MpvWindow(shutil.which("mpv"), extra_args=extra)


async def write_out(window: MpvWindow, size: tuple[int, int]) -> None:
    """mpv does not flush its stats when it is ended: push what matters out with more of them."""
    for _ in range(80):
        await window.show(picture(*size))
        await asyncio.sleep(0.005)


async def test_one_mirroring_window_shows_every_size(tmp_path):
    window = mirroring_window(tmp_path)
    # A portrait size whose chroma lines FFmpeg pads (24 bytes wide, stored 32), and turned.
    sizes = [(48, 64)] * 5 + [(64, 48)] * 5 + [(1280, 720)] * 5
    for size in sizes:
        await window.show(picture(*size))
        await asyncio.sleep(0.05)
    await write_out(window, sizes[-1])
    assert window.proc.poll() is None  # the same mpv, still there
    await window.close()
    assert window.proc.poll() is not None
    assert len(flips(tmp_path / "stats")) >= len(sizes)
    log = (tmp_path / "mpv.log").read_text()
    turned = re.findall(r"VO: \[null\] (\d+x\d+)", log)
    assert turned == ["48x64", "64x48", "1280x720"]
    assert "error reading packet" not in log and "Invalid" not in log


async def test_mirrored_pictures_are_shown_as_they_arrive(tmp_path):
    """A slow, uneven sender: no picture waits for others to come. (A pipe that claims 30 pictures a
    second made mpv pause until 30 of them were there: 5 seconds at this rate.)"""
    window = mirroring_window(tmp_path)
    rhythm = random.Random(7)
    given = []
    for n in range(48):
        given.append(time.monotonic())
        await window.show(picture(576, 1280, 40 + n))
        # about six a second; then a still screen that is repeated once a second
        await asyncio.sleep(rhythm.uniform(0.05, 0.3) if n < 42 else 1.0)
    await write_out(window, (576, 1280))
    await window.close()
    shown = flips(tmp_path / "stats")[: len(given)]
    assert len(shown) == len(given)
    # mpv's clock is its own, so distances are compared. Its start holds back the first pictures.
    for n in range(5, len(given)):
        waited, seen = given[n] - given[n - 1], shown[n] - shown[n - 1]
        assert seen < waited + 0.25, (
            f"picture {n} came {waited:.2f} s after the last, shown after {seen:.2f} s"
        )
