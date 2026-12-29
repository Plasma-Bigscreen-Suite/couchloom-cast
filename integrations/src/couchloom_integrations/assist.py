"""The TV's assistant (Couchloom Assist) for the receiver's paired phones: the ``Assistant`` port.

- What it takes now: ``get_state`` on ``org.bigscreen.Assist`` has ``remote_input``. Read again when the
  name changes hands and on ``StateChanged()``. An Assist without ``remote_input`` is ``outdated``.
- A turn: ``org.bigscreen.Assist.Input.Open(request, stream)`` hands over one end of a socket pair. Assist
  answers only the owner of ``org.bigscreen.Cast``, so the call goes over the plugin's one connection.

On the stream both sides send frames: a type byte, two bytes of length (big-endian), the payload. Type 1 is
audio (to Assist), type 2 a JSON object. We send ``end`` and ``cancel``; Assist sends the progress and one
last object, then closes. When we close before ``end``, Assist cancels the turn; after it, the turn runs on.

Nothing that is said, typed or answered is logged, and nothing is kept.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import socket
import unicodedata
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any

from couchloom_protocol.constants import ASSIST_DESTINATIONS, ASSIST_LIMITS
from couchloom_protocol.ports import AssistRefused, AssistRequest, AssistState
from dbus_next import Message, MessageType
from dbus_next.constants import MessageFlag

from .bus import SessionBus, call, ok

log = logging.getLogger(__name__)

ASSIST = "org.bigscreen.Assist"
ASSIST_PATH = "/org/bigscreen/Assist"
INPUT = "org.bigscreen.Assist.Input"
DBUS = "org.freedesktop.DBus"
DBUS_PATH = "/org/freedesktop/DBus"
OPEN_TIMEOUT_S = 5.0  # it may have to end Home Assistant's wake word run first

AUDIO_FRAME, JSON_FRAME = 1, 2
HEADER = 3
MAX_JSON = 32768
MAX_LABEL = 40
SEND_BUFFER = 32768  # of the socket: what waits is ours to count, not the kernel's
MODES = {"tap": "listen", "hold": "hold"}  # the phone's word -> Assist's

# Assist's error code for a refused Open -> the reason a phone gets.
REFUSALS = {
    "busy": "busy",
    "locked": "locked",
    "unavailable": "disconnected",
    "not_ready": "disconnected",  # it is starting: a second try works
    "unsupported": "destination",
}
NO_SERVICE = ("org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.NameHasNoOwner")
NO_METHOD = tuple(f"org.freedesktop.DBus.Error.Unknown{what}" for what in ("Method", "Interface", "Object"))


def frame(kind: int, payload: bytes) -> bytes:
    return bytes((kind,)) + len(payload).to_bytes(2, "big") + payload


END = frame(JSON_FRAME, b'{"type": "end"}')
CANCEL = frame(JSON_FRAME, b'{"type": "cancel"}')


class FrameError(ValueError):
    """Not a frame of this protocol: nothing after it can be read."""


class Frames:
    """Bytes in, frames out (audio as bytes, JSON as a dict), however the bytes were cut."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[bytes | dict[str, Any]]:
        self._buffer += data
        out: list[bytes | dict[str, Any]] = []
        while len(self._buffer) >= HEADER:
            kind, length = self._buffer[0], int.from_bytes(self._buffer[1:HEADER], "big")
            if kind not in (AUDIO_FRAME, JSON_FRAME):
                raise FrameError("unknown type")
            if length > (ASSIST_LIMITS["frame_max"] if kind == AUDIO_FRAME else MAX_JSON):
                raise FrameError("too long")
            if len(self._buffer) < HEADER + length:
                break
            payload = bytes(self._buffer[HEADER : HEADER + length])
            del self._buffer[: HEADER + length]
            out.append(payload if kind == AUDIO_FRAME else self._object(payload))
        return out

    @staticmethod
    def _object(payload: bytes) -> dict[str, Any]:
        try:
            value = json.loads(payload)
        except (ValueError, RecursionError):
            raise FrameError("not JSON") from None
        if not isinstance(value, dict):
            raise FrameError("not an object")
        return value


