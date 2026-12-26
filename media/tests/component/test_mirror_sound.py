"""Mirrored sound: the player's thread against an output the test controls, and the calls made to
``libpulse-simple`` against a stand-in library. No sound server or device of this machine is used."""

from __future__ import annotations

import threading
import time

import pytest

from couchloom_media import mirror_audio
from couchloom_media.mirror_audio import (
    FRAME_BYTES,
    MAX_WAITING,
    RATE,
    AudioError,
    AudioPlayer,
    Level,
    PulseOutput,
    load_pulse,
)

PACKET = bytes(960 * FRAME_BYTES)  # 20 ms


class FakeOutput:
    def __init__(self) -> None:
        self.written: list[int] = []
        self.buffered = 0.06
        self.broken = False
        self.closed = False
        self.gate = threading.Event()
        self.gate.set()

    def write(self, pcm: bytes) -> None:
        self.gate.wait(5)
        if self.broken:
            raise AudioError("the sound output went away")
        self.written.append(len(pcm) // FRAME_BYTES)

    def latency(self) -> float:
        return self.buffered

    def close(self) -> None:
        self.closed = True


def until(check, within: float = 5.0) -> None:
    end = time.monotonic() + within
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.002)


class Bench:
    """A player whose outputs and announcements the test sees."""

    def __init__(self, **options) -> None:
        self.outputs: list[FakeOutput] = []
        self.refuse = False
        self.states: list[str] = []
        self.heard: list[tuple[int | None, float]] = []
        self.player = AudioPlayer(
            self.open,
            heard=lambda timestamp, at: self.heard.append((timestamp, at - time.monotonic())),
            changed=self.states.append,
            **options,
        )

    def open(self) -> FakeOutput:
        if self.refuse:
            raise AudioError("no sound output (PulseAudio error 6)")
        self.outputs.append(FakeOutput())
        return self.outputs[-1]

    def feed(self, count: int) -> None:
        """One by one, as the network does."""
        for n in range(count):
            before = len(self.heard) + self.player.skipped
            self.player.push(PACKET, n)
            until(lambda before=before: len(self.heard) + self.player.skipped > before)


@pytest.fixture
def bench():
    made = []

    def make(**options) -> Bench:
        made.append(Bench(**options))
        return made[-1]

    yield make
    for one in made:
        one.player.close()


def test_packets_are_played_and_timed(bench):
    b = bench()
    assert b.player.state == "off"
    b.feed(3)
    until(lambda: b.states == ["playing"])
    assert b.outputs[0].written == [round(Level.START * RATE) + 960, 960, 960]  # a head start, then the sound
    assert [timestamp for timestamp, _ in b.heard] == [0, 1, 2]
    # heard when the first sample of the packet plays: what is buffered, less the packet itself
    assert all(0.0 < ahead <= 0.0401 for _, ahead in b.heard)
    b.player.close()
    assert b.outputs[0].closed and not b.player._thread.is_alive()
    assert b.states == ["playing"]  # the end of the session is not a change of the sound


def test_what_the_level_asks_for_is_done(bench, caplog):
    caplog.set_level("INFO")
    b = bench()
    b.feed(1)
    plans = [(0.02, 0), (0.0, -1), None, (0.0, 1)]
    seen = []

    def plan(latency, waiting, now, seconds, kept, held):
        seen.append((latency, waiting, seconds))
        return plans[len(seen) - 1]

    b.player.level.plan = plan
    b.feed(4)
    assert b.outputs[0].written[1:] == [1920, 959, 961]  # silence and sound, shorter, longer
    assert b.player.skipped == 1 and seen == [(0.06, 0.0, 0.02)] * 4
    b.player.close()
    assert "ran out 0 time(s), 1 packet(s) left out; splices: 0 removed, 0 repeated" in caplog.text


def test_a_latency_that_cannot_be_is_not_told_on(bench):
    b = bench()
    b.player.level.believed = lambda latency, now, kept: latency + 0.1
    b.feed(3)
    assert b.player.queued == pytest.approx(0.16)
    assert all(0.1 < ahead <= 0.1401 for _, ahead in b.heard)


def test_a_splice_the_level_asks_for_is_done_and_told(bench, caplog):
    caplog.set_level("INFO")
    b = bench()
    b.feed(3)
    level = b.player.level
    level.plan = lambda *_: (0.0, 0)
    level.splice, level.most, level.must = -1, 0.012, False
    b.feed(1)  # kept back until the next one is there: silence, so any place will do
    assert b.outputs[0].written[3:] == []
    b.feed(1)
    assert b.outputs[0].written[3:] == [1920 - 576]
    assert [n for n, _ in b.heard] == [0, 1, 2, 0, 0]  # each of them is timed once
    level.splice, level.most = 1, 0.02
    b.feed(1)
    level.must = True
    b.feed(1)
    assert b.outputs[0].written[4:] == [1920, 1920]
    assert level.splices == {"removed": 1, "repeated": 2, "forced": 1}
    b.player.close()
    assert "splices: 1 removed, 2 repeated, 1 of them forced" in caplog.text


