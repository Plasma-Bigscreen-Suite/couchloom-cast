"""The mirroring window's process against a stand-in ``mpv`` that reads pictures from its pipe."""

from __future__ import annotations

import asyncio
import gc
import json
import os
import time

import pytest

from couchloom_media.mirror_video import BLOCK, LatestFrame, MpvWindow, WindowError, pgmyuv

# Writes one JSON line per picture it was given: its size, the first Y, U and V value.
READER = """\
import json, os, sys
out = open(os.environ["PICTURES"], "a", buffering=1)
start = {"argv": sys.argv[1:], "env": sorted(os.environ), "home": os.environ.get("HOME")}
out.write(json.dumps(start) + "\\n")
pipe = sys.stdin.buffer
while pipe.readline() == b"P5\\n":
    comment = pipe.readline()
    width, rows = map(int, pipe.readline().split())
    assert comment[:1] == b"#" and pipe.readline() == b"255\\n"
    data = pipe.read(width * rows)
    height = rows * 2 // 3
    luma = width * height
    out.write(json.dumps([width, height, data[0], data[luma], data[luma + width // 2]]) + "\\n")
"""


def picture(width: int, height: int, y: int = 100, u: int = 60, v: int = 200):
    import av

    frame = av.VideoFrame(width, height, "yuv420p")
    for plane, value in zip(frame.planes, (y, u, v), strict=True):
        plane.update(bytes([value]) * plane.buffer_size)
    return frame


def lines(path) -> list:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


async def until(check, within: float = 10.0):
    async with asyncio.timeout(within):
        while not (value := check()):
            await asyncio.sleep(0.01)
    return value


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_only_the_newest_picture_waits():
    slot = LatestFrame()
    waiting = asyncio.create_task(slot.get())
    await asyncio.sleep(0)
    assert slot.pending == 0 and not waiting.done()
    for n in range(5):
        slot.put(n)
    assert slot.pending == 1 and slot.dropped == 4
    assert await waiting == 4 and slot.pending == 0
    slot.put(5)
    assert await slot.get() == 5 and slot.dropped == 4


