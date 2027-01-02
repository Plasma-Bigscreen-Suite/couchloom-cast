"""Small shared helpers: time, ids, private files, errors."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from couchloom_protocol.constants import ERROR_HTTP_STATUS


class ApiError(Exception):
    """An error with a contract code; becomes ``{"ok": false, "error": {...}}``."""

    def __init__(self, code: str, message: str, **extra: Any):
        assert code in ERROR_HTTP_STATUS, code
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    @property
    def http_status(self) -> int:
        return ERROR_HTTP_STATUS[self.code]

    def body(self) -> dict[str, Any]:
        return {"ok": False, "error": {"code": self.code, "message": self.message}, **self.extra}


class Clock:
    """Wall and monotonic time; tests replace it to move time without sleeping."""

    def time(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%S") + "Z"


def iso_exact(ts: float) -> str:
    """With milliseconds: for what others count on from, where a whole second is too coarse."""
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def iso_dt(value: datetime | None) -> str | None:
    if value is None:
        return None
    return iso(value.timestamp())


def parse_iso(value: str | None) -> float | None:
    if not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:20]


def new_uuid() -> str:
    return str(uuid.uuid4())


def token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def same(a: str | None, b: str | None) -> bool:
    """Constant-time comparison of two strings (False when either is missing)."""
    if a is None or b is None:
        return False
    return hmac.compare_digest(a.encode(), b.encode())


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def mac(key: bytes, *parts: str) -> str:
    return b64url(hmac.new(key, "\x1f".join(parts).encode(), hashlib.sha256).digest())


def private_dir(path: Path, mode: int = 0o700) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, mode)
    return path


def write_private(path: Path, data: bytes | str) -> None:
    """Atomically write a 0600 file."""
    if isinstance(data, str):
        data = data.encode()
    temporary = path.with_name(path.name + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def write_json_private(path: Path, value: Any) -> None:
    write_private(path, json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def first_name(name: str | None) -> str | None:
    if not name:
        return name
    return name.split()[0][:32]


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
