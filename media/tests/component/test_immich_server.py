"""Read-only Immich against a fake server on loopback that records every request it receives."""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from aiohttp import web
from couchloom_adapters.testing import fixtures as fx
from couchloom_adapters.testing.fake_immich import JPEG, OUTSIDE, SHARE_KEY, FakeImmich
from couchloom_adapters.testing.web import start

from couchloom_media import immich as immich_module
from couchloom_media.immich import (
    ImmichConnection,
    ImmichError,
    ImmichPhotoSource,
    ReadOnlyHttp,
    ReadOnlyViolation,
)


@pytest.fixture
async def serve():
    """``await serve(routes)``: a one-off server; ``routes`` maps (method, path) to a handler."""
    runners = []

    async def make(routes: dict) -> str:
        app = web.Application()
        for (method, path), handler in routes.items():
            app.router.add_route(method, path, handler)
        runner, port = await start(app)
        runners.append(runner)
        return f"http://127.0.0.1:{port}"

    yield make
    for runner in runners:
        await runner.cleanup()


def answer(data, status: int = 200):
    async def handler(_request):
        return web.json_response(data, status=status)

    return handler


async def test_writes_are_refused_before_any_io(immich):
    http = ReadOnlyHttp(immich.url, fx.IMMICH_KEY)
    for method, path, body in [
        ("PUT", f"/api/assets/{fx.RED_BICYCLE}", {"isFavorite": True}),
        ("DELETE", f"/api/assets/{fx.RED_BICYCLE}", None),
        ("POST", "/api/albums", {"albumName": "x"}),
        ("POST", "/api/search/metadata", {"albumIds": [], "isFavorite": True}),
        ("GET", "/api/albums", {"x": 1}),
    ]:
        with pytest.raises(ReadOnlyViolation):
            await http.json(method, path, body=body)
    assert immich.requests == []


async def test_redirects_stay_on_the_server_and_on_reads(serve):
    async def away(_r):
        raise web.HTTPFound("http://elsewhere.example/api/albums")

    async def sideways(_r):
        raise web.HTTPFound("/api/users/me")

    async def around(_r):
        raise web.HTTPFound("/api/server/ping")

    async def ping(_r):
        return web.json_response({"res": "pong"})

    base = await serve(
        {
            ("GET", "/api/albums"): away,
            ("GET", "/api/server/version"): sideways,
            ("GET", "/api/server/about"): around,
            ("GET", "/api/server/ping"): around,
        }
    )
    http = ReadOnlyHttp(base, fx.IMMICH_KEY)
    with pytest.raises(ImmichError) as info:
        await http.json("GET", "/api/albums")
    assert info.value.code == "blocked_address"
    with pytest.raises(ReadOnlyViolation):
        await http.json("GET", "/api/server/version")
    with pytest.raises(ImmichError) as info:
        await http.json("GET", "/api/server/about")
    assert str(info.value) == "Too many redirects"

    async def around_prefixed(_r):
        raise web.HTTPFound("/photos/api/server/ping")

    prefixed = await serve(
        {("GET", "/photos/api/server/about"): around_prefixed, ("GET", "/photos/api/server/ping"): ping}
    )
    assert await ReadOnlyHttp(prefixed + "/photos", fx.IMMICH_KEY).json("GET", "/api/server/about") == {
        "res": "pong"
    }


