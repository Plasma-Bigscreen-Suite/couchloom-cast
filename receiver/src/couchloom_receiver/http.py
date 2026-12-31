"""The network listeners (CONTRACT §2): native TLS and the browser upstream (loopback, and TLS on
the LAN for the owner's reverse proxy when it runs on another machine).

Both serve the same ``/api/v1`` routes through one authorization layer:

* native: bearer device token over TLS with the TV's pinned identity; cookies are ignored.
* browser: only when ``browser.origin`` is set. Exact ``Host`` and ``Origin`` match (Origin
  required for every state change and the events socket), cross-site fetches refused, a
  ``__Host-`` cookie that is ``Secure; HttpOnly; SameSite=Strict``, and a CSRF header on every
  state change. Unconfigured, it serves only a page that says how to enable browser pairing.
  On the LAN (``lan``) one peer address with the shared secret comes first (browser_access.py).

Bodies are bounded, errors are ``{"ok": false, "error": {...}}`` and logs carry no tokens,
codes, URLs or titles.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any
from urllib.parse import urlsplit

from aiohttp import WSCloseCode, WSMsgType, web
from couchloom_protocol import schemas
from couchloom_protocol.constants import ASSIST_LIMITS, CSRF_HEADER, SESSION_COOKIE
from couchloom_protocol.schemas import SchemaError

from . import connections
from .browser_access import request_host
from .core import Receiver
from .principal import Principal
from .util import ApiError, same
from .voice import Session

LOG = logging.getLogger(__name__)
SAFE_METHODS = ("GET", "HEAD")
DEVICE_COOKIE_AGE = 400 * 24 * 3600
CLOSE_CODES = {
    "revoked": 4401,
    "signed_out": 4401,
    "identity_changed": 4401,
    "token_rotated": 4401,
    "guest_access_ended": 4403,
    "idle": 4403,
    "overflow": 4409,
    "shutdown": 1001,
}

VOICE_SEND_TIMEOUT = 10.0  # a phone that takes nothing for this long is not there
VOICE_CLOSE_TIMEOUT = 2.0  # for its answer to our close

SETUP_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Couchloom Cast</title></head>
<body style="font-family: system-ui, sans-serif; max-width: 36rem; margin: 3rem auto; line-height: 1.5">
<h1>Browser pairing is not set up yet</h1>
<p>This television's Couchloom Cast receiver only answers browsers on an address with a valid
certificate. To use Safari or the guest page, the owner sets up a hostname such as
<code>cast.example.org</code> with a certificate and a reverse proxy, then enters it on the TV under
<b>Settings &rarr; Browser access</b>.</p>
<p>The Android app works without this. Never accept a certificate warning to reach this page.</p>
</body></html>
"""

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


async def _read_bounded(request: web.Request, limit: int) -> bytes:
    """The whole body, or its first ``limit + 1`` bytes when it is longer.

    ``StreamReader.read(n)`` returns what has arrived so far, which for a large or chunked body
    is only a part of it: keep reading until the end or until the body is known to be too large.
    """
    raw = bytearray()
    while len(raw) <= limit:
        part = await request.content.read(limit + 1 - len(raw))
        if not part:
            break
        raw += part
    return bytes(raw)


def _json(data: Any, status: int = 200) -> web.Response:
    body = dict(data) if isinstance(data, dict) else {"result": data}
    body.setdefault("ok", True)
    return web.json_response(body, status=status, dumps=lambda v: json.dumps(v, ensure_ascii=False))


