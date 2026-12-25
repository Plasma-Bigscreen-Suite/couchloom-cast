"""Updates (CONTRACT section 12): what the host's updater did last, and asking it to run now.

The updater (``packaging/update``) runs on the host, outside the Flatpak's sandbox, from a systemd
user timer every night and from a path unit when ``request`` appears. It and the receiver share
one folder, ``<state dir>/update``: ``~/.local/share/couchloom-cast/update`` for the per-user
install and, inside the Flatpak, the app's own data folder
(``~/.var/app/<app id>/data/couchloom-cast/update`` on the host). The receiver writes ``request``
there and reads ``state.json``, which only the updater writes. Nothing in the sandbox can start
anything on the host; the host's own path unit notices the file.

The receiver also asks by itself, once after each start-up (its own start, so also the TV's and the
session's, and the TV waking from sleep), when the updater's last run did not end with the TV up to
date: systemd's timer catches up on a night that was missed, not on a run that failed or was cut off.
"""

from __future__ import annotations

import fcntl
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from couchloom_protocol import schemas
from couchloom_protocol.schemas import SchemaError

from .util import Clock, iso, private_dir, write_private

REQUEST = "request"
STATE = "state.json"
LOCK = "lock"  # the updater holds it (flock) while it runs
START_SECONDS = 60.0  # a request the updater has not started on by then is reported as not started
STALE_SECONDS = 6 * 3600.0  # longer than any run (it waits at most 4 hours for playback to end)
STARTUP_SECONDS = 60.0  # after a start-up: time for the network, and for an update that restarted us
RETRY_SECONDS = 15 * 60.0  # never sooner after the start of the last run, however often the TV wakes
WAKE_SECONDS = 30.0  # the wall clock ran this much further than the monotonic one: the TV slept


def _seconds(instant: Any) -> float | None:
    if not isinstance(instant, str):
        return None
    try:
        value = datetime.fromisoformat(instant.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()


class Updates:
    """The ``update`` block of the owner snapshot, from the updater's ``state.json``."""

    def __init__(self, folder: Path, version: str, clock: Clock):
        self.folder = folder
        self.version = version
        self.clock = clock
        self.requested_at: float | None = None
        self.missed: dict[str, Any] | None = None  # the receiver's own result: a request nobody took
        self._stamp: tuple[int, int] | None = None
        self._state: dict[str, Any] | None = None
        self._last_view: dict[str, Any] | None = None
        self._cut_off: str | None = None  # the phase_at of a run that is known to be over
        self._startup_at: float | None = clock.monotonic()  # None: nothing left to do for it
        self._ahead = clock.time() - clock.monotonic()
        self._read()

    def _read(self) -> None:
        path = self.folder / STATE
        try:
            stat = path.stat()
        except OSError:
            self._stamp, self._state = None, None
            return
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp == self._stamp:
            return
        self._stamp = stamp
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            schemas.validate("update_state", state)
        except (OSError, ValueError, SchemaError):
            state = None  # half written or not ours: keep what the TV shows until it is whole again
            self._stamp = None
        if state is not None:
            self._state = state

    def view(self) -> dict[str, Any]:
        now = self.clock.time()
        state = self._state or {}
        phase = state.get("phase", "idle")
        last = state.get("last")
        phase_at = _seconds(state.get("phase_at"))
        if phase != "idle" and (
            phase_at is None or now - phase_at > STALE_SECONDS or state["phase_at"] == self._cut_off
        ):
            # The updater stopped in the middle (stopped, or the TV lost power) and never said so.
            phase = "idle"
            last = {
                "outcome": "failed",
                "reason": "interrupted",
                "detail": None,
                "from": state.get("version"),
                "to": state.get("latest"),
                "trigger": (last or {}).get("trigger", "timer"),
                "at": state.get("phase_at"),
            }
        if self.requested_at is not None:
            started = _seconds(state.get("started_at"))
            if started is not None and started >= self.requested_at - 1:
                self.requested_at = None  # the updater has it now
            elif now - self.requested_at > START_SECONDS:
                self.missed = {
                    "outcome": "failed",
                    "reason": "not_started",
                    "detail": None,
                    "from": state.get("version") or self.version,
                    "to": None,
                    "trigger": "request",
                    "at": iso(now),
                }
                self.requested_at = None
            else:
                phase = "requested"
        if self.missed is not None:
            missed_at = _seconds(self.missed["at"]) or 0.0
            if last is None or (_seconds(last.get("at")) or 0.0) < missed_at:
                last = self.missed
        return {
            "available": self._state is not None,
            "version": state.get("version") or self.version,
            "install": state.get("install"),
            "phase": phase,
            "phase_at": state.get("phase_at"),
            "latest": state.get("latest"),
            "checked_at": state.get("checked_at"),
            "requested_at": iso(self.requested_at) if self.requested_at is not None else None,
            "last": last,
        }

    @property
    def available(self) -> bool:
        return self._state is not None

    @property
    def running(self) -> bool:
        """Asked, or the updater is at work: a second request would change nothing."""
        return self.view()["phase"] != "idle"

    def request(self, force: bool) -> None:
        """Leave ``request`` for the host's path unit (written whole, then renamed into place)."""
        now = self.clock.time()
        private_dir(self.folder)
        write_private(self.folder / REQUEST, json.dumps({"force": bool(force), "at": iso(now)}))
        self.requested_at = now
        self.missed = None

    def _at_work(self) -> bool:
        """Whether an updater is running: it holds the lock, which ends with its process."""
        try:
            with open(self.folder / LOCK, "rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
        return False

    def _unfinished(self) -> bool:
        """Whether the last run ended without the TV being up to date, and none is running."""
        state = self._state or {}
        if state.get("phase", "idle") != "idle":
            if self._at_work():
                return False
            self._cut_off = state["phase_at"]  # the TV shows it as interrupted from now on
            return True
        return (state.get("last") or {}).get("outcome") in ("failed", "skipped")

    def after_startup(self, auto: bool) -> bool:
        """Called every few seconds. Once after a start-up or waking, leave a request when the last
        run is unfinished and automatic updates are on; True when it did. The updater then does
        what a night run does: it waits for playback to end and checks the host's timer."""
        now, monotonic = self.clock.time(), self.clock.monotonic()
        if now - monotonic - self._ahead > WAKE_SECONDS:
            self._startup_at = monotonic
        self._ahead = now - monotonic
        if self._startup_at is None or monotonic - self._startup_at < STARTUP_SECONDS:
            return False
        self._read()  # the updater may have finished since the last look
        if not self._unfinished() or not auto or (self.folder / REQUEST).exists():
            self._startup_at = None
            return False
        started = _seconds((self._state or {}).get("started_at"))
        if started is not None and 0 <= now - started < RETRY_SECONDS:
            return False  # later, if it is still unfinished then
        self._startup_at = None
        body = {"force": False, "auto": True, "at": iso(now)}
        try:
            write_private(self.folder / REQUEST, json.dumps(body))
        except OSError:  # a full disk: the next start-up or the night tries again
            return False
        return True

    def refresh(self) -> bool:
        """Read ``state.json`` again if it changed; True when the view is different."""
        self._read()
        view = self.view()
        changed = view != self._last_view
        self._last_view = view
        return changed
