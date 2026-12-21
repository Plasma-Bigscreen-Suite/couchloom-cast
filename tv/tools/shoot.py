"""Render screens from fixtures and save pictures (test tool; COUCHLOOM_CAST_TEST=1 only).

    python tools/shoot.py OUT_DIR T02-receiver-home=household-owner T07-shared-queue=household-owner:down ...

A spec is NAME=FIXTURE[:KEYS]; the screen is the part of NAME before the first "-", KEYS a comma
list of down/up/left/right/ok/back pressed before the picture is taken.

Each screen runs in its own process (a fresh window, so no state carries over) on the
platform the environment chose (offscreen in tests). The window is 1280 x 720 logical units;
with QT_SCALE_FACTOR=1.5 the pictures are 1920 x 1080 like the references.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src"


def shoot_one(screen: str, fixture: str, out: Path, keys: str = "", settle: float = 1.6) -> int:
    sys.path.insert(0, str(SRC))
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtGui import QPainter
    from PySide6.QtTest import QTest

    from couchloom_cast_tv.app import QML_DIR, build, parse_args

    args = parse_args(["--fixture", fixture, "--screen", screen])
    _app, engine, model, _backend = build(args)
    engine.load(str(QML_DIR / "Main.qml"))
    roots = engine.rootObjects()
    if not roots:
        return 1
    model.start()

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            QCoreApplication.processEvents()
            time.sleep(0.01)

    pump(settle)
    entry = roots[0]
    if entry.property("failed"):
        print(f"{screen}: the app did not load: {entry.property('reason')}", file=sys.stderr)
        return 1
    window = entry.property("window")
    surface = entry.property("surfaceWindow")
    from PySide6.QtCore import Qt

    keymap = {
        "down": Qt.Key.Key_Down,
        "up": Qt.Key.Key_Up,
        "left": Qt.Key.Key_Left,
        "right": Qt.Key.Key_Right,
        "ok": Qt.Key.Key_Return,
        "back": Qt.Key.Key_Escape,
    }
    target = surface if surface is not None and surface.isVisible() else window
    for key in [k for k in keys.split(",") if k]:
        target.requestActivate()
        QTest.keyClick(target, keymap[key])
        pump(0.4)
    pump(0.6)
    image = window.grabWindow()
    if surface is not None and surface.isVisible():
        over = surface.grabWindow()
        painter = QPainter(image)
        painter.drawImage(0, 0, over)
        painter.end()
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(str(out))
    print(f"{screen}: {out} {image.width()}x{image.height()}")
    return 0


def main(argv: list[str]) -> int:
    if os.environ.get("COUCHLOOM_CAST_TEST") != "1":
        print("shoot.py renders fixtures: set COUCHLOOM_CAST_TEST=1", file=sys.stderr)
        return 2
    if len(argv) >= 2 and argv[0] == "--one":
        screen, fixture, out = argv[1], argv[2], Path(argv[3])
        keys = argv[4] if len(argv) > 4 else ""
        return shoot_one(screen, fixture, out, keys)
    out_dir = Path(argv[0])
    failures = 0
    for spec in argv[1:]:
        label, _, rest = spec.partition("=")
        fixture, _, keys = rest.partition(":")
        screen = label.split("-")[0]
        name = out_dir / f"{label}.png"
        code = subprocess.call([sys.executable, __file__, "--one", screen, fixture, str(name), keys])
        failures += code != 0
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
