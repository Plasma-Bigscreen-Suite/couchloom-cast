"""The SafeFetcher: SSRF table, redirects re-checked, pinned connections, size and time bounds."""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import web

from couchloom_receiver.fetcher import SafeFetcher, _Pinned, address_blocked, describe, system_resolve

from ..conftest import table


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
