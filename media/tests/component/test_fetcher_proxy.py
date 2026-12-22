"""The fetcher and the direct player's filtering proxy, against local servers posing as public sites."""

from __future__ import annotations

import asyncio
import base64

from aiohttp import web
from couchloom_adapters.testing.network import policy_for
from couchloom_adapters.testing.web import start

from couchloom_media.netguard import GuardedFetcher
from couchloom_media.proxy import FilteringProxy


async def test_fetcher_follows_only_checked_redirects(network, sites):
    fetcher = GuardedFetcher(policy_for(network), timeout=5)
    ok = await fetcher.fetch(sites.url("/alpine.mp4"))
    assert ok.ok and ok.status == 200 and ok.body.startswith(b"\x00\x00\x00\x20ftyp")
    head = await fetcher.fetch(sites.url("/alpine.mp4"), method="HEAD")
    assert head.ok and head.body == b""
    to_local = await fetcher.fetch(sites.url("/to-local"))
    assert to_local.problem.code == "blocked_address"
    rebind = await fetcher.fetch(sites.url("/to-rebind"))
    assert rebind.problem.code == "blocked_address"  # first answer public, second private: never dialled
    assert not sites.local.requests
    big = await fetcher.fetch(sites.url("/alpine.mp4"), max_bytes=100)
    assert big.problem.code == "too_large" and big.status == 200
    cut = await fetcher.fetch(sites.url("/alpine.mp4"), max_bytes=100, truncate=True)
    assert cut.ok and len(cut.body) == 100
    gone = await fetcher.fetch("http://nowhere.example/")
    assert gone.problem.code == "invalid_url"
    assert await fetcher.check("http://10.0.0.1/") is not None and await fetcher.check(sites.url("/")) is None
    assert ("GET", sites.url("/alpine.mp4")) in fetcher.log


async def test_fetcher_sends_only_harmless_headers(network):
    seen = []

    async def echo(request):
        seen.append(dict(request.headers))
        return web.Response(body=b"0123456789", content_type="video/mp4")

    app = web.Application()
    app.router.add_get("/clip.mp4", echo)
    runner, port = await start(app)
    network.serve("cdn.example", port)
    fetcher = GuardedFetcher(policy_for(network), timeout=5, user_agent="Living Room TV")
    result = await fetcher.fetch(
        "http://cdn.example/clip.mp4",
        headers={"Range": "bytes=0-9", "Accept": "video/*", "Cookie": "session=1", "Authorization": "x"},
    )
    await runner.cleanup()
    assert result.ok and result.body == b"0123456789" and result.content_type == "video/mp4"
    headers = seen[0]
    assert headers["Range"] == "bytes=0-9" and headers["Accept"] == "video/*"
    assert headers["User-Agent"] == "Living Room TV" and headers["Accept-Encoding"] == "identity"
    assert "Cookie" not in headers and "Authorization" not in headers


async def test_fetcher_unreachable_slow_and_redirect_loops(network):
    async def loop(request):
        raise web.HTTPFound("/loop")

    async def slow(request):
        await asyncio.sleep(1)
        return web.Response(text="late")

    app = web.Application()
    app.router.add_get("/loop", loop)
    app.router.add_get("/slow", slow)
    runner, port = await start(app)
    network.serve("loop.example", port)
    network.answer("dead.example", ["93.184.216.99"])  # checked public, dials the discard port
    fetcher = GuardedFetcher(policy_for(network), timeout=0.3)
    loops = await fetcher.fetch("http://loop.example/loop")
    assert loops.problem.code == "invalid_url" and str(loops.problem.message) == "Too many redirects"
    assert len(fetcher.log) == 6  # the first request and five redirects
    assert (await fetcher.fetch("http://dead.example/")).problem.code == "provider_unavailable"
    late = await fetcher.fetch("http://loop.example/slow")
    assert late.problem.code == "timeout"
    await runner.cleanup()


