"""Address rules: what may be opened, decided before any socket (the network is an in-memory table)."""

from __future__ import annotations

import asyncio
import socket

import pytest
from couchloom_adapters.testing.network import TestNetwork, policy_for

from couchloom_media.netguard import (
    Blocked,
    GuardedFetcher,
    Network,
    Policy,
    _PinnedResolver,
    check_all,
    looks_signed,
    parse_target,
    public_address,
)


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
        ("fe80::1%eth0", False),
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
        "http://x.example:99999/",
        "http://\udcff.example/",
        "http://" + "a" * 8200 + ".example/",
    ],
)
def test_invalid_targets(url):
    with pytest.raises(Blocked) as info:
        parse_target(url)
    assert info.value.code == "invalid_url"


def test_target_defaults_and_names():
    assert parse_target("https://Cast.Home.Example./v.mp4").host == "cast.home.example"
    assert parse_target("https://cast.home.example/").port == 443
    assert parse_target("http://cast.home.example/").port == 80
    assert parse_target("http://bücher.example/").host == "xn--bcher-kva.example"
    assert parse_target("http://[2606:4700::1]:8080/").port == 8080


def test_signed_hints():
    assert looks_signed("https://cdn.example/v.mp4?Expires=1&Signature=x")
    assert not looks_signed("https://cdn.example/v.mp4?quality=hd")
    assert not looks_signed("https://cdn.example/v.mp4")


async def test_literal_and_numeric_forms_are_checked():
    policy = Policy(network=TestNetwork())
    # ``999.1`` is numeric but no address at all: it counts as 0.0.0.0, never as a name to look up.
    for host in ("127.1", "2130706433", "0x7f000001", "[::1]", "0177.0.0.1", "999.1"):
        with pytest.raises(Blocked) as info:
            await policy.check(f"http://{host}/")
        assert info.value.code == "blocked_address", host
    assert (await policy.check("http://93.184.216.34/"))[1] == ["93.184.216.34"]


async def test_names_that_resolve_to_nothing_or_too_slowly():
    network = TestNetwork()
    network.answer("empty.example", [])
    policy = policy_for(network)
    for host in ("empty.example", "unknown.example"):
        with pytest.raises(Blocked) as info:
            await policy.addresses(host, 80)
        assert info.value.code == "invalid_url"

    class Slow(Network):
        async def lookup(self, host, port):
            await asyncio.sleep(10)

    with pytest.raises(Blocked) as info:
        await Policy(network=Slow(), lookup_timeout=0.01).addresses("slow.example", 80)
    assert str(info.value) == "The TV cannot find this address"


async def test_any_private_answer_refuses_the_name():
    network = TestNetwork()
    network.answer("mixed.example", ["93.184.216.40", "10.0.0.7"])
    with pytest.raises(Blocked) as info:
        await policy_for(network).addresses("mixed.example", 443)
    assert info.value.code == "blocked_address"


async def test_system_network_resolves(monkeypatch):
    async def fake(host, port, type):
        assert type == socket.SOCK_STREAM
        return [(2, 1, 6, "", ("93.184.216.34", port)), (2, 1, 6, "", ("93.184.216.34", port))]

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", fake)
    assert await Network().lookup("example.org", 80) == ["93.184.216.34"]
    assert Network().target("1.2.3.4", 5) == ("1.2.3.4", 5)


async def test_pinned_resolver_answers_with_checked_addresses_only():
    network = TestNetwork()
    network.answer("cdn.example", ["93.184.216.40", "2606:4700::6810:84e5"])
    resolver = _PinnedResolver(policy_for(network))
    answers = await resolver.resolve("cdn.example", 443)
    # Neither checked address is one the test network serves, so both dial the discard port.
    assert [(a["host"], a["port"], a["family"]) for a in answers] == [
        ("127.0.0.1", 9, socket.AF_INET),
        ("127.0.0.1", 9, socket.AF_INET),
    ]
    assert all(a["hostname"] == "cdn.example" and a["flags"] == socket.AI_NUMERICHOST for a in answers)
    network.answer("v6.example", ["2606:4700::6810:84e5"])
    network.ports["2606:4700::6810:84e5"] = ("::1", 8443)
    assert (await resolver.resolve("v6.example", 443))[0]["family"] == socket.AF_INET6
    assert await resolver.close() is None
    with pytest.raises(Blocked):
        await resolver.resolve("10.0.0.1", 80)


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


async def test_fetcher_refuses_before_any_request():
    fetcher = GuardedFetcher(Policy(network=TestNetwork()))
    assert fetcher.user_agent == "CouchloomCast/1.0" and isinstance(GuardedFetcher().policy, Policy)
    post = await fetcher.fetch("http://cdn.example/", method="POST")
    assert post.problem.code == "unsupported"
    private = await fetcher.fetch("http://10.0.0.1/")
    assert not private.ok and private.problem.code == "blocked_address"
    assert (await fetcher.check("http://10.0.0.1/")).code == "blocked_address"
    assert fetcher.log == []
