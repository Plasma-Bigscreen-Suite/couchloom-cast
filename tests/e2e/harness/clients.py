"""Scripted clients over the receiver's real listeners (protocol/CONTRACT.md sections 2 and 8).

- ``UiClient``: the local UI socket as the TV app uses it (owner rights, NDJSON).
- ``NativeClient``: the Android app: TLS to the native listener, the certificate's SPKI pin
  checked on every response, then the bearer device token.
- ``BrowserClient``: Safari or a guest behind the reverse proxy: the loopback upstream with the
  exact ``Host`` and ``Origin``, the ``__Host-`` session cookie and the CSRF header; or, given a TLS
  context, HTTPS by name through ``harness.proxy``.
"""

import asyncio
import base64
import contextlib
import hashlib
import json
import socket
import ssl
import uuid
from pathlib import Path
from typing import Any

import aiohttp
import aiohttp.abc
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

ORIGIN = "https://cast.home.example"  # sample data (AGENTS.md)
COOKIE = "__Host-couchloom"
CSRF = "X-Couchloom-CSRF"


class ApiFailure(Exception):
    def __init__(self, status: int, body: Any) -> None:
        error = body.get("error") if isinstance(body, dict) else None
        self.status = status
        self.code = error.get("code") if isinstance(error, dict) else None
        super().__init__(f"{status} {self.code}: {body}")


def spki_pin(der: bytes) -> str:
    key = x509.load_der_x509_certificate(der).public_key()
    spki = key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return base64.urlsafe_b64encode(hashlib.sha256(spki).digest()).rstrip(b"=").decode()


class UiClient:
    """One connection to ui.sock; keeps every snapshot and event it receives."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.events: list[dict[str, Any]] = []
        self.snapshot: dict[str, Any] | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._reader_task: asyncio.Task | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def connect(self) -> "UiClient":
        reader, self._writer = await asyncio.open_unix_connection(str(self.path), limit=16 * 1024 * 1024)
        self._reader_task = asyncio.create_task(self._read(reader))
        await self.call("hello", client="tv")
        return self

    async def _read(self, reader: asyncio.StreamReader) -> None:
        while line := await reader.readline():
            message = json.loads(line)
            if "ok" in message and message.get("id") in self._pending:
                self._pending.pop(message["id"]).set_result(message)
            elif message.get("type") == "snapshot":
                self.snapshot = message
            else:
                self.events.append(message)

    async def call(self, command: str, **arguments: Any) -> Any:
        assert self._writer is not None
        request_id = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        self._writer.write((json.dumps({"id": request_id, "command": command, **arguments}) + "\n").encode())
        await self._writer.drain()
        reply = await asyncio.wait_for(future, 30)
        if not reply["ok"]:
            raise ApiFailure(0, reply)
        return reply.get("result")

    async def state(self) -> dict[str, Any]:
        return await self.call("state")

    def seen(self, event: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("event") == event]

    async def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            with contextlib.suppress(Exception):
                await self._writer.wait_closed()
        if self._reader_task is not None:
            self._reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._reader_task


class _Http:
    base: str

    def __init__(self) -> None:
        self.session: aiohttp.ClientSession | None = None

    def headers(self, method: str) -> dict[str, str]:
        return {}

    def took(self, response: aiohttp.ClientResponse) -> None:
        """Hook run with every response (cookies)."""

    async def request(self, method: str, path: str, body: Any = None, **kw: Any) -> Any:
        options = self.request_options()
        if self.session is None:
            self.session = aiohttp.ClientSession()
        async with self.session.request(
            method, self.base + "/api/v1" + path, json=body, headers=self.headers(method), **options, **kw
        ) as response:
            self.took(response)
            data = await response.json(content_type=None)
            if response.status >= 400:
                raise ApiFailure(response.status, data)
            return data

    def request_options(self) -> dict[str, Any]:
        return {}

    async def get(self, path: str, **kw: Any) -> Any:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, body: Any = None) -> Any:
        return await self.request("POST", path, body if body is not None else {})

    async def put(self, path: str, body: Any = None) -> Any:
        return await self.request("PUT", path, body if body is not None else {})

    async def delete(self, path: str) -> Any:
        return await self.request("DELETE", path)

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()

    # -- what every sender does ---------------------------------------------------------------------

    async def resolve(self, url: str) -> dict[str, Any]:
        return await self.post("/resolve", {"input": {"kind": "url", "url": url}})

    async def cast(
        self, tv_id: str, url: str, action: str = "play_now", command_id: str | None = None, **extra: Any
    ) -> dict[str, Any]:
        preview = await self.resolve(url)
        body = {
            "command_id": command_id or str(uuid.uuid4()),
            "tv_id": tv_id,
            "preview_id": preview["preview_id"],
            "candidate": extra.pop("candidate", 0),
            "action": action,
            **extra,
        }
        result = await self.post("/commands", body)
        result.setdefault("command_id", body["command_id"])
        result["_preview"] = preview
        result["_body"] = body
        return result

    async def wait_status(self, command_id: str, *wanted: str, within: float = 20.0) -> dict[str, Any]:
        last: dict[str, Any] = {}
        try:
            async with asyncio.timeout(within):
                while True:
                    last = await self.get(f"/commands/{command_id}")
                    if last.get("status") in wanted:
                        return last
                    await asyncio.sleep(0.1)
        except TimeoutError:
            raise AssertionError(f"wanted {wanted}, last {last}") from None


class PinnedConnector(aiohttp.TCPConnector):
    """Checks the SPKI pin on every new TLS connection, before any request is sent on it."""

    def __init__(self, pin: str, **kw: Any) -> None:
        super().__init__(**kw)
        self.pin = pin
        self.checked = 0

    async def _wrap_create_connection(self, *args: Any, **kwargs: Any) -> Any:
        transport, protocol = await super()._wrap_create_connection(*args, **kwargs)
        der = transport.get_extra_info("ssl_object").getpeercert(binary_form=True)
        if spki_pin(der) != self.pin:
            transport.close()
            raise ssl.SSLError("The TV's certificate does not match the pin")
        self.checked += 1
        return transport, protocol


class NativeClient(_Http):
    """The Android app over native TLS: pins the SPKI it learned at pairing."""

    def __init__(self, port: int, pin: str, name: str = "Alex’s Pixel") -> None:
        super().__init__()
        self.base = f"https://127.0.0.1:{port}"
        self.pin = pin
        self.name = name
        self.token: str | None = None
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # trust is the pin, as in the app
        self.context = context
        self.connector: PinnedConnector | None = None

    @property
    def pins_checked(self) -> int:
        return self.connector.checked if self.connector else 0

    def request_options(self) -> dict[str, Any]:
        if self.session is None or self.connector is None:
            self.connector = PinnedConnector(self.pin, ssl=self.context)
            self.session = aiohttp.ClientSession(connector=self.connector)
        return {}

    def headers(self, method: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    async def pair(self, ui: UiClient, *, allow: bool = True) -> dict[str, Any]:
        offer = await ui.call("pairing.offer")
        assert offer["pin"] == self.pin
        started = await self.post(
            "/pair/start",
            {
                "device_name": self.name,
                "platform": "android",
                "code": offer["code"],
                "client_nonce": "n" * 22,
            },
        )
        shown = await ui.state()  # what T17 shows before the owner decides
        tv_request = next(
            (r for r in shown["pairing"]["requests"] if r.get("pairing_id") == started["pairing_id"]), None
        )
        await ui.call("pairing.decide", pairing_id=started["pairing_id"], allow=allow)
        done = await self.get(f"/pair/{started['pairing_id']}?wait=5")
        self.token = done.get("token")
        return {"offer": offer, "started": started, "done": done, "tv_request": tv_request}


class _Loopback(aiohttp.abc.AbstractResolver):
    """Resolves the one public name to 127.0.0.1, so SNI and certificate checks use the name."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list[dict[str, Any]]:
        if host != self.name:
            raise OSError(f"only {self.name} resolves in this test")
        return [
            {
                "hostname": host,
                "host": "127.0.0.1",
                "port": port,
                "family": socket.AF_INET,
                "proto": 0,
                "flags": socket.AI_NUMERICHOST,
            }
        ]

    async def close(self) -> None:
        return None


