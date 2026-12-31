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
from couchloom_receiver.connections import Door, Site, holder
from couchloom_receiver.http import Gateway

from ..browser_proxy import own_address
from ..conftest import ORIGIN, make_receiver, pair

UPGRADE = b"GET /api/v1/assist/session HTTP/1.1\r\nHost: tv\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
STUCK = b"POST /api/v1/pair/start HTTP/1.1\r\nHost: tv\r\nContent-Length: 90\r\n\r\n{"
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
@pytest.mark.parametrize("sent", [b"", UPGRADE, STUCK, INFO + STUCK])
async def test_a_request_that_never_ends_is_not_waited_for(listen, connect, tls, sent):
    site, port = await listen(tls, patience=0.3)
    reader, _ = await connect(port, sent, tls)
    await until(lambda: len(site.door.strangers) == 1)
    await ended(reader)
    assert not site.door.strangers


async def test_who_leaves_in_the_middle_of_a_body_is_no_fault(rx, listen, connect, caplog, monkeypatch):
    """A flood of them would fill the log."""
    site, port = await listen(strangers=2)
    for _ in range(6):
        _, writer = await connect(port, STUCK)
    await until(lambda: len(site.door.strangers) == 2)
    writer.close()
    await until(lambda: len(site.door.strangers) == 1)
    await asyncio.sleep(0.05)
    assert "Request failed" not in caplog.text

    def broken():
        raise ConnectionResetError

    monkeypatch.setattr(rx, "info", broken)  # one of the TV's own connections is still one
    reader, _ = await connect(port, INFO)
    assert await answer(reader) == b"500" and "Request failed: ConnectionResetError" in caplog.text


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


async def test_a_tls_handshake_that_never_ends_counts_and_makes_way(listen, connect):
    """600 of these once held 600 descriptors, and kept a new connection out."""
    site, port = await listen(tls=True, strangers=5)
    readers = [(await connect(port, b"\x16\x03\x01"))[0] for _ in range(20)]
    for reader in readers[:15]:
        assert await ended(reader) == b""
    assert len(site.door.strangers) == 5
    phone, _ = await connect(port, INFO, tls=True)
    assert await answer(phone) == b"200"


async def test_what_is_no_tls_ends_at_once(listen, connect):
    site, port = await listen(tls=True)
    reader, _ = await connect(port, INFO)
    await ended(reader)
    await until(lambda: not site.door.strangers)


async def test_a_request_in_the_same_breath_as_the_handshake(listen, monkeypatch):
    """What asyncio reads before it hands the connection over is not lost."""
    _, port = await listen(tls=True)
    loop = asyncio.get_running_loop()
    start_tls = loop.start_tls

    async def late(*args, **options):
        transport = await start_tls(*args, **options)
        if options.get("server_side"):
            await asyncio.sleep(0.1)
        return transport

    monkeypatch.setattr(loop, "start_tls", late)
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    url = f"https://127.0.0.1:{port}/api/v1/info"
    async with aiohttp.ClientSession() as client, client.get(url, ssl=context) as response:
        assert response.status == 200


async def test_the_listener_stops_during_a_handshake(rx, connect):
    runner = web.AppRunner(Gateway(rx, "native").app(), access_log=None, shutdown_timeout=0.1)
    await runner.setup()
    site = Site(runner, "127.0.0.1", 0, ssl_context=rx.identity.ssl_context(), reuse_address=True)
    await site.start()
    reader, _ = await connect(runner.addresses[0][1])
    await until(lambda: site.door.strangers)
    await runner.cleanup()
    assert await ended(reader) == b"" and not site.door.strangers


@pytest.mark.parametrize("tls", [False, True])
@pytest.mark.parametrize("flood", [b"", UPGRADE, INFO, STUCK])
async def test_a_pairing_in_progress_outlives_a_flood(rx, listen, connect, tls, flood):
    _, port = await listen(tls, strangers=4)
    offer = rx.pairing_offer()
    body = {"device_name": "Pixel", "platform": "android", "code": offer["code"], "client_nonce": "n" * 22}
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    base = f"http{'s' * tls}://127.0.0.1:{port}"
    async with aiohttp.ClientSession(base, connector=aiohttp.TCPConnector(ssl=context)) as phone:
        async with phone.post("/api/v1/pair/start", json=body) as response:
            assert response.status == 200
            ident = (await response.json())["pairing_id"]

        async def ask():
            async with phone.get(f"/api/v1/pair/{ident}?wait=25") as response:
                return await response.json()

        asked = [asyncio.create_task(ask()) for _ in range(2)]  # on the first connection, and on a new one
        await asyncio.sleep(0.2)
        readers = [(await connect(port, flood, tls))[0] for _ in range(24)]
        for reader in readers[:20]:
            await ended(reader)
        assert not any(task.done() for task in asked)
        rx.pair_decide(ident, True)
        answers = await asyncio.gather(*asked)
        assert [a["state"] for a in answers] == ["approved"] * 2 and any("token" in a for a in answers)


