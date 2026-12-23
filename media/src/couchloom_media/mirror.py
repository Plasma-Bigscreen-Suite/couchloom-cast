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

Diagnostics: each session logs at INFO what the offer and the answer carry (codecs, candidates
by kind, never an address), the ICE, DTLS and connection states, the first frame and every size
change. A session that ends without a picture is logged with its problem code and the problem is
sent to the phone (``{"type":"mirror_signal","mirror_id","problem":{"code","message"}}``) before
the session closes. aioice and aiortc log candidate addresses at INFO, so they stay at WARNING.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from couchloom_protocol.ports import ControlResult, Problem

LOG = logging.getLogger(__name__)

MAX_SDP = 65536
CONNECT_TIMEOUT = 20.0

# Why a session that never showed a picture ended, by how far it got.
NO_OFFER = Problem("timeout", "The phone did not start sharing")
NO_ROUTE = Problem("timeout", "The phone and the TV could not reach each other on this network")
NOT_SECURED = Problem("timeout", "The phone's video link could not be secured")
NO_PICTURE = Problem("timeout", "The phone's screen never arrived")
BAD_OFFER = Problem("unsupported_media", "The phone's offer was not usable")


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


_RTPMAP = re.compile(r"^a=rtpmap:\d+ ([\w.-]+)/", re.I)
_NOT_VIDEO_CODECS = {"rtx", "red", "ulpfec", "flexfec-03"}


def sdp_summary(sdp: str) -> dict[str, Any]:
    """What an SDP carries, for the log: video codecs in order and candidates by kind and family.

    Never an address: the log goes to the TV's journal."""
    codecs: list[str] = []
    candidates: dict[str, int] = {}
    section = ""
    for line in sdp.splitlines():
        if line.startswith("m="):
            section = line[2:].split(" ", 1)[0]
        elif section == "video" and (match := _RTPMAP.match(line)):
            name = match[1].upper()
            if name.lower() not in _NOT_VIDEO_CODECS and name not in codecs:
                codecs.append(name)
        elif match := _CANDIDATE.match(line):
            key = f"{match[2].lower()} {candidate_family(match[1])}"
            candidates[key] = candidates.get(key, 0) + 1
    return {"video": codecs, "candidates": candidates}


def candidate_family(host: str) -> str:
    if host.endswith(".local"):
        return "mDNS"
    try:
        return f"IPv{ipaddress.ip_address(host).version}"
    except ValueError:
        return "other"


def describe(summary: dict[str, Any]) -> str:
    candidates = ", ".join(f"{n} {kind}" for kind, n in sorted(summary["candidates"].items())) or "none"
    return f"video codecs {', '.join(summary['video']) or 'none'}; candidates {candidates}"


