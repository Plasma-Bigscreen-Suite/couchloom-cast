"""Bounded, private temporary copies of phone files (``TransferStore``).

- One directory, ``<cache>/transfers`` (0700); one file per transfer named by its random id
  (``<id>.part`` while receiving), created with ``O_EXCL|O_NOFOLLOW`` and mode 0600. The sender's
  file name is kept only as a display string, never as a path.
- ``create`` refuses sizes over the cap and sizes that would leave less than ``reserve`` bytes
  free on the disk; ``write`` accepts only the next bytes (a retransmitted chunk already stored
  is acknowledged without being written twice) and never beyond the declared size.
- ``finish`` reads the real first bytes: only video, audio and photo formats pass, and the
  declared type family must agree with them. Anything else is deleted at once.
- Files go away on ``cancel``, ``release`` (nothing queued or playing needs it), the sender's
  session ending (``end_owner``), idle expiry of an unfinished transfer, the lifetime of a ready
  one, and at start-up (``cleanup(startup=True)``): after a crash nothing in memory refers to them.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import time
from dataclasses import dataclass, replace
from pathlib import Path

from couchloom_protocol.ports import Problem, TransferInfo

from .private import private_dir, remove
from .sniff import FILE_EXTENSIONS, MEDIA_KINDS, detect

GIB = 1024**3


class TransferError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _refusal(transfer_id: str, code: str, message: str, current: TransferInfo | None = None) -> TransferInfo:
    """Ordinary failures are results, not exceptions (ports rule); ``current`` keeps the offsets."""
    if current is not None:
        return replace(current, problem=Problem(code, message))
    return TransferInfo(transfer_id, "", 0, 0, "failed", problem=Problem(code, message))


@dataclass
class _Entry:
    info: TransferInfo
    owner: str
    touched: float
    expires: float | None = None  # ready files: lifetime end


class FileTransferStore:
    def __init__(
        self,
        cache_dir: Path,
        *,
        max_size: int = 4 * GIB,
        reserve: int = 1 * GIB,
        idle_timeout: float = 600.0,
        ready_lifetime: float = 12 * 3600.0,
        clock=time.monotonic,
        disk_usage=shutil.disk_usage,
    ):
        self.root = Path(cache_dir) / "transfers"
        self.max_size = max_size
        self.reserve = reserve
        self.idle_timeout = idle_timeout
        self.ready_lifetime = ready_lifetime
        self.clock = clock
        self.disk_usage = disk_usage
        self._entries: dict[str, _Entry] = {}
        self._lock = asyncio.Lock()

    # -- helpers -----------------------------------------------------------------------------
    def _path(self, transfer_id: str, suffix: str = ".part") -> Path:
        return self.root / f"{transfer_id}{suffix}"

    def _entry(self, transfer_id: str) -> _Entry:
        entry = self._entries.get(transfer_id)
        if entry is None:
            raise TransferError("canceled", "No such transfer")
        return entry

    def _fail(self, entry: _Entry, code: str, message: str, state: str = "failed") -> TransferInfo:
        if entry.info.path is not None:
            remove(entry.info.path)
        remove(self._path(entry.info.transfer_id))
        entry.info = replace(entry.info, state=state, path=None, problem=Problem(code, message))
        return entry.info

    # -- port --------------------------------------------------------------------------------
    async def create(self, owner: str, name: str, size: int, mime: str | None) -> TransferInfo:
        try:
            return await self._create(owner, name, size, mime)
        except TransferError as exc:
            return _refusal("", exc.code, str(exc))

    async def write(self, transfer_id: str, offset: int, data: bytes) -> TransferInfo:
        try:
            return await self._write(transfer_id, offset, data)
        except TransferError as exc:
            entry = self._entries.get(transfer_id)
            return _refusal(transfer_id, exc.code, str(exc), entry.info if entry else None)

    async def finish(self, transfer_id: str) -> TransferInfo:
        try:
            return await self._finish(transfer_id)
        except TransferError as exc:
            entry = self._entries.get(transfer_id)
            return _refusal(transfer_id, exc.code, str(exc), entry.info if entry else None)

    async def _create(self, owner: str, name: str, size: int, mime: str | None) -> TransferInfo:
        if type(size) is not int or size <= 0:
            raise TransferError("unsupported", "The file size is missing")
        if size > self.max_size:
            raise TransferError("too_large", "This file is larger than the TV accepts")
        private_dir(self.root)
        pending = sum(
            e.info.size - e.info.received for e in self._entries.values() if e.info.state == "receiving"
        )
        if self.disk_usage(self.root).free - pending - size < self.reserve:
            raise TransferError("no_space", "The TV does not have enough free space for this file")
        display = "".join(c for c in str(name)[:200] if c.isprintable() and c not in "/\\") or "file"
        transfer_id = secrets.token_hex(12)
        fd = os.open(self._path(transfer_id), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        info = TransferInfo(transfer_id, display, size, 0, "receiving", mime=(mime or None))
        self._entries[transfer_id] = _Entry(info, owner, self.clock())
        return info

    async def _write(self, transfer_id: str, offset: int, data: bytes) -> TransferInfo:
        async with self._lock:
            entry = self._entry(transfer_id)
            info = entry.info
            if info.state != "receiving":
                raise TransferError("unsupported", "This transfer is not receiving")
            if type(offset) is not int or offset < 0 or offset + len(data) > info.size:
                raise TransferError("unsupported", "The chunk is outside the file")
            if offset + len(data) <= info.received:
                entry.touched = self.clock()
                return info  # a retransmitted chunk that is already stored
            if offset != info.received:
                raise TransferError("unsupported", f"Expected offset {info.received}")
            if self.disk_usage(self.root).free - len(data) < self.reserve // 2:
                self._fail(entry, "no_space", "The TV ran out of free space")
                raise TransferError("no_space", "The TV ran out of free space")
            fd = os.open(self._path(transfer_id), os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            entry.info = replace(info, received=info.received + len(data))
            entry.touched = self.clock()
            return entry.info

    async def _finish(self, transfer_id: str) -> TransferInfo:
        async with self._lock:
            entry = self._entry(transfer_id)
            info = entry.info
            if info.state == "ready":
                return info
            if info.state != "receiving":
                raise TransferError("unsupported", "This transfer is not receiving")
            if info.received != info.size:
                raise TransferError("not_ready", "The file is incomplete")
            entry.info = info = replace(info, state="validating")
            part = self._path(transfer_id)
            with part.open("rb") as handle:
                head = handle.read(262144)
            sniffed = detect(head, info.mime)
            family = (info.mime or "").split("/", 1)[0]
            kind = sniffed.kind
            is_image = kind.startswith("image:")
            if (kind not in MEDIA_KINDS and not is_image) or kind in ("hls", "dash"):
                return self._fail(
                    entry, "unsupported_media", "This file is not a video, song or photo the TV can show"
                )
            if sniffed.drm:
                return self._fail(entry, "drm", "This file is copy-protected")
            expected = "image" if is_image else ("audio" if kind == "audio" else "video")
            if (
                family
                and family not in (expected, "application")
                and not (expected == "video" and family == "audio")
            ):
                return self._fail(entry, "unsupported_media", "The file's contents do not match its type")
            final = self._path(transfer_id, FILE_EXTENSIONS.get(kind, ".bin"))
            os.replace(part, final)
            entry.info = replace(info, state="ready", path=final, mime=sniffed.mime)
            entry.expires = self.clock() + self.ready_lifetime
            entry.touched = self.clock()
            return entry.info

    async def cancel(self, transfer_id: str) -> None:
        async with self._lock:
            entry = self._entries.get(transfer_id)
            if entry is not None and entry.info.state not in ("canceled",):
                self._fail(entry, "canceled", "The transfer was canceled", state="canceled")

    async def release(self, transfer_id: str) -> None:
        async with self._lock:
            entry = self._entries.pop(transfer_id, None)
            if entry is not None:
                self._fail(entry, "canceled", "Released")

    async def end_owner(self, owner: str) -> int:
        """The sender's session ended: everything it sent goes, finished or not."""
        ids = [tid for tid, e in self._entries.items() if e.owner == owner]
        for tid in ids:
            await self.release(tid)
        return len(ids)

    def extend(self, transfer_id: str, seconds: float) -> None:
        """A queued item needs the file longer than the default lifetime."""
        entry = self._entry(transfer_id)
        if entry.info.state == "ready":
            entry.expires = max(entry.expires or 0.0, self.clock() + seconds)

    async def cleanup(self, *, startup: bool = False) -> int:
        removed = 0
        async with self._lock:
            if startup:
                self._entries.clear()
                if self.root.is_dir():
                    for child in self.root.iterdir():
                        if child.is_file() or child.is_symlink():
                            child.unlink()
                            removed += 1
                return removed
            now = self.clock()
            for tid, entry in list(self._entries.items()):
                state = entry.info.state
                idle = state == "receiving" and now - entry.touched > self.idle_timeout
                old = state == "ready" and entry.expires is not None and now > entry.expires
                if (idle or old) and self._fail(
                    entry, "expired", "The temporary copy expired", state="failed"
                ):
                    removed += 1
                if state in ("failed", "canceled") and now - entry.touched > self.idle_timeout:
                    del self._entries[tid]
            # Files nobody knows about (another instance, a crash during a rename).
            known = {
                p.name
                for e in self._entries.values()
                for p in (self._path(e.info.transfer_id), e.info.path)
                if p is not None
            }
            if self.root.is_dir():
                for child in self.root.iterdir():
                    if child.name not in known and (child.is_file() or child.is_symlink()):
                        child.unlink()
                        removed += 1
        return removed

    async def get(self, transfer_id: str) -> TransferInfo | None:
        entry = self._entries.get(transfer_id)
        return entry.info if entry else None

    def files(self) -> list[Path]:
        return sorted(self.root.iterdir()) if self.root.is_dir() else []
