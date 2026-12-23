"""Mirroring rules that need no peer: reading an offer, session bookkeeping, the honest refusal."""

from __future__ import annotations

import asyncio
import sys

from couchloom_media import mirror
from couchloom_media.mirror import MirrorState, Session, WebRTCMirrorReceiver, aiortc_available


def session(state: MirrorState) -> Session:
    return Session(pc=None, window=None, send=None, state=state, wants_sound=False)


def test_an_offers_candidates_are_taken_out_and_treated_like_trickled_ones():
    offer = "\r\n".join(
        [
            "v=0",
            "m=audio 9 UDP/TLS/RTP/SAVPF 111",
            "a=candidate:1 1 udp 2130706431 192.168.1.20 50000 typ host",
            "a=mid:sound",
            "m=video 9 UDP/TLS/RTP/SAVPF 96",
            "a=mid:1",
            "a=candidate:5 1 udp 2130706431 8.8.8.8 50003 typ host",
            "a=end-of-candidates",
        ]
    )
    kept, found = mirror.split_candidates(offer)
    assert kept == (
        "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=mid:sound\r\n"
        "m=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:1\r\n"
    )
    assert [c and (c["candidate"].split()[4], c["sdpMid"], c["sdpMLineIndex"]) for c in found] == [
        ("192.168.1.20", "sound", 0),
        ("8.8.8.8", "1", 1),
        None,
    ]
    assert mirror.split_candidates("v=0")[1] == []  # the phone will trickle, and say when it is done


def test_sound_needs_an_audio_section_that_is_on_and_has_opus():
    audio = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=rtpmap:111 opus/48000/2\r\n"
    assert mirror.offers_opus(audio)
    assert not mirror.offers_opus(audio.replace("m=audio 9", "m=audio 0"))
    assert not mirror.offers_opus(audio.replace("opus/48000/2", "PCMU/8000"))
    assert not mirror.offers_opus("v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 111\r\na=rtpmap:111 opus/48000/2\r\n")


def test_aiortc_missing_is_detected(monkeypatch):
    monkeypatch.setitem(sys.modules, "aiortc", None)  # makes ``import aiortc`` raise ImportError
    assert not aiortc_available()


async def test_refuses_honestly_without_aiortc(monkeypatch):
    monkeypatch.setattr(mirror, "aiortc_available", lambda: False)
    receiver = WebRTCMirrorReceiver(object)
    result = await receiver.start("m1", lambda _m: asyncio.sleep(0))
    assert receiver.capabilities() is None
    assert not result.ok and result.problem.code == "unsupported"
    assert result.problem.message == "Screen mirroring is not installed on this TV"
    assert receiver.sessions == {}


async def test_unknown_sessions_are_ignored():
    receiver = WebRTCMirrorReceiver()
    states = []
    unsubscribe = receiver.subscribe(states.append)
    receiver._set("nobody", state="live")
    await receiver.signal("nobody", {"sdp": None})
    await receiver.stop("nobody")
    assert receiver.state("nobody") is None and states == []
    unsubscribe()
    unsubscribe()  # twice is harmless
    assert receiver.listeners == []


async def test_state_changes_are_announced_once():
    receiver = WebRTCMirrorReceiver()
    states = []
    receiver.subscribe(states.append)
    receiver.sessions["m1"] = session(MirrorState("m1", "connecting"))
    await receiver.signal("m1", "not a message")
    receiver._set("m1", state="live", width=1170, height=2532)
    receiver._set("m1", state="live", width=1170, height=2532)
    assert states == [MirrorState("m1", "live", 1170, 2532)]


async def test_a_session_that_is_gone_has_no_stats():
    receiver = WebRTCMirrorReceiver()
    assert await receiver.stats("gone") is None
    receiver._log_stats("gone", None)  # it ended while it was measured: nothing to log


async def test_deadline_leaves_a_live_session_alone():
    receiver = WebRTCMirrorReceiver(connect_timeout=0)
    receiver.sessions["m1"] = session(MirrorState("m1", "live", 1170, 2532))
    await receiver._deadline("m1")
    assert receiver.state("m1").state == "live"
    await receiver._deadline("gone")  # ended meanwhile


# -- what the journal says about a session ---------------------------------------------------------

ANDROID_LIKE_OFFER = "\r\n".join(
    [
        "v=0",
        "o=- 1 2 IN IP4 127.0.0.1",
        "s=-",
        "t=0 0",
        "m=video 9 UDP/TLS/RTP/SAVPF 96 97 98 99 35 36",
        "a=rtpmap:96 VP8/90000",
        "a=rtpmap:97 rtx/90000",
        "a=rtpmap:98 VP9/90000",
        "a=rtpmap:99 H264/90000",
        "a=rtpmap:35 red/90000",
        "a=rtpmap:36 ulpfec/90000",
        "a=rtpmap:100 vp8/90000",
        "a=candidate:1 1 udp 2122260223 192.168.1.40 50000 typ host generation 0",
        "a=candidate:2 1 udp 2122262783 fd12::40 50001 typ host generation 0",
        "a=candidate:3 1 udp 2122260223 0b1e2c3d-aaaa.local 50002 typ host",
        "a=candidate:4 1 udp 1686052607 203.0.113.9 50000 typ srflx raddr 192.168.1.40 rport 50000",
        "m=audio 9 UDP/TLS/RTP/SAVPF 111",
        "a=rtpmap:111 opus/48000/2",
        "",
    ]
)


def test_sdp_summary_lists_video_codecs_and_candidate_kinds_without_addresses():
    summary = mirror.sdp_summary(ANDROID_LIKE_OFFER)
    assert summary["video"] == ["VP8", "VP9", "H264"]  # retransmission and FEC are not codecs
    assert summary["candidates"] == {"host IPv4": 1, "host IPv6": 1, "host mDNS": 1, "srflx IPv4": 1}
    text = mirror.describe(summary)
    assert (
        text == "video codecs VP8, VP9, H264; candidates 1 host IPv4, 1 host IPv6, 1 host mDNS, 1 srflx IPv4"
    )
    for secret in ("192.168", "fd12", "0b1e2c3d", "203.0"):
        assert secret not in text
    assert mirror.describe(mirror.sdp_summary("v=0\r\n")) == "video codecs none; candidates none"
    assert mirror.candidate_family("not-an-address") == "other"


def test_a_session_without_a_picture_is_explained_by_how_far_it_got():
    assert mirror.ending_problem({}) is mirror.NO_OFFER
    assert mirror.ending_problem({"answered": True}) is mirror.NO_ROUTE
    assert mirror.ending_problem({"answered": True, "ice": True}) is mirror.NOT_SECURED
    assert mirror.ending_problem({"answered": True, "ice": True, "dtls": True}) is mirror.NO_PICTURE
    assert {p.code for p in (mirror.NO_OFFER, mirror.NO_ROUTE, mirror.NOT_SECURED, mirror.NO_PICTURE)} == {
        "timeout"
    }
    assert mirror.BAD_OFFER.code == "unsupported_media"
