"""Compile every QML file of the app and print the errors (a quick check; COUCHLOOM_CAST_TEST=1)."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))


def main(names: list[str]) -> int:
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent

    from couchloom_cast_tv.app import QML_DIR, build, parse_args

    _app, engine, _model, _backend = build(parse_args(["--fixture", "household-owner", "--windowed"]))
    files = [QML_DIR / f"{n}.qml" for n in names] if names else sorted(QML_DIR.glob("*.qml"))
    bad = 0
    for path in files:
        component = QQmlComponent(engine, QUrl.fromLocalFile(str(path)))
        if component.isError():
            bad += 1
            for error in component.errors():
                print(f"{path.name}: {error.toString()}")
    print(f"{len(files) - bad}/{len(files)} compile")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
