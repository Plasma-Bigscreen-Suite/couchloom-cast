"""Opaque, permission-checked artwork paths: ``/api/v1/art/<opaque>``.

Clients never see an upstream artwork URL, an Immich asset URL or a file path. Each picture
is registered with a scope: ``media`` (any signed-in viewer), ``photos`` (owner, devices with
``private_albums``) or ``private:<principal>`` (owner and that sender only).
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from .util import digest, mac

PREFIX = "/api/v1/art/"
MAX_ENTRIES = 2000
MAX_CACHE = 64
MAX_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class ArtEntry:
    kind: str  # url | immich | fixture | airplay
    value: str
    scope: str


class ArtRegistry:
    def __init__(self, secret: bytes, fixture_dir: Path | None = None):
        self.secret = secret
        self.fixture_dir = fixture_dir
        self.entries: OrderedDict[str, ArtEntry] = OrderedDict()
        self.cache: OrderedDict[str, tuple[bytes, str]] = OrderedDict()

    def register(self, kind: str, value: str | None, scope: str = "media") -> str | None:
        if not value:
            return None
        if kind == "url" and value.startswith("fixture:"):
            kind, value = "fixture", value.removeprefix("fixture:")
        if kind == "fixture" and self.fixture_dir is None:
            return None
        opaque = mac(self.secret, "art", kind, value, scope)[:32]
        self.entries[opaque] = ArtEntry(kind, value, scope)
        self.entries.move_to_end(opaque)
        while len(self.entries) > MAX_ENTRIES:
            self.entries.popitem(last=False)
        return PREFIX + opaque

    def picture(self, kind: str, body: bytes | None) -> str | None:
        """Register a picture that exists only in memory (an AirPlay cover, JPEG or PNG)."""
        if not body:
            return None
        path = self.register(kind, digest(body.hex()))
        assert path is not None
        self.remember(
            path.removeprefix(PREFIX), body, "image/png" if body[:4] == b"\x89PNG" else "image/jpeg"
        )
        return path

    def get(self, opaque: str) -> ArtEntry | None:
        return self.entries.get(opaque)

    def cached(self, opaque: str) -> tuple[bytes, str] | None:
        hit = self.cache.get(opaque)
        if hit is not None:
            self.cache.move_to_end(opaque)
        return hit

    def remember(self, opaque: str, body: bytes, content_type: str) -> None:
        self.cache[opaque] = (body, content_type)
        while len(self.cache) > MAX_CACHE:
            self.cache.popitem(last=False)

    def fixture_path(self, name: str) -> Path | None:
        if self.fixture_dir is None or "/" in name or "\\" in name or name.startswith("."):
            return None
        path = self.fixture_dir / name
        return path if path.is_file() else None

    def export(self) -> list[list[str]]:
        kept = [(k, e) for k, e in self.entries.items() if e.kind not in ("fixture", "airplay")]
        return [[k, e.kind, e.value, e.scope] for k, e in kept][-500:]

    def restore(self, rows: list[list[str]] | None) -> None:
        for row in rows or []:
            if isinstance(row, list) and len(row) == 4:
                self.entries[row[0]] = ArtEntry(row[1], row[2], row[3])
