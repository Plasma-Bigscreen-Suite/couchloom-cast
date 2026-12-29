"""A fake Couchloom Assist on a private bus: ``get_state`` with ``remote_input``, and turns over the socket
that ``org.bigscreen.Assist.Input.Open`` hands over.

It answers as the real one's shared fixtures say (``integrations/tests/fixtures/assist-input``; a test
replays every one of them against it) and records what it was asked, heard and how each turn ended.
"""

import asyncio
import contextlib
import json
import socket
from dataclasses import dataclass, field
from typing import Any

from dbus_next import Message
from dbus_next.aio import MessageBus
from dbus_next.constants import MessageType
from dbus_next.service import ServiceInterface, method, signal

from ..assist import ASSIST, ASSIST_PATH, INPUT, JSON_FRAME, FrameError, Frames, frame
from .fakes import CAST, _own, connect


@dataclass
class Script:
    """What the fake's Home Assistant hears and answers."""

    transcript: str = "turn off the hallway light"
    answer: str = "Turned off the light"
    conversation: str = "01JG0000000000000000000000"
    vad_bytes: int = 4480  # `listen`: the speech ends after this much audio
    action: bool = True
    follow_up: bool = False
    deltas: list[str] = field(default_factory=list)
    partial: str | None = None  # a transcript before the final one
    error: dict[str, Any] | None = None  # {code, reason, sent}: how the turn fails
    error_while_listening: bool = False


class _Assist(ServiceInterface):
    def __init__(self, fake: "FakeAssist") -> None:
        super().__init__(ASSIST)
        self.fake = fake

    @method()
    async def Execute(self, request: "s") -> "s":
        if self.fake.hangs:
            await asyncio.Event().wait()
        data = json.loads(request)
        if self.fake.state_reply is not None:
            return self.fake.state_reply
        assert data["command"] == "get_state"  # Couchloom Cast asks for nothing else here
        return json.dumps({"id": data["id"], "ok": True, "result": self.fake.state()})

    @signal()
    def StateChanged(self):
        return None


class _Input(ServiceInterface):
    def __init__(self, fake: "FakeAssist") -> None:
        super().__init__(INPUT)
        self.fake = fake

    @method()
    async def Open(self, request: "s", stream: "h") -> "s":
        return await self.fake.open(request, socket.socket(fileno=stream))


class _Turn:
    def __init__(self, fake: "FakeAssist", request: dict[str, Any], stream: socket.socket) -> None:
        self.fake, self.request, self.stream = fake, request, stream
        stream.setblocking(False)
        self.first = self.state = "listening" if request["input"] == "audio" else "processing"
        self.audio = bytearray()
        self.heard = asyncio.Event()  # the speech has ended
        self.caller_gone = False
        self.outcome: str | None = None
        self.tasks: list[asyncio.Task[None]] = []

    def start(self) -> None:
        if self.fake.reads:
            self.tasks.append(asyncio.ensure_future(self._read()))
        self.tasks.append(asyncio.ensure_future(self._answer()))

    async def _read(self) -> None:
        loop, frames = asyncio.get_running_loop(), Frames()
        while self.outcome is None:
            data = b""
            with contextlib.suppress(OSError):
                data = await loop.sock_recv(self.stream, 65536)
            if not data:
                self.caller_gone = True
                if self.state == "listening" and not self.heard.is_set():
                    self.finish("gone")
                return
            try:
                items = frames.feed(data)
            except FrameError:
                return self.cancel("caller")
            for item in items:
                if isinstance(item, bytes):
                    self._listen(item)
                elif item == {"type": "end"}:
                    self.heard.set()
                else:
                    assert item == {"type": "cancel"}
                    return self.cancel("caller")

    def _listen(self, audio: bytes) -> None:
        if self.heard.is_set():
            return
        self.audio += audio
        if self.request["mode"] == "listen" and len(self.audio) >= self.fake.script.vad_bytes:
            self.heard.set()

    def say(self, **event: Any) -> None:
        with contextlib.suppress(OSError):
            self.stream.send(frame(JSON_FRAME, json.dumps(event, ensure_ascii=False).encode()))

    async def _to(self, state: str) -> None:
        self.state = state
        self.say(type="state", state=state)
        if self.fake.stops_at == state:
            await self.fake.go.wait()

    async def _answer(self) -> None:
        script = self.fake.script
        if self.request["input"] == "audio":
            if script.partial is not None:
                self.say(type="transcript", text=script.partial, final=False)
            if script.error is not None and script.error_while_listening:
                return self._fail(script.error)
            await self.heard.wait()
            await self._to("processing")
            if script.error is not None and not script.error["sent"]:
                return self._fail(script.error)
            self.say(type="transcript", text=script.transcript, final=True)
        elif self.fake.stops_at == "processing":
            await self.fake.go.wait()
        if script.error is not None:
            return self._fail(script.error)
        if script.deltas or not script.action:
            await self._to("responding")
        said = ""
        for delta in script.deltas:
            said += delta
            self.say(type="response", text=said, final=False)
        if script.action:
            await self._to("executing")
        spoken = "tv" if self.request["destination"] == "tv" else "none"
        self.say(
            type="result",
            transcript=script.transcript,
            response=script.answer,
            action=script.action,
            follow_up=script.follow_up,
            conversation_id=script.conversation,
            spoken=spoken,
        )
        self.finish("result")

    def _fail(self, error: dict[str, Any]) -> None:
        self.say(type="error", message="Something went wrong.", **error)
        self.finish(f"error/{error['reason']}")

    def cancel(self, reason: str) -> None:
        if self.outcome is None:
            self.say(type="cancelled", reason=reason)
            self.finish(f"cancelled/{reason}")

    def finish(self, outcome: str) -> None:
        self.outcome = outcome
        self.fake.ended(self)
        for task in self.tasks:
            if task is not asyncio.current_task():
                task.cancel()
        asyncio.get_running_loop().call_soon(self.stream.close)  # after the cancelled reads let go of it


