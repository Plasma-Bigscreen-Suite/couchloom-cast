"""Screen mirroring over WebRTC: a phone peer (aiortc) and the receiver in one process, on the LAN
address of this machine, with a window and a sound output the test controls."""

from __future__ import annotations

import asyncio
import gc
import logging
import sys
import threading
import time
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest

from couchloom_media.mirror import (
    NO_NETWORK,
    NO_OFFER,
    NO_WINDOW,
    WebRTCMirrorReceiver,
    aiortc_available,
)
from couchloom_media.mirror_audio import FRAME_BYTES, AudioError
from couchloom_media.mirror_net import (
    interface_addresses,
    keep_to_lan,
    lan_address,
    lan_addresses,
    tell_of_the_end,
)
from couchloom_media.mirror_video import WindowError


class FakeWindow:
    """Takes pictures at once, unless the test holds, breaks or hangs it."""

    def __init__(self) -> None:
        self.shown: list[tuple[float, tuple[int, int]]] = []
        self.open = asyncio.Event()
        self.open.set()
        self.broken = False
        self.closed = False
        self.prepared: list[tuple[int, int]] = []

    def prepare(self, like) -> None:
        self.prepared.append((like.width, like.height))

    async def show(self, frame) -> None:
        await self.open.wait()
        if self.broken:
            raise WindowError("mpv stopped")
        self.shown.append((time.monotonic(), (frame.width, frame.height)))

    async def close(self) -> None:
        self.closed = True

    @property
    def sizes(self) -> list[tuple[int, int]]:
        return list(dict.fromkeys(size for _, size in self.shown))


class Windows:
    """The factory a receiver gets, and every window it made."""

    def __init__(self, prepare=lambda window: None) -> None:
        self.made: list[FakeWindow] = []
        self.prepare = prepare

    def __call__(self) -> FakeWindow:
        self.made.append(FakeWindow())
        self.prepare(self.made[-1])
        return self.made[-1]


class FakeOutput:
    def __init__(self) -> None:
        self.played = 0
        self.delay = 0.05
        self.times: list[float] = []
        self.closed = threading.Event()

    def write(self, pcm: bytes) -> None:
        self.played += len(pcm) // FRAME_BYTES
        self.times.append(time.monotonic())

    def latency(self) -> float:
        return self.delay

    def close(self) -> None:
        self.closed.set()


async def connect_phone(
    receiver: WebRTCMirrorReceiver, mirror_id: str, track, need, *, offer_audio=False, codec=None, **wants
):
    """Offer ``track`` (and an audio track) from a phone peer; returns (phone, receiver's answer).
    ``wants`` is what the phone asked for when it started (``audio``, ``profile``)."""
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCRtpSender, RTCSessionDescription
    from aiortc.mediastreams import AudioStreamTrack

    answers: asyncio.Queue[dict] = asyncio.Queue()

    async def send(message: dict) -> None:
        await answers.put(message)

    assert (await receiver.start(mirror_id, send, **wants)).ok
    phone = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    phone.addTrack(track)
    if codec:
        known = RTCRtpSender.getCapabilities("video").codecs
        phone.getTransceivers()[0].setCodecPreferences([c for c in known if c.name.upper() == codec])
    if offer_audio:
        phone.addTrack(AudioStreamTrack())
    await phone.setLocalDescription(await phone.createOffer())
    offer = phone.localDescription.sdp
    has_lan = any(
        lan_address(line.split()[4]) for line in offer.splitlines() if line.startswith("a=candidate:")
    )
    if not has_lan:
        await phone.close()
        await receiver.stop(mirror_id)
    need(has_lan, "this machine has no private network address to mirror over")
    await receiver.signal(mirror_id, {"sdp": {"type": "offer", "sdp": offer}})
    reply = await asyncio.wait_for(answers.get(), 10)
    await phone.setRemoteDescription(RTCSessionDescription(reply["sdp"]["sdp"], "answer"))
    return phone, reply, answers, offer


async def until_state(receiver: WebRTCMirrorReceiver, check, timeout: float = 20.0):
    changed = asyncio.Event()
    receiver.subscribe(lambda _state: changed.set())
    async with asyncio.timeout(timeout):
        while not check():
            changed.clear()
            await changed.wait()


def privacy_findings(text: str) -> list:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "packaging" / "checks"))
    import privacy

    return privacy.scan_text(text, "log")


