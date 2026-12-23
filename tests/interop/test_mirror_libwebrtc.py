"""Screen mirroring with a real libwebrtc sender against the real receiver.

Chromium (Playwright) is the sender and behaves like the Android app's ``WebRtcMirrorTransport``:
it pairs as an Android device, starts with ``POST /api/v1/mirror``, signals over the native events
socket only, adds the screen track before the offer, sends the offer, trickles its host
candidates (no mDNS names, as the Android library does not hide them) and ends with
``candidate: null``. The picture is a canvas stream; it starts landscape and turns portrait
mid-stream, as a phone does when it is rotated.

The receiver's real window (``MpvWindow``) feeds a stand-in ``mpv`` first on its PATH that records
the pictures it is given (``tests/e2e/harness/screen.py``).
"""

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from harness import screen

PAGE = """<!doctype html><meta charset=utf-8><body><script>
let pc, canvas, tick = 0, paused = false, calls = 0;
function paint() {
  // A still phone screen: the same picture once a second, as the app repeats it.
  if (paused) { if (++calls % 30 === 0) redraw(); return; }
  tick++; redraw();
}
function redraw() {
  const g = canvas.getContext('2d');
  g.fillStyle = `hsl(${(tick * 9) % 360}, 70%, 45%)`;
  g.fillRect(0, 0, canvas.width, canvas.height);
  g.fillStyle = '#fff';
  g.fillRect((tick * 7) % (canvas.width - 60), (tick * 5) % (canvas.height - 60), 60, 60);
}
window.startMirror = async ({width, height, codec}) => {
  canvas = document.createElement('canvas');
  canvas.width = width; canvas.height = height;
  document.body.append(canvas);
  paint(); setInterval(paint, 33);
  const stream = canvas.captureStream(30);
  pc = new RTCPeerConnection({iceServers: []});
  pc.onicecandidate = (e) => {
    if (e.candidate && /\\btyp host\\b/.test(e.candidate.candidate)) {
      send({candidate: {candidate: e.candidate.candidate, sdpMid: e.candidate.sdpMid,
                        sdpMLineIndex: e.candidate.sdpMLineIndex}});
    }
  };
  pc.onicegatheringstatechange = () => {
    if (pc.iceGatheringState === 'complete') send({candidate: null});
  };
  pc.onconnectionstatechange = () => note('connection ' + pc.connectionState);
  pc.oniceconnectionstatechange = () => note('ice ' + pc.iceConnectionState);
  const sender = pc.addTrack(stream.getVideoTracks()[0], stream);
  const transceiver = pc.getTransceivers().find((t) => t.sender === sender);
  const codecs = RTCRtpReceiver.getCapabilities('video').codecs;
  if (codec) {
    const wanted = codecs.filter((c) => c.mimeType.toLowerCase() === 'video/' + codec);
    if (!wanted.length) return 'no ' + codec;
    transceiver.setCodecPreferences([...wanted, ...codecs.filter((c) => !wanted.includes(c))]);
  }
  const offer = await pc.createOffer();
  // As the Android transport does: the offer goes out, then the local description is set.
  send({sdp: {type: 'offer', sdp: offer.sdp}});
  await pc.setLocalDescription(offer);
  return 'ok';
};
window.onSignal = async (m) => {
  try {
    if (m.sdp && m.sdp.type === 'answer' && !pc.remoteDescription) {
      await pc.setRemoteDescription(m.sdp);
      note('answer applied');
    } else if (m.candidate) {
      await pc.addIceCandidate(m.candidate);
    }
  } catch (e) { note('signal failed: ' + e); }
};
window.turn = (width, height) => { canvas.width = width; canvas.height = height; paint(); };
window.pause = (still) => { paused = still; };
window.sentSize = async () => {
  const stats = await pc.getStats();
  for (const s of stats.values()) {
    if (s.type === 'outbound-rtp' && s.kind === 'video') {
      return {width: s.frameWidth, height: s.frameHeight, frames: s.framesEncoded, codec: s.codecId,
              encoder: s.encoderImplementation};
    }
  }
  return null;
};
</script>"""


