"""What a session measures, on a clock the test moves."""

from __future__ import annotations

import pytest

from couchloom_media.mirror_stats import Rate, VideoStats


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def stats(clock):
    return VideoStats(clock)


def test_a_rate_looks_at_the_last_two_seconds():
    rate = Rate(0.0)
    assert rate.value(0.0) == 0
    for i in range(1, 11):
        rate.add(i / 10)
    assert rate.value(1.0) == 10  # over the second there was, not two
    assert rate.value(2.5) == 2.5 and rate.value(9.0) == 0


def test_pictures_are_counted_where_they_are_lost(stats, clock):
    """30 a second arrive and are decoded, the window takes 10: the numbers must say so."""
    for i in range(60):
        clock.now += 1 / 30
        stats.packet(3000 * i, 1000)
        stats.packet(3000 * i, 500)
        stats.picture_decoded()
        if i % 3 == 0:
            stats.handed_over()
            stats.picture_shown()
    wire = stats.wire(codec="VP8", dropped=40)
    assert (wire["received_fps"], wire["decoded_fps"], wire["presented_fps"]) == (30, 30, 10)
    assert wire["bitrate"] == pytest.approx(1500 * 8 * 30, rel=0.04)
    assert wire["codec"] == "VP8" and wire["dropped"] == 40 and wire["packets_lost"] is None
    assert stats.summary(40).startswith("120 packets, pictures 60 received, 60 decoded, 20 shown, 40 skipped")


def test_link_probes_are_not_pictures(stats, clock):
    stats.packet(0, 0)  # an empty packet, with a time of its own, before the first picture
    stats.packet(4_294_967_000, 1000)
    stats.packet(2704, 1000)  # the timestamp wrapped
    stats.picture_shown()
    stats.packet(4_294_967_000, 1000)  # sent again, to find out what the link carries
    clock.now += 60
    assert stats.packets == 4 and stats.received == 2
    assert stats.picture_shown() == 0  # a still screen is not a stall, whatever the probes did


def test_a_stall_is_time_spent_waiting_for_a_picture_that_was_sent(stats, clock):
    stats.packet(1, 10)
    clock.now += 0.03
    assert stats.picture_shown() == pytest.approx(0.03)
    clock.now += 30  # nothing on the phone moves
    stats.packet(2, 10)
    clock.now += 5
    stats.packet(3, 10)
    assert stats.picture_shown() == pytest.approx(5)
    assert stats.wire()["longest_stall"] == 5


def test_a_window_that_does_not_take_pictures_is_back_pressure(stats, clock):
    clock.now += 10
    assert not stats.backpressure()
    stats.handed_over()
    clock.now += 0.1
    assert not stats.backpressure()
    clock.now += 0.4
    assert stats.wire()["renderer"] == {"backpressure": True, "restarts": 0}
    stats.refused()
    assert not stats.backpressure() and stats.blocked == pytest.approx(0.5)
    for _ in range(4):  # always just quick enough, and still busy most of the time
        stats.handed_over()
        clock.now += 0.2
        stats.picture_shown()
        clock.now += 0.05
    assert stats.backpressure()
    clock.now += 5
    assert not stats.backpressure()
