"""A stand-in ``mpv`` for the mirroring window: it reads the pictures the receiver writes and records
what a person would see: how often a window was opened, the size of the picture and when it changed."""

import contextlib
import json
from pathlib import Path
from typing import Any

# One file per process: its arguments and, for each size in turn, how many whole pictures came.
WINDOW = """
import json, os, sys, time
if "--demuxer-lavf-format=pgmyuv_pipe" not in sys.argv:
    exec(compile(ORIGINAL, "mpv", "exec"), {"__name__": "__main__"})
    raise SystemExit
out = os.path.join(OUT, "%d-%d.json" % (os.getpid(), time.time_ns()))
pipe = sys.stdin.buffer
record = {"argv": sys.argv[1:], "pictures": []}
def save():
    with open(out + ".tmp", "w") as f:
        json.dump(record, f)
    os.replace(out + ".tmp", out)
save()
while pipe.readline() == b"P5\\n":
    pipe.readline()  # the padding
    width, rows = map(int, pipe.readline().split())
    pipe.readline()
    if len(pipe.read(width * rows)) < width * rows:
        break
    size = {"width": width, "height": rows * 2 // 3, "frames": 0}
    if not record["pictures"] or record["pictures"][-1]["width"] != width:
        record["pictures"].append(size)
    record["pictures"][-1]["frames"] += 1
    save()
"""


def install(monkeypatch, folder: Path) -> Path:
    """Before the television starts: its ``mpv`` records into the folder that is returned."""
    from . import world

    out = folder / "screen"
    out.mkdir()
    # In the program itself: the real window gives its mpv a short list of variables only.
    source = f"ORIGINAL = {world.fake_mpv_source()!r}\nOUT = {str(out)!r}\n{WINDOW}"
    monkeypatch.setattr(world, "fake_mpv_source", lambda: source)
    return out


def windows(folder: Path) -> list[dict[str, Any]]:
    """Every window opened so far, the oldest first."""
    found = []
    for path in sorted(folder.glob("*.json"), key=lambda p: int(p.stem.split("-")[1])):
        with contextlib.suppress(ValueError, OSError):
            found.append(json.loads(path.read_text()))
    return found


def pictures(folder: Path) -> list[dict[str, Any]]:
    """The sizes shown, in turn, whatever window showed them."""
    return [size for window in windows(folder) for size in window["pictures"]]
