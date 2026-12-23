"""In-memory stand-ins for the unit level: no socket, process, bus or server."""

from __future__ import annotations

import asyncio
from typing import Any

from couchloom_media.immich import ImmichError
from couchloom_media.music_assistant import MAError
from couchloom_protocol.ports import ControlResult, FetchResult, PhotoAlbum, PhotoItem, Problem

from couchloom_adapters.bridge import BridgeError


def page(status: int = 200, content_type: str | None = "text/html", body: bytes | str = b"", final=None):
    return (status, content_type, body.encode() if isinstance(body, str) else body, final)


class StubFetcher:
    """``SafeFetcher``: ``pages`` maps a URL to ``page(...)`` or a ``FetchResult``; ``blocked`` maps a
    URL to the ``Problem`` its address check gives. Unknown URLs answer 404."""

    def __init__(self, pages: dict | None = None, blocked: dict | None = None):
        self.pages = dict(pages or {})
        self.blocked = dict(blocked or {})
        self.checked: list[str] = []
        self.fetched: list[tuple[str, dict | None, bool]] = []

    async def check(self, url: str) -> Problem | None:
        self.checked.append(url)
        return self.blocked.get(url)

    async def fetch(self, url, *, method="GET", max_bytes=1_048_576, headers=None, truncate=False):
        self.fetched.append((url, dict(headers) if headers else None, truncate))
        if url in self.blocked:
            return FetchResult(False, problem=self.blocked[url])
        found = self.pages.get(url)
        if isinstance(found, FetchResult):
            return found
        if found is None:
            return FetchResult(True, 404, "text/plain", url, b"")
        status, ctype, body, final = found
        return FetchResult(True, status, ctype, final or url, body)


class StubBridge:
    """The parts of ``BridgeLink`` the adapters use, with a scripted snapshot and replies."""

    def __init__(self, apps: list[dict] | None = None, *, sendspin: str | None = None):
        self.snapshot: dict[str, Any] | None = {"type": "state", "apps": apps or []}
        if sendspin:
            self.snapshot["sendspin"] = {"player_id": sendspin}
        self.listeners: list = []
        self.last_error: str | None = None
        self.reachable = True
        self.controls: list[tuple[str, dict]] = []
        self.requests: list[tuple[str, dict]] = []
        self.closed = False
        self.replies: dict[str, Any] = {}  # command -> result, or a BridgeError to raise

    async def close(self) -> None:
        self.closed = True

    def subscribe(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def push(self, apps: list[dict]) -> None:
        self.snapshot = {"type": "state", "apps": apps}
        for listener in list(self.listeners):
            listener(self.snapshot)

    def app(self, app_id: str):
        for entry in (self.snapshot or {}).get("apps", []):
            if entry.get("id") == app_id:
                return entry
        return None

    async def fresh_app(self, app_id: str):
        if not self.reachable:
            self.last_error = self.last_error or "The Bigscreen Bridge is not running"
            return None
        return self.app(app_id)

    def _reply(self, command: str):
        reply = self.replies.get(command)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    async def control(self, command: str, **arguments):
        self.controls.append((command, arguments))
        return self._reply(command)

    async def ws_request(self, command: str, **arguments):
        self.requests.append((command, arguments))
        return self._reply(command)

    async def open_app(self, app, content_type, content_id, *, rid):
        return await self.ws_request(
            "open", rid=rid, app=app, content_type=content_type, content_id=content_id
        )


def sent(code: str = "timeout") -> BridgeError:
    return BridgeError(code, "The bridge did not answer in time", sent=True)


def not_sent(code: str = "not_ready") -> BridgeError:
    return BridgeError(code, "Not ready", sent=False)


class FakeMAClient:
    """Music Assistant client: ``handlers`` maps a command to a value, a callable or an MAError."""

    def __init__(self, handlers: dict | None = None):
        self.handlers = dict(handlers or {})
        self.listeners: list = []
        self.commands: list[tuple[str, dict]] = []

    async def command(self, name: str, **args):
        self.commands.append((name, args))
        handler = self.handlers.get(name)
        if isinstance(handler, BaseException):
            raise handler
        if callable(handler):
            return handler(**args)
        return handler

    def event(self, name: str, data: Any) -> None:
        for listener in list(self.listeners):
            listener({"event": name, "data": data})


class FakeMusic:
    """``MusicAssistantConnection``: settings, rooms and one client (or an error)."""

    def __init__(self, client: FakeMAClient | None = None, *, rooms: dict | None = None, configured=True):
        self.client = client or FakeMAClient()
        self.rooms = dict(rooms or {})
        self.configured = configured
        self.error: MAError | None = None

    def settings(self):
        return {"url": "http://ma.home.example:8095", "token": "t"} if self.configured else None

    def players(self) -> dict[str, str]:
        return dict(self.rooms)

    async def get_client(self):
        if self.error is not None:
            raise self.error
        return self.client


def ma_down(sent: bool = False) -> MAError:
    return MAError("provider_unavailable", "Music Assistant cannot be reached", sent)


class StubHttp:
    def __init__(self, origin: str = "https://photos.home.example", prefix: str = ""):
        self.origin = origin
        self.prefix = prefix


class StubPhotos:
    """``ImmichPhotoSource``: one album and loose assets, in memory."""

    def __init__(self, album_id: str, title: str, assets: list[str], *, extra: list[str] = (), http=True):
        self.http = StubHttp() if http else None
        self.album_id = album_id
        self.title = title
        self.order = list(assets)
        self.known = set(assets) | set(extra)
        self.videos: dict[str, float] = {}
        self.shares: dict[str, tuple[str | None, list[str]]] = {}
        self.error: ImmichError | None = None
        self.album_error: ImmichError | None = None
        self.status_result = ControlResult(True)
        self.album_reads = 0

    def item(self, asset_id: str) -> PhotoItem:
        if asset_id in self.videos:
            return PhotoItem(asset_id, "video", self.videos[asset_id])
        return PhotoItem(asset_id, "photo")

    async def status(self) -> ControlResult:
        return self.status_result

    async def items(self, ids):
        if self.error:
            raise self.error
        return [self.item(i) for i in dict.fromkeys(ids) if i in self.known]

    async def album(self, album_id: str):
        self.album_reads += 1
        if self.album_error:
            raise self.album_error
        if self.error:
            raise self.error
        if album_id != self.album_id:
            raise ImmichError("no_match", "Not an Immich album")
        return PhotoAlbum(album_id, self.title, len(self.order)), [self.item(a) for a in self.order]

    async def shared_link(self, key: str):
        if key not in self.shares:
            raise ImmichError("sign_in_required", "This share link is not valid")
        return self.shares[key]


async def until(condition, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)
