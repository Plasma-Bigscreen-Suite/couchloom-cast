"""Browser access: the test through a real HTTPS proxy with each fault, the LAN upstream's
protections, turning it off, and who may set it up from a phone."""

from __future__ import annotations

import asyncio
import logging
import socket
import sys

import aiohttp
import pytest
from aiohttp import web
from couchloom_protocol import schemas

from couchloom_receiver.browser_access import STEPS
from couchloom_receiver.http import Gateway
from couchloom_receiver.util import ApiError

from ..browser_proxy import HOST, ReverseProxy, own_address
from ..conftest import ORIGIN, guest, make_receiver, pair, settle, trust


@pytest.fixture
async def tv(paths, site):
    """A receiver with its loopback upstream listening and the LAN one ready to open."""
    (site / "index.html").write_text("<!doctype html><title>Couchloom Cast</title>")
    receiver, _ = make_receiver(paths, web_root=str(site), browser_lan_port=0)
    await receiver.start()
    runner = web.AppRunner(Gateway(receiver, "browser").app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    receiver.browser.loopback_port = runner.addresses[0][1]
    receiver.browser.lan_tls = receiver.identity.ssl_context()
    receiver.browser.make_lan_app = Gateway(receiver, "browser", lan=True).app
    receiver.browser.step_timeout = 1.0
    yield receiver
    await runner.cleanup()
    await receiver.stop()


@pytest.fixture
async def proxied(tv, tmp_path):
    """Start a proxy in front of the TV and set the TV's address to it."""
    running = []

    async def start(fault: str = "", lan: bool = False, **dates) -> ReverseProxy:
        proxy = ReverseProxy(tmp_path, fault, **dates)
        await proxy.start()
        running.append(proxy)

        async def resolve(host, port):
            assert host == HOST
            return [own_address()]

        tv.browser.resolve = resolve
        tv.browser.client_tls = proxy.trusted
        await tv.settings_set("browser.origin", proxy.origin)
        if lan:
            await tv.settings_set("browser.proxy_address", own_address())
            proxy.secret = tv.browser.secret
        proxy.upstream = tv.browser.upstream_url()
        return proxy

    yield start
    for proxy in running:
        await proxy.stop()


def steps(check):
    schemas.validate("browser_check", check)
    assert [s["id"] for s in check["steps"]] == list(STEPS)
    return {s["id"]: (s["state"], s["reason"]) for s in check["steps"]}


@pytest.mark.parametrize("lan", [False, True], ids=["on-this-tv", "on-another-machine"])
async def test_a_working_proxy_passes_every_step(tv, proxied, lan):
    await proxied(lan=lan)
    check = await tv.browser.test()
    assert check["ok"] and check["reason"] is None
    assert set(steps(check).values()) == {("pass", None)}
    view = tv.browser.view()
    schemas.validate("browser", view)
    assert view["state"] == "set_up" and view["upstream"]["place"] == ("lan" if lan else "tv")
    assert view["upstream"]["listening"] and view["last"] == check and not view["checking"]


@pytest.mark.parametrize(
    "fault, step, reason",
    [
        ("plain", "certificate", "tls"),
        ("name", "certificate", "cert_name"),
        ("elsewhere", "receiver", "other_site"),
        ("huge", "receiver", "other_site"),
        ("redirect", "receiver", "redirect"),
        ("sign_in", "receiver", "blocked"),
        ("hang", "receiver", "no_answer"),
        ("host", "headers", "host_header"),
        ("origin", "headers", "origin_header"),
        ("cookies", "cookies", "cookie_dropped"),
        ("cookie_in", "cookies", "cookie_dropped"),
        ("weak_cookies", "cookies", "cookie_changed"),
        ("websocket", "websocket", "websocket_blocked"),
        ("ws_junk", "websocket", "websocket_blocked"),
        ("no_page", "page", "page_missing"),
        ("hang_page", "page", "no_answer"),
        ("csp", "page", "page_headers"),
    ],
)
async def test_each_fault_has_its_own_reason(tv, proxied, fault, step, reason):
    await proxied(fault)
    check = await tv.browser.test()
    found = steps(check)
    assert not check["ok"] and check["reason"] == reason
    assert found[step] == ("fail", reason)
    before = STEPS[: STEPS.index(step)]
    assert all(found[s][0] in ("pass", "warn") for s in before)
    if step in ("certificate", "receiver"):  # nothing after it could be tested
        assert all(found[s][0] == "skipped" for s in STEPS[STEPS.index(step) + 1 :])
    view = tv.browser.view()
    assert (view["state"], view["reason"]) == ("problem", reason)


async def test_a_proxy_that_hides_the_phones_is_only_a_warning(tv, proxied):
    await proxied("forwarded")
    check = await tv.browser.test()
    assert check["ok"] and steps(check)["headers"] == ("warn", "forwarded_for")


async def test_certificates_untrusted_expired_and_about_to_expire(tv, proxied):
    proxy = await proxied(start=-85, end=5)
    check = await tv.browser.test()
    assert check["ok"] and steps(check)["certificate"] == ("warn", "cert_expiring")
    import ssl

    tv.browser.client_tls = ssl.create_default_context  # a phone knows nothing of this certificate
    assert (await tv.browser.test())["reason"] == "cert_untrusted"
    await proxy.stop()
    expired = await proxied(start=-90, end=-1)
    assert expired.origin == tv.settings["browser.origin"]
    assert (await tv.browser.test())["reason"] == "cert_expired"
    await proxy.start()  # the fixture stops it once more


async def test_the_name_must_resolve_to_a_place_phones_can_reach(tv):
    await tv.settings_set("browser.origin", ORIGIN)

    async def answer(addresses):
        async def resolve(host, port):
            if addresses is None:
                raise OSError("NXDOMAIN")
            return addresses

        tv.browser.resolve = resolve
        return await tv.browser.test()

    assert steps(await answer(None))["name"] == ("fail", "dns")
    assert steps(await answer([]))["name"] == ("fail", "dns")
    assert steps(await answer(["127.0.0.1"]))["name"] == ("fail", "dns_unusable")
    assert steps(await answer(["fe80::1%eth0"]))["name"] == ("fail", "dns_unusable")


async def test_a_closed_port_and_an_address_as_origin(tv, paths):
    with socket.socket() as probe:
        probe.bind((own_address(), 0))
        port = probe.getsockname()[1]
    tv.settings.allow_ip_origin = True
    await tv.settings_set("browser.origin", f"https://{own_address()}:{port}")
    check = await tv.browser.test()
    assert steps(check)["name"] == ("pass", None)  # an address needs no lookup
    assert steps(check)["connection"] == ("fail", "unreachable")


async def test_a_proxy_that_cannot_reach_the_tv(tv, proxied):
    proxy = await proxied()
    proxy.upstream = "http://127.0.0.1:1"
    check = await tv.browser.test()
    assert check["reason"] == "proxy_unreachable"
    [step] = [s for s in check["steps"] if s["id"] == "receiver"]
    assert step["detail"] == tv.browser.upstream_url()  # where it should forward to


async def test_the_whole_test_has_a_time_limit(tv, proxied, monkeypatch):
    await proxied("hang")
    monkeypatch.setattr("couchloom_receiver.browser_access.TEST_LIMIT", 0.3)
    assert steps(await tv.browser.test())["receiver"] == ("fail", "no_answer")


async def test_one_test_at_a_time_and_a_change_ends_it(tv, proxied):
    await proxied("hang")
    first = tv.browser.start_test()
    assert tv.browser.start_test() is first and tv.browser.view()["checking"]
    waiting = asyncio.ensure_future(tv.browser.test())
    await asyncio.sleep(0.1)
    await tv.settings_set("browser.origin", ORIGIN)
    with pytest.raises(ApiError, match="changed during the test"):
        await waiting
    assert tv.browser.view()["last"] is None and not tv.browser.view()["checking"]
    caller = asyncio.ensure_future(tv.browser.test())
    await asyncio.sleep(0)
    caller.cancel()  # the phone went away: only its wait ends
    with pytest.raises(asyncio.CancelledError):
        await caller


async def test_nobody_else_gets_an_answer_from_the_test_path(tv, proxied):
    proxy = await proxied()
    await tv.browser.test()
    async with aiohttp.ClientSession() as session:
        for path in ("/api/v1/browser/check?check=guess", "/api/v1/browser/check"):
            async with session.get(proxy.upstream + path, headers={"Host": f"{HOST}:{proxy.port}"}) as answer:
                assert answer.status == 404 and "proof" not in await answer.text()


# -- the LAN upstream ------------------------------------------------------------------------------


async def ask(url, **headers):
    async with (
        aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False)) as session,
        session.get(url + "/api/v1/info", headers=headers) as answer,
    ):
        return answer.status, await answer.json()


