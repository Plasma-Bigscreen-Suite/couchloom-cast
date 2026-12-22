"""The gateways at their edges: proxied addresses, unsized and empty bodies, browser token rotation."""

from __future__ import annotations

from couchloom_receiver.http import Gateway

from ..conftest import ORIGIN, fakes_of, pair
from .test_http import GOOD, bearer, cookie


async def test_the_proxy_is_trusted_for_the_last_hop_only(rx, aiohttp_client):
    rx.settings.set("browser.origin", ORIGIN)
    browser = await aiohttp_client(Gateway(rx, "browser").app())
    rx.guest_open()
    body = {"invite": rx.guests.current().token, "name": "Jules"}
    headers = {**GOOD, "X-Forwarded-For": "203.0.113.7, 10.0.0.9"}  # the client may send the first part
    assert (await browser.post("/api/v1/guest/join", json=body, headers=headers)).status == 200
    assert "guest:10.0.0.9" in rx.pairing.limiter.attempts
    assert "guest:203.0.113.7" not in rx.pairing.limiter.attempts


async def test_a_body_without_a_length_is_still_bounded(rx, aiohttp_client):
    native = await aiohttp_client(Gateway(rx, "native").app())

    async def chunks():
        for _ in range(rx.config.max_body // 1024 + 2):
            yield b" " * 1024

    response = await native.post("/api/v1/pair/start", data=chunks())
    assert response.status == 413
    assert (await response.json())["error"]["code"] == "too_large"


async def test_an_empty_body_is_an_empty_object(rx, aiohttp_client):
    native = await aiohttp_client(Gateway(rx, "native").app())
    response = await native.post("/api/v1/pair/start")
    error = (await response.json())["error"]
    assert response.status == 400 and error["code"] == "invalid_request"
    assert "device_name" in error["message"] or "is required" in error["message"]


async def test_a_browser_device_rotates_its_cookie(rx, aiohttp_client):
    rx.settings.set("browser.origin", ORIGIN)
    browser = await aiohttp_client(Gateway(rx, "browser").app())
    rx.pairing_offer()
    body = {
        "device_name": "Maya’s iPhone",
        "platform": "ios",
        "offer": rx.pairing.offer.token,
        "client_nonce": "n" * 20,
    }
    started = await (await browser.post("/api/v1/pair/start", json=body, headers=GOOD)).json()
    rx.pair_decide(started["pairing_id"], True)
    approved = await browser.get(f"/api/v1/pair/{started['pairing_id']}?wait=0", headers=GOOD)
    old = approved.headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
    csrf = (await (await browser.get("/api/v1/session", headers=cookie(old))).json())["csrf"]
    rotated = await browser.post("/api/v1/session/rotate", headers=cookie(old, csrf))
    assert rotated.status == 200 and (await rotated.json())["rotated"] is True
    raw = rotated.headers["Set-Cookie"]
    assert "HttpOnly" in raw and "SameSite=Strict" in raw and "token" not in await rotated.text()
    new = raw.split(";")[0].split("=", 1)[1]
    assert rx.authenticate(old, "browser") is None and rx.authenticate(new, "browser") is not None


async def test_events_socket_ignores_binary_and_refuses_non_objects(rx, aiohttp_client):
    native = await aiohttp_client(Gateway(rx, "native").app())
    _, token = await pair(rx)
    ws = await native.ws_connect("/api/v1/events", headers=bearer(token))
    assert (await ws.receive_json(timeout=2))["type"] == "snapshot"
    await ws.send_bytes(b"\x00\x01")  # ignored: no answer
    await ws.send_json([1, 2, 3])
    error = await ws.receive_json(timeout=2)
    assert error["type"] == "error" and error["error"]["message"] == "Messages are JSON objects"
    await ws.send_json({"type": "ping"})
    assert (await ws.receive_json(timeout=2)) == {"type": "pong"}  # the binary frame got no reply
    await ws.close()


async def test_a_transfer_piece_sent_in_parts_is_written_whole(rx, aiohttp_client):
    """A piece that reaches the TV in several network reads is not cut short (it used to be)."""
    native = await aiohttp_client(Gateway(rx, "native").app())
    _, token = await pair(rx)
    size = 3 * 65536
    created = await (
        await native.post(
            "/api/v1/transfers",
            json={"name": "beach.mp4", "size": size, "mime": "video/mp4"},
            headers=bearer(token),
        )
    ).json()

    async def parts():
        for n in range(3):
            yield bytes([n]) * 65536

    response = await native.put(
        f"/api/v1/transfers/{created['transfer_id']}?offset=0", data=parts(), headers=bearer(token)
    )
    written = await response.json()
    assert response.status == 200 and written["received"] == size and written["state"] == "ready"
    path = fakes_of(rx).transfers.root / f"{created['transfer_id']}.part"
    assert path.read_bytes() == b"\x00" * 65536 + b"\x01" * 65536 + b"\x02" * 65536
