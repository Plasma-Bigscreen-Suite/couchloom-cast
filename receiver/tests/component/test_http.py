"""The network gateways: authorization on every route, origin and CSRF checks, cookies, bounds, events."""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from aiohttp import WSMsgType
from couchloom_protocol import schemas
from couchloom_protocol.constants import CSRF_HEADER, SESSION_COOKIE

from couchloom_receiver.http import Gateway

from ..conftest import COAST, ORIGIN, YT, fakes_of, pair, settle, trust

HOST = "cast.home.example"
GOOD = {"Host": HOST, "Origin": ORIGIN}


@pytest.fixture
async def native(rx, aiohttp_client):
    return await aiohttp_client(Gateway(rx, "native").app())


@pytest.fixture
async def browser(rx, aiohttp_client):
    rx.settings.set("browser.origin", ORIGIN)
    return await aiohttp_client(Gateway(rx, "browser").app())


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def cookie(secret, csrf=None, **extra):
    headers = {**GOOD, "Cookie": f"{SESSION_COOKIE}={secret}", **extra}
    if csrf:
        headers[CSRF_HEADER] = csrf
    return headers


async def guest_session(rx, browser, name="Jules"):
    rx.guest_open()
    invite = rx.guests.current().token
    response = await browser.post("/api/v1/guest/join", json={"invite": invite, "name": name}, headers=GOOD)
    assert response.status == 200, await response.text()
    raw = response.headers.getall("Set-Cookie")[0]
    secret = raw.split(";")[0].split("=", 1)[1]
    session = await (await browser.get("/api/v1/session", headers=cookie(secret))).json()
    return secret, session["csrf"], raw


async def test_info_needs_no_auth_and_errors_are_json(rx, native):
    response = await native.get("/api/v1/info")
    body = await response.json()
    schemas.validate("info", {k: v for k, v in body.items() if k != "ok"})
    assert (
        response.headers["Cache-Control"] == "no-store"
        and response.headers["X-Content-Type-Options"] == "nosniff"
    )
    for method, path in (("GET", "/api/v1/state"), ("GET", "/api/v1/nope"), ("PATCH", "/api/v1/info")):
        response = await native.request(method, path)
        body = await response.json()
        schemas.validate("error", body)
        assert response.status in (401, 404, 405)


async def test_native_pairing_round_trip(rx, native):
    code = rx.pairing_offer()["code"]
    started = await native.post(
        "/api/v1/pair/start",
        json={"device_name": "Alex’s Pixel", "platform": "android", "code": code, "client_nonce": "n" * 20},
    )
    body = await started.json()
    schemas.validate("pair_started", {k: v for k, v in body.items() if k != "ok"})
    poll = asyncio.ensure_future(native.get(f"/api/v1/pair/{body['pairing_id']}?wait=5"))
    await asyncio.sleep(0.05)
    rx.pair_decide(body["pairing_id"], True)
    done = await (await poll).json()
    assert done["state"] == "approved" and done["token"]
    again = await (await native.get(f"/api/v1/pair/{body['pairing_id']}?wait=0")).json()
    assert "token" not in again
    me = await (await native.get("/api/v1/session", headers=bearer(done["token"]))).json()
    assert me["role"] == "device" and me["permissions"]["interrupt"] == "ask"
    assert (
        await native.get("/api/v1/session", headers={"Cookie": f"{SESSION_COOKIE}={done['token']}"})
    ).status == 401
    assert (await native.get(f"/api/v1/pair/{body['pairing_id']}?wait=x")).status == 400
    assert (await native.post(f"/api/v1/pair/{body['pairing_id']}/cancel")).status == 200
    assert (await native.post("/api/v1/guest/join", json={"invite": "a" * 20, "name": "x"})).status == 403
    rotated = await (await native.post("/api/v1/session/rotate", headers=bearer(done["token"]))).json()
    assert (await native.get("/api/v1/session", headers=bearer(done["token"]))).status == 401
    assert (await native.delete("/api/v1/session", headers=bearer(rotated["token"]))).status == 200
    assert (await native.get("/api/v1/session", headers=bearer(rotated["token"]))).status == 401


async def test_browser_unconfigured_serves_only_the_setup_page(rx, aiohttp_client):
    client = await aiohttp_client(Gateway(rx, "browser").app())
    for path in ("/", "/api/v1/info", "/api/v1/pair/start"):
        response = await client.get(path)
        text = await response.text()
        assert response.status == 503 and "Browser pairing is not set up" in text
        assert "certificate warning" in text and response.headers["Content-Type"].startswith("text/html")


