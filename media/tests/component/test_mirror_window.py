"""The mirroring window's process against a stand-in ``mpv`` that reads pictures from its pipe."""

from __future__ import annotations

import asyncio
import gc
import json
import os
import time
from types import SimpleNamespace

import pytest

from couchloom_media.mirror_video import BLOCK, LatestFrame, MpvWindow, WindowError, pgmyuv, sides

# Writes one JSON line per picture it was given: its size, the first Y, U and V value.
READER = """\
import json, os, socket, sys
out = open(os.environ["PICTURES"], "a", buffering=1)
[control] = [a.rpartition("/")[2] for a in sys.argv if a.startswith("--input-ipc-client=fd://")]
control = socket.socket(fileno=int(control))
for line in os.environ.get("SCREEN", "").split(";"):
    control.sendall(line.encode() + b"\\n")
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


# Every size the phones send, and what is left of it on a 16:9 television: what is cut off each side.
PHONES = [
    ((1280, 570), 134), ((570, 1280), 0),  # a 20:9 phone at 720p, turned
    ((1920, 854), 200), ((1920, 856), 200), ((854, 1920), 0), ((856, 1920), 0),  # at 1080p
    ((960, 428), 100), ((640, 284), 68), ((640, 286), 66), ((320, 142), 34),  # on a slow link
    ((284, 640), 0), ((428, 960), 0),
    ((1280, 720), 0), ((1920, 1080), 0),  # as wide as the screen
    ((1280, 592), 114), ((2560, 1080), 320), ((1280, 716), 4),  # 19.5:9, 21:9, a hair too wide
    ((1024, 768), 0), ((1280, 800), 0), ((1000, 1000), 0), ((768, 1024), 0),  # tablets, a foldable
]  # fmt: skip


@pytest.mark.parametrize(("size", "cut"), PHONES)
def test_only_a_picture_wider_than_the_screen_loses_its_sides(size, cut):
    width, height = size
    assert sides(width, height, 16 / 9) == cut and cut % 2 == 0
    if cut:  # what is left has the screen's shape, to a quarter of a percent at the phones' sizes
        assert abs((width - 2 * cut) / height / (16 / 9) - 1) < (0.0025 if width >= 640 else 0.01)


def test_the_sides_follow_the_screens_own_shape():
    assert sides(1280, 570, 3840 / 2160) == sides(1280, 570, 1707 / 960) == 134  # whatever its scale
    assert sides(1280, 570, 4096 / 2160) == 100
    assert sides(1280, 570, 2560 / 1080) == 0  # wider than the phone: nothing to cut
    assert sides(1280, 570, 1080 / 1920) == 0  # a screen on its side would show a quarter of it


def test_a_picture_without_its_sides_keeps_every_colour_in_place():
    import av

    width, height, cut = 16, 4, 4
    frame = av.VideoFrame(width, height, "yuv420p")
    for plane, wide, first in zip(frame.planes, (width, width // 2, width // 2), (0, 100, 200), strict=True):
        row = bytes(range(first, first + wide)).ljust(plane.line_size, b"\0")
        plane.update(row * (plane.buffer_size // plane.line_size))
    image = pgmyuv(frame, cut, cut)
    assert len(image) % BLOCK == 0 and b"\n8 6\n255\n" in image
    assert image[-48:-16] == bytes(range(4, 12)) * 4
    assert image[-16:] == (bytes(range(102, 106)) + bytes(range(202, 206))) * 2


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


def screen_says(**properties) -> str:
    names = {"width": "display-width", "height": "display-height", "focused": "focused"}
    changes = [
        {"event": "property-change", "name": names[name], "data": value} for name, value in properties.items()
    ]
    return ";".join(["not json", "[]", '{"event": "idle"}', *map(json.dumps, changes)])


async def sizes_shown(out, count: int) -> list:
    await until(lambda: len(lines(out)) == count + 1)
    return [entry[:2] for entry in lines(out)[1:]]


async def test_a_landscape_picture_fills_the_screen_and_the_setting_counts_at_once(tmp_path, stub_binary):
    out, on = tmp_path / "pictures", True
    window = MpvWindow(str(stub_binary("mpv", READER)), env={"PICTURES": str(out)}, fill=lambda: on)
    for size in [(1280, 570), (570, 1280), (1280, 570)]:
        await window.show(picture(*size))
    pid = window.proc.pid
    on = False
    await window.show(picture(1280, 570))
    on = True
    await window.show(picture(1280, 570))
    assert await sizes_shown(out, 5) == [[1012, 570], [570, 1280], [1012, 570], [1280, 570], [1012, 570]]
    assert window.proc.pid == pid  # one window for all of it
    await window.close()


def film(left: int, right: int, *, width: int = 1280, height: int = 570):
    """A film with this much of the phone's black at its left and right."""
    frame = picture(width, height, 16, 128, 128)
    luma = frame.planes[0]
    row = bytes([16]) * left + bytes([200]) * (width - left - right)
    luma.update(row.ljust(luma.line_size, bytes([16])) * height)
    return frame


