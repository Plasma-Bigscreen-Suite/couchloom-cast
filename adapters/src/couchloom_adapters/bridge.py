"""How Couchloom Cast reaches the TV apps: through the existing Bigscreen Bridge, never around it.

Transport choice, from ``bigscreen-bridge`` (``docs/protocol.md`` and ``local.py``):

- ``org.bigscreen.Bridge.Control.Execute`` on the session bus accepts only ``get_state``,
  ``focus``, ``play``, ``pause``, ``stop``, ``seek``, ``set_volume``, ``mute`` and ``unmute``
  (``CONTROL_COMMANDS``); ``open`` is *not* there, and neither are the per-app
  ``volume_set``/``volume_mute``. Opening content therefore needs the authenticated WebSocket
  (``ws://127.0.0.1:<port>/ws``, ``Authorization: Bearer``), whose ``open`` validates IDs, cold
  launches, waits for readiness and keeps the bridge's single mutation lock and focus handling.
- The token is read by the receiver process only, from the bridge's own private config
  (``~/.config/bigscreen-bridge/config.json``, which must be 0600 in a 0700 directory owned by
  this user, exactly the bridge's own ``load_config`` rule). It is never logged, never sent
  anywhere but that loopback socket, and never leaves this object.
- Transport commands use ``Control`` when the session bus has it (no token involved), else the
  WebSocket. App state is the WebSocket's pushed ``state`` snapshots (replaced whole).

Request ids are derived from the cast's ``command_id``, so a retry inside one WebSocket session
is answered from the bridge's own cache; across reconnects the adapters' ledger guarantees one
``open`` per command.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import stat
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiohttp
from couchloom_protocol.sandbox import host_config_home

CONTROL_NAME = "org.bigscreen.Bridge"
CONTROL_PATH = "/org/bigscreen/Bridge"
CONTROL_IFACE = "org.bigscreen.Bridge.Control"
CONTROL_COMMANDS = frozenset(
    ("get_state", "focus", "play", "pause", "stop", "seek", "set_volume", "mute", "unmute")
)
# Codes that mean the request never reached an app: safe to report as a plain failure.
NOT_SENT = frozenset(
    (
        "invalid_request",
        "unsupported",
        "unknown_app",
        "not_installed",
        "not_found",
        "window_manager_unavailable",
        "launch_failed",
        "readiness_timeout",
        "not_ready",
        "invalid_auth",
        "unauthorized",
        "content_not_found",
        "resume_unavailable",
        "not_playing",
        "busy",
    )
)


class BridgeError(Exception):
    def __init__(self, code: str, message: str, *, sent: bool = False):
        super().__init__(message)
        self.code = code
        self.sent = sent  # True: the bridge may have acted; reconcile instead of retrying


def default_config_path() -> Path:
    """The bridge's own config. Inside the Flatpak it is the host's ``~/.config/bigscreen-bridge``
    (exposed read-only by the manifest), not the sandbox's private config folder."""
    return host_config_home() / "bigscreen-bridge" / "config.json"


def load_bridge_config(path: Path) -> dict[str, Any]:
    """The bridge's own rules (``bigscreen_bridge.config.load_config``), read-only."""
    parent, info = path.parent.lstat(), path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or not stat.S_ISDIR(parent.st_mode)
        or info.st_uid != os.getuid()
        or parent.st_uid != os.getuid()
        or (info.st_mode | parent.st_mode) & 0o077
    ):
        raise PermissionError("The bridge config must be private to this user")
    config = json.loads(path.read_text())
    token = config.get("token") if isinstance(config, dict) else None
    if not isinstance(token, str) or not 32 <= len(token) <= 512:
        raise ValueError("The bridge config has no usable token")
    return config


def request_id(command_id: str, suffix: str) -> str:
    """A stable bridge request id (≤128 chars) for one step of one cast."""
    return f"cast-{uuid.uuid5(uuid.NAMESPACE_URL, command_id)}-{suffix}"[:128]


