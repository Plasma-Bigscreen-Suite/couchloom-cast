"""Read-only Immich: a ``PhotoSource`` whose HTTP layer cannot write, and its ``Connection``.

Plasma Ambient's Immich client (``plasma-ambient/src/service/immichclient.cpp``) only asks for
random matching photos (``POST /api/search/random``); it has no way to show one exact asset, an
album in its order, or an album from a chosen photo. So this is a dedicated reader that reuses
Ambient's read-only patterns (``x-api-key`` header, ``GET /api/server/version`` first, the same
permission names, never anything but reads) and never touches Ambient's own settings file.

Structural guarantee: ``ReadOnlyHttp.request`` checks the method and path against
``ALLOWED`` *before* any socket is opened, and the class has no other way to send. The only
non-GET request is the documented read-only ``POST /api/search/metadata`` (an album listing for
servers that no longer embed assets in ``GET /api/albums/{id}``), and its body is checked
against a closed set of keys. Redirects are followed by hand only within the same origin and
only onto allowed GET paths. The network tests record every request a fake server receives and
assert there is no other method or path.

Permissions the key needs: ``album.read`` (album list and contents), ``asset.read`` (asset
details), ``asset.view`` (thumbnails and previews), ``asset.download`` (originals and video),
``sharedLink.read`` only for share links. Nothing else.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

import aiohttp
from couchloom_protocol.ports import ControlResult, PhotoAlbum, PhotoItem, Problem, ServiceStatus

from .private import read_private_json, remove, write_private_json

UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
ASSET_ID = re.compile(UUID)
SHARE_KEY = re.compile(r"[A-Za-z0-9_-]{8,128}")
ALLOWED = (
    ("GET", re.compile(r"/api/server/(version|ping|about)")),
    ("GET", re.compile(r"/api/albums")),
    ("GET", re.compile(rf"/api/albums/{UUID}")),
    ("GET", re.compile(rf"/api/assets/{UUID}")),
    ("GET", re.compile(rf"/api/assets/{UUID}/(thumbnail|original|video/playback)")),
    ("GET", re.compile(r"/api/shared-links/me")),
    ("POST", re.compile(r"/api/search/metadata")),
)
SEARCH_KEYS = frozenset(("albumIds", "page", "size", "order", "withExif", "type", "visibility"))
MAX_JSON = 16 * 1024 * 1024
MAX_THUMB = 16 * 1024 * 1024


class ReadOnlyViolation(Exception):
    """Raised before any I/O for a request outside the allow-list. A bug, never user input."""


def allowed(method: str, path: str) -> bool:
    return any(method == m and pattern.fullmatch(path) for m, pattern in ALLOWED)


class ImmichError(Exception):
    def __init__(self, code: str, message: str, status: int = 0):
        super().__init__(message)
        self.code = code
        self.status = status


class ReadOnlyHttp:
    def __init__(self, base_url: str, api_key: str, *, timeout: float = 15.0):
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ValueError("The Immich address must be http(s)://host[:port]")
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.prefix = parts.path.rstrip("/")
        self._key = api_key
        self.timeout = timeout

    def _check(self, method: str, path: str, body: Mapping[str, Any] | None) -> None:
        if not allowed(method, path):
            raise ReadOnlyViolation(f"{method} {path} is not a read the TV may make")
        if method == "POST":
            if not isinstance(body, Mapping) or set(body) - SEARCH_KEYS:
                raise ReadOnlyViolation("Only album listings may be searched")
        elif body is not None:
            raise ReadOnlyViolation("Reads carry no body")

    async def _open(
        self,
        session: aiohttp.ClientSession,
        method: str,
        path: str,
        query: Mapping[str, str] | None,
        body: Mapping[str, Any] | None,
        key: bool,
    ) -> aiohttp.ClientResponse:
        self._check(method, path, body)
        url = self.origin + self.prefix + path + (("?" + urlencode(query)) if query else "")
        headers = {"Accept": "application/json"}
        if key:
            headers["x-api-key"] = self._key
        for _ in range(4):
            response = await session.request(method, url, headers=headers, json=body, allow_redirects=False)
            if response.status not in (301, 302, 303, 307, 308):
                return response
            location = urljoin(url, response.headers.get("Location", ""))
            response.release()
            parts = urlsplit(location)
            if f"{parts.scheme}://{parts.netloc}" != self.origin:
                raise ImmichError("blocked_address", "The server redirected outside itself")
            path = parts.path[len(self.prefix) :] if parts.path.startswith(self.prefix) else parts.path
            method, body = "GET", None
            self._check(method, path, None)
            url = location
        raise ImmichError("provider_unavailable", "Too many redirects")

    def _session(self) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self.timeout),
            cookie_jar=aiohttp.DummyCookieJar(),
            trust_env=False,
        )

    async def json(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        body: Mapping[str, Any] | None = None,
        key: bool = True,
    ) -> Any:
        try:
            async with self._session() as session:
                response = await self._open(session, method, path, query, body, key)
                async with response:
                    _raise_for(response.status)
                    return json.loads(await _whole(response, MAX_JSON, "The server's answer is too large"))
        except ImmichError:
            raise
        except TimeoutError as exc:
            raise ImmichError("timeout", "The Immich server did not answer in time") from exc
        except (aiohttp.ClientError, OSError, ValueError) as exc:
            raise ImmichError("provider_unavailable", "The Immich server cannot be reached") from exc

    async def bytes(
        self, path: str, *, query: Mapping[str, str] | None = None, limit: int = MAX_THUMB
    ) -> tuple[bytes, str]:
        try:
            async with self._session() as session:
                response = await self._open(session, "GET", path, query, None, True)
                async with response:
                    _raise_for(response.status)
                    return await _whole(response, limit, "The picture is too large"), response.content_type
        except ImmichError:
            raise
        except (TimeoutError, aiohttp.ClientError, OSError) as exc:
            raise ImmichError("provider_unavailable", "The Immich server cannot be reached") from exc

    async def stream(self, path: str) -> AsyncIterator[bytes]:
        session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, sock_read=self.timeout),
            cookie_jar=aiohttp.DummyCookieJar(),
            trust_env=False,
        )
        try:
            response = await self._open(session, "GET", path, None, None, True)
            async with response:
                _raise_for(response.status)
                async for chunk in response.content.iter_chunked(262144):
                    yield chunk
        finally:
            await session.close()


async def _whole(response: aiohttp.ClientResponse, limit: int, too_large: str) -> bytes:
    """The body to its end. ``content.read(n)`` gives only what has arrived so far. One that breaks off
    is aiohttp's ``ClientPayloadError``, so nobody gets, or keeps, a part of a picture."""
    data = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        data += chunk
        if len(data) > limit:
            raise ImmichError("too_large", too_large)
    return bytes(data)


