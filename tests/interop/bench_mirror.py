"""Measures screen mirroring end to end in one machine: a real libwebrtc sender (Playwright's
Chromium) against the real ``WebRTCMirrorReceiver``. Not a test and not run in CI.

    python tests/interop/bench_mirror.py --seconds 20 --size 1280x720 --window mpv --audio
    python tests/interop/bench_mirror.py --window none --loss 2 --kbps 5000 --burst 40
    python tests/interop/bench_mirror.py --mode still --still 8 --seconds 20
    python tests/interop/bench_mirror.py --window mpv --resize 6:720x1280,12:1280x720 --stall 8:5

Needs Playwright and its Chromium. ``--window mpv`` opens a real mpv: run it only in a private or
nested session (``kwin_wayland --virtual``), and ``--audio`` only with a private sound server that has
a null output, never in the session somebody is using. Impairments apply to what the receiver gets.

``--audio`` flashes the picture and beeps at the same moment every two seconds. The flash is timed
when the window took the picture, the beep in what ``parec`` records from the output's monitor, so
the offset does not rely on the receiver's own estimate.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import random
import resource
import shutil
import signal
import sys
import time
from array import array
from itertools import pairwise
from pathlib import Path

from aioice import ice
from couchloom_media.mirror import WebRTCMirrorReceiver
from couchloom_media.mirror_audio import RATE, PulseOutput, load_pulse
from couchloom_media.mirror_video import MpvWindow, pgmyuv

PAGE = r"""<!doctype html><meta charset=utf-8><body><script>
let pc, canvas, tile, tick = 0, began, scene, o, audio, gain, beat = -1;
const tint = () => `hsl(${Math.random() * 360}, 70%, ${20 + Math.random() * 35}%)`;
function screenful() { tile = document.createElement('canvas'); tile.width = tile.height = 512;
  const g = tile.getContext('2d');
  for (let i = 0; i < 2600; i++) { g.fillStyle = tint();
    g.fillRect(Math.random() * 512, Math.random() * 512, 4 + Math.random() * 30, 3 + Math.random() * 12);
  } }
function paint() { const g = canvas.getContext('2d'), at = (performance.now() - began) / 1000; tick++;
  // As a phone does: a still screen is the same picture about once a second.
  if (o.mode === 'still' && at < o.still && tick % o.fps !== 1) return;
  if (o.mode === 'scenes' && Math.floor(at / 4) !== scene) { scene = Math.floor(at / 4); screenful(); }
  if (o.mode === 'video') {
    const t = tile.getContext('2d');
    for (let i = 0; i < 60; i++) { t.fillStyle = tint();
      t.fillRect(Math.random() * 512, Math.random() * 512, 4 + Math.random() * 60, 3 + Math.random() * 40);
  } }
  const off = o.mode === 'scenes' || (o.mode === 'still' && at < o.still) ? 0 : (tick * 9) % 512;
  for (let y = -off; y < canvas.height; y += 512)
    for (let x = 0; x < canvas.width; x += 512) g.drawImage(tile, x, y);
  g.fillStyle = tick % 2 ? '#777' : '#888'; g.fillRect(0, 0, 8, 8);
  if (audio) { const now = Math.floor(at / 2);
    if (now !== beat) { beat = now; const t = audio.currentTime;
      gain.gain.setValueAtTime(0.8, t); gain.gain.setValueAtTime(0, t + 0.1); window.flash = tick + 3; }
    if (tick < window.flash) { g.fillStyle = '#fff'; g.fillRect(0, 0, canvas.width, canvas.height); } } }
