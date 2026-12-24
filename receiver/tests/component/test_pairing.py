"""Pairing: offers, one-use codes, rotation, wrong tries, rate limits, approval, revocation, re-pair."""

from __future__ import annotations

import asyncio
import json
import stat

import pytest

from couchloom_receiver.pairing import ATTEMPTS_PER_MINUTE, bound_confirm_code
from couchloom_receiver.util import ApiError

from ..conftest import ORIGIN, cast, make_receiver, pair, settle

NONCE = "abcdefghijklmnopqrstuv"


def start(rx, code=None, offer=None, transport="native", address="10.0.0.5", name="Alex’s Pixel"):
    body = {"device_name": name, "platform": "android", "client_nonce": NONCE}
    body.update({"code": code} if code is not None else {"offer": offer})
    return rx.pair_start(body, address=address, transport=transport)


async def test_fresh_install_defaults(rx):
    snap = rx.snapshot(rx.owner())
    assert snap["settings"]["setup.done"] is False
    assert snap["settings"]["history.enabled"] is False
    assert snap["settings"]["airplay.enabled"] is False
    assert snap["settings"]["browser.origin"] is None
    assert snap["receiver"]["airplay"] == {
        "enabled": False,
        "reachable": False,
        "name": "Living Room TV",
        "access": "pin",
    }
    assert snap["devices"] == [] and snap["queue"]["items"] == [] and snap["now_playing"] is None
    assert snap["guest"]["invite"] is None and snap["pairing"]["offer"] is None and snap["history"] == []
    info = rx.info()
    assert info["pairing"] == "closed" and info["browser_origin"] is None and len(info["pin"]) == 43


async def test_offer_code_is_one_use_and_needs_approval(rx):
    offer = rx.pairing_offer()
    assert rx.info()["pairing"] == "available"
    code = offer["code"]
    assert len(code) == 9 and code[4] == "-"
    started = start(rx, code=code.lower().replace("-", " "))
    assert rx.info()["pairing"] == "closed"  # the code ended at once
    with pytest.raises(ApiError) as again:
        start(rx, code=code)
    assert again.value.code == "expired"
    # nothing is granted before Allow pairing
    state = await rx.pair_wait(started["pairing_id"], wait=0, transport="native")
    assert state == {"state": "pending"}
    owner = rx.snapshot(rx.owner())
    assert owner["surface"] == {"kind": "pairing_request", "id": started["pairing_id"]}
    assert owner["pairing"]["requests"][0]["confirm_code"] == started["confirm_code"]
    rx.pair_decide(started["pairing_id"], True)
    approved = await rx.pair_wait(started["pairing_id"], wait=0, transport="native")
    assert approved["state"] == "approved" and len(approved["token"]) > 30
    # the token is handed out once
    again_state = await rx.pair_wait(started["pairing_id"], wait=0, transport="native")
    assert "token" not in again_state and again_state["state"] == "approved"
    principal = rx.authenticate(approved["token"], "native")
    assert principal.role == "device" and principal.permissions["interrupt"] == "ask"
    assert principal.permissions["wake"] is False
    assert rx.authenticate(approved["token"], "browser") is None  # a native token is not a cookie
    assert rx.snapshot(rx.owner())["surface"] is None


async def test_qr_offer_token_and_confirm_codes(rx):
    rx.pairing_offer()
    offer = rx.pairing.offer
    started = start(rx, offer=offer.token)
    assert started["confirm_code"] == f"{offer.code[:4]}-{offer.code[4:]}"  # QR carries the pin already
    rx.pairing_offer()
    typed = rx.pairing.offer
    started = start(rx, code=typed.code)
    assert started["confirm_code"] == bound_confirm_code(typed.code, rx.identity.pin, NONCE)
    # a relay with another certificate sees another pin, so the phone shows another code
    assert bound_confirm_code(typed.code, "x" * 43, NONCE) != started["confirm_code"]
    rx.settings.set("browser.origin", ORIGIN)
    rx.pairing_offer()
    browser = rx.pairing.offer
    assert (
        start(rx, code=browser.code, transport="browser")["confirm_code"]
        == f"{browser.code[:4]}-{browser.code[4:]}"
    )


@pytest.mark.parametrize(
    ("config", "origin", "base"),
    [
        ({}, None, "https://couchloom-cast.local:8771"),
        ({"native_port": 9443}, None, "https://couchloom-cast.local:9443"),
        ({"native_port": 9443}, ORIGIN, ORIGIN),  # the browser address has a port of its own
    ],
)
async def test_qr_names_the_configured_native_port(paths, config, origin, base):
    receiver, _ = make_receiver(paths, **config)
    await receiver.start()
    try:
        receiver.settings.set("browser.origin", origin)
        assert receiver.pairing_offer()["qr"].split("/pair#")[0] == base
        shown = receiver.snapshot(receiver.owner())["pairing"]["offer"]  # what the TV app draws
        assert shown["qr"].split("/pair#")[0] == base
    finally:
        await receiver.stop()


