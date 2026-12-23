"""What UxPlay prints, for people: the last lines in memory (``airplay.log``, the doctor's
``--airplay-log``) and the journal under a tag of its own (``journalctl --user -t couchloom-uxplay``).

UxPlay prints names, addresses, device ids, PINs, titles, web addresses and login digests in many
places, so a line is left out unless it has a known shape (``KNOWN``), and what varies in it is
masked. The log is bounded twice: ``KEEP`` lines in memory, ``BURST`` lines per minute anywhere.
"""

from __future__ import annotations

import logging
import re
import socket
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

LOG = logging.getLogger(__name__)
TAG = "couchloom-uxplay"
JOURNAL = Path("/run/systemd/journal/socket")  # Flatpak lets the sandbox reach it too
KEEP = 200
BURST = 30
WINDOW = 60.0
LONGEST = 300
KNOWN = re.compile(
    r"""\W*(?:
    UxPlay\ \d[\w.]*:
    | using\ network\ ports
    | Initialized\ server\ socket
    | raop_rtp_mirror\ starting\ mirroring | raop_rtp_mirror->running\ is\ no\ longer\ true
    | (?:start|changed)\ audio\ connection,\ format
    | lost\ connection\ with\ client
    | rejecting\ new\ connection\ request
    | Client\ authentication\ (?:success|failure)$
    | (?:ERROR:\ )?Error\ initialising\ socket
    | No\ DNS-SD\ Server\ found | DNSServiceRegister\ call\ returned | dnssd_register_\w+\ failed
    | GStreamer\ (?:error|warning) | Required\ gstreamer
    | (?:httpd|raop_\w+):?\ (?:\w+\ )?(?:error|failed)
    | terminate\ called | double\ free | free\(\): | malloc\(\): | corrupted | Segmentation\ fault
    | uxplay:\d+\):\ [\w-]+-(?:CRITICAL|WARNING|ERROR)
    | \S*uxplay:\ (?:error\ while\ loading|symbol\ lookup\ error|\S+:\ version\ )
    )""",
    re.VERBOSE,
)
MASKS = (
    (re.compile(r"\w+://\S+"), "<link>"),
    (re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}"), "<device>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<address>"),
    (re.compile(r"(?<![\w:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?:%\w+)?(?![\w:])"), "<address>"),
    (re.compile(r"\b[0-9A-Fa-f]{16,}\b|\b[\w+/-]{32,}"), "<id>"),
    (re.compile(r"(?<![\w<])~?/[^\s:,;'\"]+"), "<path>"),
    (re.compile(r"\"(?![a-z0-9_.-]+\")[^\"]*\"|'(?![a-z0-9_.-]+')[^']*'"), "<text>"),
)
CONTROL = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|[\x00-\x1f\x7f]+")


def public(line: str, names: tuple[str, ...] = ()) -> str | None:
    """``line`` as anyone may read it, or None when it is not one of the known lines."""
    text = CONTROL.sub("", line).strip()
    if not KNOWN.match(text):
        return None
    for name in names:
        text = text.replace(name, "<name>")
    for pattern, mask in MASKS:
        text = pattern.sub(mask, text)
    return text[:LONGEST]


def to_journal(text: str, warning: bool, path: Path = JOURNAL) -> bool:
    """One entry in the journal, in its native protocol. False where there is no journal."""
    entry = f"SYSLOG_IDENTIFIER={TAG}\nPRIORITY={4 if warning else 6}\nMESSAGE={text}\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as journal:
            journal.setblocking(False)
            journal.sendto(entry.encode(errors="replace"), str(path))
    except OSError:
        return False
    return True


class AirPlayLog:
    def __init__(
        self,
        journal: Callable[[str, bool], bool] = to_journal,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.journal = journal
        self.clock = clock
        self.lines: deque[tuple[float, str]] = deque(maxlen=KEEP)
        self.left_out = 0  # lines of UxPlay that are not shown, or came too fast
        self._window = (0.0, 0)

    def uxplay(self, line: str, names: tuple[str, ...] = ()) -> None:
        text = public(line, names)
        start, count = self._window
        now = self.clock()
        if not 0 <= now - start < WINDOW:
            start, count = now, 0
        if text is None or count >= BURST:
            self.left_out += bool(line.strip())
            return
        self._window = (start, count + 1)
        self._add(now, f"uxplay: {text}", False)

    def note(self, text: str, warning: bool = False) -> None:
        """What the receiver did with it: started, ended, stopped and why. Never held back."""
        self._add(self.clock(), text, warning)

    def _add(self, now: float, text: str, warning: bool) -> None:
        self.lines.append((now, text))
        if not self.journal(text, warning):
            LOG.log(logging.WARNING if warning else logging.INFO, "AirPlay: %s", text)

    def view(self) -> dict[str, Any]:
        return {"lines": list(self.lines), "left_out": self.left_out}
