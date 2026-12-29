"""Pictures that wait for their sound, on a real phone's timing: every picture and every packet of sound by
its own time stamp, and what a person would see and hear of the same moment."""

from __future__ import annotations

import asyncio
import json
import math
import random
import time
from itertools import pairwise
from statistics import median

import pytest
from mirror_replay import DATA, Played, slowdown

from couchloom_media.mirror_audio import LipSync
from couchloom_media.mirror_video import LatestFrame, PictureQueue

NETWORK, WINDOW = 0.02, 0.006  # seconds: to the TV, and until mpv has a picture
STAMPS = 0.054  # how much earlier than its picture a Pixel 10 stamps sound, and sends it


def recorded() -> list[float]:
    return [ms / 1000 for ms in json.loads((DATA / "phone-sound-delay.json").read_text())["delay_ms"]]


class Mirrored:
    """``delay``: seconds the sound is in the receiver, by the second. ``early``: how much earlier the phone
    stamps its sound, of which it says ``told``. ``before``: one picture held, for 30 ms at most."""

    def __init__(self, delay, *, early=0.0, told=0.0, fps=30, before=False, sound=True) -> None:
        rng, sync = random.Random(3), LipSync()
        sync.ahead = told
        sync.video.report(1000 << 32, 0)
        sync.audio.report(1000 << 32, 0)
        self.shown: list[tuple[float, float]] = []  # when it was captured, and when the window had it
        self.waited: list[float] = []
        self.offsets: list[tuple[float, float]] = []  # when, and the sound after its picture
        self.sync = sync

        def heard(at: float) -> float:  # what was stamped so
            second = min(int(max(at, 0)), len(delay) - 2)
            return at + NETWORK + delay[second] + (at - second) * (delay[second + 1] - delay[second])

        packets, last = iter(range(len(delay) * 50)), 0.0
        packet, ready = next(packets), 0.0
        for n in range(int((len(delay) - 1) * fps)):
            captured = n / fps
            ready = max(ready, captured + NETWORK + 0.01 + min(rng.expovariate(1 / 0.008), 0.05))
            while sound and packet / 50 + NETWORK <= ready:
                at = packet / 50
                sync.sound_heard(round(at * 48000), heard(at))
                packet = next(packets)
            due = sync.picture_ready(round(captured * 90000), ready)
            if before:
                due = ready + min(max((sync.lag or 0) - 0.06, 0), 0.9 / fps)
            last = max(due, last, ready)
            self.waited.append(last - ready)
            self.shown.append((captured, last + WINDOW))
            sync.picture_shown(round(captured * 90000), last + WINDOW)
            self.offsets.append((captured, heard(captured - early) - last - WINDOW))

    def within(self, limit: float, start: float = 10) -> float:
        steady = [offset for at, offset in self.offsets if at >= start]
        return sum(abs(offset) <= limit for offset in steady) / len(steady)

    def middle(self, start: float = 10) -> float:
        return median(offset for at, offset in self.offsets if at >= start)

    def longest_gap(self) -> float:
        return max(b - a for (_, a), (_, b) in pairwise(self.shown))


@pytest.mark.parametrize(("early", "told"), [(0.0, 0.0), (STAMPS, 0.0), (STAMPS, STAMPS)])
def test_a_recorded_session_is_in_step(early, told):
    """Eleven minutes of a Pixel's sound: stamps that agree, that do not, and a phone that says so."""
    before = Mirrored(recorded(), early=early, before=True)
    assert before.within(0.04) < 0.5
    assert before.middle() == pytest.approx(0.1 - early, abs=0.01)  # 44 ms were measured on the Pixel
    now = Mirrored(recorded(), early=early, told=told)
    assert now.within(0.04) > 0.97 and abs(now.middle()) < 0.035
    assert now.longest_gap() < 0.1 and max(now.waited) <= LipSync.MAX_HOLD + 1e-9
    # the statistics say what is, but for what the phone did not tell
    assert now.sync.offset == pytest.approx(now.offsets[-1][1] + early - told, abs=0.02)


@pytest.mark.parametrize("delay", [0.05, 0.1, 0.15, 0.2])
@pytest.mark.parametrize(("early", "told"), [(0.0, 0.0), (STAMPS, 0.0), (STAMPS, STAMPS)])
def test_in_step_with_up_to_a_fifth_of_a_second_of_sound(delay, early, told):
    now = Mirrored([delay] * 30, early=early, told=told)
    # sound that is heard before its picture cannot be helped: nothing holds sound
    assert now.within(0.04) > (0.9 if delay < early else 0.99)
    # no longer than it takes, but for the evening out
    assert median(now.waited[300:]) < max(delay - LipSync.BEHIND - told, 0) + 0.005


def test_pictures_never_wait_longer_than_can_be_felt():
    """A sound that is later than that stays behind by the rest."""
    now = Mirrored([0.4] * 30)
    assert max(now.waited) <= LipSync.MAX_HOLD + 1e-9
    assert now.middle() == pytest.approx(0.4 - 0.01 - 0.006 - LipSync.MAX_HOLD - WINDOW, abs=0.01)


def test_motion_goes_on_while_the_wait_changes():
    """The sound falls back by 0.15 s at once and comes back: pictures come a tenth slower, then faster."""
    now = Mirrored([0.06] * 10 + [0.21] * 10 + [0.06] * 10)
    steps = [b - a for (_, a), (_, b) in pairwise(now.shown)]
    assert max(steps) < 1 / 30 + 0.05 + 0.005  # what the network does
    assert now.within(0.04, 13) > 0.8 and now.sync.hold == pytest.approx(0.01, abs=0.01)


