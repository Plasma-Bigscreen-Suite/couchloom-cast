"""What a mirroring session measures: enough to tell a phone that sends little from a window that
does not take pictures. Seconds and bits per second; a value nobody measured is None, never 0.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any


class Rate:
    """Events (or amounts) per second over the last ``WINDOW`` seconds."""

    WINDOW = 2.0

    def __init__(self, started: float) -> None:
        self._started = started
        self._events: deque[tuple[float, float]] = deque()

    def add(self, now: float, amount: float = 1) -> None:
        self._events.append((now, amount))
        self._trim(now)

    def _trim(self, now: float) -> None:
        while self._events and self._events[0][0] <= now - self.WINDOW:
            self._events.popleft()

    def value(self, now: float) -> float:
        self._trim(now)
        return sum(amount for _at, amount in self._events) / max(min(self.WINDOW, now - self._started), 0.1)


class VideoStats:
    """Counts one session's pictures on their way: received, decoded, shown.

    A *stall* is the time from the first packet of a new picture after one shown to the next shown:
    long when a picture takes seconds to arrive, to decode or to be taken by the window; not when the
    phone's screen simply stands still and sends nothing.
    """

    BLOCKED = 0.25  # a picture the window has not taken after this long is back-pressure

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        now = clock()
        self.packets = self.received = self.decoded = self.shown = self.restarts = 0
        self.blocked = 0.0  # seconds spent waiting for the window
        self.longest_stall = 0.0
        self._received, self._decoded, self._shown = Rate(now), Rate(now), Rate(now)
        self._bits, self._blocked = Rate(now), Rate(now)
        self._pictures: deque[int] = deque(maxlen=32)  # timestamps counted, newest last
        self._waiting: float | None = None  # first new picture since the last shown one
        self._handed: float | None = None  # when the window got the picture it is taking

    def packet(self, timestamp: int, size: int) -> None:
        now = self.clock()
        self.packets += 1
        self._bits.add(now, size * 8)
        # A sender probes the link with empty packets and with repeated ones: neither is a picture.
        if not size or timestamp in self._pictures:
            return
        self._pictures.append(timestamp)
        self.received += 1
        self._received.add(now)
        if self._waiting is None:
            self._waiting = now

    def picture_decoded(self) -> None:
        self.decoded += 1
        self._decoded.add(self.clock())

    def resumed(self) -> None:
        """Back from the background: the pictures that nobody was to see were not waited for."""
        self._waiting = None

    def handed_over(self) -> None:
        self._handed = self.clock()

    def _taken(self, now: float) -> None:
        if self._handed is not None:
            self.blocked += now - self._handed
            self._blocked.add(now, now - self._handed)
            self._handed = None

    def refused(self) -> None:
        """The window went away instead of taking the picture."""
        self._taken(self.clock())

    def picture_shown(self) -> float:
        """Returns how long this picture was waited for."""
        now = self.clock()
        self._taken(now)
        self.shown += 1
        self._shown.add(now)
        stall = 0.0 if self._waiting is None else now - self._waiting
        self._waiting = None
        self.longest_stall = max(self.longest_stall, stall)
        return stall

    def backpressure(self) -> bool:
        now = self.clock()
        return (self._handed is not None and now - self._handed > self.BLOCKED) or self._blocked.value(
            now
        ) > 0.5

    def wire(self, **known: Any) -> dict[str, Any]:
        """The contract's ``video`` block; ``known`` are the values other parts measured."""
        now = self.clock()
        return {
            "codec": None,
            "decoder": "software",
            "width": None,
            "height": None,
            "received_fps": round(self._received.value(now), 1),
            "decoded_fps": round(self._decoded.value(now), 1),
            "presented_fps": round(self._shown.value(now), 1),
            "bitrate": round(self._bits.value(now)),
            "packets_lost": None,
            "jitter": None,
            "dropped": 0,
            "pending": 0,
            "longest_stall": round(self.longest_stall, 3),
            "renderer": {"backpressure": self.backpressure(), "restarts": self.restarts},
        } | known

    def summary(self, dropped: int) -> str:
        return (
            f"{self.packets} packets, pictures {self.received} received, {self.decoded} decoded, "
            f"{self.shown} shown, {dropped} skipped; window blocked {self.blocked:.1f} s, "
            f"restarted {self.restarts} time(s); longest stall {self.longest_stall:.1f} s"
        )
