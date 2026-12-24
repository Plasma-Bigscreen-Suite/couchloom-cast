"""Local web servers standing in for public sites: a media host, Cinemeta, YouTube oEmbed and
music pages. Every request is recorded (method, host header, path) so tests can assert what was
and was not fetched.

``MEDIA``: ``/alpine.mp4`` (an MP4 header), ``/show/master.m3u8`` → ``/show/v1.m3u8`` →
``/show/seg0.ts`` (VOD HLS), ``/live/index.m3u8`` (no ENDLIST), ``/drm/master.m3u8``
(SAMPLE-AES), ``/evil/index.m3u8`` (a segment on ``http://127.0.0.1``), ``/signin`` (a page with
a password form), ``/films/the-crossing`` (sign-in page with OpenGraph film metadata),
``/expired.mp4?Expires=…&Signature=…`` (403), ``/gone.mp4`` (410), ``/private.mp4`` (401),
``/to-local`` (302 to 127.0.0.1), ``/to-rebind`` (302 to the rebinding host), ``/fake.mp4``
(HTML served as video/mp4), ``/page`` (OpenGraph ``og:video`` → ``/alpine.mp4``),
``/plain`` (a page with no media), ``/doc.pdf`` (not media), ``/podcast/ep1.mp3`` (an MP3
header), and ``/real/*`` serving files from a directory (real media made by ffmpeg for the mpv
tests).

Shared links: a Netflix title page whose JSON-LD names The Crossing (2023), the iTunes Lookup
answer for a sample show (one episode, audio on the media host), a ``boxd.it`` short link that
redirects to The Crossing's IMDb page, and that page, and a Twitch channel page (``/alpinelight``
on ``www.twitch.tv``) with OpenGraph facts and no stream.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import unquote

from aiohttp import web

from . import fixtures as fx

MP3_HEAD = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + b"\x00" * 4086
MP4_HEAD = (
    b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41"
    + b"\x00\x00\x00\x08free"
    + b"\x00\x00\x10\x00mdat"
    + b"\x00" * 4088
)


class Recorder:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, str]] = []

    @web.middleware
    async def middleware(self, request: web.Request, handler):
        self.requests.append((request.method, request.headers.get("Host", ""), request.path_qs))
        return await handler(request)

    def paths(self) -> list[str]:
        return [p for _m, _h, p in self.requests]


async def start(app: web.Application) -> tuple[web.AppRunner, int]:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, port


def media_app(recorder: Recorder, *, local_port: int = 9, real_dir: Path | None = None) -> web.Application:
    app = web.Application(middlewares=[recorder.middleware])
    r = app.router

    def text(body: str, ctype: str = "text/html", status: int = 200):
        async def handler(_request: web.Request) -> web.Response:
            return web.Response(text=body, content_type=ctype, status=status)

        return handler

    def redirect(location: str):
        async def handler(_request: web.Request) -> web.Response:
            raise web.HTTPFound(location)

        return handler

    async def mp4(_req):
        return web.Response(body=MP4_HEAD, content_type="video/mp4")

    hls = "application/vnd.apple.mpegurl"
    r.add_get("/alpine.mp4", mp4)
    r.add_get(
        "/show/master.m3u8",
        text("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\nv1.m3u8\n", hls),
    )
    r.add_get(
        "/show/v1.m3u8",
        text(
            "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-PLAYLIST-TYPE:VOD\n"
            "#EXTINF:4.0,\nseg0.ts\n#EXTINF:4.0,\nseg1.ts\n#EXT-X-ENDLIST\n",
            hls,
        ),
    )
    r.add_get(
        "/live/index.m3u8",
        text("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:120\n#EXTINF:4.0,\nseg120.ts\n", hls),
    )
    r.add_get(
        "/drm/master.m3u8",
        text(
            '#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://key",KEYFORMAT="com.apple.streamingkeydelivery"\n'
            "#EXTINF:4.0,\nseg0.ts\n#EXT-X-ENDLIST\n",
            hls,
        ),
    )
    r.add_get(
        "/evil/index.m3u8",
        text(
            f"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nhttp://127.0.0.1:{local_port}/secret.ts\n"
            "#EXT-X-ENDLIST\n",
            hls,
        ),
    )
    r.add_get("/evil/master.m3u8", text("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n/evil/index.m3u8\n", hls))
    r.add_get(
        "/signin",
        text(
            "<html><head><title>Sign in</title></head>"
            "<body><form><input type=password name=p></form></body></html>"
        ),
    )
    r.add_get(
        "/films/the-crossing",
        text(
            '<html><head><meta property="og:title" content="The Crossing"><meta property="og:type" '
            'content="video.movie"><title>Sign in to watch</title></head><body><form>'
            '<input type="password"></form></body></html>'
        ),
    )
    r.add_get("/expired.mp4", text("denied", "text/plain", 403))
    r.add_get("/gone.mp4", text("gone", "text/plain", 410))
    r.add_get("/private.mp4", text("who", "text/plain", 401))
    r.add_get("/to-local", redirect(f"http://127.0.0.1:{local_port}/alpine.mp4"))
    r.add_get("/to-rebind", redirect("http://rebind.example/alpine.mp4"))
    r.add_get("/fake.mp4", text("<!doctype html><html><body>not a video</body></html>", "video/mp4"))
    r.add_get(
        "/page",
        text(
            '<html><head><meta property="og:title" content="Harbour at dawn">'
            '<meta property="og:video" content="/alpine.mp4"><meta property="og:image" '
            'content="https://images.example/dawn.jpg"></head><body></body></html>'
        ),
    )
    r.add_get("/plain", text("<html><head><title>Recipes</title></head><body>soup</body></html>"))

    async def pdf(_req):
        return web.Response(body=b"%PDF-1.7\n" + b"0" * 100, content_type="application/pdf")

    r.add_get("/doc.pdf", pdf)

    async def mp3(_req):
        return web.Response(body=MP3_HEAD, content_type="audio/mpeg")

    r.add_get("/podcast/ep1.mp3", mp3)
    if real_dir is not None:
        r.add_static("/real", str(real_dir))
    return app


def redirect_to(location: str):
    async def handler(_request: web.Request) -> web.Response:
        raise web.HTTPFound(location)

    return handler


def text_page(body: str):
    async def handler(_request: web.Request) -> web.Response:
        return web.Response(text=body, content_type="text/html")

    return handler


def sites_app(recorder: Recorder) -> web.Application:
    """Cinemeta, YouTube oEmbed and music pages (all public sites in production)."""
    app = web.Application(middlewares=[recorder.middleware])
    r = app.router

    async def catalog(req: web.Request) -> web.Response:
        kind = req.match_info["kind"]
        query = unquote(req.match_info["query"]).lower()
        metas = []
        if kind == "movie" and query == "the crossing":
            metas = fx.CROSSING
        if kind == "series" and query == "harbour lights":
            metas = [{k: v for k, v in fx.SERIES.items() if k != "videos"}]
        return web.json_response({"metas": metas})

    async def meta(req: web.Request) -> web.Response:
        kind, item = req.match_info["kind"], req.match_info["id"]
        known = [*fx.CROSSING, *fx.NOT_FILMS] if kind == "movie" else [fx.SERIES, fx.SERIES_STUBBED]
        for m in known:
            if m["id"] == item:
                return web.json_response({"meta": m})
        return web.json_response({})  # the live one answers 200 with nothing in it

    async def sparql(req: web.Request) -> web.Response:
        rows = [
            {k: {"type": "literal", "value": v} for k, v in row.items()}
            for item, row in fx.OPEN_DATA.items()
            if f'"{item}"' in req.query["query"]
        ]
        return web.json_response(
            {"results": {"bindings": rows}}, content_type="application/sparql-results+json"
        )

    async def oembed(req: web.Request) -> web.Response:
        url = req.query.get("url", "")
        if fx.ALPINE_ID in url:
            return web.json_response({"title": fx.ALPINE_TITLE, "author_name": "Nature documentary"})
        if fx.VIOLET_YTMUSIC_ID in url:
            return web.json_response({"title": "Violet Hour", "author_name": "June Vale - Topic"})
        return web.json_response({}, status=404)

    async def apple(_req: web.Request) -> web.Response:
        return web.Response(
            content_type="text/html",
            text=(
                '<html><head><meta property="og:title" content="Violet Hour by June Vale">'
                '<meta property="music:musician_description" content="June Vale">'
                '<meta property="music:album" content="Afterglow">'
                '<meta property="music:isrc" content="USCL12400001">'
                "</head><body></body></html>"
            ),
        )

    async def netflix(_req: web.Request) -> web.Response:
        page = {
            "@context": "https://schema.org",
            "@type": "Movie",
            "name": "The Crossing",
            "dateCreated": "2023",
        }
        return web.Response(
            content_type="text/html",
            text=f'<html><head><script type="application/ld+json">{json.dumps(page)}</script></head></html>',
        )

    async def itunes(_req: web.Request) -> web.Response:
        episode = {
            "wrapperType": "podcastEpisode",
            "trackId": 1000600000001,
            "trackName": "Alpine Light, episode 1",
            "collectionName": "Alpine Light Radio",
            "episodeUrl": "https://media.example/podcast/ep1.mp3",
            "releaseDate": "2026-12-01T00:00:00Z",
        }
        return web.json_response({"results": [{"wrapperType": "track", "kind": "podcast"}, episode]})

    # open.spotify.com, in the shape its public page has: links where one expects names
    r.add_get(
        "/track/6violetHourSp",
        text_page(
            '<html><head><meta property="og:title" content="Violet Hour">'
            '<meta property="og:description" content="June Vale · Afterglow · Song · 2024">'
            '<meta name="music:album" content="https://open.spotify.com/album/2afterglow">'
            '<meta name="music:musician" content="https://open.spotify.com/artist/7junevale">'
            '<meta name="music:musician_description" content="June Vale"></head></html>'
        ),
    )
    r.add_get("/s0ngLink", redirect_to("http://open.spotify.com/track/6violetHourSp"))  # spotify.link
    r.add_get("/3Cr0ss", redirect_to("http://www.imdb.com/title/tt9000002/"))  # imdb.to
    r.add_get("/title/80000001", netflix)  # www.netflix.com
    r.add_get("/lookup", itunes)  # itunes.apple.com
    r.add_get(
        "/2a1m", redirect_to("http://www.imdb.com/title/tt9000002/")
    )  # boxd.it (plain: the fake sites speak HTTP)
    r.add_get("/title/tt9000002/", text_page("<html><head><title>The Crossing</title></head></html>"))
    r.add_get(
        "/alpinelight",
        text_page('<html><head><meta property="og:title" content="alpinelight - Twitch"></head></html>'),
    )  # www.twitch.tv
    r.add_get(r"/catalog/{kind}/top/search={query}.json", catalog)
    r.add_get(r"/meta/{kind}/{id}.json", meta)
    r.add_get("/sparql", sparql)
    r.add_get("/oembed", oembed)
    r.add_get("/us/album/afterglow/1440000000", apple)
    return app


class Sites:
    """Starts the media host and the public sites on a ``TestNetwork``."""

    def __init__(self, network, *, real_dir: Path | None = None):
        self.network = network
        self.real_dir = real_dir
        self.media = Recorder()
        self.sites = Recorder()
        self.local = Recorder()
        self.runners: list[web.AppRunner] = []

    async def __aenter__(self) -> Sites:
        local_runner, self.local_port = await start(media_app(self.local))
        media_runner, self.media_port = await start(
            media_app(self.media, local_port=self.local_port, real_dir=self.real_dir)
        )
        sites_runner, self.sites_port = await start(sites_app(self.sites))
        self.runners = [local_runner, media_runner, sites_runner]
        address = self.network.serve("media.example", self.media_port)
        for host in (
            "v3-cinemeta.strem.io",
            "query.wikidata.org",
            "www.youtube.com",
            "music.apple.com",
            "open.spotify.com",
            "spotify.link",
            "imdb.to",
            "www.netflix.com",
            "itunes.apple.com",
            "boxd.it",
            "www.imdb.com",
            "www.twitch.tv",
        ):
            self.network.serve(host, self.sites_port)
        self.network.answer("private.example", ["192.168.1.20"])
        self.network.answer("mixed.example", [address, "10.0.0.5"])
        self.network.answer("rebind.example", [address], ["127.0.0.1"])
        return self

    async def __aexit__(self, *exc) -> None:
        for runner in self.runners:
            await runner.cleanup()

    def url(self, path: str) -> str:
        return f"http://media.example:{self.media_port}{path}"
