"""WebRTC screen-mirroring receiver (``MirrorReceiver``), on aiortc.

Evaluation on the television (Ubuntu 24.04, GStreamer 1.24.2): ``webrtcbin``, ``nicesrc``,
``dtlsdec`` and ``srtpdec`` are not installed (gst-plugins-bad and gstreamer1.0-nice are
missing and there is no sudo), so a GStreamer child is not possible there. aiortc installs from
wheels in a user venv (it bundles libsrtp, libvpx/opus via PyAV) and is used when importable.
Without it, ``start`` refuses with ``unsupported`` and a plain explanation; nothing pretends to
mirror.

Flow (contract §7): the phone sends an SDP offer and optional trickle candidates as
``mirror_signal`` messages; we answer with one SDP that already carries our host candidates
(aiortc does not trickle). No STUN/TURN servers: only the LAN is used. Remote candidates must
be host or peer-reflexive candidates on RFC 1918, link-local or IPv6 ULA addresses, or ``.local``
(mDNS) names; server-reflexive, relay and every other candidate is dropped from the offer.
Decoded video frames go to a ``FrameSink``; the default sink shows them in a managed mpv window
fed with Y4M on stdin (not verified on a real screen; see the README). Audio is reported as
unsupported rather than silently dropped. A session that never connects, fails, or is stopped
from either end is closed and its resources are released.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from couchloom_protocol.ports import ControlResult, Problem

MAX_SDP = 65536
CONNECT_TIMEOUT = 20.0


def aiortc_available() -> bool:
    try:
        import aiortc  # noqa: F401
    except ImportError:
        return False
    return True


LAN_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")
)


def lan_address(host: str) -> bool:
    """Home-network addresses only (RFC 1918, link-local, IPv6 ULA) or mDNS ``.local`` names.

    ``ipaddress.is_private`` is not used: it also covers documentation and other reserved ranges.
    """
    if host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip.version == net.version and ip in net for net in LAN_NETWORKS)


_CANDIDATE = re.compile(r"^a=candidate:\S+ \d+ \S+ \d+ (\S+) \d+ typ (\S+)", re.I)


def filter_sdp(sdp: str) -> str:
    """Drop every remote candidate that is not on the local network (relay and public ones)."""
    kept = []
    for line in sdp.splitlines():
        match = _CANDIDATE.match(line)
        if match and (match[2].lower() not in ("host", "prflx") or not lan_address(match[1])):
            continue
        kept.append(line)
    return "\r\n".join(kept) + "\r\n"


@dataclass(frozen=True, slots=True)
class MirrorState:
    mirror_id: str
    state: str  # connecting | live | ended | failed
    width: int | None = None
    height: int | None = None
    audio: str = "none"  # none | unsupported
    problem: Problem | None = None


class FrameSink:
    async def video(self, frame: Any) -> None: ...
    async def close(self) -> None: ...


class NullSink(FrameSink):
    def __init__(self) -> None:
        self.frames = 0
        self.sizes: list[tuple[int, int]] = []

    async def video(self, frame: Any) -> None:
        self.frames += 1
        size = (frame.width, frame.height)
        if not self.sizes or self.sizes[-1] != size:
            self.sizes.append(size)


class MpvY4MSink(FrameSink):
    """Shows frames in a fullscreen mpv reading Y4M from stdin; restarted when the size changes
    (rotation), so portrait content is never stretched (mpv keeps the aspect ratio)."""

    close_timeout = 3.0  # after stdin closes, before the child is killed

    def __init__(self, binary: str, extra_args: tuple[str, ...] = ()):
        self.binary = binary
        self.extra_args = extra_args
        self.proc: asyncio.subprocess.Process | None = None
        self.size: tuple[int, int] | None = None

    async def _start(self, width: int, height: int) -> None:
        await self.close()
        argv = [
            self.binary,
            "--no-config",
            "--terminal=no",
            "--ytdl=no",
            "--load-scripts=no",
            "--osc=no",
            "--fs",
            "--keepaspect=yes",
            "--untimed",
            "--cache=no",
            "--demuxer-lavf-format=yuv4mpegpipe",
            *self.extra_args,
            "-",
        ]
        self.proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        assert self.proc.stdin is not None
        self.proc.stdin.write(f"YUV4MPEG2 W{width} H{height} F30:1 Ip A1:1 C420jpeg\n".encode())
        self.size = (width, height)

    async def video(self, frame: Any) -> None:
        image = frame.reformat(format="yuv420p")
        if self.size != (image.width, image.height) or self.proc is None or self.proc.returncode is not None:
            await self._start(image.width, image.height)
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(b"FRAME\n" + b"".join(_unpadded(plane) for plane in image.planes))
        with contextlib.suppress(ConnectionError):
            await self.proc.stdin.drain()

    async def close(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            with contextlib.suppress(Exception):
                self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), self.close_timeout)
            except TimeoutError:
                self.proc.kill()
                await self.proc.wait()
        self.proc = None


def _unpadded(plane: Any) -> bytes:
    """A plane's picture rows without the alignment padding FFmpeg adds to each line (Y4M has none)."""
    data = bytes(plane)
    width, stride = plane.width, plane.line_size
    if stride == width:
        return data
    return b"".join(data[row * stride : row * stride + width] for row in range(plane.height))


