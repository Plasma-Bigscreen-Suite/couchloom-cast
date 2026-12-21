"""Home Assistant, through Bigscreen Bridge: Couchloom Cast as a fourth bridge component.

Transport, decided from what the bridge already has: the bridge watches components on the session
bus with the adapter contract (contracts section 1: ``Execute(s) -> s``, ``StateChanged()``,
properties ``Protocol``, ``Version``, ``State``), puts each one's ``get_state`` in its snapshot
under ``components`` and forwards validated ``<component>_<command>`` requests from its paired
Home Assistant client. Couchloom Cast owns ``org.bigscreen.Cast`` at ``/org/bigscreen/Cast`` and
speaks that contract, so Home Assistant sees it over the bridge's existing authenticated WebSocket:
no second broker, no second pairing, no Home Assistant token on the television. The bridge and
integration patches in ``integrations/patches`` add ``cast`` to their component lists.

``get_state`` is the redacted view of ``redact.ha_view``. Commands (``capabilities`` lists the
ones the owner allows now): ``send {url, action?: "play_now"|"ask", start_time?}``,
``enqueue {url}``, ``stop {}``, ``control {action}``. The receiver applies its own rules on top.

No feedback loop: publishing never sends a command, ``StateChanged`` is emitted only when the
redacted view really changes (never for playback progress), and Home Assistant gets no media
player here: what plays is already the bridge's application player (VacuumTube, Stremio TV ...).
"""

import asyncio
import json
import logging
import re
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from couchloom_protocol.ports import ServiceStatus
from dbus_next.constants import NameFlag, PropertyAccess, RequestNameReply
from dbus_next.service import ServiceInterface, dbus_property, method, signal

from . import __version__, redact
from . import settings as settings_store
from .bus import SessionBus, call, ok
from .receiver_client import ReceiverError, UiSocketReceiver

log = logging.getLogger(__name__)

NAME = "org.bigscreen.Cast"
PATH = "/org/bigscreen/Cast"
INTERFACE = "org.bigscreen.Cast"
BRIDGE = "org.bigscreen.Bridge"
BRIDGE_PATH = "/org/bigscreen/Bridge"
BRIDGE_STATUS = "org.bigscreen.Bridge.Status"
REQUEST_LIMIT = 16384
REMEMBERED = 128
ID = re.compile(r"[\s\S]{1,128}")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
COMMAND_NAMESPACE = uuid.UUID("5f0b9a8e-6c1d-4d43-9f0e-2c6f1c0a7a11")
MAX_START = 172800.0  # two days, in seconds
CODES = (
    "invalid_request", "unsupported", "not_ready", "not_found", "busy",
    "unavailable", "locked", "untrusted", "timeout", "internal",
)  # fmt: skip
RECEIVER_CODES = {  # the receiver's codes (CONTRACT section 3) in the components' closed list
    "invalid_request": "invalid_request",
    "unauthorized": "unsupported",
    "forbidden": "unsupported",
    "not_found": "not_found",
    "conflict": "busy",
    "stale_revision": "busy",
    "rate_limited": "busy",
    "expired": "not_found",
    "unavailable": "unavailable",
    "unsupported": "unsupported",
    "too_large": "invalid_request",
    "timeout": "timeout",
}


class Refused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code if code in CODES else "internal"
        self.message = message


def check_url(value: Any) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 2048 or CONTROL_CHARS.search(value):
        raise Refused("invalid_request", "url must be an http or https address of at most 2048 characters")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        raise Refused("invalid_request", "url must be an http or https address with a host and no user name")
    return value


def _fields(request: Mapping[str, Any], allowed: set[str]) -> None:
    unknown = set(request) - allowed - {"id", "command"}
    if unknown:
        raise Refused("invalid_request", "Unknown argument")


class CastInterface(ServiceInterface):
    """The adapter contract on ``org.bigscreen.Cast``. ``core`` answers the requests."""

    def __init__(self, core: "CastCore") -> None:
        super().__init__(INTERFACE)
        self.core = core

    @method()
    async def Execute(self, request: "s") -> "s":
        return json.dumps(await self.core.execute(request))

    @signal()
    def StateChanged(self):
        return None

    @dbus_property(access=PropertyAccess.READ)
    def Protocol(self) -> "u":
        return 1

    @dbus_property(access=PropertyAccess.READ)
    def Version(self) -> "s":
        return __version__

    @dbus_property(access=PropertyAccess.READ)
    def State(self) -> "s":
        return self.core.view["state"]


