"""Fixture mode: render a saved owner snapshot, for screenshots and tests only.

Refused unless COUCHLOOM_CAST_TEST=1. Commands are recorded and answered from a small table
(`responses.json` next to the TV's test fixtures); nothing changes, because the app keeps no
state and the fixture has no receiver behind it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from .uisocket import Backend

TV_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"


class FixtureRefused(RuntimeError):
    pass


def fixture_allowed() -> bool:
    return os.environ.get("COUCHLOOM_CAST_TEST") == "1"


def resolve_fixture(name: str) -> Path:
    """A path, or a bare name looked up in the TV's and the protocol's fixture folders."""
    path = Path(name)
    if path.is_file():
        return path
    stem = name.removesuffix(".json")
    root = Path(__file__).resolve().parents[3]
    for folder in (TV_FIXTURES, root / "protocol" / "fixtures"):
        candidate = folder / f"{stem}.json"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(name)


def load_fixture(name: str) -> dict:
    """The snapshot in a fixture file. `extends` names a base fixture whose keys it overrides."""
    if not fixture_allowed():
        raise FixtureRefused("fixtures are for tests only: set COUCHLOOM_CAST_TEST=1")
    path = resolve_fixture(name)
    data = json.loads(path.read_text(encoding="utf-8"))
    base = data.pop("extends", None)
    if base:
        merged = load_fixture(base)
        merged.update(data)
        data = merged
    return data


def artwork_dir(fixture_path: str | None = None) -> Path | None:
    """design/Artwork of this checkout (fixture pictures are sample data kept there)."""
    env = os.environ.get("COUCHLOOM_CAST_ARTWORK")
    if env:
        return Path(env)
    root = Path(__file__).resolve().parents[3]
    candidate = root / "design" / "Artwork"
    return candidate if candidate.is_dir() else None


class FixtureBackend(Backend):
    def __init__(self, snapshot: dict, parent: QObject | None = None) -> None:
        super().__init__(parent)
        if not fixture_allowed():
            raise FixtureRefused("fixtures are for tests only: set COUCHLOOM_CAST_TEST=1")
        self.snapshot = snapshot
        self.state = "online"
        self.sent: list[dict] = []
        responses = TV_FIXTURES / "responses.json"
        self.responses = json.loads(responses.read_text(encoding="utf-8")) if responses.is_file() else {}
        self.offline = bool(snapshot.get("_offline"))

    def start(self) -> None:
        if self.offline:
            self.state = "offline"
            QTimer.singleShot(0, lambda: self.stateChanged.emit("offline"))
            return
        QTimer.singleShot(0, lambda: self.message.emit(dict(self.snapshot)))

    def resync(self) -> None:
        self.start()

    def send(self, payload: dict) -> bool:
        self.sent.append(payload)
        if self.offline:
            return False
        result = self.responses.get(payload.get("command"), {})
        reply = {"id": payload.get("id"), "ok": True, "result": result}
        QTimer.singleShot(0, lambda: self.message.emit(reply))
        return True
