"""Connections without a credential on a real listener: how long they may stay, and how many."""

from __future__ import annotations

import asyncio
import contextlib
import ssl

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from couchloom_protocol import schemas

from couchloom_receiver import connections
from couchloom_receiver.connections import Site
from couchloom_receiver.http import Gateway

from ..conftest import pair

UPGRADE = b"GET /api/v1/assist/session HTTP/1.1\r\nHost: tv\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
INFO = b"GET /api/v1/info HTTP/1.1\r\nHost: tv\r\n\r\n"


@pytest.fixture
async def listen(rx):
    runners = []

    async def start(tls=False, **limits):
        runner = web.AppRunner(Gateway(rx, "native").app(), access_log=None, shutdown_timeout=0.1)
        await runner.setup()
        runners.append(runner)
        context = rx.identity.ssl_context() if tls else None
        site = Site(runner, "127.0.0.1", 0, ssl_context=context, reuse_address=True, **limits)
        await site.start()
        return site, runner.addresses[0][1]

    yield start
    for runner in runners:
        await runner.cleanup()


@pytest.fixture
async def connect():
    writers = []

    async def start(port, sent=b"", tls=False):
        context = None
        if tls:
            context = ssl.create_default_context()
            context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=context)
        writers.append(writer)
        writer.write(sent)
        return reader, writer

    yield start
    for writer in writers:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()


async def ended(reader, within=3.0):
    """Everything that came until the listener closed."""
    async with asyncio.timeout(within):
        try:
            return await reader.read()
        except ConnectionError:
            return b""


async def answer(reader):
    async with asyncio.timeout(3):
        head = await reader.readuntil(b"\r\n\r\n")
        length = next(
            int(x.split(b":")[1]) for x in head.split(b"\r\n") if x.lower().startswith(b"content-le")
        )
        await reader.readexactly(length)
    return head.split(b" ")[1]


async def until(check):
    async with asyncio.timeout(3):
        while not check():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


@pytest.mark.parametrize("tls", [False, True])
@pytest.mark.parametrize("sent", [b"", UPGRADE])
async def test_a_request_that_never_ends_is_not_waited_for(listen, connect, tls, sent):
    site, port = await listen(tls, patience=0.3)
    reader, _ = await connect(port, sent, tls)
    await until(lambda: len(site.door.strangers) == 1)
    assert await ended(reader) == b""
    assert not site.door.strangers


async def test_a_byte_now_and_then_buys_no_time(listen, connect):
    _, port = await listen(patience=0.3)
    reader, writer = await connect(port, UPGRADE)

    async def drip():
        with contextlib.suppress(OSError):
            while True:
                writer.write(b"X-A: b\r\n")
                await writer.drain()
                await asyncio.sleep(0.05)

    task = asyncio.create_task(drip())
    assert await ended(reader, 1.5) == b""
    task.cancel()


async def test_a_tls_handshake_that_never_ends(listen, connect):
    _, port = await listen(tls=True, patience=0.3)
    reader, _ = await connect(port, b"\x16\x03\x01")
    assert await ended(reader) == b""


async def test_a_client_that_asked_may_be_idle_and_ask_again(listen, connect):
    """As every client before this did: an app's or a proxy's pool of open connections."""
    _, port = await listen(patience=0.2)
    reader, writer = await connect(port, INFO)
    assert await answer(reader) == b"200"
    await asyncio.sleep(0.5)
    writer.write(INFO)
    assert await answer(reader) == b"200"


async def test_one_too_many_closes_the_oldest_that_waits_for_nothing(listen, connect):
    site, port = await listen(strangers=3)
    clients = []
    for sent in (INFO, UPGRADE, UPGRADE):
        clients.append(await connect(port, sent))
        await until(lambda: len(site.door.strangers) == len(clients))
    assert await answer(clients[0][0]) == b"200"
    newcomer, _ = await connect(port, INFO)
    assert await answer(newcomer) == b"200"
    assert await ended(clients[0][0]) == b""
    assert len(site.door.strangers) == 3
    clients[1][1].write(b"\r\n")
    assert await answer(clients[1][0]) == b"401"  # the others were left alone


async def test_a_phone_that_pairs_is_answered_before_idle_ones_and_closed_only_as_the_last(
    rx, listen, connect
):
    site, port = await listen(strangers=2)
    offer = rx.pairing_offer()
    body = {"device_name": "Pixel", "platform": "android", "code": offer["code"], "client_nonce": "n" * 22}
    started = rx.pair_start(body, address="10.0.0.5", transport="native")
    ask = f"GET /api/v1/pair/{started['pairing_id']}?wait=25 HTTP/1.1\r\nHost: tv\r\n\r\n".encode()

    async def answering(count):
        await until(lambda: sum(c.answering for c in site.door.strangers) == count)

    waiting, _ = await connect(port, ask)
    await answering(1)
    idle, _ = await connect(port, UPGRADE)
    await until(lambda: len(site.door.strangers) == 2)
    second, _ = await connect(port, ask)
    assert await ended(idle) == b""  # younger, but nothing is being done for it
    await answering(2)
    third, _ = await connect(port, ask)
    assert await ended(waiting) == b""
    await answering(2)
    rx.pair_decide(started["pairing_id"], True)
    assert {await answer(second), await answer(third)} == {b"200"}


async def test_a_credential_keeps_its_connection(rx, listen, connect):
    site, port = await listen(patience=0.2, strangers=2)
    _, token = await pair(rx)
    bearer = {"Authorization": f"Bearer {token}"}
    async with (
        aiohttp.ClientSession(f"http://127.0.0.1:{port}", headers=bearer) as phone,
        phone.ws_connect("/api/v1/events") as events,
    ):
        schemas.validate("snapshot", await events.receive_json())
        assert not site.door.strangers
        readers = [(await connect(port, UPGRADE))[0] for _ in range(6)]
        for reader in readers:
            assert await ended(reader) == b""
        await events.ping()
        assert not events.closed
        assert (await phone.get("/api/v1/state")).status == 200


async def test_a_wrong_credential_is_none(listen, connect):
    site, port = await listen()
    reader, _ = await connect(
        port, INFO.replace(b"/info", b"/state")[:-2] + b"Authorization: Bearer no\r\n\r\n"
    )
    assert await answer(reader) == b"401" and len(site.door.strangers) == 1


async def test_a_client_that_leaves_is_forgotten(listen, connect):
    site, port = await listen()
    _, writer = await connect(port, UPGRADE)
    await until(lambda: site.door.strangers)
    writer.close()
    await until(lambda: not site.door.strangers)


async def test_a_reader_that_is_slow_pauses_the_answer(listen, connect):
    """What asyncio says about a full buffer still reaches aiohttp through the door."""
    site, port = await listen()
    _, writer = await connect(port, INFO)
    await until(lambda: site.door.strangers)
    [connection] = site.door.strangers
    connection.pause_writing()
    assert connection.handler._paused
    connection.resume_writing()
    assert not connection.handler._paused
    writer.write_eof()  # half-closed, and the listener does not fall over it


def test_a_request_whose_connection_is_gone():
    request = make_mocked_request("GET", "/")
    with connections.answering(request):
        connections.known(request)


def test_the_limits():
    assert (connections.PATIENCE, connections.STRANGERS) == (10.0, 128)  # CONTRACT section 2