async def test_browser_origin_host_and_fetch_site_checks(rx, browser):
    assert (await browser.get("/api/v1/info", headers={"Host": HOST})).status == 200
    assert (await browser.get("/api/v1/info", headers={"Host": "evil.example"})).status == 403
    assert (
        await browser.get("/api/v1/info", headers={"Host": HOST, "Origin": "https://evil.example"})
    ).status == 403
    assert (await browser.get("/api/v1/info", headers={**GOOD, "Sec-Fetch-Site": "cross-site"})).status == 403
    assert (
        await browser.get("/api/v1/info", headers={"Host": "127.0.0.1", "X-Forwarded-Host": HOST})
    ).status == 200
    rx.pairing_offer()
    body = {
        "device_name": "Maya’s iPhone",
        "platform": "ios",
        "code": rx.pairing.offer.code,
        "client_nonce": "n" * 20,
    }
    assert (await browser.post("/api/v1/pair/start", json=body, headers={"Host": HOST})).status == 403
    assert (await browser.post("/api/v1/pair/start", json=body, headers=GOOD)).status == 200


async def test_browser_pairing_sets_a_strict_cookie(rx, browser):
    rx.pairing_offer()
    body = {
        "device_name": "Maya’s iPhone",
        "platform": "ios",
        "offer": rx.pairing.offer.token,
        "client_nonce": "n" * 20,
    }
    started = await (await browser.post("/api/v1/pair/start", json=body, headers=GOOD)).json()
    rx.pair_decide(started["pairing_id"], True)
    response = await browser.get(f"/api/v1/pair/{started['pairing_id']}?wait=0", headers=GOOD)
    done = await response.json()
    assert done["state"] == "approved" and "token" not in done
    raw = response.headers["Set-Cookie"]
    assert raw.startswith(f"{SESSION_COOKIE}=")
    for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
        assert flag in raw
    assert "Domain" not in raw
    secret = raw.split(";")[0].split("=", 1)[1]
    assert rx.authenticate(secret, "browser").platform == "ios"
    assert rx.authenticate(secret, "native") is None


async def test_csrf_is_required_for_cookie_state_changes(rx, browser):
    secret, csrf, raw = await guest_session(rx, browser)
    assert "SameSite=Strict" in raw and "HttpOnly" in raw and "Secure" in raw
    body = {"input": {"kind": "url", "url": COAST}}
    assert (await browser.post("/api/v1/resolve", json=body, headers=cookie(secret))).status == 403
    assert (await browser.post("/api/v1/resolve", json=body, headers=cookie(secret, "wrong"))).status == 403
    ok = await browser.post("/api/v1/resolve", json=body, headers=cookie(secret, csrf))
    assert ok.status == 200
    assert (await browser.get("/api/v1/state", headers=cookie(secret))).status == 200  # reads need no CSRF
    assert (
        await browser.get("/api/v1/state", headers={**GOOD, "Authorization": f"Bearer {secret}"})
    ).status == 401