def _raise_for(status: int) -> None:
    if status < 400:
        return
    if status == 401:
        raise ImmichError("sign_in_required", "Immich refused the API key", status)
    if status == 403:
        raise ImmichError("sign_in_required", "The API key lacks a needed permission", status)
    if status in (400, 404):
        raise ImmichError("no_match", "Immich has no such item for this key", status)
    raise ImmichError("provider_unavailable", "The Immich server reported an error", status)


def _duration(value: Any) -> float | None:
    """Immich writes ``"0:00:24.000000"``; ``None`` or ``"0:00:00.00000"`` for photos."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)", value)
    if not match:
        return None
    seconds = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
    return seconds or None


def item_from(asset: Mapping[str, Any]) -> PhotoItem | None:
    asset_id = asset.get("id")
    if not isinstance(asset_id, str) or not ASSET_ID.fullmatch(asset_id):
        return None
    if asset.get("isTrashed") or asset.get("visibility") in ("locked", "hidden"):
        return None
    exif = asset.get("exifInfo") or {}
    kind = "video" if asset.get("type") == "VIDEO" else "photo"
    location = exif.get("city") or exif.get("state") or exif.get("country")
    width = exif.get("exifImageWidth") or asset.get("width")
    height = exif.get("exifImageHeight") or asset.get("height")
    return PhotoItem(
        asset_id=asset_id,
        kind=kind,
        duration=_duration(asset.get("duration")) if kind == "video" else None,
        location=location if isinstance(location, str) else None,
        width=width if isinstance(width, int) else None,
        height=height if isinstance(height, int) else None,
    )


class ImmichPhotoSource:
    """``PhotoSource`` over ``ReadOnlyHttp``. ``http`` is None until a server is configured."""

    def __init__(self, http: ReadOnlyHttp | None = None):
        self.http = http

    def _need(self) -> ReadOnlyHttp:
        if self.http is None:
            raise ImmichError("provider_unavailable", "Immich is not set up on this TV")
        return self.http

    async def status(self) -> ControlResult:
        try:
            await self._need().json("GET", "/api/server/version", key=False)
            await self._need().json("GET", "/api/albums")
        except ImmichError as exc:
            return ControlResult(False, Problem(exc.code, str(exc)))
        return ControlResult(True)

    async def albums(self) -> Sequence[PhotoAlbum]:
        data = await self._need().json("GET", "/api/albums")
        result = []
        for album in data if isinstance(data, list) else []:
            if (
                isinstance(album, dict)
                and isinstance(album.get("id"), str)
                and ASSET_ID.fullmatch(album["id"])
            ):
                result.append(
                    PhotoAlbum(
                        album["id"],
                        str(album.get("albumName") or "")[:200],
                        int(album.get("assetCount") or 0),
                    )
                )
        return result

    async def album(self, album_id: str) -> tuple[PhotoAlbum, list[PhotoItem]]:
        if not ASSET_ID.fullmatch(album_id or ""):
            raise ImmichError("no_match", "Not an Immich album")
        http = self._need()
        data = await http.json("GET", f"/api/albums/{album_id}", query={"withoutAssets": "false"})
        if not isinstance(data, dict):
            raise ImmichError("provider_unavailable", "Unexpected answer from Immich")
        count = int(data.get("assetCount") or 0)
        assets = data.get("assets")
        if not isinstance(assets, list) or (not assets and count):
            assets = await self._search_album(album_id, data.get("order"))
        items = [i for i in (item_from(a) for a in assets if isinstance(a, dict)) if i is not None]
        album = PhotoAlbum(album_id, str(data.get("albumName") or "")[:200], len(items))
        return album, items

    async def _search_album(self, album_id: str, order: Any) -> list[dict]:
        found: list[dict] = []
        page: Any = 1
        while page and len(found) < 20000:
            body = {
                "albumIds": [album_id],
                "page": int(page),
                "size": 1000,
                "withExif": True,
                "order": "asc" if order == "asc" else "desc",
            }
            data = await self._need().json("POST", "/api/search/metadata", body=body)
            assets = (data or {}).get("assets") or {}
            found.extend(a for a in assets.get("items") or [] if isinstance(a, dict))
            page = assets.get("nextPage")
        return found

    async def album_items(self, album_id: str) -> Sequence[PhotoItem]:
        return (await self.album(album_id))[1]

    async def items(self, asset_ids: Sequence[str]) -> Sequence[PhotoItem]:
        """Exactly the assets asked for that this key may read, in the order asked."""
        http = self._need()
        wanted = [a for a in dict.fromkeys(asset_ids) if isinstance(a, str) and ASSET_ID.fullmatch(a)]

        gate = asyncio.Semaphore(8)

        async def one(asset_id: str) -> PhotoItem | None:
            try:
                async with gate:
                    data = await http.json("GET", f"/api/assets/{asset_id}")
            except ImmichError as exc:
                if exc.code == "no_match":
                    return None
                raise
            item = item_from(data) if isinstance(data, dict) else None
            return item if item is not None and item.asset_id == asset_id else None

        found = await asyncio.gather(*(one(a) for a in wanted[:500]))
        return [i for i in found if i is not None]

    async def shared_link(self, key: str) -> tuple[str | None, list[str]]:
        """(album id or None, asset ids) of a share link, to be re-checked with ``items``."""
        if not SHARE_KEY.fullmatch(key or ""):
            raise ImmichError("invalid_url", "Not an Immich share link")
        data = await self._need().json("GET", "/api/shared-links/me", query={"key": key})
        if not isinstance(data, dict):
            raise ImmichError("provider_unavailable", "Unexpected answer from Immich")
        album = data.get("album") if isinstance(data.get("album"), dict) else None
        assets = [a.get("id") for a in data.get("assets") or [] if isinstance(a, dict)]
        return (album.get("id") if album else None), [a for a in assets if isinstance(a, str)]

    async def thumbnail(self, asset_id: str, size: str = "preview") -> tuple[bytes, str] | None:
        if not ASSET_ID.fullmatch(asset_id or "") or size not in ("thumbnail", "preview", "fullsize"):
            return None
        try:
            return await self._need().bytes(f"/api/assets/{asset_id}/thumbnail", query={"size": size})
        except ImmichError:
            return None

    async def original(self, asset_id: str) -> AsyncIterator[bytes]:
        if not ASSET_ID.fullmatch(asset_id or ""):
            raise ImmichError("no_match", "Not an Immich asset")
        async for chunk in self._need().stream(f"/api/assets/{asset_id}/original"):
            yield chunk

    async def video(self, asset_id: str) -> AsyncIterator[bytes]:
        """The server's transcoded playback stream of a video asset."""
        if not ASSET_ID.fullmatch(asset_id or ""):
            raise ImmichError("no_match", "Not an Immich asset")
        async for chunk in self._need().stream(f"/api/assets/{asset_id}/video/playback"):
            yield chunk


