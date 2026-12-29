"""The TV's assistant from a paired phone (CONTRACT section 17).

``Voice`` is the part of the receiver: who may, one turn for the TV, one session for a device, how often,
which requests were seen, and each device's open conversation. ``Session`` is one WebSocket: it takes what
the phone sends, passes it to the ``Assistant`` port, and turns what comes back into messages for that phone
and nobody else.

Nothing here is stored. What is said, typed or answered is in memory while its turn runs; the log has one
line for a turn with the device's id, how it was asked, how long it took and how it ended.

Time comes from the receiver's clock; ``sweep`` (called several times a second) ends what took too long.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections import OrderedDict
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from couchloom_protocol import schemas
from couchloom_protocol.constants import (
    ASSIST_AUDIO,
    ASSIST_CLOSE_CODES,
    ASSIST_DESTINATIONS,
    ASSIST_ERRORS,
    ASSIST_FRAME_MS,
    ASSIST_LIMITS,
    ASSIST_PROTOCOL,
    ASSIST_STATES,
)
from couchloom_protocol.ports import AssistRefused, AssistRequest, AssistState, AssistTurn
from couchloom_protocol.schemas import SchemaError

from .pairing import RateLimiter
from .principal import Principal
from .util import Clock

if TYPE_CHECKING:
    from .core import Receiver

LOG = logging.getLogger(__name__)
LIMITS = ASSIST_LIMITS
CODES = {reason: code for code, reasons in ASSIST_ERRORS.items() for reason in reasons}
NEEDS = {"phone_microphone": "assist_remote_audio", "text": "assist_text"}
MESSAGES = {  # for a person; never with anything that was said
    "malformed": "The TV did not understand this request",
    "unexpected": "The TV did not expect this now",
    "busy": "The assistant is in use",
    "duplicate": "This request was already sent",
    "not_installed": "There is no assistant on this TV",
    "outdated": "The assistant on this TV needs an update",
    "not_configured": "The assistant is not set up with Home Assistant",
    "disconnected": "The assistant is not connected to Home Assistant",
    "locked": "The TV is locked",
    "assist_gone": "The assistant stopped",
    "stalled": "The sound stopped coming through",
    "source": "This TV does not take this kind of request",
    "destination": "This TV cannot answer there",
    "encoding": "This TV does not take this kind of sound",
    "too_long": "The request was too long",
    "overflow": "Too much audio at once",
    "no_speech": "Nothing was heard",
    "timeout": "Home Assistant did not answer in time",
    "speech": "The speech could not be recognized",
    "intent": "Home Assistant could not handle the request",
    "internal": "Something went wrong with the assistant",
}
NOT_ALLOWED = {
    "phone_microphone": "The TV’s owner has not allowed this phone to speak to the assistant",
    "text": "The TV’s owner has not allowed this phone to type to the assistant",
}
TOO_SLOW = "Home Assistant was too slow to take the speech"  # Assist's `overflow`: the phone was not too fast
# What Assist may say about a turn that failed; anything else is `internal`.
FAILURES = ("no_speech", "timeout", "speech", "intent", "overflow", "disconnected", "internal")
CLOSES = {"malformed": "protocol", "unexpected": "protocol", "too_long": "overflow", "overflow": "overflow"}


class Bucket:
    """How much audio may come now: ``rate`` a second, and ``capacity`` at once."""

    def __init__(self, clock: Clock, rate: float, capacity: float):
        self.clock, self.rate, self.capacity = clock, rate, capacity
        self.level, self.at = capacity, clock.monotonic()

    def take(self, amount: int) -> bool:
        now = self.clock.monotonic()
        self.level = min(self.capacity, self.level + (now - self.at) * self.rate)
        self.at = now
        if amount > self.level:
            return False
        self.level -= amount
        return True


class Seen:
    """The ``command_id``s a device used lately. The same one again never runs again."""

    def __init__(self, clock: Clock):
        self.clock = clock
        self.ids: dict[str, OrderedDict[str, float]] = {}

    def first(self, device: str, command_id: str) -> bool:
        now, used = self.clock.monotonic(), self.ids.setdefault(device, OrderedDict())
        while used and now - next(iter(used.values())) > LIMITS["command_id_age"]:
            used.popitem(last=False)
        if command_id in used:
            return False
        used[command_id] = now
        while len(used) > LIMITS["command_ids"]:
            used.popitem(last=False)
        return True

    def forget(self, device: str) -> None:
        self.ids.pop(device, None)


class Conversations:
    """At most one open conversation for a device. The id stays here: no phone ever sees it."""

    def __init__(self, clock: Clock):
        self.clock = clock
        self.open: dict[str, tuple[str, float]] = {}

    def keep(self, device: str, conversation: Any, seconds: float) -> None:
        self.forget(device)
        if isinstance(conversation, str) and 1 <= len(conversation) <= 128:
            self.open[device] = (conversation, self.clock.monotonic() + seconds)

    def get(self, device: str) -> str | None:
        return self.open[device][0] if self.expires_in(device) > 0 else None

    def expires_in(self, device: str) -> float:
        left = self.open[device][1] - self.clock.monotonic() if device in self.open else 0.0
        if left <= 0:
            self.forget(device)
        return max(left, 0.0)

    def forget(self, device: str | None = None) -> None:
        if device is None:
            self.open.clear()
        else:
            self.open.pop(device, None)


def _said(value: Any) -> str:
    return value[: LIMITS["message_text"]] if isinstance(value, str) else ""


class Session:
    """One WebSocket and its one turn.

    ``state``: new (no ``start`` yet), opening (Assist is asked), one of ASSIST_STATES, or ended.
    The socket's side reads ``outbox``: messages, then None, then it closes with ``close_code``."""

    def __init__(self, voice: Voice, principal: Principal):
        assert principal.id is not None
        self.voice, self.principal, self.device = voice, principal, principal.id
        self.clock = voice.clock
        self.outbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.close_code: int = ASSIST_CLOSE_CODES["done"]
        self.attached = True  # the phone's socket is there
        self.state = "new"
        self.source: str | None = None
        self.mode: str | None = None
        self.destination: str | None = None
        self.audio_ended = False  # the phone said so
        self.audio_bytes = 0
        self.audio_limit = 0.0
        self.bucket = Bucket(self.clock, LIMITS["bytes_per_second"], LIMITS["bucket"])
        self.turn: AssistTurn | None = None
        self.task: asyncio.Task[None] | None = None
        self.started: float | None = None
        self.deadline = self.clock.monotonic() + LIMITS["start_timeout"]
        self.stall_at: float | None = None

    @property
    def ended(self) -> bool:
        return self.state == "ended"

    @property
    def handed_over(self) -> bool:
        """The request, or the end of the speech, has gone to Assist: an action may have run."""
        if self.turn is None:
            return False
        return self.source == "text" or self.audio_ended or self.state != "listening"

    # -- to the phone -------------------------------------------------------------------------------

    def _send(self, message: dict[str, Any]) -> None:
        if not self.attached:
            return
        if self.outbox.qsize() >= LIMITS["events"]:
            # It does not read. What waits is dropped; the turn goes on as when the socket breaks.
            while not self.outbox.empty():
                self.outbox.get_nowait()
            self._close("overflow")
            self.lost()
            return
        self.outbox.put_nowait(message)

    def _close(self, how: str) -> None:
        self.close_code = ASSIST_CLOSE_CODES[how]
        self.outbox.put_nowait(None)

    # -- the end ------------------------------------------------------------------------------------

    def _end(self, outcome: str, message: dict[str, Any] | None, close: str, *, cancel: bool = True) -> None:
        """Once: the last message, the close code, and (unless Assist said it) the end of the turn."""
        if self.ended:
            return
        if message is not None:
            self._send(message)
            if self.ended:
                return  # it does not read, and that ended it
        self.state = "ended"
        if self.attached:
            self._close(close)
        if cancel:
            if self.turn is not None:
                self.turn.cancel()
            if self.task is not None and self.task is not asyncio.current_task():
                self.task.cancel()
        self.voice.ended(self, outcome)

    def fail(
        self, reason: str, message: str | None = None, *, ran: bool | None = None, cancel: bool = True
    ) -> None:
        if message is None:
            message = NOT_ALLOWED[str(self.source)] if reason == "permission" else MESSAGES[reason]
        error = {
            "type": "error",
            "code": CODES[reason],
            "reason": reason,
            "message": message,
            "action_may_have_run": self.handed_over if ran is None else ran,
        }
        self._end(f"error/{reason}", error, CLOSES.get(reason, "done"), cancel=cancel)

    def cancelled(self, reason: str, close: str = "done", *, cancel: bool = True) -> None:
        self._end(f"cancelled/{reason}", {"type": "cancelled", "reason": reason}, close, cancel=cancel)

    def lost(self) -> None:
        """The phone's socket is gone. Speech that was not ended is never carried out; what was asked in
        full runs on at the TV, and nothing is kept for the phone but the conversation."""
        if not self.attached:
            return
        self.attached = False
        self.voice.left(self)
        if not self.handed_over:
            self._end("lost", None, "done")

    def sweep(self, now: float) -> None:
        if self.state == "new":
            if now >= self.deadline:
                self._end("no_start", None, "no_start")
        elif now >= self.deadline:
            self.fail("timeout")
        elif self.stall_at is not None and now >= self.stall_at:
            self.fail("stalled")

    # -- from the phone -----------------------------------------------------------------------------

    def text(self, raw: str) -> None:
        """A text frame."""
        if self.ended:
            return
        try:
            message = json.loads(raw)
        except (ValueError, RecursionError):
            message = None
        kind = message.get("type") if isinstance(message, dict) else None
        if kind == "start":
            if self.state != "new":
                return self.fail("unexpected")
            return self._start(message)
        try:
            schemas.validate(f"assist_{kind}" if kind in ("audio_end", "cancel") else "assist_start", message)
        except SchemaError:
            return self.fail("malformed")
        if self.state == "new":
            return self.fail("unexpected")
        if kind == "cancel":
            return self.cancelled("client")
        if self.turn is None or self.source == "text" or self.audio_ended:
            return self.fail("unexpected")
        self.audio_ended = True
        self.stall_at = None
        if self.state == "listening":  # else Assist heard the end already, and this crossed that on its way
            self.turn.end()
        return None

    async def audio(self, data: bytes) -> None:
        """A binary frame."""
        if self.ended:
            return
        if len(data) % 2 or not LIMITS["frame_min"] <= len(data) <= LIMITS["frame_max"]:
            return self.fail("malformed")
        if self.turn is None or self.source == "text":
            return self.fail("unexpected")
        if self.state != "listening" or self.audio_ended:
            return None  # it was on its way
        if not self.bucket.take(len(data)):
            return self.fail("overflow")
        self.audio_bytes += len(data)
        if self.audio_bytes > self.audio_limit:
            return self.fail("too_long")
        self.stall_at = self.clock.monotonic() + LIMITS["stall"]
        if not await self.turn.audio(data) and self.state == "listening":
            self.fail("stalled")
        return None

    def _start(self, message: dict[str, Any]) -> None:
        source, known = message.get("source"), dict(message)
        unsupported = None  # well formed, but not something this TV offers
        if isinstance(source, str) and 1 <= len(source) <= 32 and source not in NEEDS:
            return self.fail("source")
        audio = message.get("audio")
        if isinstance(audio, dict) and set(audio) == set(ASSIST_AUDIO) and audio != ASSIST_AUDIO:
            types = {"encoding": str, "sample_rate": int, "channels": int}
            if all(type(audio[name]) is kind for name, kind in types.items()):
                known["audio"], unsupported = ASSIST_AUDIO, "encoding"
        wanted = message.get("destination")
        if isinstance(wanted, str) and 1 <= len(wanted) <= 32 and wanted not in ASSIST_DESTINATIONS:
            known["destination"], unsupported = ASSIST_DESTINATIONS[0], "destination"
        try:
            if not isinstance(source, str):
                raise SchemaError("source", "is required")
            schemas.ASSIST_STARTS[source].validate(known)
        except (SchemaError, KeyError):
            return self.fail("malformed")
        self.source, self.mode = source, known.get("mode")
        self.destination = known.get("destination", ASSIST_DESTINATIONS[0])
        self.started = self.clock.monotonic()
        if unsupported is not None:
            return self.fail(unsupported)
        return self.voice.start(self, known)

    # -- the turn -----------------------------------------------------------------------------------

    def run(self, request: AssistRequest, offered: AssistState) -> None:
        now = self.clock.monotonic()
        self.state, self.deadline = "opening", now + LIMITS["session"]
        extra = LIMITS["hold_extra"] if self.mode == "hold" else LIMITS["tap_extra"]
        seconds = offered.hold_seconds if self.mode == "hold" else offered.listen_seconds
        self.audio_limit = min(seconds + extra, LIMITS["audio_seconds"]) * LIMITS["bytes_per_second"]
        self.task = self.voice.receiver._spawn(self._run(request, offered), loop=True)

    async def _run(self, request: AssistRequest, offered: AssistState) -> None:
        turn: AssistTurn | None = None
        try:
            assert self.voice.assistant is not None
            opened = await self.voice.assistant.open(request)
            if isinstance(opened, AssistRefused):
                return self.fail(opened.reason, ran=opened.action_may_have_run, cancel=False)
            turn = self.turn = opened
            self.state = "processing" if self.source == "text" else "listening"
            if self.state == "listening":
                self.stall_at = self.clock.monotonic() + LIMITS["stall"]
            self._send(
                {
                    "type": "ready",
                    "state": self.state,
                    "continues": request.conversation_id is not None,
                    "limits": limits(offered),
                    "live_transcription": offered.live_transcription,
                }
            )
            while not self.ended:
                event = await turn.receive()
                if event is None:
                    self.fail("assist_gone")
                else:
                    self._event(event, offered)
        except Exception as error:
            LOG.error("A voice turn failed: %s", type(error).__name__)  # no text of it: it may hold speech
            self.fail("internal")
        finally:
            if turn is not None:
                await turn.close()

    def _event(self, event: Mapping[str, Any], offered: AssistState) -> None:
        """What Assist says, as this phone may see it."""
        kind = event.get("type")
        if kind == "state":
            state = event.get("state")
            if state in ASSIST_STATES and state != self.state:
                self.state = str(state)
                self.stall_at = None
                self._send({"type": "state", "state": state})
        elif kind == "transcript":
            final = event.get("final") is True
            if self.source != "text" and (final or offered.live_transcription):
                self._send({"type": "transcript", "text": _said(event.get("text")), "final": final})
        elif kind == "response":
            text, final = _said(event.get("text")), event.get("final") is True
            self._send({"type": "response", "text": text, "final": final})
        elif kind == "result":
            self.voice.conversations.keep(
                self.device, event.get("conversation_id"), offered.conversation_seconds
            )
            follow_up = event.get("follow_up") is True
            result = {
                "type": "result",
                "transcript": _said(event.get("transcript")),
                "response": _said(event.get("response")),
                "action": event.get("action") is True,
                "follow_up": follow_up,
                "reply_seconds": _number(offered.reply_seconds) if follow_up else 0,
                "spoken": "tv" if event.get("spoken") == "tv" else "none",
            }
            self._end("result", result, "done", cancel=False)
        elif kind == "cancelled":
            reason = event.get("reason")
            if reason in ("tv", "locked"):
                self.cancelled(str(reason), cancel=False)
            else:  # it stops, or it took something of ours for a cancel that nobody asked for
                self.fail("assist_gone" if reason == "shutdown" else "internal", cancel=False)
        elif kind == "error":
            reason = event.get("reason")
            ran = event.get("sent") is not False  # in doubt it may have run
            known = str(reason) if reason in FAILURES else "internal"
            self.fail(known, TOO_SLOW if known == "overflow" else None, ran=ran, cancel=False)


