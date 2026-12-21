"""Address rules: the fetcher and the direct player's filtering proxy."""

from __future__ import annotations

import asyncio
import base64

import pytest
from couchloom_adapters.testing.network import TestNetwork, policy_for

from couchloom_media.netguard import (
    Blocked,
    GuardedFetcher,
    Network,
    Policy,
    check_all,
    looks_signed,
    parse_target,
    public_address,
)
from couchloom_media.proxy import FilteringProxy


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("93.184.216.34", True),
        ("127.0.0.1", False),
        ("10.1.2.3", False),
        ("172.16.0.1", False),
        ("192.168.0.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("0.0.0.0", False),
        ("224.0.0.1", False),
        ("255.255.255.255", False),
        ("::1", False),
        ("fe80::1", False),
        ("fd00::1", False),
        ("::ffff:127.0.0.1", False),
        ("::ffff:93.184.216.34", True),
        ("2002:7f00:1::", False),
        ("2001:0::1", False),
        ("2606:4700:4700::1111", True),
        ("not an ip", False),
    ],
)
def test_public_address(address, public):
    assert public_address(address) is public


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "gopher://x/",
        "http://u:p@x.example/",
        "http:///nohost",
        "http://bad_host!/",
        "javascript:alert(1)",
        "http://x.example/\n",
        "",
        "http://[zz::1]/",
        "http://a..b/",
    ],
)
def test_invalid_targets(url):
    with pytest.raises(Blocked) as info:
        parse_target(url)
    assert info.value.code == "invalid_url"


def test_signed_hints():
    assert looks_signed("https://cdn.example/v.mp4?Expires=1&Signature=x")
    assert not looks_signed("https://cdn.example/v.mp4?quality=hd")


async def test_literal_and_numeric_forms_are_checked():
    policy = Policy(network=TestNetwork())
    for host in ("127.1", "2130706433", "0x7f000001", "[::1]", "0177.0.0.1"):
        with pytest.raises(Blocked) as info:
            await policy.check(f"http://{host}/")
        assert info.value.code == "blocked_address", host
    assert (await policy.check("http://93.184.216.34/"))[1] == ["93.184.216.34"]


async def test_system_network_resolves(monkeypatch):
    async def fake(host, port, type):
        return [(2, 1, 6, "", ("93.184.216.34", port))]

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", fake)
    assert await Network().lookup("example.org", 80) == ["93.184.216.34"]
    assert Network().target("1.2.3.4", 5) == ("1.2.3.4", 5)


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
    post = await fetcher.fetch(sites.url("/alpine.mp4"), method="POST")
    assert post.problem.code == "unsupported"
    gone = await fetcher.fetch("http://nowhere.example/")
    assert gone.problem.code == "invalid_url"
    assert await fetcher.check("http://10.0.0.1/") is not None and await fetcher.check(sites.url("/")) is None
    assert ("GET", sites.url("/alpine.mp4")) in fetcher.log


async def test_fetcher_unreachable_and_redirect_loops(network):
    from aiohttp import web
    from couchloom_adapters.testing.web import start

    async def loop(request):
        raise web.HTTPFound("/loop")

    app = web.Application()
    app.router.add_get("/loop", loop)
    runner, port = await start(app)
    network.serve("loop.example", port)
    network.answer("dead.example", ["93.184.216.99"])  # checked public, dials the discard port
    fetcher = GuardedFetcher(policy_for(network), timeout=3)
    assert (await fetcher.fetch("http://loop.example/loop")).problem.code == "invalid_url"
    assert (await fetcher.fetch("http://dead.example/")).problem.code == "provider_unavailable"
    await runner.cleanup()