async def test_an_unknown_pairing_is_no_credential(listen, connect):
    site, port = await listen()
    reader, _ = await connect(port, INFO.replace(b"/info", b"/pair/p-nobody?wait=25"))
    assert await answer(reader) == b"404" and len(site.door.strangers) == 1


async def test_the_oldest_makes_way_when_the_tv_is_at_work_for_all(listen, connect, monkeypatch):
    go = asyncio.Event()

    async def slow(self, request):
        await go.wait()
        return web.json_response({})

    monkeypatch.setattr(Gateway, "session_get", slow)
    site, port = await listen(strangers=2)
    work = INFO.replace(b"/info", b"/session")

    async def at_work(count):
        await until(lambda: sum(c.at_work for c in site.door.strangers) == count)

    first, _ = await connect(port, work)
    await at_work(1)
    second, _ = await connect(port, work)
    await at_work(2)
    third, _ = await connect(port, work)
    assert await ended(first) == b""
    go.set()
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


async def test_a_paired_phone_may_take_its_time_with_a_body(rx, listen, connect):
    _, port = await listen(patience=0.2)
    _, token = await pair(rx)
    head = f"POST /api/v1/resolve HTTP/1.1\r\nHost: tv\r\nAuthorization: Bearer {token}\r\n"
    reader, writer = await connect(port, head.encode() + b"Content-Length: 2\r\n\r\n{")
    await asyncio.sleep(0.5)
    writer.write(b"}")
    assert await answer(reader) == b"400"


async def test_the_listener_for_a_proxy_on_another_computer(paths, connect):
    receiver, _ = make_receiver(paths, browser_lan_port=0)
    await receiver.start()
    receiver.browser.lan_tls = receiver.identity.ssl_context()
    receiver.browser.make_lan_app = Gateway(receiver, "browser", lan=True).app
    try:
        await receiver.settings_set("browser.origin", ORIGIN)
        await receiver.settings_set("browser.proxy_address", own_address())
        [site] = receiver.browser._runner.sites
        assert (site.door.patience, site.door.limit) == (10.0, 128)
        site.door.patience, site.door.limit = 0.3, 4
        port = receiver.browser.lan_port
        for sent, tls in ((b"\x16\x03\x01", False), (b"", True), (UPGRADE, True), (STUCK, True)):
            readers = [(await connect(port, sent, tls))[0] for _ in range(8)]
            assert len(site.door.strangers) <= 4
            for reader in readers:
                await ended(reader)
            assert not site.door.strangers
        visitor, _ = await connect(port, INFO, True)
        assert await answer(visitor) == b"403"  # not the proxy
    finally:
        await receiver.stop()


def test_the_address_with_the_most_connections_makes_way_first():
    class Visitor:
        def __init__(self, address, at_work=False):
            self.holder, self.at_work = holder(address), at_work

        def abort(self):
            door.forget(self)

    door = Door(10, 4)
    phone, working, idle, other = (
        Visitor("10.0.0.5"),
        Visitor("10.0.0.9", at_work=True),
        Visitor("10.0.0.9"),
        Visitor("::ffff:10.0.0.9"),
    )
    for visitor in (phone, working, idle, other):
        door.came(visitor)
    door.came(Visitor("10.0.0.9"))
    assert idle not in door.strangers and phone in door.strangers  # though that is the oldest
    for _ in range(20):
        door.came(Visitor("10.0.0.9"))
    assert phone in door.strangers and working in door.strangers and len(door.strangers) == 4


def test_whose_an_address_is():
    assert holder("10.0.0.5") == holder("::ffff:10.0.0.5") == "10.0.0.5"
    assert holder("fd00:1::5") == holder("fd00:1::6%en0") == "fd00:1::/64" != holder("fd00:2::5")
    assert holder("") == ""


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
