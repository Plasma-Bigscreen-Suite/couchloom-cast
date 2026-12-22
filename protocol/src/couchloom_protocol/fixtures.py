"""Sample snapshots in ``protocol/fixtures/`` for screenshot and integration tests only.

Never loaded in production: the receiver refuses ``--fixture`` unless ``COUCHLOOM_CAST_TEST=1``.
``COUCHLOOM_CAST_FIXTURES`` overrides the directory (for an installed, non-editable package).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

__all__ = ["artwork_dir", "fixture_dir", "fixture_names", "load_fixture"]


def fixture_dir() -> Path:
    override = os.environ.get("COUCHLOOM_CAST_FIXTURES")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2] / "fixtures"


def artwork_dir() -> Path:
    """The sample pictures that ``fixture:<file>`` artwork values name."""
    override = os.environ.get("COUCHLOOM_CAST_ARTWORK")
    if override:
        return Path(override)
    return fixture_dir().parent.parent / "design" / "Artwork"


def fixture_names() -> list[str]:
    return sorted(p.stem for p in fixture_dir().glob("*.json"))


def load_fixture(name: str) -> dict[str, Any]:
    if name not in fixture_names():
        raise FileNotFoundError(f"No fixture named {name!r}")
    return json.loads((fixture_dir() / f"{name}.json").read_text(encoding="utf-8"))