class FakeAssist:
    """``turns``: every accepted turn, with ``request``, ``audio`` and ``outcome``."""

    def __init__(self, script: Script | None = None, *, remote_input: bool = True) -> None:
        self.script = script or Script()
        self.remote_input = remote_input
        self.configured = self.connected = True
        self.started = True  # False: it owns its name and reaches Home Assistant, but takes no turn yet
        self.locked = False
        self.live = False
        self.hangs = False  # nothing is answered any more
        self.reads = True  # False: what is sent on the stream is not taken
        self.state_reply: str | None = None  # instead of a proper answer to get_state
        self.open_reply: str | None = None
        self.stops_at: str | None = None  # a state in which a turn waits for ``go``
        self.go = asyncio.Event()
        self.turns: list[_Turn] = []
        self.turn: _Turn | None = None
        self.bus: MessageBus | None = None
        self._caller: str | None = None
        self._interface = _Assist(self)

    async def start(self, address: str) -> "FakeAssist":
        self.bus = await connect(address, descriptors=True)
        self.bus.add_message_handler(self._remember_caller)
        self.bus.export(ASSIST_PATH, self._interface)
        if self.remote_input:
            self.bus.export(ASSIST_PATH, _Input(self))
        await _own(self.bus, ASSIST)
        return self

    def stop(self) -> None:
        """Assist goes away as when it crashes: no last word on the stream."""
        if self.turn is not None:
            self.turn.finish("stopped")
        if self.bus is not None:
            self.bus.disconnect()
            self.bus = None

    def changed(self, **values: Any) -> None:
        """Set attributes and announce the new state."""
        for name, value in values.items():
            setattr(self, name, value)
        if self.locked and self.turn is not None:
            self.turn.cancel("locked")
        if self.bus is not None:
            self._interface.StateChanged()

    def ended(self, turn: _Turn) -> None:
        self.turn = None
        self.changed()

    def cancel_at_the_tv(self) -> None:
        assert self.turn is not None
        self.turn.cancel("tv")

    def state(self) -> dict[str, Any]:
        ready = self.configured and self.connected and not self.locked
        state = {
            "protocol": 1,
            "component": "assist",
            "version": "0.10.0" if self.remote_input else "0.9.0",
            "ready": self.started,
            "state": "idle",
            "capabilities": ["activate", "get_state"],
            "microphone": {"available": False, "muted": False},
            "home_assistant": {"configured": self.configured, "connected": self.connected},
        }
        if self.remote_input:
            state["remote_input"] = {
                "protocol": 1,
                "audio": ready,
                "text": ready,
                "busy": self.turn is not None,
                "destinations": ["tv", "silent"],
                "live_transcription": self.live,
                "listen_timeout": 15.0,
                "max_hold": 30.0,
                "reply_window": 30.0,
                "conversation_window": 300.0,
                "max_text": 500,
            }
        return state

    def _remember_caller(self, message: Message) -> None:
        if message.interface == INPUT:
            self._caller = message.sender

    async def _from_cast(self) -> bool:
        sender = self._caller
        assert self.bus is not None
        reply = await self.bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="GetNameOwner",
                signature="s",
                body=[CAST[0]],
            )
        )
        return reply.message_type == MessageType.METHOD_RETURN and reply.body[0] == sender

    async def open(self, raw: str, stream: socket.socket) -> str:
        """As the real one: a refusal closes the stream at once."""
        request = json.loads(raw)
        if self.hangs:
            self.turns.append(_Turn(self, request, stream))
            await asyncio.Event().wait()
        code = None
        if not await self._from_cast():
            code = "untrusted"
        elif not self.started:
            code = "not_ready"
        elif self.locked:
            code = "locked"
        elif not (self.configured and self.connected):
            code = "unavailable"
        elif self.turn is not None:
            code = "busy"
        if code is not None or self.open_reply is not None:
            stream.close()
            error = {"code": code, "message": "refused"}
            return self.open_reply or json.dumps({"id": request["id"], "ok": False, "error": error})
        turn = self.turn = _Turn(self, request, stream)
        self.turns.append(turn)
        self.changed()
        turn.start()
        return json.dumps({"id": request["id"], "ok": True, "result": {"state": turn.first}})
