"""AirPlay in the receiver (CONTRACT section 14): the access setting, the PIN on the TV, and an
iPhone's session as part of what plays.

The ``airplay`` connection (``media/``) runs the AirPlay program and reports an ``AirPlayState``.
Here a session becomes the item that plays, so Stop, the queue, the busy check of updates and the
rules for another cast treat it like any other: what played before goes to the front of the queue
and goes on when the phone leaves, if the TV's setting says so. A picture also fills the ``mirror``
block, for the T12 surface.

UxPlay plays by itself: it opens the sound output when the phone's sound arrives, and only its log
tells. So the sound output (``sound.py``) is taken when a session shows up there, at the same time as
UxPlay opens its own, and the first moments may be silent. Who may do that:

- PIN and password: someone let the phone in, so it interrupts what plays like a trusted phone;
- anyone: like a guest. While something plays the phone is disconnected as soon as it is let in,
  which is before it shows or plays anything, and the TV asks. UxPlay cannot let a phone wait, so
  after "Allow" the person connects again, within ``ANSWER_SECONDS``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from couchloom_protocol.constants import AIRPLAY_ACCESS, AIRPLAY_PASSWORD_PATTERN
from couchloom_protocol.ports import (
    AirPlayHealth,
    AirPlayReceiver,
    AirPlaySession,
    AirPlayState,
    ControlResult,
    Problem,
)

from .util import ApiError, digest, iso, iso_exact, new_id
from .views import view_mirror

if TYPE_CHECKING:
    from .core import Receiver

LOG = logging.getLogger(__name__)
ID = "airplay"
KEY = "airplay"  # the sender key of every AirPlay item: no paired device owns one
PIN_SECONDS = 120.0
TIMEOUT = 20.0
ANSWER_SECONDS = 120.0  # how long the answer at the TV counts for a phone
CONNECT_AGAIN = "If you allow it, connect again on the phone."
DRIFT = 2.0  # seconds the position may differ before clients hear about it
TITLES = {"screen": "Screen mirroring", "video": "Video from an app", "audio": "AirPlay audio"}


class AirPlay:
    id = ID

    def __init__(self, receiver: Receiver):
        self.rx = receiver
        self.state: AirPlayState | None = None
        self.item: dict[str, Any] | None = None
        self.pin: dict[str, Any] | None = None
        self._session: AirPlaySession | None = None  # what self.item shows
        self._ignored: str | None = None  # a session that was stopped or refused and is going away
        self._apply_later = False
        # the phone that is connected: None (none), "open", "checking" or "closed" (it is going away)
        self._gate: str | None = None
        self._answers: dict[str, tuple[bool, float]] = {}  # phone -> (allowed at the TV, until)
        self._recorded: tuple[str | None, str | None] | None = None
        self._tracks = 0
        self._unsubscribe: Callable[[], None] | None = None

    # -- the connection -------------------------------------------------------------------------------
    @property
    def connection(self) -> Any:
        return self.rx.registry.connections.get(ID)

    @property
    def source(self) -> AirPlayReceiver | None:
        """The connection when it runs the program itself and reports sessions."""
        connection = self.connection
        return connection if callable(getattr(connection, "airplay_state", None)) else None

    async def start(self) -> None:
        source, settings = self.source, self.rx.settings
        if source is None:
            return
        if source.bundled and "airplay.access" not in settings.stored:
            # AirPlay is part of this install and nobody has chosen yet: it just works. A stored
            # "off" from before the choice existed only said that there was no AirPlay program.
            settings.set("airplay.enabled", True)
        self.state = source.airplay_state()
        self._unsubscribe = source.subscribe(self._on_state)
        self.rx._spawn(self.apply())

    async def close(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self.source is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.source.close(), TIMEOUT)

    async def apply(self, extra: Mapping[str, str] | None = None) -> Any:
        """Give the connection the settings; it restarts its program only when something changed."""
        if self.connection is None:
            return None
        settings = self.rx.settings
        values = {
            "enabled": "true" if settings["airplay.enabled"] else "false",
            "access": settings["airplay.access"],
            **(extra or {}),
        }
        status = None
        with contextlib.suppress(Exception):
            status = await asyncio.wait_for(self.connection.configure(values), TIMEOUT)
            self.rx.connection_states[ID] = status.state
        self.rx._emit("receiver", self.rx._view_receiver)
        return status

    def renamed(self) -> None:
        """The TV has a new name: announce it now, or when the phone that is connected has left."""
        if self.source is None:
            return
        if self.active:
            self._apply_later = True
        else:
            self.rx._spawn(self.apply())

    # -- settings -------------------------------------------------------------------------------------
    @property
    def active(self) -> bool:
        return self.state is not None and self.state.session is not None

    def check_change(self, force: bool) -> None:
        if self.active and not force:
            raise ApiError("conflict", "Someone is using AirPlay now. Changing this disconnects them.")

    async def configure(self, values: Mapping[str, str], force: bool) -> Any:
        """``connections.configure`` for AirPlay: ``enabled`` and ``access`` are the TV's settings."""
        rest = dict(values)
        access, enabled = rest.pop("access", None), rest.pop("enabled", None)
        if access is not None and access not in AIRPLAY_ACCESS:
            raise ApiError("invalid_request", "access must be one of " + ", ".join(AIRPLAY_ACCESS))
        if "password" in rest and not re.fullmatch(AIRPLAY_PASSWORD_PATTERN, rest["password"]):
            raise ApiError(
                "invalid_request", "Use 6 to 64 letters, digits or signs for the password, without spaces"
            )
        self.check_change(force)
        if access is not None:
            self.rx.settings.set("airplay.access", access)
        if enabled is not None:
            self.rx.settings.set("airplay.enabled", enabled == "true")
        self.rx._emit_settings()
        status = await self.apply(rest)
        if status is None:
            raise ApiError("unavailable", "AirPlay did not answer")
        return status

    def view(self) -> dict[str, Any]:
        """The ``airplay`` block of ``receiver``."""
        settings, state = self.rx.settings, self.state
        enabled = bool(settings["airplay.enabled"])
        known = self.rx.connection_states.get(ID) == "connected"
        reachable = known if state is None else state.visible
        out = {
            "enabled": enabled,
            "reachable": enabled and reachable,
            "name": settings["tv.name"],
            "access": settings["airplay.access"],
        }
        if state is not None:
            source = self.source
            out.update(
                {
                    "available": state.available,
                    "running": state.running,
                    "reason": state.reason if enabled else None,
                    "password_set": source is not None and source.password_set(),
                    "active": self.active,
                }
            )
            if state.health is not None:
                out["health"] = self._health_wire(state.health)
        return out

    def _health_wire(self, health: AirPlayHealth) -> dict[str, Any]:
        last = None
        if health.last_exit_at is not None:
            last = {
                "at": iso(health.last_exit_at),
                "reason": health.last_exit_reason,
                "status": health.last_exit_status,
            }
        return {
            "version": health.version,
            "running_since": iso(health.running_since),
            "checked_at": iso(getattr(self.source, "checked_at", None)),
            "restarts": health.restarts,
            "last_exit": last,
        }

    def log(self) -> dict[str, Any]:
        """The last lines about the program, without private data (``airplay.log``)."""
        read = getattr(self.connection, "airplay_log", None)
        if read is None:
            raise ApiError("unavailable", "This AirPlay part keeps no log")
        log = read()
        return {
            "lines": [{"at": iso(at), "text": text} for at, text in log["lines"]],
            "left_out": log["left_out"],
        }

    # -- news from the program ------------------------------------------------------------------------
    def _on_state(self, state: AirPlayState) -> None:
        before = self.view()
        old, self.state = self.state, state
        if self.view() != before:
            self.rx._emit("receiver", self.rx._view_receiver)
        if state.pin != (old.pin if old else None):
            self._show_pin(state.pin)
        if state.session is None and state.device is None:
            self._gate = None
        elif self._gate is None:
            self._gate = self._admit(state)
        self._follow(state.session)
        if state.session is None and self._apply_later:
            self._apply_later = False
            self.rx._spawn(self.apply())

    def _show_pin(self, pin: str | None) -> None:
        self.close_pin()
        if pin is None:
            return
        rx = self.rx
        expires = rx.clock.time() + PIN_SECONDS
        self.pin = {"pin_id": new_id("ap-"), "pin": pin, "expires_at": iso(expires), "expires": expires}
        rx._emit("airplay_pin", lambda v: {"airplay_pin": self.pin_wire()}, owner_only=True)
        rx._open_surface("airplay_pin", self.pin["pin_id"])

    def pin_wire(self) -> dict[str, Any] | None:
        return {k: v for k, v in self.pin.items() if k != "expires"} if self.pin else None

    def close_pin(self, pin_id: str | None = None) -> dict[str, Any]:
        """Take the PIN off the screen (it was used, the phone left, two minutes passed or Back)."""
        if self.pin is not None and pin_id in (None, self.pin["pin_id"]):
            pin, self.pin = self.pin, None
            self.rx._emit("airplay_pin", lambda v: {"airplay_pin": None}, owner_only=True)
            self.rx._close_surface("airplay_pin", pin["pin_id"])
        return {"ok": True}

    def sweep(self, now: float) -> None:
        if self.pin is not None and self.pin["expires"] <= now:
            self.close_pin()

    # -- who may interrupt ----------------------------------------------------------------------------
    def _admit(self, state: AirPlayState) -> str:
        rx = self.rx
        name = state.device or (state.session.device if state.session else None) or "AirPlay"
        if rx.settings["airplay.access"] != "anyone":
            return "open"
        allowed, until = self._answers.get(name, (None, 0.0))
        if until > rx.clock.time():
            if not allowed:
                self._disconnect()
            return "open" if allowed else "closed"
        if not rx._idle() or rx.mirror is not None:
            self._refuse(name, ())
            return "closed"
        if rx.sound.output is None:
            return "open"
        rx._spawn(self._look(name))
        return "checking"

    async def _look(self, name: str) -> None:
        """Nothing that was cast plays; a film started with the remote may."""
        playing = await self.rx.sound.playing()
        if self._gate != "checking" or self.state is None:
            return  # the phone left meanwhile
        if playing:
            self._gate = "closed"
            self._refuse(name, playing)
        else:
            self._gate = "open"
            self._follow(self.state.session)

    def _disconnect(self) -> None:
        if self.source is not None:
            self.rx._spawn(self.rx._quiet(self.source.end_session()))

    def _refuse(self, name: str, elsewhere: tuple[str, ...]) -> None:
        LOG.info("An AirPlay phone has to ask first: something plays")
        self._disconnect()
        if not any(r["sender_key"] == KEY for r in self.rx.requests.values()):
            self.rx._spawn(self._ask(name, elsewhere), loop=True)

    async def _ask(self, name: str, elsewhere: tuple[str, ...]) -> None:
        rx, ident = self.rx, uuid.uuid4().hex
        media = {
            "type": "mirror",
            "ref": {"mirror_id": ident},
            "title": "AirPlay",
            "subtitle": None,
            "source": "AirPlay",
            "artwork": None,
            "duration": None,
            "live": True,
        }
        outcome = await rx.ask_person(
            {"id": None, "name": name, "role": "guest"},
            KEY,
            media,
            command_id=ident,
            elsewhere=elsewhere,
            timeout=rx.config.ask_timeout,
            note=CONNECT_AGAIN,
        )
        now = rx.clock.time()
        self._answers = {k: v for k, v in self._answers.items() if v[1] > now}
        self._answers[name] = (outcome == "play_now", now + ANSWER_SECONDS)

    # -- the session ----------------------------------------------------------------------------------
    def _follow(self, session: AirPlaySession | None) -> None:
        if session is None:
            self._ignored = None
            if self.item is not None:
                self._finish()
            return
        if session.session_id == self._ignored or self._gate in ("checking", "closed"):
            return
        picture = session.kind != "audio"
        other = self.rx.mirror
        if picture and other is not None and other["sender_key"] != KEY:
            LOG.info("AirPlay session %s refused: someone is already mirroring", session.session_id)
            self._drop(session)
            return
        if self.item is None or picture != (self.item["media"]["type"] == "mirror"):
            self._begin(session)
        self._update(session)

    def _drop(self, session: AirPlaySession | None) -> None:
        """Disconnect the phone; what it still sends until then is ignored."""
        if session is not None and self.source is not None:
            self._ignored = session.session_id
            self.rx._spawn(self.rx._quiet(self.source.end_session()))

    def _begin(self, session: AirPlaySession) -> None:
        rx, now = self.rx, self.rx.clock.time()
        if self.item is not None:  # music became a picture, or the other way round
            self._detach({"code": "replaced", "message": "The phone shows something else"})
        command_id = uuid.uuid4().hex
        sender = {"id": None, "name": session.device or "AirPlay", "role": "device"}
        if session.kind == "audio":
            media_type, ref = "music_track", {"provider": ID, "item_id": session.session_id}
        else:
            media_type, ref = "mirror", {"mirror_id": session.session_id}
        item = {
            "item_id": new_id("i-"),
            "command_id": command_id,
            "status": "playing",
            "media": {
                "type": media_type,
                "ref": ref,
                "title": TITLES[session.kind],
                "subtitle": "AirPlay",
                "source": "AirPlay",
                "artwork": None,
                "duration": None,
                "live": media_type == "mirror",
            },
            "player": {"id": ID, "name": "AirPlay"},
            "sender": sender,
            "sender_key": KEY,
            "added_at": iso(now),
            "start_time": None,
            "private": False,
            "detail": None,
            "wake": False,
            "attempt": 0,
        }
        cmd = {
            "command_id": command_id,
            "tv_id": rx.identity.tv_id,
            "sender_key": KEY,
            "sender": sender,
            "action": "play_now",
            "effective": "play_now",
            "status": "opening",
            "item_id": item["item_id"],
            "request_id": None,
            "detail": None,
            "private": True,  # history is written below, once a track has a title
            "created": now,
            "opened": True,
            "item": item,
            "candidates": None,
            "expires": None,
        }
        rx.store.insert_command(command_id, digest(command_id), KEY, cmd, now)
        LOG.info("AirPlay session %s plays (%s)", session.session_id, session.kind)
        self.item, self._session, self._recorded, self._tracks = item, None, None, 0
        rx._spawn(rx.sound.take("cast"))
        if media_type == "mirror":
            rx.mirror = {
                "mirror_id": session.session_id,
                "sender": sender,
                "sender_key": KEY,
                "kind": "airplay",
                "content": session.kind,
                "state": "live",
                "width": None,
                "height": None,
                "started_at": iso(now),
                "command_id": command_id,
            }
            self._emit_mirror()
            rx._open_surface("mirror", session.session_id)
        rx._become_current(item, cmd, "playing", None)
        item["capabilities"] = ["stop"]

    def _emit_mirror(self) -> None:
        self.rx._emit("mirror", lambda v: view_mirror(self.rx.mirror, v) if v.role != "guest" else None)

    def _update(self, session: AirPlaySession) -> None:
        rx, item, old = self.rx, self.item, self._session
        assert item is not None  # _begin made it
        self._session = session
        media = item["media"]
        if session.kind == "audio":
            at = rx._estimate_position(item) or 0.0
            moved = session.position is not None and (
                item["position"] is None or abs(session.position - at) > DRIFT
            )
            if old is None or old.artwork != session.artwork:
                media["artwork"] = rx.art.picture(ID, session.artwork)
            media["title"] = session.title or TITLES["audio"]
            media["subtitle"] = " · ".join(p for p in (session.artist, session.album) if p) or "AirPlay"
            media["duration"] = item["duration"] = session.duration
        else:
            moved = False
            media["title"] = TITLES[session.kind]
            if rx.mirror is not None and rx.mirror.get("content") != session.kind:
                rx.mirror["content"] = session.kind
                self._emit_mirror()
        if session.device and item["sender"]["name"] != session.device:
            item["sender"]["name"] = session.device  # the mirror block shares this dictionary

        def shown(s: AirPlaySession | None) -> Any:
            return s and (s.kind, s.device, s.paused, s.title, s.artist, s.album, s.artwork, s.duration)

        if not moved and shown(old) == shown(session):
            return
        status = "paused" if session.paused else "playing"
        item.update(
            {
                "position": session.position,
                "position_at": iso_exact(rx.clock.time()),
                "rate": 0.0 if session.paused else 1.0,
            }
        )
        if status != item["status"]:
            item["status"] = status
            rx._set_status(rx._cmd(item["command_id"]), status)
        self._record(session)
        rx.emit_now_playing()

    def _record(self, session: AirPlaySession) -> None:
        """One history row per track. An iPhone has no private session of its own, so while any
        paired phone has one, AirPlay is left out too."""
        track = (session.title, session.artist)
        if session.title is None or track == self._recorded or self.item is None:
            return
        self._recorded = track
        if any(d.get("private_session") for d in self.rx.store.devices()):
            return
        self._tracks += 1
        cmd = {"command_id": f"{self.item['command_id']}.{self._tracks}"}
        self.rx._record_history(self.item, cmd)

    # -- the end --------------------------------------------------------------------------------------
    def _forget(self, *, restore_focus: bool = True) -> None:
        self.item = self._session = None
        mirror = self.rx.mirror
        if mirror is not None and mirror["sender_key"] == KEY:
            self.rx.mirror = None
            self._emit_mirror()
            self.rx._close_surface("mirror", mirror["mirror_id"], restore_focus=restore_focus)

    def _finish(self, *, restore_focus: bool = True) -> None:
        """The phone left: what it interrupted goes on, or stays paused (``cast.after``)."""
        current = self.item
        self._forget(restore_focus=restore_focus)
        if current is not None and self.rx.now is current:
            self.rx._finish_current("ended", None)

    def _detach(self, detail: dict[str, Any]) -> None:
        """Another item takes the place of this one: it ends, and never goes back to the queue."""
        item = self.item
        self._forget(restore_focus=False)
        if item is not None:
            if self.rx.now is item:
                self.rx.now = None
            self.rx._set_status(self.rx._cmd(item["command_id"]), "ended", detail)

    def interrupted(self) -> None:
        """A cast took the screen (Play now)."""
        session = self.state.session if self.state else None
        self._detach({"code": "interrupted", "message": "Ended for another cast"})
        self._drop(session)

    def stop(self, *, restore_focus: bool = True) -> None:
        """Stop mirroring (T12, the phone app): back to what was there, or (Home) the home screen."""
        session = self.state.session if self.state else None
        self._finish(restore_focus=restore_focus)
        self._drop(session)

    async def control(self, action: str, value: Any, item_key: str | None) -> ControlResult:
        """The player side of ``control``: an iPhone's session can only be stopped from here."""
        if action != "stop":
            return ControlResult(False, Problem("unsupported", "Use the phone that is playing"))
        session = self.state.session if self.state else None
        self._forget()
        self._drop(session)
        return ControlResult(True)