async def raw(port: int, data: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(data)
    await writer.drain()
    answer = await reader.read()
    writer.close()
    return answer


async def proxy_get(proxy: FilteringProxy, line: str, auth: bool = True) -> tuple[bytes, bytes]:
    head = line + "\r\nHost: x\r\n"
    if auth:
        token = base64.b64encode(f"{proxy.user}:{proxy.password}".encode()).decode()
        head += f"Proxy-Authorization: Basic {token}\r\nProxy-Connection: keep-alive\r\n"
    data = await raw(proxy.port, (head + "\r\n").encode())
    status, _, rest = data.partition(b"\r\n")
    return status, rest


async def test_proxy_filters_every_request(network, sites):
    proxy = FilteringProxy(policy_for(network))
    await proxy.start()
    port = proxy.port
    await proxy.start()  # already listening: same port
    assert proxy.port == port
    assert proxy.url.startswith("http://cast:") and str(proxy.port) in proxy.url
    status, body = await proxy_get(proxy, f"GET {sites.url('/alpine.mp4')}?quality=hd HTTP/1.1")
    assert b"200" in status and b"ftyp" in body
    assert sites.media.paths()[-1] == "/alpine.mp4?quality=hd"
    # A segment URL pointing at a private address, as an HLS playlist would name it.
    status, _ = await proxy_get(proxy, f"GET http://127.0.0.1:{sites.local_port}/secret.ts HTTP/1.1")
    assert b"403" in status
    status, _ = await proxy_get(proxy, "GET http://rebind.example/alpine.mp4 HTTP/1.1")
    assert b"200" in status  # first lookup public: pinned to the checked address
    status, _ = await proxy_get(proxy, "GET http://rebind.example/alpine.mp4 HTTP/1.1")
    assert b"403" in status  # the rebinding answer is refused, never dialled
    status, rest = await proxy_get(proxy, f"GET {sites.url('/alpine.mp4')} HTTP/1.1", auth=False)
    assert b"407" in status and b'Proxy-Authenticate: Basic realm="Couchloom Cast"' in rest
    status, _ = await proxy_get(proxy, "POST http://media.example/x HTTP/1.1")
    assert b"405" in status
    status, _ = await proxy_get(proxy, "GET ftp://media.example/x HTTP/1.1")
    assert b"403" in status
    status, _ = await proxy_get(proxy, "CONNECT 10.0.0.1:443 HTTP/1.1")
    assert b"403" in status
    status, _ = await proxy_get(proxy, "CONNECT media.example:22 HTTP/1.1")
    assert b"403" in status
    status, _ = await proxy_get(proxy, "CONNECT media.example:https HTTP/1.1")
    assert b"403" in status
    status, _ = await proxy_get(proxy, "CONNECT bad]name:443 HTTP/1.1")  # not even a URL
    assert b"403" in status
    assert not sites.local.requests
    verdicts = [(d.method, d.host, d.port, d.allowed, d.reason) for d in proxy.decisions]
    assert ("GET", "127.0.0.1", 0, False, "blocked_address") in verdicts
    assert ("GET", "rebind.example", 0, False, "blocked_address") in verdicts
    assert ("GET", "media.example", sites.media_port, True, "") in verdicts
    assert ("GET", "", 0, False, "credential") in verdicts
    assert ("POST", "", 0, False, "method") in verdicts and (
        "GET",
        "media.example",
        0,
        False,
        "scheme",
    ) in verdicts
    assert ("CONNECT", "media.example", 22, False, "port") in verdicts
    assert ("CONNECT", "", 0, False, "invalid_url") in verdicts
    await proxy.close()
    await proxy.close()  # twice is harmless


async def test_proxy_forwards_headers_but_not_its_own(network):
    seen = []

    async def echo(request):
        seen.append(dict(request.headers))
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get("/seg.ts", echo)
    runner, port = await start(app)
    network.serve("cdn.example", port)
    proxy = FilteringProxy(policy_for(network))
    await proxy.start()
    token = base64.b64encode(f"{proxy.user}:{proxy.password}".encode()).decode()
    answer = await raw(
        proxy.port,
        (
            "GET http://cdn.example/seg.ts HTTP/1.1\r\nHost: cdn.example\r\nRange: bytes=0-\r\n"
            f"Proxy-Authorization: Basic {token}\r\nConnection: keep-alive\r\nKeep-Alive: 300\r\n"
            "X-Odd-Line-Without-Colon\r\n\r\n"
        ).encode(),
    )
    await proxy.close()
    await runner.cleanup()
    assert answer.startswith(b"HTTP/1.1 200") and answer.endswith(b"ok")
    headers = seen[0]
    assert headers["Range"] == "bytes=0-" and headers["Connection"] == "close"
    assert "Proxy-Authorization" not in headers and "Keep-Alive" not in headers


async def test_proxy_connect_tunnel_and_idle_close(network, sites):
    network.serve("tls.example", sites.media_port)  # a CONNECT target (plain bytes are fine for a tunnel)
    proxy = FilteringProxy(policy_for(network), idle=0.3)
    await proxy.start()
    token = base64.b64encode(f"{proxy.user}:{proxy.password}".encode()).decode()
    connect = f"CONNECT tls.example:443 HTTP/1.1\r\nProxy-Authorization: Basic {token}\r\n\r\n".encode()
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    writer.write(connect)
    await writer.drain()
    assert b"200" in await reader.readline()
    await reader.readline()
    writer.write(b"GET /alpine.mp4 HTTP/1.1\r\nHost: tls.example\r\nConnection: close\r\n\r\n")
    await writer.drain()
    assert b"ftyp" in await reader.read()
    writer.close()
    # A tunnel nobody speaks on is closed after the idle time.
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    writer.write(connect)
    await writer.drain()
    assert b"200" in await reader.readline()
    async with asyncio.timeout(5):
        assert await reader.read() == b"\r\n"
    writer.close()
    assert [d.allowed for d in proxy.decisions] == [True, True]
    await proxy.close()


async def test_proxy_unreachable_busy_and_broken_clients(network):
    network.answer("void.example", ["93.184.216.200"])
    proxy = FilteringProxy(policy_for(network), idle=0.3)
    await proxy.start()
    status, _ = await proxy_get(proxy, "GET http://void.example/ HTTP/1.1")
    assert b"502" in status and proxy.decisions[-1].reason == "unreachable"
    # A client that hangs up mid-request, and one that never finishes its request, are dropped.
    assert await raw(proxy.port, b"GET http://void.example/ HTTP/1.1\r\n") == b""
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    writer.write(b"GET http://void.example/ HTTP/1.1\r\n")
    async with asyncio.timeout(5):
        assert await reader.read() == b""
    writer.close()
    assert len(proxy.decisions) == 1
    await proxy.close()
    busy = FilteringProxy(policy_for(network), max_connections=0)
    await busy.start()
    assert (await raw(busy.port, b"")).startswith(b"HTTP/1.1 503 Busy")
    await busy.close()