class BrowserClient(_Http):
    """Safari or a guest behind the proxy: Host and Origin of cast.home.example, cookie, CSRF."""

    def __init__(self, port: int, origin: str = ORIGIN, tls: ssl.SSLContext | None = None) -> None:
        """``tls`` set: talk HTTPS to a proxy on ``port`` by name, as Safari does on 443; the proxy
        sets the forwarded headers. Unset: talk to the receiver's browser port as the proxy would."""
        super().__init__()
        self.host = origin.split("://", 1)[1]
        self.tls = tls
        self.base = f"https://{self.host}:{port}" if tls else f"http://127.0.0.1:{port}"
        self.origin = origin
        self.cookie: str | None = None
        self.csrf: str | None = None

    def request_options(self) -> dict[str, Any]:
        if self.tls is not None and self.session is None:
            connector = aiohttp.TCPConnector(ssl=self.tls, resolver=_Loopback(self.host))
            self.session = aiohttp.ClientSession(connector=connector)
        return {}

    def headers(self, method: str) -> dict[str, str]:
        headers = {"Host": self.host, "Origin": self.origin, "Sec-Fetch-Site": "same-origin"}
        if self.tls is None:
            headers["X-Forwarded-Host"] = self.host
        if self.cookie:
            headers["Cookie"] = f"{COOKIE}={self.cookie}"
        if self.csrf and method not in ("GET", "HEAD"):
            headers[CSRF] = self.csrf
        return headers

    def took(self, response: aiohttp.ClientResponse) -> None:
        morsel = response.cookies.get(COOKIE)
        if morsel is not None:
            assert morsel["secure"] and morsel["httponly"] and morsel["samesite"] == "Strict"
            self.cookie = morsel.value or None

    async def refresh_csrf(self) -> dict[str, Any]:
        session = await self.get("/session")
        self.csrf = session.get("csrf")
        return session

    async def join(self, ui: UiClient, name: str) -> dict[str, Any]:
        invite = await ui.call("guest.open")
        url = (invite or {}).get("url") or (await ui.state())["guest"]["invite"]["url"]
        token = url.split("#i=", 1)[1]  # the fragment never reaches a server log
        joined = await self.post("/guest/join", {"invite": token, "name": name})
        await self.refresh_csrf()
        return joined

    async def pair(self, ui: UiClient, name: str = "Alex’s iPhone") -> dict[str, Any]:
        offer = await ui.call("pairing.offer")
        started = await self.post(
            "/pair/start",
            {"device_name": name, "platform": "web", "code": offer["code"], "client_nonce": "s" * 22},
        )
        await ui.call("pairing.decide", pairing_id=started["pairing_id"], allow=True)
        done = await self.get(f"/pair/{started['pairing_id']}?wait=5")
        assert "token" not in done  # the browser gets a cookie, never the secret in a body
        await self.refresh_csrf()
        return done