async def test_server_failures_become_plain_problems(serve, monkeypatch):
    async def slow(_r):
        await asyncio.sleep(1)
        return web.json_response({})

    async def garbage(_r):
        return web.Response(text="<html>", content_type="text/html")

    base = await serve(
        {
            ("GET", "/api/server/version"): slow,
            ("GET", "/api/server/ping"): garbage,
            ("GET", "/api/albums"): answer({"message": "Forbidden"}, 403),
            (
                "GET",
                f"/api/assets/{fx.RED_BICYCLE}",
            ): answer({"message": "boom"}, 500),
            ("GET", f"/api/assets/{fx.RED_BICYCLE}/thumbnail"): answer({}, 500),
            ("GET", f"/api/assets/{OUTSIDE}/thumbnail"): slow,
            ("GET", "/api/server/about"): answer({"version": "v2.3.1", "notes": "x" * 200}),
        }
    )
    http = ReadOnlyHttp(base, fx.IMMICH_KEY, timeout=0.3)
    cases = [
        ("/api/server/version", "timeout"),
        ("/api/server/ping", "provider_unavailable"),
        ("/api/albums", "sign_in_required"),
        (f"/api/assets/{fx.RED_BICYCLE}", "provider_unavailable"),
    ]
    for path, code in cases:
        with pytest.raises(ImmichError) as info:
            await http.json("GET", path)
        assert info.value.code == code, path
    monkeypatch.setattr(immich_module, "MAX_JSON", 100)
    with pytest.raises(ImmichError) as info:
        await http.json("GET", "/api/server/about")
    assert info.value.code == "too_large"
    with pytest.raises(ImmichError) as info:
        await http.bytes(f"/api/assets/{fx.RED_BICYCLE}/thumbnail")
    assert info.value.code == "provider_unavailable" and info.value.status == 500
    with pytest.raises(ImmichError) as info:
        await http.bytes(f"/api/assets/{OUTSIDE}/thumbnail")
    assert info.value.code == "provider_unavailable" and info.value.status == 0
    dead = ImmichPhotoSource(ReadOnlyHttp("http://127.0.0.1:9", fx.IMMICH_KEY, timeout=2))
    status = await dead.status()
    assert not status.ok and status.problem.code == "provider_unavailable"


def in_parts(body: bytes, kind: str, *, says: int | None = None):
    """A body that comes piece by piece, as a large one does. ``says``: the length it claims."""

    async def handler(request):
        response = web.StreamResponse(headers={"Content-Type": kind})
        response.content_length = len(body) if says is None else says
        await response.prepare(request)
        for at in range(0, len(body), 50_000):
            await response.write(body[at : at + 50_000])
            await asyncio.sleep(0.002)
        if says is not None:
            request.transport.close()
        return response

    return handler


async def test_large_pictures_and_album_lists_come_whole(serve):
    picture = JPEG + os.urandom(900_000)
    albums = [{"id": fx.ITALIAN_ALBUM, "albumName": f"Album {n}", "assetCount": n} for n in range(8000)]
    listing = json.dumps(albums).encode()
    thumbnail = f"/api/assets/{fx.RED_BICYCLE}/thumbnail"
    base = await serve(
        {
            ("GET", thumbnail): in_parts(picture, "image/jpeg"),
            ("GET", "/api/albums"): in_parts(listing, "application/json"),
        }
    )
    http = ReadOnlyHttp(base, fx.IMMICH_KEY)
    source = ImmichPhotoSource(http)
    assert await source.thumbnail(fx.RED_BICYCLE) == (picture, "image/jpeg")
    assert len(listing) > 400_000 and len(await source.albums()) == 8000
    # Exactly as much as is allowed, and one byte more
    assert (await http.bytes(thumbnail, limit=len(picture)))[0] == picture
    with pytest.raises(ImmichError) as info:
        await http.bytes(thumbnail, limit=len(picture) - 1)
    assert info.value.code == "too_large"


async def test_a_picture_that_breaks_off_is_no_picture(serve):
    """So the receiver keeps nothing of it, and asks again the next time."""
    part = JPEG + os.urandom(300_000)
    base = await serve(
        {
            ("GET", f"/api/assets/{fx.RED_BICYCLE}/thumbnail"): in_parts(part, "image/jpeg", says=900_000),
            ("GET", "/api/albums"): in_parts(b"[" + b" " * 300_000, "application/json", says=900_000),
        }
    )
    source = ImmichPhotoSource(ReadOnlyHttp(base, fx.IMMICH_KEY))
    assert await source.thumbnail(fx.RED_BICYCLE) is None
    with pytest.raises(ImmichError) as info:
        await source.albums()
    assert info.value.code == "provider_unavailable"


