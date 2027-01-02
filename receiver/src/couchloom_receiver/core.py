"""The receiver core: sessions, revisions, commands, the ask flow, the queue, photos and history.

Transport-free: the HTTP listeners and the local UI socket authenticate a ``Principal`` and
call the methods here, which check the role and permission again. Everything runs on one
event loop; each state transition that must happen exactly once (an ask being approved,
declined, canceled, expired or turned into a queue item) is a synchronous step with no
``await`` between checking and changing state.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import inspect
import logging
import os
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from couchloom_protocol import schemas
from couchloom_protocol.constants import (
    ACTIVE_STATUSES,
    CAPABILITIES,
    DEVICE_SETTINGS,
    MIRROR_AUDIO,
    PROTOCOL,
    RECOVERY_ALTERNATIVES,
    STATUSES,
    TERMINAL_STATUSES,
    VOLUME_ACTIONS,
    format_code,
)
from couchloom_protocol.media import (
    MediaError,
    is_signed_url,
    media_key,
    url_problem,
    validate_media,
    validate_ref,
)
from couchloom_protocol.ports import (
    Availability,
    Candidate,
    ControlResult,
    Media,
    OpenRequest,
    OpenResult,
    PlaybackState,
    PlayerInfo,
    Problem,
    Resolution,
)

from . import __version__
from .airplay import AirPlay
from .art import ArtRegistry
from .background import PHOTOS, Background
from .browser_access import BrowserAccess
from .config import Paths, ReceiverConfig, Settings
from .db import Store
from .fetcher import SafeFetcher
from .guests import Guests
from .identity import IDENTITY_HOST, Identity
from .pairing import MAX_DEVICES, Pairing, bound_confirm_code
from .principal import Principal, allowed_actions, device_permissions, integration, owner, publisher
from .registry import Registry
from .sound import Sound
from .updates import Updates
from .util import (
    ApiError,
    Clock,
    canonical,
    digest,
    iso,
    iso_dt,
    mac,
    new_id,
    new_uuid,
    parse_iso,
    token,
    write_private,
)
from .views import PHOTO_TYPES, view_item, view_mirror, view_photos, view_request, view_you
from .webapp import WebApp

LOG = logging.getLogger(__name__)
HIDE = object()
# A closed app is started (up to 25 s), becomes ready (up to 20 s) and answers (up to 25 s); the
# music path may also wait for the TV's speaker to come back first.
OPEN_TIMEOUT = 100.0
CONFIRM_TIMEOUT = 60.0  # an app that accepted an item says within this time that it plays, or we say so
CALL_TIMEOUT = 5.0
SURFACE_ORDER = ("pairing_request", "airplay_pin", "incoming_cast", "match", "recovery", "mirror")
RECOVERABLE = (
    "sign_in_required",
    "drm",
    "unsupported_media",
    "expired",
    "invalid_url",
    "blocked_address",
    "no_match",
    "provider_unavailable",
    "player_missing",
    "player_unreachable",
    "timeout",
    "not_ready",
)
ART_PREFIX = "/api/v1/art/"
MAX_SOCKET_ART = 2_500_000  # bytes; base64 keeps one answer well under a client's 4 MiB line
SURFACE_GUARD_TIMEOUT = 3.0  # the coordinator answers within about 1.5 s
FOCUS_TIMEOUT = 15.0  # giving the focus back waits for the window manager
SKIPPED = {"code": "skipped", "message": "Skipped"}  # how an item ends when a person ends it
STOPPED = {"code": "stopped", "message": "Stopped"}
REPLACED = {"code": "replaced", "message": "Replaced by another cast"}  # someone played something instead
RECONCILE_DELAYS = (0.0, 0.25, 0.5, 1.0, 2.0, 4.0)  # seconds between asking a player what it shows
SUBSTITUTE_NOTE = "Found on a different service than the link; check it is the right one."
CONFIRM_NOTE = "confirm"  # a marker, never shown: a person confirms this match (CHANGES 2026-12-23)
RESOLVE_LOG_LINES = 30  # per minute; links arrive at a person's pace, a loop must not fill the journal
FILM_POLL = 5.0  # seconds between looks whether the film a queued item waits for is over
MIRROR_TITLES = {True: "Screen mirroring with sound", False: "Screen mirroring"}  # by whether it asks for it
# How long a mirror whose picture still comes waits for its phone's control connection. The Android app
# tries again after 1 second and, when that try gets no answer for 6, 2 seconds later.
MIRROR_GRACE = 15.0
MUSIC = ("music_track", "music_album", "music_playlist")  # nothing of it covers a mirror
LAUNCH_WAIT = 15.0  # seconds for the TV app to start and connect
TV_APP_TRUST = 3.0  # one that leaves sooner did not work
DRIFT = 1.0  # seconds a position may be off from what clients count by themselves before they are told
PHOTO_DEFAULTS = {"duration": 8, "transition": "crossfade", "loop": True, "fit": "fit", "live": False}


class Subscriber:
    """One events WebSocket or local UI connection."""

    def __init__(self, principal: Principal, kind: str):
        self.principal = principal
        self.kind = kind  # ws | ui
        self.queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=2000)
        self.closed = False
        self.close_reason: str | None = None
        self.tv_app = False
        # What the TV app says of its windows (``tv.window``), None before it did: whether one of them has
        # the keyboard, and whether one is on the screen at all.
        self.front: bool | None = None
        self.shown: bool | None = None
        self.asking = False  # a question of ours is still on the screen, answered or not

    def push(self, message: dict[str, Any]) -> None:
        if self.closed:
            return
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            self.close("overflow")

    def close(self, reason: str) -> None:
        if self.closed:
            return
        self.closed = True
        self.close_reason = reason
        with contextlib.suppress(asyncio.QueueFull):
            self.queue.put_nowait(None)


def _player_of(item: dict[str, Any]) -> dict[str, str]:
    """The player in a ``detail``: its name too, as a phone may not have had it among its choices."""
    return {"player": item["player"]["id"], "player_name": item["player"]["name"]}


def _problem_dict(problem: Problem | None) -> dict[str, Any] | None:
    if problem is None:
        return None
    return {"code": problem.code, "message": problem.message, "alternatives": list(problem.alternatives)}


# what a mirror receiver reports
_MIRROR_KEYS = ("state", "width", "height", "audio", "stalled", "window", "resuming", "focused", "chosen")


class Receiver:
    def __init__(
        self,
        paths: Paths,
        config: ReceiverConfig | None = None,
        *,
        clock: Clock | None = None,
        registry: Registry | None = None,
        fixture_art_dir: os.PathLike[str] | None = None,
        sweep_interval: float = 0.2,
    ):
        self.paths = paths
        self.config = config or ReceiverConfig()
        self.clock = clock or Clock()
        paths.create()
        self.store = Store(paths.state_dir / "receiver.db")
        self.webapp = WebApp.from_config(self.config)
        self.identity = Identity(paths.state_dir)
        self.secret = self._load_secret()
        self.settings = Settings(
            paths.config_dir / "settings.json", allow_ip_origin=self.config.browser_allow_ip_origin
        )
        self.browser = BrowserAccess(
            self.settings,
            self.identity,
            self.clock,
            paths.state_dir,
            loopback_port=self.config.browser_port,
            lan_port=self.config.browser_lan_port,
        )
        self.browser.changed = self._emit_browser
        self.native_port = self.config.native_port  # the daemon sets the bound port (0: any free one)
        self.updates = Updates(paths.state_dir / "update", __version__, self.clock)
        self.update_poll = 2.0  # seconds between looks at the updater's state.json
        self.registry = registry or Registry(
            SafeFetcher(), paths.config_dir, paths.state_dir, paths.cache_dir
        )
        if getattr(self.registry, "tv_name", None) is None:
            self.registry.tv_name = lambda: self.settings["tv.name"]
        self.art = ArtRegistry(self.secret, Path(fixture_art_dir) if fixture_art_dir else None)
        self.art.restore(self.store.get("art"))
        self.pairing = Pairing(self.clock, self.config.offer_lifetime, self.config.pairing_timeout)
        self.guests = Guests(
            self.store,
            self.clock,
            minutes=self.config.guest_minutes,
            extend_minutes=self.config.guest_extend_minutes,
            idle_minutes=self.config.guest_idle_minutes,
        )
        self.airplay = AirPlay(self)
        self.sound = Sound(self)
        self.background = Background(self)
        self.sweep_interval = sweep_interval
        self.text_poll = 1.0  # seconds between "is a text field focused on the TV?" checks
        self.text_focused = False
        self._tickets: dict[tuple[str, str], asyncio.Task[Any]] = {}  # open surface -> coordinator ticket
        self._deferred_ticket: asyncio.Task[Any] | None = None
        self._stack_first: tuple[str, str] | None = None
        self.session_id = new_id("s-")
        self.revision = 0
        self.state = "starting"
        self.subscribers: set[Subscriber] = set()
        self.previews: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.requests: dict[str, dict[str, Any]] = {}
        self.now: dict[str, Any] | None = None
        self.queue: list[dict[str, Any]] = []
        self.queue_revision = 0
        self.paused_reason: str | None = None
        self.photos: dict[str, Any] | None = None
        self.photos_generation = 0
        self.mirror: dict[str, Any] | None = None
        self.mirror_commands: dict[str, dict[str, Any]] = {}
        # its phone's control connection broke off: until this time (monotonic) it is watched
        self._mirror_watch: float | None = None
        self._mirror_turn = asyncio.Lock()  # to the background, or back
        self.transfers: dict[str, dict[str, Any]] = {}
        self.surfaces: list[dict[str, str]] = []
        self.match: dict[str, Any] | None = None
        self.recovery: dict[str, Any] | None = None
        self.room: dict[str, Any] = {"connected": False, "tv_power": "unknown", "active_source": False}
        self.connection_states: dict[str, str] = {}
        self.controls_seen: OrderedDict[str, tuple[str, dict[str, Any]]] = OrderedDict()
        # item_id -> how it ends, while its player is being asked to stop (``_ending``)
        self.endings: dict[str, tuple[dict[str, Any], str | None]] = {}
        self.uncertain: dict[str, dict[str, Any]] = {}
        # (player, item key) of what was replaced, skipped or stopped before its app had opened it ->
        # until when (monotonic) it is stopped if it opens after all
        self.given_up: dict[tuple[str, str], float] = {}
        self.showing: set[str] = set()  # command ids whose app screen is being opened now
        self._resolve_log = [0.0, 0]  # the minute being counted, lines written in it
        self.player_infos: dict[str, PlayerInfo] = {}
        self.fixture_history: list[dict[str, Any]] | None = None
        self.on_identity_changed: Callable[[], None] | None = None
        self.launch_tv_app: Callable[[str], Awaitable[None]] | None = None
        self._told: tuple[str, float | None, float] = ("", None, 0.0)  # item, position, when it was there
        self._play_lock = asyncio.Lock()
        self._advancing = False
        self._opening = 0  # casts being opened now
        self.film_poll = FILM_POLL
        self._film_wait: asyncio.Task[Any] | None = None  # the queue waits for a film nobody cast
        self._tasks: set[asyncio.Task[Any]] = set()
        self._work: set[asyncio.Task[Any]] = set()
        self._unsubscribe: list[Callable[[], None]] = []
        self._leaving = False
        self._publish_handle: asyncio.TimerHandle | None = None
        self._publish_order = asyncio.Lock()
        self._last_launch = -1e9  # until the TV app that was started says that it is there
        self._launch_due: str | None = None  # it was too early to start it again; for this surface
        self._tv_since = -1e9  # when a TV app connected last
        self._photos_due: str | None = None  # photos that no TV app has been there for yet
        self._no_launch: set[tuple[str, str]] = set()  # surfaces that start no TV app

    # ================================================================================================
    # lifecycle
    # ================================================================================================

    def _load_secret(self) -> bytes:
        path = self.paths.state_dir / "secret"
        try:
            data = path.read_bytes()
            if len(data) == 32:
                return data
        except FileNotFoundError:
            pass
        data = os.urandom(32)
        write_private(path, data)
        return data

    async def start(self) -> None:
        for player in self.registry.players.values():
            self._unsubscribe.append(player.subscribe(self._on_player_state))
        photo_player = self._photo_player()
        if photo_player is not None and isinstance(getattr(photo_player, "on_session", None), list):
            photo_player.on_session.append(self._on_photo_session)
        mirror_receiver = self.registry.mirror_receiver
        if mirror_receiver is not None and callable(getattr(mirror_receiver, "subscribe", None)):
            self._unsubscribe.append(mirror_receiver.subscribe(self._on_mirror_state))
        self._optional(mirror_receiver, "fill_landscape", self.settings["mirror.fill_landscape"])
        if self.registry.transfer_store is not None:
            with contextlib.suppress(Exception):
                removed = await self.registry.transfer_store.cleanup(startup=True)
                if removed:
                    LOG.info("Removed %d leftover transfer file(s)", removed)
        self._restore()
        await self.airplay.start()
        self.background.start()
        self.state = "ready"
        if self.registry.publishers:
            # Publishers diff each snapshot against the one before and never announce what their
            # first one holds, so that one is the receiver as it starts (a restored queue), taken
            # now: a change made before the first debounced round is then still a change.
            self._spawn(self._publish(self.snapshot(publisher())))
        self._spawn(self._sweeper(), loop=True)
        self._spawn(self._refresh_room(), loop=True)
        self._spawn(self._watch_text_input(), loop=True)
        self._spawn(self._watch_updates(), loop=True)
        LOG.info("Receiver ready (protocol %d, %d player(s))", PROTOCOL, len(self.registry.players))

    def hang_up(self) -> None:
        """Everyone who is connected is told that the receiver stops. The web server waits for its open
        connections when it closes, so this comes before that."""
        self._leaving = True
        for sub in list(self.subscribers):
            sub.close("shutdown")

    async def stop(self) -> None:
        if self.state == "stopped":
            return  # idempotent: a second stop has nothing left to do
        self.state = "stopped"
        await self.browser.close()
        for unsubscribe in self._unsubscribe:
            with contextlib.suppress(Exception):
                unsubscribe()
        self.hang_up()
        coordinator = self.registry.surface_coordinator
        if coordinator is not None:
            # end every guard without moving the focus; later surface closes have nothing to do
            self._tickets.clear()
            self._deferred_ticket = None
            self._stack_first = None
            try:
                await asyncio.wait_for(coordinator.close_all(), SURFACE_GUARD_TIMEOUT)
            except Exception as error:
                LOG.warning("Ending surface guards failed: %s", type(error).__name__)
        await self.airplay.close()
        for request in [r for r in self.requests.values() if "answer" in r]:
            self._resolve_request(request["request_id"], "canceled")  # somebody waits for it right now
        if self.mirror is not None:
            with contextlib.suppress(Exception):
                await self._stop_mirror()
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(BaseException):
                await task
        # Players own child processes (the direct player's mpv runs in its own session): close them all.
        for player in list(self.registry.players.values()):
            try:
                await asyncio.wait_for(player.close(), CALL_TIMEOUT)
            except Exception as error:
                LOG.warning("Closing player %s failed: %s", getattr(player, "id", "?"), type(error).__name__)
        await self.sound.close()  # after every output of ours is closed
        for cid, connection in self.registry.connections.items():
            if connection is self.airplay.source:
                continue  # closed above, with its sessions
            close = getattr(connection, "close", None)  # optional: one that keeps a socket open
            if close is not None:
                try:
                    await asyncio.wait_for(close(), CALL_TIMEOUT)
                except Exception as error:
                    LOG.warning("Closing connection %s failed: %s", cid, type(error).__name__)
        self._persist()
        self.store.close()

    def _spawn(self, coro: Awaitable[Any], *, loop: bool = False) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        if not loop:
            self._work.add(task)

        def done(t: asyncio.Task[Any]) -> None:
            self._tasks.discard(t)
            self._work.discard(t)
            if not t.cancelled() and t.exception() is not None:
                error = t.exception()
                LOG.error("Background task failed: %s", type(error).__name__, exc_info=error)

        task.add_done_callback(done)
        return task

    async def idle(self, timeout: float = 10.0) -> None:  # noqa: ASYNC109
        """Wait until no finite background work is running (tests and fixture loading)."""
        deadline = asyncio.get_running_loop().time() + timeout
        while self._work and asyncio.get_running_loop().time() < deadline:
            await asyncio.wait(list(self._work), timeout=0.05)

    def _persist(self) -> None:
        self.store.put("queue", self.queue)
        self.store.put("now", self.now)
        self.store.put("art", self.art.export())

    def _restore(self) -> None:
        now = self.clock.time()
        self.queue = [i for i in (self.store.get("queue") or []) if isinstance(i, dict)]
        previous = self.store.get("now")
        for cmd in self.store.commands_with_status("awaiting_approval"):
            item = cmd.get("item")
            if cmd.get("effective") == "ask" and item and cmd.get("request_id"):
                if cmd["expires"] > now:
                    self.requests[cmd["request_id"]] = self._request_from(cmd, item)
                else:
                    self._set_status(
                        cmd, "expired", {"code": "expired", "message": "Nobody answered on the TV"}
                    )
            else:
                self._set_status(cmd, "expired", {"code": "expired", "message": "The receiver restarted"})
        for cmd in self.store.commands_with_status(*ACTIVE_STATUSES):
            item = cmd["item"]
            if item["player"]["id"] == self.airplay.id:
                self._set_status(cmd, "ended", {"code": "ended", "message": "The receiver restarted"})
            elif (previous and previous.get("item_id") == item["item_id"]) or cmd.get("opened"):
                # never resend: ask the player what it shows
                self.uncertain[item["item_id"]] = item
                self._spawn(self._reconcile(item, after_restart=True))
            else:
                self._set_status(cmd, "failed", {"code": "internal", "message": "The receiver restarted"})
        for request in self.requests.values():
            self._open_surface("incoming_cast", request["request_id"], launch=False)

    # ================================================================================================
    # events and snapshots
    # ================================================================================================

    def _emit(self, event: str, build: Callable[[Principal], Any], *, owner_only: bool = False) -> None:
        self.revision += 1
        for sub in list(self.subscribers):
            viewer = sub.principal
            data = HIDE if owner_only and not viewer.is_owner else build(viewer)
            if data is HIDE:
                sub.push({"type": "event", "revision": self.revision, "event": "revision", "data": {}})
            else:
                sub.push({"type": "event", "revision": self.revision, "event": event, "data": data})
        self._schedule_publish()

    def emit_now_playing(self) -> None:
        self._emit("now_playing", self._view_now)

    def emit_queue(self, *, changed: bool = True) -> None:
        if changed:
            self.queue_revision = self.revision + 1
            self._persist()
        self._emit("queue", self._view_queue)

    def emit_command(self, cmd: dict[str, Any]) -> None:
        key = cmd["sender_key"]
        data = {
            "command_id": cmd["command_id"],
            "status": cmd["status"],
            "detail": cmd.get("detail"),
            "item_id": cmd.get("item_id"),
        }
        self._emit("command", lambda v: data if (v.is_owner or v.key == key) and not v.publisher else HIDE)

    def _view_now(self, viewer: Principal) -> Any:
        if self.now is None:
            return None
        return view_item(self.now, viewer, playing=True)

    def _paused_reason(self) -> str | None:
        if self.now is not None and self.now["status"] == "ready":
            return "awaiting_person"
        return self.paused_reason

    def _view_queue(self, viewer: Principal) -> dict[str, Any]:
        senders = {i["sender_key"] for i in self.queue}
        return {
            "items": [view_item(i, viewer) for i in self.queue],
            "contributors": len(senders),
            "paused_reason": self._paused_reason(),
            "revision": self.queue_revision,
        }

    def _view_receiver(self, viewer: Principal) -> dict[str, Any]:
        out = {
            "state": self.state,
            "browser_origin": self.settings["browser.origin"],
            "airplay": self.airplay.view(),
            "cec": dict(self.room),
        }
        if viewer.role == "guest":
            out["airplay"] = {"enabled": False, "reachable": False, "name": None}
            out["cec"] = {"connected": False, "tv_power": "unknown", "active_source": False}
        return out

    def snapshot(self, viewer: Principal) -> dict[str, Any]:
        requests = [
            r for r in (view_request(self._request_wire(q), viewer) for q in self.requests.values()) if r
        ]
        transfers = [
            t["info"] for t in self.transfers.values() if viewer.is_owner or (t["owner"] == viewer.key)
        ]
        out: dict[str, Any] = {
            "type": "snapshot",
            "protocol": PROTOCOL,
            "session_id": self.session_id,
            "revision": self.revision,
            "tv": {"id": self.identity.tv_id, "name": self.settings["tv.name"], "version": __version__},
            "clock": iso(self.clock.time()),
            "receiver": self._view_receiver(viewer),
            "now_playing": self._view_now(viewer),
            "queue": self._view_queue(viewer),
            "requests": requests,
            "photos": view_photos(self.photos, viewer),
            "mirror": view_mirror(self.mirror, viewer) if viewer.role != "guest" else None,
            "transfers": [] if viewer.publisher else transfers,
        }
        text_input = self._view_text_input(viewer)
        if text_input is not HIDE:
            out["text_input"] = text_input
        if viewer.is_owner:
            out.update(self._owner_extras())
        out["you"] = view_you(viewer)
        return out

    def _owner_extras(self) -> dict[str, Any]:
        offer = self.pairing.current_offer()
        return {
            "pairing": {
                "offer": self._offer_wire(offer) if offer else None,
                "requests": [r.public() for r in self.pairing.pending()],
            },
            "guest": {
                "invite": self.guests.public(self.settings["browser.origin"]),
                "sessions": self.guests.sessions(),
            },
            "surface": self._top_surface(),
            "match": self._match_wire(),
            "recovery": self.recovery,
            "airplay_pin": self.airplay.pin_wire(),
            "devices": self.devices_list(),
            "settings": self.settings.all(),
            "history": self._history_rows(None)[:50] if self.settings["history.enabled"] else [],
            "update": self.updates.view(),
            "browser": self.browser.view(),
            "sound": self.sound.view(),
        }

    def subscribe(self, principal: Principal, kind: str) -> tuple[Subscriber, dict[str, Any]]:
        sub = Subscriber(principal, kind)
        if self._mirror_watch is not None and self._mirrors(sub) and not self._mirror_connected():
            LOG.info("Mirroring %s: the phone's control connection is back", self.mirror["mirror_id"])
        self.subscribers.add(sub)
        return sub, self.snapshot(principal)

    def unsubscribe(self, sub: Subscriber, lost: str | None = None) -> None:
        """``lost``: the connection broke off, nobody closed it; how, for the log."""
        self.subscribers.discard(sub)
        sub.close("closed")
        if self._mirrors(sub) and not self._mirror_connected():
            self._mirror_left(sub.close_reason, lost)
        if sub.kind == "ws" and not any(
            s.principal.key == sub.principal.key and s.kind == "ws" for s in self.subscribers
        ):
            for request in [r for r in self.requests.values() if "answer" in r]:
                if request["sender_key"] == sub.principal.key:
                    self._resolve_request(request["request_id"], "canceled")
        if sub.tv_app and not any(s.tv_app for s in self.subscribers):
            self._release_surface_guards()
            self._tv_app_left()
        self.background.tv_changed()

    def _close_principal(self, key: str, reason: str) -> None:
        for sub in list(self.subscribers):
            if sub.principal.key == key:
                sub.push(
                    {
                        "type": "event",
                        "revision": self.revision,
                        "event": "revoked",
                        "data": {"reason": reason},
                    }
                )
                sub.close(reason)
                self.subscribers.discard(sub)

    def _end_transfers(self, key: str) -> None:
        """A session ended: drop its unqueued transfers (optional ``TransferStore.end_owner``)."""
        store = self.registry.transfer_store
        queued = {q["media"]["ref"]["transfer_id"] for q in self.queue if q["media"]["type"] == "file"}
        mine = [t for t, e in self.transfers.items() if e["owner"] == key]
        for transfer_id in mine:
            entry = self.transfers[transfer_id]
            if transfer_id not in queued and entry["info"]["state"] not in ("receiving", "validating"):
                # finished, failed or canceled and not waiting in the queue: nothing will play it
                del self.transfers[transfer_id]
                if store is not None:
                    self._spawn(self._quiet(store.release(transfer_id)))
        # A file already in the queue still plays; otherwise let the store sweep the whole session.
        if not queued & set(mine):
            self._optional(store, "end_owner", key)

    def _schedule_publish(self) -> None:
        if not self.registry.publishers or self._publish_handle is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def fire() -> None:
            self._publish_handle = None
            self._spawn(self._publish())

        self._publish_handle = loop.call_later(0.2, fire)

    async def _publish(self, snapshot: dict[str, Any] | None = None) -> None:
        # One round at a time: publishers compare each snapshot with the one before, so a slow
        # publisher must not let a newer snapshot overtake an older one further down the list.
        async with self._publish_order:
            if snapshot is None:
                snapshot = self.snapshot(publisher())
            for target in list(self.registry.publishers):
                try:
                    await asyncio.wait_for(target.publish(snapshot), CALL_TIMEOUT)
                except Exception as error:
                    LOG.warning("A state publisher failed: %s", type(error).__name__)

    # ================================================================================================
    # surfaces (T05, T08, T12, T17, T20 over another app)
    # ================================================================================================

    def _top_surface(self) -> dict[str, str] | None:
        if not self.surfaces:
            return None
        return dict(min(self.surfaces, key=lambda s: SURFACE_ORDER.index(s["kind"])))

    def _open_surface(self, kind: str, ident: str, *, launch: bool = True) -> None:
        new = not any(s["kind"] == kind and s["id"] == ident for s in self.surfaces)
        if new:
            self.surfaces.append({"kind": kind, "id": ident})
        if not launch:
            self._no_launch.add((kind, ident))

        def emit_open() -> None:
            top = self._top_surface()
            self._emit(
                "surface", lambda v: {"surface": top, "opened": {"kind": kind, "id": ident}}, owner_only=True
            )
            if launch and not any(s.tv_app for s in self.subscribers):
                self._spawn(self._launch(kind))

        coordinator = self.registry.surface_coordinator
        if coordinator is None or not new:
            emit_open()
            return
        # The focus guard must exist before the TV app takes the keyboard: open it, then emit.
        key = (kind, ident)
        if not self._tickets and self._deferred_ticket is None:
            self._stack_first = key

        async def opening() -> Any:
            try:
                ticket = await asyncio.wait_for(coordinator.opening(kind), SURFACE_GUARD_TIMEOUT)
            except Exception as error:
                LOG.warning("Surface guard for %s failed: %s", kind, type(error).__name__)
                ticket = None
            if any(s["kind"] == kind and s["id"] == ident for s in self.surfaces):
                emit_open()
            return ticket

        self._tickets[key] = self._spawn(opening())

    def _close_surface(self, kind: str, ident: str, *, restore_focus: bool = True) -> None:
        """``restore_focus=False`` when the answer starts something on the TV (Play now, a chosen
        match, a recovery that opens a player): the new application keeps the focus."""
        before = len(self.surfaces)
        self._no_launch.discard((kind, ident))
        self.surfaces = [s for s in self.surfaces if not (s["kind"] == kind and s["id"] == ident)]
        if len(self.surfaces) != before:
            top = self._top_surface()
            self._emit(
                "surface", lambda v: {"surface": top, "closed": {"kind": kind, "id": ident}}, owner_only=True
            )
        coordinator = self.registry.surface_coordinator
        key = (kind, ident)
        task = self._tickets.pop(key, None)
        if coordinator is None or task is None:
            return
        if key == self._stack_first and self._tickets:
            self._deferred_ticket = task  # the first ticket knows the app to return to: close it last
            return
        last = not self._tickets
        first = self._deferred_ticket if last else None
        if last:
            self._deferred_ticket = None
            self._stack_first = None
        self._spawn(self._close_tickets(coordinator, task, first, last and restore_focus))

    async def _close_tickets(self, coordinator: Any, task: Any, first: Any, restore: bool) -> None:
        """Close ``task``'s ticket; when the stack is now empty, the first ticket gets ``restore``."""
        with contextlib.suppress(BaseException):
            ticket = await task
            if first is None:
                if ticket is not None:
                    await asyncio.wait_for(coordinator.closed(ticket, restore_focus=restore), FOCUS_TIMEOUT)
                return
            if ticket is not None:
                await asyncio.wait_for(coordinator.closed(ticket, restore_focus=False), FOCUS_TIMEOUT)
            first_ticket = await first
            if first_ticket is not None:
                await asyncio.wait_for(coordinator.closed(first_ticket, restore_focus=restore), FOCUS_TIMEOUT)

    def _release_surface_guards(self) -> None:
        """The TV app went away with surfaces open: end every guard, focus back to the earlier app."""
        coordinator = self.registry.surface_coordinator
        if coordinator is None or not (self._tickets or self._deferred_ticket):
            return
        tasks = list(self._tickets.values())
        first = self._deferred_ticket or self._tickets.get(self._stack_first)  # type: ignore[arg-type]
        self._tickets.clear()
        self._deferred_ticket = None
        self._stack_first = None
        others = [t for t in tasks if t is not first]
        for task in others[:-1]:
            self._spawn(self._close_tickets(coordinator, task, None, False))
        if first is not None:
            last = others[-1] if others else None
            self._spawn(self._close_tickets(coordinator, last or first, first if last else None, True))

    async def _launch(self, kind: str) -> None:
        """Start the TV app as ``<tv_app_command> --surface <kind>`` (CONTRACT section 8). One that was
        started has ``LAUNCH_WAIT`` to connect before another one is."""
        if self.launch_tv_app is None:
            return
        now = self.clock.monotonic()
        if now - self._last_launch < LAUNCH_WAIT:
            self._launch_due = kind
            return
        self._last_launch, self._launch_due = now, None
        await self.launch_tv_app(kind)

    def _launch_again(self) -> None:
        """The TV app is needed and is not there: it left, or the one that was started never came."""
        wanted = [s["kind"] for s in self.surfaces if (s["kind"], s["id"]) not in self._no_launch]
        wanted.sort(key=SURFACE_ORDER.index)
        if self.now is not None and self.now["item_id"] == self._photos_due:
            wanted.append("photos")
        self._launch_due = None
        if wanted and not self._leaving and not any(s.tv_app for s in self.subscribers):
            self._spawn(self._launch(wanted[0]))

    def tv_app_here(self, sub: Subscriber) -> None:
        sub.tv_app = True
        self._photos_due = None
        self._tv_since, self._last_launch = self.clock.monotonic(), -1e9

    def _tv_app_left(self) -> None:
        now = self.clock.monotonic()
        if now - self._tv_since < TV_APP_TRUST:  # it cannot run: not one after the other
            self._last_launch = now
        self._launch_again()

    # ================================================================================================
    # authentication helpers
    # ================================================================================================

    def csrf(self, principal: Principal) -> str:
        return mac(self.secret, "csrf", principal.token_hash or principal.key)

    def authenticate(self, secret: str | None, transport: str) -> Principal | None:
        """A device token (native or browser) or a guest cookie (browser only)."""
        if not secret or len(secret) > 256:
            return None
        hashed = digest(secret)
        device = self.store.device_by_hash(hashed)
        if device is not None:
            if device.get("transport", "native") != transport:
                return None
            now = self.clock.time()
            if now - (device.get("last_seen") or 0) > 30:
                device["last_seen"] = now
                self.store.save_device(device)
            return Principal(
                "device",
                device["device_id"],
                device["name"],
                device_permissions(device.get("permissions")),
                private_session=bool(device.get("private_session")),
                device_name=device.get("device_name"),
                platform=device.get("platform"),
                transport=transport,
                token_hash=hashed,
            )
        if transport != "browser":
            return None
        guest = self.guests.authenticate(secret)
        if guest is None:
            return None
        return Principal(
            "guest",
            guest["guest_id"],
            guest["name"],
            {},
            private_session=bool(guest.get("private_session")),
            transport="browser",
            token_hash=hashed,
            expires=guest["expires"],
        )

    def owner(self) -> Principal:
        return owner(self.settings["tv.name"])

    # ================================================================================================
    # info, session, pairing
    # ================================================================================================

    def info(self) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL,
            "tv_id": self.identity.tv_id,
            "name": self.settings["tv.name"],
            "version": __version__,
            "pairing": "available" if self.pairing.current_offer() else "closed",
            "browser_origin": self.settings["browser.origin"],
            "pin": self.identity.pin,
            "shortcut_url": self.settings["shortcut.url"],
            "artwork": None,  # never what is playing: this answer needs no sign-in
            "android_apk": self.webapp.apk.info() if self.webapp.apk else None,
            "airplay": self._airplay_status(),
            "capabilities": self._capabilities(),
        }

    def _capabilities(self) -> dict[str, Any]:
        """What this receiver can do beyond protocol 1's first release (CONTRACT section 10): a phone
        must know before it asks. An absent key means an older receiver."""
        describe = getattr(self.registry.mirror_receiver, "capabilities", None)
        return {
            "mirror": describe() if callable(describe) else None,
            "command_progress": True,
            "player_availability": True,
        }

    def _airplay_status(self) -> dict[str, Any]:
        """What anyone may ask before signing in: nothing about who uses it."""
        view = self.airplay.view()
        view["name"] = view["name"] if view["enabled"] else None
        return {k: v for k, v in view.items() if k not in ("password_set", "active", "health")}

    def session_info(self, p: Principal) -> dict[str, Any]:
        out: dict[str, Any] = {
            "role": p.role,
            "name": p.name,
            "permissions": {} if p.role != "device" else dict(p.permissions),
            "private_session": p.private_session,
            "csrf": self.csrf(p),
        }
        if p.role == "device":
            out["device_id"] = p.id
        elif p.role == "guest":
            out["guest_id"] = p.id
            out["expires_at"] = iso(p.expires)
        return out

    def _offer_wire(self, offer: Any) -> dict[str, Any]:
        origin = self.settings["browser.origin"]
        base = origin or f"https://{IDENTITY_HOST}:{self.native_port}"
        qr = f"{base}/pair#v=1&tv={self.identity.tv_id}&pin={self.identity.pin}&o={offer.token}"
        return {
            "code": format_code(offer.code),
            "created_at": iso(offer.created),
            "expires_at": iso(offer.expires),
            "qr": qr,
            "pin": self.identity.pin,
        }

    def pairing_offer(self) -> dict[str, Any]:
        offer = self.pairing.new_offer()
        wire = self._offer_wire(offer)
        self._emit("pairing_offer", lambda v: {"offer": wire}, owner_only=True)
        return wire

    def pairing_cancel_offer(self) -> None:
        self.pairing.withdraw()
        self._emit("pairing_offer", lambda v: {"offer": None}, owner_only=True)

    def pair_start(self, body: Any, *, address: str, transport: str) -> dict[str, Any]:
        schemas.validate("pair_start", body)
        offer_present = self.pairing.current_offer() is not None
        offer = self.pairing.redeem(address=address, code=body.get("code"), offer=body.get("offer"))
        if len(self.store.devices()) >= MAX_DEVICES:
            raise ApiError("conflict", "This TV already has 32 paired devices; remove one first")
        if transport == "native" and body.get("code") is not None:
            confirm = bound_confirm_code(offer.code, self.identity.pin, body["client_nonce"])
        else:
            confirm = format_code(offer.code)
        request = self.pairing.create_request(
            device_name=body["device_name"].strip(),
            platform=body["platform"],
            confirm_code=confirm,
            transport=transport,
        )
        LOG.info("Pairing request %s from a %s client", request.pairing_id, body["platform"])
        if offer_present:
            self._emit("pairing_offer", lambda v: {"offer": None}, owner_only=True)
        public = request.public()
        self._emit(
            "pairing_request",
            lambda v: {"pairing_id": request.pairing_id, "state": "pending", "request": public},
            owner_only=True,
        )
        self._open_surface("pairing_request", request.pairing_id)
        return {"pairing_id": request.pairing_id, "confirm_code": confirm, "expires_at": iso(request.expires)}

    def _pair_finished(self, request: Any) -> None:
        self._emit(
            "pairing_request",
            lambda v: {"pairing_id": request.pairing_id, "state": request.state, "request": None},
            owner_only=True,
        )
        self._close_surface("pairing_request", request.pairing_id)

    async def pair_wait(self, pairing_id: str, *, wait: float, transport: str) -> dict[str, Any]:
        request = self.pairing.get(pairing_id)
        if request.transport != transport:
            raise ApiError("forbidden", "Finish pairing where it started")
        if request.state == "pending" and wait > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(request.changed.wait(), min(wait, 25.0))
        out: dict[str, Any] = {"state": request.state}
        if request.state == "approved":
            out["device_id"] = request.device_id
            if not request.delivered and request.token:
                out["token"] = request.token
                request.delivered = True
                request.token = None
        return out

    def pair_cancel(self, pairing_id: str) -> dict[str, Any]:
        request = self.pairing.get(pairing_id)
        if self.pairing.finish(request, "canceled"):
            self._pair_finished(request)
        return {"state": request.state}

    def pair_decide(self, pairing_id: str, allow: bool) -> dict[str, Any]:
        request = self.pairing.get(pairing_id)
        if request.state != "pending":
            raise ApiError("conflict", f"This pairing request is already {request.state}")
        if allow:
            if len(self.store.devices()) >= MAX_DEVICES:
                raise ApiError("conflict", "This TV already has 32 paired devices; remove one first")
            secret = token(32)
            device = {
                "device_id": new_uuid(),
                "name": request.device_name,
                "device_name": request.device_name,
                "platform": request.platform,
                "transport": request.transport,
                "paired_at": self.clock.time(),
                "last_seen": None,
                "permissions": device_permissions(None),
                "private_session": False,
                "identity_generation": self.identity.generation,
            }
            self.store.save_device(device, digest(secret))
            request.device_id, request.token = device["device_id"], secret
            self.pairing.finish(request, "approved")
            LOG.info("Device %s paired", device["device_id"])
            self._emit_devices()
        else:
            self.pairing.finish(request, "declined")
            LOG.info("Pairing request %s declined", pairing_id)
        self._pair_finished(request)
        return {"state": request.state, "device_id": request.device_id}

    # -- devices ------------------------------------------------------------------------------------

    def devices_list(self) -> list[dict[str, Any]]:
        online = {s.principal.id for s in self.subscribers if s.principal.role == "device"}
        return [
            {
                "device_id": d["device_id"],
                "name": d["name"],
                "device_name": d.get("device_name"),
                "platform": d["platform"],
                "paired_at": iso(d.get("paired_at")),
                "last_seen": iso(d.get("last_seen")),
                "online": d["device_id"] in online,
                "permissions": device_permissions(d.get("permissions")),
            }
            for d in self.store.devices()
        ]

    def _emit_devices(self) -> None:
        devices = self.devices_list()
        self._emit("devices", lambda v: {"devices": devices}, owner_only=True)

    def set_permission(self, p: Principal, device_id: str, key: str, value: Any) -> dict[str, Any]:
        if not p.is_owner:  # a device can never change its own (or anyone's) permissions
            raise ApiError("forbidden", "Only the TV can change permissions")
        device = self.store.device(device_id)
        if device is None:
            raise ApiError("not_found", "Unknown device")
        schemas.PERMISSIONS.validate({key: value})
        permissions = device_permissions(device.get("permissions"))
        permissions[key] = value
        device["permissions"] = permissions
        self.store.save_device(device)
        for sub in self.subscribers:
            if sub.principal.key == f"device:{device_id}":
                sub.principal.permissions = dict(permissions)
        self._emit(
            "permissions", lambda v: {"permissions": permissions} if v.key == f"device:{device_id}" else HIDE
        )
        self._emit_devices()
        self.emit_queue(changed=False)
        return permissions

    def revoke(self, device_id: str, reason: str = "revoked") -> bool:
        if not self.store.delete_device(device_id):
            raise ApiError("not_found", "Unknown device")
        key = f"device:{device_id}"
        LOG.info("Device %s removed (%s)", device_id, reason)
        self._close_principal(key, reason)
        for request in [r for r in self.requests.values() if r["sender_key"] == key]:
            self._resolve_request(
                request["request_id"],
                "canceled",
                detail={"code": "revoked", "message": "The phone was removed"},
            )
        for tid, entry in list(self.transfers.items()):
            if entry["owner"] == key and entry["info"]["state"] in ("receiving", "validating"):
                self._spawn(self._cancel_transfer(tid))
        self._end_transfers(key)
        if self.mirror and self.mirror["sender_key"] == key:
            self._spawn(self._stop_mirror())
        self._emit_devices()
        return True

    def rotate_token(self, p: Principal) -> str:
        p.require_role("device")
        device = self.store.device(p.id or "")
        if device is None:
            raise ApiError("unauthorized", "Pair this phone again")
        secret = token(32)
        self.store.save_device(device, digest(secret))
        # sockets opened with the old token close; the phone reconnects with the new one
        self._close_principal(p.key, "token_rotated")
        LOG.info("Device %s rotated its token", p.id)
        return secret

    def sign_out(self, p: Principal) -> None:
        if p.role == "device":
            self.revoke(p.id or "", "signed_out")
        elif p.role == "guest":
            self._end_guest_sessions([{"guest_id": p.id}], "signed_out")

    def set_private(self, p: Principal, value: bool) -> dict[str, Any]:
        schemas.validate("session_private", {"private": value})
        if p.role == "device":
            device = self.store.device(p.id or "")
            if device is None:
                raise ApiError("unauthorized", "Pair this phone again")
            device["private_session"] = value
            self.store.save_device(device)
        elif p.role == "guest":
            for guest in self.store.guests():
                if guest["guest_id"] == p.id:
                    guest["private_session"] = value
                    self.store.save_guest(guest)
        else:
            raise ApiError("forbidden", "Not allowed")
        p.private_session = value
        for sub in self.subscribers:
            if sub.principal.key == p.key:
                sub.principal.private_session = value
        return {"private": value}

    # -- identity -----------------------------------------------------------------------------------

    def identity_renew(self) -> dict[str, Any]:
        self.identity.renew()
        if self.on_identity_changed:
            self.on_identity_changed()
        return {"pin": self.identity.pin, "not_after": iso_dt(self.identity.not_after)}

    def identity_rotate(self) -> dict[str, Any]:
        self.identity.rotate()
        if self.on_identity_changed:
            self.on_identity_changed()
        for device in self.store.devices():
            if device.get("transport", "native") == "native":
                self.revoke(device["device_id"], "identity_changed")
        self._emit("receiver", self._view_receiver)
        return {"pin": self.identity.pin, "not_after": iso_dt(self.identity.not_after)}

    # ================================================================================================
    # guests
    # ================================================================================================

    def guest_open(self) -> dict[str, Any]:
        self.guests.open()
        return self._emit_invite()

    def guest_extend(self) -> dict[str, Any]:
        self.guests.extend()
        return self._emit_invite()

    def guest_end(self) -> dict[str, Any]:
        self._end_guest_sessions(self.guests.end(), "guest_access_ended")
        return self._emit_invite()

    def _emit_invite(self) -> dict[str, Any]:
        invite = self.guests.public(self.settings["browser.origin"])
        sessions = self.guests.sessions()
        self._emit("guest_invite", lambda v: {"invite": invite, "sessions": sessions}, owner_only=True)
        return {"invite": invite, "sessions": sessions}

    def guest_join(self, body: Any, *, address: str) -> tuple[dict[str, Any], str]:
        schemas.validate("guest_join", body)
        self.pairing.limiter.hit("guest:" + address)
        if self.settings["guest.decision"] == "block":
            raise ApiError("forbidden", "This TV is not accepting guests")
        guest, secret = self.guests.join(body["invite"], body["name"])
        LOG.info("Guest %s joined", guest["guest_id"])
        self._emit_invite()
        return {"guest_id": guest["guest_id"], "expires_at": iso(guest["expires"])}, secret

    def _end_guest_sessions(self, guests: list[dict[str, Any]], reason: str) -> None:
        for guest in guests:
            key = f"guest:{guest['guest_id']}"
            self.guests.remove(guest["guest_id"])
            for request in [r for r in self.requests.values() if r["sender_key"] == key]:
                self._resolve_request(
                    request["request_id"],
                    "expired",
                    detail={"code": "expired", "message": "Guest access ended"},
                )
            self._close_principal(key, reason)
            self._end_transfers(key)

    # ================================================================================================
    # resolving (never plays, never changes the TV)
    # ================================================================================================

    async def _player_info(self, player_id: str) -> PlayerInfo | None:
        player = self.registry.players.get(player_id)
        if player is None:
            return None
        try:
            info = await asyncio.wait_for(player.info(), CALL_TIMEOUT)
        except Exception:
            info = PlayerInfo(
                player_id,
                self.player_infos.get(player_id, PlayerInfo(player_id, player_id, True, False, ())).name,
                True,
                False,
                (),
                note="The app did not answer",
            )
        previous = self.player_infos.get(player_id)
        self.player_infos[player_id] = info
        state = info.available().state
        if previous is None or previous.available().state != state:
            LOG.info("Player %s is %s", player_id, state)
        return info

    async def players_for(
        self, media_type: str, preferred: list[str] | None = None
    ) -> tuple[list[dict], list[str]]:
        notes: list[str] = []
        infos = [i for i in [await self._player_info(pid) for pid in self.registry.players] if i]
        compatible = [i for i in infos if media_type in i.media_types]
        order = list(preferred or [])
        compatible.sort(key=lambda i: order.index(i.id) if i.id in order else len(order))
        found = [(i, i.available(media_type)) for i in compatible]
        present = [(i, a) for i, a in found if a.state != "missing"]
        usable = [i.id for i, a in present if a.usable]
        default = self.settings.player_defaults().get(media_type)
        if default and default not in usable:
            notes.append("Your usual player for this is not available on this TV; choose another.")
            default = None
        if default is None and usable:
            # Never an app that cannot open it now: a closed one is started, an unreachable or
            # uncontrollable one is listed with the reason and used only when a person picks it.
            ready = [i.id for i, a in present if a.state == "ready"]
            default = next((pid for pid in usable if pid in order or pid in ready), usable[0])
        players = [
            {
                "id": i.id,
                "name": i.name,
                "verified": i.verified_playback,
                "default": i.id == default,
                "note": a.note or i.note or (None if a.usable else "The app is not reachable right now"),
                "availability": a.state,
                "reachable": a.usable,
                "code": a.code,
            }
            for i, a in present
        ]
        return players, notes

    @staticmethod
    def _blocked(players: list[dict[str, Any]]) -> Problem | None:
        """Why none of ``players`` can open it now; None when one can."""
        if not players:
            return Problem("player_missing", "No installed app on this TV can open this", ("mirror",))
        if any(pl["reachable"] for pl in players):
            return None
        return Problem(players[0]["code"], players[0]["note"], ("choose_player",))

    async def _resolve_url(self, url: str) -> tuple[Resolution, str]:
        """The resolution and the id of the resolver that gave it (``none`` when none claimed it).
        Logged at INFO without the link, titles or anything else from it."""
        started = time.monotonic()
        resolution, resolver_id = await self._resolve_url_once(url)
        problem = resolution.problem
        if self._may_log_resolve():
            LOG.info(
                "Link resolved by %s: %d candidate(s)%s, problem %s",
                resolver_id,
                len(resolution.candidates),
                " to choose from" if resolution.ambiguous else "",
                problem.code if problem else "none",
            )
            LOG.info("It was a %s, read in %.2f s", self._link_label(url), time.monotonic() - started)
        return resolution, resolver_id

    def _may_log_resolve(self) -> bool:
        minute = self.clock.monotonic() // 60
        if self._resolve_log[0] != minute:
            self._resolve_log = [minute, 0]
        self._resolve_log[1] += 1
        if self._resolve_log[1] == RESOLVE_LOG_LINES + 1:
            LOG.info("More links than usual: the rest of this minute is not logged")
        return self._resolve_log[1] <= RESOLVE_LOG_LINES

    def _link_label(self, url: str) -> str:
        """The service and kind of a link ("spotify track") from its resolver; never the link."""
        with contextlib.suppress(Exception):
            for resolver in self.registry.ordered_resolvers():
                if resolver.claims(url):
                    return str(resolver.label(url))[:40]
        return "link"

    async def _resolve_url_once(self, url: str) -> tuple[Resolution, str]:
        problem = url_problem(url)
        if problem:
            return Resolution(problem=Problem("invalid_url", problem)), "none"
        for resolver in self.registry.ordered_resolvers():
            resolver_id = str(getattr(resolver, "id", "?"))
            try:
                if not resolver.claims(url):
                    continue
                return await asyncio.wait_for(resolver.resolve(url, room=None), 20.0), resolver_id
            except TimeoutError:
                return Resolution(
                    problem=Problem("timeout", "Looking up the link took too long")
                ), resolver_id
            except Exception as error:
                LOG.warning("Resolver %s failed: %s", resolver_id, type(error).__name__)
                return Resolution(problem=Problem("internal", "The link could not be read")), resolver_id
        blocked = await self.registry.fetcher.check(url)
        if blocked is not None:
            return Resolution(problem=blocked), "none"
        return Resolution(
            problem=Problem("unsupported_media", "No player on this TV can open this link", ("mirror",))
        ), "none"

    async def resolve(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device", "guest", "integration")
        schemas.validate("resolve", body)
        source = body["input"]
        kind = source["kind"]
        resolver_id = kind
        if kind == "url":
            resolution, resolver_id = await self._resolve_url(source["url"])
        elif kind == "immich":
            p.require_role("owner", "device")
            p.require("private_albums", "This phone may not show private albums")
            resolution = await self._resolve_immich(source)
        elif kind == "transfer":
            p.require_role("owner", "device")
            resolution = self._resolve_transfer(p, source["transfer_id"])
        elif kind == "mirror":
            p.require_role("owner", "device")
            resolution = Resolution(problem=Problem("unsupported", "Start mirroring from the Mirror screen"))
        else:
            p.require_role("owner", "device")
            p.require("history", "This phone may not use history")
            resolution = self._resolve_history(p, source["history_id"])
        return await self._preview(p, resolution, resolver_id)

    async def _resolve_immich(self, source: dict[str, Any]) -> Resolution:
        photos = self.registry.photo_source
        if photos is None:
            return Resolution(problem=Problem("provider_unavailable", "Immich is not connected"))
        try:
            if source.get("album_id"):
                albums = {a.id: a for a in await asyncio.wait_for(photos.albums(), 10)}
                album = albums.get(source["album_id"])
                if album is None:
                    return Resolution(problem=Problem("no_match", "That album is not available"))
                ref: dict[str, Any] = {"album_id": album.id, "start_index": source.get("start_index") or 0}
                if source.get("live"):
                    ref["live"] = True
                if source.get("asset_ids"):
                    items = await asyncio.wait_for(photos.items(source["asset_ids"]), 10)
                    if len(items) != len(source["asset_ids"]):
                        return Resolution(problem=Problem("no_match", "Some photos are not available"))
                    if len(items) < album.count:  # a partial selection never follows the album live
                        media = Media(
                            "immich_assets",
                            {
                                "asset_ids": [i.asset_id for i in items],
                                "start_index": min(source.get("start_index") or 0, len(items) - 1),
                            },
                            title=album.title,
                            subtitle=f"{len(items)} items",
                            source="Immich",
                        )
                        return Resolution(candidates=[self._candidate(media, ("immich_viewer",))])
                media = Media(
                    "immich_album", ref, title=album.title, subtitle=f"{album.count} items", source="Immich"
                )
            else:
                ids = source.get("asset_ids") or []
                if not ids:
                    raise ApiError("invalid_request", "Choose at least one photo")
                items = await asyncio.wait_for(photos.items(ids), 10)
                if len(items) != len(ids):
                    return Resolution(problem=Problem("no_match", "Some photos are not available"))
                start = min(source.get("start_index") or 0, len(ids) - 1)
                media = Media(
                    "immich_assets",
                    {"asset_ids": list(ids), "start_index": start},
                    title="Photo" if len(ids) == 1 else f"{len(ids)} photos",
                    source="Immich",
                )
        except TimeoutError:
            return Resolution(problem=Problem("provider_unavailable", "Immich did not answer"))
        return Resolution(candidates=[self._candidate(media, ("immich_viewer",))])

    @staticmethod
    def _candidate(media: Media, players: tuple[str, ...]) -> Candidate:
        return Candidate(media=media, player_ids=players)

    def _resolve_transfer(self, p: Principal, transfer_id: str) -> Resolution:
        entry = self.transfers.get(transfer_id)
        if entry is None or (entry["owner"] != p.key and not p.is_owner):
            raise ApiError("not_found", "Unknown transfer")
        info = entry["info"]
        if info["state"] != "ready":
            return Resolution(problem=Problem("not_ready", "The file has not finished arriving"))
        mime = entry.get("mime") or ""
        kind = "Audio" if mime.startswith("audio/") else "Video" if mime.startswith("video/") else "File"
        media = Media("file", {"transfer_id": transfer_id}, title=info["name"], subtitle=kind, source="Phone")
        return Resolution(candidates=[self._candidate(media, ("direct",))])

    def _resolve_history(self, p: Principal, history_id: str) -> Resolution:
        row = self.store.history_row(history_id)
        if row is None or (not p.is_owner and row[2] != p.key):
            raise ApiError("not_found", "Unknown history entry")
        media = row[3]["media"]
        try:
            ref = validate_ref(media["type"], media["ref"])
        except MediaError:
            return Resolution(problem=Problem("expired", "This item can no longer be opened"))
        if ref.get("provider") == self.airplay.id:
            return Resolution(problem=Problem("unsupported", "Play this again from the iPhone with AirPlay"))
        return Resolution(
            candidates=[
                self._candidate(
                    Media(
                        media["type"],
                        ref,
                        media.get("title"),
                        media.get("subtitle"),
                        media.get("source"),
                        None,
                        media.get("duration"),
                        bool(media.get("live")),
                    ),
                    (),
                )
            ]
        )

    async def _preview(self, p: Principal, resolution: Resolution, resolver_id: str = "") -> dict[str, Any]:
        candidates_wire: list[dict[str, Any]] = []
        stored: list[dict[str, Any]] = []
        actions = allowed_actions(p, self.settings["guest.decision"])
        problem = resolution.problem
        blocked: list[Problem | None] = []
        kept: list[Candidate] = []
        found = list(resolution.candidates)[:50]
        for candidate in found:
            media = candidate.media
            try:
                ref = validate_ref(media.type, media.ref)
            except MediaError as error:
                LOG.warning("A resolver returned an invalid %s ref: %s", media.type, error)
                continue
            scope = "photos" if media.type in PHOTO_TYPES else "media"
            artwork = self.art.register("url", media.artwork_url, scope)
            wire = {
                "type": media.type,
                "ref": ref,
                "title": media.title,
                "subtitle": media.subtitle,
                "source": media.source,
                "artwork": artwork,
                "duration": media.duration,
                "live": media.live,
            }
            validate_media(wire)
            players, notes = await self.players_for(media.type, list(candidate.player_ids))
            block = self._blocked(players)
            if block is not None and media.type == "music_search" and candidate.notes:
                block = Problem(
                    "provider_unavailable", f"{candidate.notes[0]}. {block.message}", block.alternatives
                )
            if media.type == "music_search" and block is not None and len(found) > 1:
                continue  # a search that cannot be shown is no answer when there are real matches
            kept.append(candidate)
            blocked.append(block)
            start = (
                candidate.start_time if candidate.start_time is None or candidate.start_time >= 0 else None
            )
            if media.live:
                start = None  # never seek live media blindly
            candidates_wire.append(
                {
                    "media": wire,
                    "start_time": start,
                    "start_time_source": candidate.start_time_source if start else None,
                    "players": [
                        {k: v for k, v in pl.items() if k not in ("reachable", "code")} for pl in players
                    ],
                    "actions": actions if players else [],
                    "notes": [
                        SUBSTITUTE_NOTE if n == "substitute" else n
                        for n in candidate.notes
                        if n != CONFIRM_NOTE
                    ]
                    + notes,
                }
            )
            stored.append(
                {
                    "media": wire,
                    "start_time": start,
                    "players": [pl["id"] for pl in players],
                    "names": {pl["id"]: pl["name"] for pl in players},
                    "default": next((pl["id"] for pl in players if pl["default"]), None),
                    "availability": {pl["id"]: pl["availability"] for pl in players},
                    "blocked": _problem_dict(block),
                }
            )
        # A substitute (found on another service) or a match to confirm is never played without a
        # person choosing it. A search comes first only when it is trustworthy and plays nothing, so
        # the substitutes listed after it are extra choices, not a question.
        searching = bool(kept) and kept[0].media.type == "music_search" and not resolution.ambiguous
        substitute = not searching and any(
            "substitute" in c.notes or CONFIRM_NOTE in c.notes for c in resolution.candidates
        )
        if problem is None and not candidates_wire:
            problem = Problem("no_match", "Nothing on this TV matches that", ("find_in_stremio",))
        if problem is None and all(blocked):
            problem = blocked[0]
        preview_id = None
        if candidates_wire:
            preview_id = new_id("pv-")
            self.previews[preview_id] = {
                "key": p.key,
                "created": self.clock.time(),
                "candidates": stored,
                "resolver": resolver_id,
                "ambiguous": bool((resolution.ambiguous and len(stored) > 1) or substitute),
            }
            while len(self.previews) > 512:
                self.previews.popitem(last=False)
        return {
            "preview_id": preview_id,
            "candidates": candidates_wire,
            "ambiguous": bool((resolution.ambiguous and len(candidates_wire) > 1) or substitute),
            "problem": _problem_dict(problem),
        }

    # ================================================================================================
    # commands
    # ================================================================================================

    def _cmd(self, command_id: str) -> dict[str, Any]:
        row = self.store.command(command_id)
        if row is None:
            raise ApiError("not_found", "Unknown command")
        return row[2]

    def _save_cmd(self, cmd: dict[str, Any]) -> None:
        self.store.update_command(cmd["command_id"], cmd, self.clock.time())

    def _set_status(self, cmd: dict[str, Any], status: str, detail: dict[str, Any] | None = None) -> None:
        assert status in STATUSES
        phase = (detail or {}).get("phase")
        if cmd["status"] != status or phase:
            LOG.info("Command %s: %s%s", cmd["command_id"], status, f", {phase}" if phase else "")
        cmd["status"] = status
        # every transition states its own detail, so an earlier phase is never left standing
        cmd["detail"] = detail
        self._save_cmd(cmd)
        self.emit_command(cmd)

    def _progress(self, cmd: dict[str, Any], item: dict[str, Any], phase: str) -> None:
        """``opening``: accepted, nothing observed on the TV yet."""
        name = item["player"]["name"]
        message = {
            "resolving": f"Checking {name}",
            "opening_app": f"Opening {name}",
            "searching": f"Searching in {name}",
        }[phase]
        detail = cmd.get("detail") or {}
        if detail.get("code") != "not_saved":
            detail = {"code": phase, "message": message}
        self._set_status(cmd, "opening", {**detail, "phase": phase, **_player_of(item)})

    def _observed(self, cmd: dict[str, Any], item: dict[str, Any], status: str) -> dict[str, Any] | None:
        """The detail for a status the player itself reported, with what is on the screen."""
        name, shown = item["player"]["name"], cmd.get("shown")
        if status == "ready":
            message = {
                "search": f"{name} shows a search for this; choose what to play there",
                "now_playing": f"{name} shows what is playing",
                "app": f"{name} is open",
            }.get(shown or "item", f"{name} is showing this")
            detail = {"code": "shown", "message": message, "phase": "shown"}
        elif status in ("playing", "paused"):
            verb = "Playing" if status == "playing" else "Paused"
            detail = {"code": status, "message": f"{verb} in {name}", "phase": "playing"}
        else:
            phase = "shown" if shown else "opening_app"
            detail = {"code": "opening_app", "message": f"{name} is loading this", "phase": phase}
        if cmd.get("saved") is False:
            detail.update(code="not_saved", message="Used once; this phone may not change defaults")
        detail.update(_player_of(item))
        if shown:
            detail["shown"] = shown
        if cmd.get("partial"):
            detail.update(message=cmd["partial"]["message"], partial=cmd["partial"])
        return detail

    def _result(self, cmd: dict[str, Any]) -> dict[str, Any]:
        return {
            "command_id": cmd["command_id"],
            "status": cmd["status"],
            "item_id": cmd.get("item_id"),
            "request_id": cmd.get("request_id"),
            "revision": self.revision,
            "detail": cmd.get("detail"),
        }

    def command_status(self, p: Principal, command_id: str) -> dict[str, Any]:
        row = self.store.command(command_id)
        if row is None or (not p.is_owner and row[1] != p.key):
            raise ApiError("not_found", "Unknown command")
        cmd = row[2]
        if cmd["status"] == "opening" and cmd.get("item_id") in self.uncertain:
            cmd = dict(
                cmd, detail=cmd.get("detail") or {"code": "uncertain", "message": "Checking with the TV app"}
            )
        return self._result(cmd)

    def command_show(self, p: Principal, command_id: str) -> dict[str, Any]:
        """Open the app's screen for what already plays, once more. Never plays anything again."""
        row = self.store.command(command_id)
        if row is None or (not p.is_owner and row[1] != p.key):
            raise ApiError("not_found", "Unknown command")
        cmd, item = row[2], self.now
        if item is None or item["command_id"] != command_id or item["status"] not in ACTIVE_STATUSES:
            raise ApiError(
                "conflict", f"This is no longer on the TV: {cmd['status']}", command=self._result(cmd)
            )
        if command_id not in self.showing:
            self.showing.add(command_id)
            cmd["partial"] = cmd["shown"] = None
            name = item["player"]["name"]
            detail = {"code": "opening_app", "message": f"Opening {name}", "phase": "opening_app"}
            self._set_status(cmd, item["status"], {**detail, **_player_of(item)})
            self._spawn(self._present(item))
        return self._result(self._cmd(command_id))

    async def _present(self, item: dict[str, Any]) -> None:
        """Bring the player's screen for ``item`` to the front and record whether that worked."""
        command_id, player = item["command_id"], self.registry.players.get(item["player"]["id"])
        self.showing.add(command_id)
        shown, code = None, "player_missing"
        try:
            if player is not None:
                screen = getattr(player, "show", None)
                result = await asyncio.wait_for(screen() if screen else player.focus(), OPEN_TIMEOUT)
                shown = ("now_playing" if screen else "app") if result.ok else None
                code = result.problem.code if result.problem else "internal"
        except TimeoutError:
            code = "timeout"
        except Exception as error:
            code = type(error).__name__
        finally:
            self.showing.discard(command_id)
        if self.now is not item:
            return
        cmd, name = self._cmd(command_id), item["player"]["name"]
        cmd["shown"], cmd["partial"] = shown, None
        if shown is None:
            LOG.warning(
                "Command %s: the %s screen was not opened: %s", command_id, item["player"]["id"], code
            )
            playing = "Music is playing, but " if item["status"] == "playing" else ""
            cmd["partial"] = {
                "code": "ui_not_opened",
                "message": f"{playing}{name} could not be opened.",
                "retry": "show",
            }
        self._set_status(cmd, item["status"], self._observed(cmd, item, item["status"]))

    async def _confirm_open(self, item: dict[str, Any]) -> None:
        """An accepted item that never says it plays: say what is known instead of waiting forever."""
        await asyncio.sleep(CONFIRM_TIMEOUT)
        if self.now is not item or item["status"] != "opening":
            return
        cmd, name = self._cmd(item["command_id"]), item["player"]["name"]
        LOG.info("Command %s: %s did not confirm playback", item["command_id"], item["player"]["id"])
        if cmd.get("shown"):
            item["status"], item["unconfirmed"] = "ready", True
            detail = self._observed(cmd, item, "ready") or {}
            detail["message"] = f"{name} shows this, but it has not started playing"
            self._set_status(cmd, "ready", detail)
            self.emit_now_playing()
            self.emit_queue(changed=False)
            return
        message = f"{name} accepted this but has not confirmed that it plays"
        self._set_status(cmd, "opening", {"code": "uncertain", "message": message, **_player_of(item)})

    async def _ask_controls(self, item: dict[str, Any]) -> None:
        """A player may say what it can do before it has answered the open, when the item is not current
        yet, and then nothing for long: photos do so until the next one. They could not be stopped."""
        try:
            player = self.registry.players[item["player"]["id"]]
            state = await asyncio.wait_for(player.state(), CALL_TIMEOUT)
        except Exception as error:
            LOG.info("%s did not say what it can do: %s", item["player"]["name"], type(error).__name__)
            return
        # What it said by itself meanwhile is newer.
        if self.now is item and not item["capabilities"] and state is not None:
            self._on_player_state(item["player"]["id"], state)

    def _idle(self) -> bool:
        return self.now is None or self.now["status"] in TERMINAL_STATUSES

    async def history_replay(self, p: Principal, history_id: Any, action: Any = "play_now") -> dict[str, Any]:
        """``history.replay`` on the local socket: re-resolve the stored (safe) ref like a phone's
        ``resolve {"kind":"history"}``, then the normal command path."""
        if not isinstance(history_id, str) or action not in ("play_now", "queue"):
            raise ApiError("invalid_request", "history_id and an action of play_now or queue are required")
        preview = await self.resolve(p, {"input": {"kind": "history", "history_id": history_id}})
        if preview["problem"] is not None or not preview["preview_id"]:
            problem = preview["problem"] or {"code": "no_match", "message": "This can no longer be played"}
            raise ApiError("unavailable", problem["message"], problem=problem)
        command = {
            "command_id": uuid.uuid4().hex,
            "tv_id": self.identity.tv_id,
            "preview_id": preview["preview_id"],
            "action": action,
        }
        return await self.submit(p, command)

    async def integration_submit(self, body: Any) -> dict[str, Any]:
        """``integration.submit`` on the local socket: resolve and submit in one step with the
        integration as the sender (``ask`` becomes a T05 request), deduplicated on ``command_id``."""
        schemas.validate("integration_submit", body)
        p = integration(body["source"])
        existing = self.store.command(body["command_id"])
        if existing is not None:
            if existing[1] != p.key:
                raise ApiError("conflict", "This command id was already used")
            return self.command_status(p, body["command_id"])
        preview = await self.resolve(p, {"input": body["input"]})
        if preview["problem"] is not None or not preview["preview_id"]:
            problem = preview["problem"] or {"code": "no_match", "message": "Nothing on this TV matches that"}
            raise ApiError("unavailable", problem["message"], problem=problem)
        command = {
            "command_id": body["command_id"],
            "tv_id": self.identity.tv_id,
            "preview_id": preview["preview_id"],
            "action": body["action"],
        }
        if body.get("start_time") is not None:
            command["start_time"] = body["start_time"]
        return await self.submit(p, command)

    async def submit(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device", "guest", "integration")
        schemas.validate("command", body)
        elsewhere: tuple[str, ...] = ()
        if self._idle() and (p.perm("interrupt") != "play_now" or body["action"] == "ask"):
            elsewhere = await self.sound.playing()  # a film started with the remote counts as well
        command_id = body["command_id"]
        fingerprint = digest(canonical(body) + "|" + p.key)
        existing = self.store.command(command_id)
        if existing is not None:
            if existing[0] != fingerprint:
                raise ApiError("conflict", "This command id was already used for a different request")
            return self._result(existing[2])
        if body["tv_id"] != self.identity.tv_id:
            raise ApiError("conflict", "This command is for another TV")
        preview = self.previews.get(body["preview_id"])
        if preview is None or preview["key"] != p.key:
            raise ApiError("expired", "The preview has expired; resolve the link again")
        if self.clock.time() - preview["created"] > self.config.preview_lifetime:
            raise ApiError("expired", "The preview has expired; resolve the link again")
        allowed = allowed_actions(p, self.settings["guest.decision"])
        action = body["action"]
        if action == "queue":
            if "queue" not in allowed:
                raise ApiError("forbidden", "You may not add to this TV's queue")
            effective = "queue"
        elif "play_now" in allowed and action == "play_now":
            effective = "play_now"
        elif "ask" in allowed or "play_now" in allowed:
            effective = "ask"
        else:
            raise ApiError(
                "forbidden",
                "You may only add to the queue on this TV"
                if "queue" in allowed
                else "This TV does not accept casts from you",
            )
        idle = self._idle() and self.mirror is None and not elsewhere
        if effective == "ask" and (p.is_owner or (p.role in ("device", "integration") and idle)):
            effective = "play_now"  # nothing to interrupt, or the TV itself
        index = body.get("candidate")
        candidates = preview["candidates"]
        if index is None:
            if preview["ambiguous"]:
                if effective == "queue":
                    raise ApiError("invalid_request", "Choose a match before adding it to the queue")
                effective = "match"
                index = 0
            else:
                index = 0
        if index >= len(candidates):
            raise ApiError("invalid_request", "No such candidate")
        candidate = candidates[index]
        if effective == "match" and not candidate["players"]:
            candidate = next((c for c in candidates if c["players"]), candidate)
        player_id = body.get("player") or candidate["default"]
        if player_id is None and effective == "match":
            player_id = next(iter(candidate["players"]), None)
        if player_id is None and effective == "queue":  # the queue waits for an app that is away
            waiting = candidate["availability"].items()
            player_id = next((pid for pid, state in waiting if state == "unreachable"), None)
        if player_id is None and candidate["blocked"]:
            raise ApiError("unavailable", candidate["blocked"]["message"], problem=candidate["blocked"])
        if player_id not in candidate["players"]:
            raise ApiError("invalid_request", "That player cannot open this on this TV")
        start_time = body.get("start_time", candidate["start_time"])
        if candidate["media"].get("live"):
            start_time = None
        private = bool(body.get("private") or p.private_session)
        item_id = new_id("i-")
        item = {
            "item_id": item_id,
            "command_id": command_id,
            "status": "queued",
            "media": candidate["media"],
            "player": {"id": player_id, "name": candidate["names"].get(player_id, player_id)},
            "sender": p.sender(),
            "sender_key": p.key,
            "added_at": iso(self.clock.time()),
            "start_time": start_time,
            "private": private,
            "detail": None,
            "wake": bool(p.perm("wake")),
            "attempt": 0,
            # whether a film that nobody cast has to end first, when this waits in the queue
            "asks": not p.is_owner and p.perm("interrupt") != "play_now",
        }
        if item["media"]["type"] == "file":
            entry = self.transfers.get(item["media"]["ref"]["transfer_id"])
            if entry is None or (entry["owner"] != p.key and not p.is_owner):
                raise ApiError("not_found", "The file is no longer on the TV")
        now = self.clock.time()
        cmd = {
            "command_id": command_id,
            "tv_id": body["tv_id"],
            "sender_key": p.key,
            "sender": p.sender(),
            "action": action,
            "effective": effective,
            "status": "queued",
            "item_id": item_id,
            "request_id": None,
            "detail": None,
            "private": private,
            "created": now,
            "opened": False,
            "item": item,
            "candidates": candidates if effective == "match" else None,
            "expires": None,
            "elsewhere": elsewhere[0] if elsewhere else None,
        }
        # The id was checked above with no await since, so this insert always succeeds.
        self.store.insert_command(command_id, fingerprint, p.key, cmd, now)
        LOG.info(
            "Command %s from %s: %s, %s from %s for %s (%s)",
            command_id,
            p.role,
            effective,
            item["media"]["type"],
            preview.get("resolver") or "?",
            player_id,
            candidate["availability"][player_id],
        )
        if body.get("remember_player") and body.get("player"):
            if p.is_owner or p.perm("interrupt") == "play_now":
                self.settings.set(f"players.default.{item['media']['type']}", body["player"])
            else:
                cmd["saved"] = False
                cmd["detail"] = {
                    "code": "not_saved",
                    "message": "Used once; this phone may not change defaults",
                }
        if effective == "queue":
            self._enqueue(item, cmd)
        elif effective == "ask":
            self._ask(item, cmd)
        elif effective == "match":
            self._ask_match(item, cmd, preview)
        else:
            self._progress(cmd, item, "resolving")
            self.paused_reason = None
            self._spawn(self._play(item, approved=p.is_owner))
        return self._result(cmd)

    def _enqueue(self, item: dict[str, Any], cmd: dict[str, Any]) -> None:
        item["status"] = "queued"
        item["detail"] = None
        self.queue.append(item)
        cmd["item"] = item
        store = self.registry.transfer_store
        if item["media"]["type"] == "file":
            # a queued file outlives the store's default ready lifetime until it plays
            self._optional(store, "extend", item["media"]["ref"]["transfer_id"], 24 * 3600.0)
        detail = cmd.get("detail")
        self._set_status(cmd, "queued", detail if detail and detail.get("code") == "not_saved" else None)
        self.emit_queue()
        self._kick()

    def _request_from(self, cmd: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        return {
            "request_id": cmd["request_id"],
            "command_id": cmd["command_id"],
            "sender": cmd["sender"],
            "sender_key": cmd["sender_key"],
            "media": item["media"],
            "player": item["player"],
            "will_pause": self._will_pause(cmd.get("elsewhere")),
            "created_at": iso(cmd["created"]),
            "expires_at": iso(cmd["expires"]),
            "expires": cmd["expires"],
            "default_action": "queue",
            "item": item,
        }

    def _will_pause(self, elsewhere: str | None) -> str | None:
        mirror, idle = self.mirror, self._idle()
        if mirror is not None and mirror["kind"] == "webrtc" and (idle or not mirror.get("background")):
            return "a phone’s screen"  # not whose: the phone that asks reads this too
        if self.now is not None and self.now["status"] in ACTIVE_STATUSES:
            return "something private" if self.now.get("private") else self.now["media"].get("title")
        return elsewhere

    @staticmethod
    def _request_wire(request: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in request.items() if k not in ("item", "expires", "answer")}

    def _ask(self, item: dict[str, Any], cmd: dict[str, Any]) -> None:
        cmd["request_id"] = new_id("r-")
        cmd["expires"] = self.clock.time() + self.config.ask_timeout
        request = self._request_from(cmd, item)
        self._set_status(cmd, "awaiting_approval")
        self._open_request(request)

    async def ask_person(
        self,
        sender: dict[str, Any],
        key: str,
        media: dict[str, Any],
        *,
        command_id: str,
        elsewhere: tuple[str, ...],
        timeout: float,  # noqa: ASYNC109 - the sweeper ends it, as every request
        note: str | None = None,
    ) -> str:
        """Ask at the TV (T05) about something that is not a command and cannot wait in the queue.
        The outcome, as for ``_resolve_request``: play_now, declined, expired or canceled."""
        now = self.clock.time()
        answer: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._open_request(
            {
                "request_id": new_id("r-"),
                "command_id": command_id,
                "sender": sender,
                "sender_key": key,
                "media": media,
                "player": None,
                "will_pause": self._will_pause(elsewhere[0] if elsewhere else None),
                "created_at": iso(now),
                "expires_at": iso(now + timeout),
                "expires": now + timeout,
                "default_action": "decline",
                "note": note,
                "answer": answer,
            }
        )
        return await answer

    def _open_request(self, request: dict[str, Any]) -> None:
        self.requests[request["request_id"]] = request
        wire = self._request_wire(request)
        self._emit(
            "request",
            lambda v: (
                {"request_id": request["request_id"], "state": "pending", "request": view_request(wire, v)}
                if (v.is_owner or v.key == request["sender_key"])
                else HIDE
            ),
        )
        self._open_surface("incoming_cast", request["request_id"])

    def _resolve_request(
        self, request_id: str, outcome: str, *, detail: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Exactly one of play_now, queue, decline, cancel, expire, to-queue wins (no await inside)."""
        request = self.requests.get(request_id)
        if request is None:
            raise ApiError("conflict", "This request was already answered")
        answer = request.get("answer")
        if answer is not None and outcome == "queue":
            raise ApiError("invalid_request", "This cannot wait in the queue")
        del self.requests[request_id]
        state = {
            "play_now": "opening",
            "queue": "queued",
            "declined": "declined",
            "canceled": "canceled",
            "expired": "expired",
        }[outcome]
        LOG.info("Request %s resolved: %s", request_id, outcome)
        if answer is not None:
            if not answer.done():  # else whoever asked is gone
                answer.set_result(outcome)
            result = {
                "command_id": request["command_id"],
                "status": state,
                "item_id": None,
                "request_id": request_id,
                "revision": self.revision,
            }
        else:
            cmd, item = self._cmd(request["command_id"]), request["item"]
            if outcome == "play_now":
                self._progress(cmd, item, "resolving")
                self.paused_reason = None
                self._spawn(self._play(item, approved=True))
            elif outcome == "queue":
                self._enqueue(item, cmd)
            else:
                self._set_status(cmd, state, detail)
        key = request["sender_key"]
        self._emit(
            "request",
            lambda v: (
                {"request_id": request_id, "state": state, "request": None}
                if (v.is_owner or v.key == key)
                else HIDE
            ),
        )
        self._close_surface("incoming_cast", request_id, restore_focus=outcome != "play_now")
        return self._result(cmd) if answer is None else result

    def decide_request(self, p: Principal, request_id: str, decision: str) -> dict[str, Any]:
        if not p.is_owner:
            raise ApiError("forbidden", "Only the TV can decide")
        outcome = {"play_now": "play_now", "queue": "queue", "decline": "declined"}.get(decision)
        if outcome is None:
            raise ApiError("invalid_request", "decision must be play_now, queue or decline")
        return self._resolve_request(request_id, outcome)

    def cancel_command(self, p: Principal, command_id: str) -> dict[str, Any]:
        row = self.store.command(command_id)
        if row is None or (not p.is_owner and row[1] != p.key):
            raise ApiError("not_found", "Unknown command")
        cmd = row[2]
        if cmd["status"] == "awaiting_approval":
            if cmd.get("request_id") in self.requests:
                return self._resolve_request(cmd["request_id"], "canceled")
            if self.match and self.match["command_id"] == command_id:
                return self._finish_match("canceled")
        if cmd["status"] == "queued":
            for item in self.queue:
                if item["command_id"] == command_id:
                    self._remove_item(item, "canceled")
                    return self._result(self._cmd(command_id))
        if cmd["status"] == "canceled":
            return self._result(cmd)
        raise ApiError("conflict", f"The command is already {cmd['status']}", command=self._result(cmd))

    def command_to_queue(self, p: Principal, command_id: str) -> dict[str, Any]:
        row = self.store.command(command_id)
        if row is None or (not p.is_owner and row[1] != p.key):
            raise ApiError("not_found", "Unknown command")
        cmd = row[2]
        if cmd["status"] == "awaiting_approval" and cmd.get("request_id") in self.requests:
            return self._resolve_request(cmd["request_id"], "queue")
        if cmd["status"] == "queued":
            return self._result(cmd)
        raise ApiError("conflict", f"The command is already {cmd['status']}", command=self._result(cmd))

    # -- matches (T08) ------------------------------------------------------------------------------

    def _ask_match(self, item: dict[str, Any], cmd: dict[str, Any], preview: dict[str, Any]) -> None:
        if self.match is not None:
            self._finish_match("canceled")
        cmd["expires"] = self.clock.time() + self.config.match_timeout
        self.match = {
            "command_id": cmd["command_id"],
            "sender": cmd["sender"],
            "sender_key": cmd["sender_key"],
            "kind": item["media"]["type"],
            "expires": cmd["expires"],
            "reason": f"We found {len(preview['candidates'])} matches.",
            "item": item,
        }
        self._set_status(
            cmd, "awaiting_approval", {"code": "choose_match", "message": "Choose the right title on the TV"}
        )
        wire = self._match_wire()
        self._emit("match", lambda v: {"match": wire}, owner_only=True)
        self._open_surface("match", cmd["command_id"])

    def _match_wire(self) -> dict[str, Any] | None:
        if self.match is None:
            return None
        cmd = self._cmd(self.match["command_id"])
        return {
            "command_id": self.match["command_id"],
            "sender": self.match["sender"],
            "kind": self.match["kind"],
            "reason": self.match["reason"],
            "expires_at": iso(self.match["expires"]),
            "player": self.match["item"]["player"],
            "candidates": [
                {"index": i, "media": c["media"]} for i, c in enumerate(cmd.get("candidates") or [])
            ],
        }

    def _finish_match(self, status: str) -> dict[str, Any]:
        match, self.match = self.match, None
        assert match is not None
        cmd = self._cmd(match["command_id"])
        self._set_status(cmd, status, None)
        self._emit("match", lambda v: {"match": None}, owner_only=True)
        self._close_surface("match", match["command_id"])
        return self._result(cmd)

    def match_choose(self, p: Principal, command_id: str, candidate: int) -> dict[str, Any]:
        if not p.is_owner:
            raise ApiError("forbidden", "Only the TV can choose")
        if self.match is None or self.match["command_id"] != command_id:
            raise ApiError("conflict", "This choice was already made")
        cmd = self._cmd(command_id)
        candidates = cmd.get("candidates") or []
        if not isinstance(candidate, int) or not 0 <= candidate < len(candidates):
            raise ApiError("invalid_request", "No such candidate")
        chosen = candidates[candidate]
        item = self.match["item"]
        if chosen["default"] is None or item["player"]["id"] not in chosen["players"]:
            player_id = chosen["default"] or next(iter(chosen["players"]), None)
            if player_id is None:
                raise ApiError("unavailable", chosen["blocked"]["message"], problem=chosen["blocked"])
            item["player"] = {"id": player_id, "name": chosen["names"][player_id]}
        item["media"] = chosen["media"]
        item["start_time"] = chosen["start_time"]
        cmd["item"] = item
        self.match = None
        self._emit("match", lambda v: {"match": None}, owner_only=True)
        self._close_surface("match", command_id, restore_focus=False)
        self._progress(cmd, item, "resolving")
        self.paused_reason = None
        self._spawn(self._play(item, approved=True))
        return self._result(cmd)

    def match_cancel(self, p: Principal, command_id: str | None = None) -> dict[str, Any]:
        if not p.is_owner:
            raise ApiError("forbidden", "Only the TV can cancel this")
        if self.match is None or (command_id and self.match["command_id"] != command_id):
            raise ApiError("conflict", "Nothing to choose")
        return self._finish_match("canceled")

    # -- recovery (T20) -----------------------------------------------------------------------------

    def _show_recovery(self, item: dict[str, Any], problem: Problem) -> None:
        alternatives = [a for a in problem.alternatives if a in RECOVERY_ALTERNATIVES and a != "close"]
        if problem.code in ("player_missing", "player_unreachable") and "choose_player" not in alternatives:
            alternatives.append("choose_player")
        alternatives.append("close")
        preserved = None
        if self.now is not None and self.now["status"] in ACTIVE_STATUSES:
            preserved = "something private" if self.now.get("private") else self.now["media"].get("title")
        self.recovery = {
            "recovery_id": new_id("rc-"),
            "command_id": item["command_id"],
            "media": item["media"],
            "sender": item["sender"],
            "preserved": preserved,
            "problem": {"code": problem.code, "message": problem.message, "alternatives": alternatives},
        }
        recovery = self.recovery
        self._emit("recovery", lambda v: {"recovery": recovery}, owner_only=True)
        self._open_surface("recovery", recovery["recovery_id"])

    def recovery_choose(self, p: Principal, recovery_id: str, choice: str) -> dict[str, Any]:
        if not p.is_owner:
            raise ApiError("forbidden", "Only the TV can choose")
        if self.recovery is None or self.recovery["recovery_id"] != recovery_id:
            raise ApiError("conflict", "This was already closed")
        if choice not in self.recovery["problem"]["alternatives"]:
            raise ApiError("invalid_request", "That choice is not offered")
        recovery, self.recovery = self.recovery, None
        self._emit("recovery", lambda v: {"recovery": None}, owner_only=True)
        # every choice but "close" opens something (a retry, another player, Stremio, mirroring)
        self._close_surface("recovery", recovery_id, restore_focus=choice == "close")
        if choice == "retry" and recovery.get("command_id"):
            cmd = self._cmd(recovery["command_id"])
            if cmd["status"] == "failed":
                item = cmd["item"]
                item["attempt"] = int(item.get("attempt", 0)) + 1
                cmd["opened"] = False
                self._progress(cmd, item, "resolving")
                self._spawn(self._play(item, approved=True))
        return {"choice": choice, "media": recovery["media"]}

    # ================================================================================================
    # playing
    # ================================================================================================

    async def _maybe_wake(self, item: dict[str, Any], approved: bool) -> None:
        room = self.registry.room_control
        if room is None or not self.settings["cec.wake_and_switch"]:
            return
        if not (item.get("wake") or approved):
            return
        try:
            state = await asyncio.wait_for(room.state(), CALL_TIMEOUT)
            if state.tv_power == "on" and state.active_source:
                return
            result = await asyncio.wait_for(room.wake_and_select(), 15.0)
            if not result.ok:
                LOG.warning("Waking the TV failed: %s", result.problem and result.problem.code)
        except Exception as error:
            LOG.warning("Waking the TV failed: %s", type(error).__name__)

    def _local_path(self, item: dict[str, Any]) -> Any:
        if item["media"]["type"] != "file":
            return None
        entry = self.transfers.get(item["media"]["ref"]["transfer_id"])
        return entry and entry.get("path")

    def _takes_sound(self, item: dict[str, Any]) -> bool:
        """AirPlay, or a player of ours. The TV's other apps free the sound output by themselves:
        the bridge brings them to the front, and the app before them lets go when it loses it."""
        player = self.registry.players.get(item["player"]["id"])
        return item["player"]["id"] == self.airplay.id or bool(getattr(player, "makes_sound", False))

    def _sound_settled(self) -> None:
        """Give the sound output back once no cast plays, none is being opened and none follows."""
        waiting = any(self._takes_sound(i) for i in self.uncertain.values())
        if self._idle() and not (self._opening or self._advancing or waiting):
            self.sound.release("cast")

    async def _play(self, item: dict[str, Any], *, approved: bool = False) -> bool | None:
        """Open ``item``; True on success, None when uncertain, False on failure. Never opens twice."""
        self._opening += 1
        try:
            return await self._open_item(item, approved)
        finally:
            self._opening -= 1
            self._sound_settled()

    async def _open_item(self, item: dict[str, Any], approved: bool) -> bool | None:
        async with self._play_lock:
            cmd = self._cmd(item["command_id"])
            if cmd["status"] in TERMINAL_STATUSES or cmd.get("opened"):
                return False
            await self._maybe_wake(item, approved)
            info = await self._player_info(item["player"]["id"])
            available = info.available(item["media"]["type"]) if info else Availability("missing")
            if info is None or available.state == "missing":
                self._fail_open(
                    item,
                    cmd,
                    Problem("player_missing", "The app for this is not installed", ("choose_player",)),
                )
                return False
            if not available.usable:
                problem = Problem(available.code, available.note or f"{info.name} is not answering")
                self._fail_open(item, cmd, problem, wait=available.state == "unreachable")
                return False
            player = self.registry.players[item["player"]["id"]]
            cmd["opened"] = True  # persisted before the call: after a crash we reconcile, never resend
            # what it does to the item it finds playing (``_replaces``)
            cmd["opened_at"] = self.clock.time()
            cmd["from_queue"] = any(q["item_id"] == item["item_id"] for q in self.queue)
            cmd["shown"] = cmd["partial"] = None
            self._progress(
                cmd, item, "searching" if item["media"]["type"] == "music_search" else "opening_app"
            )
            attempt = int(item.get("attempt", 0))
            open_id = item["command_id"] if attempt == 0 else f"{item['command_id']}~{attempt}"
            media = Media(
                item["media"]["type"],
                item["media"]["ref"],
                item["media"].get("title"),
                item["media"].get("subtitle"),
                item["media"].get("source"),
                None,
                item["media"].get("duration"),
                bool(item["media"].get("live")),
            )
            request = OpenRequest(
                # room None: this TV's own music destination (no per-room targeting in version 1)
                open_id,
                media,
                item.get("start_time"),
                None,
                self._local_path(item),
            )
            if self._takes_sound(item):
                await self.sound.take("cast")
            # what this app opens from now on is meant to play
            self.given_up = {k: until for k, until in self.given_up.items() if k[0] != player.id}
            try:
                result = await asyncio.wait_for(player.open(request), OPEN_TIMEOUT)
            except TimeoutError:
                result = OpenResult(ok=False, status="opening", uncertain=True)
            except Exception as error:
                LOG.warning("Player %s failed to open: %s", player.id, type(error).__name__)
                result = OpenResult(ok=False, uncertain=True)
            if result.uncertain:
                LOG.info("Command %s: %s has not confirmed it yet", item["command_id"], player.id)
                item["item_key"] = result.item_key or media_key(media.type, media.ref)
                self.uncertain[item["item_id"]] = item
                self._set_status(cmd, "opening", {"code": "uncertain", "message": "Checking with the TV app"})
                self._spawn(self._reconcile(item))
                return None
            if not result.ok:
                self._fail_open(
                    item, cmd, result.problem or Problem("internal", "The app could not open this")
                )
                return False
            LOG.info("Command %s: %s opened it, %s", item["command_id"], player.id, result.status)
            cmd["shown"] = result.shown
            self._become_current(item, cmd, result.status, result.item_key, show_next=result.show_next)
            await self._over_mirror(item)
            return True

    def _fail_open(
        self, item: dict[str, Any], cmd: dict[str, Any], problem: Problem, *, wait: bool | None = None
    ) -> None:
        """``wait``: the app may come back, so a queued item waits for it (default: from the code)."""
        if wait is None:
            wait = problem.code == "player_unreachable"
        LOG.info("Command %s failed: %s (%s)", cmd["command_id"], problem.code, item["player"]["id"])
        detail = {"code": problem.code, "message": problem.message, **_player_of(item)}
        in_queue = any(q["item_id"] == item["item_id"] for q in self.queue)
        if in_queue:
            item["status"] = "failed"
            item["detail"] = detail
            if wait:
                item["status"] = "queued"
                cmd["opened"] = False
                self.paused_reason = "player_unavailable"
                self._set_status(cmd, "queued", detail)
            else:
                self._set_status(cmd, "failed", detail)
            self.emit_queue()
        else:
            self._set_status(cmd, "failed", detail)
        if problem.code in RECOVERABLE and not (in_queue and wait):
            self._show_recovery(item, problem)

    def _estimate_position(self, item: dict[str, Any]) -> float | None:
        position = item.get("position")
        if position is None:
            return None
        at = parse_iso(item.get("position_at")) or self.clock.time()
        return max(0.0, position + (self.clock.time() - at) * float(item.get("rate") or 0.0))

    def _become_current(
        self,
        item: dict[str, Any],
        cmd: dict[str, Any],
        status: str,
        item_key: str | None,
        *,
        show_next: bool = False,
    ) -> None:
        self.uncertain.pop(item["item_id"], None)
        previous = self.now
        self.queue = [q for q in self.queue if q["item_id"] != item["item_id"]]
        if (
            previous is not None
            and previous["item_id"] != item["item_id"]
            and previous["status"] in ACTIVE_STATUSES
        ):
            if self._replaces(previous, item, cmd):
                self._replace(previous, item)
            else:
                self._interrupt(previous, item)
        for other in list(self.uncertain.values()):  # asked for before, and its app has not answered yet
            if self._replaces(other, item, cmd):
                del self.uncertain[other["item_id"]]
                self.queue = [q for q in self.queue if q["item_id"] != other["item_id"]]
                self._replace(other, item, opened=False)
        status = status if status in ("opening", "ready", "playing", "paused") else "opening"
        item.update(
            {
                "status": status,
                "item_key": item_key or media_key(item["media"]["type"], item["media"]["ref"]),
                "position": item.get("start_time"),
                "position_at": iso(self.clock.time()),
                "rate": 0.0,
                "duration": item["media"].get("duration"),
                "capabilities": [],
                "volume": None,
                "detail": None,
            }
        )
        item.pop("unconfirmed", None)
        self.now = item
        cmd["item"] = item
        self._set_status(cmd, status, self._observed(cmd, item, status))
        self._record_history(item, cmd)
        self._persist()
        self.emit_now_playing()
        self.emit_queue()
        if show_next:
            self._spawn(self._present(item))
        if status == "opening":
            self._spawn(self._confirm_open(item), loop=True)
        elif status in ("playing", "paused"):
            self._spawn(self._ask_controls(item))
        if item["media"]["type"] in PHOTO_TYPES:
            self._spawn(self._start_photos(item))
            if item["player"]["id"] == PHOTOS and not any(s.tv_app for s in self.subscribers):
                self._photos_due = item["item_id"]  # only the TV app shows them
                self._spawn(self._launch("photos"))
        elif self.photos is not None:
            self._end_photos()

    def _replaces(self, previous: dict[str, Any], new: dict[str, Any], cmd: dict[str, Any]) -> bool:
        """Whether someone played ``new`` instead of ``previous``, which is then forgotten: only what a
        person put in the queue is in it. AirPlay only borrows the screen. An item of the queue, or one
        opened earlier that its app confirms late, was not meant to end what a person started since."""
        if self.airplay.item in (previous, new) or cmd.get("from_queue"):
            return False
        before = self._cmd(previous["command_id"])
        return cmd.get("opened_at", 0.0) >= before.get("opened_at", 0.0)

    def _elsewhere(self, previous: dict[str, Any], new: dict[str, Any]) -> bool:
        """The same app replaces what it plays by itself, except when it only shows a search."""
        return previous["player"]["id"] != new["player"]["id"] or new["media"]["type"] == "music_search"

    def _replace(self, previous: dict[str, Any], new: dict[str, Any], *, opened: bool = True) -> None:
        """The new item takes the place of the one before, which ends. An app that was still opening that
        one may refuse to stop it, or open it afterwards: then it is stopped as soon as the app says so."""
        player = self.registry.players.get(previous["player"]["id"])
        if player is not None and self._elsewhere(previous, new):
            if not opened or self._still_opening(previous):
                self._give_up(previous)
            self._spawn(self._silence(player, previous.get("item_key")))
        self._set_status(self._cmd(previous["command_id"]), "ended", REPLACED)
        if previous["media"]["ref"] != new["media"]["ref"]:  # else the same file plays again
            self._release(previous)

    def _still_opening(self, item: dict[str, Any]) -> bool:
        return item["status"] == "opening" or bool(item.get("unconfirmed"))

    def _give_up(self, item: dict[str, Any]) -> None:
        """``item`` ends before its app has opened it: should the app do so later, it is stopped then."""
        if item.get("item_key"):
            until = self.clock.monotonic() + CONFIRM_TIMEOUT
            self.given_up[item["player"]["id"], item["item_key"]] = until

    async def _stop_late(self, player_id: str, item_key: str) -> None:
        """An item that was given up has opened after all."""
        if await self._silence(self.registry.players[player_id], item_key):
            self.given_up.pop((player_id, item_key), None)

    async def _silence(self, player: Any, item_key: str | None) -> bool:
        """Stop what ``player`` plays; one that cannot stop it now at least pauses it."""
        for action in ("stop", "pause"):
            with contextlib.suppress(Exception):
                result = await asyncio.wait_for(player.control(action, None, item_key), CALL_TIMEOUT)
                if result.ok:
                    return True
        return False

    def _interrupt(self, previous: dict[str, Any], new: dict[str, Any]) -> None:
        """The new item borrows the screen; the interrupted one goes to the front of the queue."""
        if previous is self.airplay.item:
            self.airplay.interrupted()  # nobody but the phone can start it again
            return
        player = self.registry.players.get(previous["player"]["id"])
        if player is not None and self._elsewhere(previous, new):
            self._spawn(self._quiet(player.control("pause", None, previous.get("item_key"))))
        cmd = self._cmd(previous["command_id"])
        resume = None if previous["media"].get("live") else self._estimate_position(previous)
        requeued = {
            k: previous[k]
            for k in (
                "item_id",
                "command_id",
                "media",
                "player",
                "sender",
                "sender_key",
                "added_at",
                "private",
                "wake",
            )
        }
        requeued.update(
            {
                "status": "queued",
                "start_time": resume,
                "attempt": int(previous.get("attempt", 0)) + 1,
                "detail": {"code": "interrupted", "message": "Paused for another cast"},
            }
        )
        self.queue.insert(0, requeued)
        cmd["item"] = requeued
        cmd["opened"] = False
        self._set_status(cmd, "queued", requeued["detail"])

    def _player(self, item: dict[str, Any]) -> Any:
        """What controls ``item``: its player, or the AirPlay session it stands for."""
        return self.airplay if item is self.airplay.item else self.registry.players.get(item["player"]["id"])

    def _optional(self, port: Any, method: str, *args: Any) -> None:
        """Call an optional port method (sync or async) if the plugin provides it; never raises."""
        function = getattr(port, method, None) if port is not None else None
        if not callable(function):
            return
        try:
            result = function(*args)
        except Exception as error:
            LOG.warning("%s failed: %s", method, type(error).__name__)
            return
        if inspect.isawaitable(result):
            self._spawn(self._quiet(result))

    async def _quiet(self, awaitable: Awaitable[Any] | Any) -> None:
        """Await a best-effort call; optional port methods may also be plain (synchronous) functions."""
        if not inspect.isawaitable(awaitable):
            return
        with contextlib.suppress(Exception):
            await asyncio.wait_for(awaitable, CALL_TIMEOUT)

    async def _reconcile(self, item: dict[str, Any], *, after_restart: bool = False) -> None:
        """Ask the player what it shows; never send the open again."""
        player = self.registry.players.get(item["player"]["id"])
        expected = item.get("item_key") or media_key(item["media"]["type"], item["media"]["ref"])
        for delay in RECONCILE_DELAYS:
            if item["item_id"] not in self.uncertain:
                return
            await asyncio.sleep(delay)
            state = None
            if player is not None:
                with contextlib.suppress(Exception):
                    state = await asyncio.wait_for(player.state(), CALL_TIMEOUT)
            if state is not None and state.item_key == expected and state.status in ACTIVE_STATUSES:
                if item["item_id"] in self.uncertain:
                    LOG.info(
                        "Command %s: %s confirmed it, %s",
                        item["command_id"],
                        item["player"]["id"],
                        state.status,
                    )
                    self._confirmed(item, state)
                    if self.now is item:
                        self._apply_state(item, state)
                return
        if self.uncertain.pop(item["item_id"], None) is None:
            return
        cmd = self._cmd(item["command_id"])
        LOG.info("Command %s failed: timeout (%s did not confirm)", item["command_id"], item["player"]["id"])
        message = (
            "The receiver restarted and the app no longer shows this"
            if after_restart
            else "The TV app did not confirm it opened this"
        )
        self._set_status(cmd, "failed", {"code": "timeout", "message": message, **_player_of(item)})
        self._kick()
        self._sound_settled()

    def _confirmed(self, item: dict[str, Any], state: PlaybackState) -> None:
        """The player shows an item whose open it had not answered."""
        cmd = self._cmd(item["command_id"])
        if state.status == "ready":
            cmd["shown"] = "search" if item["media"]["type"] == "music_search" else "item"
        player = self.registry.players.get(item["player"]["id"])
        self._become_current(
            item,
            cmd,
            state.status,
            state.item_key,
            show_next=state.status != "ready" and hasattr(player, "show"),
        )
        self._spawn(self._over_mirror(item))

    def _apply_state(self, item: dict[str, Any], state: PlaybackState) -> bool:
        changed_status = state.status != item["status"]
        item["status"] = state.status
        item["position"] = state.position
        item["position_at"] = iso_dt(state.position_at) or iso(self.clock.time())
        item["rate"] = state.rate if state.status == "playing" else 0.0
        if state.duration is not None:
            item["duration"] = state.duration
        item["capabilities"] = [c for c in state.capabilities if c in CAPABILITIES]
        item["background"] = state.background
        volume = state.volume
        item["volume"] = {
            "mode": volume.mode,
            "level": volume.level,
            "muted": volume.muted,
            "target": volume.target,
        }
        if state.problem is not None:
            item["detail"] = {
                "code": state.problem.code,
                "message": state.problem.message,
                **_player_of(item),
            }
        return changed_status

    def _on_player_state(self, player_id: str, state: PlaybackState | None) -> None:
        if state is None:
            return
        until = self.given_up.get((player_id, state.item_key or ""), 0.0)
        if state.status in ("playing", "paused") and self.clock.monotonic() < until:
            self._spawn(self._stop_late(player_id, state.item_key or ""))
        for pending in list(self.uncertain.values()):
            if (
                pending["item_id"] in self.uncertain  # the one before it may have replaced it
                and pending["player"]["id"] == player_id
                and state.item_key == pending.get("item_key")
                and state.status in ACTIVE_STATUSES
            ):
                self._confirmed(pending, state)
        current = self.now
        if current is None or current["player"]["id"] != player_id:
            return  # another player's news (an old player's end never advances this session)
        if state.item_key is not None and state.item_key != current.get("item_key"):
            return  # the player reports something else: stale, or a different item appeared
        if state.status not in STATUSES:
            return
        if self.paused_reason == "player_unavailable":
            self.paused_reason = None
        if state.status in ("ended", "failed"):
            self._apply_state(current, state)
            asked = self.endings.get(current["item_id"])
            if asked is not None:  # its player says so before it answers the stop
                self._finish_current("ended", asked[0], paused_reason=asked[1])
                return
            self._finish_current(state.status, current.get("detail") if state.status == "failed" else None)
            return
        if state.status == "opening" and current.get("unconfirmed"):
            return  # still only shown: already reported as such
        if self._as_expected(current, state):
            return
        if self._apply_state(current, state):
            current.pop("unconfirmed", None)
            cmd = self._cmd(current["command_id"])
            self._set_status(cmd, state.status, self._observed(cmd, current, state.status))
            self.emit_queue(changed=False)  # paused_reason may change (ready)
        self._told = (current["item_id"], state.position, self._when(state))
        self.emit_now_playing()

    def _when(self, state: PlaybackState) -> float:
        return state.position_at.timestamp() if state.position_at is not None else self.clock.time()

    def _as_expected(self, item: dict[str, Any], state: PlaybackState) -> bool:
        """Nothing but time went by since clients heard of it, and they count that themselves. A player may
        say so for every picture of a film, which would keep each of them busy all the time."""
        item_id, position, at = self._told
        if item_id != item["item_id"]:
            return False
        if position is not None and state.position is not None:
            expected = position + (self._when(state) - at) * float(item["rate"])
            if abs(state.position - expected) > DRIFT:
                return False
        elif position is not state.position:
            return False
        now = {**item}
        self._apply_state(now, state)
        now.update(position=item["position"], position_at=item["position_at"])
        if state.duration is not None and item["duration"] is not None:
            if abs(state.duration - item["duration"]) <= DRIFT:  # a live stream grows all the time
                now["duration"] = item["duration"]
        return now == item

    def _finish_current(
        self, status: str, detail: dict[str, Any] | None, *, paused_reason: str | None = None
    ) -> None:
        current, self.now = self.now, None
        assert current is not None  # every caller has checked what is playing
        self._set_status(self._cmd(current["command_id"]), status, detail)
        self._release(current)
        if self.photos is not None and current["media"]["type"] in PHOTO_TYPES:
            self._end_photos()
        if paused_reason is None and (detail or {}).get("code") != "skipped" and self._stays_paused(current):
            paused_reason = "stopped"
        self.paused_reason = paused_reason
        self._persist()
        self.emit_now_playing()
        self.emit_queue(changed=False)
        self._kick(after_cast=True)
        self._sound_settled()

    @contextlib.contextmanager
    def _ending(self, item: dict[str, Any], detail: dict[str, Any], paused_reason: str | None = None):
        """A person ends ``item``. Whether its player announces the end before or after it answers, the
        item ends as that person asked, and the queue goes on or waits accordingly."""
        self.endings[item["item_id"]] = (detail, paused_reason)
        try:
            yield
        finally:
            self.endings.pop(item["item_id"], None)

    def _stays_paused(self, ended: dict[str, Any]) -> bool:
        """What ``ended`` interrupted is next, and the TV's setting keeps it paused until a person
        starts it. The bridge does the same for a film that nobody cast."""
        following = next((q for q in self.queue if q["status"] == "queued"), None)
        interrupted = ((following or {}).get("detail") or {}).get("code") == "interrupted"
        return interrupted and self._takes_sound(ended) and not self.sound.resume

    def _release(self, item: dict[str, Any]) -> None:
        if item["media"]["type"] == "file" and self.registry.transfer_store is not None:
            transfer_id = item["media"]["ref"]["transfer_id"]
            if not any(
                q["media"]["type"] == "file" and q["media"]["ref"]["transfer_id"] == transfer_id
                for q in self.queue
            ):
                self._spawn(self._quiet(self.registry.transfer_store.release(transfer_id)))

    def _kick(self, *, after_cast: bool = False) -> None:
        if self._advancing or not self._idle() or self.paused_reason == "stopped":
            return
        if any(q["status"] == "queued" for q in self.queue):
            self._advancing = True  # from now on, so nothing takes the TV for idle in between
            self._spawn(self._advance(after_cast))

    async def _wait_for_film(self) -> None:
        await asyncio.sleep(self.film_poll)
        self._film_wait = None
        self._kick()

    async def _in_use(self, after_cast: bool) -> bool:
        """Whether something is on that nobody allowed a queued item to take the place of. A mirror that
        waits behind the cast before it has given way already."""
        if self.mirror is not None and not (after_cast and self.mirror.get("background")):
            return True
        return not after_cast and bool(await self.sound.playing())

    async def _advance(self, after_cast: bool) -> None:
        """``after_cast``: the queue goes on after a cast, so what the TV's apps report as playing
        now is that cast, or what its app went on with, and nobody is asked about it."""
        try:
            while self._idle() and self.paused_reason != "stopped":
                item = next((q for q in self.queue if q["status"] == "queued"), None)
                if item is None:
                    return
                info = await self._player_info(item["player"]["id"])
                if info is not None and info.available(item["media"]["type"]).state == "unreachable":
                    self.paused_reason = "player_unavailable"
                    self.emit_queue(changed=False)
                    return
                cmd = self._cmd(item["command_id"])
                if cmd["status"] != "queued":
                    self.queue.remove(item)
                    self.emit_queue()
                    continue
                if item.get("asks") and await self._in_use(after_cast):
                    # Its sender may not interrupt without asking, and "Add to queue" asks nobody.
                    if self.paused_reason != "tv_in_use":
                        self.paused_reason = "tv_in_use"
                        self.emit_queue(changed=False)
                    self._film_wait = self._film_wait or self._spawn(self._wait_for_film(), loop=True)
                    return
                if self.paused_reason == "tv_in_use":
                    self.paused_reason = None
                self._progress(cmd, item, "resolving")
                outcome = await self._play(item)
                if outcome is not False or self.paused_reason == "player_unavailable":
                    return
        finally:
            self._advancing = False
            self._sound_settled()

    # ================================================================================================
    # queue routes
    # ================================================================================================

    def _trusted(self, p: Principal) -> bool:
        return p.is_owner or (p.role == "device" and p.perm("interrupt") == "play_now")

    def _find(self, item_id: str) -> dict[str, Any]:
        for item in self.queue:
            if item["item_id"] == item_id:
                return item
        raise ApiError("not_found", "That item is no longer in the queue")

    def queue_wire(self, p: Principal) -> dict[str, Any]:
        return self._view_queue(p)

    def queue_move(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device")
        schemas.validate("queue_move", body)
        if body["base_revision"] < self.queue_revision:
            raise ApiError(
                "stale_revision",
                "The queue changed; here is the latest",
                queue=self._view_queue(p),
                revision=self.revision,
            )
        item = self._find(body["item_id"])
        if not (self._trusted(p) or item["sender_key"] == p.key):
            raise ApiError("forbidden", "You can move only your own items")
        before = body.get("before")
        if before == item["item_id"]:
            raise ApiError("invalid_request", "An item cannot move before itself")
        if before is not None:
            self._find(before)
        self.queue.remove(item)
        index = (
            len(self.queue)
            if before is None
            else next(i for i, q in enumerate(self.queue) if q["item_id"] == before)
        )
        self.queue.insert(index, item)
        self.emit_queue()
        return self._view_queue(p)

    def _remove_item(self, item: dict[str, Any], status: str) -> None:
        self.queue.remove(item)
        cmd = self._cmd(item["command_id"])
        if cmd["status"] not in TERMINAL_STATUSES or cmd["status"] == "failed":
            self._set_status(cmd, status, cmd.get("detail") if status == "failed" else None)
        self._release(item)
        self.emit_queue()

    def queue_remove(self, p: Principal, item_id: str) -> dict[str, Any]:
        item = self._find(item_id)
        if p.role == "guest":
            if item["sender_key"] != p.key or item["status"] != "queued":
                raise ApiError("forbidden", "Guests can remove only their own waiting items")
        elif not (self._trusted(p) or item["sender_key"] == p.key):
            raise ApiError("forbidden", "You can remove only your own items")
        self._remove_item(item, "canceled")
        return self._view_queue(p)

    async def queue_skip(self, p: Principal) -> dict[str, Any]:
        p.require_role("owner", "device")
        current = self.now
        if current is not None and not (self._trusted(p) or current["sender_key"] == p.key):
            raise ApiError("forbidden", "Only a trusted phone can skip someone else's item")
        if current is None and not self._trusted(p):
            raise ApiError("forbidden", "Only a trusted phone can start the queue")
        if current is not None:
            player = self._player(current)
            if self._still_opening(current):
                self._give_up(current)
            if player is not None:
                with self._ending(current, SKIPPED):
                    await self._quiet(player.control("stop", None, current.get("item_key")))
            if self.now is current:
                self._finish_current("ended", SKIPPED)
        else:
            self.paused_reason = None
            for item in [q for q in self.queue if q["status"] == "queued"][:1]:
                item["asks"] = False  # someone who may interrupt starts it
            self._kick()
        return self._view_queue(p)

    def queue_retry(self, p: Principal, item_id: str) -> dict[str, Any]:
        p.require_role("owner", "device")
        item = self._find(item_id)
        if not (self._trusted(p) or item["sender_key"] == p.key):
            raise ApiError("forbidden", "You can retry only your own items")
        cmd = self._cmd(item["command_id"])
        if item["status"] == "failed" or self.paused_reason == "player_unavailable":
            item["status"] = "queued"
            item["detail"] = None
            item["attempt"] = int(item.get("attempt", 0)) + 1
            cmd["opened"] = False
            cmd["item"] = item
            self._set_status(cmd, "queued")
            if self.paused_reason == "player_unavailable":
                self.paused_reason = None
            self.emit_queue()
            self._kick()
        return self._view_queue(p)

    def queue_clear(self, p: Principal) -> dict[str, Any]:
        p.require_role("owner", "device")
        if not self._trusted(p):
            raise ApiError("forbidden", "Only the TV or a trusted phone can clear the queue")
        for item in list(self.queue):
            self._remove_item(item, "canceled")
        return self._view_queue(p)

    # ================================================================================================
    # control and remote
    # ================================================================================================

    async def control(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device")
        schemas.validate("control", body)
        fingerprint = digest(canonical(body) + "|" + p.key)
        seen = self.controls_seen.get(body["command_id"])
        if seen is not None:
            if seen[0] != fingerprint:
                raise ApiError("conflict", "This command id was already used for a different request")
            return seen[1]
        current = self.now
        if current is None:
            raise ApiError("not_found", "Nothing is playing")
        if body["item_id"] != current["item_id"]:
            raise ApiError("conflict", "That item is no longer playing")
        action, value = body["action"], body.get("value")
        # an app that is still opening it offers no stop yet, and need not take it now (``_give_up``)
        early = action == "stop" and self._still_opening(current)
        if action in VOLUME_ACTIONS:
            mode = (current.get("volume") or {}).get("mode", "none")
            if mode == "none" or (mode == "step" and action == "volume_set"):
                room = self.registry.room_control
                if room is not None and action != "volume_set" and self.room.get("connected"):
                    result = await asyncio.wait_for(room.volume(action), CALL_TIMEOUT)
                    return self._control_done(body, fingerprint, result)
                raise ApiError("unsupported", "Volume cannot be set that way here")
            if action == "volume_set" and (
                not isinstance(value, int | float) or isinstance(value, bool) or not 0 <= value <= 1
            ):
                raise ApiError("invalid_request", "volume_set needs a value from 0 to 1")
        else:
            needed = "seek" if action == "seek_by" else action
            if needed not in current.get("capabilities", []) and not early:
                raise ApiError("unsupported", f"{current['player']['name']} cannot do that now")
            if action in ("seek", "seek_by") and (
                not isinstance(value, int | float) or isinstance(value, bool)
            ):
                raise ApiError("invalid_request", "Seeking needs a number of seconds")
            if action == "seek" and value < 0:
                raise ApiError("invalid_request", "Seeking needs a positive number of seconds")
            if action == "play":
                self._not_under_a_mirror()
        player = self._player(current)
        if player is None:
            raise ApiError("unavailable", "The player is gone")
        if early:
            self._give_up(current)
        ending = self._ending(current, STOPPED, "stopped") if action == "stop" else contextlib.nullcontext()
        try:
            with ending:
                result = await asyncio.wait_for(
                    player.control(action, value, current.get("item_key")), CALL_TIMEOUT
                )
        except TimeoutError as error:
            if not early:
                raise ApiError("unavailable", "The app did not answer") from error
        if early:
            result = ControlResult(True)
        if result.ok and action == "stop" and self.now is current:
            self._finish_current("ended", STOPPED, paused_reason="stopped")
        return self._control_done(body, fingerprint, result)

    def _not_under_a_mirror(self) -> None:
        if self.background.under_mirror():
            then = "This goes on when that stops." if self.now.get("under_mirror") else "Stop that first."
            raise ApiError("conflict", f"A phone’s screen is shown on the TV. {then}")

    def _control_done(self, body: dict[str, Any], fingerprint: str, result: Any) -> dict[str, Any]:
        if not result.ok:
            code = result.problem.code if result.problem else "internal"
            mapped = {"wrong_item": "conflict", "unsupported": "unsupported"}.get(code, "unavailable")
            raise ApiError(mapped, result.problem.message if result.problem else "The app refused")
        out = {"command_id": body["command_id"], "ok": True, "revision": self.revision}
        self.controls_seen[body["command_id"]] = (fingerprint, out)
        while len(self.controls_seen) > 256:
            self.controls_seen.popitem(last=False)
        return out

    def _room(self) -> Any:
        room = self.registry.room_control
        if room is None:
            raise ApiError("unavailable", "Couchloom Remote is not available on this TV")
        return room

    async def remote_key(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device")
        schemas.validate("remote", body)
        p.require("remote", "This phone may not use the remote")
        result = await asyncio.wait_for(self._room().key(body["key"]), CALL_TIMEOUT)
        if not result.ok:
            raise ApiError(
                "unavailable", result.problem.message if result.problem else "The TV did not respond"
            )
        return {"ok": True}

    async def remote_text(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device")
        schemas.validate("remote_text", body)
        p.require("remote", "This phone may not use the remote")
        room = self._room()
        focused = bool(await asyncio.wait_for(room.text_entry_active(), CALL_TIMEOUT))
        self._set_text_focused(focused)
        if not focused:
            raise ApiError("conflict", "No text field is selected on the TV")
        result = await asyncio.wait_for(room.text(body["text"]), CALL_TIMEOUT)
        if not result.ok:
            raise ApiError(
                "unavailable", result.problem.message if result.problem else "The TV did not respond"
            )
        return {"ok": True}

    async def remote_power(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device")
        schemas.validate("remote_power", body)
        if body["on"]:
            p.require("wake", "This phone may not turn the TV on")
            result = await asyncio.wait_for(self._room().wake_and_select(), 15.0)
        else:
            p.require("remote", "This phone may not use the remote")
            result = await asyncio.wait_for(self._room().power_off(), 15.0)
        if not result.ok:
            raise ApiError(
                "unavailable", result.problem.message if result.problem else "The TV did not respond"
            )
        self._spawn(self._refresh_room(once=True))
        return {"ok": True}

    async def _refresh_room(self, once: bool = False) -> None:
        while True:
            room = self.registry.room_control
            if room is not None:
                try:
                    state = await asyncio.wait_for(room.state(), CALL_TIMEOUT)
                    new = {
                        "connected": state.cec_connected,
                        "tv_power": state.tv_power,
                        "active_source": state.active_source,
                    }
                except Exception:
                    new = {"connected": False, "tv_power": "unknown", "active_source": False}
                if new != self.room:
                    self.room = new
                    self._emit("receiver", self._view_receiver)
            await self._refresh_connections()
            if once:
                return
            await asyncio.sleep(30)

    def _view_text_input(self, viewer: Principal) -> Any:
        """Whether the remote's keyboard can type into the TV now (phones and the TV only)."""
        if viewer.role == "guest" or viewer.publisher or self.registry.room_control is None:
            return HIDE
        authorized = viewer.is_owner or viewer.perm("remote") is True
        return {"focused": self.text_focused, "authorized": bool(authorized), "label": None}

    def _set_text_focused(self, focused: bool) -> None:
        if focused != self.text_focused:
            self.text_focused = focused
            self._emit("text_input", self._view_text_input)

    async def _watch_text_input(self) -> None:
        while True:
            room = self.registry.room_control
            watching = any(
                s.principal.role != "guest" and not s.principal.publisher for s in self.subscribers
            )
            if room is not None and watching:
                try:
                    focused = bool(await asyncio.wait_for(room.text_entry_active(), CALL_TIMEOUT))
                except Exception:
                    focused = False
                self._set_text_focused(focused)
            await asyncio.sleep(self.text_poll)

    async def _refresh_connections(self) -> None:
        changed = False
        for cid, connection in self.registry.connections.items():
            try:
                status = await asyncio.wait_for(connection.status(), CALL_TIMEOUT)
                state = status.state
            except Exception:
                state = "error"
            if self.connection_states.get(cid) != state:
                self.connection_states[cid] = state
                changed = True
        if changed:
            self._emit("receiver", self._view_receiver)

    # ================================================================================================
    # photos (T09–T11, P13–P14)
    # ================================================================================================

    def _photo_player(self) -> Any:
        """The ``immich_viewer`` adapter when it keeps the slideshow itself (``.session``)."""
        player = self.registry.players.get("immich_viewer")
        return player if player is not None and hasattr(player, "session") else None

    def _on_photo_session(self, session: Any) -> None:
        """``immich_viewer.on_session`` listener: the adapter opened or ended a slideshow."""
        if session is None:
            if self.photos is not None and self.photos.get("delegated"):
                self._end_photos()
            return
        session.listeners.append(lambda s: self._sync_photos(s))
        self._sync_photos(session)

    def _sync_photos(self, session: Any) -> None:
        player = self._photo_player()
        item = self.now
        if player is None or player.session is not session or item is None:
            return
        if item["media"]["type"] not in PHOTO_TYPES:
            return
        snap = session.snapshot()
        previous = self.photos if self.photos and self.photos.get("item_id") == item["item_id"] else None
        if previous is None:
            self.photos_generation += 1
        album = snap.get("album") or {
            "id": None,
            "title": item["media"].get("title"),
            "count": len(snap["items"]),
        }
        self.photos = {
            "album": dict(album),
            "items": [
                {
                    "asset_id": i["asset_id"],
                    "kind": i["kind"],
                    "duration": i.get("duration"),
                    "thumb": self.art.register("immich", i["asset_id"], "photos"),
                    "location": i.get("location"),
                }
                for i in snap["items"]
            ],
            "index": snap["index"],
            "playing": snap["playing"],
            "options": dict(snap["options"]),
            "sender_key": item["sender_key"],
            "media_type": item["media"]["type"],
            "item_id": item["item_id"],
            "delegated": True,
        }
        self._emit_photos()

    async def _start_photos(self, item: dict[str, Any]) -> None:
        player = self._photo_player()
        if player is not None:
            if player.session is not None:
                self._sync_photos(player.session)
            return  # the adapter keeps the slideshow; its listener keeps the snapshot current
        source = self.registry.photo_source
        if source is None:
            return
        ref = item["media"]["ref"]
        try:
            if item["media"]["type"] == "immich_album":
                found = list(await asyncio.wait_for(source.album_items(ref["album_id"]), 10))
                if ref.get("asset_ids"):
                    wanted = set(ref["asset_ids"])
                    found = [i for i in found if i.asset_id in wanted]
                album = {"id": ref["album_id"], "title": item["media"].get("title"), "count": len(found)}
            else:
                wanted = list(ref["asset_ids"])
                by_id = {i.asset_id: i for i in await asyncio.wait_for(source.items(wanted), 10)}
                found = [by_id[a] for a in wanted if a in by_id]  # exactly the selection, in its order
                album = {"id": None, "title": item["media"].get("title"), "count": len(found)}
        except Exception as error:
            LOG.warning("Photos could not be listed: %s", type(error).__name__)
            return
        if self.now is not item:
            return
        self.photos_generation += 1
        start = min(int(ref.get("start_index") or 0), max(0, len(found) - 1))
        self.photos = {
            "album": album,
            "items": [self._photo_item(i) for i in found],
            "index": start,
            "playing": True,
            "options": dict(
                PHOTO_DEFAULTS, live=bool(ref.get("live")) and item["media"]["type"] == "immich_album"
            ),
            "sender_key": item["sender_key"],
            "media_type": item["media"]["type"],
            "item_id": item["item_id"],
        }
        self._emit_photos()
        generation = self.photos_generation
        self._spawn(self._slideshow(generation), loop=True)
        self._spawn(self._live_album(generation), loop=True)

    def _photo_item(self, item: Any) -> dict[str, Any]:
        return {
            "asset_id": item.asset_id,
            "kind": item.kind,
            "duration": item.duration,
            "thumb": self.art.register("immich", item.asset_id, "photos"),
            "location": item.location,
        }

    def _emit_photos(self) -> None:
        self._emit("photos", lambda v: view_photos(self.photos, v))

    def _end_photos(self) -> None:
        self.photos_generation += 1
        self.photos = None
        self._emit_photos()

    async def _slideshow(self, generation: int) -> None:
        while self.photos is not None and generation == self.photos_generation:
            photos = self.photos
            current = photos["items"][photos["index"]] if photos["items"] else None
            wait = float(photos["options"]["duration"])
            if current is not None and current["kind"] == "video" and current.get("duration"):
                wait = float(current["duration"])
            await asyncio.sleep(wait)
            if self.photos is not photos or generation != self.photos_generation or not photos["playing"]:
                return
            if photos["index"] + 1 < len(photos["items"]):
                photos["index"] += 1
            elif photos["options"]["loop"]:
                photos["index"] = 0
            else:
                photos["playing"] = False
            self._emit_photos()

    async def _live_album(self, generation: int) -> None:
        while self.photos is not None and generation == self.photos_generation:
            await asyncio.sleep(self.config.photos_poll_seconds)
            photos = self.photos
            if photos is None or generation != self.photos_generation:
                return
            if not photos["options"]["live"] or photos["media_type"] != "immich_album":
                continue
            await self._refresh_album(photos)

    async def _refresh_album(self, photos: dict[str, Any]) -> bool:
        source = self.registry.photo_source
        if source is None or photos["album"]["id"] is None:
            return False
        try:
            found = await asyncio.wait_for(source.album_items(photos["album"]["id"]), 10)
        except Exception:
            return False
        known = {i["asset_id"] for i in photos["items"]}
        added = [self._photo_item(i) for i in found if i.asset_id not in known]
        if added:  # appended: the current photo and the order never change
            photos["items"].extend(added)
            photos["album"]["count"] = len(photos["items"])
            self._emit_photos()
        return bool(added)

    async def photos_control(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device")
        schemas.validate("photos_control", body)
        photos = self.photos
        if photos is None:
            raise ApiError("not_found", "No photos are showing")
        if not (p.is_owner or photos["sender_key"] == p.key or p.perm("private_albums")):
            raise ApiError("forbidden", "This phone may not control these photos")
        action = body["action"]
        if action == "play":
            self._not_under_a_mirror()
        if photos.get("delegated"):
            return await self._photos_control_adapter(photos, body)
        count = len(photos["items"])
        if action == "next":
            photos["index"] = (photos["index"] + 1) % count if count else 0
        elif action == "previous":
            photos["index"] = (photos["index"] - 1) % count if count else 0
        elif action == "goto":
            if "index" not in body or body["index"] >= count:
                raise ApiError("invalid_request", "No such photo")
            photos["index"] = body["index"]
        elif action in ("play", "pause"):
            photos["playing"] = action == "play"
        else:
            options = body.get("options") or {}
            if options.get("live") and photos["media_type"] != "immich_album":
                raise ApiError("unsupported", "Live updates need a whole album")
            photos["options"].update(options)
            if options.get("live"):
                self._spawn(self._refresh_album(photos))
        self.photos_generation += 1
        generation = self.photos_generation
        self._spawn(self._slideshow(generation), loop=True)
        self._spawn(self._live_album(generation), loop=True)
        player = self.registry.players.get(self.now["player"]["id"]) if self.now else None
        if player is not None and action in ("next", "previous", "play", "pause", "goto"):
            value = float(photos["index"]) if action == "goto" else None
            self._spawn(self._quiet(player.control(action, value, None)))
        self._emit_photos()
        return {"index": photos["index"], "playing": photos["playing"], "options": dict(photos["options"])}

    async def _photos_control_adapter(self, photos: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        player = self._photo_player()
        if player is None or player.session is None:
            raise ApiError("not_found", "No photos are showing")
        action = body["action"]
        if action == "goto" and ("index" not in body or body["index"] >= len(photos["items"])):
            raise ApiError("invalid_request", "No such photo")
        if action == "options":
            options = body.get("options") or {}
            if options.get("live") and photos["media_type"] != "immich_album":
                raise ApiError("unsupported", "Live updates need a whole album")
            result = player.set_options(**options)
        else:
            value = float(body["index"]) if action == "goto" else None
            result = await asyncio.wait_for(player.control(action, value, None), CALL_TIMEOUT)
        if not result.ok:
            problem = result.problem
            code = "conflict" if problem and problem.code in ("not_ready", "wrong_item") else "unsupported"
            raise ApiError(code, problem.message if problem else "The slideshow refused that")
        self._sync_photos(player.session)
        photos = self.photos or photos
        return {"index": photos["index"], "playing": photos["playing"], "options": dict(photos["options"])}

    async def immich_albums(self, p: Principal) -> dict[str, Any]:
        p.require_role("owner", "device")
        p.require("private_albums", "This phone may not see private albums")
        source = self.registry.photo_source
        if source is None:
            raise ApiError("unavailable", "Immich is not connected")
        albums = await asyncio.wait_for(source.albums(), 10)
        return {"albums": [{"id": a.id, "title": a.title, "count": a.count} for a in albums]}

    async def immich_album(self, p: Principal, album_id: str) -> dict[str, Any]:
        p.require_role("owner", "device")
        p.require("private_albums", "This phone may not see private albums")
        source = self.registry.photo_source
        if source is None:
            raise ApiError("unavailable", "Immich is not connected")
        albums = {a.id: a for a in await asyncio.wait_for(source.albums(), 10)}
        album = albums.get(album_id)
        if album is None:
            raise ApiError("not_found", "Unknown album")
        items = await asyncio.wait_for(source.album_items(album_id), 10)
        return {
            "album": {"id": album.id, "title": album.title, "count": album.count},
            "items": [self._photo_item(i) for i in items],
        }

    # ================================================================================================
    # transfers
    # ================================================================================================

    def _transfers(self) -> Any:
        store = self.registry.transfer_store
        if store is None:
            raise ApiError("unavailable", "File transfers are not available on this TV")
        return store

    def _transfer_wire(self, info: Any) -> dict[str, Any]:
        return {
            "transfer_id": info.transfer_id,
            "name": info.name,
            "size": info.size,
            "received": info.received,
            "state": info.state,
        }

    def _track_transfer(self, owner_key: str, info: Any) -> None:
        entry = self.transfers.setdefault(info.transfer_id, {"owner": owner_key})
        entry["info"] = self._transfer_wire(info)
        entry["path"] = info.path
        entry["mime"] = info.mime
        wire = entry["info"]
        self._emit(
            "transfer", lambda v: wire if (v.is_owner or v.key == owner_key) and not v.publisher else HIDE
        )

    async def transfer_create(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device")
        schemas.validate("transfer_create", body)
        store = self._transfers()
        if body["size"] > self.config.transfer_max_bytes:
            raise ApiError("too_large", "That file is too large to send to the TV")
        mine = [
            t for t in self.transfers.values() if t["owner"] == p.key and t["info"]["state"] == "receiving"
        ]
        if len(mine) >= 4:
            raise ApiError("rate_limited", "Finish or cancel your other transfers first")
        info = await store.create(p.key, body["name"], body["size"], body.get("mime"))
        if info.state == "failed":
            raise self._transfer_error(info)
        self._track_transfer(p.key, info)
        return {"transfer_id": info.transfer_id, "chunk": self.config.transfer_chunk}

    @staticmethod
    def _transfer_error(info: Any) -> ApiError:
        code = info.problem.code if info.problem else "internal"
        message = info.problem.message if info.problem else "The transfer failed"
        mapped = {"too_large": "too_large", "no_space": "too_large", "unsupported_media": "unsupported"}.get(
            code, "invalid_request"
        )
        return ApiError(mapped, message)

    def _own_transfer(self, p: Principal, transfer_id: str) -> dict[str, Any]:
        entry = self.transfers.get(transfer_id)
        if entry is None or (entry["owner"] != p.key and not p.is_owner):
            raise ApiError("not_found", "Unknown transfer")
        return entry

    async def transfer_write(
        self, p: Principal, transfer_id: str, offset: int, data: bytes
    ) -> dict[str, Any]:
        p.require_role("owner", "device")
        entry = self._own_transfer(p, transfer_id)
        if len(data) > self.config.transfer_chunk:
            raise ApiError("too_large", "Send the file in smaller pieces")
        if entry["info"]["state"] != "receiving":
            raise ApiError("conflict", f"The transfer is {entry['info']['state']}")
        if offset != entry["info"]["received"]:
            raise ApiError("conflict", "Wrong offset", received=entry["info"]["received"])
        store = self._transfers()
        info = await store.write(transfer_id, offset, data)
        if info.state == "receiving" and info.received >= info.size:
            info = await store.finish(transfer_id)
        self._track_transfer(entry["owner"], info)
        if info.state == "failed":
            raise self._transfer_error(info)
        return self._transfer_wire(info)

    async def transfer_cancel(self, p: Principal, transfer_id: str) -> dict[str, Any]:
        p.require_role("owner", "device")
        self._own_transfer(p, transfer_id)
        return await self._cancel_transfer(transfer_id)

    async def _cancel_transfer(self, transfer_id: str) -> dict[str, Any]:
        entry = self.transfers[transfer_id]
        await self._transfers().cancel(transfer_id)
        entry["info"] = dict(entry["info"], state="canceled")
        wire, owner_key = entry["info"], entry["owner"]
        self._emit(
            "transfer", lambda v: wire if (v.is_owner or v.key == owner_key) and not v.publisher else HIDE
        )
        return wire

    # ================================================================================================
    # mirroring (T12, P19)
    # ================================================================================================

    async def mirror_start(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device")
        schemas.validate("mirror_start", body)
        if p.perm("interrupt") not in ("play_now", "ask"):
            raise ApiError("forbidden", "This phone may not take over the screen")
        seen = self.mirror_commands.get(body["command_id"])
        if seen is not None:
            if seen["key"] != p.key:
                raise ApiError("conflict", "This command id was already used")
            return seen["result"]
        receiver = self.registry.mirror_receiver
        if receiver is None:
            raise ApiError("unavailable", "Screen mirroring is not available on this TV")
        wanted = body.get("audio", False)
        capable = bool((self._capabilities()["mirror"] or {}).get("audio"))
        waiting = self.mirror is not None and self.mirror.get("background")
        if waiting or (self.mirror is None and wanted and capable):
            await self._ask_to_mirror(p, body["command_id"], wanted)
        if self.mirror is not None and self.mirror.get("background"):
            LOG.info("Mirroring %s: another one takes its place", self.mirror["mirror_id"])
            await self._stop_mirror(restore_focus=False)  # nobody sees it
        if self.mirror is not None:
            raise ApiError("conflict", "Someone is already mirroring to this TV")
        mirror_id = new_id("m-")
        self.mirror = {
            "mirror_id": mirror_id,
            "sender": p.sender(),
            "sender_key": p.key,
            "kind": "webrtc",
            "state": "connecting",
            "width": None,
            "height": None,
            "audio": "off",
            "stalled": False,
            "window": 0,
            "started_at": iso(self.clock.time()),
            "command_id": body["command_id"],
            "sounds": wanted and capable,
        }
        if body.get("background") and (self._capabilities()["mirror"] or {}).get("background"):
            self.mirror["background"] = False  # the phone can tell its person: it may go there
        key = p.key

        async def send_signal(message: dict[str, Any]) -> None:
            if self.mirror is None or self.mirror["mirror_id"] != mirror_id:
                return
            if "state" in message:
                await self._mirror_state(mirror_id, message)
                return
            for sub in list(self.subscribers):
                if sub.principal.key == key and sub.kind == "ws":
                    sub.push(
                        {
                            "type": "mirror_signal",
                            "mirror_id": mirror_id,
                            **{k: v for k, v in message.items() if k in ("sdp", "candidate", "problem")},
                        }
                    )

        if wanted and not capable:
            self.mirror["audio"] = "unavailable"
        if wanted and capable:
            await self.sound.take("mirror")
            if self.mirror is None or self.mirror["mirror_id"] != mirror_id:
                self.sound.release("mirror")
                raise ApiError("conflict", "Mirroring was stopped")
        told = {key: body[key] for key in ("sound_ahead",) if key in body}  # not every mirror takes it
        try:
            result = await asyncio.wait_for(
                receiver.start(mirror_id, send_signal, audio=wanted, profile=body.get("profile"), **told),
                15.0,
            )
        except Exception:
            self.mirror = None
            self.sound.release("mirror")
            raise
        if not result.ok:
            self.mirror = None
            self.sound.release("mirror")
            raise ApiError(
                "unavailable", result.problem.message if result.problem else "Mirroring could not start"
            )
        out = {"mirror_id": mirror_id, "ice": [], "audio": wanted and capable}
        self.mirror_commands[body["command_id"]] = {"key": p.key, "result": out}
        self._emit("mirror", lambda v: view_mirror(self.mirror, v) if v.role != "guest" else None)
        self._open_surface("mirror", mirror_id)
        LOG.info("Mirroring %s started", mirror_id)
        return out

    async def _ask_to_mirror(self, p: Principal, command_id: str, sound: bool) -> None:
        """A phone that has to ask before it interrupts asks before it takes the sound as well, or the
        place of a mirror that waits. It waits for the answer to its ``POST /mirror``; the reason of a
        refusal is in the error."""
        if p.perm("interrupt") == "play_now":
            return
        elsewhere = await self.sound.playing() if self._idle() else ()
        if self._idle() and self.mirror is None and not elsewhere:
            return
        if any("answer" in r and r["sender_key"] == p.key for r in self.requests.values()):
            raise ApiError("conflict", "The TV is already asking about this phone")
        media = {
            "type": "mirror",
            "ref": {"mirror_id": command_id},
            "title": MIRROR_TITLES[sound],
            "subtitle": None,
            "source": None,
            "artwork": None,
            "duration": None,
            "live": True,
        }
        outcome = await self.ask_person(
            p.sender(),
            p.key,
            media,
            command_id=command_id,
            elsewhere=elsewhere,
            timeout=self.config.mirror_ask_timeout,
        )
        if outcome == "expired":
            raise ApiError("expired", "Nobody allowed this at the TV in time")
        if outcome != "play_now":
            raise ApiError("forbidden", "Mirroring was not allowed at the TV")

    async def mirror_signal(self, p: Principal, message: Any) -> None:
        schemas.validate("mirror_signal", message)
        if (
            self.mirror is None
            or self.mirror["mirror_id"] != message["mirror_id"]
            or self.mirror["sender_key"] != p.key
        ):
            raise ApiError("not_found", "No such mirroring session")
        receiver = self.registry.mirror_receiver
        if receiver is not None:
            try:
                await asyncio.wait_for(
                    receiver.signal(
                        message["mirror_id"], {k: v for k, v in message.items() if k in ("sdp", "candidate")}
                    ),
                    CALL_TIMEOUT,
                )
            except TimeoutError:
                # Reported to the phone on its socket; the socket itself stays open.
                LOG.warning(
                    "Mirroring %s: a signal took longer than %.0f s", message["mirror_id"], CALL_TIMEOUT
                )
                raise ApiError(
                    "unavailable", "The TV took too long to handle the phone's video link"
                ) from None

    async def mirror_stop(
        self, p: Principal, mirror_id: str | None = None, *, restore_focus: bool = True
    ) -> dict[str, Any]:
        """``restore_focus=False``: the person went to the home screen, so no app is brought back."""
        p.require_role("owner", "device")
        if self.mirror is None or (mirror_id and self.mirror["mirror_id"] != mirror_id):
            raise ApiError("not_found", "No such mirroring session")
        if self.mirror["kind"] == "airplay":  # like Stop on what plays: its phone is not paired
            self.airplay.stop(restore_focus=restore_focus)
            return {"ok": True}
        if not (p.is_owner or self.mirror["sender_key"] == p.key):
            raise ApiError("forbidden", "Only the sender or the TV can stop mirroring")
        await self._stop_mirror(restore_focus=restore_focus)
        return {"ok": True}

    async def mirror_show(self, p: Principal, mirror_id: str, shown: bool) -> dict[str, Any]:
        """The TV app: the mirror went behind something else, or is wanted in front again. Behind, nothing
        is decoded, shown or heard, and the phone is told; its connection stays."""
        p.require_role("owner")
        async with self._mirror_turn:
            mirror = self.mirror
            if mirror is None or mirror["mirror_id"] != mirror_id:
                raise ApiError("not_found", "No such mirroring session")
            if "background" not in mirror or mirror["state"] != "live":
                raise ApiError("conflict", "This mirroring session cannot wait in the background")
            if mirror["background"] == (not shown):
                return {"ok": True}
            mirror["background"] = not shown
            mirror["resuming"] = shown  # until the phone's picture comes
            LOG.info("Mirroring %s: %s", mirror_id, "in front again" if shown else "in the background")
            self._emit("mirror", lambda v: view_mirror(self.mirror, v) if v.role != "guest" else None)
            self.background.mirror_changed()
            if shown:
                self._open_surface("mirror", mirror_id)
                if mirror.get("sounds"):  # (a sample household has no such key)
                    await self.background.take_sound("mirror")
            else:
                self._close_surface("mirror", mirror_id, restore_focus=False)
            turned = False
            with contextlib.suppress(Exception):
                turned = await asyncio.wait_for(
                    self.registry.mirror_receiver.background(mirror_id, not shown), CALL_TIMEOUT
                )
            if self.mirror is not mirror:  # ended meanwhile
                self.sound.release("mirror")
                raise ApiError("not_found", "No such mirroring session")
            if not turned:
                LOG.warning("Mirroring %s: it could not change; stopping", mirror_id)
                await self._stop_mirror(restore_focus=False)
                raise ApiError("unavailable", "The mirroring session ended")
            if not shown:
                self.sound.release("mirror")
            report = getattr(self.registry.mirror_receiver, "state", None)
            resuming = callable(report) and getattr(report(mirror_id), "resuming", False)
            if shown and not resuming and mirror["resuming"]:  # it has come, or nobody would say so
                mirror["resuming"] = False
                self._emit("mirror", lambda v: view_mirror(self.mirror, v) if v.role != "guest" else None)
        return {"ok": True}

    async def mirror_raise(self, p: Principal, mirror_id: str, covered: Any = None) -> dict[str, Any]:
        """The TV app: Home may have minimized the player's window, and is over again. ``covered``: the
        TV app's own windows are over it only since so many seconds; it matters what happened before."""
        p.require_role("owner")
        if covered is not None and (isinstance(covered, bool) or not isinstance(covered, int | float)):
            raise ApiError("invalid_request", "covered is a number of seconds")
        async with self._mirror_turn:
            if self.mirror is None or self.mirror["mirror_id"] != mirror_id:
                raise ApiError("not_found", "No such mirroring session")
            raise_window = getattr(self.registry.mirror_receiver, "raise_window", None)
            raised = False
            if self.mirror["kind"] == "webrtc" and callable(raise_window):
                with contextlib.suppress(Exception):
                    raised = await asyncio.wait_for(raise_window(mirror_id, covered), CALL_TIMEOUT)
            if not raised:
                raise ApiError("conflict", "This mirroring session cannot be brought to the front")
        return {"ok": True}

    async def _over_mirror(self, item: dict[str, Any]) -> None:
        """A cast that shows a picture has opened over a mirror: that one waits, or ends if it cannot."""
        mirror = self.mirror
        if mirror is None or mirror["kind"] != "webrtc" or mirror["state"] != "live":
            return
        if mirror.get("background") or item["media"]["type"] in MUSIC:
            return
        LOG.info("Mirroring %s: a cast opened over it", mirror["mirror_id"])
        if "background" in mirror:
            with contextlib.suppress(ApiError):  # it ended meanwhile
                await self.mirror_show(self.owner(), mirror["mirror_id"], False)
        else:
            await self._stop_mirror(restore_focus=False)

    async def mirror_stats(self, p: Principal, mirror_id: str | None) -> dict[str, Any]:
        """What the running mirror measures (for the phone that sends it, and the TV)."""
        p.require_role("owner", "device")
        if self.mirror is None or self.mirror["mirror_id"] != mirror_id:
            raise ApiError("not_found", "No such mirroring session")
        if not (p.is_owner or self.mirror["sender_key"] == p.key):
            raise ApiError("forbidden", "Only the sender or the TV can see how mirroring runs")
        measure = getattr(self.registry.mirror_receiver, "stats", None)
        stats = await asyncio.wait_for(measure(mirror_id), CALL_TIMEOUT) if callable(measure) else None
        if stats is None:
            raise ApiError("unavailable", "This mirroring session measures nothing")
        return dict(stats)

    async def _mirror_state(self, mirror_id: str, message: Mapping[str, Any]) -> None:
        """Apply a mirror state change, from ``send_signal({"state": ...})`` or ``subscribe``."""
        if self.mirror is None or self.mirror["mirror_id"] != mirror_id:
            return
        if message.get("state") in ("connecting", "live"):
            self.mirror.update({k: message[k] for k in _MIRROR_KEYS if k in message})
            self._emit("mirror", lambda v: view_mirror(self.mirror, v) if v.role != "guest" else None)
            self.background.mirror_changed()
        elif message.get("state") in ("ended", "failed"):
            await self._stop_mirror()

    def _on_mirror_state(self, state: Any) -> None:
        """Listener for the optional ``MirrorReceiver.subscribe`` (a ``MirrorState``-like object)."""
        message = {k: getattr(state, k, None) for k in ("state", "width", "height")}
        if (audio := getattr(state, "audio", None)) in MIRROR_AUDIO:
            message["audio"] = audio
        message["stalled"] = bool(getattr(state, "stalled", False))
        message["window"] = int(getattr(state, "window", 0))
        message["resuming"] = bool(getattr(state, "resuming", False))
        message["chosen"] = int(getattr(state, "chosen", 0))
        if (focused := getattr(state, "focused", None)) is not None:
            message["focused"] = bool(focused)
        self._spawn(self._mirror_state(str(getattr(state, "mirror_id", "")), message))

    def _mirrors(self, sub: Subscriber) -> bool:
        """Whether this is a control connection of the phone that mirrors now."""
        return self.mirror is not None and sub.kind == "ws" and sub.principal.key == self.mirror["sender_key"]

    def _mirror_connected(self) -> bool:
        return any(self._mirrors(sub) for sub in self.subscribers)

    def _mirror_left(self, reason: str | None, lost: str | None) -> None:
        """The phone's last control connection is gone. A phone that closed it has left, and so has one the
        TV shut out (``reason``). When it broke off, picture and sound, which have a connection of their
        own, may still come: then the mirror waits for the phone to connect again (``_watch_mirror``)."""
        assert self.mirror is not None
        mirror_id = self.mirror["mirror_id"]
        flowing = self.mirror["state"] == "live" and not self.mirror["stalled"]
        if lost is None or reason != "closed" or not flowing:
            LOG.info("Mirroring %s: the phone disconnected (%s); stopping", mirror_id, lost or reason)
            self._spawn(self._stop_mirror())
            return
        LOG.info(
            "Mirroring %s: the phone's control connection broke off (%s) but its picture still comes; it has "
            "%.0f s to connect again",
            mirror_id,
            lost,
            MIRROR_GRACE,
        )
        self._mirror_watch = self.clock.monotonic() + MIRROR_GRACE

    def _watch_mirror(self) -> None:
        """After its phone's control connection broke off: a mirror ends when nothing comes from the phone
        any more, also if it is back (an app that was started anew sends no picture), or when the phone
        stayed away for ``MIRROR_GRACE``."""
        if self.mirror is None or self._mirror_watch is None:
            return
        late = self.clock.monotonic() >= self._mirror_watch
        if late and self._mirror_connected() and not self.mirror["stalled"]:
            self._mirror_watch = None
        elif late or self.mirror["stalled"]:
            reason = (
                "nothing comes from the phone any more" if self.mirror["stalled"] else "the phone stayed away"
            )
            LOG.info("Mirroring %s: %s; stopping", self.mirror["mirror_id"], reason)
            self._mirror_watch = None
            self._spawn(self._stop_mirror())

    async def _stop_mirror(self, *, restore_focus: bool = True) -> None:
        mirror, self.mirror = self.mirror, None
        self._mirror_watch = None
        if mirror is None:
            return
        receiver = self.registry.mirror_receiver
        if receiver is not None:
            await self._quiet(receiver.stop(mirror["mirror_id"]))
        self.sound.release("mirror")
        LOG.info("Mirroring %s stopped", mirror["mirror_id"])
        self._emit("mirror", lambda v: None)
        self._close_surface("mirror", mirror["mirror_id"], restore_focus=restore_focus)
        self.background.mirror_changed(over=restore_focus)

    # ================================================================================================
    # history (opt-in, refs only)
    # ================================================================================================

    def _record_history(self, item: dict[str, Any], cmd: dict[str, Any]) -> None:
        if not self.settings["history.enabled"] or item.get("private") or cmd.get("private"):
            return
        media = item["media"]
        if media["type"] in ("file", "mirror"):
            return  # temporary paths and live screens are never history
        if media["type"] in ("stream", "webpage") and is_signed_url(media["ref"]["url"]):
            return
        if any(
            r[3].get("command_id") == cmd["command_id"] for r in self.store.history(item["sender_key"])[:20]
        ):
            return
        data = {
            "command_id": cmd["command_id"],
            "player": item["player"]["name"],
            "sender": item["sender"],
            "media": {
                "type": media["type"],
                "ref": media["ref"],
                "title": media.get("title"),
                "subtitle": media.get("subtitle"),
                "source": media.get("source"),
                "artwork": None,
                "duration": media.get("duration"),
                "live": bool(media.get("live")),
            },
        }
        self.store.add_history(new_id("h-"), self.clock.time(), item["sender_key"], data)
        self._emit("history", lambda v: {"changed": True}, owner_only=True)

    def _history_rows(self, sender: str | None) -> list[dict[str, Any]]:
        if self.fixture_history is not None and sender is None:
            return list(self.fixture_history)
        return [
            {
                "history_id": hid,
                "at": iso(at),
                "title": data["media"].get("title"),
                "player": data.get("player"),
                "artwork": None,
                "media": data["media"],
                "sender": data.get("sender"),
            }
            for hid, at, _, data in self.store.history(sender)
        ]

    def history_list(self, p: Principal) -> dict[str, Any]:
        p.require_role("owner", "device")
        p.require("history", "This phone may not see history")
        enabled = bool(self.settings["history.enabled"])
        rows = self._history_rows(None if p.is_owner else p.key) if enabled else []
        return {"enabled": enabled, "items": rows}

    def history_delete(self, p: Principal, history_id: str) -> dict[str, Any]:
        p.require_role("owner", "device")
        p.require("history", "This phone may not see history")
        row = self.store.history_row(history_id)
        if row is None or (not p.is_owner and row[2] != p.key):
            raise ApiError("not_found", "Unknown history entry")
        self.store.delete_history(history_id)
        self._emit("history", lambda v: {"changed": True}, owner_only=True)
        return {"deleted": 1}

    def history_clear(self, p: Principal) -> dict[str, Any]:
        p.require_role("owner", "device")
        p.require("history", "This phone may not see history")
        count = self.store.delete_history(sender=None if p.is_owner else p.key)
        if p.is_owner:
            self.fixture_history = None
        self._emit("history", lambda v: {"changed": True}, owner_only=True)
        return {"deleted": count}

    # ================================================================================================
    # players, settings, connections
    # ================================================================================================

    async def players_list(self, p: Principal, media_type: str | None) -> dict[str, Any]:
        p.require_role("owner", "device")
        defaults = self.settings.player_defaults()
        out = []
        for pid in self.registry.players:
            info = await self._player_info(pid)
            if info is None or (media_type and media_type not in info.media_types):
                continue
            available = info.available(media_type)
            out.append(
                {
                    "id": info.id,
                    "name": info.name,
                    "availability": available.state,
                    "installed": info.installed,
                    "reachable": info.reachable,
                    "media_types": list(info.media_types),
                    "verified": info.verified_playback,
                    "note": available.note or info.note,
                    "default_for": sorted(t for t, d in defaults.items() if d == info.id),
                }
            )
        return {"players": out, "defaults": defaults}

    async def players_set_default(self, p: Principal, body: Any) -> dict[str, Any]:
        p.require_role("owner", "device")
        schemas.validate("players_default", body)
        if not self._trusted(p):
            raise ApiError("forbidden", "This phone may not change the TV's default players")
        player = body["player"]
        if player is not None:
            info = await self._player_info(player)
            if info is None or not info.installed or body["type"] not in info.media_types:
                raise ApiError("invalid_request", "That player cannot open this kind of media here")
        self.settings.set(f"players.default.{body['type']}", player)
        self._emit_settings()
        return {"defaults": self.settings.player_defaults()}

    def players_reset(self) -> dict[str, Any]:
        for media_type in list(self.settings.player_defaults()):
            self.settings.set(f"players.default.{media_type}", None)
        self._emit_settings()
        return {"defaults": {}}

    # ================================================================================================
    # updates (CONTRACT section 12): the host's updater does the work; see updates.py
    # ================================================================================================

    def busy_reason(self) -> str | None:
        """What an update would interrupt now: ``playing``, ``mirroring``, ``transfer`` or None."""
        if self.mirror is not None:
            return "mirroring"
        if self.now is not None and self.now.get("status") in ACTIVE_STATUSES:
            return "playing"
        if self.photos is not None and self.photos.get("playing"):
            return "playing"
        if any(t["info"]["state"] in ("receiving", "validating") for t in self.transfers.values()):
            return "transfer"
        return None

    def update_status(self) -> dict[str, Any]:
        return {"busy": self.busy_reason(), "update": self.updates.view()}

    def update_request(self, force: bool) -> dict[str, Any]:
        """Ask the host's updater to run now. While something would be interrupted the TV app must
        ask the person first and then send ``force``."""
        if not self.updates.available:
            raise ApiError("unavailable", "Updates are not set up on this TV")
        busy = self.busy_reason()
        if busy is not None and not force:
            raise ApiError("conflict", f"An update now would stop what is {busy}")
        if force or not self.updates.running:
            self.updates.request(force)
            LOG.info("Update requested%s", " (stopping what plays)" if busy else "")
        self._emit_update()
        return self.updates.view()

    def _emit_update(self) -> None:
        self.updates.refresh()
        view = self.updates.view()
        self._emit("update", lambda v: view, owner_only=True)

    async def _watch_updates(self) -> None:
        while True:
            await asyncio.sleep(self.update_poll)
            if self.updates.after_startup(self.settings["update.auto"]):
                LOG.info("The last update did not finish: asked for another try after start-up")
            if self.updates.refresh():
                self._emit_update()

    def _emit_settings(self) -> None:
        values = self.settings.all()
        self._emit("settings", lambda v: values, owner_only=True)

    # ================================================================================================
    # browser access (CONTRACT section 13): the owner's HTTPS address; see browser_access.py
    # ================================================================================================

    def _emit_browser(self) -> None:
        view = self.browser.view()
        self._emit("browser", lambda v: view, owner_only=True)

    async def _browser_changed(self) -> None:
        """``browser.origin`` or the proxy's place changed: nothing let in the old way stays."""
        self.browser.forget_result()
        for sub in [s for s in self.subscribers if s.principal.transport == "browser"]:
            sub.close("shutdown")  # the web app connects again if the address still works for it
        if self.settings["browser.origin"] is None and self.guests.current() is not None:
            self.guest_end()
        await self.browser.apply()
        self._emit_browser()

    async def browser_off(self) -> dict[str, Any]:
        """Turn off: no address, no LAN port, and a new secret if it is ever set up again."""
        await self.settings_set("browser.origin", None)
        await self.settings_set("browser.proxy_address", None)
        self.browser.forget_secret()
        return self.browser.view()

    def device_settings(self) -> dict[str, Any]:
        return {"settings": {key: self.settings[key] for key in DEVICE_SETTINGS}}

    async def settings_set(self, key: str, value: Any, *, force: bool = False) -> dict[str, Any]:
        """``force``: change how AirPlay works although a phone is connected (it is disconnected)."""
        before = self.settings.get(key)
        airplay = key in ("airplay.enabled", "airplay.access")
        if airplay and self.settings.check(key, value) != before:
            self.airplay.check_change(force)
        checked = self.settings.set(key, value)
        self._emit_settings()
        if key in ("browser.origin", "browser.proxy_address") and checked != before:
            await self._browser_changed()
        elif key == "shortcut.url":
            self._emit_browser()  # it carries the link for the TV's iPhone screen
        if key in ("browser.origin", "tv.name"):
            self._emit("receiver", self._view_receiver)
        if key == "tv.name" and self.on_identity_changed:
            self.on_identity_changed()  # re-advertise the new name over mDNS
        if key == "tv.name":
            self.airplay.renamed()
        if airplay:
            await self.airplay.apply()
        if key == "mirror.fill_landscape":
            self._optional(self.registry.mirror_receiver, "fill_landscape", checked)
        if key == "history.enabled" and not checked:
            self.fixture_history = None
        return {"key": key, "value": checked}

    async def connections_list(self) -> list[dict[str, Any]]:
        out = []
        for cid, connection in self.registry.connections.items():
            try:
                status = await asyncio.wait_for(connection.status(), CALL_TIMEOUT)
                out.append(
                    {
                        "id": status.id,
                        "name": status.name,
                        "state": status.state,
                        "detail": status.detail,
                        "fields": dict(connection.describe()),
                    }
                )
                self.connection_states[cid] = status.state
            except Exception:
                out.append(
                    {"id": cid, "name": cid, "state": "error", "detail": "Not answering", "fields": {}}
                )
        return out

    def _connection(self, cid: Any) -> Any:
        connection = self.registry.connections.get(cid) if isinstance(cid, str) else None
        if connection is None:
            raise ApiError("not_found", "Unknown connection")
        return connection

    async def connection_call(
        self, cid: Any, action: str, values: Any = None, *, force: bool = False
    ) -> dict[str, Any]:
        connection = self._connection(cid)
        if action == "test":
            status = await asyncio.wait_for(connection.test(), 20.0)
        elif action == "configure":
            if not isinstance(values, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in values.items()
            ):
                raise ApiError("invalid_request", "values must map names to strings")
            if cid == self.airplay.id:
                status = await self.airplay.configure(values, force)
            else:
                status = await asyncio.wait_for(connection.configure(values), 20.0)
        elif action == "import":
            use = getattr(connection, "import_from", None)
            if use is None or not isinstance(values, str):
                raise ApiError("invalid_request", "There is no sign-in to use for this")
            status = await asyncio.wait_for(use(values), 20.0)
            if isinstance(status, Problem):
                LOG.info("Connection %s: no sign-in to use (%s)", cid, status.code)
                raise ApiError(status.code, status.message)
            LOG.info("Connection %s: tried the sign-in of %s, %s", cid, values, status.state)
        elif cid == self.airplay.id:
            status = await self.airplay.configure({"enabled": "false"}, force)
        else:
            status = await asyncio.wait_for(connection.disconnect(), 20.0)
        if status.state == "error" and action in ("configure", "import"):
            await self._refresh_connections()  # settings that failed were not kept: say what is in use
        else:
            self.connection_states[cid] = status.state
            self._emit("receiver", self._view_receiver)
        return {"id": status.id, "name": status.name, "state": status.state, "detail": status.detail}

    # ================================================================================================
    # the sweeper: expiry of asks, matches, pairing, invites and idle guests
    # ================================================================================================

    async def _sweeper(self) -> None:
        while True:
            await asyncio.sleep(self.sweep_interval)
            try:
                self.sweep()
            except Exception as error:
                LOG.error("Sweep failed: %s", type(error).__name__)

    def sweep(self) -> None:
        now = self.clock.time()
        for request in [r for r in self.requests.values() if r["expires"] <= now]:
            self._resolve_request(
                request["request_id"],
                "expired",
                detail={"code": "expired", "message": "Nobody answered on the TV"},
            )
        if self.match is not None and self.match["expires"] <= now:
            self._finish_match("expired")
        self.airplay.sweep(now)
        self._watch_mirror()
        if self._launch_due is not None:
            self._launch_again()
        for request in self.pairing.sweep():
            self._pair_finished(request)
        had_offer = self.pairing.offer is not None
        if had_offer and self.pairing.current_offer() is None:
            self._emit("pairing_offer", lambda v: {"offer": None}, owner_only=True)
        if self.guests.expired():
            LOG.info("Guest access expired")
            self._end_guest_sessions(self.guests.end(), "guest_access_ended")
            self._emit_invite()
        idle = self.guests.idle()
        if idle:
            self._end_guest_sessions(idle, "idle")
            self._emit_invite()
        for preview_id in [
            k for k, v in self.previews.items() if now - v["created"] > self.config.preview_lifetime
        ]:
            del self.previews[preview_id]

    # ================================================================================================
    # art
    # ================================================================================================

    async def art_get(self, p: Principal, ref: Any) -> dict[str, Any]:
        """``art.get`` on the local socket: the bytes behind a snapshot's ``/api/v1/art/<id>``
        value, base64 in one bounded line, with the same checks as ``GET /api/v1/art/<id>``."""
        if not isinstance(ref, str) or not 0 < len(ref) <= 300:
            raise ApiError("invalid_request", "path must be an /api/v1/art/… value from the snapshot")
        opaque = ref.removeprefix(ART_PREFIX)
        if "/" in opaque or not opaque:
            raise ApiError("not_found", "Unknown picture")
        body, kind = await self.art_fetch(p, opaque)
        if len(body) > MAX_SOCKET_ART:
            raise ApiError("too_large", "This picture is too large for the local socket")
        return {"mime": kind, "size": len(body), "data": base64.b64encode(body).decode("ascii")}

    async def art_fetch(self, p: Principal, opaque: str) -> tuple[bytes, str]:
        entry = self.art.get(opaque)
        if entry is None:
            raise ApiError("not_found", "Unknown picture")
        if entry.scope == "photos" and not (
            p.is_owner or p.perm("private_albums") or (self.photos and self.photos["sender_key"] == p.key)
        ):
            raise ApiError("forbidden", "This picture is private")
        if entry.scope.startswith("private:") and not (p.is_owner or entry.scope == "private:" + p.key):
            raise ApiError("forbidden", "This picture is private")
        cached = self.art.cached(opaque)
        if cached is not None:
            return cached
        if entry.kind == "airplay":
            raise ApiError("not_found", "This cover is no longer here")  # only ever kept in memory
        if entry.kind == "fixture":
            path = self.art.fixture_path(entry.value)
            if path is None:
                raise ApiError("not_found", "Unknown picture")
            body = path.read_bytes()
            kind = (
                "image/png"
                if path.suffix == ".png"
                else "image/svg+xml"
                if path.suffix == ".svg"
                else "image/jpeg"
            )
        elif entry.kind == "immich":
            source = self.registry.photo_source
            if source is None:
                raise ApiError("unavailable", "Immich is not connected")
            got = await asyncio.wait_for(source.thumbnail(entry.value), 10)
            if got is None:
                raise ApiError("not_found", "Unknown picture")
            body, kind = got
        else:
            result = await self.registry.fetcher.fetch(
                entry.value, max_bytes=5 * 1024 * 1024, headers={"Accept": "image/*"}
            )
            kind = (result.content_type or "").split(";")[0].strip().lower()
            if not result.ok or not kind.startswith("image/") or kind == "image/svg+xml":
                raise ApiError("unavailable", "The picture could not be loaded")
            body = result.body
        self.art.remember(opaque, body, kind)
        return body, kind

    # ================================================================================================
    # fixtures (COUCHLOOM_CAST_TEST=1 only)
    # ================================================================================================

    def load_fixture(self, data: dict[str, Any]) -> None:
        from .fixture import apply_fixture

        apply_fixture(self, data)