async def test_new_code_invalidates_previous(rx):
    first = rx.pairing_offer()["code"]
    second = rx.pairing_offer()["code"]
    with pytest.raises(ApiError) as error:
        start(rx, code=first if first != second else "2222-2222")
    assert error.value.code in ("forbidden",)
    start(rx, code=second)


async def test_five_wrong_tries_withdraw_the_offer(rx):
    real = rx.pairing_offer()["code"]
    wrong = "2222-2222" if real != "2222-2222" else "3333-3333"
    for _ in range(4):
        with pytest.raises(ApiError) as error:
            start(rx, code=wrong)
        assert error.value.code == "forbidden"
    with pytest.raises(ApiError) as error:
        start(rx, code=wrong)
    assert error.value.code == "expired"
    with pytest.raises(ApiError) as error:
        start(rx, code=real)
    assert error.value.code == "expired"


async def test_rate_limit_per_address(rx):
    rx.pairing_offer()
    for _ in range(ATTEMPTS_PER_MINUTE):
        with pytest.raises(ApiError):
            start(rx, code="garbage", address="10.0.0.66")
        rx.pairing.offer.failures = 0  # keep the offer alive to reach the limiter
    with pytest.raises(ApiError) as error:
        start(rx, code="garbage", address="10.0.0.66")
    assert error.value.code == "rate_limited"
    real = rx.pairing.offer.code
    start(rx, code=real, address="10.0.0.67")  # another address is unaffected


async def test_offer_expires(rx):
    rx.config.offer_lifetime = 0.05
    rx.pairing.offer_lifetime = 0.05
    code = rx.pairing_offer()["code"]
    await asyncio.sleep(0.15)
    assert rx.snapshot(rx.owner())["pairing"]["offer"] is None
    with pytest.raises(ApiError) as error:
        start(rx, code=code)
    assert error.value.code == "expired"


async def test_decline_timeout_and_cancel(rx):
    rx.pairing.request_lifetime = 0.1
    started = start(rx, code=rx.pairing_offer()["code"])
    rx.pair_decide(started["pairing_id"], False)
    assert (await rx.pair_wait(started["pairing_id"], wait=0, transport="native"))["state"] == "declined"
    with pytest.raises(ApiError) as error:
        rx.pair_decide(started["pairing_id"], True)
    assert error.value.code == "conflict"
    timed = start(rx, code=rx.pairing_offer()["code"])
    result = await rx.pair_wait(timed["pairing_id"], wait=5, transport="native")
    assert result["state"] == "expired"  # no automatic grant on timeout
    assert rx.store.devices() == []
    canceled = start(rx, code=rx.pairing_offer()["code"])
    assert rx.pair_cancel(canceled["pairing_id"]) == {"state": "canceled"}
    with pytest.raises(ApiError):
        rx.pair_decide(canceled["pairing_id"], True)
    with pytest.raises(ApiError) as error:
        await rx.pair_wait(canceled["pairing_id"], wait=0, transport="browser")
    assert error.value.code == "forbidden"
    with pytest.raises(ApiError):
        await rx.pair_wait("p-unknown", wait=0, transport="native")


async def test_long_poll_wakes_on_decision(rx):
    started = start(rx, code=rx.pairing_offer()["code"])
    waiter = asyncio.ensure_future(rx.pair_wait(started["pairing_id"], wait=5, transport="native"))
    await asyncio.sleep(0.05)
    assert not waiter.done()
    rx.pair_decide(started["pairing_id"], True)
    result = await asyncio.wait_for(waiter, 1)
    assert result["state"] == "approved" and result["token"]


async def test_tokens_are_hashed_in_a_private_store(rx):
    _, token = await pair(rx)
    db = rx.paths.state_dir / "receiver.db"
    assert stat.S_IMODE(db.stat().st_mode) == 0o600
    assert token.encode() not in db.read_bytes()
    for name in ("identity.key.pem", "secret", "tv.json"):
        assert stat.S_IMODE((rx.paths.state_dir / name).stat().st_mode) == 0o600


