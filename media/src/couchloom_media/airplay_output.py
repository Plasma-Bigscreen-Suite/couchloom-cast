"""What UxPlay prints, turned into the state of an AirPlay session (pure: no process, no clock).

UxPlay has no control interface: its log lines on stdout are the only account of who connected,
what is shown and which PIN to type. ``UxPlayOutput.feed`` takes them one by one; ``airplay.py``
runs the program and reads the result. The lines (checked against 1.73.7) hold device names,
addresses and hardware ids, so they are never logged; only what a screen needs is kept here.
"""

from __future__ import annotations

import re

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
ACCEPTED = re.compile(r"Accepted IPv[46] client on socket (\d+)")
CLOSED = re.compile(r"Connection closed on socket (\d+)")
REQUEST = re.compile(r"connection request from (.*) \([^()]*\) with deviceID = ")
PIN = re.compile(r'CLIENT MUST NOW ENTER PIN = "(\d{4})"')
AUDIO = re.compile(r"(?:start|changed) audio connection, format (\S+)")
RATE = re.compile(r"on_video_rate = (-?[\d.]+)")
PROGRESS = re.compile(r"audio progress \(min:sec\): *(\d+):(\d+); .*track length (\d+):(\d+)")
FIELDS = {"Title": "title", "Artist": "artist", "Album": "album"}
FAILURES = (
    ("Error initialising socket", "port_in_use"),
    ("No DNS-SD Server found", "no_mdns"),
    ("DNSServiceRegister call returned", "no_mdns"),
    ("Required gstreamer plugin", "codecs"),
)
VIDEO_ENDS = ("on_video_stop", "hls video has sent EOS", "video has finished", "Unsupported HLS streaming")


def clean(text: str, limit: int) -> str | None:
    return CONTROL.sub(" ", text).strip()[:limit].strip() or None


class UxPlayOutput:
    def __init__(self) -> None:
        self.ready = False  # its sockets are open
        self.accepted = 0  # connections its server took: proof that it still works
        self.failure: str | None = None  # a reason from AIRPLAY_REASONS: it runs, but is of no use
        self._reset()

    def _reset(self) -> None:
        self.clients: set[str] = set()
        self.pin: str | None = None
        self.device: str | None = None
        self.mirroring = self.video = self.audio = False
        self.paused = False
        self.title: str | None = None
        self.artist: str | None = None
        self.album: str | None = None
        self.covers = 0  # how many covers arrived: the file changed
        self.position: float | None = None
        self.duration: float | None = None
        self._in_metadata = False

    @property
    def in_metadata(self) -> bool:
        """The next lines say what plays."""
        return self._in_metadata

    @property
    def kind(self) -> str | None:
        """``video`` (an app handed over a stream), ``screen``, ``audio`` or None."""
        return "video" if self.video else "screen" if self.mirroring else "audio" if self.audio else None

    def feed(self, raw: str) -> None:
        line = ANSI.sub("", raw)
        if self._in_metadata:
            name, sep, value = line.partition(": ")
            if sep and name in FIELDS:
                setattr(self, FIELDS[name], clean(value, 200))
                return
            self._in_metadata = bool(line.strip())  # an empty line ends the block
        if "=Audio Metadata=" in line:
            self._in_metadata = True
            self.title = self.artist = self.album = None
        elif found := PROGRESS.search(line):
            minutes, seconds, long_minutes, long_seconds = map(int, found.groups())
            self.position, self.duration = minutes * 60.0 + seconds, long_minutes * 60.0 + long_seconds
        elif found := ACCEPTED.search(line):
            self.accepted += 1
            self.clients.add(found[1])
        elif found := CLOSED.search(line):
            self.clients.discard(found[1])
            if not self.clients:
                self._reset()
        elif found := PIN.search(line):
            self.pin = found[1]
        elif found := REQUEST.search(line):  # the phone got past the PIN or password
            self.device, self.pin = clean(found[1], 64), None
        elif "raop_rtp_mirror starting mirroring" in line:
            self.mirroring = True
        elif "raop_rtp_mirror->running is no longer true" in line:
            self.mirroring = False
        elif found := AUDIO.search(line):
            self.audio = not found[1].startswith("AAC-ELD")  # AAC-ELD is the sound of a mirrored screen
        elif "on_video_play: location" in line:
            self.video, self.paused = True, False
        elif found := RATE.search(line):
            self.paused = float(found[1]) == 0
        elif any(end in line for end in VIDEO_ENDS):
            self.video = self.paused = False
        elif "coverart size" in line:
            self.covers += 1
        elif "lost connection with client" in line:
            self._reset()
        elif "Initialized server socket(s)" in line:
            self.ready = True
        else:
            self.failure = next((reason for text, reason in FAILURES if text in line), self.failure)
