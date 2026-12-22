"""A TLS reverse proxy that forwards like packaging/caddy/Caddyfile.example, for Safari's path.

HTTPS on 127.0.0.1 with a throwaway certificate for cast.home.example; every request goes to the
receiver's browser upstream with the browser's Host, ``X-Forwarded-Host``, ``X-Forwarded-Proto``
https and ``X-Forwarded-For`` the client, as the example's ``reverse_proxy`` block sets them. It
stands in for Caddy, which a test cannot install; Caddy itself is an owner check (MATRIX.md).
"""

import datetime as dt
import ssl
from pathlib import Path

import aiohttp
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HOP = {"connection", "keep-alive", "transfer-encoding", "upgrade", "proxy-connection", "te", "trailer"}


def certificate(folder: Path, host: str) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = folder / "proxy.crt", folder / "proxy.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    key_path.chmod(0o600)
    return cert_path, key_path


class Proxy:
    def __init__(self, upstream_port: int, folder: Path, host: str = "cast.home.example") -> None:
        self.upstream = f"http://127.0.0.1:{upstream_port}"
        self.folder = folder
        self.host = host
        self.port = 0
        self.seen: list[dict[str, str]] = []
        self.runner: web.AppRunner | None = None
        self.session: aiohttp.ClientSession | None = None
        self.cert: Path | None = None

    async def forward(self, request: web.Request) -> web.StreamResponse:
        assert self.session is not None
        headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP | {"host"}}
        headers.update(
            {
                "Host": request.host,
                "X-Forwarded-Host": request.host,
                "X-Forwarded-Proto": "https",
                "X-Forwarded-For": request.remote or "",
            }
        )
        self.seen.append({k: headers[k] for k in ("Host", "X-Forwarded-Proto", "X-Forwarded-For")})
        body = await request.read()
        async with self.session.request(
            request.method, self.upstream + request.rel_url.path_qs, headers=headers, data=body or None
        ) as upstream:
            response = web.Response(status=upstream.status, body=await upstream.read())
            for key, value in upstream.headers.items():
                if key.lower() not in HOP | {"content-length", "content-encoding"}:
                    response.headers.add(key, value)
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
            return response

    async def start(self) -> "Proxy":
        self.cert, key = certificate(self.folder, self.host)
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(str(self.cert), str(key))
        self.session = aiohttp.ClientSession(auto_decompress=False)
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.forward)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0, ssl_context=context)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        return self

    def client_context(self) -> ssl.SSLContext:
        """What an iPhone that trusts the proxy's certificate does: verify it, by name."""
        context = ssl.create_default_context(cafile=str(self.cert))
        context.check_hostname = True
        return context

    async def stop(self) -> None:
        if self.session is not None:
            await self.session.close()
        if self.runner is not None:
            await self.runner.cleanup()