@pytest.fixture(autouse=True)
def tv_screen(tmp_path, monkeypatch):
    return screen.install(monkeypatch, tmp_path)


def wide(folder: Path, frames: int) -> bool:
    return any(p["frames"] >= frames and p["width"] > p["height"] for p in screen.pictures(folder))


class Phone:
    """The native client's events socket wired to the page's peer connection."""

    def __init__(self, client, page) -> None:
        self.client = client
        self.page = page
        self.ws = None
        self.mirror_id: str | None = None
        self.notes: list[str] = []
        self.sent: list[dict[str, Any]] = []
        self.received: list[dict[str, Any]] = []
        self.mirror_blocks: list[Any] = []
        self.errors: list[dict[str, Any]] = []
        self.reader: asyncio.Task | None = None

    async def open(self) -> None:
        self.ws = await self.client.session.ws_connect(
            self.client.base + "/api/v1/events", headers=self.client.headers("GET"), ssl=self.client.context
        )
        self.reader = asyncio.create_task(self._read())
        await self.page.expose_function("send", self._send)
        await self.page.expose_function("note", self._note)

    def _note(self, text: str) -> None:
        self.notes.append(text)

    async def _send(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)
        await self.ws.send_json({"type": "mirror_signal", "mirror_id": self.mirror_id, **payload})

    async def _read(self) -> None:
        async for message in self.ws:
            data = json.loads(message.data)
            if data.get("type") == "mirror_signal":
                self.received.append(data)
                await self.page.evaluate("m => onSignal(m)", data)
            elif data.get("type") == "event" and data.get("event") == "mirror":
                self.mirror_blocks.append(data.get("data"))
            elif data.get("type") == "error":
                self.errors.append(data)

    async def close(self) -> None:
        if self.reader:
            self.reader.cancel()
        if self.ws:
            await self.ws.close()


@pytest.fixture
async def browser():
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        chromium = await p.chromium.launch(
            # The Android library gathers plain host addresses; Chromium hides them behind mDNS names
            # unless told not to.
            args=["--disable-features=WebRtcHideLocalIpsWithMdns"]
        )
        yield chromium
        await chromium.close()


async def until(check, within: float, step: float = 0.1):
    async with asyncio.timeout(within):
        while True:
            if value := check():
                return value
            await asyncio.sleep(step)


async def start_phone(world, browser) -> Phone:
    client = world.android()
    paired = await client.pair(world.ui)
    assert paired["done"].get("token")
    page = await browser.new_page()
    await page.set_content(PAGE)
    phone = Phone(client, page)
    await phone.open()
    return phone


