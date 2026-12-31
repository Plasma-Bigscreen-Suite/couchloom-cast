"""The assistant from a phone, without a socket: limits, memory and what a phone sees of Assist's words."""

from __future__ import annotations

import contextlib
import json

import pytest
from couchloom_protocol import schemas
from couchloom_protocol.constants import ASSIST_ERRORS, ASSIST_LIMITS, DEFAULT_PERMISSIONS, PERMISSIONS

from couchloom_receiver.pairing import RateLimiter
from couchloom_receiver.principal import NO_PERMISSIONS, Principal
from couchloom_receiver.util import ApiError
from couchloom_receiver.voice import CODES, FAILURES, MESSAGES, NOT_ALLOWED, Bucket, Conversations, Seen

from ..conftest import FakeClock


def test_every_permission_has_an_answer_for_nobody():
    assert set(NO_PERMISSIONS) == set(PERMISSIONS)
    nobody = Principal("guest", "g", "Jules", {})
    for name in ("assist_use", "assist_remote_audio", "assist_text"):
        assert nobody.perm(name) is False and DEFAULT_PERMISSIONS[name] is False


def test_every_reason_has_a_message_for_a_person():
    reasons = {r for group in ASSIST_ERRORS.values() for r in group}
    assert set(MESSAGES) | {"permission"} == reasons == set(CODES)
    assert set(FAILURES) <= reasons and set(NOT_ALLOWED) == {"phone_microphone", "text"}


def test_audio_may_burst_and_then_comes_at_the_speed_of_speech():
    clock = FakeClock()
    bucket = Bucket(clock, ASSIST_LIMITS["bytes_per_second"], ASSIST_LIMITS["bucket"])
    assert all(bucket.take(3200) for _ in range(30))  # three seconds at once
    assert not bucket.take(320)
    clock.advance(0.1)
    assert bucket.take(3200) and not bucket.take(320)
    clock.advance(1000)
    assert not bucket.take(96002) and bucket.take(96000)  # it does not save up


def test_a_command_id_is_new_once_for_each_device():
    clock = FakeClock()
    seen = Seen(clock)
    assert seen.first("a", "one") and not seen.first("a", "one") and seen.first("b", "one")
    clock.advance(ASSIST_LIMITS["command_id_age"] + 1)
    assert seen.first("a", "one")
    seen.forget("a")
    assert "a" not in seen.ids


def test_a_command_id_is_kept_for_the_whole_time_at_the_highest_rate():
    clock = FakeClock()
    seen, limiter = Seen(clock), RateLimiter(clock, limit=ASSIST_LIMITS["starts_per_minute"])
    first, number = clock.monotonic(), 0
    assert ASSIST_LIMITS["command_id_age"] == 600  # CONTRACT 17.3
    while clock.monotonic() - first <= 600:
        with contextlib.suppress(ApiError):
            limiter.hit("a")
            assert seen.first("a", f"n{number}")
            number += 1
            continue
        assert not seen.first("a", "n0")
        clock.advance(1)
    assert number > 100
    assert seen.first("a", "n0")
    clock.advance(601)
    assert seen.first("a", "last") and list(seen.ids["a"]) == ["last"]  # and nothing is kept for longer


def test_a_conversation_ends_by_itself_and_belongs_to_its_device():
    clock = FakeClock()
    kept = Conversations(clock)
    kept.keep("a", "secret", 300)
    assert kept.get("a") == "secret" and kept.get("b") is None and kept.expires_in("a") == 300
    clock.advance(300)
    assert kept.get("a") is None and kept.open == {}
    kept.keep("a", "secret", 300)
    kept.keep("a", None, 300)  # the assistant gave none: the old one is over too
    assert kept.get("a") is None
    for odd in ("", "x" * 129, 3):
        kept.keep("a", odd, 300)
        assert kept.get("a") is None
    kept.keep("a", "one", 300)
    kept.keep("b", "two", 300)
    kept.forget("a")
    assert list(kept.open) == ["b"]
    kept.forget()
    assert not kept.open


def test_a_limited_caller_learns_when_to_come_back():
    from couchloom_receiver.pairing import RateLimiter

    clock = FakeClock()
    limiter = RateLimiter(clock, 2)
    limiter.hit("a")
    clock.advance(20)
    limiter.hit("a")
    with pytest.raises(ApiError) as refused:
        limiter.hit("a")
    assert refused.value.retry_after == 41
    clock.advance(41)
    limiter.hit("a")


def test_the_messages_are_the_fixtures_ones():
    from couchloom_protocol.fixtures import fixture_dir

    for path in sorted((fixture_dir() / "voice").glob("error-*.json")):
        value = json.loads(path.read_text(encoding="utf-8"))["value"]
        schemas.validate("assist_error", value)
        wanted = (
            NOT_ALLOWED["phone_microphone"] if value["reason"] == "permission" else MESSAGES[value["reason"]]
        )
        assert value["message"] == wanted, path.name
