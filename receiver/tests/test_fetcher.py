"""The SafeFetcher: SSRF table, redirects re-checked, pinned connections, size and time bounds."""

from __future__ import annotations

import asyncio
import ipaddress

import pytest
from aiohttp import web

from couchloom_receiver.fetcher import SafeFetcher, _Pinned, address_blocked, describe, system_resolve

BLOCKED = [
    "127.0.0.1",
    "127.255.255.254",
    "10.0.0.1",
    "172.16.5.4",
    "192.168.1.1",
    "169.254.169.254",
    "100.64.0.1",
    "100.127.255.254",
    "0.0.0.0",
    "224.0.0.251",
    "239.255.255.250",
    "255.255.255.255",
    "198.18.0.1",
    "192.0.2.1",
    "240.0.0.1",
    "::1",
    "::",
    "fe80::1",
    "fc00::1",
    "fd12:3456::1",
    "ff02::fb",
    "::ffff:127.0.0.1",
    "::ffff:10.0.0.1",
    "::ffff:169.254.169.254",
    "2002:7f00:0001::",
    "2002:c0a8:0101::",
    "64:ff9b::a00:1",
    "64:ff9b:1::1",
    "2001:0000:4136:e378:8000:63bf:3fff:fdd2",
    "2001:db8::1",
]
ALLOWED = [
    "93.184.216.34",
    "1.1.1.1",
    "8.8.8.8",
    "2606:4700:4700::1111",
    "::ffff:93.184.216.34",
    "64:ff9b::808:808",
]


@pytest.mark.parametrize("address", BLOCKED)
def test_blocked_addresses(address):
    assert address_blocked(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", ALLOWED)
def test_public_addresses(address):
    assert not address_blocked(ipaddress.ip_address(address))


def table(mapping):
    calls = []

    async def resolve(host, port):
        calls.append(host)
        if host not in mapping:
            raise OSError("NXDOMAIN")
        return mapping[host]

    resolve.calls = calls
    return resolve


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("http://127.0.0.1/", "blocked_address"),
        ("http://[::1]:8080/", "blocked_address"),
        ("http://169.254.169.254/latest/meta-data", "blocked_address"),
        ("http://localhost/", "blocked_address"),
        ("http://printer.local/", "blocked_address"),
        ("http://router.lan/", "blocked_address"),
        ("http://rebind.example/", "blocked_address"),
        ("http://mixed.example/", "blocked_address"),
        ("http://scoped.example/", "blocked_address"),
        ("http://garbage.example/", "blocked_address"),
        ("http://empty.example/", "invalid_url"),
        ("http://missing.example/", "invalid_url"),
        ("ftp://public.example/", "invalid_url"),
        ("https://user:pass@public.example/", "invalid_url"),
        ("http://2130706433/", "invalid_url"),
        (None, None),
    ],
)
async def test_check_table(url, code):
    resolve = table(
        {
            "public.example": ["93.184.216.34"],
            "rebind.example": ["10.1.2.3"],
            "mixed.example": ["93.184.216.34", "192.168.0.10"],
            "scoped.example": ["fe80::1%eth0"],
            "garbage.example": ["not-an-ip"],
            "empty.example": [],
        }
    )
    fetcher = SafeFetcher(resolve=resolve)
    if url is None:
        assert await fetcher.check("https://public.example/") is None
        return
    problem = await fetcher.check(url)
    assert problem is not None and problem.code == code, (url, problem)


@pytest.fixture
async def origin_server(aiohttp_server):
    async def ok(request):
        return web.Response(body=b"hello", content_type="image/png")

    async def headers(request):
        return web.json_response(dict(request.headers))

    async def big(request):
        return web.Response(body=b"x" * 5000)

    async def stream(request):
        response = web.StreamResponse()
        await response.prepare(request)
        for _ in range(10):
            await response.write(b"y" * 1000)
        await response.write_eof()
        return response

    async def to_internal(request):
        raise web.HTTPFound(f"http://internal.example:{request.url.port}/ok")

    async def to_ok(request):
        raise web.HTTPSeeOther("/ok")

    async def loop(request):
        raise web.HTTPFound("/loop")

    async def nowhere(request):
        return web.Response(status=302)

    async def slow(request):
        await asyncio.sleep(2)
        return web.Response(text="late")

    async def denied(request):
        return web.Response(status=403)

    async def gone(request):
        return web.Response(status=410)

    async def teapot(request):
        return web.Response(status=418)

    app = web.Application()
    for path, handler in (
        ("/ok", ok),
        ("/headers", headers),
        ("/big", big),
        ("/stream", stream),
        ("/to-internal", to_internal),
        ("/to-ok", to_ok),
        ("/loop", loop),
        ("/nowhere", nowhere),
        ("/slow", slow),
        ("/denied", denied),
        ("/gone", gone),
        ("/teapot", teapot),
    ):
        app.router.add_route("*", path, handler)
    return await aiohttp_server(app, host="127.0.0.1")