def ending_problem(progress: dict[str, bool]) -> Problem:
    """The problem for a session that ended without a picture, from how far it got."""
    if not progress.get("answered"):
        return NO_OFFER
    if not progress.get("ice"):
        return NO_ROUTE
    if not progress.get("dtls"):
        return NOT_SECURED
    return NO_PICTURE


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
        for name in ("aioice", "aiortc"):  # they log candidate addresses at INFO
            logging.getLogger(name).setLevel(logging.WARNING)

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
            "started": time.monotonic(),
            "frames": 0,
            "progress": {"answered": False, "ice": False, "dtls": False},
            "candidates": {"used": 0, "dropped": 0},
        }

        @pc.on("track")
        def on_track(track: Any) -> None:
            if track.kind == "video":
                task = asyncio.create_task(self._frames(mirror_id, track, sink))
                self.sessions[mirror_id]["tasks"].add(task)
            else:
                self._set(mirror_id, audio="unsupported")

        @pc.on("iceconnectionstatechange")
        def on_ice() -> None:
            session = self.sessions.get(mirror_id)
            LOG.info("Mirror %s: ICE %s", mirror_id, pc.iceConnectionState)
            if session is not None and pc.iceConnectionState in ("connected", "completed"):
                session["progress"]["ice"] = True

        @pc.on("connectionstatechange")
        async def on_state() -> None:
            LOG.info("Mirror %s: connection %s", mirror_id, pc.connectionState)
            session = self.sessions.get(mirror_id)
            if pc.connectionState in ("failed", "closed") and session is not None:
                if session["state"].state != "live":
                    # Never showed a picture: report why it ended.
                    await self._fail(mirror_id, ending_problem(session["progress"]))
                else:
                    # After a live picture, the phone hanging up is an ordinary end of sharing.
                    await self.stop(mirror_id)

        session = self.sessions[mirror_id]
        session["timer"] = asyncio.create_task(self._deadline(mirror_id))
        LOG.info("Mirror %s: waiting for the phone's offer", mirror_id)
        return ControlResult(True)

    async def _deadline(self, mirror_id: str) -> None:
        await asyncio.sleep(self.connect_timeout)
        session = self.sessions.get(mirror_id)
        if session and session["state"].state == "connecting":
            await self._fail(mirror_id, ending_problem(session["progress"]))

    async def _fail(self, mirror_id: str, problem: Problem) -> None:
        """End a session with ``problem``: logged, told to the phone, then closed."""
        session = self.sessions.get(mirror_id)
        if session is None:
            return
        LOG.info("Mirror %s failed (%s): %s", mirror_id, problem.code, problem.message)
        with contextlib.suppress(Exception):
            await session["send"](
                {
                    "type": "mirror_signal",
                    "mirror_id": mirror_id,
                    "problem": {"code": problem.code, "message": problem.message},
                }
            )
        self._set(mirror_id, state="failed", problem=problem)
        await self.stop(mirror_id)

    async def _frames(self, mirror_id: str, track: Any, sink: FrameSink) -> None:
        from aiortc.mediastreams import MediaStreamError

        try:
            while True:
                frame = await track.recv()
                session = self.sessions.get(mirror_id)
                if session is not None:
                    session["frames"] += 1
                    previous = session["state"]
                    if previous.state != "live":
                        LOG.info(
                            "Mirror %s: first frame after %.1f s, %dx%d",
                            mirror_id,
                            time.monotonic() - session["started"],
                            frame.width,
                            frame.height,
                        )
                    elif (previous.width, previous.height) != (frame.width, frame.height):
                        LOG.info("Mirror %s: picture now %dx%d", mirror_id, frame.width, frame.height)
                self._set(mirror_id, state="live", width=frame.width, height=frame.height)
                await sink.video(frame)
        except (MediaStreamError, asyncio.CancelledError):
            pass

    async def signal(self, mirror_id: str, message: dict) -> None:
        session = self.sessions.get(mirror_id)
        if session is None or not isinstance(message, dict):
            return
        sdp = message.get("sdp")
        if isinstance(sdp, dict) and sdp.get("type") == "offer" and isinstance(sdp.get("sdp"), str):
            await self._offer(mirror_id, session, sdp["sdp"])
        if "candidate" in message:
            await self._candidate(mirror_id, session, message["candidate"])

    async def _offer(self, mirror_id: str, session: dict[str, Any], offer: str) -> None:
        from aiortc import RTCSessionDescription

        pc = session["pc"]
        if len(offer) > MAX_SDP or pc.remoteDescription is not None:
            return
        LOG.info("Mirror %s: offer with %s", mirror_id, describe(sdp_summary(offer)))
        try:
            if "\nm=video " not in "\n" + offer.replace("\r\n", "\n"):
                raise ValueError("no video in the offer")
            await pc.setRemoteDescription(RTCSessionDescription(filter_sdp(offer), "offer"))
            for transceiver in pc.getTransceivers():
                transceiver.direction = "recvonly"
            dtls = pc.getTransceivers()[0].receiver.transport
            dtls.on("statechange", lambda: self._dtls(mirror_id, dtls.state))
            await pc.setLocalDescription(await pc.createAnswer())
        except Exception as error:  # any malformed offer ends the session
            LOG.info("Mirror %s: offer refused (%s)", mirror_id, type(error).__name__)
            await self._fail(mirror_id, BAD_OFFER)
            return
        answer = pc.localDescription.sdp
        session["progress"]["answered"] = True
        LOG.info("Mirror %s: answer with %s", mirror_id, describe(sdp_summary(answer)))
        await session["send"](
            {"type": "mirror_signal", "mirror_id": mirror_id, "sdp": {"type": "answer", "sdp": answer}}
        )

    def _dtls(self, mirror_id: str, state: str) -> None:
        LOG.info("Mirror %s: DTLS %s", mirror_id, state)
        session = self.sessions.get(mirror_id)
        if session is not None and state == "connected":
            session["progress"]["dtls"] = True

    async def _candidate(self, mirror_id: str, session: dict[str, Any], candidate: Any) -> None:
        from aiortc.sdp import candidate_from_sdp

        pc = session["pc"]
        counts = session["candidates"]
        if candidate is None:  # end of candidates
            LOG.info(
                "Mirror %s: phone sent %d usable candidate(s), %d not on the home network",
                mirror_id,
                counts["used"],
                counts["dropped"],
            )
            # With none usable, ICE may still find the phone through its checks (peer-reflexive),
            # so the end is only passed on when there is something to try.
            if counts["used"] and pc.remoteDescription is not None:
                with contextlib.suppress(Exception):
                    await pc.addIceCandidate(None)
            return
        if not isinstance(candidate, dict) or not isinstance(candidate.get("candidate"), str):
            return
        text = candidate["candidate"].removeprefix("a=").removeprefix("candidate:")
        if not text or len(text) > 1024:
            return
        try:
            parsed = candidate_from_sdp(text)
        except (ValueError, IndexError):
            return
        if parsed.type not in ("host", "prflx") or not lan_address(parsed.ip):
            counts["dropped"] += 1
            return
        parsed.sdpMid = candidate.get("sdpMid")
        parsed.sdpMLineIndex = candidate.get("sdpMLineIndex")
        try:
            await pc.addIceCandidate(parsed)
        except Exception as error:
            LOG.info("Mirror %s: a phone candidate was refused (%s)", mirror_id, type(error).__name__)
            return
        counts["used"] += 1

    async def stop(self, mirror_id: str) -> None:
        session = self.sessions.pop(mirror_id, None)
        if session is None:
            return
        final = session["state"]
        if final.state != "failed":
            final = replace(final, state="ended")
        LOG.info("Mirror %s %s after %d frame(s)", mirror_id, final.state, session["frames"])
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