class CastCore:
    """The component's logic, without the bus: request handling, permissions and the view."""

    def __init__(self, settings: settings_store.HomeAssistantSettings, receiver: UiSocketReceiver) -> None:
        self.settings = settings
        self.receiver = receiver
        self.snapshot: Mapping[str, Any] = {}
        self.view = redact.ha_view({}, settings, __version__)
        self._replies: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._running: dict[str, asyncio.Future] = {}

    def update(self, snapshot: Mapping[str, Any] | None = None) -> bool:
        """Recompute the view; True when it changed (and ``StateChanged`` is due)."""
        if snapshot is not None:
            self.snapshot = snapshot
        view = redact.ha_view(self.snapshot, self.settings, __version__)
        changed = view != self.view
        self.view = view
        return changed

    async def execute(self, text: str) -> dict[str, Any]:
        try:
            if len(text.encode("utf-8")) > REQUEST_LIMIT:
                raise Refused("invalid_request", "The request is larger than 16 KiB")
            request = json.loads(text)
        except Refused as refused:
            return self._error("", refused)
        except ValueError:
            return self._error("", Refused("invalid_request", "The request is not JSON"))
        request_id = request.get("id") if isinstance(request, dict) else None
        if (
            not isinstance(request_id, str)
            or not ID.fullmatch(request_id)
            or CONTROL_CHARS.search(request_id)
        ):
            return self._error(
                "", Refused("invalid_request", "The request needs an id of 1 to 128 characters")
            )
        if request_id in self._replies:
            return self._replies[request_id]
        if request_id in self._running:  # the same id again while the first is still running
            return await asyncio.shield(self._running[request_id])
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._running[request_id] = future
        try:
            reply = {"id": request_id, "ok": True, "result": await self._dispatch(request)}
        except Refused as refused:
            reply = self._error(request_id, refused)
        except Exception:
            log.exception("A Home Assistant request failed")
            reply = self._error(
                request_id, Refused("internal", "Couchloom Cast failed to handle the request")
            )
        finally:
            self._running.pop(request_id, None)
        future.set_result(reply)
        if request.get("command") != "get_state":
            self._replies[request_id] = reply
            while len(self._replies) > REMEMBERED:
                self._replies.popitem(last=False)
        return reply

    @staticmethod
    def _error(request_id: str, refused: Refused) -> dict[str, Any]:
        return {"id": request_id, "ok": False, "error": {"code": refused.code, "message": refused.message}}

    async def _dispatch(self, request: dict[str, Any]) -> dict[str, Any]:
        command = request.get("command")
        if command == "get_state":
            _fields(request, set())
            return dict(self.view)
        if not isinstance(command, str) or command not in ("send", "enqueue", "stop", "control"):
            raise Refused("unsupported", "Unknown command")
        if command not in self.view["capabilities"]:
            raise Refused("unsupported", "The owner has not allowed this for Home Assistant")
        if command == "send":
            _fields(request, {"url", "action", "start_time"})
            return await self._submit(request, self._interrupt_action(request.get("action", "ask")))
        if command == "enqueue":
            _fields(request, {"url"})
            return await self._submit(request, "queue")
        if command == "stop":
            _fields(request, set())
            return await self._control("stop")
        _fields(request, {"action"})
        action = request.get("action")
        if action not in redact.CONTROLS:
            raise Refused("invalid_request", "action must be play, pause, next or previous")
        return await self._control(action)

    def _interrupt_action(self, asked: Any) -> str:
        if asked not in ("play_now", "ask"):
            raise Refused("invalid_request", "action must be play_now or ask")
        rule = self.settings.interrupt
        if rule == "queue_only":
            return "queue"
        if rule == "ask" or asked == "ask":
            return "ask"
        return "play_now"

    async def _submit(self, request: dict[str, Any], action: str) -> dict[str, Any]:
        url = check_url(request.get("url"))
        start = request.get("start_time")
        if start is not None and (
            isinstance(start, bool) or not isinstance(start, int | float) or not 0 <= start <= MAX_START
        ):
            raise Refused("invalid_request", "start_time must be a number of seconds")
        # The bridge remembers request ids per connection; the receiver deduplicates command ids
        # for good. A retried request (same id) gives the same command id, so it never casts twice.
        command_id = str(uuid.uuid5(COMMAND_NAMESPACE, f"home_assistant:{request['id']}"))
        try:
            result = await self.receiver.submit(
                command_id=command_id, url=url, action=action, start_time=float(start) if start else None
            )
        except ReceiverError as error:
            raise Refused(RECEIVER_CODES.get(error.code, "unavailable"), error.message) from error
        return {"command_id": command_id, "status": result.get("status"), "action": action}

    async def _control(self, action: str) -> dict[str, Any]:
        # The view lists no control for a private session or when nothing plays.
        if action not in self.view.get("controls", ()):
            raise Refused("unsupported", "This control is not available for what plays now")
        try:
            await self.receiver.control(action)
        except ReceiverError as error:
            raise Refused(RECEIVER_CODES.get(error.code, "unavailable"), error.message) from error
        return {}


