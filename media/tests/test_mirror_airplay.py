"""Screen mirroring over WebRTC (aiortc loopback on the LAN) and the supervised AirPlay receiver."""

from __future__ import annotations

import asyncio
import os
import stat
import sys

import pytest

from couchloom_media.airplay import NOTES, UxPlayConnection
from couchloom_media.mirror import NullSink, WebRTCMirrorReceiver, aiortc_available, filter_sdp, lan_address
from couchloom_media.private import read_private_json

# -- mirroring -------------------------------------------------------------------------------------


def test_lan_rules_and_sdp_filter():
    assert lan_address("192.168.1.20") and lan_address("fe80::1") and lan_address("abcd-1234.local")
    assert not lan_address("8.8.8.8") and not lan_address("127.0.0.1") and not lan_address("0.0.0.0")
    assert not lan_address("example.org")
    offer = "\r\n".join(
        [
            "v=0",
            "a=candidate:1 1 udp 2130706431 192.168.1.20 50000 typ host",
            "a=candidate:2 1 udp 1694498815 203.0.113.9 50001 typ srflx raddr 0.0.0.0 rport 0",
            "a=candidate:3 1 udp 16777215 10.0.0.9 3478 typ relay raddr 0.0.0.0 rport 0",
            "a=candidate:4 1 udp 2130706431 abcd.local 50002 typ host",
        ]
    )
    kept = filter_sdp(offer)
    assert "192.168.1.20" in kept and "abcd.local" in kept
    assert "203.0.113.9" not in kept and "typ relay" not in kept


async def test_refuses_honestly_without_aiortc(monkeypatch):
    import couchloom_media.mirror as mirror

    monkeypatch.setattr(mirror, "aiortc_available", lambda: False)
    result = await WebRTCMirrorReceiver().start("m1", lambda _m: asyncio.sleep(0))
    assert not result.ok and result.problem.code == "unsupported"


needs_aiortc = pytest.mark.skipif(not aiortc_available(), reason="aiortc is not installed")


@needs_aiortc
async def test_phone_screen_reaches_the_sink():
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack

    sink = NullSink()
    receiver = WebRTCMirrorReceiver(lambda: sink, connect_timeout=20)
    states = []
    receiver.subscribe(states.append)
    answers: asyncio.Queue[dict] = asyncio.Queue()

    async def send(message: dict) -> None:
        await answers.put(message)

    assert (await receiver.start("m1", send)).ok
    assert not (await receiver.start("m2", send)).ok  # one mirror at a time

    phone = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    phone.addTrack(VideoStreamTrack())
    await phone.setLocalDescription(await phone.createOffer())
    offer = phone.localDescription.sdp
    if not any(
        lan_address(line.split()[4]) for line in offer.splitlines() if line.startswith("a=candidate:")
    ):
        await phone.close()
        await receiver.stop("m1")
        pytest.skip("this machine has no private network address to mirror over")
    await receiver.signal("m1", {"sdp": {"type": "offer", "sdp": offer}})
    reply = await asyncio.wait_for(answers.get(), 10)
    assert reply["type"] == "mirror_signal" and reply["sdp"]["type"] == "answer"
    assert "a=recvonly" in reply["sdp"]["sdp"]
    await phone.setRemoteDescription(RTCSessionDescription(reply["sdp"]["sdp"], "answer"))
    async with asyncio.timeout(20):
        while sink.frames < 3:
            await asyncio.sleep(0.05)
    live = receiver.state("m1")
    assert live.state == "live" and (live.width, live.height) == (640, 480) and live.audio == "none"
    await receiver.signal("m1", {"candidate": {"candidate": "candidate:9 1 udp 1 8.8.8.8 9 typ host"}})
    await receiver.signal("m1", {"candidate": {"candidate": "garbage"}})
    await receiver.signal("m1", {"sdp": {"type": "offer", "sdp": offer}})  # a second offer is ignored
    assert answers.empty()
    await phone.close()
    await receiver.stop("m1")
    assert states[-1].state == "ended" and receiver.state("m1") is None


@needs_aiortc
async def test_mirror_that_never_connects_is_closed():
    receiver = WebRTCMirrorReceiver(connect_timeout=0.2)
    states = []
    receiver.subscribe(states.append)
    assert (await receiver.start("m1", lambda _m: asyncio.sleep(0))).ok
    await asyncio.sleep(0.5)
    assert receiver.state("m1") is None and states[-1].state == "failed"
    assert states[-1].problem.code == "timeout"
    assert (await receiver.start("m2", lambda _m: asyncio.sleep(0))).ok
    await receiver.signal("m2", {"sdp": {"type": "offer", "sdp": "v=0\r\nnonsense\r\n"}})
    assert receiver.state("m2") is None and states[-1].problem.code == "unsupported_media"
    await receiver.signal("unknown", {"sdp": None})
    await receiver.stop("unknown")


