"""Hands Home Assistant's requests to the receiver over the local UI socket (CONTRACT section 8).

The socket is the same-user channel the contract gives "TV app, integrations, tests". It carries
owner rights, so this module sends only the few commands below, each built here from values the
Cast component has already checked and permitted (``home_assistant.py``); nothing from Home
Assistant is passed through as is.

Commands used:

- ``integration.submit`` (requested from the receiver in ``protocol/CHANGES.md``):
  ``{"source": "home_assistant", "command_id", "input": {"kind": "url", "url"}, "action":
  "play_now" | "ask" | "queue", "start_time": seconds | null}`` → ``{"command_id", "status", ...}``.
  The receiver resolves the URL, applies its own rules and records Home Assistant as the sender.
- Until the receiver has it (it answers ``not_found`` "Unknown command"): ``resolve`` and then
  ``commands.submit`` (CONTRACT section 8) with the first candidate. These carry the owner's
  rights, and the owner cannot "ask", so ``ask`` becomes ``queue``: a Home Assistant request
  never interrupts what plays without the owner's say.
- ``state`` for the current item and ``control.<action>`` with ``{"command_id", "item_id"}`` for
  stop, play, pause, next and previous on what plays now.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

from couchloom_protocol.sandbox import shared_runtime

LINE_LIMIT = 4 * 1024 * 1024  # the owner snapshot can be large; the reader must hold one line


class ReceiverError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return shared_runtime(Path(runtime)) / "couchloom-cast" / "ui.sock"


class UiSocketReceiver:
    def __init__(self, path: Path | None = None, timeout_s: float = 10.0) -> None:
        self.path = path
        self.timeout_s = timeout_s

    async def request(self, command: str, **arguments: Any) -> dict[str, Any]:
        path = self.path or socket_path()
        request_id = str(uuid.uuid4())
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(str(path), limit=LINE_LIMIT), self.timeout_s
            )
        except (OSError, TimeoutError) as error:
            raise ReceiverError("unavailable", "Couchloom Cast is not running") from error
        try:
            writer.write((json.dumps({"id": request_id, "command": command, **arguments}) + "\n").encode())
            await writer.drain()
            return await asyncio.wait_for(self._reply(reader, request_id), self.timeout_s)
        except TimeoutError as error:
            raise ReceiverError("timeout", "Couchloom Cast did not answer in time") from error
        except (OSError, ValueError, asyncio.IncompleteReadError) as error:
            raise ReceiverError("unavailable", "The connection to Couchloom Cast was lost") from error
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    @staticmethod
    async def _reply(reader: asyncio.StreamReader, request_id: str) -> dict[str, Any]:
        # The receiver sends its snapshot and events on the same socket: skip to our reply.
        while True:
            line = await reader.readline()
            if not line:
                raise asyncio.IncompleteReadError(b"", None)
            message = json.loads(line)
            if not isinstance(message, dict) or message.get("id") != request_id or "ok" not in message:
                continue
            if message["ok"]:
                result = message.get("result")
                return result if isinstance(result, dict) else {}
            error = message.get("error") or {}
            raise ReceiverError(str(error.get("code", "internal")), str(error.get("message", "")))

    async def submit(
        self, *, command_id: str, url: str, action: str, start_time: float | None
    ) -> dict[str, Any]:
        try:
            return await self.request(
                "integration.submit",
                source="home_assistant",
                command_id=command_id,
                input={"kind": "url", "url": url},
                action=action,
                start_time=start_time,
            )
        except ReceiverError as error:
            if error.code != "not_found":
                raise
        snapshot = await self.request("state")
        tv = snapshot.get("tv")
        tv_id = tv.get("id") if isinstance(tv, dict) else None
        preview = await self.request("resolve", input={"kind": "url", "url": url})
        preview_id = preview.get("preview_id")
        if not isinstance(tv_id, str) or not isinstance(preview_id, str):
            raise ReceiverError("unavailable", "Couchloom Cast could not open that link")
        body: dict[str, Any] = {
            "command_id": command_id,
            "tv_id": tv_id,
            "preview_id": preview_id,
            "candidate": 0,
            "action": "queue" if action == "ask" else action,
        }
        if start_time is not None:
            body["start_time"] = start_time
        return await self.request("commands.submit", **body)

    async def control(self, action: str) -> dict[str, Any]:
        """``action`` on what plays now; ``not_found`` when nothing does."""
        now = (await self.request("state")).get("now_playing")
        item_id = now.get("item_id") if isinstance(now, dict) else None
        if not isinstance(item_id, str):
            raise ReceiverError("not_found", "Nothing is playing")
        return await self.request(f"control.{action}", command_id=str(uuid.uuid4()), item_id=item_id)