def _number(seconds: float) -> float | int:
    return int(seconds) if float(seconds).is_integer() else seconds


def limits(state: AssistState) -> dict[str, Any]:
    return {"listen_seconds": _number(state.listen_seconds), "hold_seconds": _number(state.hold_seconds)}


class Voice:
    def __init__(self, receiver: Receiver):
        self.receiver = receiver
        self.clock = receiver.clock
        self.limiter = RateLimiter(self.clock, LIMITS["starts_per_minute"])
        self.seen = Seen(self.clock)
        self.conversations = Conversations(self.clock)
        self.sessions: set[Session] = set()  # every open socket, and turns that outlived theirs
        self.slots: dict[str, Session] = {}  # device -> its one session
        self.running: Session | None = None  # the TV's one turn, as far as phones are concerned
        self.poll = 30.0  # seconds between looks for what a missed signal would have told
        self._shown = self.available()
        self._instance = self.offered().instance

    @property
    def assistant(self) -> Any:
        return self.receiver.registry.assistant

    def offered(self) -> AssistState:
        return self.assistant.state() if self.assistant is not None else AssistState()

    # -- the assistant itself -----------------------------------------------------------------------

    def start_watching(self) -> None:
        if self.assistant is not None:
            self.receiver._unsubscribe.append(self.assistant.subscribe(self._changed))
            self.receiver._spawn(self._watch(), loop=True)

    async def _watch(self) -> None:
        while True:
            try:
                await self.assistant.refresh()
            except Exception as error:
                LOG.warning("The assistant could not be looked at: %s", type(error).__name__)
            await asyncio.sleep(self.poll)

    def _changed(self, state: AssistState) -> None:
        if state.instance != self._instance:
            self._instance = state.instance
            self.conversations.forget()  # another process: what it knew of them may be gone
        shown = self.available()
        if shown != self._shown:
            self._shown = shown
            self.receiver._emit("assist", self.receiver._view_assist)

    def available(self) -> dict[str, Any]:
        reason = self.offered().reason
        return {"available": reason is None, "reason": reason}

    def status(self, p: Principal) -> dict[str, Any]:
        p.require_role("device")
        device, state = p.id or "", self.offered()
        sources = [s for s, on in (("phone_microphone", state.audio), ("text", state.text)) if on]
        left = self.conversations.expires_in(device)
        return {
            "protocol": ASSIST_PROTOCOL,
            **self.available(),
            "busy": state.busy or self.running is not None,
            "allowed": {
                "use": p.perm("assist_use") is True,
                "audio": p.perm("assist_remote_audio") is True,
                "text": p.perm("assist_text") is True,
            },
            "sources": sources,
            "destinations": list(state.destinations) if sources else [],
            "audio": {**ASSIST_AUDIO, "frame_ms": ASSIST_FRAME_MS},
            "live_transcription": state.live_transcription,
            "limits": {
                **limits(state),
                "text_chars": LIMITS["text_chars"],
                "burst_ms": LIMITS["burst_ms"],
                "starts_per_minute": LIMITS["starts_per_minute"],
            },
            "conversation": {"open": left > 0, "expires_in": math.ceil(left)},
        }

    # -- sessions -----------------------------------------------------------------------------------

    def open(self, p: Principal) -> Session:
        """Before the upgrade: may this device have a socket now? An ApiError is the HTTP answer."""
        p.require_role("device")
        p.require("assist_use", "The TV’s owner has not allowed this phone to use the assistant")
        self.limiter.hit(p.id or "")
        session = Session(self, p)
        self.sessions.add(session)
        self.slots.setdefault(session.device, session)
        return session

    def start(self, session: Session, message: Mapping[str, Any]) -> None:
        """A well-formed ``start``: run it, or say why not."""
        device, source = session.device, str(session.source)
        if not session.principal.perm("assist_use") or not session.principal.perm(NEEDS[source]):
            return session.fail("permission")
        if not self.seen.first(device, message["command_id"]):
            return session.fail("duplicate")
        if self.slots.setdefault(device, session) is not session:
            return session.fail("busy")
        state = self.offered()
        if state.reason is not None:
            return session.fail(state.reason)
        if not (state.text if source == "text" else state.audio):
            return session.fail("source")
        if session.destination not in state.destinations:
            return session.fail("destination")
        if self.running is not None:
            return session.fail("busy")  # a turn from the TV itself is Assist's to refuse
        if message.get("new_conversation"):
            self.conversations.forget(device)
        text = message.get("text")
        request = AssistRequest(
            source=source,
            destination=str(session.destination),
            label=session.principal.name or "",
            mode=session.mode,
            text=text.strip() if text is not None else None,
            conversation_id=self.conversations.get(device),
        )
        self.running = session
        return session.run(request, state)

    def left(self, session: Session) -> None:
        """Its socket is gone: the device may open another."""
        if self.slots.get(session.device) is session:
            del self.slots[session.device]

    def ended(self, session: Session, outcome: str) -> None:
        if self.running is session:
            self.running = None
        self.sessions.discard(session)
        self.left(session)
        if session.started is not None:
            LOG.info(
                "Voice turn: device %s, %s, %s, to %s, %.1f s, %d bytes: %s",
                session.device,
                session.source,
                session.mode or "typed",
                session.destination,
                self.clock.monotonic() - session.started,
                session.audio_bytes,
                outcome,
            )

    def sweep(self) -> None:
        now = self.clock.monotonic()
        for session in list(self.sessions):
            session.sweep(now)

    # -- what ends a session from the outside -------------------------------------------------------

    def device_gone(self, device: str, reason: str) -> None:
        """Removed, signed out, another identity, or another token."""
        if reason != "token_rotated":
            self.conversations.forget(device)
            self.seen.forget(device)
        for session in [s for s in self.sessions if s.device == device]:
            session.cancelled("revoked", "revoked")

    def permissions_changed(self, device: str, permissions: Mapping[str, Any]) -> None:
        if not permissions["assist_use"]:
            self.conversations.forget(device)
        for session in [s for s in self.sessions if s.device == device]:
            session.principal.permissions = dict(permissions)
            needed = ["assist_use", *([NEEDS[session.source]] if session.source else [])]
            if not all(permissions[name] for name in needed):
                session.cancelled("permission", "permission")

    def close(self) -> None:
        """The receiver stops. A turn whose phone has already left is Assist's to finish."""
        for session in list(self.sessions):
            session._end(
                "cancelled/shutdown",
                {"type": "cancelled", "reason": "shutdown"},
                "shutdown",
                cancel=session.attached,
            )
