"""The TV app's model layer: the receiver's snapshot, as QML sees it.

It holds no state of its own. It keeps the latest owner snapshot, applies events, sends
commands, and turns wire seconds into the milliseconds that PlayerOverlay and SeekBar use
(exactly once, here) and milliseconds from a seek back into seconds.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from . import timefmt
from .hostapps import BridgeApps
from .images import ArtStore
from .sandbox import flatpak_id
from .snapshot import NeedsSnapshot, apply_event
from .uisocket import Backend

log = logging.getLogger(__name__)

# Commands the app may send (CONTRACT §8). Anything else is refused before it reaches the socket.
COMMANDS = {
    "pairing.offer",
    "pairing.cancel",
    "pairing.decide",
    "guest.open",
    "guest.extend",
    "guest.end",
    "request.decide",
    "match.choose",
    "match.cancel",
    "queue.move",
    "queue.remove",
    "queue.skip",
    "queue.retry",
    "queue.clear",
    "control.play",
    "control.pause",
    "control.stop",
    "control.seek",
    "control.seek_by",
    "control.next",
    "control.previous",
    "control.captions",
    "control.volume_up",
    "control.volume_down",
    "control.mute",
    "control.unmute",
    "control.shuffle",
    "control.repeat",
    "photos.next",
    "photos.previous",
    "photos.goto",
    "photos.play",
    "photos.pause",
    "photos.options",
    "photos.control",
    "mirror.stop",
    "mirror.show",  # added 2026-12-28 (CONTRACT section 16)
    "mirror.raise",  # added 2026-12-29 (the same)
    "tv.window",
    "airplay.close_pin",
    "mirror.stats",  # asked for only while the connection details are on screen
    "recovery.choose",
    "settings.get",
    "settings.set",
    "devices.list",
    "devices.set_permission",
    "devices.revoke",
    "connections.list",
    "connections.test",
    "connections.configure",
    "connections.disconnect",
    "connections.import",  # Couchside's Music Assistant sign-in, read by the receiver itself
    "commands.get",
    "commands.show",
    "players.list",
    "players.set_default",
    "players.reset",
    "history.list",
    "history.delete",
    "history.clear",
    "history.replay",
    "tv.rename",
    "hello",
    "info",
    "update.request",  # added 2026-12-23 (CONTRACT section 12)
    "browser.test",  # added 2026-12-23 (CONTRACT section 13)
    "browser.config",
    "browser.off",
    "art.get",  # an older receiver without it answers "Unknown command": placeholders then
}
# Other Bigscreen apps the TV app hands over to (T18 Open Couchside, T20 Find in Stremio).
APPS = {"couchside": "io.github.shreyasajj.Couchside", "stremio": "io.github.shreyasajj.StremioTV"}
TICK_MS, CLOCK_MS = 250, 1000  # the position of what plays; the clock and countdowns
UNDER_A_PANEL_MS = 5000


class CastModel(QObject):
    snapshotChanged = Signal()
    historyChanged = Signal()
    connectionChanged = Signal()
    playbackChanged = Signal()
    clockChanged = Signal()
    artChanged = Signal()
    mirrorStatsChanged = Signal()
    awakeChanged = Signal()
    commandDetailChanged = Signal()
    commandFinished = Signal(str, str, bool, "QVariant", "QVariant")  # id, command, ok, result, error
    notice = Signal(str, str)  # text, icon name

    def __init__(
        self,
        backend: Backend,
        *,
        fixture_mode: bool = False,
        clock: datetime | None = None,
        art_store: ArtStore | None = None,
        host_apps: BridgeApps | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._backend = backend
        # Inside the Flatpak the other TV apps are reached through Bigscreen Bridge (hostapps.py).
        self._host_apps = host_apps if host_apps is not None else (BridgeApps() if flatpak_id() else None)
        self._art = art_store or ArtStore()
        self._art_requests: dict[str, str] = {}
        self._art_revision = 0
        self._fixture = fixture_mode
        self._fixed_now = clock
        self._snapshot: dict[str, Any] = {}
        self._history: list[dict[str, Any]] = []
        self._connection = "connecting"
        self._pending: dict[str, str] = {}
        self._position_ms = 0.0
        self._said_hello = False
        self._mirror_stats: dict[str, Any] = {}
        self._mirror_stats_for = ""
        self._command_detail: dict[str, Any] = {}
        self._command_detail_for = ""
        self._art_unsupported = False
        self.launched: list[str] = []  # fixture mode: apps that would have been started
        backend.message.connect(self._on_message)
        backend.stateChanged.connect(self._on_state)
        self._ticker = QTimer(self)
        self._ticker.timeout.connect(self._tick)
        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(CLOCK_MS)
        self._clock_timer.timeout.connect(self.clockChanged)
        if not fixture_mode:
            self._clock_timer.start()
        self._awake = True
        self._visible = True
        self._window: dict[str, bool] | None = None  # what the receiver is told about the app window

    def start(self) -> None:
        self._backend.start()

    # -- time --------------------------------------------------------------------------------

    def now(self) -> datetime:
        if self._fixed_now is not None:
            return self._fixed_now
        return datetime.now(UTC)

    def _local(self, moment: datetime) -> datetime:
        # Fixtures show their instants as written (UTC), so pictures do not depend on the machine.
        return moment if self._fixture else moment.astimezone()

    @Property(str, notify=clockChanged)
    def clockText(self) -> str:
        return timefmt.clock_text(self._local(self.now()))

    @Slot(str, result=str)
    def timeOf(self, instant: str) -> str:
        moment = timefmt.parse_instant(instant)
        return timefmt.clock_text(self._local(moment)) if moment else ""

    @Slot(str, result=int)
    def daysAgo(self, instant: str) -> int:
        """Whole calendar days between an instant and today on this TV (0 today, 1 yesterday)."""
        moment = timefmt.parse_instant(instant)
        if not moment:
            return -1
        return (self._local(self.now()).date() - self._local(moment).date()).days

    @Slot(str, result=str)
    def dateText(self, instant: str) -> str:
        """A day in the TV's language ("Sunday, 20 December")."""
        return self._day(instant, "dddd, d MMMM")

    @Slot(str, result=str)
    def shortDate(self, instant: str) -> str:
        """A day for a narrow place ("20 Dec")."""
        return self._day(instant, "d MMM")

    def _day(self, instant: str, pattern: str) -> str:
        from PySide6.QtCore import QDate, QLocale

        moment = timefmt.parse_instant(instant)
        if not moment:
            return ""
        day = self._local(moment).date()
        return QLocale().toString(QDate(day.year, day.month, day.day), pattern)

    @Slot(str, result=str)
    def countdown(self, instant: str) -> str:
        return timefmt.countdown_text(timefmt.parse_instant(instant), self.now())

    @Slot(str, result=float)
    def secondsUntil(self, instant: str) -> float:
        moment = timefmt.parse_instant(instant)
        return max(0.0, (moment - self.now()).total_seconds()) if moment else 0.0

    @Slot("QVariant", result=str)
    def durationText(self, seconds) -> str:
        return timefmt.duration_text(seconds if isinstance(seconds, (int, float)) else None)

    # -- in the background ---------------------------------------------------------------------

    @Property(bool, notify=awakeChanged)
    def awake(self) -> bool:
        """Whether anything here should move: false while another program has the keyboard, or nothing of
        this app is on the screen."""
        return self._awake

    @Slot()
    def questionShown(self) -> None:
        """Said before its window opens, which takes the keyboard from what plays."""
        if not self._fixture:
            self._set_window({**(self._window or {"front": False, "shown": False}), "asking": True})

    @Slot(bool, bool, bool, bool, bool)
    def windowState(self, awake: bool, visible: bool, front: bool, shown: bool, asking: bool) -> None:
        """``awake``: one of our windows has the keyboard; ``visible``: one is on the screen, perhaps under
        a panel. ``front`` and ``shown`` are the same of the app window alone, for the receiver;
        ``asking``: a question is on the screen."""
        if self._fixture:
            return
        returned = (awake and not self._awake) or (visible and not self._visible)
        changed, self._awake, self._visible = awake != self._awake, awake, visible
        if changed:
            self.awakeChanged.emit()
        self._pace()
        if returned:  # what stood still is brought up to date at once
            self.clockChanged.emit()
            self._tick()
        self._set_window({"front": front, "shown": shown, "asking": asking})

    def _set_window(self, window: dict[str, bool]) -> None:
        if window != self._window:
            self._window = window
            self._tell_window()

    def _tell_window(self) -> None:
        if self._window is not None and self._said_hello:
            self._send("tv.window", self._window, quiet=True)

    def _pace(self) -> None:
        """Nothing is counted for a screen nobody sees, and only now and then under a panel."""
        for timer, interval in ((self._clock_timer, CLOCK_MS), (self._ticker, TICK_MS)):
            timer.setInterval(interval if self._awake else UNDER_A_PANEL_MS)
        seen = self._awake or self._visible
        for timer, wanted in ((self._clock_timer, not self._fixture), (self._ticker, self._moving())):
            if not (seen and wanted):
                timer.stop()
            elif not timer.isActive():
                timer.start()

    # -- snapshot ----------------------------------------------------------------------------

    @Property("QVariantMap", notify=snapshotChanged)
    def snapshot(self) -> dict:
        """All but the history. Each binding on this gets a copy of the whole at every event, and the
        history can have 500 entries."""
        return self._snapshot

    @Property("QVariantList", notify=historyChanged)
    def history(self) -> list:
        return self._history

    @Property(bool, constant=True)
    def fixtureMode(self) -> bool:
        return self._fixture

    @Property(str, notify=connectionChanged)
    def connection(self) -> str:
        return self._connection

    @Property(bool, notify=snapshotChanged)
    def ready(self) -> bool:
        return bool(self._snapshot)

    @Property("QVariant", notify=snapshotChanged)
    def surface(self):
        return self._snapshot.get("surface")

    def _on_state(self, state: str) -> None:
        if state != "online":
            self._said_hello = False
            self._pending = {k: c for k, c in self._pending.items() if c != "mirror.stats"}
        if state != self._connection:
            self._connection = state
            self.connectionChanged.emit()

    def _on_message(self, message: dict) -> None:
        kind = message.get("type")
        if kind == "snapshot":
            if not self._said_hello and self._art_requests:  # lost with the connection: asked for again
                self._art_requests.clear()
                self._art_revision += 1
                self.artChanged.emit()
            self._set_history(message.get("history") or [])
            self._set_snapshot({key: value for key, value in message.items() if key != "history"})
            if self._connection != "online":
                self._connection = "online"
                self.connectionChanged.emit()
            if not self._said_hello:
                # Tells the receiver the TV app is up, so it does not start another for a surface.
                self._said_hello = bool(self._send("hello", {"client": "tv"}, quiet=True))
                self._tell_window()
            if self._command_detail_for:
                self.followCommand(self._command_detail_for)  # it may have changed in the meantime
        elif kind == "event":
            if not self._snapshot:
                return
            if message.get("session_id") not in (None, self._snapshot.get("session_id")):
                self._backend.resync()
                return
            try:
                self._set_snapshot(apply_event(self._snapshot, message))
            except NeedsSnapshot as why:
                log.info("Taking a new snapshot: %s", why)
                self._backend.resync()
                return
            if message.get("event") == "history":
                self._send("history.list", {}, quiet=True)
            elif message.get("event") == "command":
                self._set_command_detail(message.get("data"))
        elif "id" in message and "ok" in message:
            command = self._pending.pop(str(message.get("id")), "")
            ok = bool(message.get("ok"))
            if command == "art.get":
                self._on_art(str(message.get("id")), ok, message.get("result"), message.get("error"))
                return
            if command == "history.list":
                result = message.get("result")
                if ok and isinstance(result, dict) and isinstance(result.get("items"), list):
                    self._set_history(result["items"])
                return
            if command in ("hello", "tv.window"):  # an older receiver doesn't know the second
                return
            if command == "commands.get":
                self._set_command_detail(message.get("result") if ok else None)
                return
            if command == "mirror.stats":
                # An older receiver doesn't know the command: then nothing is measured.
                result = message.get("result")
                self._set_mirror_stats(result if ok and isinstance(result, dict) else {})
                return
            error = message.get("error") if not ok else None
            if not ok:
                log.info("Command %s failed: %s", command, (error or {}).get("code"))
            self.commandFinished.emit(str(message.get("id")), command, ok, message.get("result"), error)

    def _set_history(self, history: list[dict[str, Any]]) -> None:
        self._history = history
        self.historyChanged.emit()

    def _set_snapshot(self, snapshot: dict) -> None:
        self._snapshot = snapshot
        self.snapshotChanged.emit()
        self._update_playback()

    # -- playback (the one seconds -> milliseconds boundary) ---------------------------------

    def _now_playing(self) -> dict:
        return self._snapshot.get("now_playing") or {}

    def _position_seconds(self) -> float | None:
        np = self._now_playing()
        if not np:
            return None
        rate = np.get("rate") if np.get("status") == "playing" else 0.0
        return timefmt.interpolate_position(
            np.get("position"), np.get("position_at"), rate, self.now(), self._duration_seconds()
        )

    def _duration_seconds(self) -> float | None:
        np = self._now_playing()
        value = np.get("duration")
        if value is None:
            value = (np.get("media") or {}).get("duration")
        return float(value) if isinstance(value, (int, float)) else None

    def _update_playback(self) -> None:
        self._position_ms = timefmt.seconds_to_ms(self._position_seconds())
        self._pace()
        self.playbackChanged.emit()

    def _moving(self) -> bool:
        return not self._fixture and self.playing

    def _tick(self) -> None:
        self._position_ms = timefmt.seconds_to_ms(self._position_seconds())
        self.playbackChanged.emit()

    @Property(float, notify=playbackChanged)
    def positionMs(self) -> float:
        return self._position_ms

    @Property(float, notify=playbackChanged)
    def durationMs(self) -> float:
        return timefmt.seconds_to_ms(self._duration_seconds())

    @Property(bool, notify=playbackChanged)
    def playing(self) -> bool:
        return self._now_playing().get("status") == "playing" and bool(self._now_playing().get("rate"))

    @Property(bool, notify=playbackChanged)
    def seekable(self) -> bool:
        np = self._now_playing()
        media = np.get("media") or {}
        return (
            "seek" in (np.get("capabilities") or [])
            and not media.get("live")
            and (self._duration_seconds() or 0) > 0
        )

    @Property(bool, notify=playbackChanged)
    def live(self) -> bool:
        np = self._now_playing()
        return bool(np) and (bool((np.get("media") or {}).get("live")) or not self.seekable)

    @Slot(str, result=bool)
    def can(self, capability: str) -> bool:
        return capability in (self._now_playing().get("capabilities") or [])

    @Slot(float, result=str)
    def seekMs(self, position_ms: float) -> str:
        """A seek from PlayerOverlay/SeekBar: milliseconds back to wire seconds."""
        if not self.seekable:
            return ""
        # Seekable means a known duration: a seek past the end goes to the end.
        seconds = min(timefmt.ms_to_seconds(position_ms), self._duration_seconds() or 0.0)
        return self.control("seek", seconds)

    @Slot(str, "QVariant", result=str)
    def control(self, action: str, value=None) -> str:
        np = self._now_playing()
        if not np:
            return ""
        args: dict[str, Any] = {"item_id": np.get("item_id"), "command_id": str(uuid.uuid4())}
        if value is not None:
            args["value"] = value
        return self.send(f"control.{action}", args)

    # -- commands ----------------------------------------------------------------------------

    @Slot(str, "QVariantMap", result=str)
    def send(self, command: str, args: dict | None = None) -> str:
        return self._send(command, args, quiet=False)

    def _send(self, command: str, args: dict | None, *, quiet: bool) -> str:
        if command not in COMMANDS:
            log.warning("Refusing an unknown command %s", command)
            return ""
        request_id = uuid.uuid4().hex[:12]
        payload = {"id": request_id, "command": command, **(args or {})}
        if not self._backend.send(payload):
            if quiet:
                return ""
            self.notice.emit("The receiver isn’t reachable. Try again in a moment.", "network-disconnect")
            return ""
        self._pending[request_id] = command
        return request_id

    @Slot(str, result=bool)
    def pending(self, command: str) -> bool:
        return command in self._pending.values()

    @Slot()
    def retry(self) -> None:
        retry = getattr(self._backend, "retry_now", None)
        if retry:
            retry()
        else:
            self._backend.resync()

    # -- mirroring ---------------------------------------------------------------------------

    @Property("QVariantMap", notify=mirrorStatsChanged)
    def mirrorStats(self) -> dict:
        """The latest `mirror.stats` answer; empty until one came, a value None when not measured."""
        return self._mirror_stats

    @Slot(str)
    def requestMirrorStats(self, mirror_id: str) -> None:
        """Ask how a mirroring session runs. One question at a time, and never a message about it."""
        if mirror_id != self._mirror_stats_for:
            self._mirror_stats_for = mirror_id
            self._set_mirror_stats({})
        if not self.pending("mirror.stats"):
            self._send("mirror.stats", {"mirror_id": mirror_id}, quiet=True)

    def _set_mirror_stats(self, stats: dict) -> None:
        if stats != self._mirror_stats:
            self._mirror_stats = stats
            self.mirrorStatsChanged.emit()

    # -- how a cast went ---------------------------------------------------------------------

    @Property("QVariantMap", notify=commandDetailChanged)
    def commandDetail(self) -> dict:
        """The receiver's `detail` for the followed cast; empty until it said something."""
        return self._command_detail

    @Slot(str)
    def followCommand(self, command_id: str) -> None:
        """Keep `commandDetail` for this cast ("" for none). Its events carry it; the start is asked."""
        if command_id != self._command_detail_for:
            self._command_detail_for = command_id
            self._command_detail = {}
            self.commandDetailChanged.emit()
        if command_id:
            self._send("commands.get", {"command_id": command_id}, quiet=True)

    def _set_command_detail(self, command: Any) -> None:
        if isinstance(command, dict) and command.get("command_id") == self._command_detail_for:
            self._command_detail = command.get("detail") or {}
            self.commandDetailChanged.emit()

    @Property(str, constant=True)
    def connectCommand(self) -> str:
        """What to type in a terminal on this TV to set up a service (adapters, tools/connect.py)."""
        app = flatpak_id()
        return f"flatpak run --command=couchloom-cast-connect {app}" if app else "couchloom-cast-connect"

    # -- artwork and codes -------------------------------------------------------------------

    @Property(int, notify=artChanged)
    def artRevision(self) -> int:
        return self._art_revision

    @Slot("QVariant", result=str)
    def art(self, ref) -> str:
        """An image source for a receiver artwork reference; '' until it has arrived."""
        if not ref or not isinstance(ref, str):
            return ""
        from urllib.parse import quote

        if not self._art.has(ref):
            if self._art_unsupported:
                return ""
            if ref not in self._art_requests.values() and len(self._art_requests) < 16:
                request_id = self._send("art.get", {"path": ref}, quiet=True)
                if request_id:
                    self._art_requests[request_id] = ref
            return ""
        return "image://art/" + quote(ref, safe="")

    def _on_art(self, request_id: str, ok: bool, result, error=None) -> None:
        ref = self._art_requests.pop(request_id, None)
        unknown = not ok and isinstance(error, dict) and error.get("message") == "Unknown command"
        if unknown and not self._art_unsupported:
            log.info("The receiver cannot send pictures over the local socket; showing placeholders")
            self._art_unsupported = True
        stored = ref and ok and isinstance(result, dict) and isinstance(result.get("data"), str)
        if stored and self._art.put(ref, result["data"]):
            self._art_revision += 1
            self.artChanged.emit()

    # -- other apps ----------------------------------------------------------------------------

    @Slot(str, result=bool)
    def appInstalled(self, name: str) -> bool:
        """Whether a Bigscreen app the TV hands over to (APPS) is installed here."""
        if self._fixture:
            return name in APPS
        if self._host_apps is not None:
            return name in APPS and self._host_apps.installed(name)
        from PySide6.QtCore import QStandardPaths

        desktop = APPS.get(name)
        return bool(desktop) and bool(
            QStandardPaths.locate(QStandardPaths.StandardLocation.ApplicationsLocation, desktop + ".desktop")
        )

    @Slot(str, result=bool)
    def launchApp(self, name: str) -> bool:
        """Start another Bigscreen app by its desktop id (fixture mode only records it)."""
        desktop = APPS.get(name)
        if not desktop:
            return False
        if self._fixture:
            self.launched.append(desktop)
            return True
        if self._host_apps is not None:
            if self._host_apps.launch(name, self._app_failed):
                return True
            self._app_failed()
            return False
        from PySide6.QtCore import QProcess

        for program, args in (("kstart", ["--application", desktop]), ("gtk-launch", [desktop])):
            ok, _pid = QProcess.startDetached(program, args)
            if ok:
                return True
        self._app_failed()
        return False

    def _app_failed(self) -> None:
        self.notice.emit("That app couldn’t be started.", "dialog-warning-symbolic")

    @Slot(str, result=str)
    def qr(self, text: str) -> str:
        if not text:
            return ""
        from urllib.parse import quote

        return "image://qr/" + quote(text, safe="")