window.begin = async (options) => { o = options; began = performance.now(); screenful();
  canvas = document.createElement('canvas'); canvas.width = o.width; canvas.height = o.height;
  document.body.append(canvas);
  pc = new RTCPeerConnection({iceServers: []});
  const track = canvas.captureStream(o.fps).getVideoTracks()[0];
  track.contentHint = 'detail';  // a screen source, as the Android app's is
  const video = pc.addTransceiver(track, {direction: 'sendonly'});
  const codecs = RTCRtpReceiver.getCapabilities('video').codecs;
  const first = codecs.filter((c) => c.mimeType.toLowerCase() === 'video/' + o.codec);
  if (!first.length) throw new Error('this Chromium has no ' + o.codec);
  video.setCodecPreferences([...first, ...codecs.filter((c) => !first.includes(c))]);
  if (o.audio) { audio = new AudioContext({sampleRate: 48000});
    const out = audio.createMediaStreamDestination(), tone = audio.createOscillator();
    tone.frequency.value = 1000; gain = audio.createGain(); gain.gain.value = 0;
    tone.connect(gain); gain.connect(out); tone.start();
    pc.addTransceiver(out.stream.getAudioTracks()[0], {direction: 'sendonly'}); }
  paint(); setInterval(paint, 1000 / o.fps);
  await pc.setLocalDescription(await pc.createOffer());
  await new Promise((done) => { const check = () => pc.iceGatheringState === 'complete' && done();
    pc.onicegatheringstatechange = check; check(); });
  return pc.localDescription.sdp; };
window.answered = (sdp) => pc.setRemoteDescription({type: 'answer', sdp});
window.turn = ([w, h]) => { canvas.width = w; canvas.height = h; paint(); };
window.sending = async () => { for (const s of (await pc.getStats()).values())
  if (s.type === 'outbound-rtp' && s.kind === 'video')
    return {sent: s.framesSent, keyframes: s.keyFramesEncoded, target: s.targetBitrate,
            limited: s.qualityLimitationReason};
  return {}; };
</script>"""


def options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--size", default="1280x720")
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--mode", choices=("scenes", "video", "pan", "still"), default="scenes")
    parser.add_argument("--still", type=float, default=8, help="seconds the still mode stands still at first")
    parser.add_argument("--codec", choices=("vp8", "h264"), default="vp8")
    parser.add_argument("--window", choices=("none", "convert", "mpv"), default="none")
    parser.add_argument("--audio", action="store_true")
    parser.add_argument("--resize", default="", help="seconds:WxH,…")
    parser.add_argument("--stall", default="", help="seconds:duration: freeze the window")
    parser.add_argument("--loss", type=float, default=0, help="percent")
    parser.add_argument("--kbps", type=float, default=0, help="link capacity, 300 ms queue")
    parser.add_argument("--dip", default="", help="seconds:duration:kbps: a link that is bad for a while")
    parser.add_argument("--burst", type=float, default=0, help="deliver every so many ms, as Wi-Fi may")
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--log", action="store_true")
    return parser.parse_args()


def impair(o: argparse.Namespace) -> None:
    deliver = ice.StunProtocol.datagram_received
    free = 0.0
    dip = tuple(map(float, o.dip.split(":"))) if o.dip else None
    began = time.monotonic()

    def received(self, data, addr):
        nonlocal free
        loop = asyncio.get_running_loop()
        now = at = loop.time()
        if random.random() * 100 < o.loss:
            return
        kbps = o.kbps
        if dip and dip[0] <= now - began < dip[0] + dip[1]:
            kbps = dip[2]
        if kbps:
            at = max(now, free)
            if at - now > 0.3:
                return
            free = at = at + len(data) * 8 / (kbps * 1000)
        if o.burst:
            at = max(at, (int(now * 1000 / o.burst) + 1) * o.burst / 1000)
        loop.call_at(at, deliver, self, data, addr)

    if o.loss or o.kbps or o.burst or dip:
        ice.StunProtocol.datagram_received = received


def bright(frame) -> bool:
    plane = frame.planes[0]
    middle = memoryview(plane)[plane.line_size * (frame.height // 2) :][: frame.width : 16]
    return sum(middle) / len(middle) > 200


class Tap:
    """The window under test, with the time each picture was taken."""

    def __init__(self, inner, o: argparse.Namespace) -> None:
        self.inner, self.o = inner, o
        self.taken: list[tuple[float, tuple[int, int]]] = []
        self.flashes: list[float] = []
        self.lit = False

    async def show(self, frame) -> None:
        if self.inner is not None:
            await self.inner.show(frame)
        elif self.o.window == "convert":
            await asyncio.to_thread(pgmyuv, frame)
        now = time.monotonic()
        self.taken.append((now, (frame.width, frame.height)))
        if self.o.audio:
            lit, before = bright(frame), self.lit
            self.lit = lit
            if lit and not before:
                self.flashes.append(now)

    async def close(self) -> None:
        if self.inner is not None:
            await self.inner.close()


async def listen(beeps: list[float]) -> None:
    """Beep onsets in what the default output plays, by this machine's clock."""
    recorder = await asyncio.create_subprocess_exec(
        "parec", "--device=@DEFAULT_MONITOR@", "--raw", "--format=s16le", "--channels=1",
        f"--rate={RATE}", "--latency-msec=10", stdout=asyncio.subprocess.PIPE,
    )  # fmt: skip
    quiet_since = 0.0
    try:
        while True:
            chunk = array("h", await recorder.stdout.readexactly(960))  # 10 ms
            now = time.monotonic()
            if max(map(abs, chunk)) > 3000:
                if now - quiet_since > 0.5:
                    first = next(i for i, sample in enumerate(chunk) if abs(sample) > 3000)
                    beeps.append(now - (len(chunk) - first) / RATE)
                quiet_since = now
    finally:
        with contextlib.suppress(ProcessLookupError):
            recorder.terminate()