@pytest.mark.parametrize("size", [(1280, 720), (48, 64), (64, 48), (570, 1280)])
def test_a_picture_is_written_without_padding_in_whole_blocks(size):
    width, height = size
    image = pgmyuv(picture(width, height))
    assert len(image) % BLOCK == 0  # or its end would wait in FFmpeg's reader for the next picture
    pixels = width * height
    head, body = image[: -pixels * 3 // 2], image[-pixels * 3 // 2 :]
    assert head.startswith(b"P5\n#.") and head.endswith(f".\n{width} {height * 3 // 2}\n255\n".encode())
    assert head.count(b"\n") == 4
    assert body[:pixels] == bytes([100]) * pixels
    row = bytes([60]) * (width // 2) + bytes([200]) * (width // 2)
    assert body[pixels:] == row * (height // 2)


def test_an_odd_size_and_another_format_become_even_yuv420p():
    import av

    image = pgmyuv(av.VideoFrame(571, 1279, "rgb24"))
    assert b"\n570 1917\n255\n" in image[:BLOCK] and len(image) % BLOCK == 0


async def test_one_window_shows_every_size(tmp_path, stub_binary, monkeypatch):
    out = tmp_path / "pictures"
    monkeypatch.setenv("COUCHLOOM_SECRET", "not for mpv")
    window = MpvWindow(
        str(stub_binary("mpv", READER)),
        env={"PICTURES": str(out), "HOME": "/nowhere"},
        extra_args=("--vo=null",),
    )
    assert window.proc is None  # no black window before there is a picture
    for size in [(64, 48), (48, 64), (128, 96)]:
        await window.show(picture(*size))
    pid = window.proc.pid
    await until(lambda: len(lines(out)) == 4)
    start, *shown = lines(out)
    assert [entry[:2] for entry in shown] == [[64, 48], [48, 64], [128, 96]]
    assert all(entry[2:] == [100, 60, 200] for entry in shown)
    assert start["argv"][-2:] == ["--vo=null", "-"] and start["home"] == "/nowhere"
    assert "COUCHLOOM_SECRET" not in start["env"]
    for argument in ("--fs", "--keepaspect=yes", "--osd-level=0", "--input-default-bindings=no",
                     "--stop-screensaver=always", "--cache-pause=no", "--demuxer-readahead-secs=0",
                     "--untimed", "--vf=format:colormatrix=bt.601"):  # fmt: skip
        assert argument in start["argv"], argument
    await window.close()
    assert not alive(pid)
    await window.close()  # twice is harmless


async def test_the_colours_of_an_hd_encoder(tmp_path, stub_binary):
    out = tmp_path / "pictures"
    window = MpvWindow(str(stub_binary("mpv", READER)), env={"PICTURES": str(out)})
    frame = picture(64, 48)
    frame.colorspace = 1
    await window.show(frame)
    await until(lambda: lines(out))
    await window.close()
    assert "--vf=format:colormatrix=bt.709" in lines(out)[0]["argv"]


async def test_a_window_that_cannot_open_or_dies_says_so(stub_binary, tmp_path):
    missing = MpvWindow(str(tmp_path / "no-mpv"))
    with pytest.raises(WindowError, match="did not start"):
        await missing.show(picture(16, 16))
    await missing.close()
    gone = MpvWindow(str(stub_binary("gone", "import sys\nsys.exit(4)\n")))
    with pytest.raises(WindowError, match="mpv stopped"):
        for _ in range(100):
            await gone.show(picture(1280, 720))
    await gone.close()
    assert gone.proc.returncode == 4


async def test_closing_frees_a_blocked_picture_even_of_an_mpv_that_ignores_it(stub_binary, tmp_path):
    ready = tmp_path / "ready"
    source = (
        "import signal, sys, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"open({str(ready)!r}, 'w').close()\ntime.sleep(60)\n"
    )
    window = MpvWindow(str(stub_binary("stuck", source)))
    window.quit_timeout = 0.2
    blocked = asyncio.create_task(window.show(picture(1280, 720)))
    await until(ready.exists)
    await asyncio.sleep(0.05)
    assert not blocked.done()  # and the event loop is free meanwhile
    started = time.monotonic()
    await window.close()
    assert time.monotonic() - started < 2 and window.proc.returncode == -9
    with pytest.raises(WindowError):
        await blocked


async def test_a_session_that_ends_while_the_window_opens_leaves_no_process(stub_binary, tmp_path):
    out = tmp_path / "pictures"
    window = MpvWindow(str(stub_binary("mpv", READER)), env={"PICTURES": str(out)})
    showing = asyncio.create_task(window.show(picture(1280, 720)))
    await asyncio.sleep(0)
    showing.cancel()
    await window.close()
    assert window.proc is None or window.proc.poll() is not None


async def test_a_picture_broken_off_by_a_shutdown_is_not_an_error_in_the_log(stub_binary, tmp_path, caplog):
    """Its writer and ``close`` canceled, nobody asks how it went: asyncio then logged a traceback."""
    ready = tmp_path / "ready"
    source = f"import time\nopen({str(ready)!r}, 'w').close()\ntime.sleep(60)\n"
    window = MpvWindow(str(stub_binary("stuck", source)))
    showing = asyncio.create_task(window.show(picture(1280, 720)))
    await until(ready.exists)
    writing = window._writing
    showing.cancel()
    closing = asyncio.create_task(window.close())
    await asyncio.sleep(0)
    closing.cancel()
    await asyncio.gather(showing, closing, return_exceptions=True)
    await until(writing.done)
    await asyncio.sleep(0)
    window._writing = None
    del writing, showing, closing
    gc.collect()
    await asyncio.sleep(0)
    assert "never retrieved" not in caplog.text
    await window.close()
