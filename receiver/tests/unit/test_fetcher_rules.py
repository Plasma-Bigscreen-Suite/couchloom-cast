"""The SafeFetcher's address rules and URL checks, with an in-memory resolver."""

from __future__ import annotations

import ipaddress

import pytest

from couchloom_receiver.fetcher import SafeFetcher, address_blocked

from ..conftest import table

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
