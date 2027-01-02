"""The local UI socket (CONTRACT §8): newline-delimited JSON for the TV app, integrations and tests.

The socket lives in a 0700 directory and is 0600; on Linux the peer's uid is checked too.
Every connection is the ``owner``. The receiver sends the owner snapshot, then every event;
the client sends ``{"id", "command", ...}`` and gets ``{"id", "ok", "result"|"error"}``.
A client that sends ``{"command": "hello", "client": "tv"}`` is the TV app: while one is
connected the receiver does not start another to raise a decision surface.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import struct
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from couchloom_protocol import schemas
from couchloom_protocol.schemas import SchemaError

from .core import Receiver, Subscriber
from .util import ApiError

LOG = logging.getLogger(__name__)
MAX_LINE = 262144

Command = Callable[[Subscriber, dict[str, Any]], Awaitable[Any]]


def _peer_uid(writer: asyncio.StreamWriter) -> int | None:
    sock = writer.get_extra_info("socket")
    if sock is None or not hasattr(socket, "SO_PEERCRED"):
        return None
    try:
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    except OSError:
        return None
    return struct.unpack("3i", raw)[1]


def _arg(data: dict[str, Any], key: str, kind: type | tuple[type, ...] = str) -> Any:
    value = data.get(key)
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):
        raise ApiError("invalid_request", f"{key} is required")
    return value


class UiServer:
    def __init__(self, receiver: Receiver, path: Path, test_hooks: dict[str, Command] | None = None):
        self.receiver = receiver
        self.path = path
        self.server: asyncio.AbstractServer | None = None
        self.commands = self._commands()
        if test_hooks:
            self.commands.update(test_hooks)

    async def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()
        old = os.umask(0o177)
        try:
            self.server = await asyncio.start_unix_server(self._client, path=str(self.path), limit=MAX_LINE)
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.server.wait_closed(), 2.0)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        uid = _peer_uid(writer)
        if uid is not None and uid != os.getuid():
            LOG.warning("Refused a local UI client of another user")
            writer.close()
            return
        sub, snapshot = self.receiver.subscribe(self.receiver.owner(), "ui")

        async def send(message: dict[str, Any]) -> None:
            writer.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
            await writer.drain()

        async def pump() -> None:
            await send(snapshot)
            while True:
                message = await sub.queue.get()
                if message is None:
                    return
                await send(message)

        sender = asyncio.ensure_future(pump())
        try:
            while not sub.closed:
                try:
                    line = await reader.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    sub.push(
                        {"id": None, "ok": False, "error": {"code": "too_large", "message": "Line too long"}}
                    )
                    break
                if not line:
                    break
                sub.push(await self.handle(sub, line))
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.receiver.unsubscribe(sub)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(sender, 2.0)
            sender.cancel()
            writer.close()

    async def handle(self, sub: Subscriber, line: bytes) -> dict[str, Any]:
        ident = None
        try:
            data = json.loads(line)
            if isinstance(data, dict):
                ident = data.get("id")
            schemas.validate("ui_command", data)
            command = self.commands.get(data["command"])
            if command is None:
                raise ApiError("not_found", "Unknown command")
            result = await command(sub, data)
            return {"id": ident, "ok": True, "result": result}
        except ApiError as error:
            return {"id": ident, **error.body()}
        except SchemaError as error:
            return {"id": ident, **ApiError("invalid_request", str(error)).body()}
        except (ValueError, UnicodeDecodeError):
            return {"id": ident, **ApiError("invalid_request", "Not valid JSON").body()}
        except TimeoutError:
            return {"id": ident, **ApiError("unavailable", "Something on the TV did not answer").body()}
        except Exception as error:
            LOG.error("UI command failed: %s", type(error).__name__, exc_info=error)
            return {"id": ident, **ApiError("internal", "Something went wrong").body()}

    # -- commands -----------------------------------------------------------------------------------

    def _commands(self) -> dict[str, Command]:
        r = self.receiver

        async def hello(sub: Subscriber, d: dict[str, Any]) -> Any:
            if d.get("client") == "tv":
                r.tv_app_here(sub)
            return {"tv_id": r.identity.tv_id, "session_id": r.session_id}

        async def window(sub: Subscriber, d: dict[str, Any]) -> Any:
            sub.front, sub.shown = _arg(d, "front", bool), _arg(d, "shown", bool)
            sub.asking = d.get("asking") is True
            r.background.tv_changed()
            return {"ok": True}

        async def state(sub: Subscriber, d: dict[str, Any]) -> Any:
            return r.snapshot(sub.principal)

        def body(d: dict[str, Any]) -> dict[str, Any]:
            return {k: v for k, v in d.items() if k not in ("id", "command")}

        async def control(sub: Subscriber, d: dict[str, Any]) -> Any:
            payload = body(d)
            if d["command"] != "control":
                payload["action"] = d["command"].split(".", 1)[1]
            return await r.control(sub.principal, payload)

        async def photos(sub: Subscriber, d: dict[str, Any]) -> Any:
            payload = body(d)
            if d["command"] != "photos.control":
                payload["action"] = d["command"].split(".", 1)[1]
            return await r.photos_control(sub.principal, payload)

        async def settings_set(sub: Subscriber, d: dict[str, Any]) -> Any:
            return await r.settings_set(_arg(d, "key"), d.get("value"), force=d.get("force") is True)

        async def rename(sub: Subscriber, d: dict[str, Any]) -> Any:
            return await r.settings_set("tv.name", d.get("name"))

        async def connections(sub: Subscriber, d: dict[str, Any]) -> Any:
            action = d["command"].split(".", 1)[1]
            given = d.get("source" if action == "import" else "values")
            return await r.connection_call(d.get("connection"), action, given, force=d.get("force") is True)

        async def connections_list(sub: Subscriber, d: dict[str, Any]) -> Any:
            return await r.connections_list()

        async def players_set_default(sub: Subscriber, d: dict[str, Any]) -> Any:
            return await r.players_set_default(
                sub.principal, {"type": d.get("type"), "player": d.get("player")}
            )

        async def players_list(sub: Subscriber, d: dict[str, Any]) -> Any:
            return await r.players_list(sub.principal, d.get("type"))

        def sync(fn: Callable[[Subscriber, dict[str, Any]], Any]) -> Command:
            async def run(sub: Subscriber, d: dict[str, Any]) -> Any:
                return fn(sub, d)

            return run

        p = lambda sub: sub.principal
        return {
            "hello": hello,
            "tv.window": window,
            "state": state,
            "pairing.offer": sync(lambda s, d: r.pairing_offer()),
            "pairing.cancel": sync(lambda s, d: r.pairing_cancel_offer()),
            "pairing.decide": sync(lambda s, d: r.pair_decide(_arg(d, "pairing_id"), _arg(d, "allow", bool))),
            "guest.open": sync(lambda s, d: r.guest_open()),
            "guest.extend": sync(lambda s, d: r.guest_extend()),
            "guest.end": sync(lambda s, d: r.guest_end()),
            "request.decide": sync(
                lambda s, d: r.decide_request(p(s), _arg(d, "request_id"), _arg(d, "decision"))
            ),
            "match.choose": sync(
                lambda s, d: r.match_choose(p(s), _arg(d, "command_id"), _arg(d, "candidate", int))
            ),
            "match.cancel": sync(lambda s, d: r.match_cancel(p(s), d.get("command_id"))),
            "resolve": lambda s, d: r.resolve(p(s), body(d)),
            "commands.submit": lambda s, d: r.submit(p(s), body(d)),
            "integration.submit": lambda s, d: r.integration_submit(body(d)),
            "history.replay": lambda s, d: r.history_replay(
                p(s), d.get("history_id"), d.get("action", "play_now")
            ),
            "art.get": lambda s, d: r.art_get(p(s), d.get("path", d.get("art"))),
            "commands.get": sync(lambda s, d: r.command_status(p(s), _arg(d, "command_id"))),
            "commands.show": sync(lambda s, d: r.command_show(p(s), _arg(d, "command_id"))),
            "commands.cancel": sync(lambda s, d: r.cancel_command(p(s), _arg(d, "command_id"))),
            "queue.list": sync(lambda s, d: r.queue_wire(p(s))),
            "queue.move": sync(lambda s, d: r.queue_move(p(s), body(d))),
            "queue.remove": sync(lambda s, d: r.queue_remove(p(s), _arg(d, "item_id"))),
            "queue.skip": lambda s, d: r.queue_skip(p(s)),
            "queue.retry": sync(lambda s, d: r.queue_retry(p(s), _arg(d, "item_id"))),
            "queue.clear": sync(lambda s, d: r.queue_clear(p(s))),
            "control": control,
            **{
                f"control.{a}": control
                for a in (
                    "play",
                    "pause",
                    "stop",
                    "seek",
                    "seek_by",
                    "next",
                    "previous",
                    "volume_set",
                    "volume_up",
                    "volume_down",
                    "mute",
                    "unmute",
                    "captions",
                    "shuffle",
                    "repeat",
                )
            },
            "photos.control": photos,
            **{f"photos.{a}": photos for a in ("next", "previous", "goto", "play", "pause", "options")},
            "mirror.stop": lambda s, d: r.mirror_stop(
                p(s),
                schemas.validate("mirror_stop", d).get("mirror_id"),
                restore_focus=d.get("restore_focus", True),
            ),
            "mirror.show": lambda s, d: r.mirror_show(p(s), _arg(d, "mirror_id"), _arg(d, "shown", bool)),
            "mirror.raise": lambda s, d: r.mirror_raise(p(s), _arg(d, "mirror_id"), d.get("covered")),
            "mirror.stats": lambda s, d: r.mirror_stats(p(s), d.get("mirror_id")),
            "airplay.close_pin": sync(lambda s, d: r.airplay.close_pin(_arg(d, "pin_id"))),
            "airplay.log": sync(lambda s, d: r.airplay.log()),
            "recovery.choose": sync(
                lambda s, d: r.recovery_choose(p(s), _arg(d, "recovery_id"), _arg(d, "choice"))
            ),
            "settings.get": sync(
                lambda s, d: r.settings.all() | {"players.default": r.settings.player_defaults()}
            ),
            "settings.set": settings_set,
            "tv.rename": rename,
            "devices.list": sync(lambda s, d: r.devices_list()),
            "devices.set_permission": sync(
                lambda s, d: r.set_permission(p(s), _arg(d, "device_id"), _arg(d, "key"), d.get("value"))
            ),
            "devices.revoke": sync(lambda s, d: r.revoke(_arg(d, "device_id"))),
            "connections.list": connections_list,
            "connections.test": connections,
            "connections.configure": connections,
            "connections.import": connections,
            "connections.disconnect": connections,
            "players.list": players_list,
            "players.set_default": players_set_default,
            "players.reset": sync(lambda s, d: r.players_reset()),
            "history.list": sync(lambda s, d: r.history_list(p(s))),
            "history.delete": sync(lambda s, d: r.history_delete(p(s), _arg(d, "history_id"))),
            "history.clear": sync(lambda s, d: r.history_clear(p(s))),
            "identity.renew": sync(lambda s, d: r.identity_renew()),
            "identity.rotate": sync(lambda s, d: r.identity_rotate()),
            "info": sync(lambda s, d: r.info()),
            "update.request": sync(
                lambda s, d: r.update_request(_arg(d, "force", bool) if "force" in d else False)
            ),
            "update.status": sync(lambda s, d: r.update_status()),
            "browser.status": sync(lambda s, d: r.browser.view()),
            # answers at once: this socket takes one command at a time, and the result is an event
            "browser.test": sync(lambda s, d: r.browser.start_test() and r.browser.view()),
            "browser.config": sync(lambda s, d: r.browser.config(d.get("proxy"))),
            "browser.off": lambda s, d: r.browser_off(),
        }
