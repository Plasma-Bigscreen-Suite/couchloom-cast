"""A real ``couchloom-castd`` process over real sockets with the fake ports.

Covers acceptance 2 end to end (guest ask while Alex watches Alpine Light; approve vs cancel;
restart mid-request; expiry; duplicate submission; never a second open), revocation on an open
socket, the TLS identity pin, browser origin/cookie/CSRF checks and fixture mode.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import resource
import shutil
import signal
import ssl
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from couchloom_protocol import schemas
from couchloom_protocol.constants import CSRF_HEADER, SESSION_COOKIE
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from ..browser_proxy import ReverseProxy, own_address
from ..conftest import UiClient

ORIGIN = "https://cast.home.example"
HOST = "cast.home.example"


class Daemon:
    def __init__(self, root: Path, *args: str, env: dict[str, str] | None = None):
        self.root = root
        self.args = args
        self.native_port: str | None = "0"  # None: whatever receiver.json says
        self.extra_env = env or {}
        self.proc: asyncio.subprocess.Process | None = None
        self.ready: dict[str, Any] = {}

    @property
    def env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "DBUS_"))}
        env.update(
            {
                "HOME": str(self.root / "home"),
                "XDG_CONFIG_HOME": str(self.root / "c"),
                "XDG_DATA_HOME": str(self.root / "d"),
                "XDG_CACHE_HOME": str(self.root / "k"),
                "XDG_RUNTIME_DIR": str(self.root / "r"),
                "COUCHLOOM_CAST_TEST": "1",
                **self.extra_env,
            }
        )
        return env

    async def start(self) -> Daemon:
        ready = self.root / "ready.json"
        ready.unlink(missing_ok=True)
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "couchloom_receiver.daemon",
            *(() if self.native_port is None else ("--native-port", self.native_port)),
            "--browser-port",
            "0",
            "--native-host",
            "127.0.0.1",
            "--no-mdns",
            "--ready-file",
            str(ready),
            *self.args,
            env=self.env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        for _ in range(200):
            if ready.exists():
                self.ready = json.loads(ready.read_text())
                return self
            if self.proc.returncode is not None:
                break
            await asyncio.sleep(0.05)
        output = await self.proc.stdout.read() if self.proc.stdout else b""
        raise AssertionError("receiver did not start: " + output.decode()[-2000:])

    async def stop(self) -> str:
        assert self.proc is not None
        if self.proc.returncode is None:
            self.proc.send_signal(signal.SIGTERM)
        output = await asyncio.wait_for(self.proc.communicate(), 15)
        return (output[0] or b"").decode()

    def native(self, path: str) -> str:
        return f"https://127.0.0.1:{self.ready['native_port']}{path}"

    def browser(self, path: str) -> str:
        return f"http://127.0.0.1:{self.ready['browser_port']}{path}"

    async def ui(self) -> UiClient:
        client = await UiClient.connect(self.ready["ui_socket"])
        snapshot = await client.read()
        assert snapshot["type"] == "snapshot"
        return client


def insecure_context() -> ssl.SSLContext:
    """The test checks the pin itself, like the Android app's pinning trust manager."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


async def peer_pin(port: int) -> str:
    _reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=insecure_context())
    der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    writer.close()
    cert = x509.load_der_x509_certificate(der)
    spki = cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return base64.urlsafe_b64encode(hashlib.sha256(spki).digest()).rstrip(b"=").decode()


@pytest.fixture
def root():
    path = Path(tempfile.mkdtemp(prefix="cl-"))  # short: AF_UNIX paths are limited
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
async def http():
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=insecure_context())) as session:
        yield session


async def pair_phone(daemon: Daemon, ui: UiClient, http: aiohttp.ClientSession, name: str) -> str:
    offer = await ui.ok("pairing.offer")
    async with http.post(
        daemon.native("/api/v1/pair/start"),
        json={"device_name": name, "platform": "android", "code": offer["code"], "client_nonce": "n" * 22},
    ) as r:
        started = await r.json()
    await ui.ok("pairing.decide", pairing_id=started["pairing_id"], allow=True)
    async with http.get(daemon.native(f"/api/v1/pair/{started['pairing_id']}?wait=0")) as r:
        return (await r.json())["token"]