def label(name: str) -> str:
    """A device's name as Assist takes it: 1 to 40 characters on one line."""
    line = "".join(" " if unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") else c for c in name)
    return line.strip()[:MAX_LABEL].strip() or "Phone"


def _seconds(value: Any, default: float) -> float:
    good = isinstance(value, int | float) and not isinstance(value, bool)
    return float(value) if good and math.isfinite(value) and 0 < value <= 3600 else default


def read_state(result: Mapping[str, Any], instance: str) -> AssistState:
    """``get_state``'s result as the receiver sees it."""
    remote = result.get("remote_input")
    if not isinstance(remote, dict) or remote.get("protocol") != 1:
        return AssistState("outdated", instance=instance)
    audio, text = remote.get("audio") is True, remote.get("text") is True
    reason = None
    if not audio and not text:
        home = result.get("home_assistant")
        home = home if isinstance(home, dict) else {}
        reason = "locked"  # what is left when Home Assistant is there
        if not home.get("configured"):
            reason = "not_configured"
        elif not home.get("connected"):
            reason = "disconnected"
    offered = remote.get("destinations")
    offered = offered if isinstance(offered, list) else []
    known = AssistState()
    return AssistState(
        reason=reason,
        audio=audio,
        text=text,
        destinations=tuple(d for d in ASSIST_DESTINATIONS if d in offered),
        busy=remote.get("busy") is True,
        live_transcription=remote.get("live_transcription") is True,
        listen_seconds=_seconds(remote.get("listen_timeout"), known.listen_seconds),
        hold_seconds=_seconds(remote.get("max_hold"), known.hold_seconds),
        reply_seconds=_seconds(remote.get("reply_window"), known.reply_seconds),
        conversation_seconds=_seconds(remote.get("conversation_window"), known.conversation_seconds),
        instance=instance,
    )


class Turn:
    """Our end of a turn's stream (``AssistTurn``)."""

    buffer_full_s: float = ASSIST_LIMITS["buffer_full"]

    def __init__(self, sock: socket.socket) -> None:
        sock.setblocking(False)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER)
        self._sock = sock
        self._out: deque[bytes] = deque()  # whole frames that the kernel has not taken yet
        self.waiting = 0  # their bytes
        self._sending = False
        self._space = asyncio.Event()
        self._writer: asyncio.Task[None] | None = None
        self._frames = Frames()
        self._events: deque[dict[str, Any]] = deque()
        self._gone = False

    def _write(self, data: bytes) -> None:
        if self._gone:
            return  # ``receive`` tells
        self._out.append(data)
        self.waiting += len(data)
        if self._writer is None or self._writer.done():
            self._writer = asyncio.ensure_future(self._drain())

    async def _drain(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while self._out:
                frames = [self._out.popleft()]
                while self._out and sum(map(len, frames)) < SEND_BUFFER:
                    frames.append(self._out.popleft())
                chunk = b"".join(frames)
                self._sending = True
                await loop.sock_sendall(self._sock, chunk)
                self._sending = False
                self.waiting -= len(chunk)
                self._space.set()
        except OSError:  # Assist closed its end; what it said before that can still be read
            self._drop()

    def _drop(self) -> None:
        self._gone = True
        self._out.clear()
        self.waiting = 0
        self._space.set()

    async def audio(self, data: bytes) -> bool:
        try:
            async with asyncio.timeout(self.buffer_full_s):
                while self.waiting + HEADER + len(data) > ASSIST_LIMITS["buffer"]:
                    self._space.clear()
                    await self._space.wait()
        except TimeoutError:
            return False
        self._write(frame(AUDIO_FRAME, data))
        return True

    def end(self) -> None:
        self._write(END)

    async def receive(self) -> Mapping[str, Any] | None:
        loop = asyncio.get_running_loop()
        while not self._events:
            try:
                data = await loop.sock_recv(self._sock, 65536)
            except OSError:
                data = b""
            if not data:
                return None
            try:
                self._events.extend(e for e in self._frames.feed(data) if isinstance(e, dict))
            except FrameError as error:
                log.warning("The assistant sent something unreadable: %s", error)
                self.cancel()
                return None
        return self._events.popleft()

    def cancel(self) -> None:
        self._drop()
        with contextlib.suppress(OSError):
            # In the middle of a frame the end of the stream says the same: ``end`` was not read yet.
            if not self._sending:
                self._sock.send(CANCEL)
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)

    async def close(self) -> None:
        self._gone = True
        if self._writer is not None:
            self._writer.cancel()
            await asyncio.gather(self._writer, return_exceptions=True)
        self._sock.close()