async def test_albums_assets_share_links_and_pictures(photos, immich):
    assert [(a.title, a.count) for a in await photos.albums()] == [("Italian summer", 9)]
    album, items = await photos.album(fx.ITALIAN_ALBUM)
    assert album.title == "Italian summer" and [i.asset_id for i in items] == fx.ITALIAN
    assert items[5].kind == "video" and items[5].duration == 24.0
    assert await photos.album_items(fx.ITALIAN_ALBUM) == items
    with pytest.raises(ImmichError) as info:
        await photos.album("00000000-0000-4000-8000-000000000000")
    assert info.value.code == "no_match"
    # Exactly the assets asked for, in the order asked, without duplicates or unreadable ones.
    found = await photos.items(
        ["junk", OUTSIDE, fx.RED_BICYCLE, OUTSIDE, "00000000-0000-4000-8000-000000000000"]
    )
    assert [i.asset_id for i in found] == [OUTSIDE, fx.RED_BICYCLE]
    assert await photos.shared_link(SHARE_KEY) == (None, [fx.RED_BICYCLE])
    with pytest.raises(ImmichError) as info:
        await photos.shared_link("wrongShareKey123")
    assert info.value.code == "sign_in_required"
    assert await photos.thumbnail(fx.RED_BICYCLE) == (JPEG, "image/jpeg")
    with pytest.raises(ImmichError) as info:
        await photos.http.bytes(f"/api/assets/{fx.RED_BICYCLE}/thumbnail", limit=len(JPEG) - 1)
    assert info.value.code == "too_large"
    assert await photos.thumbnail("00000000-0000-4000-8000-000000000000", "thumbnail") is None
    assert b"".join([c async for c in photos.original(fx.RED_BICYCLE)]) == JPEG * 100
    assert b"".join([c async for c in photos.video(fx.SUMMER_VIDEO)]) == JPEG * 100
    with pytest.raises(ImmichError) as info:
        [c async for c in photos.original("00000000-0000-4000-8000-000000000000")]
    assert info.value.code == "no_match"
    assert immich.writes() == []
    assert ("GET", f"/api/assets/{fx.RED_BICYCLE}/thumbnail") in immich.requests


async def test_album_listing_by_search_when_assets_are_not_embedded(tmp_path):
    fake = await FakeImmich(embed_assets=False).start()
    try:
        source = ImmichPhotoSource(ReadOnlyHttp(fake.url, fx.IMMICH_KEY))
        album, items = await source.album(fx.ITALIAN_ALBUM)
        assert album.count == 9 and [i.asset_id for i in items] == fx.ITALIAN
        assert ("POST", "/api/search/metadata") in fake.requests and fake.writes() == []
    finally:
        await fake.stop()


async def test_odd_answers_are_tolerated_or_refused(serve):
    album = fx.ITALIAN_ALBUM
    asset = {"id": fx.RED_BICYCLE, "type": "IMAGE"}
    pages = []

    async def search(request):
        body = await request.json()
        pages.append((body["page"], body["order"]))
        if body["page"] == 1:
            return web.json_response({"assets": {"items": [asset, "junk"], "nextPage": "2"}})
        return web.json_response({"assets": {"items": [{**asset, "id": fx.ITALIAN[0]}], "nextPage": None}})

    base = await serve(
        {
            ("GET", "/api/albums"): answer(
                [{"id": album, "albumName": None}, {"id": "nope"}, "junk", {"id": 7}]
            ),
            ("GET", f"/api/albums/{album}"): answer({"albumName": "Italian summer", "assetCount": 2}),
            ("GET", f"/api/albums/{fx.ITALIAN[1]}"): answer(["not", "an", "album"]),
            ("POST", "/api/search/metadata"): search,
            ("GET", f"/api/assets/{fx.RED_BICYCLE}"): answer(["not an asset"]),
            ("GET", f"/api/assets/{fx.ITALIAN[0]}"): answer({**asset, "id": fx.ITALIAN[2]}),
            ("GET", "/api/shared-links/me"): answer(
                {"album": {"id": album}, "assets": [{"id": fx.ITALIAN[0]}, "junk", {"id": 3}]}
            ),
        }
    )
    source = ImmichPhotoSource(ReadOnlyHttp(base, fx.IMMICH_KEY))
    albums = await source.albums()
    assert [(a.id, a.title, a.count) for a in albums] == [(album, "", 0)]
    found, items = await source.album(album)
    assert pages == [(1, "desc"), (2, "desc")] and [i.asset_id for i in items] == [
        fx.RED_BICYCLE,
        fx.ITALIAN[0],
    ]
    assert found.count == 2
    with pytest.raises(ImmichError) as info:
        await source.album(fx.ITALIAN[1])
    assert str(info.value) == "Unexpected answer from Immich"
    # An answer that is not an asset, or is another asset than the one asked for, is dropped.
    assert await source.items([fx.RED_BICYCLE, fx.ITALIAN[0]]) == []
    assert await source.shared_link(SHARE_KEY) == (album, [fx.ITALIAN[0]])
    odd = await serve({("GET", "/api/shared-links/me"): answer(["x"]), ("GET", "/api/albums"): answer({})})
    other = ImmichPhotoSource(ReadOnlyHttp(odd, fx.IMMICH_KEY))
    with pytest.raises(ImmichError):
        await other.shared_link(SHARE_KEY)
    assert await other.albums() == []