async def cast_native(daemon, http, token, url, action, command_id=None) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}"}
    async with http.post(
        daemon.native("/api/v1/resolve"), json={"input": {"kind": "url", "url": url}}, headers=headers
    ) as r:
        preview = await r.json()
    async with http.post(
        daemon.native("/api/v1/commands"),
        headers=headers,
        json={
            "command_id": command_id or uuid.uuid4().hex,
            "tv_id": daemon.ready["tv_id"],
            "preview_id": preview["preview_id"],
            "candidate": 0,
            "action": action,
        },
    ) as r:
        return await r.json()


class Guest:
    def __init__(self, daemon: Daemon, http: aiohttp.ClientSession, secret: str, csrf: str):
        self.daemon, self.http, self.secret, self.csrf = daemon, http, secret, csrf

    def headers(self, write: bool = True) -> dict[str, str]:
        out = {"Host": HOST, "Origin": ORIGIN, "Cookie": f"{SESSION_COOKIE}={self.secret}"}
        if write:
            out[CSRF_HEADER] = self.csrf
        return out

    async def post(self, path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
        async with self.http.post(self.daemon.browser(path), json=body, headers=self.headers()) as r:
            return r.status, await r.json()

    async def get(self, path: str) -> tuple[int, dict[str, Any]]:
        async with self.http.get(self.daemon.browser(path), headers=self.headers(False)) as r:
            return r.status, await r.json()

    async def ask(self, url: str, command_id: str) -> dict[str, Any]:
        _, preview = await self.post("/api/v1/resolve", {"input": {"kind": "url", "url": url}})
        self.last = {
            "command_id": command_id,
            "tv_id": self.daemon.ready["tv_id"],
            "preview_id": preview["preview_id"],
            "candidate": 0,
            "action": "play_now",
        }
        status, result = await self.post("/api/v1/commands", self.last)
        assert status == 200, result
        return result

    async def resubmit(self) -> dict[str, Any]:
        status, result = await self.post("/api/v1/commands", self.last)
        assert status == 200, result
        return result


async def join_guest(daemon: Daemon, ui: UiClient, http: aiohttp.ClientSession, name: str) -> Guest:
    invite = (await ui.ok("guest.open"))["invite"]["url"].split("#i=", 1)[1]
    async with http.post(
        daemon.browser("/api/v1/guest/join"),
        json={"invite": invite, "name": name},
        headers={"Host": HOST, "Origin": ORIGIN},
    ) as r:
        assert r.status == 200
        raw = r.headers["Set-Cookie"]
    assert all(flag in raw for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"))
    secret = raw.split(";")[0].split("=", 1)[1]
    async with http.get(
        daemon.browser("/api/v1/session"), headers={"Host": HOST, "Cookie": f"{SESSION_COOKIE}={secret}"}
    ) as r:
        csrf = (await r.json())["csrf"]
    return Guest(daemon, http, secret, csrf)


async def opens_for(ui: UiClient, command_id: str) -> int:
    result = await ui.ok("test.opens", player_id="vacuumtube")
    return sum(1 for o in result["opens"] if o["command_id"].split("~")[0] == command_id)


async def test_pairing_link_leads_to_the_port_of_receiver_json(root, http):
    """The port in the TV's QR is the one the receiver listens on (0: the system picks a free one)."""
    (root / "c" / "couchloom-cast").mkdir(parents=True)
    (root / "c" / "couchloom-cast" / "receiver.json").write_text(json.dumps({"native_port": 0}))
    daemon = Daemon(root, "--fakes")
    daemon.native_port = None
    await daemon.start()
    try:
        ui = await daemon.ui()
        link = urlsplit((await ui.ok("pairing.offer"))["qr"])
        assert link.port == daemon.ready["native_port"]
        offer = parse_qs(link.fragment)
        assert await peer_pin(link.port) == offer["pin"][0]
        body = {"device_name": "Alex’s Pixel", "platform": "android", "offer": offer["o"][0]}
        async with http.post(
            f"https://127.0.0.1:{link.port}/api/v1/pair/start", json={**body, "client_nonce": "n" * 22}
        ) as r:
            assert r.status == 200, await r.text()
        await ui.close()
    finally:
        await daemon.stop()


async def test_guest_interruption_end_to_end(root, http):
    (root / "c" / "couchloom-cast").mkdir(parents=True)
    (root / "c" / "couchloom-cast" / "receiver.json").write_text(json.dumps({"ask_timeout": 4.0}))
    daemon = await Daemon(root, "--fakes").start()
    try:
        assert await peer_pin(daemon.ready["native_port"]) == daemon.ready["pin"]  # pinned identity
        async with http.get(daemon.native("/api/v1/info")) as r:
            info = await r.json()
        assert info["pin"] == daemon.ready["pin"] and info["tv_id"] == daemon.ready["tv_id"]
        ui = await daemon.ui()
        await ui.ok("hello", client="tv")
        alex = await pair_phone(daemon, ui, http, "Alex’s Pixel")
        device = (await ui.ok("devices.list"))[0]
        await ui.ok(
            "devices.set_permission", device_id=device["device_id"], key="interrupt", value="play_now"
        )
        await cast_native(
            daemon,
            http,
            alex,
            "https://www.youtube.com/watch?v=ALPINELIGHT&t=734",
            "play_now",
            "alpine-command-0001",
        )
        again = await cast_native(
            daemon,
            http,
            alex,
            "https://www.youtube.com/watch?v=ALPINELIGHT&t=734",
            "play_now",
            "alpine-command-0001",
        )
        assert again["ok"] is False and again["error"]["code"] == "conflict"  # same id, another preview
        await ui.ok("test.idle")
        assert await opens_for(ui, "alpine-command-0001") == 1
        await ui.ok("settings.set", key="browser.origin", value=ORIGIN)
        jules = await join_guest(daemon, ui, http, "Jules")
        # T05 and P24 refer to the same request
        asked = await jules.ask("https://www.youtube.com/watch?v=COASTBYRAIL", "jules-coast-000001")
        assert asked["status"] == "awaiting_approval"
        state = await ui.ok("state")
        assert state["requests"][0]["request_id"] == asked["request_id"]
        assert state["requests"][0]["will_pause"] == "Alpine Light"
        _, mine = await jules.get("/api/v1/state")
        assert mine["requests"][0]["request_id"] == asked["request_id"]
        # race: the TV approves while the guest cancels; exactly one wins
        decide = ui.call("request.decide", request_id=asked["request_id"], decision="play_now")
        cancel = jules.post("/api/v1/commands/jules-coast-000001/cancel")
        decided, canceled = await asyncio.gather(decide, cancel)
        wins = [decided["ok"], canceled[0] == 200]
        assert wins.count(True) == 1, (decided, canceled)
        await ui.ok("test.idle")
        _, final = await jules.get("/api/v1/commands/jules-coast-000001")
        assert final["status"] in (("opening", "playing") if decided["ok"] else ("canceled",))
        assert await opens_for(ui, "jules-coast-000001") == (1 if decided["ok"] else 0)
        # duplicate submission and a restart mid-request
        second = await jules.ask("https://youtu.be/dQw4w9WgXcQ", "jules-sample-00002")
        duplicate = await jules.resubmit()
        assert duplicate["request_id"] == second["request_id"]
        await ui.close()
        output = await daemon.stop()
        for forbidden in (alex, jules.secret, daemon.ready["pin"][:20] + "x", "COASTBYRAIL", "youtube.com"):
            assert forbidden not in output
        daemon = await Daemon(root, "--fakes").start()
        ui = await daemon.ui()
        jules.daemon = daemon
        status, pending = await jules.get("/api/v1/commands/jules-sample-00002")
        assert status == 200 and pending["status"] == "awaiting_approval"
        state = await ui.ok("state")
        assert [r["request_id"] for r in state["requests"]] == [second["request_id"]]
        await ui.ok("request.decide", request_id=second["request_id"], decision="queue")
        status, again = await jules.post("/api/v1/commands/jules-sample-00002/queue")
        assert status == 200 and again["status"] == "queued"
        status, conflict = await jules.post(
            "/api/v1/commands",
            {
                "command_id": "jules-sample-00002",
                "tv_id": daemon.ready["tv_id"],
                "preview_id": "pv-other",
                "candidate": 0,
                "action": "queue",
            },
        )
        assert status == 409 and conflict["error"]["code"] == "conflict"
        # expiry leaves playback alone
        third = await jules.ask("https://www.youtube.com/watch?v=COASTBYRAIL", "jules-coast-expire")
        assert third["status"] in ("awaiting_approval", "opening")
        if third["status"] == "awaiting_approval":
            await asyncio.sleep(4.5)
            _, expired = await jules.get("/api/v1/commands/jules-coast-expire")
            assert expired["status"] == "expired"
        assert await opens_for(ui, "jules-coast-expire") == 0
        # guests stay out of paired-only routes
        for path, body in (
            ("/api/v1/remote", {"key": "ok"}),
            ("/api/v1/queue/clear", None),
            ("/api/v1/transfers", {"name": "x.mp4", "size": 1}),
        ):
            status, error = await jules.post(path, body)
            assert status == 403 and error["error"]["code"] == "forbidden"
        await ui.ok("guest.end")
        status, _ = await jules.get("/api/v1/state")
        assert status == 401
        await ui.close()
    finally:
        output = await daemon.stop()
    assert "Traceback" not in output, output[-3000:]


async def test_revocation_closes_an_open_socket(root, http):
    daemon = await Daemon(root, "--fakes").start()
    try:
        ui = await daemon.ui()
        token = await pair_phone(daemon, ui, http, "Alex’s Pixel")
        headers = {"Authorization": f"Bearer {token}"}
        async with http.ws_connect(daemon.native("/api/v1/events"), headers=headers) as ws:
            snapshot = await ws.receive_json(timeout=3)
            schemas.validate("snapshot", snapshot)
            device = (await ui.ok("devices.list"))[0]
            await ui.ok("devices.revoke", device_id=device["device_id"])
            seen = []
            while True:
                message = await ws.receive(timeout=3)
                if message.type != aiohttp.WSMsgType.TEXT:
                    break
                seen.append(json.loads(message.data))
            # The close frame carries the code. ws.close_code can read 1006 instead when the
            # receiver drops the connection before the client's own close reply is written.
            assert seen[-1]["event"] == "revoked"
            assert message.type == aiohttp.WSMsgType.CLOSE and message.data == 4401
        async with http.get(daemon.native("/api/v1/state"), headers=headers) as r:
            assert r.status == 401
        await ui.close()
    finally:
        await daemon.stop()


async def test_half_sent_requests_do_not_keep_a_phone_out(root, http):
    daemon = await Daemon(root, "--fakes").start()
    try:
        port = daemon.ready["native_port"]
        half = b"GET /api/v1/assist/session HTTP/1.1\r\nHost: tv\r\nUpgrade: websocket\r\n"
        held = []
        for _ in range(140):
            reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=insecure_context())
            writer.write(half)
            held.append((reader, writer))
        async with http.get(f"https://127.0.0.1:{port}/api/v1/info", ssl=insecure_context()) as response:
            assert response.status == 200
        async with asyncio.timeout(5):  # no more than 128: the first ones are closed, well before their time
            for reader, _ in held[:12]:
                with contextlib.suppress(OSError):
                    assert await reader.read() == b""
        assert not held[-1][0].at_eof()
        for _, writer in held:
            writer.close()
    finally:
        await daemon.stop()


def open_descriptors(pid: int) -> int:
    folder = Path(f"/proc/{pid}/fd")  # Linux
    return len(list(folder.iterdir())) if folder.exists() else 0


async def test_stalled_handshakes_do_not_keep_a_paired_phone_out(root, http):
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = 2048 if hard == resource.RLIM_INFINITY else min(hard, 2048)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, wanted), hard))
    daemon = await Daemon(root, "--fakes").start()
    held = []
    try:
        ui = await daemon.ui()
        token = await pair_phone(daemon, ui, http, "Alex")
        for _ in range(600):
            _, writer = await asyncio.open_connection("127.0.0.1", daemon.ready["native_port"])
            writer.write(b"\x16\x03\x01")  # the start of a TLS handshake, and no more
            held.append(writer)
        async with asyncio.timeout(5), aiohttp.ClientSession() as fresh:  # a new connection of the phone
            headers = {"Authorization": f"Bearer {token}"}
            async with fresh.get(
                daemon.native("/api/v1/state"), headers=headers, ssl=insecure_context()
            ) as r:
                assert r.status == 200
        assert open_descriptors(daemon.proc.pid) < 250
    finally:
        for writer in held:
            writer.transport.abort()
        await daemon.stop()
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