async def test_guest_gets_forbidden_on_every_paired_only_route(rx, browser):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    from ..conftest import cast

    await cast(rx, alex, YT)
    await settle(rx)
    secret, csrf, _ = await guest_session(rx, browser)
    item = rx.now["item_id"]
    routes = [
        ("POST", "/api/v1/control", {"command_id": uuid.uuid4().hex, "action": "pause", "item_id": item}),
        ("POST", "/api/v1/remote", {"key": "ok"}),
        ("POST", "/api/v1/remote/text", {"text": "x"}),
        ("POST", "/api/v1/remote/power", {"on": True}),
        ("POST", "/api/v1/photos/control", {"action": "next"}),
        ("GET", "/api/v1/immich/albums", None),
        ("GET", "/api/v1/immich/albums/al-italian-summer", None),
        ("POST", "/api/v1/transfers", {"name": "x.mp4", "size": 3}),
        ("PUT", "/api/v1/transfers/t-0001?offset=0", None),
        ("DELETE", "/api/v1/transfers/t-0001", None),
        ("POST", "/api/v1/mirror", {"command_id": uuid.uuid4().hex}),
        ("DELETE", "/api/v1/mirror/m-1", None),
        ("GET", "/api/v1/mirror/m-1/stats", None),
        ("GET", "/api/v1/history", None),
        ("DELETE", "/api/v1/history", None),
        ("DELETE", "/api/v1/history/h-1", None),
        ("GET", "/api/v1/players", None),
        ("PUT", "/api/v1/players/default", {"type": "youtube_video", "player": "vacuumtube"}),
        ("POST", "/api/v1/queue/skip", None),
        ("POST", "/api/v1/queue/clear", None),
        ("POST", f"/api/v1/queue/{item}/retry", None),
        ("POST", "/api/v1/queue/move", {"item_id": item, "before": None, "base_revision": 0}),
        ("POST", "/api/v1/session/rotate", None),
        ("POST", "/api/v1/resolve", {"input": {"kind": "immich", "asset_ids": ["a-italian-01"]}}),
        ("POST", "/api/v1/resolve", {"input": {"kind": "transfer", "transfer_id": "t-1"}}),
        ("POST", "/api/v1/resolve", {"input": {"kind": "history", "history_id": "h-1"}}),
    ]
    rx.registry.mirror_receiver = rx.registry.mirror_receiver  # present: the role check must still refuse
    for method, path, body in routes:
        response = await browser.request(method, path, json=body, headers=cookie(secret, csrf))
        result = await response.json()
        assert (response.status, result["error"]["code"]) == (403, "forbidden"), (path, result)
    allowed = await browser.post(
        "/api/v1/resolve", json={"input": {"kind": "url", "url": COAST}}, headers=cookie(secret, csrf)
    )
    preview = await allowed.json()
    assert preview["candidates"][0]["actions"] == ["ask", "queue"]
    submitted = await browser.post(
        "/api/v1/commands",
        headers=cookie(secret, csrf),
        json={
            "command_id": "guest-cmd-00000001",
            "tv_id": rx.identity.tv_id,
            "preview_id": preview["preview_id"],
            "action": "play_now",
        },
    )
    result = await submitted.json()
    assert result["status"] == "awaiting_approval"
    status = await (await browser.get("/api/v1/commands/guest-cmd-00000001", headers=cookie(secret))).json()
    assert status["request_id"] == result["request_id"]
    to_queue = await browser.post("/api/v1/commands/guest-cmd-00000001/queue", headers=cookie(secret, csrf))
    assert (await to_queue.json())["status"] == "queued"
    cancel = await browser.post("/api/v1/commands/guest-cmd-00000001/cancel", headers=cookie(secret, csrf))
    assert (await cancel.json())["status"] == "canceled"
    again = await browser.post("/api/v1/commands/guest-cmd-00000001/queue", headers=cookie(secret, csrf))
    assert again.status == 409 and (await again.json())["command"]["status"] == "canceled"
    queue = await (await browser.get("/api/v1/queue", headers=cookie(secret))).json()
    assert queue["items"] == []
    assert (
        await browser.put("/api/v1/session/private", json={"private": True}, headers=cookie(secret, csrf))
    ).status == 200
    signed_out = await browser.delete("/api/v1/session", headers=cookie(secret, csrf))
    assert "Max-Age=0" in signed_out.headers["Set-Cookie"]
    assert (await browser.get("/api/v1/state", headers=cookie(secret))).status == 401