@pytest.mark.parametrize("codec", ["vp8", "h264"])
async def test_landscape_phone_screen_reaches_the_tv_and_follows_rotation(world, browser, tv_screen, codec):
    phone = await start_phone(world, browser)
    try:
        started = await phone.client.post("/mirror", {"command_id": str(uuid.uuid4())})
        phone.mirror_id = started["mirror_id"]
        result = await phone.page.evaluate(
            "o => startMirror(o)", {"width": 1280, "height": 720, "codec": codec}
        )
        if result != "ok":
            pytest.skip(f"this Chromium cannot send {codec}")
        # Landscape first: whole frames reach the screen at the phone's landscape size.
        try:
            await until(lambda: wide(tv_screen, 15), 20)
        except TimeoutError:
            raise AssertionError(
                f"no landscape picture; notes={phone.notes} errors={phone.errors}"
                f" shown={screen.pictures(tv_screen)}"
                f"\n--- castd log ---\n{world.log()[-6000:]}"
            ) from None
        live = await until(
            lambda: next((b for b in phone.mirror_blocks if b and b.get("state") == "live"), None), 5
        )
        assert live["width"] > live["height"]
        # Not only whole pictures: thirty a second are sent, and that is what is shown.
        before = sum(p["frames"] for p in screen.pictures(tv_screen))
        await asyncio.sleep(3)
        assert sum(p["frames"] for p in screen.pictures(tv_screen)) - before > 60
        assert next(s for s in phone.sent if "sdp" in s)["sdp"]["type"] == "offer"
        assert {"candidate": None} in phone.sent
        assert len([m for m in phone.received if "sdp" in m]) == 1
        # The phone turns portrait mid-stream: the same window, the portrait size, never stretched.
        await phone.page.evaluate("() => turn(720, 1280)")
        try:
            await until(lambda: screen.pictures(tv_screen)[-1]["height"] > 720, 20)
        except TimeoutError:
            raise AssertionError(f"no portrait picture: {screen.pictures(tv_screen)}") from None
        portrait = screen.pictures(tv_screen)[-1]
        assert abs(portrait["width"] / portrait["height"] - 720 / 1280) < 0.02
        # And back to landscape, as when the phone is turned again.
        await phone.page.evaluate("() => turn(1280, 720)")
        await until(lambda: screen.pictures(tv_screen)[-1]["width"] > 720, 20)
        shown = screen.windows(tv_screen)
        assert len(shown) == 1 and "--keepaspect=yes" in shown[0]["argv"]
        log = world.log()
        assert "connection connected" in phone.notes
        # The journal says enough to diagnose the next failure (the harness checks it has no address).
        for line in (
            "offer with video codecs",
            "answer with video codecs",
            "ICE completed",
            "DTLS connected",
        ):
            assert line in log, line
        assert "first picture after" in log and "picture now" in log
        await phone.client.delete(f"/mirror/{phone.mirror_id}")
        await until(lambda: phone.mirror_blocks and phone.mirror_blocks[-1] is None, 10)
        assert not phone.errors
    finally:
        await phone.close()


async def test_portrait_phone_screen_keeps_its_shape(world, browser, tv_screen):
    phone = await start_phone(world, browser)
    try:
        started = await phone.client.post("/mirror", {"command_id": str(uuid.uuid4())})
        phone.mirror_id = started["mirror_id"]
        assert await phone.page.evaluate("o => startMirror(o)", {"width": 720, "height": 1280}) == "ok"
        await until(lambda: any(p["frames"] >= 10 for p in screen.pictures(tv_screen)), 20)
        first = screen.pictures(tv_screen)[0]
        assert first["height"] > first["width"]
        assert abs(first["width"] / first["height"] - 720 / 1280) < 0.02
    finally:
        await phone.close()


async def test_motion_after_a_still_screen_is_smooth_at_once(world, browser, tv_screen):
    """A sender without a bitrate floor, as the app's first releases are. aiortc's own estimate would
    have fallen to what a still screen needs, and the first moving seconds would be single pictures."""
    phone = await start_phone(world, browser)
    try:
        started = await phone.client.post("/mirror", {"command_id": str(uuid.uuid4())})
        phone.mirror_id = started["mirror_id"]
        assert await phone.page.evaluate("o => startMirror(o)", {"width": 1280, "height": 720}) == "ok"
        await until(lambda: wide(tv_screen, 5), 20)
        await phone.page.evaluate("() => pause(true)")
        await asyncio.sleep(8)
        still = await phone.client.get(f"/mirror/{phone.mirror_id}/stats")
        assert still["video"]["longest_stall"] < 1  # nothing moved, nothing was waited for
        before = sum(p["frames"] for p in screen.pictures(tv_screen))
        await phone.page.evaluate("() => pause(false)")
        await asyncio.sleep(3)
        moved = sum(p["frames"] for p in screen.pictures(tv_screen)) - before
        assert moved > 45, moved
    finally:
        await phone.close()
