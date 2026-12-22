"""The proxy's credential and copying helpers, with in-memory streams."""

from __future__ import annotations

import asyncio
import base64

from couchloom_media.netguard import Policy
from couchloom_media.proxy import FilteringProxy, _host_of, _pipe


class Sink:
    def __init__(self, *, eof: bool) -> None:
        self.data = b""
        self.eof_written = False
        self._eof = eof

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None:
        return None

    def can_write_eof(self) -> bool:
        return self._eof

    def write_eof(self) -> None:
        self.eof_written = True


async def test_pipe_copies_then_half_closes_when_it_can():
    for can_eof in (True, False):
        source = asyncio.StreamReader()
        source.feed_data(b"#EXTM3U\n")
        source.feed_data(b"seg0.ts\n")
        source.feed_eof()
        sink = Sink(eof=can_eof)
        await _pipe(source, sink, idle=1)
        assert sink.data == b"#EXTM3U\nseg0.ts\n" and sink.eof_written is can_eof


async def test_pipe_gives_up_when_idle():
    source = asyncio.StreamReader()
    source.feed_data(b"partial")
    sink = Sink(eof=True)
    await _pipe(source, sink, idle=0.05)
    assert sink.data == b"partial" and sink.eof_written


def test_credential_is_random_and_checked_exactly():
    proxy = FilteringProxy(Policy())
    other = FilteringProxy(Policy())
    assert proxy.password != other.password and len(proxy.password) >= 32
    good = "Basic " + base64.b64encode(f"cast:{proxy.password}".encode()).decode()
    assert proxy._authorized({"proxy-authorization": good})
    assert not proxy._authorized({"proxy-authorization": good + "x"})
    assert not proxy._authorized({})


def test_decisions_keep_the_last_five_hundred():
    proxy = FilteringProxy(Policy())
    for n in range(510):
        proxy._record("GET", f"cdn{n}.example", 443, True)
    assert len(proxy.decisions) == 500 and proxy.decisions[0].host == "cdn10.example"


def test_host_of():
    assert _host_of("http://Cast.Home.Example/a") == "cast.home.example"
    assert _host_of("http://[::1/") == ""