async def test_a_film_that_is_not_in_the_middle_loses_only_its_black(tmp_path, stub_binary, monkeypatch):
    """As one phone's player shows it, turned one way and the other, and the home screen in between."""
    now = [100.0]
    # The window's clock alone: with ``time.monotonic`` itself stopped, asyncio would never wake up again.
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr("couchloom_media.mirror_video.time", clock)
    out, on = tmp_path / "pictures", True
    # The first and the last column of the picture's middle row, in place of the colours.
    source = READER.replace("data[0], data[luma],", "data[luma // 2], data[luma // 2 + width - 1],")
    window = MpvWindow(str(stub_binary("mpv", source)), env={"PICTURES": str(out)}, fill=lambda: on)

    async def shown(frame, pictures=20) -> list:
        for _ in range(pictures):
            now[0] += 0.25
            await window.show(frame)
        count = len(await until(lambda: len(lines(out)) == 1 + round((now[0] - 100) * 4) and lines(out)))
        return [entry[:4] for entry in lines(out)[count - pictures :]]

    for bars in [(178, 87), (87, 178)]:
        seen = await shown(film(*bars))
        assert [entry[0] for entry in seen] == [1012] * 20  # always as wide as the screen
        assert seen[-1] == [1012, 570, 200, 200]  # the film from edge to edge
        assert 16 in seen[0][2:]  # before it was sure
        assert (await shown(picture(1280, 570)))[-1] == [1012, 570, 100, 100]
    await shown(film(178, 87))
    on = False
    assert await shown(film(178, 87), 1) == [[1280, 570, 16, 16]]  # the whole phone, at once
    on = True
    assert (await shown(film(178, 87), 1))[0][2:] == [16, 200]  # and from the middle again
    await window.close()


@pytest.mark.parametrize(
    ("said", "width"),
    [
        (screen_says(width=3840, height=2160), 1012),
        (screen_says(width=1707, height=960), 1012),  # the same screen as a desktop at 225 % counts it
        (screen_says(width=2560, height=1080), 1280),  # nothing to cut: it is as wide as the phone
        (screen_says(width=None, height=None), 1012),  # not known (yet): a television's shape
        (screen_says(width=3840), 1012),
    ],
)
async def test_the_window_asks_mpv_for_the_screens_shape(tmp_path, stub_binary, said, width):
    out = tmp_path / "pictures"
    env = {"PICTURES": str(out), "SCREEN": said}
    window = MpvWindow(str(stub_binary("mpv", READER)), env=env, fill=lambda: True)
    await window.show(picture(1280, 570))
    await until(lambda: lines(out))  # it has said what it says
    await window.show(picture(1280, 570))
    assert (await sizes_shown(out, 2))[-1] == [width, 570]
    assert (window.opened is None) is ("null" in said)  # once mpv knows its screen, there is a window
    await window.close()


@pytest.mark.parametrize(
    ("said", "lost"),
    [
        ([], False),
        ([False], False),  # not opened yet
        ([False, True], False),
        ([True, False, False], True),
        ([True, False, True], False),
        ([True, None], True),  # mpv cannot say any more
    ],
)
async def test_since_when_the_window_has_not_had_the_keyboard(tmp_path, stub_binary, said, lost):
    out = tmp_path / "pictures"
    env = {"PICTURES": str(out), "SCREEN": ";".join(screen_says(focused=value) for value in said)}
    window = MpvWindow(str(stub_binary("mpv", READER)), env=env)
    before, told = time.monotonic(), []
    window.told = lambda *news: told.append(news)
    window.prepare(picture(64, 48))  # it starts without a picture
    await until(lambda: lines(out))
    await asyncio.sleep(0.05)
    window._hear()  # woken for nothing
    assert len(lines(out)) == 1
    assert before < window.lost < time.monotonic() if lost else window.lost is None
    assert window.had is (True in said) and window.opened is None  # nothing was said of a screen
    again = said == [True, False, True]  # nothing but a person does that
    assert told[:1] == ([(True, False)] if window.had else []) and ((True, True) in told) is again
    assert (told[-1] == (False, False)) is lost if told else not lost
    pid = window.proc.pid
    await window.show(picture(64, 48))
    assert await sizes_shown(out, 1) == [[64, 48]] and window.proc.pid == pid
    await window.close()


async def test_an_mpv_that_went_away_with_our_question_unread():
    class Gone:
        def fileno(self) -> int:
            return 0

        def recv(self, _size: int) -> bytes:
            raise ConnectionResetError

    window = MpvWindow("mpv")
    window._loop, window._control = asyncio.get_running_loop(), Gone()
    window._hear()
    assert window.lost is None


async def test_a_window_that_is_closed_before_it_opened(tmp_path, stub_binary):
    window = MpvWindow(str(stub_binary("mpv", READER)), env={"PICTURES": str(tmp_path / "pictures")})
    window.prepare(picture(64, 48))
    await window.close()
    assert window.proc.returncode is not None


async def test_a_window_whose_mpv_hung_up_still_takes_pictures(tmp_path, stub_binary):
    out = tmp_path / "pictures"
    source = READER.replace("pipe = sys", "control.close()\npipe = sys")
    window = MpvWindow(str(stub_binary("mpv", source)), env={"PICTURES": str(out)}, fill=lambda: True)
    await window.show(picture(1280, 570))
    await until(lambda: lines(out))
    for _ in range(2):
        await window.show(picture(1280, 570))
    assert await sizes_shown(out, 3) == [[1012, 570]] * 3
    await window.close()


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
