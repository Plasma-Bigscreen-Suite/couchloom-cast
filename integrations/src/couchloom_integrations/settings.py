"""What the owner allows Home Assistant to see and do, set on the TV (T13 Connections).

Stored in ``<config_dir>/home-assistant.json`` (0600). No credential is stored: Home Assistant
reaches Couchloom Cast only through Bigscreen Bridge's existing, already paired connection.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

FILE = "home-assistant.json"
INTERRUPT = ("play_now", "ask", "queue_only", "block")


@dataclass(frozen=True, slots=True)
class HomeAssistantSettings:
    enabled: bool = False  # off on a fresh install: nothing is shared until the owner turns it on
    interrupt: str = "ask"  # like a new device: Home Assistant asks the TV before it interrupts
    allow_queue: bool = True
    allow_stop: bool = False
    allow_control: bool = False  # play, pause, next, previous through Home Assistant
    share_titles: bool = True  # title and source of what plays (never for private sessions)

    def validate(self) -> HomeAssistantSettings:
        if self.interrupt not in INTERRUPT:
            raise ValueError("interrupt must be one of " + ", ".join(INTERRUPT))
        for field in fields(self):
            if field.name != "interrupt" and not isinstance(getattr(self, field.name), bool):
                raise ValueError(f"{field.name} must be true or false")
        return self


def _boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false", "on", "off", "1", "0"):
        return value.lower() in ("true", "on", "1")
    raise ValueError("expected true or false")


def merge(current: HomeAssistantSettings, values: dict[str, Any]) -> HomeAssistantSettings:
    """``values`` from the setup form (strings or JSON types); unknown keys are refused."""
    known = {field.name for field in fields(current)}
    unknown = set(values) - known
    if unknown:
        raise ValueError("unknown setting: " + ", ".join(sorted(unknown)))
    changes: dict[str, Any] = {}
    for key, value in values.items():
        changes[key] = str(value) if key == "interrupt" else _boolean(value)
    return replace(current, **changes).validate()


def load(config_dir: Path) -> HomeAssistantSettings:
    path = config_dir / FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return merge(HomeAssistantSettings(), data if isinstance(data, dict) else {})
    except FileNotFoundError:
        return HomeAssistantSettings()
    except (OSError, ValueError) as error:
        log.warning("Ignoring %s: %s", path.name, error)
        return HomeAssistantSettings()


def save(config_dir: Path, settings: HomeAssistantSettings) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / FILE
    temporary = path.with_suffix(".json.new")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(asdict(settings), handle, indent=2, sort_keys=True)
    os.replace(temporary, path)