async def test_browser_listener_checks_over_real_sockets(root, http):
    daemon = await Daemon(root, "--fakes").start()
    try:
        async with http.get(daemon.browser("/api/v1/info")) as r:
            assert r.status == 503 and "Browser pairing is not set up" in await r.text()
        ui = await daemon.ui()
        await ui.ok("settings.set", key="browser.origin", value=ORIGIN)
        async with http.get(daemon.browser("/api/v1/info"), headers={"Host": HOST}) as r:
            assert r.status == 200
        async with http.post(
            daemon.browser("/api/v1/guest/join"),
            json={"invite": "x" * 20, "name": "Eve"},
            headers={"Host": HOST, "Origin": "https://evil.example"},
        ) as r:
            assert r.status == 403
        guest = await join_guest(daemon, ui, http, "Sam")
        async with http.post(
            daemon.browser("/api/v1/resolve"),
            json={"input": {"kind": "url", "url": "x"}},
            headers=guest.headers(write=False) | {"Origin": ORIGIN},
        ) as r:
            assert r.status == 403  # no CSRF header
        await ui.close()
    finally:
        await daemon.stop()


async def test_fixture_mode(root, http):
    refused = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "couchloom_receiver.daemon",
        "--fixture",
        "household",
        env={**{k: v for k, v in os.environ.items() if k != "COUCHLOOM_CAST_TEST"}, "HOME": str(root)},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await refused.communicate()
    assert refused.returncode == 2 and b"COUCHLOOM_CAST_TEST=1" in err
    daemon = await Daemon(root, "--fixture", "household").start()
    try:
        ui = await daemon.ui()
        state = await ui.ok("state")
        assert state["now_playing"]["media"]["title"] == "Alpine Light"
        assert [i["media"]["title"] for i in state["queue"]["items"]] == [
            "Violet Hour",
            "Coast by Rail",
            "Into the blue",
        ]
        headers = {"Authorization": "Bearer fixture-token-d-alex"}
        async with http.get(daemon.native("/api/v1/state"), headers=headers) as r:
            mine = await r.json()
        assert mine["you"]["id"] == "d-alex"
        art = state["now_playing"]["media"]["artwork"]
        async with http.get(daemon.native(art), headers=headers) as r:
            assert r.status == 200 and r.headers["Content-Type"] == "image/jpeg"
        await ui.close()
    finally:
        await daemon.stop()