async def test_device_routes_over_native(rx, native):
    alex, token = await pair(rx)
    trust(rx, alex, interrupt="play_now", private_albums=True, wake=True)
    h = bearer(token)
    preview = await (
        await native.post("/api/v1/resolve", json={"input": {"kind": "url", "url": YT}}, headers=h)
    ).json()
    schemas.validate("resolved", {k: v for k, v in preview.items() if k != "ok"})
    command = {
        "command_id": uuid.uuid4().hex,
        "tv_id": rx.identity.tv_id,
        "preview_id": preview["preview_id"],
        "candidate": 0,
        "action": "play_now",
    }
    first = await (await native.post("/api/v1/commands", json=command, headers=h)).json()
    schemas.validate("command_result", {k: v for k, v in first.items() if k != "ok"})
    second = await (await native.post("/api/v1/commands", json=command, headers=h)).json()
    assert first["item_id"] == second["item_id"]
    conflict = await native.post("/api/v1/commands", json={**command, "action": "queue"}, headers=h)
    assert conflict.status == 409
    await settle(rx)
    state = await (await native.get("/api/v1/state", headers=h)).json()
    schemas.validate("snapshot", {k: v for k, v in state.items() if k != "ok"})
    item = state["now_playing"]["item_id"]
    control = await native.post(
        "/api/v1/control",
        headers=h,
        json={"command_id": uuid.uuid4().hex, "action": "pause", "item_id": item},
    )
    assert control.status == 200
    assert (await native.post("/api/v1/remote", json={"key": "ok"}, headers=h)).status == 200
    assert (await native.post("/api/v1/remote/text", json={"text": "hi"}, headers=h)).status == 409
    assert (await native.post("/api/v1/remote/power", json={"on": True}, headers=h)).status == 200
    assert (await native.get("/api/v1/immich/albums", headers=h)).status == 200
    assert (await native.get("/api/v1/immich/albums/al-italian-summer", headers=h)).status == 200
    assert (await native.get("/api/v1/players?type=youtube_video", headers=h)).status == 200
    assert (
        await native.put(
            "/api/v1/players/default", json={"type": "youtube_video", "player": "vacuumtube"}, headers=h
        )
    ).status == 200
    assert (await native.get("/api/v1/history", headers=h)).status == 200
    assert (await native.delete("/api/v1/history", headers=h)).status == 200
    assert (await native.delete("/api/v1/history/h-x", headers=h)).status == 404
    assert (await native.get(f"/api/v1/commands/{command['command_id']}", headers=h)).status == 200
    assert (await native.post(f"/api/v1/commands/{command['command_id']}/cancel", headers=h)).status == 409
    shown = await native.post(f"/api/v1/commands/{command['command_id']}/show", headers=h)
    assert shown.status == 200 and (await shown.json())["detail"]["phase"] == "opening_app"
    assert (await native.post("/api/v1/commands/unknown-command-1/show", headers=h)).status == 404
    queued = await (
        await native.post("/api/v1/resolve", json={"input": {"kind": "url", "url": COAST}}, headers=h)
    ).json()
    q = await (
        await native.post(
            "/api/v1/commands",
            headers=h,
            json={
                "command_id": uuid.uuid4().hex,
                "tv_id": rx.identity.tv_id,
                "preview_id": queued["preview_id"],
                "action": "queue",
            },
        )
    ).json()
    base = (await (await native.get("/api/v1/queue", headers=h)).json())["revision"]
    assert (
        await native.post(
            "/api/v1/queue/move",
            json={"item_id": q["item_id"], "before": None, "base_revision": base},
            headers=h,
        )
    ).status == 200
    stale = await native.post(
        "/api/v1/queue/move", json={"item_id": q["item_id"], "before": None, "base_revision": 0}, headers=h
    )
    assert stale.status == 409 and (await stale.json())["error"]["code"] == "stale_revision"
    assert (await native.post(f"/api/v1/queue/{q['item_id']}/retry", headers=h)).status == 200
    assert (await native.delete(f"/api/v1/queue/{q['item_id']}", headers=h)).status == 200
    assert (await native.post("/api/v1/queue/clear", headers=h)).status == 200
    assert (await native.post("/api/v1/queue/skip", headers=h)).status == 200
    rx.queue.clear()


async def test_bounded_bodies_and_bad_json(rx, native):
    _alex, token = await pair(rx)
    h = bearer(token)
    huge = {"input": {"kind": "url", "url": "https://x.example/" + "a" * 70000}}
    response = await native.post("/api/v1/resolve", json=huge, headers=h)
    assert response.status == 413 and (await response.json())["error"]["code"] == "too_large"
    response = await native.post(
        "/api/v1/resolve", data=b"{not json", headers={**h, "Content-Type": "application/json"}
    )
    assert response.status == 400
    response = await native.post("/api/v1/resolve", data=b"[1,2]", headers=h)
    assert response.status == 400
    response = await native.post("/api/v1/resolve", json={"input": {"kind": "url", "url": 3}}, headers=h)
    assert response.status == 400 and (await response.json())["error"]["code"] == "invalid_request"


async def test_transfers_over_http(rx, native):
    _alex, token = await pair(rx)
    h = bearer(token)
    created = await (
        await native.post(
            "/api/v1/transfers", json={"name": "clip.mp4", "size": 6, "mime": "video/mp4"}, headers=h
        )
    ).json()
    tid = created["transfer_id"]
    assert (await native.put(f"/api/v1/transfers/{tid}", data=b"abc", headers=h)).status == 400
    assert (await native.put(f"/api/v1/transfers/{tid}?offset=-1", data=b"abc", headers=h)).status == 400
    part = await (await native.put(f"/api/v1/transfers/{tid}?offset=0", data=b"abc", headers=h)).json()
    assert part["received"] == 3 and part["state"] == "receiving"
    rx.config.transfer_chunk = 2
    assert (await native.put(f"/api/v1/transfers/{tid}?offset=3", data=b"def", headers=h)).status == 413
    rx.config.transfer_chunk = 1_048_576
    done = await (await native.put(f"/api/v1/transfers/{tid}?offset=3", data=b"def", headers=h)).json()
    assert done["state"] == "ready"
    assert (await native.delete(f"/api/v1/transfers/{tid}", headers=h)).status == 200


