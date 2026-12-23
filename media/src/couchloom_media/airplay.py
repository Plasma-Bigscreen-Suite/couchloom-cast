"""The AirPlay receiver: a supervised UxPlay (https://github.com/FDH2/UxPlay) ``Connection``.

UxPlay is a separate GPL-3.0 program: bundled in the Flatpak, or the distribution's own package on
a per-user install. This module

- finds the ``uxplay`` binary (configured path or ``$PATH``), the options it knows (``-h``) and the
  GStreamer decoders it needs;
- starts exactly one, with ``argv`` only (no shell) and a private options file instead of the
  person's ``~/.uxplayrc``; the password is in that file, never in ``argv``;
- keeps it running: a program that ends is started again after a growing pause, one that cannot get
  its ports or reach Avahi is stopped and tried again. After ``GIVE_UP`` failures in a row the reason
  is ``failing``, and it is still tried every few minutes;
- makes sure that it works, not only that it exists: its server has to take a connection, and its
  name has to be announced. When either is missing for long, it is started again, but never while a
  phone is connected;
- reads its output on a pseudo terminal (on a pipe it would be held back for minutes) and tells the
  receiver who is connected, what is shown and which PIN to show (``airplay_state``);
- says "connected" (reachable) only while the program runs *and* its name really resolves as
  ``_airplay._tcp`` through Avahi. Anything less is ``error`` with the reason.

UxPlay's lines name devices and addresses: only what ``airplay_log.public`` lets through reaches the
log.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import logging
import os
import re
import secrets
import shutil
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from couchloom_protocol.constants import AIRPLAY_ACCESS, AIRPLAY_PASSWORD_PATTERN
from couchloom_protocol.ports import AirPlayHealth, AirPlaySession, AirPlayState, ServiceStatus
from couchloom_protocol.sandbox import flatpak_id
from dbus_next import BusType, Message, MessageType
from dbus_next.aio import MessageBus

from .airplay_log import AirPlayLog
from .airplay_output import UxPlayOutput
from .private import private_dir, read_private_json, remove, write_private_json

LOG = logging.getLogger(__name__)
NOTES = (
    "Screen Mirroring (picture and sound) and music from any app work. Video handed over by an app "
    "works from the YouTube app only.",
    "Protected video (Netflix, the Apple TV app and other DRM services) cannot be shown.",
    "AirPlay carries no links: the TV does not learn which video or app is mirrored. Use the "
    "Couchloom Shortcut or the web app for links.",
    "Open TCP and UDP ports {base}–{last} and UDP 5353 (mDNS) if the TV runs a firewall.",
)
REASONS = {
    "not_installed": "UxPlay is not installed on this TV",
    "codecs": "The TV lacks the H.264 or AAC decoders AirPlay needs (gstreamer1.0-libav)",
    "password_missing": "Choose an AirPlay password first",
    "access_unsupported": "The installed UxPlay is too old for a password",
    "port_in_use": "Another program uses the AirPlay ports",
    "no_mdns": "Avahi is not running, so phones cannot find the TV",
    "starting": "AirPlay is starting",
    "stopped": "AirPlay stopped by itself and is being started again",
    "not_visible": "Running, but not visible on the network yet",
    "not_answering": "AirPlay does not answer and is being started again",
    "failing": "AirPlay is not running: it keeps stopping. It is tried again every few minutes",
}
VIDEO_DECODERS = {"avdec_h264", "vah264dec", "vaapih264dec", "v4l2h264dec"}
ELEMENTS = (*sorted(VIDEO_DECODERS), "avdec_aac", "avdec_alac")
DECODER_CHECK = (
    "import gi\ngi.require_version('Gst', '1.0')\nfrom gi.repository import Gst\nGst.init(None)\n"
    f"print('checked', ' '.join(n for n in {ELEMENTS!r} if Gst.ElementFactory.find(n)))\n"
)
DEVICE_ID = re.compile(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}")
NAME = re.compile(r"[^\x00-\x1f\x7f]{1,48}")
PASSWORD = re.compile(AIRPLAY_PASSWORD_PATTERN)
BACKOFF = (1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 300.0)
RECHECK = 60.0  # between looks for what was missing: the program, a decoder, a password
GIVE_UP = 5  # failures in a row until the reason is "failing"
PATIENCE = (90.0, 180.0)  # seconds without an answer, and without its name on the network
ANSWER_TIMEOUT = 5.0
VERSION = re.compile(r"UxPlay (?:version )?(\d[\w.]{0,15})")
STEADY = 60.0  # after running this long, the next failure starts again at the shortest pause
MAX_COVER = 5 * 1024 * 1024


class Advertisement:
    """Whether ``name`` is announced as ``_airplay._tcp`` on the local network (Avahi, system bus)."""

    async def announced(self, name: str) -> bool:
        try:
            bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        except Exception:
            return False
        try:
            reply = await asyncio.wait_for(
                bus.call(
                    Message(
                        destination="org.freedesktop.Avahi",
                        path="/",
                        interface="org.freedesktop.Avahi.Server",
                        member="ResolveService",
                        signature="iisssiu",
                        body=[-1, -1, name, "_airplay._tcp", "local", -1, 0],
                    )
                ),
                5,
            )
            return reply.message_type == MessageType.METHOD_RETURN
        except Exception:
            return False
        finally:
            bus.disconnect()


class ScreenSaver:
    """Keeps the TV from dimming or locking while a phone's picture is on it, through the session's
    ``org.freedesktop.ScreenSaver``. (UxPlay's own ``-scrsv`` aborts when the service refuses.)"""

    def __init__(self) -> None:
        self.bus: MessageBus | None = None
        self._lock = asyncio.Lock()

    async def hold(self, on: bool) -> None:
        async with self._lock:
            if on and self.bus is None:
                with contextlib.suppress(Exception):
                    self.bus = await MessageBus(bus_type=BusType.SESSION).connect()
                    request = Message(
                        destination="org.freedesktop.ScreenSaver",
                        path="/org/freedesktop/ScreenSaver",
                        interface="org.freedesktop.ScreenSaver",
                        member="Inhibit",
                        signature="ss",
                        body=["Couchloom Cast", "AirPlay picture"],
                    )
                    await asyncio.wait_for(self.bus.call(request), 5)
            elif not on and self.bus is not None:
                self.bus.disconnect()  # the service drops the hold of a client that left
                self.bus = None


async def _output(*argv: str) -> tuple[int, str] | None:
    """Exit code and output of a short fixed command; None when it cannot run or hangs."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 20)
    except TimeoutError:
        return None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return proc.returncode or 0, out.decode(errors="replace")


async def _decoders(inspect: str = "gst-inspect-1.0", python: str = sys.executable) -> set[str] | None:
    """The decoders GStreamer has, from ``gst-inspect-1.0`` or its Python binding. None when this
    TV has neither: then nothing is known, and UxPlay itself will say what is missing."""
    found = set()
    for name in ELEMENTS:
        result = await _output(inspect, "--exists", name)
        if result is None:
            break
        if result[0] == 0:
            found.add(name)
    else:
        return found
    result = await _output(python, "-I", "-c", DECODER_CHECK)
    words = result[1].split() if result else []
    return set(words[1:]) if words[:1] == ["checked"] else None


class UxPlayConnection:
    id = "airplay"

    def __init__(
        self,
        config_dir: Path,
        state_dir: Path,
        *,
        room_name: Callable[[], str] = lambda: "Living room",
        advertisement: Advertisement | None = None,
        screen_saver: ScreenSaver | None = None,
        decoders: Callable[[], Awaitable[set[str] | None]] = _decoders,
        which: Callable[[str], str | None] = shutil.which,
        bundled: bool | None = None,
        stop_timeout: float = 5.0,
        backoff: tuple[float, ...] = BACKOFF,
        steady: float = STEADY,
        look: tuple[float, float] = (1.0, 30.0),
        linger: float = 2.0,
        pause_after: float = 3.0,
        patience: tuple[float, float] = PATIENCE,
        answer_timeout: float = ANSWER_TIMEOUT,
        log: AirPlayLog | None = None,
    ):
        self.path = Path(config_dir) / "media" / "airplay.json"
        self.state_dir = Path(state_dir) / "airplay"
        self.room_name = room_name
        self.advertisement = advertisement or Advertisement()
        self.screen_saver = screen_saver or ScreenSaver()
        self.decoders = decoders
        self.which = which
        self.bundled = (
            flatpak_id() is not None and which("uxplay") is not None if bundled is None else bundled
        )
        self.stop_timeout = stop_timeout
        self.backoff = backoff
        self.steady = steady
        self.look = look  # seconds between looks at the announcement: until it is there, and after
        self.linger = linger  # a phone that changes from mirroring to an app's video sends nothing between
        self.pause_after = pause_after  # UxPlay prints the position every second while music plays
        self.patience = patience
        self.answer_timeout = answer_timeout
        self.log = log or AirPlayLog()
        self.health = AirPlayHealth()
        self.checked_at: float | None = None  # when it last proved to work
        self._fault: str | None = None  # why a program that still ran was stopped
        self._useless = asyncio.Event()
        self._news = asyncio.Event()  # UxPlay printed something
        self.proc: asyncio.subprocess.Process | None = None
        self.name: str | None = None
        self._wanted: str | None = None  # the name asked for, before a number was added to it
        self.visible = False
        self.reason: str | None = None
        self.output = UxPlayOutput()
        self._listeners: list[Callable[[AirPlayState], None]] = []
        self._last: AirPlayState | None = None
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._holds: set[asyncio.Task[None]] = set()
        self._showing = False
        self._session: AirPlaySession | None = None
        self._cover: tuple[int, bytes | None] = (0, None)
        self._ending: asyncio.TimerHandle | None = None
        self._pausing: asyncio.TimerHandle | None = None
        self._quiet = False  # no position for a while: the music is paused

    # -- settings -----------------------------------------------------------------------------
    def settings(self) -> dict[str, Any]:
        try:
            data = read_private_json(self.path) or {}
        except (PermissionError, ValueError):
            data = {}
        access = data.get("access")
        if access not in AIRPLAY_ACCESS:
            access = "anyone" if data.get("pin") is False else "pin"  # files from before 0.4
        password, mac = data.get("password"), data.get("mac")
        return {
            "enabled": data.get("enabled") is True,
            "access": access,
            "password": password if isinstance(password, str) and PASSWORD.fullmatch(password) else None,
            "name": data.get("name") if isinstance(data.get("name"), str) else None,
            "remember": data.get("remember", True) is not False,
            "allow": [d for d in data.get("allow", []) if isinstance(d, str) and DEVICE_ID.fullmatch(d)],
            "block": [d for d in data.get("block", []) if isinstance(d, str) and DEVICE_ID.fullmatch(d)],
            "takeover": data.get("takeover") is True,
            "port": data.get("port") if isinstance(data.get("port"), int) else 7100,
            "binary": data.get("binary") if isinstance(data.get("binary"), str) else None,
            "mac": mac if isinstance(mac, str) and DEVICE_ID.fullmatch(mac) else None,
        }

    def _write(self, data: Mapping[str, Any]) -> None:
        write_private_json(self.path, {k: v for k, v in data.items() if v is not None})

    def password_set(self) -> bool:
        return self.settings()["password"] is not None

    def binary(self) -> str | None:
        configured = self.settings()["binary"]
        if configured:
            return configured if Path(configured).is_file() else None
        return self.which("uxplay")

    def notes(self) -> list[str]:
        base = self.settings()["port"]
        return [n.format(base=base, last=base + 2) for n in NOTES]

    def describe(self) -> Mapping[str, Any]:
        s = self.settings()

        def entry(key: str, label: str, value: Any, secret: bool = False) -> dict[str, Any]:
            return {"key": key, "label": label, "secret": secret, "value": value}

        return {
            "id": self.id,
            "name": "AirPlay",
            "fields": [
                entry("enabled", "AirPlay receiver", s["enabled"]),
                entry("access", "Who can use it", s["access"]),
                entry("password", "Password", None, secret=True),
                entry("name", "Name on iPhone", s["name"] or self.room_name()),
                entry("remember", "Remember phones that entered the PIN", s["remember"]),
                entry("allow", "Only these devices", s["allow"]),
                entry("block", "Never these devices", s["block"]),
                entry("takeover", "A new phone may take over", s["takeover"]),
            ],
            "notes": self.notes(),
        }

    # -- state for the receiver ---------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def airplay_state(self) -> AirPlayState:
        return AirPlayState(
            available=self.binary() is not None,
            running=self.running and self.output.ready,
            visible=self.running and self.visible,
            reason=self.reason if self._task is not None else None,
            pin=self.output.pin,
            session=self._session,
            health=self.health,
            device=self.output.device,
        )

    def airplay_log(self) -> dict[str, Any]:
        return self.log.view()

    def subscribe(self, listener: Callable[[AirPlayState], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def _changed(self) -> None:
        state = self.airplay_state()
        showing = state.session is not None and state.session.kind != "audio"
        if showing != self._showing:
            self._showing = showing
            task = asyncio.create_task(self.screen_saver.hold(showing))
            self._holds.add(task)
            task.add_done_callback(self._holds.discard)
        if state != self._last:
            self._last = state
            for listener in list(self._listeners):
                listener(state)

    def _set(self, reason: str | None) -> None:
        if reason != self.reason:
            self.reason = reason
            LOG.info("AirPlay: %s", reason or "ready")
        self._changed()

    def _artwork(self) -> bytes | None:
        """The cover UxPlay wrote for the current track; read once per cover."""
        if self._cover[0] != self.output.covers:
            body = None
            with contextlib.suppress(OSError), open(self.state_dir / "cover", "rb") as handle:
                body = handle.read(MAX_COVER + 1)
            picture = body and len(body) <= MAX_COVER and body.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n"))
            self._cover = (self.output.covers, body if picture else None)
        return self._cover[1]

    def _feed(self, line: str) -> None:
        out = self.output
        playing = out.in_metadata  # titles, which may look like anything
        out.feed(line)
        if not (playing or out.in_metadata):
            self.log.uxplay(line, (out.device,) if out.device else ())
        self._news.set()
        if "audio progress" in line:
            self._quiet = False
            if self._pausing is not None:
                self._pausing.cancel()
            self._pausing = asyncio.get_running_loop().call_later(self.pause_after, self._paused)
        self._update_session()

    def _paused(self) -> None:
        self._pausing = None
        self._quiet = True
        self._update_session()

    def _update_session(self) -> None:
        out, old = self.output, self._session
        if out.kind is None and old is not None and out.clients:
            if self._ending is None:
                self._ending = asyncio.get_running_loop().call_later(self.linger, self._end)
            return
        if self._ending is not None:
            self._ending.cancel()
            self._ending = None
        if out.kind is None:
            self._session = None
            self._cover = (out.covers, None)
        else:
            sound = out.kind == "audio"
            self._session = AirPlaySession(
                session_id=old.session_id if old else "a-" + secrets.token_hex(8),
                kind=out.kind,
                device=out.device or (old.device if old else None),
                paused=self._quiet if sound else out.paused,
                title=out.title if sound else None,
                artist=out.artist if sound else None,
                album=out.album if sound else None,
                artwork=self._artwork() if sound else None,
                position=out.position if sound else None,
                duration=out.duration if sound else None,
            )
            if old is None:
                LOG.info("AirPlay session %s started (%s)", self._session.session_id, out.kind)
        if self._session is None:
            if self._pausing is not None:
                self._pausing.cancel()
                self._pausing = None
            self._quiet = False
            if old is not None:
                LOG.info("AirPlay session %s ended", old.session_id)
        self._changed()

    def _end(self) -> None:
        self._ending = None
        self._session, old = None, self._session
        LOG.info("AirPlay session %s ended", old.session_id if old else "?")
        self._changed()

    # -- the program --------------------------------------------------------------------------
    def _wanted_name(self) -> str:
        """The name to announce. UxPlay takes one that starts with a dash for an option."""
        name = self.settings()["name"] or self.room_name()
        return name.strip().lstrip("-")[:48].strip() or "Couchloom Cast"

    async def unique_name(self, wanted: str) -> str:
        name = wanted
        for n in range(2, 10):
            if not await self.advertisement.announced(name):
                return name
            name = f"{wanted} {n}"
        return name

    def argv(self, binary: str, name: str, known: set[str]) -> list[str]:
        """``known``: the options this UxPlay lists; older ones miss some, and refuse to start."""
        s = self.settings()
        argv = [binary, "-n", name, "-nh", "-p", str(s["port"]), "-fs"]
        if os.environ.get("WAYLAND_DISPLAY"):
            argv += ["-vs", "waylandsink"]
        for option in ("hls", "nofreeze"):
            if option in known:
                argv.append("-" + option)
        if "m" in known:
            argv += ["-m", s["mac"]]
        if "ca" in known:
            argv += ["-ca", str(self.state_dir / "cover")]
        if s["access"] == "pin":
            argv.append("-pin")
            if s["remember"]:
                argv += ["-reg", str(self.state_dir / "registered")]
        if s["allow"]:
            argv.append("-restrict")
            for device in s["allow"]:
                argv += ["-allow", device]
        for device in s["block"]:
            argv += ["-block", device]
        if s["takeover"]:
            argv.append("-nohold")
        return argv

    async def _prepare(self) -> list[str] | str:
        """The command to run, or the reason there is none."""
        binary, s = self.binary(), self.settings()
        if binary is None:
            return "not_installed"
        if s["access"] == "password" and s["password"] is None:
            return "password_missing"
        listed = await _output(binary, "-h")
        known = set(re.findall(r"^-([A-Za-z0-9]+)", listed[1], re.MULTILINE)) if listed else set()
        version = VERSION.search(listed[1]) if listed else None
        self.health = replace(self.health, version=version[1] if version else None)
        if s["access"] == "password" and "pw" not in known:
            return "access_unsupported"
        found = await self.decoders()
        if found is not None and not (found & VIDEO_DECODERS and "avdec_aac" in found):
            return "codecs"
        private_dir(self.state_dir)
        if s["mac"] is None:
            # UxPlay's identity: a random, locally administered address that stays the same, so phones
            # know the TV again and the network card's own address is not announced
            octets = bytes([secrets.randbits(8) & 0xFC | 0x02]) + secrets.token_bytes(5)
            self._write({**s, "mac": ":".join(f"{o:02X}" for o in octets)})
        options = self.state_dir / "options"
        remove(options)
        fd = os.open(options, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as handle:
            if s["access"] == "password":
                handle.write(f"pw {s['password']}\n")
        wanted = self._wanted_name()
        if self.name is None or self._wanted != wanted:
            self.name, self._wanted = await self.unique_name(wanted), wanted
        return self.argv(binary, self.name, known)

    def _environment(self) -> dict[str, str]:
        env = dict(os.environ, UXPLAYRC=str(self.state_dir / "options"))
        env.setdefault("GST_PLUGIN_FEATURE_RANK", "vah264dec:MAX")  # the GPU decodes when it can
        return env

    async def _run_once(self, argv: list[str]) -> None:
        """Run UxPlay until it ends or turns out to be of no use."""
        self.output, self.visible, self._fault = UxPlayOutput(), False, None
        self.proc = None
        loop = asyncio.get_running_loop()
        master, slave = os.openpty()
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=slave,
                stderr=slave,
                cwd=str(self.state_dir),
                env=self._environment(),
                start_new_session=True,
            )
        except OSError as error:
            os.close(master)
            self.log.note(f"UxPlay could not be started ({type(error).__name__})", warning=True)
            return
        finally:
            os.close(slave)
        self.health = replace(self.health, running_since=time.time())
        self.log.note(f"UxPlay {self.health.version or '(unknown version)'} started")
        self._useless = useless = asyncio.Event()
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        rest = ""

        def readable() -> None:
            nonlocal rest
            try:
                data = os.read(master, 65536)
            except OSError:  # EIO: the other side is closed
                data = b""
            if not data:
                loop.remove_reader(master)
                return
            *lines, rest = re.split(r"[\r\n]", (rest + decoder.decode(data)).replace("\r\n", "\n"))
            rest = rest[-4096:]
            for line in lines:
                self._feed(line)
            if self.output.failure is not None:
                useless.set()

        loop.add_reader(master, readable)
        watch = asyncio.create_task(self._watch())
        waits = [asyncio.create_task(self.proc.wait()), asyncio.create_task(useless.wait())]
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (watch, *waits):
                task.cancel()
            await self._terminate()
            loop.remove_reader(master)
            os.close(master)
            failure, self.output, self.visible = self.output.failure, UxPlayOutput(), False
            self.output.failure = failure
            self.health = replace(self.health, running_since=None)
            self._quiet = False
            self._update_session()
            remove(self.state_dir / "cover")

    async def _terminate(self) -> None:
        proc = self.proc
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), self.stop_timeout)
            except TimeoutError:
                proc.kill()
                await proc.wait()

    async def _answers(self) -> bool:
        """Whether UxPlay's server takes a connection. The kernel would accept one for a program that
        hangs, so UxPlay's own line about it counts. Nothing is sent: UxPlay takes a request for a
        phone, which could keep a real one out."""
        out, accepted = self.output, self.output.accepted
        try:
            async with asyncio.timeout(self.answer_timeout):
                _reader, writer = await asyncio.open_connection("127.0.0.1", self.settings()["port"] + 1)
                try:
                    await self._printed(lambda: out.accepted > accepted)
                finally:
                    writer.close()
        except (OSError, TimeoutError):
            return False
        # Until it is closed there too, this connection looks like a phone's.
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(1):
                await self._printed(lambda: not out.clients)
        return True

    async def _printed(self, check: Callable[[], bool]) -> None:
        while not check():
            self._news.clear()
            await self._news.wait()

    async def _watch(self) -> None:
        """Look again and again whether phones can find UxPlay and connect to it."""
        loop, looks = asyncio.get_running_loop(), 0
        answered = seen = loop.time()
        while True:
            await asyncio.sleep(self.look[1] if self.visible or looks > 10 else self.look[0])
            if self.output.clients or self._session is not None:
                answered = seen = loop.time()  # it works; a look that fails must not end what plays
                continue
            answers = self.output.ready and await self._answers()
            announced = self.output.ready and await self.advertisement.announced(self.name or "")
            now = loop.time()
            if answers:
                answered, self.checked_at = now, time.time()
            if announced:
                seen = now
            late = now - answered >= self.patience[0]
            if self.output.clients or self._session is not None:
                continue  # a phone came in the meantime
            if late or now - seen >= self.patience[1]:
                self._fault = "not_answering" if late else "not_visible"
                self._useless.set()
                return
            if not self.output.ready:
                continue
            looks += 1
            self.visible = announced
            if announced:
                self._set(None)
            elif looks >= 3:
                self._set("not_visible")

    async def _supervise(self) -> None:
        loop, failures = asyncio.get_running_loop(), 0
        self._set("starting")
        while True:
            try:
                argv = await self._prepare()
                if isinstance(argv, str):
                    if argv != self.reason:
                        self.log.note(f"AirPlay cannot start: {REASONS[argv]}", warning=True)
                    self._set(argv)
                    await asyncio.sleep(min(RECHECK, self.backoff[-1]))
                    continue
                started = loop.time()
                await self._run_once(argv)
                # One that was stopped for not working did not have a good run, however long it took.
                if self._fault is None and loop.time() - started >= self.steady:
                    failures = 0
            except Exception as error:  # whatever it is: AirPlay must not stay dead without a word
                self.log.note(f"AirPlay could not be prepared ({type(error).__name__})", warning=True)
                self.proc, self.output, self._fault = None, UxPlayOutput(), None
            pause = self.backoff[min(failures, len(self.backoff) - 1)]
            failures += 1
            self._ended(failures, pause)
            await asyncio.sleep(pause)
            self.health = replace(self.health, restarts=self.health.restarts + 1)

    def _ended(self, failures: int, pause: float) -> None:
        """Say and remember why it does not run now."""
        reason = self.output.failure or self._fault or "stopped"
        status = self.proc.returncode if self.proc is not None else None
        self.health = replace(
            self.health, last_exit_at=time.time(), last_exit_reason=reason, last_exit_status=status
        )
        self.log.note(
            f"UxPlay ended ({reason}, exit status {'none' if status is None else status}), failure "
            f"{failures} in a row; starting it again in {pause:g} s",
            warning=True,
        )
        # What a person can put right stays the reason; the others say that it keeps happening.
        lasting = failures >= GIVE_UP and reason in ("stopped", "not_answering")
        self._set("failing" if lasting else reason)

    async def _restart(self) -> None:
        """Stop the one that runs, then start one again when AirPlay is on. Never two at once."""
        async with self._lock:
            await self._halt()
            if self.settings()["enabled"]:
                self.reason = None
                self._task = asyncio.create_task(self._supervise())
            self._changed()

    async def _halt(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            self.log.note("AirPlay is stopped: turned off, changed, or its session was ended")
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.proc = None

    async def start(self) -> ServiceStatus:
        if self._task is None:
            await self._restart()
        return await self.status()

    async def end_session(self) -> None:
        """UxPlay cannot be told to drop a phone: restart it, which takes about a second."""
        if self._task is not None:
            await self._restart()

    async def close(self) -> None:
        async with self._lock:
            await self._halt()
            self._changed()

    # -- Connection ---------------------------------------------------------------------------
    async def status(self) -> ServiceStatus:
        if not self.settings()["enabled"]:
            return ServiceStatus(self.id, "AirPlay", "off")
        if self.binary() is None:
            return ServiceStatus(self.id, "AirPlay", "unsupported", REASONS["not_installed"])
        if self.running and self.visible:
            return ServiceStatus(self.id, "AirPlay", "connected", f"Visible as {self.name}")
        if self._task is None:
            return ServiceStatus(self.id, "AirPlay", "error", "Not running")
        reason = self.reason or "starting"
        state = "unsupported" if reason in ("not_installed", "codecs") else "error"
        return ServiceStatus(self.id, "AirPlay", state, REASONS[reason])

    async def test(self) -> ServiceStatus:
        return await self.status()

    async def configure(self, values: Mapping[str, Any]) -> ServiceStatus:
        """Store what is given and start, stop or restart the program when something changed (the
        TV's name included)."""
        current = self.settings()
        data = dict(current)

        def refuse(detail: str) -> ServiceStatus:
            return ServiceStatus(self.id, "AirPlay", "error", detail)

        for key in ("enabled", "remember", "takeover"):
            if key in values:
                value = values[key]
                data[key] = value is True or str(value).lower() in ("true", "1", "on", "yes")
        if "access" in values:
            if values["access"] not in AIRPLAY_ACCESS:
                return refuse("Choose anyone, pin or password")
            data["access"] = values["access"]
        if "password" in values:
            if not PASSWORD.fullmatch(str(values["password"])):
                return refuse("Use 6 to 64 letters, digits or signs, without spaces or quotes")
            data["password"] = str(values["password"])
        if "name" in values:
            name = str(values["name"]).strip()
            if name and not NAME.fullmatch(name):
                return refuse("Use a name of up to 48 characters")
            data["name"] = name or None
        for key in ("allow", "block"):
            if key in values:
                items = (
                    values[key]
                    if isinstance(values[key], list)
                    else str(values[key]).replace(",", " ").split()
                )
                if any(not DEVICE_ID.fullmatch(str(i)) for i in items):
                    return refuse("Device ids look like 01:23:45:67:89:AB")
                data[key] = [str(i).upper() for i in items]
        if data != current:
            self._write(data)
        renamed = self._task is not None and self._wanted not in (None, self._wanted_name())
        if data != current or renamed or data["enabled"] is not (self._task is not None):
            await self._restart()
        return await self.status()

    async def disconnect(self) -> ServiceStatus:
        return await self.configure({"enabled": False})