class Gateway:
    def __init__(self, receiver: Receiver, listener: str, *, lan: bool = False):
        assert listener in ("native", "browser")
        self.lan = lan  # the browser upstream for a proxy on another machine
        self.receiver = receiver
        self.listener = listener
        self.transport = listener

    # -- app ----------------------------------------------------------------------------------------

    def app(self) -> web.Application:
        config = self.receiver.config
        app = web.Application(
            middlewares=[self._guard], client_max_size=max(config.max_body, config.transfer_chunk) + 1024
        )
        r = app.router
        api = "/api/v1"
        routes: list[tuple[str, str, Handler]] = [
            ("GET", "/info", self.info),
            ("POST", "/pair/start", self.pair_start),
            ("GET", "/pair/{pairing_id}", self.pair_get),
            ("POST", "/pair/{pairing_id}/cancel", self.pair_cancel),
            ("POST", "/guest/join", self.guest_join),
            ("GET", "/session", self.session_get),
            ("DELETE", "/session", self.session_delete),
            ("PUT", "/session/private", self.session_private),
            ("POST", "/session/rotate", self.session_rotate),
            ("POST", "/resolve", self.resolve),
            ("POST", "/commands", self.commands_post),
            ("GET", "/commands/{command_id}", self.commands_get),
            ("POST", "/commands/{command_id}/cancel", self.commands_cancel),
            ("POST", "/commands/{command_id}/queue", self.commands_queue),
            ("POST", "/commands/{command_id}/show", self.commands_show),
            ("GET", "/state", self.state),
            ("GET", "/events", self.events),
            ("GET", "/assist", self.assist_get),
            ("GET", "/assist/session", self.assist_session),
            ("GET", "/queue", self.queue_get),
            ("POST", "/queue/move", self.queue_move),
            ("POST", "/queue/skip", self.queue_skip),
            ("POST", "/queue/clear", self.queue_clear),
            ("DELETE", "/queue/{item_id}", self.queue_remove),
            ("POST", "/queue/{item_id}/retry", self.queue_retry),
            ("POST", "/control", self.control),
            ("POST", "/remote", self.remote),
            ("POST", "/remote/text", self.remote_text),
            ("POST", "/remote/power", self.remote_power),
            ("POST", "/photos/control", self.photos_control),
            ("GET", "/immich/albums", self.immich_albums),
            ("GET", "/immich/albums/{album_id}", self.immich_album),
            ("POST", "/transfers", self.transfers_post),
            ("PUT", "/transfers/{transfer_id}", self.transfers_put),
            ("DELETE", "/transfers/{transfer_id}", self.transfers_delete),
            ("POST", "/mirror", self.mirror_post),
            ("DELETE", "/mirror/{mirror_id}", self.mirror_delete),
            ("GET", "/mirror/{mirror_id}/stats", self.mirror_stats),
            ("GET", "/history", self.history_get),
            ("DELETE", "/history", self.history_clear),
            ("DELETE", "/history/{history_id}", self.history_delete),
            ("GET", "/players", self.players_get),
            ("PUT", "/players/default", self.players_default),
            ("GET", "/art/{opaque}", self.art),
            ("GET", "/settings", self.settings_get),
            ("PUT", "/settings", self.settings_put),
            ("GET", "/browser", self.browser_get),
            ("DELETE", "/browser", self.browser_off),
            ("POST", "/browser/test", self.browser_test),
            ("GET", "/browser/config", self.browser_config),
        ]
        for method, path, handler in routes:
            r.add_route(method, api + path, handler)
        if not self.lan:  # that one also closes when the owner changes a setting

            async def end_voice(_: web.Application) -> None:
                self.receiver.voice.close()  # now: the server waits for its open sockets

            app.on_shutdown.append(end_voice)
        if self.listener == "browser":
            # the web app and /downloads/ (browser listener only; see webapp.py)
            r.add_get("/{tail:.*}", self.receiver.webapp.handle)  # GET and HEAD
        return app

    # -- guard: origin, errors, headers -------------------------------------------------------------

    @web.middleware
    async def _guard(self, request: web.Request, handler: Handler) -> web.StreamResponse:
        with connections.answering(request):
            return await self._answer(request, handler)

    async def _answer(self, request: web.Request, handler: Handler) -> web.StreamResponse:
        try:
            if self.listener == "browser":
                seen = self.receiver.browser.seen(request)
                refused = self.receiver.browser.proxy_problem(request) if self.lan else None
                if refused is not None:
                    if seen is not None:  # the owner's test: remember why, for the TV
                        seen.refused, seen.peer = refused, request.remote
                    raise ApiError("forbidden", "Not the reverse proxy of this TV")
                origin = self.receiver.settings["browser.origin"]
                if origin is None:
                    return web.Response(
                        text=SETUP_PAGE,
                        status=503,
                        content_type="text/html",
                        headers=self._headers(html=True),
                    )
                if seen is not None:
                    handler = partial(self.receiver.browser.answer, seen)
                else:
                    self._check_browser(request, origin)
            response = await handler(request)
        except ApiError as error:
            response = web.json_response(error.body(), status=error.http_status)
            if error.retry_after is not None:
                response.headers["Retry-After"] = str(error.retry_after)
        except SchemaError as error:
            response = web.json_response(ApiError("invalid_request", str(error)).body(), status=400)
        except web.HTTPNotFound:
            response = web.json_response(ApiError("not_found", "No such route").body(), status=404)
        except web.HTTPMethodNotAllowed:
            response = web.json_response(ApiError("invalid_request", "Method not allowed").body(), status=405)
        except TimeoutError:
            response = web.json_response(
                ApiError("unavailable", "Something on the TV did not answer").body(), status=503
            )
        except (asyncio.CancelledError, web.HTTPException):
            raise
        except Exception as error:
            if isinstance(error, ConnectionError) and request.transport is None:
                return web.Response(status=400)  # it left, or was cut off, in the middle: nobody reads this
            LOG.error("Request failed: %s", type(error).__name__, exc_info=error)
            response = web.json_response(
                ApiError("internal", "Something went wrong on the TV").body(), status=500
            )
        if not response.prepared:
            for key, value in self._headers(html=False).items():
                response.headers.setdefault(key, value)
        return response

    @staticmethod
    def _headers(html: bool) -> dict[str, str]:
        return {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"
            if html
            else "default-src 'none'; frame-ancestors 'none'; sandbox",
        }

    def _check_browser(self, request: web.Request, origin: str) -> None:
        expected_host = urlsplit(origin).netloc.lower()
        if request_host(request) != expected_host:
            raise ApiError("forbidden", "Wrong host")
        sent = request.headers.get("Origin")
        upgrade = request.headers.get("Upgrade", "").lower() == "websocket"
        if sent is not None and sent.lower() != origin:
            raise ApiError("forbidden", "Wrong origin")
        if sent is None and (request.method not in SAFE_METHODS or upgrade):
            raise ApiError("forbidden", "An Origin header is required")
        site = request.headers.get("Sec-Fetch-Site")
        if site is not None and site not in ("same-origin", "none"):
            raise ApiError("forbidden", "Cross-site requests are refused")

    # -- helpers ------------------------------------------------------------------------------------

    def address(self, request: web.Request) -> str:
        if self.listener == "browser":
            forwarded = request.headers.get("X-Forwarded-For")
            if forwarded:
                return forwarded.split(",")[-1].strip()[:64]
        return request.remote or "unknown"

    def auth(self, request: web.Request) -> Principal:
        if self.listener == "native":
            header = request.headers.get("Authorization", "")
            secret = header[7:].strip() if header.lower().startswith("bearer ") else None
        else:
            secret = request.cookies.get(SESSION_COOKIE)
        principal = self.receiver.authenticate(secret, self.transport)
        if principal is None:
            raise ApiError("unauthorized", "Pair this phone or join as a guest first")
        connections.known(request)
        if (
            self.listener == "browser"
            and request.method not in SAFE_METHODS
            and not same(request.headers.get(CSRF_HEADER), self.receiver.csrf(principal))
        ):
            raise ApiError("forbidden", "Missing or wrong CSRF token; reload the page")
        return principal

    async def body(self, request: web.Request) -> Any:
        limit = self.receiver.config.max_body
        if request.content_length is not None and request.content_length > limit:
            raise ApiError("too_large", "The request is too large")
        raw = await _read_bounded(request, limit)
        if len(raw) > limit:
            raise ApiError("too_large", "The request is too large")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as error:
            raise ApiError("invalid_request", "The body is not valid JSON") from error
        if not isinstance(data, dict):
            raise ApiError("invalid_request", "The body must be a JSON object")
        return data

    def set_cookie(self, response: web.StreamResponse, secret: str, max_age: int) -> None:
        response.set_cookie(
            SESSION_COOKIE, secret, path="/", secure=True, httponly=True, samesite="Strict", max_age=max_age
        )

    def clear_cookie(self, response: web.StreamResponse) -> None:
        response.set_cookie(
            SESSION_COOKIE, "", path="/", secure=True, httponly=True, samesite="Strict", max_age=0
        )

    # -- routes: info, pairing, guests, session -----------------------------------------------------

    async def info(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.info())

    async def pair_start(self, request: web.Request) -> web.StreamResponse:
        body = await self.body(request)
        started = self.receiver.pair_start(body, address=self.address(request), transport=self.transport)
        connections.known(request)  # it had the code that the TV shows
        return _json(started)

    async def pair_get(self, request: web.Request) -> web.StreamResponse:
        try:
            wait = float(request.query.get("wait", "25"))
        except ValueError as error:
            raise ApiError("invalid_request", "wait must be a number of seconds") from error
        wait = max(0.0, min(wait, 25.0))
        self.receiver.pairing.get(request.match_info["pairing_id"])  # only who started it has the id
        connections.known(request)
        result = await self.receiver.pair_wait(
            request.match_info["pairing_id"], wait=wait, transport=self.transport
        )
        secret = result.pop("token", None)
        if secret is not None and self.listener == "native":
            result["token"] = secret  # returned exactly once
        response = _json(result)
        if secret is not None and self.listener == "browser":
            self.set_cookie(response, secret, DEVICE_COOKIE_AGE)
        return response

    async def pair_cancel(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.pair_cancel(request.match_info["pairing_id"]))

    async def guest_join(self, request: web.Request) -> web.StreamResponse:
        if self.listener != "browser":
            raise ApiError("forbidden", "Guests join from the browser page")
        body = await self.body(request)
        result, secret = self.receiver.guest_join(body, address=self.address(request))
        connections.known(request)
        response = _json(result)
        expires = self.receiver.guests.current()
        age = int(max(60, (expires.expires if expires else 0) - self.receiver.clock.time()))
        self.set_cookie(response, secret, age)
        return response

    async def session_get(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.session_info(self.auth(request)))

    async def session_delete(self, request: web.Request) -> web.StreamResponse:
        self.receiver.sign_out(self.auth(request))
        response = _json({"signed_out": True})
        if self.listener == "browser":
            self.clear_cookie(response)
        return response

    async def session_private(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        body = await self.body(request)
        return _json(self.receiver.set_private(principal, body.get("private")))

    async def session_rotate(self, request: web.Request) -> web.StreamResponse:
        secret = self.receiver.rotate_token(self.auth(request))
        if self.listener == "browser":
            response = _json({"rotated": True})
            self.set_cookie(response, secret, DEVICE_COOKIE_AGE)
            return response
        return _json({"rotated": True, "token": secret})

    # -- resolve and commands -----------------------------------------------------------------------

    async def resolve(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.resolve(principal, await self.body(request)))

    async def commands_post(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.submit(principal, await self.body(request)))

    async def commands_get(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.command_status(self.auth(request), request.match_info["command_id"]))

    async def commands_cancel(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.cancel_command(self.auth(request), request.match_info["command_id"]))

    async def commands_queue(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.command_to_queue(self.auth(request), request.match_info["command_id"]))

    async def commands_show(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.command_show(self.auth(request), request.match_info["command_id"]))

    # -- state and events ---------------------------------------------------------------------------

    async def state(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.snapshot(self.auth(request)))

    async def events(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        ws = web.WebSocketResponse(heartbeat=30.0, max_msg_size=65536)
        await ws.prepare(request)
        sub, snapshot = self.receiver.subscribe(principal, "ws")

        async def pump() -> None:
            await ws.send_json(snapshot)
            while True:
                message = await sub.queue.get()
                if message is None:
                    break
                await ws.send_json(message)
            reason = sub.close_reason or "closed"
            await ws.close(code=CLOSE_CODES.get(reason, 1000), message=reason.encode()[:120])

        sender = asyncio.ensure_future(pump())
        try:
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(message.data)
                    if not isinstance(data, dict):
                        raise ApiError("invalid_request", "Messages are JSON objects")
                    if data.get("type") == "mirror_signal":
                        await self.receiver.mirror_signal(sub.principal, data)
                    elif data.get("type") == "ping":
                        sub.push({"type": "pong"})
                    else:
                        raise ApiError("invalid_request", "Unknown message")
                except ApiError as error:
                    sub.push({"type": "error", **error.body()})
                except (ValueError, SchemaError) as error:
                    sub.push({"type": "error", **ApiError("invalid_request", str(error)[:200]).body()})
        finally:
            lost = None
            if ws.close_code == WSCloseCode.ABNORMAL_CLOSURE:  # no goodbye, or no answer to our heartbeat
                lost = type(ws.exception()).__name__ if ws.exception() else "no goodbye"
            self.receiver.unsubscribe(sub, lost)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(sender, 2.0)
            sender.cancel()
        return ws

    # -- the assistant (voice.py) --------------------------------------------------------------------

    async def assist_get(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.voice.status(self.auth(request)))

    async def assist_session(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        ws = web.WebSocketResponse(
            heartbeat=ASSIST_LIMITS["heartbeat"], max_msg_size=ASSIST_LIMITS["message_max"], compress=False
        )
        if not ws.can_prepare(request):
            raise ApiError("invalid_request", "This address is a WebSocket")
        session = self.receiver.voice.open(principal)
        sender = None
        try:
            await ws.prepare(request)
            sender = asyncio.ensure_future(self._assist_out(request, ws, session))
            async for message in ws:
                if message.type == WSMsgType.TEXT:
                    session.text(message.data)
                elif message.type == WSMsgType.BINARY:
                    await session.audio(message.data)
        finally:
            session.lost()
            if sender is not None:
                sender.cancel()
        return ws

    @staticmethod
    async def _assist_out(request: web.Request, ws: web.WebSocketResponse, session: Session) -> None:
        try:
            while (message := await session.outbox.get()) is not None:
                async with asyncio.timeout(VOICE_SEND_TIMEOUT):
                    await ws.send_json(message)
            # Not ``ws.close``: that closes the connection under audio still on its way, and the phone would
            # get a reset instead of the last message. The reader takes the audio until the phone closes too.
            async with asyncio.timeout(VOICE_SEND_TIMEOUT):
                await ws.send_frame(session.close_code.to_bytes(2, "big"), WSMsgType.CLOSE)
            await asyncio.sleep(VOICE_CLOSE_TIMEOUT)
        except OSError:  # it does not read, or is gone
            LOG.info("A phone's voice socket broke")
        if request.transport is not None:
            request.transport.abort()

    # -- queue, control, remote ---------------------------------------------------------------------

    async def queue_get(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.queue_wire(self.auth(request)))

    async def queue_move(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(self.receiver.queue_move(principal, await self.body(request)))

    async def queue_skip(self, request: web.Request) -> web.StreamResponse:
        return _json(await self.receiver.queue_skip(self.auth(request)))

    async def queue_clear(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.queue_clear(self.auth(request)))

    async def queue_remove(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.queue_remove(self.auth(request), request.match_info["item_id"]))

    async def queue_retry(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.queue_retry(self.auth(request), request.match_info["item_id"]))

    async def control(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.control(principal, await self.body(request)))

    async def remote(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.remote_key(principal, await self.body(request)))

    async def remote_text(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.remote_text(principal, await self.body(request)))

    async def remote_power(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.remote_power(principal, await self.body(request)))

    # -- photos, transfers, mirror ------------------------------------------------------------------

    async def photos_control(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.photos_control(principal, await self.body(request)))

    async def immich_albums(self, request: web.Request) -> web.StreamResponse:
        return _json(await self.receiver.immich_albums(self.auth(request)))

    async def immich_album(self, request: web.Request) -> web.StreamResponse:
        return _json(await self.receiver.immich_album(self.auth(request), request.match_info["album_id"]))

    async def transfers_post(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.transfer_create(principal, await self.body(request)))

    async def transfers_put(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        chunk = self.receiver.config.transfer_chunk
        try:
            offset = int(request.query.get("offset", ""))
        except ValueError as error:
            raise ApiError("invalid_request", "offset is required") from error
        if offset < 0:
            raise ApiError("invalid_request", "offset is required")
        if request.content_length is not None and request.content_length > chunk:
            raise ApiError("too_large", "Send the file in smaller pieces")
        data = await _read_bounded(request, chunk)
        result = await self.receiver.transfer_write(
            principal, request.match_info["transfer_id"], offset, data
        )
        return _json(result)

    async def transfers_delete(self, request: web.Request) -> web.StreamResponse:
        return _json(
            await self.receiver.transfer_cancel(self.auth(request), request.match_info["transfer_id"])
        )

    async def mirror_post(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.mirror_start(principal, await self.body(request)))

    async def mirror_delete(self, request: web.Request) -> web.StreamResponse:
        return _json(await self.receiver.mirror_stop(self.auth(request), request.match_info["mirror_id"]))

    async def mirror_stats(self, request: web.Request) -> web.StreamResponse:
        return _json(await self.receiver.mirror_stats(self.auth(request), request.match_info["mirror_id"]))

    # -- history, players, art ----------------------------------------------------------------------

    async def history_get(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.history_list(self.auth(request)))

    async def history_clear(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.history_clear(self.auth(request)))

    async def history_delete(self, request: web.Request) -> web.StreamResponse:
        return _json(self.receiver.history_delete(self.auth(request), request.match_info["history_id"]))

    async def players_get(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.players_list(principal, request.query.get("type")))

    async def players_default(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        return _json(await self.receiver.players_set_default(principal, await self.body(request)))

    # -- browser access, from the owner's phone ------------------------------------------------------

    def configurer(self, request: web.Request) -> None:
        """A phone the owner allowed to set the TV up, over the pinned native connection: what
        browsers may do is never decided from a browser."""
        principal = self.auth(request)
        principal.require_role("device")
        if self.listener != "native":
            raise ApiError("forbidden", "Set up browser access from the Android app or on the TV")
        principal.require("configure", "The TV owner has not allowed this phone to set up the TV")

    async def settings_get(self, request: web.Request) -> web.StreamResponse:
        self.configurer(request)
        return _json(self.receiver.device_settings())

    async def settings_put(self, request: web.Request) -> web.StreamResponse:
        self.configurer(request)
        body = await self.body(request)
        schemas.validate("settings_put", body)
        return _json(await self.receiver.settings_set(body["key"], body["value"]))

    async def browser_get(self, request: web.Request) -> web.StreamResponse:
        self.configurer(request)
        return _json(self.receiver.browser.view())

    async def browser_off(self, request: web.Request) -> web.StreamResponse:
        self.configurer(request)
        return _json(await self.receiver.browser_off())

    async def browser_test(self, request: web.Request) -> web.StreamResponse:
        self.configurer(request)
        return _json({"check": await self.receiver.browser.test()})

    async def browser_config(self, request: web.Request) -> web.StreamResponse:
        self.configurer(request)
        return _json(self.receiver.browser.config(request.query.get("proxy")))

    async def art(self, request: web.Request) -> web.StreamResponse:
        principal = self.auth(request)
        body, content_type = await self.receiver.art_fetch(principal, request.match_info["opaque"])
        return web.Response(
            body=body,
            content_type=content_type,
            headers={
                "Cache-Control": "private, max-age=3600",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )
