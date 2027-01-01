"""WebRTC screen-mirroring receiver (``MirrorReceiver``), on aiortc.

Evaluation on the television (Ubuntu 24.04, GStreamer 1.24.2): ``webrtcbin``, ``nicesrc``,
``dtlsdec`` and ``srtpdec`` are not installed (gst-plugins-bad and gstreamer1.0-nice are
missing and there is no sudo), so a GStreamer child is not possible there. aiortc installs from
wheels in a user venv (it bundles libsrtp, libvpx/opus via PyAV) and is used when importable.
Without it, or without a window to show the picture in (mpv), ``start`` refuses with
``unsupported`` and a plain explanation; nothing pretends to mirror.

Flow (contract §7): the phone sends an SDP offer and optional trickle candidates as
``mirror_signal`` messages; we answer with one SDP that already carries our host candidates
(aiortc does not trickle). No STUN/TURN servers: only the home network is used, in both directions
(``mirror_net``). An audio section is played when the phone asked for sound and the TV can play it
(``mirror_audio``); otherwise it is answered inactive and the picture is mirrored alone.

Three workers per session, and none waits for another: ``_receive`` takes every decoded frame at
once and keeps the newest, ``_present`` shows it (``mirror_video``), ``_sound`` feeds the player. A
window that dies or stops taking pictures is replaced once; the next time the session ends and says
so. A session is ``live`` from the first picture its window took, not from the first one received. A
session that never connects, fails, or is stopped from either end is closed and its resources are
released.

Python's garbage collector stops every thread while it looks through all objects. With the receiver's
70,000 that took 45 to 70 ms on the television, about once a second while a phone mirrors, and found
nothing: pictures and sound stood still for it. So what exists when a session starts is put out of its
sight until the session ends (``gc.freeze``); what the session makes is still collected, in a moment.

Diagnostics: each session logs at INFO what the offer and the answer carry (codecs, candidates
by kind, never an address), the ICE, DTLS and connection states, the first picture, every size
change, stalls over a second with where the time went, and what it measured (after 10, 20 and 30
seconds, then every minute, and at the end). A session that ends without a picture is logged with
its problem code and the problem is sent to the phone (``{"type":"mirror_signal","mirror_id",
"problem":{"code","message"}}``) before the session closes. aioice and aiortc log candidate
addresses at INFO, so they stay at WARNING.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import ipaddress
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any

from couchloom_protocol.ports import ControlResult, MirrorState, Problem

from .mirror_audio import FRAME_BYTES, AudioPlayer, LipSync, Output, SoundDelay
from .mirror_net import (
    LanBitrateEstimator,
    install_estimator,
    keep_to_lan,
    lan_address,
    tell_of_the_end,
    tune_answer,
)
from .mirror_stats import VideoStats
from .mirror_video import LatestFrame, PictureQueue, Window, WindowError

LOG = logging.getLogger(__name__)

MAX_SDP = 65536
CONNECT_TIMEOUT = 20.0
WINDOW_TIMEOUT = 8.0  # a window that takes no picture for this long is replaced
WINDOW_TRUST = 60.0  # a window replaced this long ago may be replaced again
LONG_STALL = 1.0
# KWin gives the keyboard to every window that opens. One that has not had it so long after it opened was
# minimized in that moment.
KEYS_WAIT = 0.5
OPEN_WAIT = 5.0  # for the window itself: mpv has to start
# A phone that is there is heard at least every second and a half, also with a still screen: reports,
# connection checks. (aioice only notices after half a minute that one is gone.)
SILENT = 3.0  # nothing at all for this long: the state says ``stalled``
GONE = 10.0  # and for this long: the session ends
REPORTS = (10.0, 10.0, 10.0)  # seconds between the first reports in the log
REPORT_EVERY = 60.0

# Why a session that never showed a picture ended, by how far it got.
NO_OFFER = Problem("timeout", "The phone did not start sharing")
NO_ROUTE = Problem("timeout", "The phone and the TV could not reach each other on this network")
NOT_SECURED = Problem("timeout", "The phone's video link could not be secured")
NO_PICTURE = Problem("timeout", "The phone's screen never arrived")
BAD_OFFER = Problem("unsupported_media", "The phone's offer was not usable")
NO_NETWORK = Problem("unsupported", "The TV has no home network address to mirror over")
NO_WINDOW = Problem("internal", "The TV could not show the phone's screen")


def aiortc_available() -> bool:
    try:
        import aiortc  # noqa: F401
    except ImportError:
        return False
    return True


_CANDIDATE = re.compile(r"^a=candidate:\S+ \d+ \S+ \d+ (\S+) \d+ typ (\S+)", re.I)


def split_candidates(sdp: str) -> tuple[str, list[dict[str, Any] | None]]:
    """The offer without its candidates, and those in the shape of trickled ones: they are added one
    by one, by the same rules. A final None is the offer's own end of candidates."""
    kept: list[str] = []
    found: list[dict[str, Any] | None] = []
    mids: dict[int, str] = {}
    section = -1
    ended = False
    for line in sdp.splitlines():
        if line.startswith("a=candidate:"):
            found.append({"candidate": line[2:], "sdpMLineIndex": max(section, 0)})
            continue
        if line.strip() == "a=end-of-candidates":
            ended = True
            continue
        if line.startswith("m="):
            section += 1
        elif line.startswith("a=mid:"):
            mids[section] = line[6:].strip()
        kept.append(line)
    for candidate in found:
        candidate["sdpMid"] = mids.get(candidate["sdpMLineIndex"])
    return "\r\n".join(kept) + "\r\n", [*found, *([None] if ended else [])]


