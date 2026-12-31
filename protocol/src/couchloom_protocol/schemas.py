"""Strict validators for every request, response, snapshot and event in CONTRACT.md.

Each schema validates Python values decoded from JSON (``schema.validate(value)`` raises
``SchemaError`` with a JSON path) and exports a JSON Schema (``schema.json()``) for clients in
other languages: ``couchloom-protocol-schemas <dir>`` writes one file per name in ``SCHEMAS``.
Requests refuse unknown keys; responses, snapshots and events allow keys added later
(contract changes are additive), except where noted.
"""

from __future__ import annotations

import json
import re
import sys
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import constants as C
from .media import MediaError, validate_ref

__all__ = ["REQUESTS", "RESPONSES", "SCHEMAS", "SchemaError", "validate"]


class SchemaError(ValueError):
    def __init__(self, path: str, message: str):
        super().__init__(f"{path or '$'}: {message}")
        self.path = path or "$"
        self.message = message


class Schema(ABC):
    @abstractmethod
    def validate(self, value: Any, path: str = "$") -> Any:
        """Return ``value`` when it matches, else raise ``SchemaError`` naming its JSON path."""

    @abstractmethod
    def json(self) -> dict[str, Any]:
        """This schema as a JSON Schema fragment."""


class Any_(Schema):
    def validate(self, value, path="$"):
        return value

    def json(self):
        return {}


class Null(Schema):
    def validate(self, value, path="$"):
        if value is not None:
            raise SchemaError(path, "must be null")
        return value

    def json(self):
        return {"type": "null"}


class Bool(Schema):
    def validate(self, value, path="$"):
        if not isinstance(value, bool):
            raise SchemaError(path, "must be true or false")
        return value

    def json(self):
        return {"type": "boolean"}


class Str(Schema):
    def __init__(
        self,
        max_len: int = 300,
        min_len: int = 0,
        pattern: str | None = None,
        enum: Sequence[str] | None = None,
    ):
        self.max_len, self.min_len, self.enum = max_len, min_len, tuple(enum) if enum else None
        self.pattern = re.compile(pattern) if pattern else None

    def validate(self, value, path="$"):
        if not isinstance(value, str):
            raise SchemaError(path, "must be a string")
        if self.enum is not None:
            if value not in self.enum:
                raise SchemaError(path, "must be one of " + ", ".join(self.enum))
            return value
        if not self.min_len <= len(value) <= self.max_len:
            raise SchemaError(path, f"must be {self.min_len}-{self.max_len} characters")
        if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", value):
            raise SchemaError(path, "must not contain control characters")
        if self.pattern is not None and not self.pattern.fullmatch(value):
            raise SchemaError(path, "has an invalid format")
        return value

    def json(self):
        if self.enum is not None:
            return {"type": "string", "enum": list(self.enum)}
        out: dict[str, Any] = {"type": "string", "maxLength": self.max_len}
        if self.min_len:
            out["minLength"] = self.min_len
        if self.pattern is not None:
            out["pattern"] = "^(?:" + self.pattern.pattern + ")$"
        return out


class Num(Schema):
    def __init__(self, low: float | None = None, high: float | None = None, integer: bool = False):
        self.low, self.high, self.integer = low, high, integer

    def validate(self, value, path="$"):
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise SchemaError(path, "must be a number")
        if self.integer and not isinstance(value, int):
            raise SchemaError(path, "must be an integer")
        if value != value or value in (float("inf"), float("-inf")):
            raise SchemaError(path, "must be finite")
        if self.low is not None and value < self.low:
            raise SchemaError(path, f"must be at least {self.low}")
        if self.high is not None and value > self.high:
            raise SchemaError(path, f"must be at most {self.high}")
        return value

    def json(self):
        out: dict[str, Any] = {"type": "integer" if self.integer else "number"}
        if self.low is not None:
            out["minimum"] = self.low
        if self.high is not None:
            out["maximum"] = self.high
        return out


def Int(low: int | None = None, high: int | None = None) -> Num:
    return Num(low, high, integer=True)


class Arr(Schema):
    def __init__(self, item: Schema, max_items: int = 1000, min_items: int = 0):
        self.item, self.max_items, self.min_items = item, max_items, min_items

    def validate(self, value, path="$"):
        if not isinstance(value, list):
            raise SchemaError(path, "must be a list")
        if not self.min_items <= len(value) <= self.max_items:
            raise SchemaError(path, f"must have {self.min_items}-{self.max_items} items")
        for i, v in enumerate(value):
            self.item.validate(v, f"{path}[{i}]")
        return value

    def json(self):
        out = {"type": "array", "items": self.item.json(), "maxItems": self.max_items}
        if self.min_items:
            out["minItems"] = self.min_items
        return out


class Obj(Schema):
    def __init__(
        self,
        required: Mapping[str, Schema] | None = None,
        optional: Mapping[str, Schema] | None = None,
        extra: bool = False,
        values: Schema | None = None,
    ):
        self.required = dict(required or {})
        self.optional = dict(optional or {})
        self.extra = extra
        self.values = values  # schema for every value of a free-form map

    def validate(self, value, path="$"):
        if not isinstance(value, dict):
            raise SchemaError(path, "must be an object")
        for key, schema in self.required.items():
            if key not in value:
                raise SchemaError(f"{path}.{key}", "is required")
            schema.validate(value[key], f"{path}.{key}")
        for key, schema in self.optional.items():
            if key in value:
                schema.validate(value[key], f"{path}.{key}")
        if self.values is not None:
            for key, v in value.items():
                if not isinstance(key, str) or len(key) > 64:
                    raise SchemaError(path, "has an invalid key")
                self.values.validate(v, f"{path}.{key}")
        elif not self.extra:
            unknown = set(value) - set(self.required) - set(self.optional)
            if unknown:
                raise SchemaError(path, "unknown keys: " + ", ".join(sorted(map(str, unknown))))
        return value

    def json(self):
        out: dict[str, Any] = {"type": "object"}
        props = {k: s.json() for k, s in {**self.required, **self.optional}.items()}
        if props:
            out["properties"] = props
        if self.required:
            out["required"] = list(self.required)
        if self.values is not None:
            out["additionalProperties"] = self.values.json()
        else:
            out["additionalProperties"] = self.extra
        return out


class OneOf(Schema):
    def __init__(self, *options: Schema):
        self.options = options

    def validate(self, value, path="$"):
        errors = []
        for option in self.options:
            try:
                return option.validate(value, path)
            except SchemaError as error:
                errors.append(error)
        best = max(errors, key=lambda e: len(e.path))
        raise best

    def json(self):
        return {"anyOf": [o.json() for o in self.options]}