async def test_the_lan_upstream_is_closed_until_asked_for(tv, proxied):
    proxy = await proxied()
    assert tv.browser._runner is None and tv.browser.upstream_url().startswith("http://127.0.0.1:")
    await tv.settings_set("browser.proxy_address", own_address())
    url = tv.browser.upstream_url()
    good = {"Host": f"{HOST}:{proxy.port}", "X-Couchloom-Proxy": tv.browser.secret}
    assert url.startswith(f"https://{own_address()}:")
    assert (await ask(url, **good))[0] == 200
    # the right machine without the secret, or with another one
    for wrong in ({"Host": good["Host"]}, {**good, "X-Couchloom-Proxy": "guess"}):
        status, body = await ask(url, **wrong)
        assert status == 403 and body["error"]["message"] == "Not the reverse proxy of this TV"
    # the secret is not enough either: host, origin and session rules still apply
    assert (await ask(url, **{**good, "Host": "elsewhere.example"}))[1]["error"]["message"] == "Wrong host"
    # the right secret from another machine
    await tv.settings_set("browser.proxy_address", "10.255.255.1")
    moved = tv.browser._runner.addresses[0][1]
    status, body = await ask(f"https://{own_address()}:{moved}", **good)
    assert status == 403 and body["error"]["message"] == "Not the reverse proxy of this TV"
    await tv.settings_set("browser.proxy_address", None)
    assert tv.browser._runner is None
    with pytest.raises(aiohttp.ClientError):
        await ask(f"https://{own_address()}:{moved}", **good)


