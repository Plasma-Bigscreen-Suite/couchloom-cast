"""The owner's reverse proxy for the browser access tests: HTTPS for cast.home.example with a
throwaway certificate, forwarding as Caddy does, with one fault at a time."""

from __future__ import annotations

import asyncio
import datetime as dt
import ipaddress
import ssl
from pathlib import Path

import aiohttp
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from couchloom_receiver.browser_access import local_address

HOST = "cast.home.example"
HOP = {"connection", "keep-alive", "transfer-encoding", "upgrade", "content-length", "content-encoding"}


def own_address() -> str:
    """This machine's address on its network: the test refuses names that point at loopback."""
    address = local_address(None)
    assert address is not None, "these tests need a network interface besides loopback"
    return address


def certificate(folder: Path, host: str = HOST, start: float = -1, end: float = 60) -> ssl.SSLContext:
    """A server context with a self-signed certificate valid from ``start`` to ``end`` days from now."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    alternative: x509.GeneralName = x509.DNSName(host)
    if host.replace(".", "").isdigit():
        alternative = x509.IPAddress(ipaddress.ip_address(host))
    now = dt.datetime.now(dt.UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + dt.timedelta(days=start))
        .not_valid_after(now + dt.timedelta(days=end))
        .add_extension(x509.SubjectAlternativeName([alternative]), critical=False)
        .sign(key, hashes.SHA256())
    )
    (folder / "proxy.crt").write_bytes(made.public_bytes(serialization.Encoding.PEM))
    (folder / "proxy.key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "proxy.crt", folder / "proxy.key")
    return context


class ReverseProxy:
    """``fault`` names what this proxy gets wrong; ``secret`` is sent to the LAN upstream."""

    def __init__(
        self, folder: Path, fault: str = "", secret: str | None = None, host: str = HOST, **dates: float
    ):
        self.host = host
        self.folder, self.fault, self.secret, self.dates = folder, fault, secret, dates
        self.upstream = ""
        self.port = 0
        self.runner: web.AppRunner | None = None
        self.session: aiohttp.ClientSession | None = None

    async def start(self) -> ReverseProxy:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)
        self.session = aiohttp.ClientSession(
            auto_decompress=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            connector=aiohttp.TCPConnector(ssl=False),
        )
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.1)
        await self.runner.setup()
        context = certificate(
            self.folder, "other.example" if self.fault == "name" else self.host, **self.dates
        )
        await web.TCPSite(
            self.runner, "0.0.0.0", 0, ssl_context=None if self.fault == "plain" else context
        ).start()
        self.port = self.runner.addresses[0][1]
        return self

    async def stop(self) -> None:
        assert self.runner is not None and self.session is not None
        await self.session.close()
        await self.runner.cleanup()

    @property
    def origin(self) -> str:
        return f"https://{self.host}:{self.port}"

    def trusted(self) -> ssl.SSLContext:
        return ssl.create_default_context(cafile=str(self.folder / "proxy.crt"))

    def headers(self, request: web.Request) -> dict[str, str]:
        out = {k: v for k, v in request.headers.items() if k.lower() not in HOP | {"host"}}
        if self.fault != "host":
            out["Host"] = out["X-Forwarded-Host"] = request.host
        if self.fault != "forwarded":
            out["X-Forwarded-For"] = request.remote or ""
        if self.fault == "origin":
            out["Origin"] = "https://proxy.example"
        if self.secret is not None:
            out["X-Couchloom-Proxy"] = self.secret
        return out

    async def handle(self, request: web.Request) -> web.StreamResponse:
        assert self.session is not None
        fault = self.fault
        if fault == "elsewhere":
            return web.Response(text="Welcome to nginx!")
        if fault == "huge":
            return web.Response(body=b"x" * 600_000)
        if fault == "redirect":
            raise web.HTTPFound("https://login.example/")
        if fault == "sign_in":
            raise web.HTTPUnauthorized()
        if fault == "hang" or (fault == "hang_page" and request.path == "/"):
            await asyncio.sleep(30)
        if fault == "no_page" and request.path == "/":
            raise web.HTTPNotFound()
        if fault == "ws_junk" and request.headers.get("Upgrade"):
            junk = web.WebSocketResponse()
            await junk.prepare(request)
            await junk.send_str("hello")
            return junk
        if request.headers.get("Upgrade") and fault != "websocket":
            return await self.socket(request)
        headers = self.headers(request)
        if fault == "cookie_in":
            headers.pop("Cookie", None)
        try:
            async with self.session.request(
                request.method, self.upstream + request.path_qs, headers=headers, data=await request.read()
            ) as answer:
                response = web.Response(status=answer.status, body=await answer.read())
                for key, value in answer.headers.items():
                    if key.lower() in HOP or (key == "Set-Cookie" and fault == "cookies"):
                        continue
                    if key == "Set-Cookie" and fault == "weak_cookies":
                        value = value.replace("; Secure", "")
                    if key == "Content-Security-Policy" and fault == "csp":
                        value = "default-src *"
                    response.headers.add(key, value)
                return response
        except aiohttp.ClientError:
            raise web.HTTPBadGateway() from None

    async def socket(self, request: web.Request) -> web.StreamResponse:
        assert self.session is not None
        ours = web.WebSocketResponse()
        headers = {
            k: v for k, v in self.headers(request).items() if not k.lower().startswith("sec-websocket")
        }
        async with self.session.ws_connect(self.upstream + request.path_qs, headers=headers) as theirs:
            await ours.prepare(request)
            async for message in theirs:
                await ours.send_str(message.data)
        return ours
