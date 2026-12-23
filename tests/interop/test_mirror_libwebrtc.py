"""Screen mirroring with a real libwebrtc sender against the real receiver.

Chromium (Playwright) is the sender and behaves like the Android app's ``WebRtcMirrorTransport``:
it pairs as an Android device, starts with ``POST /api/v1/mirror``, signals over the native events
socket only, adds the screen track before the offer, sends the offer, trickles its host
candidates (no mDNS names, as the Android library does not hide them) and ends with
``candidate: null``. The picture is a canvas stream; it starts landscape and turns portrait
mid-stream, as a phone does when it is rotated.

The receiver's real mirror sink (``MpvY4MSink``) feeds a stand-in ``mpv`` first on its PATH that
records each Y4M stream it is given: the size in its header and how many whole frames arrived.
"""

import asyncio
import contextlib
import json
import uuid
from pathlib import Path
from typing import Any

import pytest

PAGE = """<!doctype html><meta charset=utf-8><body><script>
let pc, canvas, tick = 0;
function paint() {
  const g = canvas.getContext('2d');
  g.fillStyle = `hsl(${(tick * 9) % 360}, 70%, 45%)`;
  g.fillRect(0, 0, canvas.width, canvas.height);
  g.fillStyle = '#fff';
  g.fillRect((tick * 7) % (canvas.width - 60), (tick * 5) % (canvas.height - 60), 60, 60);
  tick++;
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

# The receiver's mpv: Y4M streams are recorded; anything else is the harness's usual stand-in.
Y4M_MPV = """
import json, os, sys
if "--demuxer-lavf-format=yuv4mpegpipe" not in sys.argv:
    exec(compile(ORIGINAL, "mpv", "exec"), {"__name__": "__main__"})
    raise SystemExit
import time
name = "%d-%d.json" % (os.getpid(), time.time_ns())
out = os.path.join(os.environ["COUCHLOOM_Y4M_OUT"], name)
stdin = sys.stdin.buffer
header = stdin.readline().decode().strip()
fields = {f[0]: f[1:] for f in header.split()[1:]}
width, height = int(fields["W"]), int(fields["H"])
size = width * height * 3 // 2
record = {"argv": sys.argv[1:], "header": header, "width": width, "height": height, "frames": 0}
def save():
    with open(out + ".tmp", "w") as f:
        json.dump(record, f)
    os.replace(out + ".tmp", out)
save()
while stdin.readline() == b"FRAME\\n":
    if len(stdin.read(size)) < size:
        break
    record["frames"] += 1
    if record["frames"] == 1 or record["frames"] % 10 == 0:
        save()
save()
"""


@pytest.fixture(autouse=True)
def y4m_out(tmp_path, monkeypatch):
    import harness.world as world_module

    original = world_module.fake_mpv_source()
    monkeypatch.setattr(world_module, "fake_mpv_source", lambda: f"ORIGINAL = {original!r}\n{Y4M_MPV}")
    out = tmp_path / "y4m"
    out.mkdir()
    monkeypatch.setenv("COUCHLOOM_Y4M_OUT", str(out))
    return out


def streams(folder: Path) -> list[dict[str, Any]]:
    found = []
    for path in sorted(folder.glob("*.json"), key=lambda p: int(p.stem.split("-")[1])):
        with contextlib.suppress(ValueError, OSError):
            found.append(json.loads(path.read_text()))
    return found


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
async def test_landscape_phone_screen_reaches_the_tv_and_follows_rotation(world, browser, y4m_out, codec):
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
            await until(
                lambda: any(s["frames"] >= 15 and s["width"] > s["height"] for s in streams(y4m_out)), 20
            )
        except TimeoutError:
            raise AssertionError(
                f"no landscape picture; notes={phone.notes} errors={phone.errors} streams={streams(y4m_out)}"
                f"\n--- castd log ---\n{world.log()[-6000:]}"
            ) from None
        live = await until(
            lambda: next((b for b in phone.mirror_blocks if b and b.get("state") == "live"), None), 5
        )
        assert live["width"] > live["height"]
        assert next(s for s in phone.sent if "sdp" in s)["sdp"]["type"] == "offer"
        assert {"candidate": None} in phone.sent
        assert len([m for m in phone.received if "sdp" in m]) == 1
        # The phone turns portrait mid-stream: a new stream at the portrait size, never stretched.
        await phone.page.evaluate("() => turn(720, 1280)")
        try:
            await until(
                lambda: any(s["frames"] >= 15 and s["height"] > s["width"] for s in streams(y4m_out)), 20
            )
        except TimeoutError:
            raise AssertionError(f"no portrait picture: {streams(y4m_out)}") from None
        portrait = next(s for s in streams(y4m_out) if s["height"] > s["width"])
        assert abs(portrait["width"] / portrait["height"] - 720 / 1280) < 0.02
        assert "--keepaspect=yes" in portrait["argv"]
        # And back to landscape, as when the phone is turned again.
        count = len(streams(y4m_out))
        await phone.page.evaluate("() => turn(1280, 720)")
        await until(
            lambda: any(s["frames"] >= 5 and s["width"] > s["height"] for s in streams(y4m_out)[count:]), 20
        )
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
        assert "first frame after" in log and "picture now" in log
        await phone.client.delete(f"/mirror/{phone.mirror_id}")
        await until(lambda: phone.mirror_blocks and phone.mirror_blocks[-1] is None, 10)
        assert not phone.errors
    finally:
        await phone.close()


async def test_portrait_phone_screen_keeps_its_shape(world, browser, y4m_out):
    phone = await start_phone(world, browser)
    try:
        started = await phone.client.post("/mirror", {"command_id": str(uuid.uuid4())})
        phone.mirror_id = started["mirror_id"]
        assert await phone.page.evaluate("o => startMirror(o)", {"width": 720, "height": 1280}) == "ok"
        await until(lambda: any(s["frames"] >= 10 for s in streams(y4m_out)), 20)
        first = streams(y4m_out)[0]
        assert first["height"] > first["width"]
        assert abs(first["width"] / first["height"] - 720 / 1280) < 0.02
    finally:
        await phone.close()
