"""A small Music Assistant client on MA's own WebSocket API, and its ``Connection`` (T13).

Wire format, as ``music-assistant-client`` 1.8 (the version Couchside pins) speaks it:
connect to ``<server>/ws``; the server first sends its info (``server_id``, ``schema_version``,
``min_supported_schema_version`` ...); from schema 28 the client sends
``{"message_id", "command": "auth", "args": {"token"}}``; every command is
``{"message_id", "command", "args"}`` answered by ``{"message_id", "result"}`` (``"partial":
true`` chunks are joined) or ``{"message_id", "error_code", "details"}``; events arrive as
``{"event", "object_id", "data"}``.

Commands used: ``providers``, ``players/all``, ``players/get``, ``player_queues/all``,
``player_queues/get``, ``music/item_by_uri``, ``music/search`` (read), ``player_queues/play_media``
(the one write, sent once per cast), ``players/cmd/{play,pause,stop,next,previous,seek,
volume_set,volume_up,volume_down,volume_mute}`` (only when the person uses the controls).
Couchside keeps its own MA connection; this one never duplicates the music queue: MA owns it.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import secrets
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from couchloom_protocol.ports import ServiceStatus

from .private import read_private_json, remove, write_private_json

SCHEMA_AUTH = 28


class MAError(Exception):
    def __init__(self, code: str, message: str, sent: bool = False):
        super().__init__(message)
        self.code = code
        self.sent = sent  # the command reached the server; its effect is unknown


def ws_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https", "ws", "wss") or not parts.hostname or parts.username:
        raise ValueError("The Music Assistant address must be http(s)://host:port")
    scheme = {"http": "ws", "https": "wss"}.get(parts.scheme, parts.scheme)
    path = parts.path.rstrip("/")
    return f"{scheme}://{parts.netloc}{path if path.endswith('/ws') else path + '/ws'}"


class MAClient:
    """One connection with request futures and an event fan-out. Reconnects on demand."""

    def __init__(self, url: str, token: str, *, timeout: float = 10.0):
        self.url = ws_url(url)
        self._token = token
        self.timeout = timeout
        self.server_info: dict[str, Any] | None = None
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._partial: dict[str, list] = {}
        self._lock = asyncio.Lock()
        self._ids = itertools.count(1)
        self.listeners: list[Callable[[dict[str, Any]], None]] = []

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._ws.closed

    async def connect(self) -> None:
        async with self._lock:
            if self.connected:
                return
            await self._close_quietly()
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None), trust_env=False)
            try:
                async with asyncio.timeout(self.timeout):
                    self._ws = await self._session.ws_connect(self.url, heartbeat=55, max_msg_size=0)
                    info = await self._ws.receive_json()
            except (aiohttp.ClientError, OSError, TimeoutError, ValueError, TypeError) as exc:
                await self._close_quietly()
                raise MAError("provider_unavailable", "Music Assistant cannot be reached") from exc
            except asyncio.CancelledError:  # stopped while connecting: leave no open session behind
                await self._close_quietly()
                raise
            if not isinstance(info, dict) or "schema_version" not in info:
                await self._close_quietly()
                raise MAError("provider_unavailable", "This is not a Music Assistant server")
            self.server_info = info
            self._reader = asyncio.create_task(self._read())
        if int(info.get("schema_version", 0)) >= SCHEMA_AUTH:
            try:
                ok = await self.command("auth", token=self._token)
            except MAError as exc:
                await self.close()
                raise MAError("sign_in_required", "Music Assistant refused the token") from exc
            if not ok:
                await self.close()
                raise MAError("sign_in_required", "Music Assistant refused the token")

    async def _read(self) -> None:
        ws = self._ws
        assert ws is not None
        try:
            async for message in ws:
                if message.type != aiohttp.WSMsgType.TEXT:
                    break
                try:
                    data = message.json()
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                if "event" in data:
                    for listener in list(self.listeners):
                        listener(data)
                    continue
                future = self._pending.get(str(data.get("message_id")))
                if future is None or future.done():
                    continue
                if "error_code" in data:
                    future.set_exception(
                        MAError("provider_unavailable", str(data.get("details") or "Error"), True)
                    )
                elif data.get("partial"):
                    self._partial.setdefault(str(data["message_id"]), []).extend(data.get("result") or [])
                else:
                    result = data.get("result")
                    partial = self._partial.pop(str(data.get("message_id")), None)
                    future.set_result(partial + list(result or []) if partial is not None else result)
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(
                        MAError("provider_unavailable", "Music Assistant disconnected", True)
                    )

    async def command(self, command: str, **args: Any) -> Any:
        if not self.connected:
            raise MAError("provider_unavailable", "Music Assistant is not connected")
        message_id = f"cast-{next(self._ids)}-{secrets.token_hex(4)}"
        future = asyncio.get_running_loop().create_future()
        self._pending[message_id] = future
        try:
            await self._ws.send_json({"message_id": message_id, "command": command, "args": args})
        except (ConnectionError, RuntimeError, aiohttp.ClientError) as exc:
            self._pending.pop(message_id, None)
            raise MAError("provider_unavailable", "Music Assistant disconnected") from exc
        try:
            async with asyncio.timeout(self.timeout):
                return await future
        except TimeoutError as exc:
            raise MAError("timeout", "Music Assistant did not answer in time", True) from exc
        finally:
            self._pending.pop(message_id, None)

    async def _close_quietly(self) -> None:
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        if self._session is not None:
            with contextlib.suppress(Exception):
                await self._session.close()
        self._ws = self._session = None

    async def close(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._reader
            self._reader = None
        await self._close_quietly()


class MusicAssistantConnection:
    """T13 row: address, token and this TV's speaker (MA player id). Stored 0600, never echoed."""

    id = "music_assistant"

    def __init__(self, config_dir: Path, *, client_factory: Callable[[str, str], MAClient] = MAClient):
        self.path = Path(config_dir) / "media" / "music_assistant.json"
        self.client_factory = client_factory
        self.client: MAClient | None = None
        self._last: ServiceStatus | None = None
        self._refused = False  # the token was refused: asking again cannot help, only new settings
        self._speakers: list[dict[str, str]] = []  # from the last test, for choosing this TV's one

    def settings(self) -> dict[str, Any] | None:
        try:
            data = read_private_json(self.path)
        except (PermissionError, ValueError):
            return None
        if data and isinstance(data.get("url"), str) and isinstance(data.get("token"), str):
            return data
        return None

    def players(self) -> dict[str, str]:
        """Room name → MA player id ("" room = this TV's own Sendspin player)."""
        data = self.settings() or {}
        rooms = data.get("rooms") if isinstance(data.get("rooms"), dict) else {}
        result = {str(k): str(v) for k, v in rooms.items() if isinstance(v, str)}
        if isinstance(data.get("player_id"), str) and data["player_id"]:
            result.setdefault("", data["player_id"])
        return result

    async def get_client(self) -> MAClient:
        data = self.settings()
        if data is None:
            raise MAError("provider_unavailable", "Music Assistant is not set up on this TV")
        if self.client is None or self.client.url != ws_url(data["url"]):
            if self.client is not None:
                await self.client.close()
            self.client = self.client_factory(data["url"], data["token"])
        await self.client.connect()
        return self.client

    def describe(self) -> Mapping[str, Any]:
        data = self.settings()
        return {
            "id": self.id,
            "name": "Music Assistant",
            "fields": [
                {
                    "key": "url",
                    "label": "Server address",
                    "secret": False,
                    "value": data["url"] if data else None,
                },
                {"key": "token", "label": "Long-lived token", "secret": True, "set": bool(data)},
                {
                    "key": "player_id",
                    "label": "This room's speaker",
                    "secret": False,
                    "value": data.get("player_id") if data else None,
                    "choices": list(self._speakers),
                },
            ],
        }

    async def status(self) -> ServiceStatus:
        if self.settings() is None:
            return ServiceStatus(self.id, "Music Assistant", "not_configured")
        online = self.client is not None and self.client.connected
        if self._last is None or not (online or self._refused):
            return await self.test()  # never "connected" from an earlier time
        return self._last

    async def test(self) -> ServiceStatus:
        data = self.settings()
        if data is None:
            return ServiceStatus(self.id, "Music Assistant", "not_configured")
        try:
            client = await self.get_client()
            players = await client.command("players/all")
        except MAError as exc:
            self._refused = exc.code == "sign_in_required"
            self._last = ServiceStatus(self.id, "Music Assistant", "error", str(exc))
            return self._last
        self._refused = False
        self._speakers = [
            {"id": str(p["player_id"]), "name": str(p.get("name") or p["player_id"])}
            for p in players or []
            if isinstance(p, dict) and p.get("player_id")
        ][:64]
        wanted = data.get("player_id")
        found = next((p for p in players or [] if isinstance(p, dict) and p.get("player_id") == wanted), None)
        if wanted and found is None:
            detail = "Connected, but this room's speaker is not in Music Assistant"
            self._last = ServiceStatus(self.id, "Music Assistant", "error", detail)
        else:
            name = found.get("name") if found else None
            self._last = ServiceStatus(
                self.id, "Music Assistant", "connected", f"Speaker: {name}" if name else None
            )
        return self._last

    async def configure(self, values: Mapping[str, str]) -> ServiceStatus:
        """Tested before it is kept. Without ``url`` only what is given changes (a new speaker)."""
        kept = self.settings()
        if "url" not in values and kept:
            values = {"url": kept["url"], "player_id": kept.get("player_id") or "", **values}
        url = str(values.get("url") or "").strip().rstrip("/")
        token = str(values.get("token") or "").strip()
        player_id = str(values.get("player_id") or "").strip()
        current = self.settings()
        if not token and current and current["url"] == url:
            token = current["token"]
        try:
            ws_url(url)
        except ValueError as exc:
            return ServiceStatus(self.id, "Music Assistant", "error", str(exc))
        if not 16 <= len(token) <= 4096 or any(ord(c) < 33 for c in token):
            return ServiceStatus(
                self.id, "Music Assistant", "error", "Enter a long-lived token from Music Assistant"
            )
        if len(player_id) > 256 or any(ord(c) < 32 for c in player_id):
            return ServiceStatus(self.id, "Music Assistant", "error", "Choose this room's speaker")
        rooms = (current or {}).get("rooms") or {}
        previous = self.path.read_bytes() if self.path.exists() else None
        write_private_json(self.path, {"url": url, "token": token, "player_id": player_id, "rooms": rooms})
        if self.client is not None:
            await self.client.close()
            self.client = None
        status = await self.test()
        if status.state != "connected":
            if previous is None:
                remove(self.path)
            else:
                write_private_json(self.path, json.loads(previous))
        return status

    async def close(self) -> None:
        """The receiver stops: end the session, keep the settings."""
        if self.client is not None:
            await self.client.close()
            self.client = None

    async def disconnect(self) -> ServiceStatus:
        await self.close()
        remove(self.path)
        self._last = None
        return ServiceStatus(self.id, "Music Assistant", "not_configured")
