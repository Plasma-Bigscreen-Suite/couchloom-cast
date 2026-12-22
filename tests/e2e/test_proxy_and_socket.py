"""The two local edges the scenarios take for granted: the reverse proxy and the UI socket.

- Safari over HTTPS by name through a TLS proxy that forwards as packaging/caddy/Caddyfile.example
  does (``harness.proxy``; Caddy itself is an owner check in MATRIX.md).
- ``ui.sock``: 0600 in a 0700 folder, owner rights for the same user. On Linux the receiver reads
  the peer's uid with SO_PEERCRED; a second account is needed to see a refusal (owner check).
"""

import os
import socket
import stat
import struct
import sys
import uuid

import pytest
from couchloom_adapters.testing import fixtures as fx

from harness.clients import ApiFailure, BrowserClient
from harness.proxy import Proxy


@pytest.fixture
async def proxy(world, tmp_path):
    running = await Proxy(world.ready["browser_port"], tmp_path).start()
    yield running
    await running.stop()


async def test_safari_pairs_and_casts_through_the_tls_proxy(world, proxy):
    await world.allow_browsers()
    safari = world.browser(proxy)
    await safari.pair(world.ui)
    assert (await safari.get("/session"))["role"] == "device"
    sent = await safari.cast(world.tv_id, fx.ALPINE_LINK, "play_now", command_id=str(uuid.uuid4()))
    await safari.wait_status(sent["command_id"], "playing", within=30)
    # Every request reached the receiver by the public name, marked https, from the client.
    assert proxy.seen
    assert {s["Host"] for s in proxy.seen} == {"cast.home.example"}
    assert {s["X-Forwarded-Proto"] for s in proxy.seen} == {"https"}
    assert {s["X-Forwarded-For"] for s in proxy.seen} == {"127.0.0.1"}


async def test_the_proxy_does_not_make_a_foreign_page_same_origin(world, proxy):
    await world.allow_browsers()
    safari = world.browser(proxy)
    await safari.pair(world.ui)
    foreign = BrowserClient(proxy.port, "https://cast.home.example", tls=proxy.client_context())
    foreign.cookie, foreign.csrf = safari.cookie, safari.csrf
    foreign.origin = "https://elsewhere.example"
    world.clients.append(foreign)
    with pytest.raises(ApiFailure) as refused:
        await foreign.post("/resolve", {"input": {"kind": "url", "url": fx.ALPINE_LINK}})
    assert refused.value.status == 403
    # Without the CSRF header the real page is refused too.
    bare = BrowserClient(proxy.port, "https://cast.home.example", tls=proxy.client_context())
    bare.cookie = safari.cookie
    world.clients.append(bare)
    with pytest.raises(ApiFailure) as refused:
        await bare.post("/resolve", {"input": {"kind": "url", "url": fx.ALPINE_LINK}})
    assert refused.value.status in (401, 403)


async def test_the_ui_socket_is_private_to_its_user(world):
    path = world.ready["ui_socket"]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700
    assert stat.S_ISSOCK(os.stat(path).st_mode)
    # The same user gets owner rights (the scenarios' UiClient is such a client).
    assert "pairing" in await world.ui.state()


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="SO_PEERCRED is Linux only")
async def test_so_peercred_reports_this_user_to_the_receiver(world):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(world.ready["ui_socket"])
        # What the receiver reads on its side, read here from ours: same call, same struct.
        raw = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, uid, _gid = struct.unpack("3i", raw)
        assert uid == os.getuid() and pid == world.process.pid
        client.sendall(b'{"id":1,"command":"hello"}\n')
        client.settimeout(5)
        assert client.recv(65536)  # accepted: the receiver answered rather than closing
    assert "another user" not in world.log()
    assert sys.platform.startswith("linux")