async def test_the_test_says_why_the_lan_upstream_refused_the_proxy(tv, proxied):
    proxy = await proxied(lan=True)
    proxy.secret = "an old one"
    assert (await tv.browser.test())["reason"] == "proxy_secret"
    proxy.secret = tv.browser.secret
    await tv.settings_set("browser.proxy_address", "10.255.255.1")
    proxy.upstream = f"https://{own_address()}:{tv.browser.lan_port}"
    check = await tv.browser.test()
    [step] = [s for s in check["steps"] if s["id"] == "receiver"]
    assert (step["reason"], step["detail"]) == ("proxy_address", own_address())


# On Linux a socket listening on loopback is enough to refuse the listener, which wants the port on every
# interface. macOS lets the two share the port.
@pytest.mark.skipif(sys.platform == "darwin", reason="macOS lets the two share the port")
async def test_a_port_in_use_is_a_problem_the_owner_sees(tv):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        tv.browser.lan_port = taken.getsockname()[1]
        await tv.settings_set("browser.origin", ORIGIN)
        await tv.settings_set("browser.proxy_address", "10.0.0.5")
        view = tv.browser.view()
        assert (view["state"], view["reason"], view["upstream"]["listening"]) == (
            "problem",
            "listener",
            False,
        )
    await tv.browser.apply()  # free again
    assert tv.browser.view()["state"] == "set_up"


# -- turning it off, and events ----------------------------------------------------------------------


async def test_turning_off_ends_guests_sockets_and_the_secret(tv):
    await tv.settings_set("browser.origin", ORIGIN)
    await tv.settings_set("browser.proxy_address", "10.0.0.5")
    secret = tv.browser.secret
    jules, _ = await guest(tv)
    safari, _ = await pair(tv, "Alex’s iPhone", "browser", "ios")
    pixel, _ = await pair(tv)
    subs = {p.id: tv.subscribe(p, "ws")[0] for p in (jules, safari, pixel)}
    owner, _ = tv.subscribe(tv.owner(), "ui")
    view = await tv.browser_off()
    assert view["state"] == "off" and view["upstream"]["place"] == "tv"
    assert subs[jules.id].closed and subs[safari.id].closed and not subs[pixel.id].closed
    assert tv.guests.current() is None and tv.browser._runner is None
    assert tv.browser.secret != secret
    events = [owner.queue.get_nowait() for _ in range(owner.queue.qsize())]
    blocks = [e["data"] for e in events if e.get("event") == "browser"]
    for event in events:
        schemas.validate("event", event)
    assert blocks and blocks[-1]["state"] == "off"
    phone = [subs[pixel.id].queue.get_nowait() for _ in range(subs[pixel.id].queue.qsize())]
    assert not any(e.get("event") == "browser" for e in phone)  # the owner's only


