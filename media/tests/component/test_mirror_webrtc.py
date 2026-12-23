"""Screen mirroring over WebRTC: a phone peer (aiortc) and the receiver in one process, on the LAN
address of this machine; and the Y4M sink against a fake ``mpv`` that records what it is fed."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

from couchloom_media.mirror import (
    NO_OFFER,
    MpvY4MSink,
    NullSink,
    WebRTCMirrorReceiver,
    aiortc_available,
    lan_address,
)


async def connect_phone(receiver: WebRTCMirrorReceiver, mirror_id: str, track, need, *, audio=False):
    """Offer ``track`` (and an audio track) from a phone peer; returns (phone, receiver's answer)."""
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.mediastreams import AudioStreamTrack

    answers: asyncio.Queue[dict] = asyncio.Queue()

    async def send(message: dict) -> None:
        await answers.put(message)

    assert (await receiver.start(mirror_id, send)).ok
    phone = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    phone.addTrack(track)
    if audio:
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


async def test_phone_screen_reaches_the_sink(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    caplog.set_level(logging.INFO)
    from aiortc import VideoStreamTrack

    sink = NullSink()
    receiver = WebRTCMirrorReceiver(lambda: sink, connect_timeout=20)
    states = []
    receiver.subscribe(states.append)
    phone, reply, answers, offer = await connect_phone(receiver, "m1", VideoStreamTrack(), need, audio=True)
    assert reply["type"] == "mirror_signal" and reply["mirror_id"] == "m1"
    assert reply["sdp"]["type"] == "answer" and "a=recvonly" in reply["sdp"]["sdp"]
    assert not (await receiver.start("m2", answers.put)).ok  # one mirror at a time
    await until_state(receiver, lambda: receiver.state("m1").state == "live")
    live = receiver.state("m1")
    assert (live.width, live.height) == (640, 480) and sink.sizes == [(640, 480)]
    assert live.audio == "unsupported"  # the phone's sound is reported, not silently dropped
    # Trickled candidates: public, malformed, empty and oversized ones are ignored; LAN ones are added.
    for text in [
        "candidate:9 1 udp 1 8.8.8.8 9 typ host",
        "garbage",
        "a=candidate:",
        "candidate:" + "1" * 1100,
        "candidate:7 1 udp 2130706431 192.168.1.77 50000 typ host",
    ]:
        await receiver.signal("m1", {"candidate": {"candidate": text, "sdpMid": "0", "sdpMLineIndex": 0}})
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
        "Mirror m1: first frame after",
        "Mirror m1: a phone candidate was refused (ValueError)",
        "Mirror m1: phone sent 1 usable candidate(s), 1 not on the home network",
        "Mirror m1 ended after",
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

    receiver = WebRTCMirrorReceiver(connect_timeout=20)
    states = []
    receiver.subscribe(states.append)
    phone, _reply, _answers, _offer = await connect_phone(receiver, "m1", Silent(), need)
    pc = receiver.sessions["m1"]["pc"]
    connected = asyncio.Event()
    pc.on("connectionstatechange", lambda: connected.set() if pc.connectionState == "connected" else None)
    if pc.connectionState != "connected":
        await asyncio.wait_for(connected.wait(), 20)
    await phone.close()
    await until_state(receiver, lambda: receiver.state("m1") is None)
    assert states[-1].state == "failed" and states[-1].problem.message == "The phone's screen never arrived"


async def test_mirror_that_never_connects_is_closed(need):
    need(aiortc_available(), "aiortc is not installed")
    receiver = WebRTCMirrorReceiver(connect_timeout=0.2)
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


# -- the Y4M sink ----------------------------------------------------------------------------------

FAKE_Y4M_MPV = """\
import json, os, sys
data = sys.stdin.buffer.read()
header, _, rest = data.partition(b"\\n")
record = {"argv": sys.argv[1:], "header": header.decode(), "bytes": len(rest)}
record["frames"] = rest.count(b"FRAME\\n")
with open(os.path.join(os.environ["Y4M_OUT"], f"{os.getpid()}.json"), "w") as f:
    json.dump(record, f)
"""


def frame(width: int, height: int):
    import av

    return av.VideoFrame(width=width, height=height, format="rgb24")


def records(folder) -> list[dict]:
    found = [json.loads(p.read_text()) for p in sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime_ns)]
    return found


async def test_y4m_sink_restarts_on_rotation_and_closes(tmp_path, stub_binary, monkeypatch, need):
    need(aiortc_available(), "aiortc (PyAV) is not installed")
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("Y4M_OUT", str(out))
    sink = MpvY4MSink(str(stub_binary("mpv", FAKE_Y4M_MPV)), extra_args=("--vo=null",))
    await sink.video(frame(64, 48))
    await sink.video(frame(64, 48))
    first = sink.proc
    await sink.video(frame(48, 64))  # rotated: a new window with the new size, never a stretched picture
    assert sink.proc is not first and first.returncode == 0 and sink.size == (48, 64)
    await sink.close()
    assert sink.proc is None
    await sink.close()  # twice is harmless
    landscape, portrait = records(out)
    assert landscape["header"] == "YUV4MPEG2 W64 H48 F30:1 Ip A1:1 C420jpeg"
    assert landscape["frames"] == 2 and landscape["bytes"] == 2 * (6 + 64 * 48 * 3 // 2)
    assert portrait["header"].startswith("YUV4MPEG2 W48 H64 ") and portrait["frames"] == 1
    assert portrait["bytes"] == 6 + 48 * 64 * 3 // 2
    assert landscape["argv"][-2:] == ["--vo=null", "-"] and "--no-config" in landscape["argv"]


async def test_y4m_sink_survives_a_dead_or_stuck_window(tmp_path, stub_binary, need):
    need(aiortc_available(), "aiortc (PyAV) is not installed")
    sink = MpvY4MSink(str(stub_binary("gone", "import sys\nsys.exit(4)\n")))
    await sink.video(frame(1280, 720))  # bigger than a pipe buffer: the write fails, quietly
    gone = sink.proc
    assert await gone.wait() == 4
    await sink.video(frame(1280, 720))
    assert sink.proc is not gone  # the window is started again for the next picture
    await sink.proc.wait()
    stuck = MpvY4MSink(str(stub_binary("stuck", "import time\ntime.sleep(60)\n")))
    stuck.close_timeout = 0.2
    await stuck.video(frame(16, 16))
    child = stuck.proc
    await stuck.close()
    assert child.returncode == -9 and stuck.proc is None


async def test_a_phone_that_cannot_be_reached_is_told_why(need, caplog):
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import RTCConfiguration, RTCPeerConnection, VideoStreamTrack

    caplog.set_level(logging.INFO)
    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    receiver = WebRTCMirrorReceiver(connect_timeout=3)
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


async def test_a_turned_phone_changes_the_picture_size(need, caplog):
    """Rotation mid-stream: the frames change size, the state and the journal follow."""
    need(aiortc_available(), "aiortc is not installed")
    from aiortc import VideoStreamTrack

    class Turning(VideoStreamTrack):
        def __init__(self) -> None:
            super().__init__()
            self.count = 0

        async def recv(self):
            pts, time_base = await self.next_timestamp()
            self.count += 1
            portrait = self.count > 15
            picture = frame(360, 640) if portrait else frame(640, 360)
            picture.pts, picture.time_base = pts, time_base
            return picture

    caplog.set_level(logging.INFO)
    sink = NullSink()
    receiver = WebRTCMirrorReceiver(lambda: sink, connect_timeout=20)
    phone, _reply, _answers, _offer = await connect_phone(receiver, "m1", Turning(), need)
    await until_state(receiver, lambda: receiver.state("m1").height == 640)
    assert sink.sizes == [(640, 360), (360, 640)]
    assert "Mirror m1: first frame after" in caplog.text and "640x360" in caplog.text
    assert "Mirror m1: picture now 360x640" in caplog.text
    await phone.close()
    await until_state(receiver, lambda: receiver.state("m1") is None)