def offers_opus(sdp: str) -> bool:
    """Whether the offer has an audio section, not switched off, with Opus."""
    audio = False
    for line in sdp.splitlines():
        if line.startswith("m="):
            audio = line.startswith("m=audio ") and not line.startswith("m=audio 0 ")
        elif audio and re.match(r"a=rtpmap:\d+ opus/48000", line, re.I):
            return True
    return False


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


@dataclass(eq=False)
class Session:
    """Everything one mirror owns; ``WebRTCMirrorReceiver.stop`` releases all of it."""

    pc: Any
    window: Window
    send: Callable[[dict], Awaitable[None]]
    state: MirrorState
    wants_sound: bool
    slot: LatestFrame = field(default_factory=LatestFrame)
    stats: VideoStats = field(default_factory=VideoStats)
    sync: LipSync = field(default_factory=LipSync)
    delay: SoundDelay = field(default_factory=SoundDelay)
    started: float = field(default_factory=time.monotonic)
    progress: dict[str, bool] = field(
        default_factory=lambda: {"answered": False, "ice": False, "dtls": False}
    )
    queue: PictureQueue = field(init=False)
    candidates: dict[str, int] = field(default_factory=lambda: {"used": 0, "dropped": 0, "refused": 0})
    tasks: set[asyncio.Task] = field(default_factory=set)
    video: Any = None  # the RTCRtpReceivers
    audio: Any = None
    player: AudioPlayer | None = None
    heard: float | None = None  # when anything at all last came from the phone
    replaced: float | None = None  # when the window was last replaced
    estimator: LanBitrateEstimator | None = None  # how fast the phone may send
    counted: Window | None = None  # the window last counted in ``state.window``
    last: Any = None  # the picture shown last
    stall_logged: float | None = None
    behind: bool = False  # the TV shows something else: nothing is decoded, shown or heard
    turning: asyncio.Lock = field(default_factory=asyncio.Lock)  # to the background, or back

    def __post_init__(self) -> None:
        self.queue = PictureQueue(self.slot)


