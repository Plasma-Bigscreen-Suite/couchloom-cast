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
import secrets
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from couchloom_protocol.ports import Problem, ServiceStatus

from . import couchside
from .private import read_private_json, remove, write_private_json

SCHEMA_AUTH = 28
CONFIGURE_TIMEOUT = 15.0  # for the whole try, below what the receiver waits (20 s)
SPEAKER_GONE = "The speaker chosen before is not in this Music Assistant, so music plays on this TV's own"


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


def _speakers(players: Any) -> list[dict[str, str]]:
    return [
        {"id": str(p["player_id"]), "name": str(p.get("name") or p["player_id"])}
        for p in players or []
        if isinstance(p, dict) and p.get("player_id")
    ][:64]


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
            players = await (await self.get_client()).command("players/all")
        except MAError as exc:
            self._refused = exc.code == "sign_in_required"
            self._last = ServiceStatus(self.id, "Music Assistant", "error", str(exc))
            return self._last
        self._refused = False
        self._speakers = _speakers(players)
        self._last = self._judge(data.get("player_id"), self._speakers)
        return self._last

    def _judge(self, wanted: str | None, speakers: list[dict[str, str]]) -> ServiceStatus:
        """Music Assistant answered: is this room's speaker one of its own?"""
        found = next((s for s in speakers if s["id"] == wanted), None)
        if wanted and found is None:
            detail = "Connected, but this room's speaker is not in Music Assistant"
            return ServiceStatus(self.id, "Music Assistant", "error", detail)
        detail = f"Speaker: {found['name']}" if found else None
        return ServiceStatus(self.id, "Music Assistant", "connected", detail)

    async def configure(self, values: Mapping[str, str]) -> ServiceStatus:
        """Tried on a connection of its own and kept only when it works; until then, and when it does
        not, the one in use goes on. What is not given stays: the address, the token (for the same
        address) and the speaker, unless this Music Assistant does not have that speaker."""

        def refused(detail: str) -> ServiceStatus:
            return ServiceStatus(self.id, "Music Assistant", "error", detail)

        current = self.settings() or {}
        url = str(values["url"] if "url" in values else current.get("url") or "").strip().rstrip("/")
        token = str(values.get("token") or "").strip()
        if not token and current and current["url"] == url:
            token = current["token"]
        inherited = "player_id" not in values
        player_id = str((current if inherited else values).get("player_id") or "").strip()
        try:
            ws_url(url)
        except ValueError as exc:
            return refused(str(exc))
        if not 16 <= len(token) <= 4096 or any(ord(c) < 33 for c in token):
            return refused("Enter a long-lived token from Music Assistant")
        if len(player_id) > 256 or any(ord(c) < 32 for c in player_id):
            return refused("Choose this room's speaker")
        client = self.client_factory(url, token)
        kept = False
        try:
            async with asyncio.timeout(CONFIGURE_TIMEOUT):
                await client.connect()
                speakers = _speakers(await client.command("players/all"))
            status = self._judge(player_id, speakers)
            if status.state != "connected" and inherited:
                player_id = ""
                status = ServiceStatus(self.id, "Music Assistant", "connected", SPEAKER_GONE)
            if status.state != "connected":
                return status
            rooms = current.get("rooms") or {}
            write_private_json(
                self.path, {"url": url, "token": token, "player_id": player_id, "rooms": rooms}
            )
            kept = True
        except MAError as exc:
            return refused(str(exc))
        except TimeoutError:
            return refused("Music Assistant did not answer in time")
        finally:
            if not kept:
                await client.close()
        previous, self.client = self.client, client
        self._speakers, self._last, self._refused = speakers, status, False
        if previous is not None:
            await previous.close()
        return status

    async def import_from(self, source: str) -> ServiceStatus | Problem:
        """Connect with the sign-in another app on this TV has. The token stays between the two."""
        if source != "couchside":
            return Problem("invalid_request", "There is no sign-in to use from there")
        try:
            values = couchside.sign_in()
        except couchside.SignInError as exc:
            return Problem("unavailable", str(exc))
        return await self.configure(values)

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