class ImmichConnection:
    """T13 row. Credentials live in ``<config>/media/immich.json`` (0600) and are never returned."""

    id = "immich"

    def __init__(self, config_dir: Path, source: ImmichPhotoSource):
        self.path = Path(config_dir) / "media" / "immich.json"
        self.source = source
        self._last: ServiceStatus | None = None
        stored = self._load()
        if stored:
            source.http = ReadOnlyHttp(stored["url"], stored["api_key"])

    def _load(self) -> dict | None:
        try:
            data = read_private_json(self.path)
        except (PermissionError, ValueError):
            return None
        if data and isinstance(data.get("url"), str) and isinstance(data.get("api_key"), str):
            return data
        return None

    @property
    def server_origin(self) -> str | None:
        return self.source.http.origin if self.source.http else None

    def describe(self) -> Mapping[str, Any]:
        stored = self._load()
        return {
            "id": self.id,
            "name": "Immich",
            "fields": [
                {
                    "key": "url",
                    "label": "Server address",
                    "secret": False,
                    "value": stored["url"] if stored else None,
                },
                {"key": "api_key", "label": "API key", "secret": True, "set": bool(stored)},
            ],
            "permissions": ["album.read", "asset.read", "asset.view", "asset.download"],
            "note": "Read-only: Couchloom Cast never uploads, edits, deletes, tags or favourites.",
        }

    async def status(self) -> ServiceStatus:
        if self.source.http is None:
            return ServiceStatus(self.id, "Immich", "not_configured")
        return self._last or ServiceStatus(self.id, "Immich", "connected", "Not tested since start-up")

    async def test(self) -> ServiceStatus:
        if self.source.http is None:
            return ServiceStatus(self.id, "Immich", "not_configured")
        result = await self.source.status()
        if result.ok:
            self._last = ServiceStatus(self.id, "Immich", "connected", "Albums can be read")
        else:
            self._last = ServiceStatus(
                self.id, "Immich", "error", result.problem.message if result.problem else None
            )
        return self._last

    async def configure(self, values: Mapping[str, str]) -> ServiceStatus:
        url = str(values.get("url") or "").strip().rstrip("/")
        key = str(values.get("api_key") or "").strip()
        stored = self._load()
        if not key and stored and stored["url"] == url:
            key = stored["api_key"]
        try:
            http = ReadOnlyHttp(url, key)
        except ValueError as exc:
            return ServiceStatus(self.id, "Immich", "error", str(exc))
        if not 16 <= len(key) <= 512 or any(ord(c) < 33 for c in key):
            return ServiceStatus(self.id, "Immich", "error", "Enter the API key created in Immich")
        previous = self.source.http
        self.source.http = http
        status = await self.test()
        if status.state != "connected":
            self.source.http = previous
            return status
        write_private_json(self.path, {"url": url, "api_key": key})
        return status

    async def disconnect(self) -> ServiceStatus:
        remove(self.path)
        self.source.http = None
        self._last = None
        return ServiceStatus(self.id, "Immich", "not_configured")