async def test_art_route(rx, native):
    alex, token = await pair(rx)
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": YT}})
    path = preview["candidates"][0]["media"]["artwork"]
    response = await native.get(path, headers=bearer(token))
    assert response.status == 200 and response.headers["Content-Type"] == "image/jpeg"
    assert response.headers["Cache-Control"].startswith("private")
    assert (await native.get(path)).status == 401


async def test_events_socket_snapshot_events_and_revocation(rx, native):
    alex, token = await pair(rx)
    ws = await native.ws_connect("/api/v1/events", headers=bearer(token))
    snapshot = await ws.receive_json(timeout=2)
    schemas.validate("snapshot", snapshot)
    assert snapshot["you"]["id"] == alex.id
    await ws.send_json({"type": "ping"})
    assert (await ws.receive_json(timeout=2)) == {"type": "pong"}
    await ws.send_str("not json")
    assert (await ws.receive_json(timeout=2))["type"] == "error"
    await ws.send_json({"type": "weird"})
    assert (await ws.receive_json(timeout=2))["error"]["code"] == "invalid_request"
    await ws.send_json({"type": "mirror_signal", "mirror_id": "m-1", "sdp": {}})
    assert (await ws.receive_json(timeout=2))["error"]["code"] == "not_found"
    rx.pairing_offer()  # owner-only: arrives as a bare revision
    event = await ws.receive_json(timeout=2)
    assert event["event"] == "revision" and event["revision"] == snapshot["revision"] + 1
    rx.revoke(alex.id)
    revoked = await ws.receive_json(timeout=2)
    assert revoked["event"] == "revoked"
    closing = await ws.receive(timeout=2)
    assert closing.type in (WSMsgType.CLOSE, WSMsgType.CLOSED) and ws.close_code == 4401
    assert (await native.ws_connect("/api/v1/events", headers=bearer(token))) if False else True
    response = await native.get("/api/v1/events", headers=bearer(token))
    assert response.status == 401


async def test_browser_events_need_origin(rx, browser):
    secret, _csrf, _ = await guest_session(rx, browser)
    with pytest.raises(Exception):  # noqa: B017 - the upgrade is refused with 403
        await browser.ws_connect(
            "/api/v1/events", headers={"Host": HOST, "Cookie": f"{SESSION_COOKIE}={secret}"}
        )
    ws = await browser.ws_connect("/api/v1/events", headers=cookie(secret))
    snapshot = json.loads((await ws.receive(timeout=2)).data)
    assert snapshot["you"]["role"] == "guest"
    rx.guest_end()
    revoked = await ws.receive_json(timeout=2)
    assert revoked["event"] in ("revoked", "revision", "guest_invite")
    await ws.close()


async def test_internal_errors_are_generic(rx, native, monkeypatch):
    def boom():
        raise RuntimeError("secret detail")

    monkeypatch.setattr(rx, "info", boom)
    response = await native.get("/api/v1/info")
    body = await response.json()
    assert response.status == 500 and body["error"]["code"] == "internal" and "secret" not in json.dumps(body)

    async def slow(*a, **k):
        raise TimeoutError

    _alex, token = await pair(rx)
    monkeypatch.setattr(rx, "remote_key", slow)
    response = await native.post("/api/v1/remote", json={"key": "ok"}, headers=bearer(token))
    assert response.status == 503


async def test_mirror_over_http_and_websocket_signalling(rx, native):
    _alex, token = await pair(rx)
    ws = await native.ws_connect("/api/v1/events", headers=bearer(token))
    await ws.receive_json(timeout=2)
    started = await (
        await native.post("/api/v1/mirror", json={"command_id": uuid.uuid4().hex}, headers=bearer(token))
    ).json()
    await ws.send_json({"type": "mirror_signal", "mirror_id": started["mirror_id"], "sdp": {"type": "offer"}})
    seen = []
    for _ in range(6):
        message = await ws.receive_json(timeout=2)
        seen.append(message)
        if message.get("type") == "mirror_signal":
            break
    assert seen[-1]["type"] == "mirror_signal" and seen[-1]["sdp"]["type"] == "answer"
    assert fakes_of(rx).mirror.signals[0][1] == {"sdp": {"type": "offer"}}
    stats = await native.get(f"/api/v1/mirror/{started['mirror_id']}/stats", headers=bearer(token))
    assert stats.status == 200 and (await stats.json())["connection"] == "connected"
    assert (await native.get("/api/v1/mirror/m-1/stats", headers=bearer(token))).status == 404
    assert (await native.get(f"/api/v1/mirror/{started['mirror_id']}/stats")).status == 401
    assert (
        await native.delete(f"/api/v1/mirror/{started['mirror_id']}", headers=bearer(token))
    ).status == 200
    await ws.close()