async def test_phone_screen_reaches_the_window(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    caplog.set_level(logging.INFO)
    from aiortc import VideoStreamTrack

    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    states = []
    receiver.subscribe(states.append)
    phone, reply, answers, offer = await connect_phone(
        receiver, "m1", VideoStreamTrack(), need, offer_audio=True
    )
    assert reply["type"] == "mirror_signal" and reply["mirror_id"] == "m1"
    assert reply["sdp"]["type"] == "answer" and "a=recvonly" in reply["sdp"]["sdp"]
    # The phone offered sound and did not ask for it: refused in the answer, never decoded.
    assert "a=inactive" in reply["sdp"]["sdp"].split("m=audio")[1].split("m=")[0]
    assert not (await receiver.start("m2", answers.put)).ok  # one mirror at a time
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    live = receiver.state("m1")
    assert (live.width, live.height) == (640, 480) and windows.made[0].sizes == [(640, 480)]
    assert live.audio == "off"
    # Trickled candidates: public, malformed, empty and oversized ones are ignored; LAN ones are added.
    before = dict(receiver.sessions["m1"].candidates)
    for text in [
        "candidate:9 1 udp 1 8.8.8.8 9 typ host",
        "garbage",
        "a=candidate:",
        "candidate:" + "1" * 1100,
        "candidate:7 1 udp 2130706431 192.168.1.77 50000 typ host",
    ]:
        await receiver.signal("m1", {"candidate": {"candidate": text, "sdpMid": "0", "sdpMLineIndex": 0}})
    counts = receiver.sessions["m1"].candidates
    assert (counts["used"], counts["dropped"]) == (before["used"] + 1, before["dropped"] + 1)
    # Neither a media id nor an index: aiortc refuses it, and it is not counted as usable.
    await receiver.signal(
        "m1", {"candidate": {"candidate": "candidate:8 1 udp 2130706431 192.168.1.78 5 typ host"}}
    )
    await receiver.signal("m1", {"candidate": {"candidate": 7}})
    await receiver.signal("m1", {"candidate": None})  # the end of the phone's candidates
    await receiver.signal("m1", {"sdp": {"type": "offer", "sdp": offer}})  # a second offer is ignored
    await receiver.signal("m1", {"sdp": {"type": "offer", "sdp": "x" * 70000}})
    assert answers.empty() and receiver.state("m1").state == "live"
    # The phone hangs up: an ordinary end of sharing, and everything is released.
    await phone.close()
    await until_state(receiver, lambda: receiver.state("m1") is None)
    assert states[-1].state == "ended" and states[-1].problem is None
    # The journal tells the story of the session, without one address in it.
    log = caplog.text
    for expected in (
        "Mirror m1: waiting for the phone's offer",
        "Mirror m1: offer with video codecs VP8",
        "Mirror m1: answer with video codecs VP8",
        "Mirror m1: ICE completed",
        "Mirror m1: DTLS connected",
        "Mirror m1: connection connected",
        "Mirror m1: first picture after",
        "Mirror m1: a phone candidate was refused (ValueError)",
        f"Mirror m1: phone sent {counts['used']} usable candidate(s), {counts['dropped']} not on the home",
        "Mirror m1 ended:",
    ):
        assert expected in log, expected
    assert "aioice" not in log and "aiortc" not in log  # they log addresses
    assert not privacy_findings(log)


async def test_connected_but_no_picture_is_a_failure(need):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import MediaStreamTrack

    class Silent(MediaStreamTrack):
        kind = "video"

        async def recv(self):
            await asyncio.Future()  # never a frame

    receiver = WebRTCMirrorReceiver(Windows(), connect_timeout=20)
    states = []
    receiver.subscribe(states.append)
    phone, _reply, _answers, _offer = await connect_phone(receiver, "m1", Silent(), need)
    pc = receiver.sessions["m1"].pc
    connected = asyncio.Event()
    pc.on("connectionstatechange", lambda: connected.set() if pc.connectionState == "connected" else None)
    if pc.connectionState != "connected":
        await asyncio.wait_for(connected.wait(), 20)
    await phone.close()
    await until_state(receiver, lambda: receiver.state("m1") is None)
    assert states[-1].state == "failed" and states[-1].problem.message == "The phone's screen never arrived"


async def test_mirror_that_never_connects_is_closed(need):
    need(aiortc_available(), "aiortc is not installed")
    receiver = WebRTCMirrorReceiver(Windows(), connect_timeout=0.2)
    states = []
    receiver.subscribe(states.append)
    assert (await receiver.start("m1", lambda _m: asyncio.sleep(0))).ok
    await until_state(receiver, lambda: receiver.state("m1") is None, 5)
    assert states[-1].state == "failed" and states[-1].problem.code == "timeout"
    assert (await receiver.start("m2", lambda _m: asyncio.sleep(0))).ok
    await receiver.signal("m2", {"sdp": {"type": "offer", "sdp": "v=0\r\nnonsense\r\n"}})
    assert receiver.state("m2") is None and states[-1].problem.code == "unsupported_media"
    assert (await receiver.start("m3", lambda _m: asyncio.sleep(0))).ok
    audio_only = "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
    await receiver.signal("m3", {"sdp": {"type": "offer", "sdp": audio_only}})
    assert receiver.state("m3") is None and states[-1].problem.message == "The phone's offer was not usable"
    assert (await receiver.start("m4", lambda _m: asyncio.sleep(0))).ok
    await receiver.stop("m4")
    assert states[-1].state == "ended"


async def test_a_phone_that_cannot_be_reached_is_told_why(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import RTCConfiguration, RTCPeerConnection, VideoStreamTrack

    caplog.set_level(logging.INFO)
    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    receiver = WebRTCMirrorReceiver(Windows(), connect_timeout=3)
    states = []
    receiver.subscribe(states.append)
    assert (await receiver.start("m1", send)).ok
    phone = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    phone.addTrack(VideoStreamTrack())
    await phone.setLocalDescription(await phone.createOffer())
    offer = phone.localDescription.sdp
    await phone.close()  # the phone never takes the answer: nothing answers the TV's checks
    await receiver.signal("m1", {"sdp": {"type": "offer", "sdp": offer}})
    await until_state(receiver, lambda: receiver.state("m1") is None, 10)
    assert sent[0]["sdp"]["type"] == "answer"
    problem = {
        "code": "timeout",
        "message": "The phone and the TV could not reach each other on this network",
    }
    assert sent[-1] == {"type": "mirror_signal", "mirror_id": "m1", "problem": problem}
    assert states[-1].state == "failed" and states[-1].problem.message == problem["message"]
    assert "Mirror m1 failed (timeout): The phone and the TV could not reach" in caplog.text
    assert not privacy_findings(caplog.text)
    # A phone that is gone before the reason can be sent: the session still closes.

    async def broken(_message: dict) -> None:
        raise ConnectionError

    assert (await receiver.start("m2", broken)).ok
    await receiver._fail("m2", NO_OFFER)
    assert receiver.state("m2") is None and states[-1].problem is NO_OFFER
    await receiver._fail("m2", NO_OFFER)  # already gone: nothing happens


def pictures(size_of, *, still_after: int | None = None):
    """A phone screen of 30 pictures a second whose size is ``size_of(n)``."""
    import av
    from aiortc import VideoStreamTrack

    class Screen(VideoStreamTrack):
        count = 0

        async def recv(self):
            pts, time_base = await self.next_timestamp()
            self.count += 1
            if still_after is not None and self.count > still_after:
                await asyncio.Future()
            picture = av.VideoFrame(*size_of(self.count), "rgb24")
            picture.pts, picture.time_base = pts, time_base
            return picture

    return Screen()


async def test_a_turned_phone_changes_the_picture_not_the_window(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    caplog.set_level(logging.INFO)
    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    screen = pictures(lambda n: (360, 640) if n > 15 else (640, 360))
    phone, *_ = await connect_phone(receiver, "m1", screen, need)
    await until_state(receiver, lambda: receiver.state("m1").height == 640)
    assert len(windows.made) == 1 and windows.made[0].sizes == [(640, 360), (360, 640)]
    assert "Mirror m1: first picture after" in caplog.text and "640x360" in caplog.text
    assert "Mirror m1: picture now 360x640" in caplog.text
    await phone.close()
    await until_state(receiver, lambda: receiver.state("m1") is None)
    assert windows.made[0].closed


async def test_a_stalled_window_costs_pictures_not_delay_and_then_shows_the_present(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import VideoStreamTrack

    caplog.set_level(logging.INFO)
    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    phone, *_ = await connect_phone(receiver, "m1", VideoStreamTrack(), need)
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    session, window = receiver.sessions["m1"], windows.made[0]
    window.open.clear()
    await asyncio.sleep(0.1)
    before = session.stats.decoded
    pending, waiting = [], []
    for _ in range(75):
        await asyncio.sleep(0.02)
        waiting.append(session.slot.pending)
        pending.append((await receiver.stats("m1"))["video"]["pending"])
    assert max(waiting) == 1
    assert max(pending) <= 2  # one waits; another may be on its way from the decoder this very moment
    assert session.stats.decoded - before > 25  # receiving and decoding went on meanwhile
    during = (await receiver.stats("m1"))["video"]
    assert during["renderer"] == {"backpressure": True, "restarts": 0}
    assert during["presented_fps"] < 15 < during["decoded_fps"] and during["dropped"] > 20
    newest = session.stats.decoded
    window.open.set()
    freed = time.monotonic()
    count = len(window.shown)
    async with asyncio.timeout(5):
        while len(window.shown) < count + 3:
            await asyncio.sleep(0.005)
    # The picture that was being taken, then the newest one, then live again: nothing is caught up on.
    assert window.shown[count + 2][0] - freed < 0.5
    assert session.stats.decoded - newest <= 4
    assert "the picture stood still for 1." in caplog.text
    stats = (await receiver.stats("m1"))["video"]
    assert 1.4 < stats["longest_stall"] < 3 and stats["codec"] == "VP8"
    assert stats["packets_lost"] == 0 and stats["jitter"] is not None
    await phone.close()
    await receiver.stop("m1")


@pytest.mark.parametrize("codec", ["VP8", "H264"])
async def test_a_still_screen_is_not_a_stall_and_its_last_picture_is_shown(need, codec):
    """The last picture before a screen stands still is not kept back until the next one comes."""
    need(aiortc_available(), "aiortc is not installed")
    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    screen = pictures(lambda n: (320, 240) if n < 10 else (240, 320), still_after=10)
    phone, *_ = await connect_phone(receiver, "m1", screen, need, codec=codec)
    await until_state(receiver, lambda: receiver.state("m1").height == 320, 5)
    await asyncio.sleep(1.5)
    video = (await receiver.stats("m1"))["video"]
    assert video["codec"] == codec and video["longest_stall"] < 1
    assert receiver.state("m1").state == "live"
    await phone.close()
    await receiver.stop("m1")


def android_offer(*codecs: tuple[int, str, str]) -> str:
    """A video offer as libwebrtc on Android writes it: payload type, codec, parameters."""
    lines = [
        "v=0",
        "o=- 1 2 IN IP4 127.0.0.1",
        "s=-",
        "t=0 0",
        "a=group:BUNDLE 0",
        "m=video 9 UDP/TLS/RTP/SAVPF " + " ".join(str(payload) for payload, _, _ in codecs),
        "c=IN IP4 0.0.0.0",
        "a=ice-ufrag:abcd",
        "a=ice-pwd:" + "a" * 24,
        "a=fingerprint:sha-256 " + ":".join(["AB"] * 32),
        "a=setup:actpass",
        "a=mid:0",
        "a=sendonly",
        "a=rtcp-mux",
    ]
    for payload, name, parameters in codecs:
        lines.append(f"a=rtpmap:{payload} {name}/90000")
        if parameters:
            lines.append(f"a=fmtp:{payload} {parameters}")
    # A sound section the phone switched off again.
    lines += ["m=audio 0 UDP/TLS/RTP/SAVPF 111", "c=IN IP4 0.0.0.0", "a=ice-ufrag:abcd"]
    lines += ["a=ice-pwd:" + "a" * 24, "a=fingerprint:sha-256 " + ":".join(["AB"] * 32), "a=setup:actpass"]
    lines += ["a=mid:1", "a=inactive", "a=rtcp-mux", "a=rtpmap:111 opus/48000/2"]
    return "\r\n".join([*lines, ""])


async def test_the_answer_keeps_the_phones_order_of_codecs(need):
    need(aiortc_available(), "aiortc is not installed")
    h264 = "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id="
    high, baseline = (96, "H264", h264 + "640c1f"), (98, "H264", h264 + "42e02a")
    vp8, vp9 = (100, "VP8", ""), (101, "VP9", "profile-id=0")
    for offered, expected in (
        ((high, baseline, vp8, vp9), "98 100"),  # a hardware encoder: H.264, constrained baseline
        ((vp8, vp9, baseline), "100 98"),
        ((high, vp9, vp8), "100"),
    ):
        sent = []

        async def send(message: dict, sent=sent) -> None:
            sent.append(message)

        receiver = WebRTCMirrorReceiver(Windows())
        assert (await receiver.start("m1", send)).ok
        await receiver.signal("m1", {"sdp": {"type": "offer", "sdp": android_offer(*offered)}})
        need("sdp" in sent[0], "this machine has no private network address to mirror over")
        answer = sent[0]["sdp"]["sdp"]
        assert f"UDP/TLS/RTP/SAVPF {expected}\r\n" in answer
        assert "m=audio 0 " in answer
        await receiver.stop("m1")


@pytest.mark.parametrize("profile", ["baseline", "high"])
def test_an_h264_encoders_pictures_come_out_one_by_one(need, profile):
    """Decoded at once, not kept back for reordering: a phone's last picture may be the last for long."""
    need(aiortc_available(), "aiortc is not installed")
    from fractions import Fraction

    import av
    from aiortc.codecs.h264 import H264Decoder
    from aiortc.jitterbuffer import JitterFrame

    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height, encoder.pix_fmt = 576, 1280, "yuv420p"
    encoder.time_base = Fraction(1, 30)
    encoder.options = {"tune": "zerolatency", "preset": "ultrafast", "profile": profile}
    decoder = H264Decoder()
    for n in range(10):
        frame = av.VideoFrame(576, 1280, "yuv420p")
        frame.pts = n
        data = b"".join(bytes(packet) for packet in encoder.encode(frame))
        out = decoder.decode(JitterFrame(data=data, timestamp=n * 3000))
        assert [(f.width, f.height, f.pts) for f in out] == [(576, 1280, n * 3000)]


async def test_a_phone_that_vanishes_is_noticed(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    caplog.set_level(logging.INFO)
    receiver = WebRTCMirrorReceiver(Windows(), connect_timeout=20)
    states = []
    receiver.subscribe(states.append)
    # The picture stands still all along; a phone that is there is heard all the same.
    phone, *_ = await connect_phone(receiver, "m1", pictures(lambda n: (320, 240), still_after=10), need)
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    await asyncio.sleep(4)
    assert not any(state.stalled for state in states)
    ice = receiver.sessions["m1"].video.transport.transport._connection
    deliver = [(protocol, protocol.datagram_received) for protocol in ice._protocols]

    def gone(yes: bool) -> None:
        for protocol, receive in deliver:
            protocol.datagram_received = (lambda data, addr: None) if yes else receive

    receiver.silent, receiver.gone = 1.5, 4
    gone(True)
    await until_state(receiver, lambda: receiver.state("m1").stalled, 5)
    assert receiver.state("m1").state == "live" and (await receiver.stats("m1"))["silent"] >= 1.5
    gone(False)
    await until_state(receiver, lambda: not receiver.state("m1").stalled, 5)
    gone(True)
    started = time.monotonic()
    await until_state(receiver, lambda: receiver.state("m1") is None, 10)
    assert time.monotonic() - started < 6 and states[-1].state == "ended"
    assert "the phone is silent" in caplog.text and "the phone is back" in caplog.text
    assert "nothing from the phone for 4 s" in caplog.text
    await phone.close()


async def test_a_window_that_dies_is_replaced_once(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import VideoStreamTrack

    caplog.set_level(logging.INFO)
    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    states = []
    receiver.subscribe(states.append)
    phone, _reply, answers, _offer = await connect_phone(receiver, "m1", VideoStreamTrack(), need)
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    assert receiver.state("m1").window == 1
    windows.made[0].broken = True
    async with asyncio.timeout(5):
        while receiver.state("m1").window < 2:
            await asyncio.sleep(0.01)
    assert windows.made[1].shown  # told only once the new window is on the screen
    assert [state.window for state in states if state.window != 1] == [2]  # one event, for the TV app
    assert windows.made[0].closed and receiver.state("m1").state == "live"
    assert (await receiver.stats("m1"))["video"]["renderer"]["restarts"] == 1
    windows.made[1].open.clear()  # this one hangs instead
    receiver.window_timeout = 0.2
    await until_state(receiver, lambda: receiver.state("m1") is None)
    assert states[-1].problem is NO_WINDOW and windows.made[1].closed and len(windows.made) == 2
    problem = {"code": "internal", "message": "The TV could not show the phone's screen"}
    assert (await asyncio.wait_for(answers.get(), 5))["problem"] == problem
    assert "the window failed (mpv stopped); opening another" in caplog.text
    assert "the window failed again (it stopped taking pictures)" in caplog.text
    await phone.close()


async def test_a_window_that_never_opens_is_not_blamed_on_the_phone(need):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import VideoStreamTrack

    receiver = WebRTCMirrorReceiver(Windows(lambda window: window.open.clear()), connect_timeout=2)
    states = []
    receiver.subscribe(states.append)
    phone, *_ = await connect_phone(receiver, "m1", VideoStreamTrack(), need)
    await until_state(receiver, lambda: receiver.state("m1") is None)
    assert [state.state for state in states] == ["failed", "failed"]  # it was never live
    assert states[-1].problem is NO_WINDOW
    await phone.close()


async def test_nothing_is_left_after_a_session(need):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import VideoStreamTrack

    windows, outputs = Windows(), []

    def output():
        outputs.append(FakeOutput())
        return outputs[-1]

    receiver = WebRTCMirrorReceiver(windows, output=output, connect_timeout=20)
    before = asyncio.all_tasks()
    phone, *_ = await connect_phone(
        receiver, "m1", VideoStreamTrack(), need, offer_audio=True, audio=True, profile="movie"
    )
    await until_state(receiver, lambda: receiver.state("m1").audio == "playing")
    session = receiver.sessions["m1"]
    windows.made[0].open.clear()  # ended while the window is busy
    await asyncio.sleep(0.05)
    started = time.monotonic()
    await receiver.stop("m1")
    assert time.monotonic() - started < 2
    assert outputs[0].closed.is_set() and windows.made[0].closed
    assert session.pc.connectionState == "closed" and all(task.done() for task in session.tasks)
    await phone.close()
    async with asyncio.timeout(5):
        while asyncio.all_tasks() - before:
            await asyncio.sleep(0.01)
    assert not [thread for thread in threading.enumerate() if thread.name.startswith("mirror")]


# -- sound -----------------------------------------------------------------------------------------


async def test_the_phones_sound_is_played_in_step(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import VideoStreamTrack

    caplog.set_level(logging.INFO)
    output = FakeOutput()
    output.delay = 0.2  # a slow output: pictures are held a little for it
    receiver = WebRTCMirrorReceiver(Windows(), output=lambda: output, connect_timeout=20)
    receiver.reports = (0.2,)
    receiver.report_every = 0.5
    phone, reply, *_ = await connect_phone(
        receiver, "m1", VideoStreamTrack(), need, offer_audio=True, audio=True, profile="movie"
    )
    sound = reply["sdp"]["sdp"].split("m=audio")[1].split("m=")[0]
    assert "a=recvonly" in sound and "opus/48000/2" in sound and "PCMU" not in sound
    assert "stereo=1" in sound
    await until_state(receiver, lambda: receiver.state("m1").audio == "playing")
    async with asyncio.timeout(10):  # both streams' first sender reports
        while (stats := await receiver.stats("m1"))["audio"]["drift"] is None:
            await asyncio.sleep(0.05)
    assert stats["audio"]["state"] == "playing" and stats["audio"]["codec"] == "OPUS"
    assert abs(stats["audio"]["drift"]) < 0.5
    assert stats["audio"]["output_latency"] == 0.2
    # in the receiver: the output's 0.2 s less the packet itself, and what it waited for the next one
    assert 0.17 < stats["audio"]["latency"] < 0.35
    assert stats["audio"]["ran_out"] == 0 and stats["audio"]["left_out"] >= 0
    assert stats["audio"]["splices"] == {"removed": 0, "repeated": 0, "forced": 0}
    assert output.played > 960
    await asyncio.sleep(1)
    hold = (await receiver.stats("m1"))["video"]["hold"]
    assert 0 < hold["delay"] <= 0.16 and 1 <= hold["queued"] <= 6  # pictures wait for it
    assert receiver.sessions["m1"].sync.ahead == 0
    assert "sound wanted, profile movie" in caplog.text and "Mirror m1: sound playing" in caplog.text
    assert "ms behind the picture, pictures held " in caplog.text
    assert "ms in the receiver, ran out 0 time(s)" in caplog.text
    assert "0 packet(s) left out, spliced 0 time(s)" in caplog.text
    assert not privacy_findings(caplog.text)
    await phone.close()
    await receiver.stop("m1")
    assert output.closed.is_set()


async def test_without_sound_no_picture_goes_through_the_queue(need, monkeypatch):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import VideoStreamTrack

    def never(*_args) -> None:
        raise AssertionError("a picture waited")

    monkeypatch.setattr("couchloom_media.mirror.PictureQueue.put", never)
    monkeypatch.setattr("couchloom_media.mirror.PictureQueue.run", never)
    receiver = WebRTCMirrorReceiver(Windows(), output=FakeOutput, connect_timeout=20)
    phone, *_ = await connect_phone(receiver, "m1", VideoStreamTrack(), need)
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    await asyncio.sleep(0.3)
    assert receiver.state("m1").state == "live"
    assert (await receiver.stats("m1"))["video"]["hold"] == {"delay": 0.0, "queued": 0}
    await phone.close()
    await receiver.stop("m1")


async def test_what_the_phone_says_of_its_stamps_is_used(need):
    need(aiortc_available(), "aiortc is not installed")
    receiver = WebRTCMirrorReceiver(Windows(), output=FakeOutput, connect_timeout=20)
    assert (await receiver.start("m1", lambda _m: asyncio.sleep(0), audio=True, sound_ahead=0.054)).ok
    assert receiver.sessions["m1"].sync.ahead == 0.054
    await receiver.stop("m1")


async def test_an_end_that_is_canceled_by_a_shutdown_still_releases_everything(need):
    """The phone leaves and the TV stops at the same moment: what ends the session is canceled."""
    need(aiortc_available(), "aiortc is not installed")
    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    assert (await receiver.start("m1", lambda _m: asyncio.sleep(0))).ok
    session, closing, go = receiver.sessions["m1"], asyncio.Event(), asyncio.Event()

    async def close() -> None:
        closing.set()
        await go.wait()
        windows.made[0].closed = True

    windows.made[0].close = close
    ending = asyncio.create_task(receiver.stop("m1"))
    await closing.wait()
    ending.cancel()
    await asyncio.sleep(0.01)
    assert not ending.done()  # it waits for the window
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await ending
    assert windows.made[0].closed and session.pc.connectionState == "closed"
    assert all(task.done() for task in session.tasks)


async def test_the_garbage_collector_leaves_what_was_there_alone(need):
    """It stopped every thread for 60 ms a second to look through the whole receiver."""
    need(aiortc_available(), "aiortc is not installed")
    receiver = WebRTCMirrorReceiver(Windows(), connect_timeout=20)
    before = gc.get_freeze_count()
    assert (await receiver.start("m1", lambda _m: asyncio.sleep(0))).ok
    try:
        assert gc.get_freeze_count() > before + 10_000
        assert len(gc.get_objects()) < 10_000  # what a collection looks through now
    finally:
        await receiver.stop("m1")
    assert gc.get_freeze_count() == 0


async def test_a_lost_packet_of_sound_is_not_waited_for(need):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import VideoStreamTrack

    output = FakeOutput()
    receiver = WebRTCMirrorReceiver(Windows(), output=lambda: output, connect_timeout=20)
    phone, *_ = await connect_phone(
        receiver, "m1", VideoStreamTrack(), need, offer_audio=True, audio=True, profile=None
    )
    track = receiver.sessions["m1"].audio
    deliver, count = track._handle_rtp_packet, 0

    async def lossy(packet, arrival_time_ms: int) -> None:
        nonlocal count
        count += 1
        if count % 25:
            await deliver(packet, arrival_time_ms=arrival_time_ms)

    track._handle_rtp_packet = lossy
    await until_state(receiver, lambda: receiver.state("m1").audio == "playing")
    await asyncio.sleep(2)
    gaps = [b - a for a, b in pairwise(output.times)]
    assert count > 75 and max(gaps) < 0.2, max(gaps)
    await phone.close()
    await receiver.stop("m1")


async def test_mirroring_goes_on_without_sound(need):
    """The TV has none, the phone's offer has none, or the output cannot be opened."""
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import VideoStreamTrack

    def refuse():
        raise AudioError("no sound output (PulseAudio error 6)")

    for options, offered, expected in (
        ({}, True, "unavailable"),
        ({"output": refuse, "sound": lambda: False}, True, "unavailable"),
        ({"output": refuse}, True, "unavailable"),
        ({"output": FakeOutput}, False, "unavailable"),  # Android refused to capture it after all
    ):
        receiver = WebRTCMirrorReceiver(Windows(), connect_timeout=20, **options)
        phone, *_ = await connect_phone(
            receiver, "m1", VideoStreamTrack(), need, offer_audio=offered, audio=True
        )
        await until_state(
            receiver, lambda receiver=receiver: receiver.state("m1").state == "live"
        )  # the picture does not wait for the sound
        await until_state(
            receiver,
            lambda receiver=receiver, expected=expected: receiver.state("m1").audio == expected,
        )
        stats = await receiver.stats("m1")
        assert stats["audio"]["state"] == expected and stats["audio"]["drift"] is None
        await phone.close()
        await receiver.stop("m1")


async def test_what_this_tv_can_do(need):
    need(aiortc_available(), "aiortc is not installed")
    silent = WebRTCMirrorReceiver(Windows())
    assert silent.capabilities() == {
        "audio": False,
        "video_codecs": ["VP8", "H264"],
        "stats": True,
        "sound_ahead": True,
        "background": True,
    }
    there = True
    receiver = WebRTCMirrorReceiver(Windows(), output=FakeOutput, sound=lambda: there)
    assert receiver.capabilities()["audio"] is True
    there = False  # the sound server went away
    assert receiver.capabilities()["audio"] is False
    # No player to show anything in: said before the phone starts, not after a black screen.
    blind = WebRTCMirrorReceiver()
    refused = await blind.start("m1", lambda _m: asyncio.sleep(0))
    assert blind.capabilities() is None and not refused.ok and "mpv" in refused.problem.message


# -- the network -----------------------------------------------------------------------------------


async def test_a_tv_without_a_home_address_says_so(need):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import RTCConfiguration, RTCPeerConnection, VideoStreamTrack

    sent = []

    async def send(message: dict) -> None:
        sent.append(message)

    receiver = WebRTCMirrorReceiver(Windows(), interfaces=lambda: [("eno1", "2001:db8::43")])
    assert (await receiver.start("m1", send)).ok
    phone = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    phone.addTrack(VideoStreamTrack())
    await phone.setLocalDescription(await phone.createOffer())
    offer = phone.localDescription.sdp
    await phone.close()
    await receiver.signal("m1", {"sdp": {"type": "offer", "sdp": offer}})
    assert receiver.state("m1") is None
    assert [m.get("problem", {}).get("message") for m in sent] == [NO_NETWORK.message]


async def test_a_connection_that_closed_early_still_ends_its_monitor(lan_connection):
    """Asked after the end, it said nothing at once, again and again: the whole receiver stood still."""
    from aioice.ice import ConnectionClosed

    connection = lan_connection()
    tell_of_the_end(connection)
    waiting = asyncio.create_task(connection.get_event())
    await asyncio.sleep(0)
    await connection.close()
    assert isinstance(await waiting, ConnectionClosed)
    assert isinstance(await connection.get_event(), ConnectionClosed)


async def test_the_answer_stays_in_the_port_range(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import VideoStreamTrack

    caplog.set_level(logging.INFO)
    ports = (47800, 47819)
    receiver = WebRTCMirrorReceiver(Windows(), ports=ports, connect_timeout=20)
    phone, reply, *_ = await connect_phone(receiver, "m1", VideoStreamTrack(), need)
    candidates = [
        line.split() for line in reply["sdp"]["sdp"].splitlines() if line.startswith("a=candidate:")
    ]
    assert candidates and all(ports[0] <= int(c[5]) <= ports[1] for c in candidates)
    assert all(lan_address(c[4]) for c in candidates)
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    ice = receiver.sessions["m1"].video.transport.transport._connection
    ice.request_received(None, ("8.8.8.8", 9), None)  # dropped before anyone looks at it
    await phone.close()
    await receiver.stop("m1")
    assert "Mirror m1: 1 check(s) from outside the home network ignored" in caplog.text


@pytest.fixture
async def lan_connection(need):
    """An aioice connection as a session has it, held to the home network."""
    need(aiortc_available(), "aiortc is not installed")
    from aioice import Connection

    made = []

    def make(**options):
        made.append(Connection(ice_controlling=False))
        keep_to_lan(made[-1], **options)
        return made[-1]

    yield make
    for connection in made:
        await connection.close()


async def test_a_full_port_range_offers_nothing(lan_connection, need, caplog):
    address = next(iter(lan_addresses(interface_addresses())), None)
    need(address is not None, "this machine has no private network address")
    loop = asyncio.get_running_loop()
    taken, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=(address, 0))
    port = taken.get_extra_info("sockname")[1]
    connection = lan_connection(ports=(port, port), interfaces=lambda: [("eno1", address)])
    await connection.gather_candidates()
    assert connection.local_candidates == [] and "No free port in" in caplog.text
    assert address not in caplog.text
    taken.close()


async def test_nobody_outside_the_home_network_becomes_a_candidate(lan_connection, need):
    """A check with the right password from a public address (peer-reflexive), and a ``.local`` name
    that points at one."""
    from aioice import Candidate, stun

    address = next(iter(lan_addresses(interface_addresses())), None)
    need(address is not None, "this machine has no private network address")
    refused = []
    connection = lan_connection(interfaces=lambda: [("eno1", address)], refused=lambda: refused.append(1))
    await connection.gather_candidates()
    assert [c.host for c in connection.local_candidates] == [address]
    connection.remote_username, connection.remote_password = "phone", "a password of the phone"
    connection._early_checks_done = True
    protocol = connection._protocols[0]
    answered = []
    protocol.send_stun = lambda message, addr: answered.append(addr)

    def check(host: str) -> None:
        request = stun.Message(message_method=stun.Method.BINDING, message_class=stun.Class.REQUEST)
        request.attributes["USERNAME"] = f"{connection.local_username}:phone"
        request.attributes["PRIORITY"] = 1845501695
        request.attributes["ICE-CONTROLLING"] = 1
        request.add_message_integrity(connection.local_password.encode())
        protocol.datagram_received(bytes(request), (host, 50000))

    for outside in ("8.8.8.8", "2001:4860:4860::8888", "100.64.0.7"):
        check(outside)
        protocol.datagram_received(b"\x80media", (outside, 50000))
    assert answered == [] and connection.remote_candidates == [] and len(refused) == 3
    assert connection._queue.empty()
    check("192.168.1.40")  # the phone, before its own candidates arrived
    assert answered[0] == ("192.168.1.40", 50000)
    assert [(c.host, c.type) for c in connection.remote_candidates] == [("192.168.1.40", "prflx")]
    named = Candidate.from_sdp("7 1 udp 2130706431 phone.local 50002 typ host")
    connection._add_remote_candidate(named, "203.0.113.9")
    assert len(refused) == 4 and len(connection.remote_candidates) == 1
    connection._add_remote_candidate(named, "192.168.1.41")
    assert len(connection.remote_candidates) == 2


async def test_behind_something_else_a_mirror_costs_nothing_and_comes_back(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    caplog.set_level(logging.INFO)
    windows, outputs = Windows(), []

    def output() -> FakeOutput:
        outputs.append(FakeOutput())
        return outputs[-1]

    receiver = WebRTCMirrorReceiver(windows, output=output, connect_timeout=20)
    receiver.reports, receiver.report_every = (), 0.2
    receiver.silent, receiver.gone = 2.0, 4.0
    said = []
    receiver.subscribe(lambda state: said.append((state.state, state.stalled)))
    assert not await receiver.background("m1", True)  # no such mirror
    screen = pictures(lambda _n: (320, 240))
    phone, *_ = await connect_phone(receiver, "m1", screen, need, offer_audio=True, audio=True)
    assert not await receiver.background("m1", True)  # it has not shown anything yet
    await until_state(
        receiver, lambda: receiver.state("m1").state == "live" and receiver.state("m1").audio == "playing"
    )

    assert await receiver.background("m1", True)
    assert windows.made[0].closed and outputs[0].closed.is_set()  # blank and silent when it returns
    assert receiver.state("m1").audio == "off" and receiver.state("m1").state == "live"
    assert await receiver.background("m1", True)  # said twice
    await asyncio.sleep(0.3)  # what the decoders had left
    caplog.clear()
    session = receiver.sessions["m1"]
    decoded, packets, played = session.stats.decoded, session.stats.packets, outputs[0].played
    await asyncio.sleep(4.5)  # longer than a phone may be silent
    assert session.stats.decoded == decoded and outputs[0].played == played
    assert session.stats.packets > packets and set(said) <= {("connecting", False), ("live", False)}
    assert len(windows.made) == 1 and "pictures per second" not in caplog.text
    stats = await receiver.stats("m1")
    assert stats["connection"] == "connected" and stats["video"]["presented_fps"] == 0

    began = time.monotonic()
    assert await receiver.background("m1", False)
    await until_state(
        receiver, lambda: receiver.state("m1").window == 2 and receiver.state("m1").audio == "playing"
    )
    assert time.monotonic() - began < 2  # with a whole picture that was asked for, on the same connection
    assert len(windows.made) == len(outputs) == 2 and windows.made[1].shown[0][0] - began < 1.5
    # it opens while the picture is still asked for, which only the first window has to wait for
    assert [window.prepared for window in windows.made] == [[], [(320, 240)]]
    assert session.stats.longest_stall < 2 and session.stats.restarts == 0  # not the time in the background
    assert await receiver.background("m1", False)
    await phone.close()
    await receiver.stop("m1")
    assert windows.made[1].closed and outputs[1].closed.is_set()


async def test_what_the_decoders_had_left_is_dropped_in_the_background(need):
    need(aiortc_available(), "aiortc is not installed")
    windows, outputs = Windows(), []

    def output() -> FakeOutput:
        outputs.append(FakeOutput())
        return outputs[-1]

    receiver = WebRTCMirrorReceiver(windows, output=output, connect_timeout=20)
    screen = pictures(lambda _n: (320, 240))
    phone, *_ = await connect_phone(receiver, "m1", screen, need, offer_audio=True, audio=True)
    await until_state(
        receiver, lambda: receiver.state("m1").state == "live" and receiver.state("m1").audio == "playing"
    )
    assert await receiver.background("m1", True)
    await asyncio.sleep(0.2)
    session = receiver.sessions["m1"]
    shown, played, kept = len(windows.made[0].shown), outputs[0].played, session.player
    late = asyncio.Queue()  # a sound frame that was decoded before, like the picture below

    class Left:
        async def recv(self):
            return await late.get()

    session.slot.put(object())
    late.put_nowait(object())
    again = asyncio.create_task(receiver._sound("m1", session, Left()))
    await asyncio.sleep(0.2)
    assert session.slot.pending == 0 and late.empty() and not again.done()  # taken, and not looked at
    receiver._sound_changed("m1", "playing")  # said just before its output closed
    assert receiver.state("m1").audio == "off"
    assert len(windows.made[0].shown) == shown and outputs[0].played == played and len(windows.made) == 1
    again.cancel()
    await asyncio.gather(again, return_exceptions=True)
    session.player.close()
    session.player = kept
    await phone.close()
    await receiver.stop("m1")


@pytest.mark.parametrize("ending", ["breaks", "hangs"])
async def test_a_window_closed_for_the_background_has_not_failed(need, caplog, ending):
    need(aiortc_available(), "aiortc is not installed")
    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    phone, *_ = await connect_phone(receiver, "m1", pictures(lambda _n: (320, 240)), need)
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    window = windows.made[0]
    window.open.clear()  # it is taking a picture when the person goes home
    session = receiver.sessions["m1"]
    async with asyncio.timeout(5):
        while session.stats._handed is None:
            await asyncio.sleep(0.01)
    if ending == "breaks":
        assert await receiver.background("m1", True)
        window.broken = True
        window.open.set()
        await asyncio.sleep(0.2)
        assert await receiver.background("m1", False)
    else:  # it only answers when its successor is there
        assert await receiver.background("m1", True) and await receiver.background("m1", False)
        window.broken = True
        window.open.set()
    await until_state(receiver, lambda: receiver.state("m1").window == 2)
    assert session.stats.restarts == 0 and len(windows.made) == 2 and "the window failed" not in caplog.text
    await phone.close()
    await receiver.stop("m1")


async def test_a_mirror_that_ends_on_its_way_back_opens_nothing(need):
    need(aiortc_available(), "aiortc is not installed")
    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    phone, *_ = await connect_phone(receiver, "m1", pictures(lambda _n: (320, 240)), need)
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    assert await receiver.background("m1", True)
    session = receiver.sessions["m1"]
    async with session.turning:
        back = asyncio.create_task(receiver.background("m1", False))
        await asyncio.sleep(0)
        await receiver.stop("m1")
    await back
    assert len(windows.made) == 1
    await phone.close()


async def test_a_picture_whose_window_is_minimized_gets_a_new_one_in_front(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    assert not await receiver.raise_window("m1")  # no such mirror
    phone, *_ = await connect_phone(receiver, "m1", pictures(lambda _n: (320, 240)), need)
    session = receiver.sessions["m1"]
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    first, live = session.window, session.state
    session.state = replace(live, state="connecting")
    for covered in (None, 2.0):  # there is nothing to raise yet
        assert await receiver.raise_window("m1", covered) and session.window is first
    session.state = live
    made = len(windows.made)
    working = set(session.tasks)
    now = time.monotonic()
    for lost in (None, now - 1):  # it has the keyboard, or lost it to what came over it 2 s ago
        first.lost = lost
        assert await receiver.raise_window("m1", 2.0)
        await asyncio.sleep(0.1)
        assert session.window is first and not first.closed
    first.lost = now - 5
    assert await receiver.raise_window("m1", 2.0)  # it was minimized before anything came over it
    await until_state(receiver, lambda: receiver.state("m1").window == 2)
    assert first.closed and len(windows.made) == made + 1
    assert await receiver.raise_window("m1")  # Home, and back at once
    await until_state(receiver, lambda: receiver.state("m1").window == 3)
    assert session.stats.restarts == 0 and "the window failed" not in caplog.text
    await asyncio.sleep(0.6)
    assert session.tasks <= working  # what looked after a window is not kept
    assert await receiver.background("m1", True)
    assert not await receiver.raise_window("m1") and not await receiver.raise_window("m1", 2.0)
    assert len(windows.made) == made + 2
    await phone.close()
    await receiver.stop("m1")


class KeyWindow(FakeWindow):
    """One that says whether it has the keyboard, as mpv does."""

    def __init__(self) -> None:
        super().__init__()
        self.had, self.lost, self.opened = False, None, None
        self.told = lambda _focused, _again: None

    def focus(self, on: bool, again: bool = False) -> None:
        self.opened = self.opened or time.monotonic()
        self.had = self.had or on
        self.lost = None if on else time.monotonic()
        self.told(on, again)


async def mirrored(need):
    need(aiortc_available(), "aiortc is not installed")
    made: list[KeyWindow] = []

    def window() -> KeyWindow:
        made.append(KeyWindow())
        return made[-1]

    receiver = WebRTCMirrorReceiver(window, connect_timeout=20)
    receiver.keys_wait, receiver.open_wait = 0.1, 0.4
    phone, *_ = await connect_phone(receiver, "m1", pictures(lambda _n: (320, 240)), need)
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    return receiver, phone, made


async def test_a_window_that_never_had_the_keyboard_was_minimized_as_it_opened(need):
    """Home in the very moment the player's window appears: it did not come to have the keyboard."""
    receiver, phone, made = await mirrored(need)
    assert await receiver.raise_window("m1", 0.2)
    await asyncio.sleep(0.2)
    assert len(made) == 1  # it is not open yet
    made[0].opened = time.monotonic()
    await until_state(receiver, lambda: receiver.state("m1").window == 2)
    assert made[0].closed
    # one that gets it a moment after it opened is fine, and so is one of which nothing is known
    for opens in (True, False):
        assert await receiver.raise_window("m1", 0.2)
        if opens:
            made[1].opened = time.monotonic()
            await asyncio.sleep(0.05)
            made[1].focus(True)
        else:
            made[1].had, made[1].opened = False, None
        await asyncio.sleep(0.6)
        assert len(made) == 2 and not made[1].closed
    await phone.close()
    await receiver.stop("m1")


async def test_a_new_window_that_does_not_come_to_the_front_is_tried_once_more(need):
    receiver, phone, made = await mirrored(need)
    assert await receiver.raise_window("m1")
    made[1].opened = time.monotonic()
    await until_state(receiver, lambda: len(made) == 3)
    made[2].opened = time.monotonic()
    await asyncio.sleep(0.3)
    assert len(made) == 3  # not for ever
    assert await receiver.raise_window("m1")
    made[3].focus(True)
    made[3].focus(False)  # the overlay takes the keys
    await asyncio.sleep(0.3)
    assert len(made) == 4
    # it is looked at while the mirror goes to the background
    assert await receiver.raise_window("m1")
    assert await receiver.background("m1", True)
    await asyncio.sleep(0.6)
    assert len(made) == 5
    await phone.close()
    await receiver.stop("m1")


async def test_who_has_the_keyboard_is_told(need):
    receiver, phone, made = await mirrored(need)

    def says() -> tuple[bool | None, int]:
        state = receiver.state("m1")
        return state.focused, state.chosen

    assert says() == (False, 0)
    made[0].focus(True)
    assert says() == (True, 0)
    made[0].focus(False)
    assert says() == (False, 0)
    made[0].focus(True, again=True)  # chosen in the task list
    assert says() == (True, 1)
    assert await receiver.raise_window("m1")
    assert says() == (False, 1)
    made[0].focus(True, again=True)  # the last words of the one before
    assert says() == (False, 1)
    made[1].focus(True)
    assert await receiver.background("m1", True)
    assert says() == (False, 1)
    await phone.close()
    await receiver.stop("m1")


async def test_a_mirror_that_is_back_waits_for_the_phones_picture(need):
    """A phone that stopped capturing takes its time. What was shown last is not passed off as its screen."""
    receiver, phone, made = await mirrored(need)
    session = receiver.sessions["m1"]
    assert not receiver.state("m1").resuming
    assert await receiver.background("m1", True)
    assert not receiver.state("m1").resuming
    decode = session.video._handle_encoded_frames
    assert await receiver.background("m1", False)
    session.video._handle_encoded_frames = decode  # nothing comes yet
    assert receiver.state("m1").resuming and receiver.state("m1").state == "live"
    assert await receiver.raise_window("m1")
    await asyncio.sleep(0.3)
    assert receiver.state("m1").resuming and made[-1].shown == []
    del session.video._handle_encoded_frames
    await until_state(receiver, lambda: not receiver.state("m1").resuming)
    assert made[-1].shown
    await phone.close()
    await receiver.stop("m1")


async def test_a_new_window_shows_a_still_screen_at_once(need):
    need(aiortc_available(), "aiortc is not installed")
    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    phone, *_ = await connect_phone(receiver, "m1", pictures(lambda _n: (320, 240), still_after=5), need)
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    await asyncio.sleep(0.5)
    began = time.monotonic()
    assert await receiver.raise_window("m1")
    await until_state(receiver, lambda: receiver.state("m1").window == 2)
    assert windows.made[-1].shown[0][0] - began < 0.3
    await phone.close()
    await receiver.stop("m1")


async def test_a_window_that_fails_while_another_takes_its_place(need):
    need(aiortc_available(), "aiortc is not installed")
    windows = Windows()
    receiver = WebRTCMirrorReceiver(windows, connect_timeout=20)
    phone, *_ = await connect_phone(receiver, "m1", pictures(lambda _n: (320, 240)), need)
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    session = receiver.sessions["m1"]
    first = session.window
    closing = asyncio.Event()

    async def slow() -> None:
        first.closed = True
        closing.set()
        await asyncio.sleep(0.1)

    first.close, first.broken = slow, True
    await asyncio.wait_for(closing.wait(), 5)
    assert await receiver.raise_window("m1")
    await until_state(receiver, lambda: receiver.state("m1").window == 2)
    await asyncio.sleep(0.2)
    assert len(windows.made) == 2 and session.window is windows.made[1] and not windows.made[1].closed
    await phone.close()
    await receiver.stop("m1")


async def test_a_phone_that_stopped_everything_comes_back_late(need):
    """It ended its sound with a goodbye, stopped its picture, and needs seconds to begin again."""
    need(aiortc_available(), "aiortc is not installed")
    from aiortc.rtp import RtcpByePacket

    windows, outputs = Windows(), []

    def output() -> FakeOutput:
        outputs.append(FakeOutput())
        return outputs[-1]

    receiver = WebRTCMirrorReceiver(windows, output=output, connect_timeout=20)
    receiver.silent, receiver.gone = 2.0, 4.0
    screen = pictures(lambda _n: (320, 240))
    phone, *_ = await connect_phone(receiver, "m1", screen, need, offer_audio=True, audio=True)
    await until_state(
        receiver, lambda: receiver.state("m1").state == "live" and receiver.state("m1").audio == "playing"
    )
    assert await receiver.background("m1", True)
    session = receiver.sessions["m1"]
    senders = [s for s in phone.getSenders() if s.track is not None]
    tracks = [s.track for s in senders]
    for sender in senders:
        sender.replaceTrack(None)
    for stream in (session.audio, session.video):
        ssrc = next(iter(stream._RTCRtpReceiver__remote_streams))
        await stream._handle_rtcp_packet(RtcpByePacket(sources=[ssrc]))
    await asyncio.sleep(1)
    packets = session.stats.packets
    assert await receiver.background("m1", False)
    assert session.sync.video.captured(1) is None and session.sync.audio.captured(1) is None
    await asyncio.sleep(3)  # its control connection was down
    assert session.stats.packets == packets and receiver.state("m1").state == "live"
    began = time.monotonic()
    for sender, track in zip(senders, tracks, strict=True):
        sender.replaceTrack(track)
    await until_state(
        receiver, lambda: receiver.state("m1").window == 2 and receiver.state("m1").audio == "playing"
    )
    assert time.monotonic() - began < 3 and len(windows.made) == len(outputs) == 2
    await phone.close()
    await receiver.stop("m1")
