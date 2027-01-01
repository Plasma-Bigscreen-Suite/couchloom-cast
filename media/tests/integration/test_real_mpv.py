"""The real ``mpv`` (``--vo=null --ao=null``, no display or sound card) playing media made by
``ffmpeg``, through the ``FilteringProxy``: the first URL, every HLS segment and every redirect
hop go through the address rules. A playlist whose second segment points at ``127.0.0.1`` and a
redirect to ``127.0.0.1`` never reach the local server, and a playlist cannot read local files.
Also the mirroring window: the pictures it writes are shown by the real mpv, each as it arrives."""

from __future__ import annotations

import asyncio
import contextlib
import json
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


async def test_stopped_while_it_opens_it_never_plays(real_player, real_media):
    player, _proxy = real_player
    states = []
    player.listeners.append(states.append)
    await player.load(str(real_media / "clip.mp4"), item_key="clip", network=False)
    assert player.state().status == "opening"
    await player.control("stop")
    await asyncio.sleep(1.0)
    assert {s.status for s in states if s} == {"opening", "ended"} and player.state().status == "ended"
    await window_closed(player)
    assert await player.process.command("get_property", "idle-active") is True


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


# Where mpv puts each size on a 1920x1080 television, with "Fill the screen in landscape" on and off:
# left, top, width, height. A 20:9 phone at 720p, 1080p and on a slow link, turned; 16:9; a tablet.
PLACES = [
    ((1280, 570), (0, 0, 1920, 1080), (0, 112, 1920, 855)),
    ((570, 1280), (719, 0, 481, 1080), (719, 0, 481, 1080)),
    ((1920, 854), (0, 0, 1920, 1080), (0, 113, 1920, 854)),
    ((854, 1920), (720, 0, 480, 1080), (720, 0, 480, 1080)),
    ((640, 284), (0, 0, 1920, 1080), (0, 114, 1920, 852)),
    ((284, 640), (720, 0, 479, 1080), (720, 0, 479, 1080)),
    ((1280, 720), (0, 0, 1920, 1080), (0, 0, 1920, 1080)),
    ((1024, 768), (240, 0, 1440, 1080), (240, 0, 1440, 1080)),
]


def places(log) -> list[tuple[int, ...]]:
    """Every place mpv's window gave a picture, in turn, from its log."""
    found = re.findall(r"Video display: .* -> \((\d+), (\d+)\) (\d+)x(\d+)", log.read_text())
    return [tuple(map(int, place)) for place in found]


@pytest.mark.parametrize("fill", [True, False], ids=["filled", "whole"])
async def test_the_phone_turns_and_a_landscape_picture_fills_the_screen(tmp_path, fill):
    """A television without a screen: mpv's text output, 1920 by 1080 (and a line it keeps free)."""
    screen = ("--vo=tct", "--vo-tct-algo=plain", "--vo-tct-width=1920", "--vo-tct-height=1081")
    log = tmp_path / "mpv.log"
    window = MpvWindow(
        shutil.which("mpv"),
        extra_args=(*screen, "--monitorpixelaspect=0.5", f"--log-file={log}"),
        fill=lambda: fill,
    )
    for size, filled, whole in PLACES:
        before = places(log) if log.exists() else []
        async with asyncio.timeout(20):
            while (now := places(log) if log.exists() else []) == before:
                await window.show(picture(*size))
                await asyncio.sleep(0.05)
        wanted = filled if fill else whole
        # A picture is cut by whole pixels of its own, so a few of the screen's may be left over.
        assert all(abs(a - b) <= 5 for a, b in zip(now[-1], wanted, strict=True)), (size, now[-1])
    assert window.proc.poll() is None  # the same mpv, which was never opened again
    await window.close()


def film_on_a_phone(width: int, height: int, aside: float = 0):
    """A 16:9 film in full screen on a longer phone: lit, with the phone's black at its left and right.
    ``aside``: how far a player that keeps clear of the camera puts it to the right, of the width."""
    frame = picture(width, height, 16)
    luma = frame.planes[0]
    film = height * 16 // 9
    side = (width - film) // 2 + round(aside * width)
    row = (bytes([16]) * side + bytes([200]) * film).ljust(luma.line_size, bytes([16]))
    luma.update(row * height)
    return frame


