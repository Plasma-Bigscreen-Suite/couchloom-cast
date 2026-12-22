"""Optional AirPlay receiver: a supervised UxPlay (https://github.com/FDH2/UxPlay) ``Connection``.

Off by default. Turned on only through ``configure`` (T13/T19). What it does and does not do:

- It detects the ``uxplay`` binary (configured path or ``$PATH``) and the GStreamer decoders it
  needs (H.264: ``avdec_h264`` or ``vaapih264dec``/``v4l2h264dec``; AAC and ALAC: ``avdec_aac``,
  ``avdec_alac``) by asking GStreamer in a fixed helper (no shell, no interpolation).
- It starts UxPlay with ``argv`` only: ``-n <room name> -nh`` (a unique name: when the name is
  already announced on the network by someone else, `` 2``, `` 3`` ... is appended), fixed ports
  (``-p <base>``: three TCP and three UDP ports to open in a firewall, plus UDP 5353 for mDNS),
  ``-fs``, and the access options ``-pin`` (a code shown on the TV for each new phone),
  ``-reg <private file>`` (remember PIN-trusted phones), ``-restrict``/``-allow <id>`` and
  ``-block <id>``; ``-nohold`` only when "a new phone may take over" is chosen.
- ``status`` says ``connected`` (shown as "reachable") only while our own child is running *and*
  the name really resolves as ``_airplay._tcp`` through the ``Advertisement`` probe (Avahi on
  the system bus in production). Anything less is ``error`` with the reason.
- It never claims to know a URL, a YouTube ID or a player from a mirrored picture: AirPlay
  sessions are ``mirror`` media with ``kind: "airplay"`` and no reference.

Honest incompatibilities, shown in the setup screen (``NOTES``).
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import sys
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from couchloom_protocol.ports import ServiceStatus
from dbus_next import BusType, Message, MessageType
from dbus_next.aio import MessageBus

from .private import private_dir, read_private_json, write_private_json

NOTES = (
    "Protected video (for example the Apple TV app and other DRM services) cannot be shown: "
    "UxPlay cannot decrypt it, and only unprotected audio may come through.",
    "AirPlay mirrors the picture; the TV does not learn the link, the YouTube video or the app, "
    "so it cannot hand them to VacuumTube or Stremio. Use the Couchloom Shortcut for that.",
    "Audio-only AirPlay (Control Center → audio output) and Screen Mirroring are supported; "
    '"AirPlay video" from some apps (HLS URL hand-off) depends on the app and may not work.',
    "Open TCP and UDP ports {base}–{last} and UDP 5353 (mDNS) if the TV runs a firewall.",
)
DECODER_CHECK = (
    "import gi\ngi.require_version('Gst', '1.0')\nfrom gi.repository import Gst\nGst.init(None)\n"
    "names = ['avdec_h264', 'vaapih264dec', 'v4l2h264dec', 'avdec_aac', 'avdec_alac', 'autovideosink']\n"
    "print(' '.join(n for n in names if Gst.ElementFactory.find(n)))\n"
)
DEVICE_ID = re.compile(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}")
NAME = re.compile(r"[^\x00-\x1f\x7f]{1,48}")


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


async def _decoders(python: str = sys.executable) -> set[str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            python,
            "-I",
            "-c",
            DECODER_CHECK,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 20)
    except (OSError, TimeoutError):
        return set()
    return set(out.decode().split())


class UxPlayConnection:
    id = "airplay"

    def __init__(
        self,
        config_dir: Path,
        state_dir: Path,
        *,
        room_name: Callable[[], str] = lambda: "Living room",
        advertisement: Advertisement | None = None,
        decoders: Callable[[], Awaitable[set[str]]] = _decoders,
        which: Callable[[str], str | None] = shutil.which,
        settle: float = 3.0,
        stop_timeout: float = 5.0,
    ):
        self.path = Path(config_dir) / "media" / "airplay.json"
        self.state_dir = Path(state_dir) / "airplay"
        self.room_name = room_name
        self.advertisement = advertisement or Advertisement()
        self.decoders = decoders
        self.which = which
        self.settle = settle
        self.stop_timeout = stop_timeout
        self.proc: asyncio.subprocess.Process | None = None
        self.name: str | None = None
        self.last_error: str | None = None

    # -- settings -----------------------------------------------------------------------------
    def settings(self) -> dict[str, Any]:
        try:
            data = read_private_json(self.path) or {}
        except (PermissionError, ValueError):
            data = {}
        return {
            "enabled": data.get("enabled") is True,
            "name": data.get("name") if isinstance(data.get("name"), str) else None,
            "pin": data.get("pin", True) is not False,
            "remember": data.get("remember", True) is not False,
            "allow": [d for d in data.get("allow", []) if isinstance(d, str) and DEVICE_ID.fullmatch(d)],
            "block": [d for d in data.get("block", []) if isinstance(d, str) and DEVICE_ID.fullmatch(d)],
            "takeover": data.get("takeover") is True,
            "port": data.get("port") if isinstance(data.get("port"), int) else 7100,
            "binary": data.get("binary") if isinstance(data.get("binary"), str) else None,
        }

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
        return {
            "id": self.id,
            "name": "AirPlay",
            "fields": [
                {"key": "enabled", "label": "AirPlay receiver", "secret": False, "value": s["enabled"]},
                {
                    "key": "name",
                    "label": "Name on iPhone",
                    "secret": False,
                    "value": s["name"] or self.room_name(),
                },
                {"key": "pin", "label": "Ask for a code on the TV", "secret": False, "value": s["pin"]},
                {
                    "key": "remember",
                    "label": "Remember phones that entered the code",
                    "secret": False,
                    "value": s["remember"],
                },
                {"key": "allow", "label": "Only these devices", "secret": False, "value": s["allow"]},
                {"key": "block", "label": "Never these devices", "secret": False, "value": s["block"]},
                {
                    "key": "takeover",
                    "label": "A new phone may take over",
                    "secret": False,
                    "value": s["takeover"],
                },
            ],
            "notes": self.notes(),
        }

    # -- process ------------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def unique_name(self, wanted: str) -> str:
        name = wanted
        for n in range(2, 10):
            if not await self.advertisement.announced(name):
                return name
            name = f"{wanted} {n}"
        return name

    def argv(self, binary: str, name: str) -> list[str]:
        s = self.settings()
        argv = [binary, "-n", name, "-nh", "-p", str(s["port"]), "-fs"]
        if s["pin"]:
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

    async def start(self) -> ServiceStatus:
        if self.running:
            return await self.status()
        binary = self.binary()
        if binary is None:
            self.last_error = "UxPlay is not installed on this TV"
            return ServiceStatus(self.id, "AirPlay", "unsupported", self.last_error)
        found = await self.decoders()
        if not found & {"avdec_h264", "vaapih264dec", "v4l2h264dec"} or "avdec_aac" not in found:
            self.last_error = "The TV lacks the H.264 or AAC decoders AirPlay needs (gstreamer1.0-libav)"
            return ServiceStatus(self.id, "AirPlay", "unsupported", self.last_error)
        private_dir(self.state_dir)
        wanted = self.settings()["name"] or self.room_name()
        self.name = await self.unique_name(wanted)
        self.proc = await asyncio.create_subprocess_exec(
            *self.argv(binary, self.name),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=str(self.state_dir),
            start_new_session=True,
        )
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.proc.wait(), self.settle)
        return await self.status()

    async def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), self.stop_timeout)
            except TimeoutError:
                proc.kill()
                await proc.wait()

    # -- Connection ---------------------------------------------------------------------------
    async def status(self) -> ServiceStatus:
        if not self.settings()["enabled"]:
            return ServiceStatus(self.id, "AirPlay", "off")
        if self.binary() is None:
            return ServiceStatus(self.id, "AirPlay", "unsupported", "UxPlay is not installed on this TV")
        if not self.running:
            code = self.proc.returncode if self.proc else None
            detail = self.last_error or (
                f"UxPlay stopped (exit {code})" if code is not None else "Not running"
            )
            return ServiceStatus(self.id, "AirPlay", "error", detail)
        if not await self.advertisement.announced(self.name or ""):
            return ServiceStatus(self.id, "AirPlay", "error", "Running, but not visible on the network yet")
        return ServiceStatus(self.id, "AirPlay", "connected", f"Visible as {self.name}")

    async def test(self) -> ServiceStatus:
        return await self.status()

    async def configure(self, values: Mapping[str, Any]) -> ServiceStatus:
        current = self.settings()
        data = dict(current)

        def flag(key: str) -> bool:
            value = values[key]
            return value is True or str(value).lower() in ("true", "1", "on", "yes")

        for key in ("enabled", "pin", "remember", "takeover"):
            if key in values:
                data[key] = flag(key)
        if "name" in values:
            name = str(values["name"]).strip()
            if name and not NAME.fullmatch(name):
                return ServiceStatus(self.id, "AirPlay", "error", "Use a name of up to 48 characters")
            data["name"] = name or None
        for key in ("allow", "block"):
            if key in values:
                items = (
                    values[key]
                    if isinstance(values[key], list)
                    else str(values[key]).replace(",", " ").split()
                )
                if any(not DEVICE_ID.fullmatch(str(i)) for i in items):
                    return ServiceStatus(
                        self.id, "AirPlay", "error", "Device ids look like 01:23:45:67:89:AB"
                    )
                data[key] = [str(i).upper() for i in items]
        write_private_json(self.path, {k: v for k, v in data.items() if k != "binary" or v})
        await self.stop()
        if data["enabled"]:
            return await self.start()
        return ServiceStatus(self.id, "AirPlay", "off")

    async def disconnect(self) -> ServiceStatus:
        return await self.configure({"enabled": False})