# -- AirPlay ---------------------------------------------------------------------------------------
class FakeAdvertisement:
    """Stands in for Avahi: names that are announced on the network."""

    def __init__(self) -> None:
        self.names: set[str] = set()

    async def announced(self, name: str) -> bool:
        return name in self.names


FAKE_UXPLAY = """\
import json, os, sys, time
with open(os.path.join(os.getcwd(), "argv.json"), "w") as f:
    json.dump(sys.argv[1:], f)
if os.environ.get("FAKE_UXPLAY_EXIT"):
    sys.exit(3)
time.sleep(30)
"""


@pytest.fixture
def uxplay(tmp_path):
    script = tmp_path / "bin" / "uxplay"
    script.parent.mkdir()
    script.write_text(f"#!{sys.executable}\n{FAKE_UXPLAY}")
    script.chmod(stat.S_IRWXU)
    return script


def connection(tmp_path, uxplay, *, decoders=("avdec_h264", "avdec_aac"), ad=None):
    async def found() -> set[str]:
        return set(decoders)

    return UxPlayConnection(
        tmp_path / "config",
        tmp_path / "state",
        room_name=lambda: "Living room",
        advertisement=ad or FakeAdvertisement(),
        decoders=found,
        which=lambda name: str(uxplay) if uxplay and name == "uxplay" else None,
        settle=0.3,
    )


async def test_airplay_is_off_until_turned_on(tmp_path, uxplay):
    conn = connection(tmp_path, uxplay)
    assert (await conn.status()).state == "off" and not conn.running
    form = conn.describe()
    assert {f["key"] for f in form["fields"]} >= {"enabled", "name", "pin", "allow", "block", "takeover"}
    assert not any(f["secret"] for f in form["fields"])
    assert any("7100–7102" in n for n in form["notes"]) and len(form["notes"]) == len(NOTES)


async def test_airplay_reachable_only_when_really_advertised(tmp_path, uxplay):
    ad = FakeAdvertisement()
    ad.names.add("Living room")  # someone else already uses the room name
    conn = connection(tmp_path, uxplay, ad=ad)
    started = await conn.configure(
        {"enabled": "on", "allow": "aa:bb:cc:dd:ee:ff", "block": ["11:22:33:44:55:66"], "takeover": True}
    )
    try:
        assert conn.running and conn.name == "Living room 2"
        assert started.state == "error" and "not visible" in started.detail
        argv = read_argv(tmp_path)
        assert argv[:6] == ["-n", "Living room 2", "-nh", "-p", "7100", "-fs"]
        assert "-pin" in argv and argv[argv.index("-reg") + 1].endswith("airplay/registered")
        assert argv[argv.index("-allow") + 1] == "AA:BB:CC:DD:EE:FF" and "-restrict" in argv
        assert argv[argv.index("-block") + 1] == "11:22:33:44:55:66" and "-nohold" in argv
        ad.names.add("Living room 2")
        status = await conn.status()
        assert status.state == "connected" and status.detail == "Visible as Living room 2"
        assert (tmp_path / "config" / "media" / "airplay.json").stat().st_mode & 0o777 == 0o600
        assert (tmp_path / "state" / "airplay").stat().st_mode & 0o777 == 0o700
    finally:
        off = await conn.disconnect()
    assert off.state == "off" and not conn.running
    assert read_private_json(tmp_path / "config" / "media" / "airplay.json")["enabled"] is False


async def test_airplay_refusals(tmp_path, uxplay, monkeypatch):
    missing = connection(tmp_path / "a", None)
    assert (await missing.configure({"enabled": True})).state == "unsupported"
    no_codecs = connection(tmp_path / "b", uxplay, decoders=("autovideosink",))
    refused = await no_codecs.configure({"enabled": True})
    assert refused.state == "unsupported" and "decoders" in refused.detail and not no_codecs.running
    conn = connection(tmp_path / "c", uxplay)
    assert (await conn.configure({"name": "x" * 60})).state == "error"
    assert (await conn.configure({"allow": "not-a-device"})).state == "error"
    monkeypatch.setenv("FAKE_UXPLAY_EXIT", "1")
    crashed = await conn.configure({"enabled": True, "pin": False, "name": "Den"})
    assert crashed.state == "error" and "exit 3" in crashed.detail
    argv = read_argv(tmp_path / "c")
    assert "-pin" not in argv and "-reg" not in argv and argv[1] == "Den"
    configured = connection(tmp_path / "d", uxplay)
    os.makedirs(tmp_path / "d" / "config" / "media", mode=0o700)
    await configured.configure({"enabled": False})
    data = read_private_json(configured.path)
    data["binary"] = str(tmp_path / "nowhere")
    from couchloom_media.private import write_private_json

    write_private_json(configured.path, {**data, "enabled": True})
    assert configured.binary() is None and (await configured.status()).state == "unsupported"


def read_argv(root):
    import json

    return json.loads((root / "state" / "airplay" / "argv.json").read_text())