class Assistant:
    """The receiver's ``Assistant`` port."""

    open_timeout_s = OPEN_TIMEOUT_S

    def __init__(self, bus: SessionBus, ensure_owner=None) -> None:
        """``ensure_owner``: as for ``focus.SurfaceCoordinator``."""
        self.bus = bus
        self.ensure_owner = ensure_owner
        self._state = AssistState()
        self._listeners: list[Callable[[AssistState], None]] = []
        self._reading = asyncio.Lock()
        self._again = False
        self._follower: asyncio.Task[None] | None = None
        bus.on_connect(self._follow)

    # -- what it takes now --------------------------------------------------------------------------

    def state(self) -> AssistState:
        return self._state

    def subscribe(self, listener: Callable[[AssistState], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    async def _follow(self, bus) -> None:
        bus.add_message_handler(self._on_message)
        rules = (
            f"type='signal',sender='{DBUS}',interface='{DBUS}',member='NameOwnerChanged',arg0='{ASSIST}'",
            f"type='signal',sender='{ASSIST}',interface='{ASSIST}',member='StateChanged',path='{ASSIST_PATH}'",
        )
        for rule in rules:
            await call(bus, DBUS, DBUS_PATH, DBUS, "AddMatch", "s", [rule])

    def _on_message(self, message: Message) -> None:
        if message.message_type != MessageType.SIGNAL:
            return
        owner = message.sender == DBUS and message.member == "NameOwnerChanged" and message.body[0] == ASSIST
        changed = message.interface == ASSIST and message.member == "StateChanged"
        if owner or changed:
            self._again = True
            if self._follower is None or self._follower.done():
                self._follower = asyncio.ensure_future(self._read_again())

    async def _read_again(self) -> None:
        while self._again:
            self._again = False
            await self.refresh()

    async def refresh(self) -> None:
        async with self._reading:
            state = await self._read()
            if state == self._state:
                return
            self._state = state
        for listener in list(self._listeners):
            listener(state)

    async def _read(self) -> AssistState:
        bus = await self.bus.get()
        if bus is None:
            return AssistState()
        owner = await call(bus, DBUS, DBUS_PATH, DBUS, "GetNameOwner", "s", [ASSIST])
        if not ok(owner):
            return AssistState()
        instance = owner.body[0]  # type: ignore[union-attr]
        request = json.dumps({"id": str(uuid.uuid4()), "command": "get_state"})
        reply = await call(bus, ASSIST, ASSIST_PATH, ASSIST, "Execute", "s", [request])
        if reply is None:  # it hangs: what it said before holds, if it is still the same process
            same = self._state.instance == instance
            return self._state if same else AssistState("disconnected", instance=instance)
        answer = _object(reply)
        result = answer.get("result") if answer.get("ok") is True else None
        return read_state(result if isinstance(result, dict) else {}, instance)

    # -- a turn -------------------------------------------------------------------------------------

    async def open(self, request: AssistRequest) -> Turn | AssistRefused:
        if self.ensure_owner is None or not await self.ensure_owner():
            log.warning("No request can go to the assistant: %s is not ours", "org.bigscreen.Cast")
            return AssistRefused("internal")
        bus = await self.bus.get()
        if bus is None:
            return AssistRefused("not_installed")
        body: dict[str, Any] = {
            "id": uuid.uuid4().hex,
            "input": "text" if request.source == "text" else "audio",
            "destination": request.destination,
            "conversation_id": request.conversation_id,
            "label": label(request.label),
        }
        if request.source == "text":
            body["text"] = request.text
        else:
            body["mode"] = MODES[request.mode or "tap"]
        ours, theirs = socket.socketpair()
        turn = Turn(ours)
        try:
            refused = await self._hand_over(bus, json.dumps(body, ensure_ascii=False), theirs)
        except TimeoutError:
            log.warning("The assistant did not answer in time")
            refused = AssistRefused("assist_gone", action_may_have_run=request.source == "text")
        except BaseException:
            turn.cancel()
            await turn.close()
            raise
        if refused is None:
            return turn
        turn.cancel()
        await turn.close()
        return refused

    async def _hand_over(self, bus, body: str, theirs: socket.socket) -> AssistRefused | None:
        """Send ``Open`` with ``theirs`` and wait for the answer: None when the turn runs.

        ``theirs`` stays open until the answer has come: closed while it is on its way, a passed socket can
        arrive broken (seen on macOS). It also stays open until it is written, when nobody waits any more:
        dbus-next writes a message later and keeps only the descriptor's number, which could be another
        file's by then."""
        answered: asyncio.Future[Message] = asyncio.get_running_loop().create_future()
        message = Message(
            destination=ASSIST,
            path=ASSIST_PATH,
            interface=INPUT,
            member="Open",
            signature="sh",
            body=[body, 0],
            flags=MessageFlag.NO_AUTOSTART,
            unix_fds=[theirs.fileno()],
            serial=bus.next_serial(),
        )

        def on_reply(reply: Message) -> bool:
            if reply.reply_serial != message.serial or reply.message_type not in (
                MessageType.METHOD_RETURN,
                MessageType.ERROR,
            ):
                return False
            if not answered.done():
                answered.set_result(reply)
            return True

        bus.add_message_handler(on_reply)
        written = bus.send(message)
        try:
            async with asyncio.timeout(self.open_timeout_s):
                reply = await answered
        finally:
            bus.remove_message_handler(on_reply)
            written.add_done_callback(lambda done: (theirs.close(), done.cancelled() or done.exception()))
        return self._refusal(reply)

    def _refusal(self, reply: Message) -> AssistRefused | None:
        if reply.message_type == MessageType.ERROR:
            if reply.error_name in NO_SERVICE:
                return AssistRefused("not_installed")
            log.warning("The assistant could not be asked: %s", reply.error_name)
            return AssistRefused("outdated" if reply.error_name in NO_METHOD else "assist_gone")
        answer = _object(reply)
        if answer.get("ok") is True:
            return None
        error = answer.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        log.info("The assistant refused a request: %s", code if code in SUITE_CODES else "?")
        if code == "unavailable" and self._state.reason in ("not_configured", "disconnected"):
            return AssistRefused(self._state.reason)
        return AssistRefused(REFUSALS.get(code, "internal") if isinstance(code, str) else "internal")


SUITE_CODES = (*REFUSALS, "invalid_request", "untrusted", "not_found", "timeout", "internal")


def _object(reply: Message) -> dict[str, Any]:
    try:
        value = json.loads(reply.body[0])
    except (ValueError, IndexError, TypeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}