async def test_revocation_is_immediate_on_open_sockets(rx):
    principal, token = await pair(rx)
    sub, snapshot = rx.subscribe(principal, "ws")
    assert snapshot["you"]["id"] == principal.id
    rx.revoke(principal.id)
    assert rx.authenticate(token, "native") is None
    messages = []
    while not sub.queue.empty():
        messages.append(sub.queue.get_nowait())
    assert {"type": "event", "revision": rx.revision, "event": "revoked", "data": {"reason": "revoked"}} in [
        {**m, "revision": rx.revision} for m in messages if m
    ]
    assert messages[-1] is None and sub.closed
    with pytest.raises(ApiError):
        rx.revoke(principal.id)


async def test_revocation_mid_session_cancels_pending_ask(rx):
    alex, _ = await pair(rx)
    maya, _ = await pair(rx, "Maya’s iPhone")
    rx.set_permission(rx.owner(), alex.id, "interrupt", "play_now")
    alex.permissions["interrupt"] = "play_now"
    await cast(rx, alex)
    await settle(rx)
    asked = await cast(rx, maya, url="https://youtu.be/COASTBYRAIL")
    assert asked["status"] == "awaiting_approval"
    rx.revoke(maya.id)
    assert rx.command_status(rx.owner(), asked["command_id"])["status"] == "canceled"
    assert rx.requests == {}


async def test_token_rotation(rx):
    principal, token = await pair(rx)
    sub, _ = rx.subscribe(principal, "ws")
    new = rx.rotate_token(principal)
    assert rx.authenticate(token, "native") is None
    assert rx.authenticate(new, "native").id == principal.id
    assert sub.closed and sub.close_reason == "token_rotated"


async def test_identity_rotation_requires_explicit_repair(rx):
    _native, native_token = await pair(rx)
    rx.settings.set("browser.origin", ORIGIN)
    _browser, browser_token = await pair(rx, "Maya’s iPhone", transport="browser", platform="ios")
    old_pin, old_id = rx.identity.pin, rx.identity.tv_id
    renewed = rx.identity_renew()
    assert renewed["pin"] == old_pin  # renewal keeps the key and every pairing
    assert rx.authenticate(native_token, "native") is not None
    rotated = rx.identity_rotate()
    assert rotated["pin"] != old_pin and rx.identity.tv_id == old_id
    assert rx.authenticate(native_token, "native") is None  # must pair again explicitly
    assert rx.authenticate(browser_token, "browser") is not None  # web PKI is unaffected
    meta = json.loads((rx.paths.state_dir / "tv.json").read_text())
    assert meta["generation"] == 2


async def test_device_cannot_change_its_own_permissions(rx):
    principal, _ = await pair(rx)
    with pytest.raises(ApiError) as error:
        rx.set_permission(principal, principal.id, "interrupt", "play_now")
    assert error.value.code == "forbidden"
    with pytest.raises(ApiError):
        rx.set_permission(rx.owner(), "unknown", "wake", True)
    with pytest.raises(Exception):  # noqa: B017 - a schema error
        rx.set_permission(rx.owner(), principal.id, "interrupt", "always")
    sub, _ = rx.subscribe(principal, "ws")
    rx.set_permission(rx.owner(), principal.id, "remote", False)
    assert sub.principal.permissions["remote"] is False
    events = [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
    assert any(e["event"] == "permissions" and e["data"]["permissions"]["remote"] is False for e in events)


async def test_device_limit(rx, monkeypatch):
    import couchloom_receiver.core as core

    monkeypatch.setattr(core, "MAX_DEVICES", 1)
    await pair(rx)
    code = rx.pairing_offer()["code"]
    with pytest.raises(ApiError) as error:
        start(rx, code=code)
    assert error.value.code == "conflict"


async def test_sign_out_and_private_session(rx):
    principal, token = await pair(rx)
    assert rx.set_private(principal, True) == {"private": True}
    assert rx.authenticate(token, "native").private_session is True
    info = rx.session_info(rx.authenticate(token, "native"))
    assert info["role"] == "device" and info["device_id"] == principal.id and info["csrf"]
    rx.sign_out(principal)
    assert rx.authenticate(token, "native") is None
    with pytest.raises(ApiError):
        rx.set_private(principal, True)
    with pytest.raises(ApiError):
        rx.rotate_token(principal)
    with pytest.raises(ApiError):
        rx.set_private(rx.owner(), True)


async def test_pending_pairing_limit(rx):
    for _ in range(8):
        start(rx, code=rx.pairing_offer()["code"])
    with pytest.raises(ApiError) as error:
        start(rx, code=rx.pairing_offer()["code"])
    assert error.value.code == "rate_limited"
    rx.pairing_cancel_offer()
    assert rx.pairing.offer is None