def test_a_latency_read_while_the_process_stood_still_is_read_again(bench):
    """The defect of 2026-12-23: a pause between reading the latency and the time looked like a gap, and
    20 ms of silence went into sound that was playing."""
    b = bench()
    read: list[float] = []
    waits = [0.0, 0.0, 0.03, 0.0, 0.0, 0.03, 0.03, 0.03, 0.0]
    seen = []

    def latency() -> float:
        if waits:
            time.sleep(waits.pop(0))
        read.append(0.06)
        return 0.06

    def plan(latency, waiting, now, seconds, kept, held):
        seen.append((latency, time.monotonic() - now < 0.02))
        return 0.0, 0

    b.feed(1)
    b.outputs[0].latency = latency
    b.player.prompt = 0.02
    b.player.level.plan = plan
    b.feed(2)
    b.player.push(PACKET, 9)
    until(lambda: len(b.outputs[0].written) == 4)
    until(lambda: not waits)
    b.player.close()
    # the second packet's latency was read twice; the third's three times, and then left out
    assert [latency for latency, _ in seen] == [0.06, 0.06, None] and all(prompt for _, prompt in seen)
    assert b.player.queued == 0.06


def test_a_slow_output_never_keeps_more_than_half_a_second(bench):
    b = bench()
    b.feed(1)
    b.outputs[0].gate.clear()
    for n in range(100):
        b.player.push(PACKET, n)  # returns at once
    assert len(b.player._packets) <= MAX_WAITING and b.player.skipped >= 100 - MAX_WAITING - 1
    b.outputs[0].gate.set()


def test_an_output_that_goes_away_comes_back(bench, caplog):
    b = bench(retry=0.05)
    b.feed(2)
    b.outputs[0].broken = b.refuse = True
    b.player.push(PACKET)
    until(lambda: b.states == ["playing", "unavailable"])
    assert b.outputs[0].closed
    b.player.push(PACKET)  # before the next try: dropped
    time.sleep(0.06)
    b.player.push(PACKET)
    b.player.push(PACKET)
    b.refuse = False

    def again() -> bool:
        b.player.push(PACKET)
        return b.states[-1] == "playing"

    until(again)
    assert b.states == ["playing", "unavailable", "playing"] and len(b.outputs) == 2


def test_sound_that_piled_up_while_the_output_opened_is_not_played(bench):
    opening, go = threading.Event(), threading.Event()
    output = FakeOutput()

    def slow() -> FakeOutput:
        opening.set()
        go.wait(5)
        return output

    player = AudioPlayer(slow)
    player.push(PACKET)
    assert opening.wait(5)
    for _ in range(10):
        player.push(PACKET)
    go.set()
    until(lambda: len(output.written) == 2)
    player.close()
    assert len(output.written) == 2


def test_no_output_is_said_once(bench, caplog):
    caplog.set_level("INFO")
    b = bench(retry=0)
    b.refuse = True
    for _ in range(5):
        b.player.push(PACKET)
    until(lambda: not b.player._packets and b.states)
    time.sleep(0.02)
    assert b.states == ["unavailable"]
    assert caplog.text.count("cannot be played") == 1


def test_a_sound_server_that_hangs_does_not_hold_the_session(bench):
    b = bench()
    b.player.close_timeout = 0.05
    b.feed(1)
    b.outputs[0].gate.clear()
    b.player.push(PACKET)
    until(lambda: not b.player._packets)
    started = time.monotonic()
    b.player.close()
    assert time.monotonic() - started < 1
    b.outputs[0].gate.set()
    b.player._thread.join(5)
    assert b.outputs[0].closed


# -- libpulse-simple -------------------------------------------------------------------------------


class Function:
    def __init__(self, name: str, lib: FakeLib) -> None:
        self.name, self.lib = name, lib

    def __call__(self, *args):
        self.lib.calls.append((self.name, args))
        answer = self.lib.answers[self.name]
        return answer(*args) if callable(answer) else answer


class FakeLib:
    def __init__(self, **answers) -> None:
        self.calls: list = []
        self.answers = {"new": 42, "write": 0, "flush": 0, "free": None, "get_latency": 60_000} | answers
        for name in self.answers:
            setattr(self, f"pa_simple_{name}", Function(name, self))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def test_a_stream_on_the_default_output(monkeypatch):
    fake = FakeLib()
    monkeypatch.setattr(mirror_audio.ctypes, "CDLL", lambda name: fake)
    lib = load_pulse()
    assert lib is fake and lib.pa_simple_new.restype is mirror_audio.ctypes.c_void_p
    output = PulseOutput(lib)
    server, name, direction, device, stream, spec, _map, attr, _error = lib.calls[0][1]
    assert server is None and device is None  # the session's server, the default output
    assert name == b"Couchloom Cast" and stream == b"Screen mirroring" and direction == PulseOutput.PLAYBACK
    assert (spec._obj.format, spec._obj.rate, spec._obj.channels) == (PulseOutput.S16LE, RATE, 2)
    assert attr._obj.tlength == 48000 and attr._obj.prebuf == attr._obj.minreq == 1920  # 250 and 10 ms
    output.write(b"1234")
    assert lib.calls[1] == ("write", (42, b"1234", 4, None))
    assert output.latency() == pytest.approx(0.06)
    output.close()
    assert lib.names()[-2:] == ["flush", "free"]  # silent at once


def test_a_server_that_refuses_or_goes_away():
    with pytest.raises(AudioError, match="no sound output"):
        PulseOutput(FakeLib(new=None))
    with pytest.raises(AudioError, match="went away"):
        PulseOutput(FakeLib(write=-1)).write(b"1234")
    with pytest.raises(AudioError, match="went away"):
        PulseOutput(FakeLib(get_latency=PulseOutput.FAILED)).latency()