class WebRTCMirrorReceiver:
    def __init__(
        self, sink_factory: Callable[[], FrameSink] = NullSink, *, connect_timeout: float = CONNECT_TIMEOUT
    ):
        self.sink_factory = sink_factory
        self.connect_timeout = connect_timeout
        self.sessions: dict[str, dict[str, Any]] = {}
        self.listeners: list[Callable[[MirrorState], None]] = []

    def state(self, mirror_id: str) -> MirrorState | None:
        session = self.sessions.get(mirror_id)
        return session["state"] if session else None

    def subscribe(self, listener: Callable[[MirrorState], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener) if listener in self.listeners else None

    def _set(self, mirror_id: str, **changes: Any) -> None:
        session = self.sessions.get(mirror_id)
        if session is None:
            return
        state = replace(session["state"], **changes)
        if state != session["state"]:
            session["state"] = state
            for listener in list(self.listeners):
                listener(state)

    async def start(self, mirror_id: str, send_signal: Callable[[dict], Awaitable[None]]) -> ControlResult:
        if not aiortc_available():
            return ControlResult(
                False, Problem("unsupported", "Screen mirroring is not installed on this TV")
            )
        if self.sessions:
            return ControlResult(False, Problem("unsupported", "Another screen is already being mirrored"))
        from aiortc import RTCConfiguration, RTCPeerConnection

        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        sink = self.sink_factory()
        self.sessions[mirror_id] = {
            "pc": pc,
            "sink": sink,
            "send": send_signal,
            "tasks": set(),
            "state": MirrorState(mirror_id, "connecting"),
        }

        @pc.on("track")
        def on_track(track: Any) -> None:
            if track.kind == "video":
                task = asyncio.create_task(self._frames(mirror_id, track, sink))
                self.sessions[mirror_id]["tasks"].add(task)
            else:
                self._set(mirror_id, audio="unsupported")

        @pc.on("connectionstatechange")
        async def on_state() -> None:
            session = self.sessions.get(mirror_id)
            if pc.connectionState in ("failed", "closed") and session is not None:
                if session["state"].state != "live":
                    # Connected but never showed a picture: report why it ended.
                    self._set(
                        mirror_id,
                        state="failed",
                        problem=Problem("timeout", "The phone's screen never arrived"),
                    )
                # After a live picture, the phone hanging up is an ordinary end of sharing.
                await self.stop(mirror_id)

        session = self.sessions[mirror_id]
        session["timer"] = asyncio.create_task(self._deadline(mirror_id))
        return ControlResult(True)

    async def _deadline(self, mirror_id: str) -> None:
        await asyncio.sleep(self.connect_timeout)
        session = self.sessions.get(mirror_id)
        if session and session["state"].state == "connecting":
            self._set(
                mirror_id, state="failed", problem=Problem("timeout", "The phone did not start sharing")
            )
            await self.stop(mirror_id)

    async def _frames(self, mirror_id: str, track: Any, sink: FrameSink) -> None:
        from aiortc.mediastreams import MediaStreamError

        try:
            while True:
                frame = await track.recv()
                self._set(mirror_id, state="live", width=frame.width, height=frame.height)
                await sink.video(frame)
        except (MediaStreamError, asyncio.CancelledError):
            pass

    async def signal(self, mirror_id: str, message: dict) -> None:
        session = self.sessions.get(mirror_id)
        if session is None or not isinstance(message, dict):
            return
        from aiortc import RTCSessionDescription
        from aiortc.sdp import candidate_from_sdp

        pc = session["pc"]
        sdp = message.get("sdp")
        if isinstance(sdp, dict) and sdp.get("type") == "offer" and isinstance(sdp.get("sdp"), str):
            if len(sdp["sdp"]) > MAX_SDP or pc.remoteDescription is not None:
                return
            try:
                if "\nm=video " not in "\n" + sdp["sdp"].replace("\r\n", "\n"):
                    raise ValueError("no video in the offer")
                await pc.setRemoteDescription(RTCSessionDescription(filter_sdp(sdp["sdp"]), "offer"))
                for transceiver in pc.getTransceivers():
                    transceiver.direction = "recvonly"
                await pc.setLocalDescription(await pc.createAnswer())
            except Exception:  # any malformed offer ends the session
                problem = Problem("unsupported_media", "The phone's offer was not usable")
                self._set(mirror_id, state="failed", problem=problem)
                await self.stop(mirror_id)
                return
            await session["send"](
                {
                    "type": "mirror_signal",
                    "mirror_id": mirror_id,
                    "sdp": {"type": "answer", "sdp": pc.localDescription.sdp},
                }
            )
        candidate = message.get("candidate")
        if isinstance(candidate, dict) and isinstance(candidate.get("candidate"), str):
            text = candidate["candidate"].removeprefix("a=").removeprefix("candidate:")
            if not text or len(text) > 1024:
                return
            try:
                parsed = candidate_from_sdp(text)
            except (ValueError, IndexError):
                return
            if not lan_address(parsed.ip):
                return
            parsed.sdpMid = candidate.get("sdpMid")
            parsed.sdpMLineIndex = candidate.get("sdpMLineIndex")
            with contextlib.suppress(Exception):
                await pc.addIceCandidate(parsed)

    async def stop(self, mirror_id: str) -> None:
        session = self.sessions.pop(mirror_id, None)
        if session is None:
            return
        final = session["state"]
        if final.state != "failed":
            final = replace(final, state="ended")
        for listener in list(self.listeners):  # announced at once; the cleanup below may take a moment
            listener(final)
        timer = session.get("timer")
        current = asyncio.current_task()
        for task in [*session["tasks"], timer]:
            if task is not None and task is not current:
                task.cancel()
        with contextlib.suppress(Exception):
            await session["pc"].close()
        with contextlib.suppress(Exception):
            await session["sink"].close()