async def test_the_shortcut_link_keeps_the_last_result(tv, proxied):
    await proxied()
    await tv.browser.test()
    link = "https://www.icloud.com/shortcuts/" + "0123456789abcdef" * 2
    await tv.settings_set("shortcut.url", link)
    view = tv.snapshot(tv.owner())["browser"]
    assert view["phone"]["shortcut_url"] == link and view["last"]["ok"]
    await tv.settings_set("browser.origin", tv.settings["browser.origin"])  # nothing changed
    assert tv.browser.last is not None


async def test_the_log_names_no_address_or_secret(tv, proxied, caplog):
    caplog.set_level(logging.INFO)
    await proxied(lan=True)
    await tv.browser.test()
    await tv.browser_off()
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "every step passed" in text and HOST not in text and own_address() not in text


# -- from the owner's phone --------------------------------------------------------------------------


async def test_only_a_phone_the_owner_allowed_may_set_it_up(tv, aiohttp_client, proxied):
    proxy = await proxied()
    native = await aiohttp_client(Gateway(tv, "native").app())
    alex, secret = await pair(tv)
    bearer = {"Authorization": f"Bearer {secret}"}
    calls = [
        ("GET", "/settings", None),
        ("PUT", "/settings", {"key": "browser.origin", "value": "https://evil.example.org"}),
        ("GET", "/browser", None),
        ("DELETE", "/browser", None),
        ("POST", "/browser/test", {}),
        ("GET", "/browser/config?proxy=caddy", None),
    ]
    for method, path, body in calls:  # unpaired, then paired without the permission
        assert (await native.request(method, "/api/v1" + path, json=body)).status == 401
        answer = await native.request(method, "/api/v1" + path, json=body, headers=bearer)
        assert answer.status == 403 and "not allowed" in (await answer.json())["error"]["message"]
    assert tv.settings["browser.origin"] == proxy.origin
    assert alex.permissions["configure"] is False  # off for every new phone

    trust(tv, alex, configure=True)

    async def call(method, path, body=None):
        answer = await native.request(method, "/api/v1" + path, json=body, headers=bearer)
        return answer.status, await answer.json()

    status, body = await call("GET", "/settings")
    schemas.validate("device_settings", body)
    assert status == 200 and set(body["settings"]) == {
        "browser.origin",
        "browser.proxy_address",
        "shortcut.url",
    }
    status, body = await call("POST", "/browser/test", {})
    schemas.validate("browser_check", body["check"])
    assert status == 200 and body["check"]["ok"]
    status, body = await call("GET", "/browser/config?proxy=caddy")
    schemas.validate("browser_config", body)
    assert body["text"].startswith(HOST)
    status, body = await call(
        "PUT", "/settings", {"key": "browser.origin", "value": "https://Cast.Example.org/"}
    )
    assert status == 200 and body["value"] == "https://cast.example.org"
    status, body = await call("GET", "/browser")
    schemas.validate("browser", body)
    assert body["origin"] == "https://cast.example.org"
    # validated here, and nothing but these keys
    for bad in (
        {"key": "browser.origin", "value": "http://cast.example.org"},
        {"key": "browser.proxy_address", "value": "8.8.8.8"},
        {"key": "guest.decision", "value": "ask"},
        {"key": "tv.name", "value": "Mine"},
    ):
        assert (await call("PUT", "/settings", bad))[0] == 400
    assert (await call("DELETE", "/browser"))[1]["state"] == "off"
    assert tv.settings["browser.origin"] is None


async def test_a_browser_can_never_change_what_browsers_may_do(tv, aiohttp_client):
    await tv.settings_set("browser.origin", ORIGIN)
    safari, secret = await pair(tv, "Alex’s iPhone", "browser", "ios")
    trust(tv, safari, configure=True)
    _jules, invite = await guest(tv)
    browser = await aiohttp_client(Gateway(tv, "browser").app())
    for cookie in (secret, invite):
        headers = {"Host": HOST, "Origin": ORIGIN, "Cookie": f"__Host-couchloom={cookie}"}
        assert (await browser.get("/api/v1/browser", headers=headers)).status == 403
        assert (await browser.get("/api/v1/browser/config?proxy=caddy", headers=headers)).status == 403
    await settle(tv)