class Check(Schema):
    """A schema plus a Python check that JSON Schema cannot express."""

    def __init__(self, base: Schema, check: Callable[[Any, str], None]):
        self.base, self.check = base, check

    def validate(self, value, path="$"):
        self.base.validate(value, path)
        self.check(value, path)
        return value

    def json(self):
        return self.base.json()


def Maybe(schema: Schema) -> OneOf:
    return OneOf(schema, Null())


def validate(name: str, value: Any) -> Any:
    """Validate ``value`` against ``SCHEMAS[name]``."""
    return SCHEMAS[name].validate(value)


# -- shared pieces ------------------------------------------------------------------------------------

ID = Str(128, 1, r"[A-Za-z0-9_.:-]+")
UUID = Str(36, 36, r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
COMMAND_ID = Str(64, 8, r"[A-Za-z0-9_-]+")
NAME = Str(64, 1)
TEXT = Str(300)
INSTANT = Str(40, 20, r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z")
INSTANT_LOOSE = Str(40, 19, r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z?")
SECONDS = Num(0, 1e7)
URL = Str(2048, 1, r"https?://\S+")


def _ref_check(value, path):
    try:
        validate_ref(value["type"], value["ref"])
    except MediaError as error:
        raise SchemaError(path + ".ref", str(error)) from None


MEDIA = Check(
    Obj(
        {"type": Str(enum=C.MEDIA_TYPES), "ref": Obj(extra=True)},
        {
            "title": Maybe(TEXT),
            "subtitle": Maybe(TEXT),
            "source": Maybe(TEXT),
            "artwork": Maybe(Str(600)),
            "duration": Maybe(SECONDS),
            "live": Bool(),
        },
        extra=True,
    ),
    _ref_check,
)
PRIVATE = Obj({"private": Bool()}, {"item_id": Maybe(ID)})
PERMISSIONS = Obj(
    optional={
        "interrupt": Str(enum=C.INTERRUPT_RULES),
        "wake": Bool(),
        "remote": Bool(),
        "private_albums": Bool(),
        "history": Bool(),
        "configure": Bool(),  # added 2026-12-23
        **{name: Bool() for name in C.ASSIST_PERMISSIONS},  # added 2026-12-29
    },
)
# How the AirPlay receiver does (CONTRACT section 14, added 2026-12-23): optional in `info.airplay` and
# `receiver.airplay`.
AIRPLAY_FIELDS = {
    "available": Bool(),
    "running": Bool(),
    "reason": Maybe(Str(enum=C.AIRPLAY_REASONS)),
    "access": Str(enum=C.AIRPLAY_ACCESS),
}
# How its program has been doing since the receiver started: `receiver.airplay` only.
AIRPLAY_HEALTH = Obj(
    {
        "version": Maybe(Str(16)),
        "running_since": Maybe(INSTANT),
        "checked_at": Maybe(INSTANT),
        "restarts": Int(0),
        "last_exit": Maybe(
            Obj(
                {"at": INSTANT, "reason": Str(enum=C.AIRPLAY_REASONS), "status": Maybe(Int())},
                extra=True,
            )
        ),
    },
    extra=True,
)
# The answer to `airplay.log`: what UxPlay said last and what the receiver did with it.
AIRPLAY_LOG = Obj(
    {"lines": Arr(Obj({"at": INSTANT, "text": Str(300)}, extra=True)), "left_out": Int(0)}, extra=True
)
SENDER = Obj(
    {"name": Maybe(NAME), "role": Str(enum=C.SENDER_ROLES)},
    {"id": Maybe(ID), "device": Maybe(NAME)},
    extra=True,
)
PLAYER_REF = Obj({"id": ID, "name": NAME}, extra=True)
VOLUME = Obj(
    {"mode": Str(enum=C.VOLUME_MODES)},
    {"level": Maybe(Num(0, 1)), "muted": Maybe(Bool()), "target": Maybe(NAME)},
    extra=True,
)
# Added 2026-12-23: phase, shown and partial (CONTRACT section 5).
PARTIAL = Obj(
    {"code": Str(enum=("ui_not_opened",)), "message": TEXT, "retry": Str(enum=("show",))}, extra=True
)
DETAIL = Maybe(
    Obj(
        {"code": ID, "message": TEXT},
        {
            "player": Maybe(ID),
            "player_name": Maybe(TEXT),
            "phase": Str(enum=C.PHASES),
            "shown": Str(enum=C.SHOWN),
            "partial": PARTIAL,
        },
        extra=True,
    )
)
AVAILABILITY = Str(enum=C.AVAILABILITIES)
PROBLEM = Obj(
    {"code": Str(enum=C.PROBLEM_CODES), "message": TEXT},
    {"alternatives": Arr(ID, 10), "detail": Maybe(TEXT)},
    extra=True,
)
STATUS = Str(enum=C.STATUSES)


def _false(value, path):
    if value is not False:
        raise SchemaError(path, "must be false")


def _code_xor_offer(value, path):
    if ("code" in value) == ("offer" in value):
        raise SchemaError(path, "exactly one of code and offer is required")


ERROR = Obj(
    {
        "ok": Check(Bool(), _false),
        "error": Obj({"code": Str(enum=C.ERROR_CODES), "message": TEXT}, extra=True),
    },
    extra=True,
)

# -- requests (strict) ------------------------------------------------------------------------------

PAIR_START = Check(
    Obj(
        {
            "device_name": NAME,
            "platform": Str(enum=C.PLATFORMS),
            "client_nonce": Str(64, 16, r"[A-Za-z0-9_-]+"),
        },
        {"code": Str(32, 1), "offer": Str(128, 16, r"[A-Za-z0-9_-]+")},
    ),
    _code_xor_offer,
)
GUEST_JOIN = Obj({"invite": Str(128, 16, r"[A-Za-z0-9_-]+"), "name": NAME})
RESOLVE = Obj(
    {
        "input": OneOf(
            Obj({"kind": Str(enum=("url",)), "url": Str(2048, 1)}),
            Obj(
                {"kind": Str(enum=("immich",)), "asset_ids": Arr(ID, 500)},
                {"album_id": Maybe(ID), "start_index": Maybe(Int(0, 100000)), "live": Bool()},
            ),
            Obj({"kind": Str(enum=("transfer",)), "transfer_id": ID}),
            Obj({"kind": Str(enum=("mirror",))}),
            Obj({"kind": Str(enum=("history",)), "history_id": ID}),
        )
    },
    {"room": Maybe(NAME)},
)
COMMAND = Obj(
    {"command_id": COMMAND_ID, "tv_id": ID, "preview_id": ID, "action": Str(enum=C.ACTIONS)},
    {
        "candidate": Maybe(Int(0, 50)),
        "player": Maybe(ID),
        "start_time": Maybe(SECONDS),
        "remember_player": Bool(),
        "private": Bool(),
    },
)
QUEUE_MOVE = Obj({"item_id": ID, "before": Maybe(ID), "base_revision": Int(0)})
CONTROL = Obj(
    {"command_id": COMMAND_ID, "action": Str(enum=C.CONTROL_ACTIONS), "item_id": ID},
    {"value": Maybe(OneOf(Num(-1e7, 1e7), Bool(), Str(32)))},
)
REMOTE = Obj({"key": Str(enum=C.REMOTE_KEYS)})
REMOTE_TEXT = Obj({"text": Str(256, 0)})
REMOTE_POWER = Obj({"on": Bool()})
PHOTO_OPTIONS = Obj(
    optional={
        "duration": Int(2, 600),
        "transition": Str(enum=("crossfade", "slide", "none")),
        "loop": Bool(),
        "fit": Str(enum=("fit", "fill")),
        "live": Bool(),
    },
)
PHOTOS_CONTROL = Obj(
    {"action": Str(enum=C.PHOTO_ACTIONS)}, {"index": Int(0, 100000), "options": PHOTO_OPTIONS}
)
TRANSFER_CREATE = Obj(
    {"name": Str(255, 1), "size": Int(1, 2**42)}, {"mime": Maybe(Str(128, 1, r"[\w.+-]+/[\w.+-]+"))}
)
MIRROR_START = Obj(
    {"command_id": COMMAND_ID},
    # added 2026-12-23; a profile this receiver does not know is ignored, so it is not an enum
    {
        "audio": Bool(),
        "profile": Str(32),
        # added 2026-12-25, only for a receiver whose capabilities.mirror has it: seconds the stamps on
        # the sound are earlier than those on the picture of the same moment
        "sound_ahead": Num(-0.5, 0.5),
    },
)
MIRROR_SIGNAL = Obj(
    {"type": Str(enum=("mirror_signal",)), "mirror_id": ID},
    {"sdp": Obj(extra=True), "candidate": Maybe(Obj(extra=True))},
)
SESSION_PRIVATE = Obj({"private": Bool()})
PLAYERS_DEFAULT = Obj({"type": Str(enum=C.MEDIA_TYPES), "player": Maybe(ID)})
INTEGRATION_SUBMIT = Obj(  # added 2026-12-21: local UI socket, Home Assistant through integrations/
    {
        "source": Str(enum=("home_assistant",)),
        "command_id": COMMAND_ID,
        "input": Obj({"kind": Str(enum=("url",)), "url": Str(2048, 1)}),
        "action": Str(enum=("play_now", "ask", "queue")),
    },
    {"start_time": Maybe(SECONDS)},
)
# added 2026-12-23: PUT /api/v1/settings, a phone with the `configure` permission
SETTINGS_PUT = Obj({"key": Str(enum=C.DEVICE_SETTINGS), "value": Maybe(Str(255, 1))})
UI_COMMAND = Obj({"id": OneOf(Str(64, 1), Int()), "command": Str(64, 1, r"[a-z_]+(\.[a-z_]+)*")}, extra=True)

# added 2026-12-23: the UI socket's `mirror.stop`; `restore_focus` false leaves the home screen in front
MIRROR_STOP = Obj({}, {"mirror_id": Maybe(ID), "restore_focus": Bool()}, extra=True)

# -- responses ----------------------------------------------------------------------------------------

MIRROR_CAPABILITIES = Obj(  # added 2026-12-23
    {"audio": Bool(), "video_codecs": Arr(Str(16, 1), 16), "stats": Bool()},
    {"sound_ahead": Bool()},  # added 2026-12-25: `POST /mirror` takes it
    extra=True,
)
INFO = Obj(
    {
        "protocol": Int(1),
        "tv_id": ID,
        "name": NAME,
        "version": Str(32),
        "pairing": Str(enum=("available", "closed")),
        "browser_origin": Maybe(URL),
        "pin": Str(64, 43, r"[A-Za-z0-9_-]+"),
    },
    {  # added 2026-12-21
        "shortcut_url": Maybe(Str(80, 1, C.SHORTCUT_URL_PATTERN)),
        "artwork": Null(),  # reserved: no room picture before pairing in version 1
        "android_apk": Maybe(
            Obj(
                {
                    "version": Str(32, 1),
                    "sha256": Str(64, 64, r"[0-9a-f]{64}"),
                    "size": Int(1),
                    "url": Str(200, 1),
                },
                {
                    "signer_sha256": Maybe(Str(64, 64, r"[0-9a-f]{64}")),
                    "min_android": Maybe(Int(1, 100)),
                    "package": Maybe(Str(128, 1, r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+")),
                },
            )
        ),
        "airplay": Obj({"enabled": Bool(), "reachable": Bool(), "name": Maybe(NAME)}, AIRPLAY_FIELDS),
        # added 2026-12-23: what this receiver can do; an absent key means an older receiver
        "capabilities": Obj(
            optional={
                "mirror": Maybe(MIRROR_CAPABILITIES),  # null: this TV cannot mirror
                "command_progress": Bool(),
                "player_availability": Bool(),
                "assist": Obj({"protocol": Int(1)}, extra=True),  # added 2026-12-29
            },
            extra=True,
        ),
    },
    extra=True,
)
PAIR_STARTED = Obj(
    {"pairing_id": ID, "confirm_code": Str(9, 9, r"[0-9A-Z]{4}-[0-9A-Z]{4}"), "expires_at": INSTANT},
    extra=True,
)
PAIR_STATE = Obj({"state": Str(enum=C.PAIRING_STATES)}, {"device_id": ID, "token": Str(128, 32)}, extra=True)
SESSION = Obj(
    {
        "role": Str(enum=C.ROLES),
        "name": Maybe(NAME),
        "permissions": PERMISSIONS,
        "private_session": Bool(),
        "csrf": Str(128),
    },
    {"device_id": ID, "guest_id": ID, "expires_at": INSTANT},
    extra=True,
)
PLAYER_CHOICE = Obj(
    {"id": ID, "name": NAME, "verified": Bool(), "default": Bool()},
    {"note": Maybe(TEXT), "availability": AVAILABILITY},
    extra=True,
)
CANDIDATE = Obj(
    {
        "media": MEDIA,
        "start_time": Maybe(SECONDS),
        "start_time_source": Maybe(Str(enum=("link", "saved"))),
        "players": Arr(PLAYER_CHOICE, 20),
        "actions": Arr(Str(enum=C.ACTIONS), 3),
        "notes": Arr(TEXT, 20),
    },
    extra=True,
)
RESOLVED = Obj(
    {
        "preview_id": Maybe(ID),
        "candidates": Arr(CANDIDATE, 50),
        "ambiguous": Bool(),
        "problem": Maybe(PROBLEM),
    },
    extra=True,
)
COMMAND_RESULT = Obj(
    {
        "command_id": COMMAND_ID,
        "status": STATUS,
        "item_id": Maybe(ID),
        "request_id": Maybe(ID),
        "revision": Int(0),
    },
    {"detail": DETAIL},
    extra=True,
)

# -- snapshot -----------------------------------------------------------------------------------------

NOW_PLAYING = OneOf(
    PRIVATE,
    Obj(
        {"item_id": ID, "status": STATUS, "media": MEDIA, "player": PLAYER_REF, "sender": SENDER},
        {
            "command_id": Maybe(ID),
            "position": Maybe(SECONDS),
            "position_at": Maybe(INSTANT),
            "duration": Maybe(SECONDS),
            "rate": Num(0, 16),
            "capabilities": Arr(Str(enum=C.CAPABILITIES), 20),
            "volume": VOLUME,
            "detail": DETAIL,
        },
        extra=True,
    ),
)
QUEUE_ITEM = OneOf(
    PRIVATE,
    Obj(
        {"item_id": ID, "status": STATUS, "media": MEDIA, "player": PLAYER_REF, "sender": SENDER},
        {
            "command_id": Maybe(ID),
            "added_at": INSTANT,
            "can": Arr(Str(enum=("move", "remove", "retry")), 3),
            "detail": DETAIL,
        },
        extra=True,
    ),
)
QUEUE = Obj(
    {
        "items": Arr(QUEUE_ITEM, 500),
        "contributors": Int(0),
        "paused_reason": Maybe(Str(enum=C.QUEUE_PAUSED_REASONS)),
    },
    {"revision": Int(0)},
    extra=True,
)
REQUEST = Obj(
    {
        "request_id": ID,
        "sender": SENDER,
        "media": MEDIA,
        "will_pause": Maybe(TEXT),
        "expires_at": INSTANT,
        "default_action": Str(enum=C.REQUEST_DEFAULTS),
    },
    {
        "command_id": Maybe(ID),
        "player": Maybe(PLAYER_REF),
        "created_at": INSTANT,
        "note": Maybe(TEXT),  # added 2026-12-23: one more line for the person at the TV
    },
    extra=True,
)
PHOTO_ITEM = Obj(
    {"asset_id": ID, "kind": Str(enum=("photo", "video"))},
    {"duration": Maybe(SECONDS), "thumb": Maybe(Str(600)), "location": Maybe(TEXT)},
    extra=True,
)
PHOTOS = Obj(
    {
        "album": Maybe(Obj({"id": Maybe(ID), "title": Maybe(TEXT), "count": Int(0)}, extra=True)),
        "items": Arr(PHOTO_ITEM, 100000),
        "index": Int(0),
        "playing": Bool(),
        "options": Obj(
            {"duration": Num(1, 600), "transition": Str(32), "loop": Bool(), "fit": Str(16), "live": Bool()},
            extra=True,
        ),
    },
    extra=True,
)
MIRROR = Obj(
    {
        "mirror_id": ID,
        "sender": SENDER,
        "kind": Str(enum=("webrtc", "airplay")),
        "state": Str(enum=C.MIRROR_STATES),
    },
    {
        "width": Maybe(Int(0)),
        "height": Maybe(Int(0)),
        "started_at": INSTANT,
        "audio": Str(enum=C.MIRROR_AUDIO),  # added 2026-12-23
        "stalled": Bool(),  # added 2026-12-23
        "content": Str(enum=("screen", "video")),  # added 2026-12-23: AirPlay only
        "window": Int(0),  # added 2026-12-23
    },
    extra=True,
)
TRANSFER = Obj(
    {
        "transfer_id": ID,
        "name": Str(255),
        "size": Int(0),
        "received": Int(0),
        "state": Str(enum=C.TRANSFER_STATES),
    },
    extra=True,
)
RECEIVER = Obj(
    {
        "state": Str(enum=("ready", "starting", "degraded")),
        "browser_origin": Maybe(URL),
        "airplay": Obj(
            {"enabled": Bool(), "reachable": Bool()},
            {
                "name": Maybe(NAME),
                **AIRPLAY_FIELDS,
                "password_set": Bool(),
                "active": Bool(),
                "health": AIRPLAY_HEALTH,
            },
            extra=True,
        ),
        "cec": Obj(
            {
                "connected": Bool(),
                "tv_power": Str(enum=("on", "standby", "unknown")),
                "active_source": Bool(),
            },
            extra=True,
        ),
    },
    extra=True,
)
YOU = Obj(
    {
        "role": Str(enum=C.ROLES),
        "id": Maybe(ID),
        "name": Maybe(NAME),
        "permissions": PERMISSIONS,
        "private_session": Bool(),
    },
    {"expires_at": Maybe(INSTANT)},
    extra=True,
)
HISTORY_ROW = Obj(
    {"history_id": ID, "at": INSTANT_LOOSE, "title": Maybe(TEXT)},
    {
        "player": Maybe(NAME),
        "artwork": Maybe(Str(600)),
        "detail": Maybe(TEXT),
        "media": MEDIA,
        "sender": Maybe(SENDER),
    },
    extra=True,
)
PAIRING_OFFER = Obj(
    {"code": Str(9, 9, r"[0-9A-Z]{4}-[0-9A-Z]{4}"), "expires_at": INSTANT, "qr": Str(1024)},
    {"created_at": INSTANT, "pin": Str(64)},
    extra=True,
)
PAIRING_REQUEST = Obj(
    {
        "pairing_id": ID,
        "device_name": NAME,
        "platform": Str(enum=C.PLATFORMS),
        "confirm_code": Str(9, 9, r"[0-9A-Z]{4}-[0-9A-Z]{4}"),
        "expires_at": INSTANT,
    },
    {"created_at": INSTANT},
    extra=True,
)
GUEST_INVITE = Obj(
    {"url": Maybe(Str(1024)), "expires_at": INSTANT, "sessions": Int(0)}, {"created_at": INSTANT}, extra=True
)
GUEST_SESSION = Obj({"guest_id": ID, "name": NAME, "expires_at": INSTANT}, {"joined_at": INSTANT}, extra=True)
DEVICE = Obj(
    {"device_id": ID, "name": NAME, "platform": Str(enum=C.PLATFORMS), "permissions": PERMISSIONS},
    {"device_name": Maybe(NAME), "paired_at": INSTANT, "last_seen": Maybe(INSTANT), "online": Bool()},
    extra=True,
)
SURFACE = Obj({"kind": Str(enum=C.SURFACES), "id": ID}, {"open": Bool()}, extra=True)
MATCH = Obj(
    {"command_id": ID, "candidates": Arr(Obj({"index": Int(0), "media": MEDIA}, extra=True), 50)},
    {
        "preview_id": Maybe(ID),
        "sender": SENDER,
        "player": Maybe(PLAYER_REF),
        "reason": TEXT,
        "kind": Str(32),
        "expires_at": INSTANT,
    },
    extra=True,
)
RECOVERY = Obj(
    {"recovery_id": ID, "media": MEDIA, "problem": PROBLEM},
    {"command_id": Maybe(ID), "sender": SENDER, "preserved": Maybe(TEXT)},
    extra=True,
)
# The PIN an iPhone asks for, to show on the TV (owner snapshot and `airplay_pin` event).
AIRPLAY_PIN = Obj({"pin_id": ID, "pin": Str(4, 4, r"[0-9]{4}"), "expires_at": INSTANT}, extra=True)
SETTINGS = Obj(
    optional={
        "tv.name": NAME,
        "cec.wake_and_switch": Bool(),
        "guest.decision": Str(enum=("ask", "queue_only", "block")),
        "history.enabled": Bool(),
        "artwork.colors": Str(enum=("artwork", "theme")),
        "airplay.enabled": Bool(),
        "airplay.access": Str(enum=C.AIRPLAY_ACCESS),
        "cast.after": Str(enum=C.SETTINGS_CHOICES["cast.after"]),
        "mirror.fill_landscape": Bool(),
        "browser.origin": Maybe(URL),
        "setup.done": Bool(),
        "shortcut.url": Maybe(Str(80, 1, C.SHORTCUT_URL_PATTERN)),
        "update.auto": Bool(),
        "browser.proxy_address": Maybe(Str(64, 1)),
    },
    extra=True,
)

# -- added 2026-12-21 (receiver): shapes other clients had to assume ------------------------------------

TEXT_INPUT = Obj({"focused": Bool(), "authorized": Bool(), "label": Maybe(TEXT)})
ALBUM = Obj({"id": ID, "title": TEXT, "count": Int(0)}, extra=True)
IMMICH_ALBUMS = Obj({"albums": Arr(ALBUM, 10000)}, extra=True)
IMMICH_ALBUM = Obj({"album": ALBUM, "items": Arr(PHOTO_ITEM, 100000)}, extra=True)
PLAYER_INFO = Obj(
    {
        "id": ID,
        "name": NAME,
        "installed": Bool(),
        "reachable": Bool(),
        "media_types": Arr(Str(enum=C.MEDIA_TYPES), 32),
        "verified": Bool(),
        "note": Maybe(TEXT),
        "default_for": Arr(Str(enum=C.MEDIA_TYPES), 32),
    },
    {"availability": AVAILABILITY},
    extra=True,
)
PLAYERS_LIST = Obj(
    {"players": Arr(PLAYER_INFO, 64), "defaults": Obj(extra=True)},
    extra=True,
)
HISTORY_LIST = Obj({"enabled": Bool(), "items": Arr(HISTORY_ROW, 1000)}, extra=True)
STALE_REVISION = Obj(
    {
        "ok": Check(Bool(), _false),
        "error": Obj({"code": Str(enum=("stale_revision",)), "message": TEXT}),
        "queue": QUEUE,  # the latest queue, as this caller may see it
        "revision": Int(0),  # the snapshot revision it belongs to
    }
)
# receiver → phone on the events socket: the TV's single SDP answer (it carries the TV's
# candidates; the TV does not trickle), from other implementations optional candidates, and a
# `problem` when the TV ends a mirror that never showed a picture.
MIRROR_SIGNAL_OUT = Obj(
    {"type": Str(enum=("mirror_signal",)), "mirror_id": ID},
    {
        "sdp": Obj({"type": Str(enum=("answer",))}, extra=True),  # plus "sdp": the SDP text (CRLF lines)
        "candidate": Maybe(
            Obj({"candidate": Str(1024)}, {"sdpMid": Maybe(Str(64)), "sdpMLineIndex": Maybe(Int(0, 64))})
        ),
        # added 2026-12-23: why the TV ended a mirror that never showed a picture; sent just before
        # the `mirror` block goes away.
        "problem": PROBLEM,
    },
)

# -- added 2026-12-23: mirroring diagnostics and sound -------------------------------------------------

MIRROR_STARTED = Obj({"mirror_id": ID, "ice": Arr(Any_(), 0)}, {"audio": Bool()}, extra=True)
_MEASURED = Maybe(Num(0))  # null: not measured
MIRROR_STATS = Obj(
    {
        "connection": Str(32),
        "since": Num(0),
        "video": Obj(
            {
                "codec": Maybe(Str(16)),
                "decoder": Str(enum=("software", "hardware")),
                "width": Maybe(Int(0)),
                "height": Maybe(Int(0)),
                "received_fps": _MEASURED,
                "decoded_fps": _MEASURED,
                "presented_fps": _MEASURED,
                "bitrate": _MEASURED,
                "packets_lost": Maybe(Int()),
                "jitter": _MEASURED,
                "dropped": Maybe(Int(0)),
                "pending": Maybe(Int(0)),
                "longest_stall": _MEASURED,
                "renderer": Obj({"backpressure": Bool(), "restarts": Int(0)}, extra=True),
            },
            # added 2026-12-25: what pictures wait for their sound
            {"hold": Maybe(Obj({"delay": _MEASURED, "queued": Int(0)}, extra=True))},
            extra=True,
        ),
        "audio": Obj(
            {"state": Str(enum=C.MIRROR_AUDIO), "codec": Maybe(Str(16)), "drift": Maybe(Num())},
            {
                "latency": _MEASURED,
                "output_latency": _MEASURED,
                "ran_out": Maybe(Int(0)),
                "left_out": Maybe(Int(0)),
                "splices": Maybe(Obj({"removed": Int(0), "repeated": Int(0), "forced": Int(0)}, extra=True)),
            },
            extra=True,
        ),
    },
    {"silent": _MEASURED},
    extra=True,
)

# -- added 2026-12-23: updates (CONTRACT section 12) ---------------------------------------------------

VERSION = Str(32, 1, r"[0-9A-Za-z.+-]+")
UPDATE_INSTALLS = ("flatpak", "user")
UPDATE_TRIGGERS = ("timer", "request", "manual")
# How the updater's last run ended.
UPDATE_RESULT = Obj(
    {"outcome": Str(enum=C.UPDATE_OUTCOMES), "at": INSTANT},
    {
        "reason": Maybe(Str(enum=C.UPDATE_REASONS)),
        "detail": Maybe(TEXT),  # English, for logs and the doctor; the TV app words `reason` itself
        "from": Maybe(VERSION),
        "to": Maybe(VERSION),
        "trigger": Str(enum=UPDATE_TRIGGERS),
    },
    extra=True,
)
# The owner snapshot's `update` block and the `update` event.
UPDATE = Obj(
    {
        "available": Bool(),  # false: no updater on this TV (a development install, or never set up)
        "version": VERSION,
        "phase": Str(enum=C.UPDATE_PHASES),
        "last": Maybe(UPDATE_RESULT),
    },
    {
        "install": Maybe(Str(enum=UPDATE_INSTALLS)),
        "latest": Maybe(VERSION),
        "checked_at": Maybe(INSTANT),
        "phase_at": Maybe(INSTANT),
        "requested_at": Maybe(INSTANT),
    },
    extra=True,
)
# The updater's file <state dir>/update/state.json (written by the host, read by the receiver).
UPDATE_STATE = Obj(
    {"phase": Str(enum=tuple(p for p in C.UPDATE_PHASES if p != "requested")), "phase_at": INSTANT},
    {
        "version": Maybe(VERSION),
        "install": Maybe(Str(enum=UPDATE_INSTALLS)),
        "latest": Maybe(VERSION),
        "checked_at": Maybe(INSTANT),
        "started_at": Maybe(INSTANT),
        "last": Maybe(UPDATE_RESULT),
    },
    extra=True,
)
# The receiver's file <state dir>/update/request: run now; `force` skips the wait for playback.
# `auto` (added 2026-12-25): nobody pressed, the receiver asks after a start-up.
UPDATE_REQUEST = Obj({"force": Bool(), "at": INSTANT}, {"auto": Bool()})
# `update.status` on the UI socket: what the updater asks before it installs.
UPDATE_STATUS = Obj({"busy": Maybe(Str(enum=C.UPDATE_BUSY)), "update": UPDATE}, extra=True)

# -- added 2026-12-23: browser access (CONTRACT section 13) ----------------------------------------------

BROWSER_STEP = Obj(
    {"id": Str(enum=C.BROWSER_STEPS), "state": Str(enum=C.BROWSER_STEP_STATES)},
    {
        "reason": Maybe(Str(enum=C.BROWSER_REASONS)),
        "detail": Maybe(TEXT),  # a value to show (an address, days left); the clients word `reason`
    },
    extra=True,
)
BROWSER_CHECK = Obj(
    {"at": INSTANT, "origin": URL, "ok": Bool(), "steps": Arr(BROWSER_STEP, 16)},
    {"reason": Maybe(Str(enum=C.BROWSER_REASONS))},
    extra=True,
)
# The owner snapshot's `browser` block, the `browser` event and GET /api/v1/browser.
BROWSER = Obj(
    {
        "state": Str(enum=C.BROWSER_STATES),
        "origin": Maybe(URL),
        "checking": Bool(),
        "upstream": Obj(
            {
                "place": Str(enum=("tv", "lan")),  # where the proxy runs: on this TV or another machine
                "url": URL,  # what the proxy forwards to
                "proxy_address": Maybe(Str(64, 1)),
                "listening": Bool(),
            },
            extra=True,
        ),
        "last": Maybe(BROWSER_CHECK),
    },
    {
        "reason": Maybe(Str(enum=C.BROWSER_REASONS)),
        # what an iPhone opens first, and the owner's Shortcut link; null until set
        "phone": Obj({"setup_url": Maybe(URL), "shortcut_url": Maybe(URL)}, extra=True),
    },
    extra=True,
)
# `browser.config` and GET /api/v1/browser/config. `text` holds the shared secret when the proxy
# runs on another machine: show it, never log or store it.
BROWSER_CONFIG = Obj({"proxy": Str(enum=C.PROXY_KINDS), "text": Str(8192, 1)}, extra=True)
DEVICE_SETTINGS = Obj({"settings": SETTINGS}, extra=True)  # GET /api/v1/settings

# Whether a cast got the sound output (owner only, CONTRACT section 15). `message` is for people;
# null when there is nothing to say.
SOUND = Obj(
    {"output": Str(enum=C.SOUND_OUTPUTS), "apps": Arr(NAME, 20), "message": Maybe(TEXT)},
    extra=True,
)

# -- added 2026-12-29: the assistant from a phone (CONTRACT section 17) ---------------------------------
# GET /api/v1/assist, and the messages of the WebSocket GET /api/v1/assist/session.

ASSIST_AUDIO = Obj(
    {
        "encoding": Str(enum=(C.ASSIST_AUDIO["encoding"],)),
        "sample_rate": Int(C.ASSIST_AUDIO["sample_rate"], C.ASSIST_AUDIO["sample_rate"]),
        "channels": Int(C.ASSIST_AUDIO["channels"], C.ASSIST_AUDIO["channels"]),
    }
)
ASSIST_COMMAND_ID = Str(64, 16, r"[A-Za-z0-9_-]+")


def _assist_text_check(value, path):
    if not 1 <= len(value.strip()) <= C.ASSIST_LIMITS["text_chars"]:
        raise SchemaError(path, f"must be 1-{C.ASSIST_LIMITS['text_chars']} characters")


# One line: no control characters, tabs and line breaks included, and nothing UTF-8 cannot carry.
ASSIST_REQUEST_TEXT = Check(
    Str(C.ASSIST_LIMITS["message_max"], 1, r"[^\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]+"),
    _assist_text_check,
)
_ASSIST_START = {"type": Str(enum=("start",)), "command_id": ASSIST_COMMAND_ID}
_ASSIST_START_OPTIONS = {"destination": Str(enum=C.ASSIST_DESTINATIONS), "new_conversation": Bool()}
ASSIST_STARTS: dict[str, Schema] = {  # by `source`: check against one of these for a message that helps
    "phone_microphone": Obj(
        {
            **_ASSIST_START,
            "source": Str(enum=("phone_microphone",)),
            "mode": Str(enum=C.ASSIST_MODES),
            "audio": ASSIST_AUDIO,
        },
        _ASSIST_START_OPTIONS,
    ),
    "text": Obj(
        {**_ASSIST_START, "source": Str(enum=("text",)), "text": ASSIST_REQUEST_TEXT}, _ASSIST_START_OPTIONS
    ),
}
ASSIST_START = OneOf(*ASSIST_STARTS.values())
ASSIST_AUDIO_END = Obj({"type": Str(enum=("audio_end",))})
ASSIST_CANCEL = Obj({"type": Str(enum=("cancel",))})

ASSIST_AVAILABLE = Obj(  # the snapshot's `assist` and the `assist` event
    {"available": Bool(), "reason": Maybe(Str(enum=C.ASSIST_UNAVAILABLE))}, extra=True
)
_ASSIST_SECONDS = {"listen_seconds": Num(0), "hold_seconds": Num(0)}
ASSIST_STATUS = Obj(
    {
        "protocol": Int(1),
        "available": Bool(),
        "reason": Maybe(Str(enum=C.ASSIST_UNAVAILABLE)),
        "busy": Bool(),
        "allowed": Obj({"use": Bool(), "audio": Bool(), "text": Bool()}, extra=True),
        "sources": Arr(Str(32, 1), 16),  # a later receiver may offer more: ignore unknown ones
        "destinations": Arr(Str(32, 1), 16),
        "audio": Obj(
            {"encoding": Str(32, 1), "sample_rate": Int(1), "channels": Int(1), "frame_ms": Int(1)},
            extra=True,
        ),
        "live_transcription": Bool(),
        "limits": Obj(
            {**_ASSIST_SECONDS, "text_chars": Int(1), "burst_ms": Int(0), "starts_per_minute": Int(1)},
            extra=True,
        ),
        "conversation": Obj({"open": Bool(), "expires_in": Num(0)}, extra=True),
    },
    extra=True,
)
ASSIST_READY = Obj(
    {
        "type": Str(enum=("ready",)),
        "state": Str(enum=("listening", "processing")),
        "continues": Bool(),
        "limits": Obj(_ASSIST_SECONDS, extra=True),
        "live_transcription": Bool(),
    },
    extra=True,
)
ASSIST_STATE = Obj({"type": Str(enum=("state",)), "state": Str(enum=C.ASSIST_STATES)}, extra=True)
_ASSIST_SAID = Str(C.ASSIST_LIMITS["message_text"])
ASSIST_TRANSCRIPT = Obj(
    {"type": Str(enum=("transcript",)), "text": _ASSIST_SAID, "final": Bool()}, extra=True
)
ASSIST_RESPONSE = Obj({"type": Str(enum=("response",)), "text": _ASSIST_SAID, "final": Bool()}, extra=True)
ASSIST_RESULT = Obj(
    {
        "type": Str(enum=("result",)),
        "transcript": _ASSIST_SAID,
        "response": _ASSIST_SAID,
        "action": Bool(),
        "follow_up": Bool(),
        "reply_seconds": Num(0),
        "spoken": Str(enum=("tv", "none")),
    },
    extra=True,
)
ASSIST_CANCELLED = Obj(
    {"type": Str(enum=("cancelled",)), "reason": Str(enum=C.ASSIST_CANCEL_REASONS)}, extra=True
)


def _assist_error_check(value, path):
    if value["reason"] not in C.ASSIST_ERRORS[value["code"]]:
        raise SchemaError(path + ".reason", f"does not belong to {value['code']}")


ASSIST_ERROR = Check(
    Obj(
        {
            "type": Str(enum=("error",)),
            "code": Str(enum=tuple(C.ASSIST_ERRORS)),
            "reason": Str(enum=tuple(r for reasons in C.ASSIST_ERRORS.values() for r in reasons)),
            "message": TEXT,
            "action_may_have_run": Bool(),
        },
        extra=True,
    ),
    _assist_error_check,
)
ASSIST_OUT: dict[str, Schema] = {
    "ready": ASSIST_READY,
    "state": ASSIST_STATE,
    "transcript": ASSIST_TRANSCRIPT,
    "response": ASSIST_RESPONSE,
    "result": ASSIST_RESULT,
    "cancelled": ASSIST_CANCELLED,
    "error": ASSIST_ERROR,
}


def _one_step(value, path):
    if len({"message", "binary_bytes", "close"} & set(value)) != 1:
        raise SchemaError(path, "exactly one of message, binary_bytes and close is required")


def _flow_check(value, path):
    phone = {"start": ASSIST_START, "audio_end": ASSIST_AUDIO_END, "cancel": ASSIST_CANCEL}
    for i, step in enumerate(value):
        if "message" in step:
            known = phone if step["from"] == "phone" else ASSIST_OUT
            schema = known.get(step["message"].get("type"))
            if schema is None:
                raise SchemaError(f"{path}[{i}].message.type", "unknown message")
            schema.validate(step["message"], f"{path}[{i}].message")


# fixtures/voice/flows: one session (or two, when a `start` follows a `close`) as an ordered list.
ASSIST_FLOW = Check(
    Arr(
        Check(
            Obj(
                {"from": Str(enum=("phone", "tv"))},
                {
                    "message": Obj(extra=True),
                    "binary_bytes": Int(1, C.ASSIST_LIMITS["frame_max"]),
                    "close": Int(1000, 4999),
                    "note": TEXT,  # what happens outside the socket before this step
                },
            ),
            _one_step,
        ),
        1000,
        2,
    ),
    _flow_check,
)

SNAPSHOT = Obj(
    {
        "type": Str(enum=("snapshot",)),
        "protocol": Int(1, 1),
        "session_id": ID,
        "revision": Int(0),
        "tv": Obj({"id": ID, "name": NAME, "version": Str(32)}, extra=True),
        "receiver": RECEIVER,
        "now_playing": Maybe(NOW_PLAYING),
        "queue": QUEUE,
        "requests": Arr(REQUEST, 100),
        "photos": Maybe(OneOf(PRIVATE, PHOTOS)),
        "mirror": Maybe(MIRROR),
        "transfers": Arr(TRANSFER, 100),
        "you": YOU,
    },
    {
        "_comment": Str(500),
        "clock": INSTANT_LOOSE,
        "history": Arr(HISTORY_ROW, 1000),
        "pairing": Obj({"offer": Maybe(PAIRING_OFFER), "requests": Arr(PAIRING_REQUEST, 50)}, extra=True),
        "guest": Obj({"invite": Maybe(GUEST_INVITE), "sessions": Arr(GUEST_SESSION, 64)}, extra=True),
        "surface": Maybe(SURFACE),
        "match": Maybe(MATCH),
        "recovery": Maybe(RECOVERY),
        "airplay_pin": Maybe(AIRPLAY_PIN),
        "devices": Arr(DEVICE, 64),
        "settings": SETTINGS,
        "text_input": TEXT_INPUT,
        "update": UPDATE,
        "browser": BROWSER,
        "sound": Maybe(SOUND),
        "assist": ASSIST_AVAILABLE,  # added 2026-12-29: devices with `assist_use`
    },
    extra=True,
)

EVENT_DATA: dict[str, Schema] = {
    "now_playing": Maybe(NOW_PLAYING),
    "queue": QUEUE,
    "request": Obj(
        {"request_id": ID, "state": Str(enum=("pending", *C.STATUSES))},
        {"request": Maybe(REQUEST)},
        extra=True,
    ),
    "command": Obj(
        {"command_id": ID, "status": STATUS}, {"detail": DETAIL, "item_id": Maybe(ID)}, extra=True
    ),
    "photos": Maybe(OneOf(PRIVATE, PHOTOS)),
    "mirror": Maybe(MIRROR),
    "transfer": TRANSFER,
    "receiver": RECEIVER,
    "permissions": Obj({"permissions": PERMISSIONS}, extra=True),
    "revoked": Obj({"reason": Str(64)}, extra=True),
    "pairing_request": Obj(
        {"pairing_id": ID, "state": Str(enum=C.PAIRING_STATES)},
        {"request": Maybe(PAIRING_REQUEST)},
        extra=True,
    ),
    "pairing_offer": Obj({"offer": Maybe(PAIRING_OFFER)}, extra=True),
    "guest_invite": Obj({"invite": Maybe(GUEST_INVITE), "sessions": Arr(GUEST_SESSION, 64)}, extra=True),
    "settings": SETTINGS,
    "surface": Obj({"surface": Maybe(SURFACE)}, {"closed": Maybe(SURFACE)}, extra=True),
    "match": Obj({"match": Maybe(MATCH)}, extra=True),
    "recovery": Obj({"recovery": Maybe(RECOVERY)}, extra=True),
    "airplay_pin": Obj({"airplay_pin": Maybe(AIRPLAY_PIN)}, extra=True),
    "devices": Obj({"devices": Arr(DEVICE, 64)}, extra=True),
    "history": Obj({"changed": Bool()}, extra=True),
    "revision": Obj(),
    "text_input": TEXT_INPUT,
    "update": UPDATE,
    "browser": BROWSER,
    "sound": Maybe(SOUND),
    "assist": ASSIST_AVAILABLE,
}


def _event_check(value, path):
    schema = EVENT_DATA.get(value["event"])
    if schema is None:
        raise SchemaError(path + ".event", "unknown event")
    schema.validate(value["data"], path + ".data")


EVENT = Check(
    Obj(
        {"type": Str(enum=("event",)), "revision": Int(0), "event": Str(64), "data": Any_()},
        {"session_id": ID},
        extra=True,
    ),
    _event_check,
)

REQUESTS: dict[str, Schema] = {
    "pair_start": PAIR_START,
    "guest_join": GUEST_JOIN,
    "resolve": RESOLVE,
    "command": COMMAND,
    "queue_move": QUEUE_MOVE,
    "control": CONTROL,
    "remote": REMOTE,
    "remote_text": REMOTE_TEXT,
    "remote_power": REMOTE_POWER,
    "photos_control": PHOTOS_CONTROL,
    "transfer_create": TRANSFER_CREATE,
    "mirror_start": MIRROR_START,
    "mirror_signal": MIRROR_SIGNAL,
    "session_private": SESSION_PRIVATE,
    "players_default": PLAYERS_DEFAULT,
    "ui_command": UI_COMMAND,
    "mirror_stop": MIRROR_STOP,
    "integration_submit": INTEGRATION_SUBMIT,
    "update_request": UPDATE_REQUEST,
    "settings_put": SETTINGS_PUT,
    "assist_start": ASSIST_START,
    "assist_audio_end": ASSIST_AUDIO_END,
    "assist_cancel": ASSIST_CANCEL,
}
# -- local UI socket: the answer of connections.test/configure/import/disconnect ------------------------

CONNECTION_STATUS = Obj(
    {
        "id": ID,
        "name": NAME,
        "state": Str(enum=("connected", "off", "error", "not_configured", "unsupported")),
        "detail": Maybe(TEXT),
    },
    extra=True,
)

RESPONSES: dict[str, Schema] = {
    "error": ERROR,
    "info": INFO,
    "pair_started": PAIR_STARTED,
    "pair_state": PAIR_STATE,
    "session": SESSION,
    "resolved": RESOLVED,
    "command_result": COMMAND_RESULT,
    "snapshot": SNAPSHOT,
    "event": EVENT,
    "media": MEDIA,
    "immich_albums": IMMICH_ALBUMS,
    "immich_album": IMMICH_ALBUM,
    "players": PLAYERS_LIST,
    "history": HISTORY_LIST,
    "stale_revision": STALE_REVISION,
    "mirror_signal_out": MIRROR_SIGNAL_OUT,
    "mirror_started": MIRROR_STARTED,
    "mirror_stats": MIRROR_STATS,
    "airplay_health": AIRPLAY_HEALTH,
    "airplay_log": AIRPLAY_LOG,
    "connection_status": CONNECTION_STATUS,
    "update": UPDATE,
    "update_state": UPDATE_STATE,
    "update_status": UPDATE_STATUS,
    "browser": BROWSER,
    "browser_check": BROWSER_CHECK,
    "browser_config": BROWSER_CONFIG,
    "device_settings": DEVICE_SETTINGS,
    "assist_status": ASSIST_STATUS,
    **{f"assist_{name}": schema for name, schema in ASSIST_OUT.items()},
    "assist_flow": ASSIST_FLOW,
}
SCHEMAS: dict[str, Schema] = {**REQUESTS, **RESPONSES}


def main(argv: Sequence[str] | None = None) -> int:
    """Write every schema as ``<dir>/<name>.schema.json``."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: couchloom-protocol-schemas <output-directory>", file=sys.stderr)
        return 2
    out = Path(args[0])
    out.mkdir(parents=True, exist_ok=True)
    for name, schema in SCHEMAS.items():
        document = {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": name, **schema.json()}
        (out / f"{name}.schema.json").write_text(json.dumps(document, indent=1, sort_keys=True) + "\n")
    print(f"wrote {len(SCHEMAS)} schemas to {out}")
    return 0