class WebRTCMirrorReceiver:
    """``window`` makes the window of one session (None: this TV cannot show a picture), ``output``
    opens the TV's sound output and ``sound`` says whether there is one to open now."""

    window_timeout = WINDOW_TIMEOUT
    reports = REPORTS
    report_every = REPORT_EVERY
    silent, gone = SILENT, GONE
    keys_wait, open_wait = KEYS_WAIT, OPEN_WAIT

    def __init__(
        self,
        window: Callable[[], Window] | None = None,
        *,
        output: Callable[[], Output] | None = None,
        sound: Callable[[], bool] = lambda: True,
        ports: tuple[int, int] | None = None,
        connect_timeout: float = CONNECT_TIMEOUT,
        interfaces: Callable[[], list[tuple[str, str]]] | None = None,
    ):
        self.window = window
        self.fill = True  # the TV's setting, for the windows (``fill_landscape``)
        self.output = output
        self.sound = sound
        self.connect_timeout = connect_timeout
        self.network: dict[str, Any] = {"ports": ports}
        if interfaces is not None:
            self.network["interfaces"] = interfaces
        self.sessions: dict[str, Session] = {}
        self._releasing: dict[str, asyncio.Task[None]] = {}  # what is being closed after a session
        self.listeners: list[Callable[[MirrorState], None]] = []
        for name in ("aioice", "aiortc"):  # they log candidate addresses at INFO
            logging.getLogger(name).setLevel(logging.WARNING)

    # -- what this TV can do, and what a session is doing ------------------------------------------

    def refusal(self) -> Problem | None:
        """Why this TV cannot mirror at all, if so."""
        if not aiortc_available():
            return Problem("unsupported", "Screen mirroring is not installed on this TV")
        if self.window is None:
            return Problem("unsupported", "The TV has no video player (mpv) to show the phone's screen in")
        return None

    def fill_landscape(self, on: bool) -> None:
        """Whether landscape pictures fill the screen; the next picture of a running mirror follows."""
        self.fill = on

    def capabilities(self) -> dict[str, Any] | None:
        """The contract's ``capabilities.mirror``; None when this TV cannot mirror."""
        if self.refusal() is not None:
            return None
        from aiortc import RTCRtpReceiver

        codecs = [codec.name.upper() for codec in RTCRtpReceiver.getCapabilities("video").codecs]
        return {
            "audio": self.output is not None and self.sound(),
            "video_codecs": [name for name in dict.fromkeys(codecs) if name.lower() not in _NOT_VIDEO_CODECS],
            "stats": True,
            "sound_ahead": True,
            "background": True,
        }

    def state(self, mirror_id: str) -> MirrorState | None:
        session = self.sessions.get(mirror_id)
        return session.state if session else None

    async def stats(self, mirror_id: str) -> dict[str, Any] | None:
        """The contract's stats object; None for a session that is gone."""
        session = self.sessions.get(mirror_id)
        if session is None:
            return None
        inbound: dict[str, Any] = {"packets_lost": None, "jitter": None}
        queued = 0
        if session.video is not None:
            for report in (await session.video.getStats()).values():
                if report.type == "inbound-rtp":
                    inbound = {"packets_lost": report.packetsLost, "jitter": round(report.jitter, 4)}
            queued = session.video.track._queue.qsize()
        state = session.state
        player = session.player
        return {
            "connection": session.pc.connectionState,
            "since": round(time.monotonic() - session.started, 1),
            "silent": None if session.heard is None else round(time.monotonic() - session.heard, 1),
            "video": session.stats.wire(
                codec=_codec(session.video),
                width=state.width,
                height=state.height,
                dropped=session.slot.dropped,
                pending=session.slot.pending + queued,
                hold={"delay": round(session.queue.waited, 3), "queued": len(session.queue)},
                **inbound,
            ),
            "audio": {
                "state": state.audio,
                "codec": _codec(session.audio),
                "drift": _rounded(session.sync.offset),
                "latency": _rounded(session.delay.seconds),
                "output_latency": _rounded(player.queued if player and state.audio == "playing" else None),
                "ran_out": player.level.gaps if player else None,
                "left_out": player.skipped if player else None,
                "splices": player.level.splices if player else None,
            },
        }

    def subscribe(self, listener: Callable[[MirrorState], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener) if listener in self.listeners else None

    def _set(self, mirror_id: str, **changes: Any) -> None:
        session = self.sessions.get(mirror_id)
        if session is None:
            return
        state = replace(session.state, **changes)
        if state != session.state:
            session.state = state
            for listener in list(self.listeners):
                listener(state)

    # -- a session's life --------------------------------------------------------------------------

    async def start(
        self,
        mirror_id: str,
        send_signal: Callable[[dict], Awaitable[None]],
        *,
        audio: bool = False,
        profile: str | None = None,
        sound_ahead: float = 0.0,
    ) -> ControlResult:
        problem = self.refusal()
        if problem is None and self.sessions:
            problem = Problem("unsupported", "Another screen is already being mirrored")
        if problem is not None:
            return ControlResult(False, problem)
        from aiortc import RTCConfiguration, RTCPeerConnection

        assert self.window is not None
        capable = self.output is not None and self.sound()
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        session = Session(
            pc,
            self.window(),
            send_signal,
            MirrorState(mirror_id, "connecting", audio="unavailable" if audio and not capable else "off"),
            wants_sound=audio and capable,
        )
        session.sync.ahead = sound_ahead
        self.sessions[mirror_id] = session
        self._listen_to(session)
        gc.collect()
        gc.freeze()

        @pc.on("track")
        def on_track(track: Any) -> None:
            if track.kind == "video" and session.video is None:
                self._work(session, self._receive(session, track))
                self._work(session, self._present(mirror_id, session))
            elif track.kind == "audio" and session.wants_sound and session.player is None:
                self._work(session, self._sound(mirror_id, session, track))
                self._work(session, session.queue.run())

        @pc.on("iceconnectionstatechange")
        def on_ice() -> None:
            LOG.info("Mirror %s: ICE %s", mirror_id, pc.iceConnectionState)
            if pc.iceConnectionState in ("connected", "completed"):
                session.progress["ice"] = True

        @pc.on("connectionstatechange")
        async def on_state() -> None:
            LOG.info("Mirror %s: connection %s", mirror_id, pc.connectionState)
            if pc.connectionState in ("failed", "closed") and self.sessions.get(mirror_id) is session:
                if session.state.state != "live":
                    # Never showed a picture: report why it ended.
                    await self._fail(mirror_id, ending_problem(session.progress))
                else:
                    # After a live picture, the phone hanging up is an ordinary end of sharing.
                    await self.stop(mirror_id)

        self._work(session, self._deadline(mirror_id))
        self._work(session, self._report(mirror_id, session))
        self._work(session, self._watch(mirror_id, session))
        LOG.info(
            "Mirror %s: waiting for the phone's offer (sound %s, profile %s)",
            mirror_id,
            "wanted" if session.wants_sound else "not available" if audio else "not wanted",
            profile or "not given",
        )
        return ControlResult(True)

    @staticmethod
    def _work(session: Session, worker: Any) -> None:
        task = asyncio.create_task(worker)
        session.tasks.add(task)
        task.add_done_callback(session.tasks.discard)

    async def _deadline(self, mirror_id: str) -> None:
        await asyncio.sleep(self.connect_timeout)
        session = self.sessions.get(mirror_id)
        if session and session.state.state == "connecting":
            shown = NO_WINDOW if session.stats.decoded else ending_problem(session.progress)
            await self._fail(mirror_id, shown)

    async def _watch(self, mirror_id: str, session: Session) -> None:
        """Notice a phone that vanished: the TV must not stand under a dead picture for long."""
        while True:
            await asyncio.sleep(self.silent / 6)
            live = session.heard is not None and session.state.state == "live"  # else: ``_deadline``
            quiet = time.monotonic() - session.heard if live else 0.0
            if quiet >= self.gone:
                LOG.info("Mirror %s: nothing from the phone for %.0f s", mirror_id, quiet)
                await self.stop(mirror_id)
                return
            stalled = quiet >= self.silent
            if stalled != session.state.stalled:
                LOG.info("Mirror %s: the phone is %s", mirror_id, "silent" if stalled else "back")
                self._set(mirror_id, stalled=stalled)

    async def _report(self, mirror_id: str, session: Session) -> None:
        waits = iter(self.reports)
        while True:
            await asyncio.sleep(next(waits, self.report_every))
            if session.state.state == "live" and not session.behind:
                self._log_stats(mirror_id, await self.stats(mirror_id))
                if (allowed := session.estimator) is not None:
                    LOG.info(
                        "Mirror %s: the phone may send %.1f Mbit/s; lowered %d time(s) for a full link",
                        mirror_id,
                        allowed.estimate / 1_000_000,
                        allowed.cuts,
                    )

    @staticmethod
    def _log_stats(mirror_id: str, stats: dict[str, Any] | None) -> None:
        if stats is None:
            return
        video, audio = stats["video"], stats["audio"]
        splices = audio["splices"] or {"removed": 0, "repeated": 0, "forced": 0}
        LOG.info(
            "Mirror %s: %s %sx%s, pictures per second %s received, %s decoded, %s shown; %.1f Mbit/s, "
            "%s packet(s) lost; %d picture(s) skipped, longest stall %.1f s, window %s; sound %s, "
            "%s behind the picture, pictures held %.0f ms for it, %s in the receiver, "
            "ran out %d time(s), %d packet(s) left out, spliced %d time(s), %d of them forced",
            mirror_id,
            video["codec"],
            video["width"],
            video["height"],
            video["received_fps"],
            video["decoded_fps"],
            video["presented_fps"],
            video["bitrate"] / 1_000_000,
            video["packets_lost"],
            video["dropped"],
            video["longest_stall"],
            "slow" if video["renderer"]["backpressure"] else "keeping up",
            audio["state"],
            "not measured how far" if audio["drift"] is None else f"{audio['drift'] * 1000:.0f} ms",
            video["hold"]["delay"] * 1000,
            "not measured how long" if audio["latency"] is None else f"{audio['latency'] * 1000:.0f} ms",
            audio["ran_out"] or 0,
            audio["left_out"] or 0,
            splices["removed"] + splices["repeated"],
            splices["forced"],
        )

    async def _fail(self, mirror_id: str, problem: Problem) -> None:
        """End a session with ``problem``: logged, told to the phone, then closed."""
        session = self.sessions.get(mirror_id)
        if session is None:
            return
        LOG.info("Mirror %s failed (%s): %s", mirror_id, problem.code, problem.message)
        with contextlib.suppress(Exception):
            await session.send(
                {
                    "type": "mirror_signal",
                    "mirror_id": mirror_id,
                    "problem": {"code": problem.code, "message": problem.message},
                }
            )
        self._set(mirror_id, state="failed", problem=problem)
        await self.stop(mirror_id)

    async def stop(self, mirror_id: str) -> None:
        session = self.sessions.pop(mirror_id, None)
        if session is None:
            if (release := self._releasing.get(mirror_id)) is not None:  # it ended by itself just now
                await asyncio.shield(release)
            return
        gc.unfreeze()
        final = session.state
        if final.state != "failed":
            final = replace(final, state="ended")
        LOG.info("Mirror %s %s: %s", mirror_id, final.state, session.stats.summary(session.slot.dropped))
        if refused := session.candidates["refused"]:
            LOG.info("Mirror %s: %d check(s) from outside the home network ignored", mirror_id, refused)
        for listener in list(self.listeners):  # announced at once; the cleanup below may take a moment
            listener(final)
        workers = session.tasks - {asyncio.current_task()}
        for task in workers:
            task.cancel()
        # Begun at once, not at the loop's next turn: the window closes the moment the session is over.
        loop = asyncio.get_running_loop()
        release = asyncio.Task(self._release(session, workers), loop=loop, eager_start=True)
        self._releasing[mirror_id] = release
        release.add_done_callback(lambda _task: self._releasing.pop(mirror_id, None))
        try:
            await asyncio.shield(release)
        except asyncio.CancelledError:  # the TV shuts down meanwhile: no window and no sound stays behind
            await release
            raise

    async def background(self, mirror_id: str, on: bool) -> bool:
        """The TV shows something else (``on``): the window and the sound output close and nothing is
        decoded, but the connection stays, so the phone does not have to ask its person again. Off again:
        a new window and output, from the phone's next whole picture, which is asked for. False when there
        is no such mirror, or it has not shown a picture yet."""
        session = self.sessions.get(mirror_id)
        if session is None or session.state.state != "live":
            return False
        async with session.turning:
            if session.behind == on:
                return True
            session.behind = on
            LOG.info("Mirror %s: %s", mirror_id, "in the background" if on else "in front again")
            if on:
                _decode(session.video, False)
                _decode(session.audio, False)
                if session.player is not None:
                    await asyncio.to_thread(session.player.close)
                    session.sync.sound_ended()
                    session.delay.ended()
                await session.window.close()
                state = session.state
                self._set(
                    mirror_id,
                    audio="off" if state.audio == "playing" else state.audio,
                    resuming=False,
                    focused=None if state.focused is None else False,
                )
            elif self.sessions.get(mirror_id) is session:  # else: ended while it waited for its turn
                self._set(mirror_id, resuming=True)
                self._new_window(session)
                session.stats.resumed()
                session.sync.restart()
                if session.player is not None:
                    session.player = self._player(mirror_id, session)
                _decode(session.audio, True)
                _decode(session.video, True)
                await _whole_picture(session.video)
        return True

    async def raise_window(self, mirror_id: str, covered: float | None = None) -> bool:
        """The picture's window may have been minimized, and a program cannot raise its own: a new one, in
        front. ``covered``: only if the window lost the keyboard longer ago than so many seconds, when the
        TV app's windows came over it and took it, or never had it; that is found out meanwhile. False when
        nothing is shown."""
        session = self.sessions.get(mirror_id)
        if session is None:
            return False
        if covered is not None:
            if session.behind:
                return False
            if session.state.state == "live":  # else it has no window yet
                self._work(session, self._look(mirror_id, session, time.monotonic() - covered))
            return True
        async with session.turning:
            if session.behind or self.sessions.get(mirror_id) is not session:
                return False
            if session.state.state != "live":
                return True  # it has no window yet
            await self._open_anew(mirror_id, session)
            self._work(session, self._look(mirror_id, session, None))
        return True

    async def _open_anew(self, mirror_id: str, session: Session) -> None:
        LOG.info("Mirror %s: a new window, in front", mirror_id)
        old = session.window
        self._new_window(session)
        await old.close()
        if session.last is not None and not session.slot.pending and not session.state.resuming:
            session.slot.put(session.last)  # a still screen sends no other

    async def _look(self, mirror_id: str, session: Session, since: float | None) -> None:
        """Whether the window is minimized, though nobody said so, and then another one, once. Its program
        does not learn it. But every window gets the keyboard when it opens: one that never had it, or lost
        it before ``since``, when there was nothing else to take it, went with the others at Home."""
        window: Any = session.window
        late = time.monotonic() + self.open_wait
        while window is session.window and not getattr(window, "had", True):
            now = time.monotonic()
            if now >= (late if window.opened is None else window.opened + self.keys_wait):
                break
            await asyncio.sleep(0.02)
        async with session.turning:
            if session.behind or window is not session.window or self.sessions.get(mirror_id) is not session:
                return
            if getattr(window, "had", True):
                lost = getattr(window, "lost", None)
                if since is None or lost is None or lost >= since:
                    return
            elif window.opened is None:
                return  # nothing is known about it
            await self._open_anew(mirror_id, session)

    def _listen_to(self, session: Session) -> None:
        """The TV app is told whether the picture's window has the keyboard, if the window can say it."""
        window: Any = session.window
        if not hasattr(window, "told"):
            return
        mirror_id = session.state.mirror_id
        self._set(mirror_id, focused=False)

        def told(focused: bool, again: bool) -> None:
            if window is session.window:
                self._set(mirror_id, focused=focused, chosen=session.state.chosen + again)

        window.told = told

    def _new_window(self, session: Session) -> None:
        assert self.window is not None
        session.window = self.window()
        self._listen_to(session)
        if session.last is not None and (prepare := getattr(session.window, "prepare", None)) is not None:
            prepare(session.last)

    @staticmethod
    async def _release(session: Session, workers: set[asyncio.Task]) -> None:
        # The sound and the window first: nothing is heard or seen after the end. Closing the window
        # also frees a worker that is blocked on it.
        if session.player is not None:
            await asyncio.to_thread(session.player.close)
        await session.window.close()
        await asyncio.gather(*workers, return_exceptions=True)
        with contextlib.suppress(Exception):
            await session.pc.close()

    # -- the workers -------------------------------------------------------------------------------

    async def _receive(self, session: Session, track: Any) -> None:
        """Take every decoded frame as it comes; whether it is shown is not decided here."""
        from aiortc.mediastreams import MediaStreamError

        with contextlib.suppress(MediaStreamError):
            while True:
                frame = await track.recv()
                now = time.monotonic()
                session.stats.picture_decoded()
                due = session.sync.picture_ready(_timestamp(session.video, frame), now)
                if session.player is None:  # no sound: nothing to wait for
                    session.slot.put(frame)
                else:
                    session.queue.put(frame, now, due)

    async def _present(self, mirror_id: str, session: Session) -> None:
        while True:
            frame = await session.slot.get()
            if session.behind:
                continue  # decoded before
            window, session.last = session.window, frame
            session.stats.handed_over()
            try:
                async with asyncio.timeout(self.window_timeout):
                    await window.show(frame)
            except (WindowError, TimeoutError) as error:
                session.stats.refused()
                if session.behind or window is not session.window:
                    continue  # closed for the background, not broken
                reason = str(error) or "it stopped taking pictures"
                if not await self._replace_window(mirror_id, session, reason):
                    return
                continue
            session.sync.picture_shown(_timestamp(session.video, frame), time.monotonic())
            self._shown(mirror_id, session, frame, session.stats.picture_shown())

    async def _replace_window(self, mirror_id: str, session: Session, reason: str) -> bool:
        now = time.monotonic()
        failed = session.window
        await failed.close()
        if session.replaced is not None and now - session.replaced < WINDOW_TRUST:
            LOG.warning("Mirror %s: the window failed again (%s)", mirror_id, reason)
            await self._fail(mirror_id, NO_WINDOW)
            return False
        LOG.warning("Mirror %s: the window failed (%s); opening another", mirror_id, reason)
        session.replaced = now
        session.stats.restarts += 1
        if session.window is failed and not session.behind:  # else another one took its place already
            self._new_window(session)
        return True

    def _shown(self, mirror_id: str, session: Session, frame: Any, stall: float) -> None:
        now = time.monotonic()
        previous = session.state
        size = (frame.width, frame.height)
        if previous.state != "live":
            LOG.info("Mirror %s: first picture after %.1f s, %dx%d", mirror_id, now - session.started, *size)
        elif (previous.width, previous.height) != size:
            LOG.info("Mirror %s: picture now %dx%d", mirror_id, *size)
        windows = previous.window + (session.window is not session.counted)
        session.counted = session.window
        self._set(
            mirror_id, state="live", width=frame.width, height=frame.height, window=windows, resuming=False
        )
        recent = session.stall_logged is not None and now - session.stall_logged < 10
        if stall > LONG_STALL and previous.state == "live" and not recent:
            session.stall_logged = now
            LOG.info(
                "Mirror %s: the picture stood still for %.1f s; %s",
                mirror_id,
                stall,
                session.stats.summary(session.slot.dropped),
            )

    async def _sound(self, mirror_id: str, session: Session, track: Any) -> None:
        from aiortc.mediastreams import MediaStreamError

        session.player = self._player(mirror_id, session)
        with contextlib.suppress(MediaStreamError):
            while True:
                frame = await track.recv()
                if session.behind:
                    continue  # decoded before
                pcm = bytes(frame.planes[0])[: frame.samples * FRAME_BYTES]
                session.player.push(pcm, _timestamp(session.audio, frame))

    def _player(self, mirror_id: str, session: Session) -> AudioPlayer:
        assert self.output is not None
        loop = asyncio.get_running_loop()

        def changed(state: str) -> None:  # from the player's thread
            if state != "playing":
                session.sync.sound_ended()
                session.delay.ended()
            loop.call_soon_threadsafe(self._sound_changed, mirror_id, state)

        def heard(timestamp: int | None, at: float) -> None:
            session.sync.sound_heard(timestamp, at)
            session.delay.heard(timestamp, at)

        return AudioPlayer(self.output, heard=heard, changed=changed)

    def _sound_changed(self, mirror_id: str, state: str) -> None:
        if (session := self.sessions.get(mirror_id)) is None or session.behind:
            return  # said just before its output closed
        LOG.info("Mirror %s: sound %s", mirror_id, state)
        self._set(mirror_id, audio=state)

    # -- signalling --------------------------------------------------------------------------------

    async def signal(self, mirror_id: str, message: dict) -> None:
        session = self.sessions.get(mirror_id)
        if session is None or not isinstance(message, dict):
            return
        sdp = message.get("sdp")
        if isinstance(sdp, dict) and sdp.get("type") == "offer" and isinstance(sdp.get("sdp"), str):
            await self._offer(mirror_id, session, sdp["sdp"])
        if "candidate" in message:
            await self._candidate(mirror_id, session, message["candidate"])

    async def _offer(self, mirror_id: str, session: Session, offer: str) -> None:
        from aiortc import RTCSessionDescription

        pc = session.pc
        if len(offer) > MAX_SDP or pc.remoteDescription is not None:
            return
        LOG.info("Mirror %s: offer with %s", mirror_id, describe(sdp_summary(offer)))
        try:
            if "\nm=video " not in "\n" + offer.replace("\r\n", "\n"):
                raise ValueError("no video in the offer")
            if session.wants_sound and not offers_opus(offer):
                # The phone asked, and then could not capture its sound: the picture alone, and say so.
                session.wants_sound = False
                self._set(mirror_id, audio="unavailable")
            description, candidates = split_candidates(offer)
            await pc.setRemoteDescription(RTCSessionDescription(description, "offer"))
            self._prepare(session)
            for candidate in candidates:
                await self._candidate(mirror_id, session, candidate)
            dtls = session.video.transport
            dtls.on("statechange", lambda: self._dtls(mirror_id, dtls.state))
            await pc.setLocalDescription(await pc.createAnswer())
        except Exception as error:  # any malformed offer ends the session
            LOG.info("Mirror %s: offer refused (%s)", mirror_id, type(error).__name__)
            await self._fail(mirror_id, BAD_OFFER)
            return
        answer = tune_answer(pc.localDescription.sdp)
        summary = sdp_summary(answer)
        LOG.info("Mirror %s: answer with %s", mirror_id, describe(summary))
        if not summary["candidates"]:
            await self._fail(mirror_id, NO_NETWORK)
            return
        session.progress["answered"] = True
        await session.send(
            {"type": "mirror_signal", "mirror_id": mirror_id, "sdp": {"type": "answer", "sdp": answer}}
        )

    def _prepare(self, session: Session) -> None:
        """After the offer is known and before any socket is open: one picture, one sound at most,
        the home network only, our bitrate feedback and our measurements."""

        def refused() -> None:
            session.candidates["refused"] += 1

        def heard() -> None:
            session.heard = time.monotonic()

        connections = {}
        for transceiver in session.pc.getTransceivers():
            if transceiver.stopped:  # a section the phone switched off
                continue
            receiver = transceiver.receiver
            ice = receiver.transport.transport._connection
            connections[id(ice)] = ice
            wanted = False
            if transceiver.kind == "video" and session.video is None:
                wanted, session.video = True, receiver
                session.estimator = install_estimator(receiver)
                _listen(receiver, session.sync.video, session.stats.packet)
            elif transceiver.kind == "audio" and session.wants_sound and session.audio is None:
                wanted, session.audio = True, receiver
                # Nothing but Opus: ``AudioPlayer`` takes 48 kHz stereo.
                transceiver._codecs = [c for c in transceiver._codecs if c.name.lower() == "opus"]
                _prompt_sound(receiver)
                _listen(receiver, session.sync.audio, _arrival(session.delay))
            transceiver.direction = "recvonly" if wanted else "inactive"
        for ice in connections.values():
            keep_to_lan(ice, refused=refused, heard=heard, **self.network)
            tell_of_the_end(ice)

    def _dtls(self, mirror_id: str, state: str) -> None:
        LOG.info("Mirror %s: DTLS %s", mirror_id, state)
        session = self.sessions.get(mirror_id)
        if session is not None and state == "connected":
            session.progress["dtls"] = True

    async def _candidate(self, mirror_id: str, session: Session, candidate: Any) -> None:
        from aiortc.sdp import candidate_from_sdp

        pc = session.pc
        counts = session.candidates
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


# -- what aiortc knows and does not offer: read, or listened to, on one receiver of one session ------


def _listen(receiver: Any, clock: Any, packet: Callable[[int, int], None] | None = None) -> None:
    """Pass each RTP packet's timestamp and size to ``packet`` and each sender report to ``clock``."""
    from aiortc.rtp import RtcpByePacket

    handle_rtp, handle_rtcp = receiver._handle_rtp_packet, receiver._handle_rtcp_packet

    async def on_rtp(rtp: Any, arrival_time_ms: int) -> None:
        if packet is not None:
            packet(rtp.timestamp, len(rtp.payload))
        await handle_rtp(rtp, arrival_time_ms=arrival_time_ms)

    async def on_rtcp(rtcp: Any) -> None:
        if (sender := getattr(rtcp, "sender_info", None)) is not None:
            clock.report(sender.ntp_timestamp, sender.rtp_timestamp)
        # The end of a sender would be the end of this stream for good. A phone that sends nothing while the
        # TV shows something else may say it, and goes on with the same connection; the end of a mirror is
        # noticed in other ways.
        if not isinstance(rtcp, RtcpByePacket):
            await handle_rtcp(rtcp)

    receiver._handle_rtp_packet, receiver._handle_rtcp_packet = on_rtp, on_rtcp


def _decode(receiver: Any, on: bool) -> None:
    """Whether what arrives is decoded. The connection does not notice: packets are still counted, and the
    phone still hears how they arrive."""

    async def leave(*_frames: Any, **_flags: Any) -> None:
        pass

    if receiver is None:
        return
    if on:
        vars(receiver).pop("_handle_encoded_frames", None)
    else:
        receiver._handle_encoded_frames = leave


async def _whole_picture(receiver: Any) -> None:
    """Nothing is decoded until a picture comes that needs none before it. Ask for one; aiortc asks again
    for as long as others come instead."""
    receiver._RTCRtpReceiver__keyframe_required = True
    receiver._RTCRtpReceiver__last_pli = time.monotonic()
    await receiver._send_rtcp_pli(receiver._RTCRtpReceiver__last_packet[2].ssrc)


def _arrival(delay: SoundDelay) -> Callable[[int, int], None]:
    return lambda timestamp, _size: delay.arrived(timestamp, time.monotonic())


def _rounded(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds, 3)


def _prompt_sound(receiver: Any) -> None:
    """aiortc keeps every packet of sound back until three more came (60 ms, for nothing: the sound
    server's buffer evens out the network) and waits 320 ms for a lost one. Here a packet goes on with
    the next one, and a lost one is given up after 80 ms."""
    from aiortc.jitterbuffer import JitterBuffer

    receiver._RTCRtpReceiver__jitter_buffer = JitterBuffer(capacity=4)


def _timestamp(receiver: Any, frame: Any) -> int | None:
    """The RTP timestamp a decoded frame came with (aiortc counts ``pts`` from its first frame)."""
    mapper = getattr(receiver, "_RTCRtpReceiver__timestamp_mapper", None)
    origin = getattr(mapper, "_origin", None)
    return None if origin is None or frame.pts is None else (origin + frame.pts) % (1 << 32)


def _codec(receiver: Any) -> str | None:
    """The codec of the last packet, as the contract names it; None before the first."""
    last = getattr(receiver, "_RTCRtpReceiver__last_packet", None)
    return last[1].name.upper() if last else None