def cpu_ticks(pid: int) -> list[str]:
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[11:13]


def spread(values: list[float]) -> list[float] | None:
    """p50, p95 and the largest, in milliseconds."""
    values = sorted(values)
    return (
        [round(values[min(int(len(values) * p), len(values) - 1)] * 1000, 1) for p in (0.5, 0.95, 1)]
        if values
        else None
    )


async def run(o: argparse.Namespace) -> dict:
    from playwright.async_api import async_playwright

    taps: list[Tap] = []
    lag: list[float] = []
    pending: list[int] = []
    beeps: list[float] = []

    def window() -> Tap:
        taps.append(Tap(MpvWindow(shutil.which("mpv")) if o.window == "mpv" else None, o))
        return taps[-1]

    pulse = load_pulse() if o.audio else None
    receiver = WebRTCMirrorReceiver(window, output=(lambda: PulseOutput(pulse)) if pulse else None)

    async def loop_lag() -> None:
        while True:
            before = time.monotonic()
            await asyncio.sleep(0.005)
            lag.append(time.monotonic() - before - 0.005)

    async def sample(session) -> None:
        while True:
            await asyncio.sleep(0.02)
            queued = session.video.track._queue.qsize() if session.video else 0
            pending.append(session.slot.pending + queued)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            args=[
                "--disable-features=WebRtcHideLocalIpsWithMdns",
                "--autoplay-policy=no-user-gesture-required",
            ]
        )
        page = await browser.new_page()
        await page.set_content(PAGE)
        answers: asyncio.Queue[dict] = asyncio.Queue()
        started = await receiver.start("bench", answers.put, audio=o.audio)
        if not started.ok:
            raise SystemExit(started.problem.message)
        session = receiver.sessions["bench"]
        width, height = map(int, o.size.split("x"))
        offer = await page.evaluate(
            "o => begin(o)",
            {
                "width": width,
                "height": height,
                "fps": o.fps,
                "mode": o.mode,
                "still": o.still,
                "codec": o.codec,
                "audio": o.audio,
            },
        )
        start, used = time.monotonic(), resource.getrusage(resource.RUSAGE_SELF)
        await receiver.signal("bench", {"sdp": {"type": "offer", "sdp": offer}})
        await page.evaluate("s => answered(s)", (await answers.get())["sdp"]["sdp"])
        workers = [asyncio.create_task(loop_lag()), asyncio.create_task(sample(session))]
        if pulse:
            workers.append(asyncio.create_task(listen(beeps)))

        async def at(seconds: float) -> None:
            await asyncio.sleep(max(0.0, start + seconds - time.monotonic()))

        async def turns() -> None:
            for part in filter(None, o.resize.split(",")):
                when, size = part.split(":")
                await at(float(when))
                await page.evaluate("s => turn(s)", list(map(int, size.split("x"))))

        async def stall() -> None:
            when, seconds = map(float, o.stall.split(":"))
            await at(when)
            os.kill(session.window.inner.proc.pid, signal.SIGSTOP)
            await asyncio.sleep(seconds)
            os.kill(session.window.inner.proc.pid, signal.SIGCONT)

        workers.append(asyncio.create_task(turns()))
        if o.stall:
            workers.append(asyncio.create_task(stall()))
        while time.monotonic() - start < o.seconds:
            await asyncio.sleep(1)
            if o.progress:
                stats = await receiver.stats("bench")
                print(json.dumps(stats | {"sender": await page.evaluate("sending()")}), flush=True)
        elapsed = time.monotonic() - start
        own = resource.getrusage(resource.RUSAGE_SELF)
        stats, sender = await receiver.stats("bench"), await page.evaluate("sending()")
        child = getattr(session.window.inner, "proc", None)
        ticks = cpu_ticks(child.pid) if child else None
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        ending = time.monotonic()
        await receiver.stop("bench")
        ending = time.monotonic() - ending
        await browser.close()
    taken = [entry for tap in taps for entry in tap.taken]
    if o.mode == "still":  # what counts is the motion that follows
        taken = [entry for entry in taken if entry[0] - start >= o.still]
    gaps = [b[0] - a[0] for a, b in pairwise(taken)]
    turned = [b[0] - a[0] for a, b in pairwise(taken) if a[1] != b[1]]
    offsets = [min((beep - flash for beep in beeps), key=abs) for flash in (taps[0].flashes if beeps else [])]
    return {
        "first_picture_s": round(taken[0][0] - start, 2) if taken else None,
        "sent": sender.get("sent"),
        "decoded": session.stats.decoded,
        "shown": len(taken),
        "skipped": session.slot.dropped,
        "gap_ms_p50_p95_max": spread(gaps),
        "shown_each_second": [
            sum(int(at - start) == second for at, _ in taken) for second in range(int(o.seconds))
        ],
        "gaps_over_500ms": sum(gap > 0.5 for gap in gaps),
        "size_change_gap_ms": [round(gap * 1000) for gap in turned],
        "windows_opened": len(taps),
        "pending_max": max(pending, default=None),
        "loop_lag_ms_p50_p95_max": spread(lag),
        "cpu_percent": round(100 * (own.ru_utime + own.ru_stime - used.ru_utime - used.ru_stime) / elapsed),
        "window_cpu_percent": round(sum(map(int, ticks)) / os.sysconf("SC_CLK_TCK") / elapsed * 100)
        if ticks
        else None,
        "sound_behind_picture_ms_measured": spread([x for x in offsets if abs(x) < 1]),
        "sound_behind_picture_ms_estimated": stats["audio"]["drift"]
        and round(stats["audio"]["drift"] * 1000),
        "sound": stats["audio"]["state"],
        "bitrate": stats["video"]["bitrate"],
        "longest_stall_s": stats["video"]["longest_stall"],
        "close_s": round(ending, 2),
    }


if __name__ == "__main__":
    arguments = options()
    if arguments.log:
        import logging

        logging.basicConfig(level=logging.INFO, format="%(relativeCreated)d %(message)s")
    impair(arguments)
    print(json.dumps({"arguments": " ".join(sys.argv[1:])} | asyncio.run(run(arguments))))