async def test_check_all_nested():
    network = TestNetwork()
    network.answer("cdn.example", ["93.184.216.40"])
    policy = policy_for(network)
    assert await check_all(policy, ["http://cdn.example/a.ts", "http://cdn.example/b.ts"]) is None
    assert network.lookups["cdn.example"] == 1  # one lookup per host, not per segment
    assert (
        await check_all(policy, ["http://cdn.example/a.ts", "http://10.0.0.2/b.ts"])
    ).code == "blocked_address"
    assert (await check_all(policy, ["ftp://x/"])).code == "invalid_url"


async def proxy_get(proxy: FilteringProxy, line: str, auth: bool = True) -> tuple[bytes, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    head = line + "\r\nHost: x\r\n"
    if auth:
        token = base64.b64encode(f"{proxy.user}:{proxy.password}".encode()).decode()
        head += f"Proxy-Authorization: Basic {token}\r\n"
    writer.write((head + "\r\n").encode())
    await writer.drain()
    data = await reader.read()
    writer.close()
    status, _, rest = data.partition(b"\r\n")
    return status, rest


async def test_proxy_filters_every_request(network, sites):
    proxy = FilteringProxy(policy_for(network))
    await proxy.start()
    assert proxy.url.startswith("http://cast:") and str(proxy.port) in proxy.url
    status, body = await proxy_get(proxy, f"GET {sites.url('/alpine.mp4')} HTTP/1.1")
    assert b"200" in status and b"ftyp" in body
    # A segment URL pointing at a private address, as an HLS playlist would name it.
    status, _ = await proxy_get(proxy, f"GET http://127.0.0.1:{sites.local_port}/secret.ts HTTP/1.1")
    assert b"403" in status
    status, _ = await proxy_get(proxy, "GET http://rebind.example/alpine.mp4 HTTP/1.1")
    assert b"200" in status  # first lookup public: pinned to the checked address
    status, _ = await proxy_get(proxy, "GET http://rebind.example/alpine.mp4 HTTP/1.1")
    assert b"403" in status  # the rebinding answer is refused, never dialled
    status, _ = await proxy_get(proxy, f"GET {sites.url('/alpine.mp4')} HTTP/1.1", auth=False)
    assert b"407" in status
    status, _ = await proxy_get(proxy, "POST http://media.example/x HTTP/1.1")
    assert b"405" in status
    status, _ = await proxy_get(proxy, "GET ftp://media.example/x HTTP/1.1")
    assert b"403" in status
    status, _ = await proxy_get(proxy, "CONNECT 10.0.0.1:443 HTTP/1.1")
    assert b"403" in status
    status, _ = await proxy_get(proxy, "CONNECT media.example:22 HTTP/1.1")
    assert b"403" in status
    assert not sites.local.requests
    verdicts = [(d.host, d.allowed, d.reason) for d in proxy.decisions]
    assert ("127.0.0.1", False, "blocked_address") in verdicts and (
        "rebind.example",
        False,
        "blocked_address",
    ) in verdicts
    await proxy.close()


async def test_proxy_connect_tunnel(network, sites):
    network.serve("tls.example", sites.media_port)  # a CONNECT target (plain bytes are fine for a tunnel)
    proxy = FilteringProxy(policy_for(network))
    await proxy.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    token = base64.b64encode(f"{proxy.user}:{proxy.password}".encode()).decode()
    writer.write(f"CONNECT tls.example:443 HTTP/1.1\r\nProxy-Authorization: Basic {token}\r\n\r\n".encode())
    await writer.drain()
    assert b"200" in await reader.readline()
    await reader.readline()
    writer.write(b"GET /alpine.mp4 HTTP/1.1\r\nHost: tls.example\r\nConnection: close\r\n\r\n")
    await writer.drain()
    data = await reader.read()
    assert b"ftyp" in data
    writer.close()
    unreachable = FilteringProxy(policy_for(network))
    network.answer("void.example", ["93.184.216.200"])
    await unreachable.start()
    status, _ = await proxy_get(unreachable, "GET http://void.example/ HTTP/1.1")
    assert b"502" in status
    await unreachable.close()
    await proxy.close()