async def on_the_screen(window: MpvWindow, log, shot) -> tuple[float, float, float, float]:
    """Where the film is now, in the screen's pixels: its left, the picture's top, the film's width, the
    picture's height."""
    import av

    shot.unlink(missing_ok=True)  # never an earlier one
    # Over the window's own connection: mpv opens no other beside it.
    asyncio.get_running_loop().remove_reader(window._control)
    ask = {"command": ["screenshot-to-file", str(shot), "video"], "request_id": 7}
    window._control.send(json.dumps(ask).encode() + b"\n")
    said = b""
    while b'"request_id":7' not in said:
        await asyncio.sleep(0.05)
        with contextlib.suppress(BlockingIOError):
            said += window._control.recv(65536)
    window._listen()
    left, top, across, down = places(log)[-1]
    with av.open(str(shot)) as png:
        shown = next(png.decode(video=0)).reformat(format="gray")
    row = bytes(shown.planes[0])[shown.height // 2 * shown.planes[0].line_size :][: shown.width]
    lit = [n for n, shade in enumerate(row) if shade > 100]
    # From the picture's own columns to the screen's.
    scale = across / shown.width
    return left + lit[0] * scale, top, (lit[-1] + 1 - lit[0]) * scale, down


@pytest.mark.parametrize("size", [(1280, 570), (1920, 854)])
@pytest.mark.parametrize("fill", [True, False], ids=["filled", "whole"])
@pytest.mark.parametrize("aside", [0, 86 / 2424, -86 / 2424], ids=["centred", "right", "left"])
async def test_a_film_on_the_phone_fills_a_4k_television(tmp_path, size, fill, aside):
    """A 3840x2160 screen at a desktop scale of 225 %, 1707x960 to the desktop: a full-screen window on
    it is given all 3840x2160 pixels, which is what this mpv has. With the whole phone shown the film
    has black on all four sides and 63 % of the screen; filled, it has all of it."""
    log, shot = tmp_path / "mpv.log", tmp_path / "shown.png"
    window = MpvWindow(
        shutil.which("mpv"),
        extra_args=(
            "--vo=tct", "--vo-tct-algo=plain", "--vo-tct-width=3840", "--vo-tct-height=2161",
            "--monitorpixelaspect=0.5", f"--log-file={log}",
        ),
        fill=lambda: fill,
    )  # fmt: skip
    film = film_on_a_phone(*size, aside)

    async def show(seconds: float) -> None:
        until = time.monotonic() + seconds
        while time.monotonic() < until or not (log.exists() and places(log)):
            await window.show(film)
            await asyncio.sleep(0.05)

    def fills(film_left, top, film_across, down) -> bool:
        return film_left <= 8 and top <= 8 and film_across >= 3840 - 16 and down >= 2160 - 16

    seen = None
    try:
        async with asyncio.timeout(60):  # mpv draws this screen as text: it is a second or more behind
            # One that is not in the middle has to be there for a while first. Uncut, it never moves.
            await show(3 if aside and not fill else 0)
            seen = await on_the_screen(window, log, shot)
            while fill and aside and not fills(*seen):
                await show(0.3)
                seen = await on_the_screen(window, log, shot)
    except TimeoutError:
        pytest.fail(f"after a minute the film does not fill the screen (left, top, width, height): {seen}")
    finally:
        await window.close()
    if fill:
        assert fills(*seen), seen
    else:
        film_left, top, film_across, down = seen
        assert abs(top - 225) <= 3 and abs(film_left - 400 - aside * 3840) <= 5
        assert abs(film_across * down / (3840 * 2160) - 0.63) < 0.01


async def test_the_setting_changes_the_picture_that_is_on_the_screen(tmp_path):
    on = False
    window = MpvWindow(
        shutil.which("mpv"),
        extra_args=("--vo=null", f"--log-file={tmp_path}/mpv.log"),
        fill=lambda: on,
    )
    for turn in range(3):
        on = turn == 1
        for _ in range(5):
            await window.show(picture(1280, 570))
            await asyncio.sleep(0.05)
    assert window.proc.poll() is None
    await window.close()
    log = (tmp_path / "mpv.log").read_text()
    assert re.findall(r"VO: \[null\] (\d+x\d+)", log) == ["1280x570", "1012x570", "1280x570"]


async def test_a_film_waits_in_the_background_and_comes_back_in_a_new_window(real_player, real_media):
    player, _proxy = real_player
    await player.load(str(real_media / "clip.mp4"), item_key="clip", network=False)
    await wait_for(player, lambda s: s.status == "playing" and (s.position or 0) > 0.5)
    await player.background(True)
    assert (player.state().status, player.state().background) == ("paused", True)
    await asyncio.sleep(0.3)
    stood = await player.process.command("get_property", "time-pos")
    await asyncio.sleep(0.5)
    assert await player.process.command("get_property", "time-pos") == stood
    began = time.monotonic()
    await player.background(False)
    state = await wait_for(player, lambda s: s.status == "playing" and (s.position or 0) > stood + 0.2)
    assert time.monotonic() - began < 2 and state.position < stood + 2 and not state.background
    assert await player.process.command("get_property", "vo-configured") is True
    # the next film does not open in the window that was left
    await player.background(True)
    await player.load(str(real_media / "short.mp4"), item_key="short", network=False)
    state = await wait_for(player, lambda s: s.item_key == "short" and s.status == "playing")
    assert not state.background