class BridgeLink:
    def __init__(
        self,
        config_path: Path | None = None,
        *,
        url: str | None = None,
        token: str | None = None,
        control: Callable[[str], Any] | None = None,
        timeout: float = 30.0,
    ):
        self.config_path = config_path or default_config_path()
        self._url = url
        self._token = token
        self._control = control  # async (json request) -> json reply; None: discover on the bus
        self.timeout = timeout
        self.snapshot: dict[str, Any] | None = None
        self.listeners: list[Callable[[dict[str, Any]], None]] = []
        self.last_error: str | None = None
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._lock = asyncio.Lock()
        self._bus = None
        self._snapshot_event = asyncio.Event()

    # -- configuration --------------------------------------------------------------------------
    def _endpoint(self) -> tuple[str, str]:
        if self._url and self._token:
            return self._url, self._token
        config = load_bridge_config(self.config_path)
        host = config.get("host", "127.0.0.1")
        host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
        port = config.get("port", 8765)
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("The bridge config has an invalid port")
        host = f"[{host}]" if ":" in host else host
        return f"http://{host}:{port}/ws", config["token"]

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._ws.closed

    # -- WebSocket ------------------------------------------------------------------------------
    async def connect(self) -> None:
        async with self._lock:
            if self.connected:
                return
            try:
                url, token = self._endpoint()
            except (OSError, ValueError, PermissionError) as exc:
                self.last_error = "The Bigscreen Bridge is not set up for this user"
                raise BridgeError("player_unreachable", self.last_error) from exc
            await self._drop()
            self._session = aiohttp.ClientSession(
                headers={"Authorization": "Bearer " + token}, trust_env=False
            )
            try:
                async with asyncio.timeout(8):
                    self._ws = await self._session.ws_connect(url, heartbeat=20, max_msg_size=4 * 1024 * 1024)
                    first = await self._ws.receive_json()
            except aiohttp.WSServerHandshakeError as exc:
                await self._drop()
                self.last_error = (
                    "The Bigscreen Bridge refused the token" if exc.status == 401 else "Bridge error"
                )
                raise BridgeError("player_unreachable", self.last_error) from exc
            except (aiohttp.ClientError, OSError, TimeoutError, ValueError, TypeError) as exc:
                await self._drop()
                self.last_error = "The Bigscreen Bridge is not running"
                raise BridgeError("player_unreachable", self.last_error) from exc
            self.last_error = None
            self._state(first)
            self._reader = asyncio.create_task(self._read(self._ws))

    def _state(self, frame: Any) -> None:
        if isinstance(frame, dict) and frame.get("type") == "state":
            self.snapshot = frame
            self._snapshot_event.set()
            for listener in list(self.listeners):
                listener(frame)

    async def _read(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        try:
            async for message in ws:
                if message.type != aiohttp.WSMsgType.TEXT:
                    break
                try:
                    frame = json.loads(message.data)
                except ValueError:
                    continue
                if not isinstance(frame, dict):
                    continue
                if frame.get("type") == "result":
                    future = self._pending.get(str(frame.get("id")))
                    if future is not None and not future.done():
                        future.set_result(frame)
                else:
                    self._state(frame)
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(BridgeError("timeout", "The bridge connection dropped", sent=True))

    async def ws_request(
        self, command: str, *, rid: str | None = None, timeout: float | None = None, **arguments: Any
    ) -> Any:
        await self.connect()
        rid = rid or str(uuid.uuid4())
        future = asyncio.get_running_loop().create_future()
        self._pending[rid] = future
        try:
            try:
                await self._ws.send_json({"id": rid, "command": command, **arguments})
            except (ConnectionError, RuntimeError, aiohttp.ClientError) as exc:
                raise BridgeError("player_unreachable", "The bridge connection dropped") from exc
            try:
                async with asyncio.timeout(timeout or self.timeout):
                    frame = await future
            except TimeoutError as exc:
                raise BridgeError("timeout", "The bridge did not answer in time", sent=True) from exc
        finally:
            self._pending.pop(rid, None)
        if frame.get("ok") is True:
            return frame.get("result")
        error = frame.get("error") or {}
        code = str(error.get("code") or "internal")
        raise BridgeError(code, str(error.get("message") or "Bridge error"), sent=code not in NOT_SENT)

    # -- local Control interface ----------------------------------------------------------------
    async def _control_call(self, payload: str) -> str | None:
        if self._control is not None:
            return await self._control(payload)
        from dbus_next import Message, MessageType
        from dbus_next.aio import MessageBus

        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            return None
        try:
            if self._bus is None or not self._bus.connected:
                self._bus = await MessageBus().connect()
            reply = await asyncio.wait_for(
                self._bus.call(
                    Message(
                        destination=CONTROL_NAME,
                        path=CONTROL_PATH,
                        interface=CONTROL_IFACE,
                        member="Execute",
                        signature="s",
                        body=[payload],
                    )
                ),
                self.timeout,
            )
        except Exception:  # no bus, no such name, a timeout: use the WebSocket
            return None
        if reply.message_type != MessageType.METHOD_RETURN:
            return None
        return reply.body[0]

    async def control(self, command: str, *, rid: str | None = None, **arguments: Any) -> Any:
        """Transport commands: the local Control interface when it is there, else the WebSocket."""
        rid = rid or str(uuid.uuid4())
        if command in CONTROL_COMMANDS:
            raw = await self._control_call(json.dumps({"id": rid, "command": command, **arguments}))
            if raw is not None:
                try:
                    reply = json.loads(raw)
                except ValueError as exc:
                    raise BridgeError("internal", "Unreadable bridge reply", sent=True) from exc
                if reply.get("ok") is True:
                    return reply.get("result")
                error = reply.get("error") or {}
                code = str(error.get("code") or "internal")
                raise BridgeError(
                    code, str(error.get("message") or "Bridge error"), sent=code not in NOT_SENT
                )
        return await self.ws_request(command, rid=rid, **arguments)

    # -- state ------------------------------------------------------------------------------------
    def app(self, app_id: str) -> dict[str, Any] | None:
        for entry in (self.snapshot or {}).get("apps", []):
            if isinstance(entry, dict) and entry.get("id") == app_id:
                return entry
        return None

    async def fresh_app(self, app_id: str) -> dict[str, Any] | None:
        """Connect if needed and return the app's current snapshot entry."""
        try:
            await self.connect()
        except BridgeError:
            return None
        return self.app(app_id)

    def subscribe(self, listener: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener) if listener in self.listeners else None

    async def _drop(self) -> None:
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
        await self._drop()
        if self._bus is not None:
            with contextlib.suppress(Exception):
                self._bus.disconnect()
            self._bus = None