def local_fetcher(**kwargs):
    """Treat 127.0.0.1 as public for the test server only; everything else keeps the real rules."""
    resolve = table({"site.example": ["127.0.0.1"], "internal.example": ["10.0.0.7"]})
    blocked = lambda ip: False if str(ip) == "127.0.0.1" else address_blocked(ip)
    return SafeFetcher(resolve=resolve, blocked=blocked, **kwargs), resolve


async def test_fetch_ok_and_pins_the_checked_address(origin_server):
    fetcher, resolve = local_fetcher()
    url = f"http://site.example:{origin_server.port}/ok"
    result = await fetcher.fetch(url)
    assert result.ok and result.body == b"hello" and result.content_type == "image/png"
    assert resolve.calls == ["site.example"]  # resolved once, then connected to that address
    assert describe(result) == {"ok": True, "status": 200, "problem": None}
    head = await fetcher.fetch(url, method="HEAD")
    assert head.ok and head.body == b""
    assert (await fetcher.fetch(url, method="POST")).problem.code == "unsupported"


async def test_fetch_filters_headers(origin_server):
    fetcher, _ = local_fetcher()
    result = await fetcher.fetch(
        f"http://site.example:{origin_server.port}/headers",
        headers={"Cookie": "a=b", "Authorization": "x", "Accept": "image/*", "Host": "x"},
    )
    import json

    seen = json.loads(result.body)
    assert "Cookie" not in seen and "Authorization" not in seen and seen["Accept"] == "image/*"
    assert seen["Host"].startswith("site.example")


async def test_redirects_are_rechecked(origin_server):
    fetcher, _ = local_fetcher()
    base = f"http://site.example:{origin_server.port}"
    blocked = await fetcher.fetch(base + "/to-internal")
    assert not blocked.ok and blocked.problem.code == "blocked_address"
    followed = await fetcher.fetch(base + "/to-ok")
    assert followed.ok and followed.final_url.endswith("/ok")
    assert (await fetcher.fetch(base + "/loop")).problem.message == "Too many redirects"
    assert (await fetcher.fetch(base + "/nowhere")).problem.code == "invalid_url"


async def test_size_and_time_bounds(origin_server):
    fetcher, _ = local_fetcher(timeout=0.5)
    base = f"http://site.example:{origin_server.port}"
    assert (await fetcher.fetch(base + "/big", max_bytes=100)).problem.code == "too_large"
    assert (await fetcher.fetch(base + "/stream", max_bytes=2500)).problem.code == "too_large"
    head = await fetcher.fetch(base + "/big", max_bytes=100, truncate=True)
    assert head.ok and len(head.body) == 100
    head = await fetcher.fetch(base + "/stream", max_bytes=2500, truncate=True)
    assert head.ok and len(head.body) == 2500
    assert (await fetcher.fetch(base + "/stream", max_bytes=20000)).ok
    assert (await fetcher.fetch(base + "/slow")).problem.code == "timeout"
    assert (await fetcher.fetch(base + "/denied")).problem.code == "sign_in_required"
    assert (await fetcher.fetch(base + "/gone")).problem.code == "expired"
    assert (await fetcher.fetch(base + "/teapot")).problem.code == "unsupported_media"


async def test_connection_errors_and_default_rules(origin_server):
    fetcher, _ = local_fetcher()
    refused = await fetcher.fetch("http://site.example:1/")
    assert refused.problem.code == "player_unreachable"
    real = SafeFetcher(resolve=table({"site.example": ["127.0.0.1"]}))
    assert (
        await real.fetch(f"http://site.example:{origin_server.port}/ok")
    ).problem.code == "blocked_address"


async def test_pinned_resolver_and_system_resolver():
    pinned = _Pinned("a.example", "2606:4700:4700::1111")
    answer = await pinned.resolve("a.example", 443)
    assert answer[0]["host"] == "2606:4700:4700::1111"
    with pytest.raises(OSError):
        await pinned.resolve("b.example", 443)
    await pinned.close()
    assert "127.0.0.1" in await system_resolve("127.0.0.1", 80)