async def test_a_server_error_on_one_asset_fails_the_whole_selection(serve):
    base = await serve({("GET", f"/api/assets/{fx.RED_BICYCLE}"): answer({}, 502)})
    source = ImmichPhotoSource(ReadOnlyHttp(base, fx.IMMICH_KEY))
    with pytest.raises(ImmichError) as info:
        await source.items([fx.RED_BICYCLE])
    assert info.value.code == "provider_unavailable"


async def test_connection_keeps_the_key_secret(tmp_path):
    immich = await FakeImmich().start()
    source = ImmichPhotoSource()
    conn = ImmichConnection(tmp_path / "config", source)
    assert (await conn.status()).state == "not_configured" and (await conn.test()).state == "not_configured"
    assert conn.server_origin is None and conn.describe()["fields"][0]["value"] is None
    assert (await conn.configure({"url": "nonsense", "api_key": fx.IMMICH_KEY})).state == "error"
    assert (await conn.configure({"url": immich.url, "api_key": "short"})).state == "error"
    assert (await conn.configure({"url": immich.url, "api_key": "x" * 20 + "\t" + "y"})).state == "error"
    wrong = await conn.configure({"url": immich.url, "api_key": "x" * 32})
    assert wrong.state == "error" and "refused" in wrong.detail and source.http is None
    ok = await conn.configure({"url": immich.url + "/", "api_key": fx.IMMICH_KEY})
    assert ok.state == "connected" and ok.detail == "Albums can be read"
    assert conn.path.stat().st_mode & 0o777 == 0o600 and conn.path.parent.stat().st_mode & 0o777 == 0o700
    described = json.dumps(conn.describe())
    assert fx.IMMICH_KEY not in described and '"set": true' in described and immich.url in described
    assert fx.IMMICH_KEY not in repr(await conn.status()) and fx.IMMICH_KEY not in repr(await conn.test())
    again = await conn.configure({"url": immich.url})  # keep the stored key when only the address is re-sent
    assert again.state == "connected"
    reloaded = ImmichConnection(tmp_path / "config", ImmichPhotoSource())
    assert reloaded.server_origin == immich.url
    assert (await reloaded.status()).detail == "Not tested since start-up"
    await immich.stop()  # the server goes away: the next test says so
    down = await reloaded.test()
    assert down.state == "error" and down.detail == "The Immich server cannot be reached"
    assert await reloaded.status() == down
    assert (await conn.disconnect()).state == "not_configured" and not conn.path.exists()
    assert source.http is None


def test_stored_settings_must_be_private_and_complete(tmp_path):
    folder = tmp_path / "loose" / "media"
    os.makedirs(folder)
    (folder / "immich.json").write_text(
        json.dumps({"url": "http://127.0.0.1:2283", "api_key": fx.IMMICH_KEY})
    )
    os.chmod(folder / "immich.json", 0o644)
    assert ImmichConnection(tmp_path / "loose", ImmichPhotoSource()).server_origin is None  # world-readable
    os.chmod(folder / "immich.json", 0o600)
    assert ImmichConnection(tmp_path / "loose", ImmichPhotoSource()).server_origin == "http://127.0.0.1:2283"
    (folder / "immich.json").write_text(json.dumps({"url": "http://127.0.0.1:2283"}))
    assert ImmichConnection(tmp_path / "loose", ImmichPhotoSource()).server_origin is None  # no key
    (folder / "immich.json").write_text("{not json")
    assert ImmichConnection(tmp_path / "loose", ImmichPhotoSource()).server_origin is None