async def test_bad_config_fails_cleanly(root):
    (root / "c" / "couchloom-cast").mkdir(parents=True)
    (root / "c" / "couchloom-cast" / "receiver.json").write_text(json.dumps({"no_such_key": 1}))
    daemon = Daemon(root, "--fakes")
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "couchloom_receiver.daemon",
        "--fakes",
        env=daemon.env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await asyncio.wait_for(proc.communicate(), 15)
    assert proc.returncode == 1 and b"unknown keys" in err


async def test_browser_access_through_a_proxy_on_another_machine(tmp_path):
    """The real process: the LAN port opens when the owner names the proxy, the test passes through
    a real HTTPS proxy with the configured secret, and all of it is there again after a restart."""
    root = Path(tempfile.mkdtemp(prefix="cl-b-"))
    config = root / "c" / "couchloom-cast"
    config.mkdir(parents=True)
    (config / "receiver.json").write_text(
        json.dumps({"browser_lan_port": 0, "browser_allow_ip_origin": True})
    )
    proxy = await ReverseProxy(tmp_path, host=own_address()).start()
    daemon = Daemon(root, env={"SSL_CERT_FILE": str(tmp_path / "proxy.crt")})
    try:
        await daemon.start()
        ui = await daemon.ui()
        await ui.ok("settings.set", key="browser.origin", value=proxy.origin)
        await ui.ok("settings.set", key="browser.proxy_address", value=own_address())

        async def tested():
            status = await ui.ok("browser.status")
            assert status["upstream"]["place"] == "lan" and status["upstream"]["listening"]
            text = (await ui.ok("browser.config", proxy="nginx"))["text"]
            [line] = [x for x in text.splitlines() if "X-Couchloom-Proxy" in x]
            proxy.upstream, proxy.secret = status["upstream"]["url"], line.split()[-1].rstrip(";")
            await ui.ok("browser.test")
            for _ in range(100):
                status = await ui.ok("browser.status")
                if not status["checking"]:
                    break
                await asyncio.sleep(0.1)
            assert status["last"]["ok"], status
            return proxy.secret

        secret = await tested()
        await ui.close()
        output = await daemon.stop()
        await daemon.start()
        ui = await daemon.ui()
        assert await tested() == secret
        await ui.ok("browser.off")
        with pytest.raises(OSError):
            await asyncio.open_connection(own_address(), int(proxy.upstream.rsplit(":", 1)[1]))
        await ui.close()
        output += await daemon.stop()
        assert secret not in output and own_address() not in output
    finally:
        await proxy.stop()
        if daemon.proc is not None and daemon.proc.returncode is None:
            await daemon.stop()
        shutil.rmtree(root, ignore_errors=True)
