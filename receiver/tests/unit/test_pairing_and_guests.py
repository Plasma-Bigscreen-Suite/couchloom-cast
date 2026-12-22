"""Pairing offers and their attempt limits, and guest invites, on a clock the tests move."""

from __future__ import annotations

import pytest
from couchloom_protocol.constants import format_code

from couchloom_receiver.db import Store
from couchloom_receiver.guests import MAX_GUESTS, Guests
from couchloom_receiver.pairing import ATTEMPTS_PER_MINUTE, Pairing, RateLimiter, bound_confirm_code
from couchloom_receiver.util import ApiError

from ..conftest import FakeClock

PIN = "q3Vt8bW1fixtureZp0Lk7Hn2xYcR5sDmA9eJ4uGvT6o"


def test_bound_confirm_code_depends_on_the_pin_and_nonce():
    code = bound_confirm_code("7KQ4MXD2", PIN, "n" * 22)
    assert code == bound_confirm_code("7KQ4MXD2", PIN, "n" * 22)
    assert len(code) == 9 and code[4] == "-"
    assert code != bound_confirm_code("7KQ4MXD2", PIN[::-1], "n" * 22)
    assert code != bound_confirm_code("7KQ4MXD2", PIN, "m" * 22)


def test_rate_limiter_window_slides():
    clock = FakeClock()
    limiter = RateLimiter(clock, limit=2, window=60.0)
    limiter.hit("10.0.0.5")
    limiter.hit("10.0.0.5")
    with pytest.raises(ApiError) as limited:
        limiter.hit("10.0.0.5")
    assert limited.value.code == "rate_limited"
    limiter.hit("10.0.0.6")  # per address
    clock.advance(61)
    limiter.hit("10.0.0.5")  # the old attempts left the window
    assert len(limiter.attempts["10.0.0.5"]) == 1


def test_rate_limiter_forgets_idle_addresses_when_it_grows():
    clock = FakeClock()
    limiter = RateLimiter(clock)
    for n in range(4096):
        limiter.hit(f"10.1.{n // 256}.{n % 256}")
    clock.advance(61)
    limiter.hit("192.0.2.200")  # the 4097th key: every idle one is dropped
    assert list(limiter.attempts) == ["192.0.2.200"]
    assert limiter.limit == ATTEMPTS_PER_MINUTE


def test_offers_are_one_use_and_expire():
    clock = FakeClock()
    pairing = Pairing(clock, offer_lifetime=300, request_lifetime=120)
    offer = pairing.new_offer()
    assert pairing.redeem(address="a", code=format_code(offer.code), offer=None) is offer
    with pytest.raises(ApiError, match="No pairing code"):
        pairing.redeem(address="a", code=offer.code, offer=None)
    second = pairing.new_offer()
    clock.advance(300)
    assert pairing.current_offer() is None and second.expires == clock.time()
    third = pairing.new_offer()
    with pytest.raises(ApiError, match="does not match"):
        pairing.redeem(address="a", code=None, offer="not-the-token")
    assert pairing.redeem(address="a", code=None, offer=third.token) is third


def test_answered_requests_are_forgotten_after_ten_minutes():
    clock = FakeClock()
    pairing = Pairing(clock, request_lifetime=120)
    kept = pairing.create_request(
        device_name="Alex’s Pixel", platform="android", confirm_code="X", transport="native"
    )
    pairing.finish(kept, "declined")
    assert pairing.finish(kept, "approved") is False  # exactly once
    waiting = pairing.create_request(
        device_name="Maya", platform="ios", confirm_code="Y", transport="browser"
    )
    clock.advance(120)
    assert pairing.sweep() == [waiting] and waiting.state == "expired"
    assert pairing.get(kept.pairing_id) is kept
    clock.advance(600)
    assert pairing.sweep() == []
    with pytest.raises(ApiError) as gone:
        pairing.get(kept.pairing_id)
    assert gone.value.code == "not_found"
    assert pairing.pending() == []


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "receiver.db")
    yield db
    db.close()


def guests_on(store: Store, clock: FakeClock) -> Guests:
    return Guests(store, clock, minutes=120, extend_minutes=30, idle_minutes=20)


def test_an_ended_invite_is_gone_after_a_restart_and_its_guests_with_it(store):
    clock = FakeClock()
    guests = guests_on(store, clock)
    invite = guests.open()
    guests.join(invite.token, "Jules")
    clock.advance(121 * 60)
    assert guests.current() is None and guests.expired()
    restarted = guests_on(store, clock)
    assert restarted.invite is None and store.guests() == []
    assert store.get("guest_invite") is None


def test_a_live_invite_survives_a_restart_with_a_new_token(store):
    clock = FakeClock()
    guests = guests_on(store, clock)
    invite = guests.open()
    guest, _ = guests.join(invite.token, "Jules")
    restarted = guests_on(store, clock)
    assert restarted.invite is not None and restarted.invite.token != invite.token
    assert restarted.invite.generation == invite.generation and [g["guest_id"] for g in store.guests()] == [
        guest["guest_id"]
    ]


def test_guest_limit(store):
    clock = FakeClock()
    guests = guests_on(store, clock)
    invite = guests.open()
    for n in range(MAX_GUESTS):
        guests.join(invite.token, f"Guest {n}")
    with pytest.raises(ApiError) as full:
        guests.join(invite.token, "One more")
    assert full.value.code == "rate_limited"


def test_guest_activity_is_saved_at_most_every_fifteen_seconds(store):
    clock = FakeClock()
    guests = guests_on(store, clock)
    invite = guests.open()
    joined, secret = guests.join(invite.token, "  Jules  ")
    assert joined["name"] == "Jules"
    clock.advance(10)
    assert guests.authenticate(secret)["last_seen"] == joined["last_seen"]
    clock.advance(10)
    seen = guests.authenticate(secret)
    assert seen["last_seen"] == clock.time() and store.guests()[0]["last_seen"] == clock.time()
    clock.advance(21 * 60)
    assert guests.authenticate(secret) is None and guests.idle() != []
    assert guests.authenticate("unknown") is None


def test_ending_keeps_the_generation_moving(store):
    clock = FakeClock()
    guests = guests_on(store, clock)
    first = guests.open()
    assert guests.open() is first  # showing the invite again does not rotate it
    extended = guests.extend()
    assert extended.expires == first.created + 150 * 60
    guests.end()
    with pytest.raises(ApiError):
        guests.extend()
    second = guests.open()
    assert second.generation == first.generation + 1 and second.token != first.token
    assert guests.public(None)["url"] is None
    assert guests.public("https://cast.home.example")["url"].startswith("https://cast.home.example/g#i=")
