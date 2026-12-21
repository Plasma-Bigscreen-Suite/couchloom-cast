"""A fake Immich server that records *every* request (method, path) it receives, including the
ones it does not implement, so tests can assert that nothing but reads ever reached it.

Album "Italian summer": nine assets in album order, item 4 the red bicycle, item 6 a 0:24
video. A share link ``/api/shared-links/me?key=…`` and one asset outside the album. Every
write-like route of the real API answers 200 here on purpose: if the client ever sent one, the
recording would show it.
"""

from __future__ import annotations

import uuid
from typing import Any

from aiohttp import web

from . import fixtures as fx

OUTSIDE = str(uuid.uuid5(uuid.NAMESPACE_URL, "fixture:asset:outside"))
SHARE_KEY = "fixtureShareKey123"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"


def asset(asset_id: str, n: int) -> dict[str, Any]:
    video = asset_id == fx.SUMMER_VIDEO
    return {
        "id": asset_id,
        "type": "VIDEO" if video else "IMAGE",
        "originalFileName": f"IMG_{n:04d}.jpg",
        "duration": "0:00:24.000000" if video else "0:00:00.00000",
        "isTrashed": False,
        "visibility": "timeline",
        "fileCreatedAt": f"2026-07-{n:02d}T10:00:00.000Z",
        "exifInfo": {
            "city": fx.LOCATIONS[n - 1] if n <= 9 else None,
            "exifImageWidth": 4032,
            "exifImageHeight": 3024,
        },
    }


class FakeImmich:
    def __init__(self, *, key: str = fx.IMMICH_KEY, embed_assets: bool = True):
        self.key = key
        self.embed_assets = embed_assets
        self.requests: list[tuple[str, str]] = []
        self.album_ids = list(fx.ITALIAN)
        self.assets = {a: asset(a, n) for n, a in enumerate(fx.ITALIAN, start=1)}
        self.assets[OUTSIDE] = asset(OUTSIDE, 10)
        self.runner: web.AppRunner | None = None
        self.port = 0

    def writes(self) -> list[tuple[str, str]]:
        allowed_post = {"/api/search/metadata"}
        return [(m, p) for m, p in self.requests if m not in ("GET", "HEAD") and p not in allowed_post]

    @web.middleware
    async def _record(self, request: web.Request, handler):
        self.requests.append((request.method, request.path))
        if (
            request.path not in ("/api/server/version", "/api/server/ping", "/api/shared-links/me")
            and request.headers.get("x-api-key") != self.key
        ):
            return web.json_response({"message": "Invalid API key"}, status=401)
        return await handler(request)

    def _album(self) -> dict:
        body = {
            "id": fx.ITALIAN_ALBUM,
            "albumName": "Italian summer",
            "assetCount": len(self.album_ids),
            "order": "asc",
        }
        if self.embed_assets:
            body["assets"] = [self.assets[a] for a in self.album_ids]
        return body

    async def start(self) -> FakeImmich:
        app = web.Application(middlewares=[self._record])
        r = app.router

        async def version(_req: web.Request):
            return web.json_response({"major": 2, "minor": 3, "patch": 1})

        async def albums(_req: web.Request):
            return web.json_response([{k: v for k, v in self._album().items() if k != "assets"}])

        r.add_get("/api/server/version", version)
        r.add_get("/api/albums", albums)

        async def album(req: web.Request):
            if req.match_info["id"] != fx.ITALIAN_ALBUM:
                return web.json_response({"message": "Not found"}, status=400)
            return web.json_response(self._album())

        async def one(req: web.Request):
            found = self.assets.get(req.match_info["id"])
            return (
                web.json_response(found) if found else web.json_response({"message": "Not found"}, status=400)
            )

        async def thumb(req: web.Request):
            if req.match_info["id"] not in self.assets:
                return web.json_response({}, status=400)
            return web.Response(body=JPEG, content_type="image/jpeg")

        async def original(req: web.Request):
            if req.match_info["id"] not in self.assets:
                return web.json_response({}, status=400)
            return web.Response(body=JPEG * 100, content_type="image/jpeg")

        async def search(req: web.Request):
            body = await req.json()
            items = (
                [self.assets[a] for a in self.album_ids]
                if fx.ITALIAN_ALBUM in body.get("albumIds", [])
                else []
            )
            return web.json_response({"assets": {"items": items, "nextPage": None}})

        async def shared(req: web.Request):
            if req.query.get("key") != SHARE_KEY:
                return web.json_response({"message": "Invalid share key"}, status=401)
            return web.json_response({"type": "INDIVIDUAL", "assets": [self.assets[fx.RED_BICYCLE]]})

        async def anything(req: web.Request):  # every other route, writes included: answer 200
            return web.json_response({})

        r.add_get("/api/albums/{id}", album)
        r.add_get("/api/assets/{id}", one)
        r.add_get("/api/assets/{id}/thumbnail", thumb)
        r.add_get("/api/assets/{id}/original", original)
        r.add_get("/api/assets/{id}/video/playback", original)
        r.add_post("/api/search/metadata", search)
        r.add_get("/api/shared-links/me", shared)
        r.add_route("*", "/{tail:.*}", anything)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        return self

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def stop(self) -> None:
        if self.runner:
            await self.runner.cleanup()