def test_a_phone_whose_clock_is_set_is_followed_at_once():
    now = Mirrored([0.12] * 21)
    now.sync.video.report(5000 << 32, 90000 * 20)
    now.sync.audio.report(5000 << 32, 48000 * 20)
    now.sync.sound_heard(48000 * 20, 20.14)  # 0.14 after it was captured
    assert now.sync.picture_ready(90000 * 20, 20.03) == 20.03
    assert now.sync.picture_ready(90000 * 20 + 3000, 20.063) > 20.063


def test_without_sound_or_reports_no_picture_waits():
    assert set(Mirrored([0.1] * 20, sound=False).waited) == {0.0}
    sync = LipSync()
    assert sync.picture_ready(None, 1.0) == 1.0 and sync.picture_ready(5, 1.1) == 1.1


def test_pictures_that_waited_for_a_sound_that_ended_catch_up():
    now = Mirrored([0.12] * 21)
    now.sync.sound_ended()
    waits = [
        now.sync.picture_ready(90000 * 20 + 3000 * n, 20.03 + n / 30) - 20.03 - n / 30 for n in range(90)
    ]
    assert waits[0] > 0.05 and max(b - a for a, b in pairwise(waits)) < 0.001
    assert waits[60:] == pytest.approx([0.0] * 30)


@pytest.mark.parametrize("stop", [0.5, 1.0, 2.0, 3.0])
def test_after_a_stop_pictures_wait_for_the_sound_that_is_really_there(stop):
    """libpulse then says for as long as the stop was that less sound is left than there is, or none."""
    played = Played(slowdown(50), block=256, device=0.04, noise=0.002, stopped=[(30.0, 30.0 + stop)])

    def holds(which: str) -> list[float]:
        sync = LipSync()
        sync.video.report(1000 << 32, 0)
        sync.audio.report(1000 << 32, 0)
        held = []
        for heard in played.heard:
            at = heard.packet / 50
            sync.picture_ready(round(at * 90000), at + 0.03)  # the network's part, always the same here
            sync.sound_heard(heard.packet * 960, getattr(heard, which))
            if at > 30:
                held.append(sync.hold)
        return held

    really, said, told = holds("really"), holds("said"), holds("told")
    assert max(abs(a - b) for a, b in zip(really, said, strict=True)) > 0.05  # what it was before
    assert max(abs(a - b) for a, b in zip(really, told, strict=True)) < 0.015


# -- the queue ---------------------------------------------------------------------------------------


async def test_a_picture_that_is_due_goes_on_at_once_and_the_newest_wins():
    slot = LatestFrame()
    queue = PictureQueue(slot)
    for name in "abc":
        queue.put(name, 5.0, 5.0)
    assert slot.pending == 1 and slot.dropped == 2 and len(queue) == 0 and queue.waited == 0
    assert await slot.get() == "c"


async def test_pictures_leave_in_their_order_when_they_are_due():
    slot = LatestFrame()
    queue = PictureQueue(slot)
    worker = asyncio.create_task(queue.run())
    now, seen = time.monotonic(), []
    for n in range(4):
        queue.put(n, now, now + 0.03 * (n + 1))
    queue.put(4, now, now)  # due, but not before those that came first
    assert len(queue) == 5 and slot.pending == 0
    while len(seen) < 4:
        seen.append((await slot.get(), time.monotonic() - now))
    assert [n for n, _ in seen] == [0, 1, 2, 4]  # the fourth was replaced by the newer one, due as well
    assert all(at >= 0.03 * (n + 1) for n, at in seen[:3]) and len(queue) == 0
    assert 0 < queue.waited < 0.15
    now = time.monotonic()
    queue.put(5, now, now + 0.02)  # and again after it was empty
    assert await slot.get() == 5
    worker.cancel()


async def test_a_queue_never_grows_beyond_its_length():
    """More pictures than it holds: the oldest goes on early, and none is lost by it."""
    slot = LatestFrame()
    queue = PictureQueue(slot)
    for n in range(PictureQueue.LONGEST + 1):
        queue.put(n, n / 100, 10.0)
    assert len(queue) == PictureQueue.LONGEST and await slot.get() == 0 and slot.dropped == 0
    assert math.isclose(queue.waited, 0.1 * PictureQueue.LONGEST / 100)


def test_reports_from_before_a_pause_hold_no_picture_after_it():
    """The phone's sound stamps stood still while it waited: with its old report the sound seems late."""
    sync, second = LipSync(), 1 << 32
    sync.video.report(100 * second, 0)
    sync.audio.report(100 * second, 0)
    sync.picture_ready(0, 10.0)
    sync.picture_shown(0, 10.0)
    sync.sound_heard(0, 10.3)
    assert sync.lag == pytest.approx(0.3)
    sync.restart()
    # 60 s later: the picture's stamps went on, the sound's did not
    assert sync.lag is None and sync.picture_ready(60 * 90000, 70.0) == 70.0
    sync.sound_heard(4800, 70.1)
    assert sync.lag is None and sync.picture_ready(60 * 90000 + 3000, 70.033) == 70.033
    sync.video.report(161 * second, 61 * 90000)
    sync.audio.report(161 * second, 48000)
    sync.picture_ready(61 * 90000, 71.0)
    sync.sound_heard(48000, 71.05)
    assert sync.lag == pytest.approx(0.05)