class CastService:
    """Owns ``org.bigscreen.Cast`` on the session bus while the receiver runs.

    The name is also what Bigscreen Bridge checks for the ``cast`` owner of an interruption
    (``focus.py``): when the receiver stops, the bridge ends its interruptions by itself.
    """

    def __init__(self, bus: SessionBus, core: CastCore) -> None:
        self.bus = bus
        self.core = core
        self.interface = CastInterface(core)
        self.owned = False
        bus.on_connect(self._export)

    async def _export(self, bus) -> None:
        bus.export(PATH, self.interface)
        reply = await bus.request_name(NAME, NameFlag.DO_NOT_QUEUE)
        self.owned = reply in (RequestNameReply.PRIMARY_OWNER, RequestNameReply.ALREADY_OWNER)
        if not self.owned:
            log.warning("%s is taken: is another Couchloom Cast receiver running?", NAME)

    async def ensure(self) -> bool:
        return await self.bus.get() is not None and self.owned

    def changed(self) -> None:
        if not self.owned:
            return
        self.interface.StateChanged()
        self.interface.emit_properties_changed({"State": self.core.view["state"]})


class HomeAssistantPublisher:
    """``StatePublisher``: keeps the component's view current. Never sends a command."""

    def __init__(self, service: CastService) -> None:
        self.service = service

    async def publish(self, snapshot: Mapping[str, Any]) -> None:
        changed = self.service.core.update(snapshot)
        if not await self.service.ensure():
            return
        if changed:
            self.service.changed()


class HomeAssistantConnection:
    """``Connection`` ``home_assistant`` for T13: what is shared, and whether it reaches Home Assistant."""

    id = "home_assistant"

    def __init__(self, service: CastService, config_dir: Path) -> None:
        self.service = service
        self.config_dir = config_dir

    @property
    def settings(self) -> settings_store.HomeAssistantSettings:
        return self.service.core.settings

    def _apply(self, settings: settings_store.HomeAssistantSettings) -> None:
        settings_store.save(self.config_dir, settings)
        self.service.core.settings = settings
        if self.service.core.update():
            self.service.changed()

    async def status(self) -> ServiceStatus:
        name = "Home Assistant"
        if not self.settings.enabled:
            return ServiceStatus(self.id, name, "off", "Not shared with Home Assistant")
        bus = await self.service.bus.get()
        if bus is None:
            return ServiceStatus(self.id, name, "error", "No session bus")
        reply = await call(bus, BRIDGE, BRIDGE_PATH, BRIDGE_STATUS, "Status")
        if not ok(reply):
            return ServiceStatus(self.id, name, "error", "Bigscreen Bridge is not running")
        try:
            status = json.loads(reply.body[0])  # type: ignore[union-attr]
        except (ValueError, IndexError):
            return ServiceStatus(self.id, name, "error", "Bigscreen Bridge sent an unreadable status")
        snapshot = status.get("snapshot") or {}
        if "cast" not in (snapshot.get("components") or {}):
            return ServiceStatus(
                self.id, name, "unsupported", "Bigscreen Bridge does not forward Couchloom Cast yet"
            )
        clients = ((status.get("diagnostics") or {}).get("websocket") or {}).get("clients")
        if not clients:
            return ServiceStatus(
                self.id, name, "error", "Home Assistant is not connected to Bigscreen Bridge"
            )
        return ServiceStatus(self.id, name, "connected", None)

    async def test(self) -> ServiceStatus:
        await self.service.ensure()
        return await self.status()

    async def configure(self, values: Mapping[str, str]) -> ServiceStatus:
        try:
            settings = settings_store.merge(self.settings, dict(values))
        except ValueError as error:
            return ServiceStatus(self.id, "Home Assistant", "error", str(error))
        self._apply(settings)
        return await self.status()

    async def disconnect(self) -> ServiceStatus:
        self._apply(settings_store.HomeAssistantSettings())
        return await self.status()

    def describe(self) -> Mapping[str, Any]:
        s = self.settings
        return {
            "id": self.id,
            "name": "Home Assistant",
            "how": "Through Bigscreen Bridge's Home Assistant connection; no password is stored here.",
            "fields": [
                {"key": "enabled", "type": "bool", "label": "Share with Home Assistant", "value": s.enabled},
                {
                    "key": "interrupt",
                    "type": "choice",
                    "label": "When Home Assistant sends something",
                    "choices": list(settings_store.INTERRUPT),
                    "value": s.interrupt,
                },
                {
                    "key": "allow_queue",
                    "type": "bool",
                    "label": "May add to the queue",
                    "value": s.allow_queue,
                },
                {"key": "allow_stop", "type": "bool", "label": "May stop playback", "value": s.allow_stop},
                {
                    "key": "allow_control",
                    "type": "bool",
                    "label": "May play, pause and skip",
                    "value": s.allow_control,
                },
                {"key": "share_titles", "type": "bool", "label": "Show titles", "value": s.share_titles},
            ],
            "secrets": [],
        }
