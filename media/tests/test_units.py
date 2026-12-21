"""Sniffing, transfers, slideshow, read-only Immich, Music Assistant and plugin wiring."""

from __future__ import annotations

import json
import os

import pytest
from couchloom_adapters.testing import FakeRegistry
from couchloom_adapters.testing import fixtures as fx
from couchloom_protocol.ports import PhotoItem

from couchloom_media import sniff
from couchloom_media.immich import (
    ImmichConnection,
    ImmichError,
    ImmichPhotoSource,
    ReadOnlyHttp,
    ReadOnlyViolation,
    allowed,
)
from couchloom_media.music_assistant import MAClient, MAError, MusicAssistantConnection, ws_url
from couchloom_media.private import read_private_json, write_private_json
from couchloom_media.slideshow import Options, PhotoSession, SessionError
from couchloom_media.transfers import FileTransferStore

MP4 = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 200
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200


# -- sniffing --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("body", "ctype", "kind"),
    [
        (MP4, "video/mp4", "mp4"),
        (b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 64, None, "audio"),
        (b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64, None, "image:heic"),
        (b"\x00\x00\x00\x18ftypavif" + b"\x00" * 64, None, "image:avif"),
        (b"\x1a\x45\xdf\xa3\x01\x00webm" + b"\x00" * 64, None, "webm"),
        (b"\x1a\x45\xdf\xa3\x01\x00matroska" + b"\x00" * 64, None, "matroska"),
        (b"ID3\x04" + b"\x00" * 64, None, "audio"),
        (b"fLaC" + b"\x00" * 64, None, "audio"),
        (b"OggS" + b"\x00" * 64, None, "audio"),
        (b"RIFF\x00\x00\x00\x00WAVE", None, "audio"),
        (b"RIFF\x00\x00\x00\x00WEBP", None, "image:webp"),
        (b"\xff\xf1\x50\x80" + b"\x00" * 64, None, "audio"),
        (JPEG, None, "image:jpeg"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, None, "image:png"),
        (b"GIF89a" + b"\x00" * 64, None, "image:gif"),
        (b"G" + b"\x00" * 187 + b"G" + b"\x00" * 10, None, "mpegts"),
        (b"<!DOCTYPE html><html></html>", "text/html", "html"),
        (b"\xef\xbb\xbf#EXTM3U\n#EXTINF:1,\na.ts\n#EXT-X-ENDLIST\n", "text/plain", "hls"),
        (
            b'<?xml version="1.0"?><MPD type="static"><BaseURL>http://cdn.example/</BaseURL></MPD>',
            None,
            "dash",
        ),
        (b"%PDF-1.7", "application/pdf", "unknown"),
    ],
)
def test_detect(body, ctype, kind):
    assert sniff.detect(body, ctype, "http://media.example/x").kind == kind


def test_detect_drm_live_and_nested():
    hls = b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:4,\nseg.ts\n'
    found = sniff.detect(hls, None, "http://cdn.example/a/index.m3u8")
    assert found.live and not found.drm and found.playable
    assert found.nested == (
        "http://cdn.example/a/key.bin",
        "http://cdn.example/a/init.mp4",
        "http://cdn.example/a/seg.ts",
    )
    drm = sniff.detect(b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k",KEYFORMAT="urn:uuid:edef"\n', None, None)
    assert drm.drm and not drm.playable
    master = sniff.detect(
        b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv.m3u8\n#EXT-X-MEDIA:TYPE=AUDIO,URI="a.m3u8"\n',
        None,
        "http://c.example/",
    )
    assert not master.live and set(master.nested) == {"http://c.example/v.m3u8", "http://c.example/a.m3u8"}
    dash = sniff.detect(
        b'<MPD type="dynamic"><ContentProtection schemeIdUri="urn:uuid:x"/>'
        b'<SegmentTemplate media="https://cdn.example/$Number$.m4s"/></MPD>',
        None,
        None,
    )
    assert dash.drm and dash.live and dash.nested == ("https://cdn.example/",)
    assert sniff.detect(b"\x00\x00\x00\x20ftypisom" + b"pssh" + b"\x00" * 64).drm


# -- transfers -------------------------------------------------------------------------------------
class Disk:
    def __init__(self, free: int):
        self.free = free

    def __call__(self, _path):
        return self


async def test_transfer_lifecycle(tmp_path):
    now = [0.0]
    store = FileTransferStore(
        tmp_path, max_size=10_000, reserve=0, idle_timeout=10, ready_lifetime=100, clock=lambda: now[0]
    )
    assert (await store.create("a", "x", 20_000, None)).problem.code == "too_large"
    assert (await store.create("a", "x", 0, None)).problem.code == "unsupported"
    info = await store.create("a", "../../etc/passwd\x00.mp4", len(MP4), "video/mp4")
    assert "/" not in info.name and info.name.endswith(".mp4")
    assert (await store.write(info.transfer_id, 5, b"x")).problem.code == "unsupported"
    info = await store.write(info.transfer_id, 0, MP4[:100])
    assert (await store.write(info.transfer_id, 0, MP4[:100])).received == 100  # retransmission ignored
    assert (await store.write(info.transfer_id, 100, MP4[100:] + b"extra")).problem.code == "unsupported"
    assert (await store.finish(info.transfer_id)).problem.code == "not_ready"
    await store.write(info.transfer_id, 100, MP4[100:])
    ready = await store.finish(info.transfer_id)
    assert ready.state == "ready" and ready.path.suffix == ".mp4" and ready.mime == "video/mp4"
    assert ready.path.stat().st_mode & 0o777 == 0o600
    assert (await store.finish(info.transfer_id)).state == "ready"
    assert (await store.write(info.transfer_id, 0, b"x")).problem is not None
    store.extend(info.transfer_id, 500)
    now[0] = 200  # past the default lifetime, but a queued item asked for longer
    await store.cleanup()
    assert ready.path.exists()
    now[0] = 600
    assert await store.cleanup() >= 1 and not ready.path.exists()
    assert (await store.get(info.transfer_id)).problem.code == "expired"


async def test_transfer_validation_and_owner_end(tmp_path):
    store = FileTransferStore(tmp_path, reserve=0)
    page = await store.create("guest", "clip.mp4", 30, "video/mp4")
    await store.write(page.transfer_id, 0, b"<html><body>hello</body></html>"[:30])
    failed = await store.finish(page.transfer_id)
    assert failed.state == "failed" and failed.problem.code == "unsupported_media" and not store.files()
    mismatch = await store.create("guest", "song.mp3", len(JPEG), "audio/mpeg")
    await store.write(mismatch.transfer_id, 0, JPEG)
    assert (await store.finish(mismatch.transfer_id)).problem.code == "unsupported_media"
    photo = await store.create("guest", "pic.jpg", len(JPEG), "image/jpeg")
    await store.write(photo.transfer_id, 0, JPEG)
    assert (await store.finish(photo.transfer_id)).state == "ready"
    drm = await store.create("guest", "x.mp4", 300, "video/mp4")
    await store.write(drm.transfer_id, 0, (b"\x00\x00\x00\x20ftypisom" + b"pssh").ljust(300, b"\x00"))
    assert (await store.finish(drm.transfer_id)).problem.code == "drm"
    pending = await store.create("guest", "big.mp4", 100, "video/mp4")
    assert len(store.files()) == 2
    assert await store.end_owner("guest") == 5
    assert store.files() == []
    assert (await store.get(pending.transfer_id)) is None
    await store.release("unknown")


async def test_transfer_space_and_crash_cleanup(tmp_path):
    store = FileTransferStore(tmp_path, reserve=1000, disk_usage=Disk(1500))
    assert (await store.create("a", "x", 600, None)).problem.code == "no_space"
    ok = await store.create("a", "x", 400, None)
    store.disk_usage = Disk(100)
    assert (await store.write(ok.transfer_id, 0, b"x" * 10)).problem.code == "no_space"
    assert store.files() == []
    # A crash leaves files behind; the next start removes them all.
    stale = FileTransferStore(tmp_path, reserve=0)
    leftover = await stale.create("a", "x", 10, None)
    (tmp_path / "transfers" / "orphan.part").write_bytes(b"x")
    fresh = FileTransferStore(tmp_path, reserve=0)
    assert await fresh.cleanup(startup=True) == 2 and fresh.files() == []
    assert leftover.transfer_id
    unknown = FileTransferStore(tmp_path, reserve=0)
    await unknown.create("a", "x", 10, None)
    (tmp_path / "transfers" / "stray.bin").write_bytes(b"x")
    assert await unknown.cleanup() == 1 and len(unknown.files()) == 1


async def test_transfer_idle_expiry(tmp_path):
    now = [0.0]
    store = FileTransferStore(tmp_path, reserve=0, idle_timeout=5, clock=lambda: now[0])
    info = await store.create("a", "x", 10, None)
    now[0] = 6
    assert await store.cleanup() == 1 and store.files() == []
    now[0] = 20
    await store.cleanup()
    assert await store.get(info.transfer_id) is None


# -- slideshow -------------------------------------------------------------------------------------
def items(n: int = 9) -> list[PhotoItem]:
    return [
        PhotoItem(fx.ITALIAN[i], "video" if i == 5 else "photo", 24.0 if i == 5 else None) for i in range(n)
    ]


def test_slideshow_order_index_and_clock():
    now = [0.0]
    session = PhotoSession(
        items(),
        start_index=3,
        album=(fx.ITALIAN_ALBUM, "Italian summer"),
        whole_album=True,
        clock=lambda: now[0],
    )
    changes = []
    session.listeners.append(lambda s: changes.append(s.index))
    assert session.current.asset_id == fx.RED_BICYCLE and session.playing
    now[0] = 7.9
    assert not session.tick()
    now[0] = 8.0
    assert session.tick() and session.index == 4
    now[0] = 16
    session.tick()
    assert session.current.kind == "video" and session.dwell() == 24.0
    now[0] = 30
    assert not session.tick()
    assert session.video_ended(fx.ITALIAN[5]) and session.index == 6
    assert not session.video_ended(fx.ITALIAN[5])
    session.goto(8)
    assert session.next() and session.index == 0  # loop
    assert session.previous() and session.index == 8
    session.set_options(loop=False)
    assert not session.next() and not session.playing
    session.goto(0)
    assert not session.previous()
    session.play()
    session.pause()
    assert changes


def test_slideshow_live_rules():
    whole = PhotoSession(items(), start_index=3, album=(fx.ITALIAN_ALBUM, "Italian summer"), whole_album=True)
    assert whole.apply_album(items()) == 0  # not live
    whole.set_options(live=True)
    extra = PhotoItem("5e4b0c3a-0000-4000-8000-00000000abcd", "photo")
    album = [extra, *items()[:2], *items()[4:]]  # item 4 (on screen) removed, item 3 removed, one new
    assert whole.apply_album(album) == 1
    ids = [i.asset_id for i in whole.items]
    assert ids[-1] == extra.asset_id and fx.RED_BICYCLE in ids and fx.ITALIAN[2] not in ids
    assert whole.current.asset_id == fx.RED_BICYCLE
    assert whole.apply_album(album) == 0 and ids.count(extra.asset_id) == 1
    snapshot = whole.snapshot()
    assert snapshot["album"]["count"] == len(whole.items) and snapshot["options"]["live"]
    partial = PhotoSession(items()[:3], album=(fx.ITALIAN_ALBUM, "Italian summer"), whole_album=False)
    with pytest.raises(SessionError):
        partial.set_options(live=True)
    with pytest.raises(SessionError):
        PhotoSession(items()[:2], options=Options(live=True))
    for bad in ({"duration": 1}, {"transition": "spin"}, {"fit": "zoom"}, {"loop": "yes"}, {"colour": 1}):
        with pytest.raises(SessionError):
            whole.set_options(**bad)
    with pytest.raises(SessionError):
        PhotoSession([])
    with pytest.raises(SessionError):
        PhotoSession(items(), start_index=9)
    with pytest.raises(SessionError):
        whole.goto(-1)
    dupes = PhotoSession([*items()[:2], items()[0]])
    assert len(dupes.items) == 2


# -- Immich: read-only by construction --------------------------------------------------------------
def test_allow_list():
    asset = fx.RED_BICYCLE
    assert allowed("GET", f"/api/assets/{asset}") and allowed("GET", f"/api/assets/{asset}/original")
    assert allowed("POST", "/api/search/metadata")
    for method, path in [
        ("PUT", f"/api/assets/{asset}"),
        ("DELETE", f"/api/assets/{asset}"),
        ("POST", "/api/assets"),
        ("POST", "/api/albums"),
        ("PUT", f"/api/albums/{fx.ITALIAN_ALBUM}/assets"),
        ("PATCH", f"/api/albums/{fx.ITALIAN_ALBUM}"),
        ("POST", "/api/tags/assets"),
        ("POST", "/api/search/random"),
        ("GET", "/api/users/me"),
        ("GET", "/api/assets/x/../../admin"),
    ]:
        assert not allowed(method, path), (method, path)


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
    with pytest.raises(ValueError):
        ReadOnlyHttp("ftp://photos.example", "k")


async def test_redirects_stay_on_the_server_and_on_reads(immich):
    from aiohttp import web
    from couchloom_adapters.testing.web import start

    async def away(_r):
        raise web.HTTPFound("http://elsewhere.example/api/albums")

    async def sideways(_r):
        raise web.HTTPFound("/api/users/me")

    app = web.Application()
    app.router.add_get("/api/albums", away)
    app.router.add_get("/api/server/version", sideways)
    runner, port = await start(app)
    http = ReadOnlyHttp(f"http://127.0.0.1:{port}", fx.IMMICH_KEY)
    with pytest.raises(ImmichError) as info:
        await http.json("GET", "/api/albums")
    assert info.value.code == "blocked_address"
    with pytest.raises(ReadOnlyViolation):
        await http.json("GET", "/api/server/version")
    await runner.cleanup()
    dead = ImmichPhotoSource(ReadOnlyHttp("http://127.0.0.1:9", fx.IMMICH_KEY, timeout=2))
    status = await dead.status()
    assert not status.ok and status.problem.code == "provider_unavailable"


async def test_immich_connection_secrets(tmp_path, immich):
    source = ImmichPhotoSource()
    conn = ImmichConnection(tmp_path / "config", source)
    assert (await conn.status()).state == "not_configured" and (await conn.test()).state == "not_configured"
    assert (await conn.configure({"url": "nonsense", "api_key": fx.IMMICH_KEY})).state == "error"
    assert (await conn.configure({"url": immich.url, "api_key": "short"})).state == "error"
    wrong = await conn.configure({"url": immich.url, "api_key": "x" * 32})
    assert wrong.state == "error" and "refused" in wrong.detail and source.http is None
    ok = await conn.configure({"url": immich.url + "/", "api_key": fx.IMMICH_KEY})
    assert ok.state == "connected"
    assert conn.path.stat().st_mode & 0o777 == 0o600 and conn.path.parent.stat().st_mode & 0o777 == 0o700
    described = json.dumps(conn.describe())
    assert fx.IMMICH_KEY not in described and '"set": true' in described
    assert fx.IMMICH_KEY not in repr(await conn.status()) and fx.IMMICH_KEY not in repr(await conn.test())
    again = await conn.configure({"url": immich.url})  # keep the stored key when only the address is re-sent
    assert again.state == "connected"
    reloaded = ImmichConnection(tmp_path / "config", ImmichPhotoSource())
    assert reloaded.server_origin == immich.url and (await reloaded.status()).state == "connected"
    assert (await conn.disconnect()).state == "not_configured" and not conn.path.exists()
    os.makedirs(tmp_path / "loose" / "media", exist_ok=True)
    (tmp_path / "loose" / "media" / "immich.json").write_text("{}")
    os.chmod(tmp_path / "loose" / "media" / "immich.json", 0o644)
    assert (
        ImmichConnection(tmp_path / "loose", ImmichPhotoSource()).server_origin is None
    )  # world-readable: ignored


async def test_immich_source_edges(photos, immich):
    assert [a.title for a in await photos.albums()] == ["Italian summer"]
    with pytest.raises(ImmichError):
        await photos.album("nope")
    with pytest.raises(ImmichError):
        await photos.album("00000000-0000-4000-8000-000000000000")
    assert await photos.items(["junk", fx.RED_BICYCLE, fx.RED_BICYCLE]) == [
        (await photos.items([fx.RED_BICYCLE]))[0]
    ]
    with pytest.raises(ImmichError):
        await photos.shared_link("!")
    with pytest.raises(ImmichError):
        [c async for c in photos.original("x")]
    with pytest.raises(ImmichError):
        [c async for c in photos.video("x")]
    with pytest.raises(ImmichError):
        await ImmichPhotoSource().albums()


# -- Music Assistant ---------------------------------------------------------------------------------
async def test_ma_client_and_connection(tmp_path, ma):
    assert (
        ws_url("http://ma.local:8095") == "ws://ma.local:8095/ws"
        and ws_url("https://m.example/ws") == "wss://m.example/ws"
    )
    with pytest.raises(ValueError):
        ws_url("ftp://x")
    conn = MusicAssistantConnection(tmp_path / "c")
    assert (await conn.status()).state == "not_configured" and (await conn.test()).state == "not_configured"
    with pytest.raises(MAError):
        await conn.get_client()
    assert (await conn.configure({"url": "ftp://x", "token": fx.MA_TOKEN})).state == "error"
    assert (await conn.configure({"url": ma.url, "token": "short"})).state == "error"
    bad = await conn.configure({"url": ma.url, "token": "y" * 40, "player_id": fx.ROOM_PLAYER})
    assert bad.state == "error" and "refused" in bad.detail and not conn.path.exists()
    ok = await conn.configure({"url": ma.url, "token": fx.MA_TOKEN, "player_id": fx.ROOM_PLAYER})
    assert ok.state == "connected" and ok.detail == "Speaker: Living Room speaker"
    assert fx.MA_TOKEN not in json.dumps(conn.describe()) and conn.path.stat().st_mode & 0o777 == 0o600
    assert conn.players() == {"": fx.ROOM_PLAYER}
    missing = await conn.configure({"url": ma.url, "player_id": "attic"})  # token kept
    assert missing.state == "error" and "not in Music Assistant" in missing.detail
    assert read_private_json(conn.path)["player_id"] == fx.ROOM_PLAYER  # the failed change was rolled back
    client = await conn.get_client()
    with pytest.raises(MAError):
        await client.command("does/not/exist")
    assert (await conn.disconnect()).state == "not_configured"
    raw = MAClient(ma.url, fx.MA_TOKEN)
    with pytest.raises(MAError):
        await raw.command("players/all")
    old = MAClient(f"http://127.0.0.1:{ma.port}", fx.MA_TOKEN)
    ma.schema = 27
    await old.connect()
    assert await old.command("players/all")
    await old.close()
    dead = MAClient("http://127.0.0.1:9", fx.MA_TOKEN, timeout=2)
    with pytest.raises(MAError):
        await dead.connect()


async def test_private_json_rules(tmp_path):
    path = tmp_path / "d" / "x.json"
    write_private_json(path, {"a": 1})
    assert read_private_json(path) == {"a": 1} and read_private_json(tmp_path / "none.json") is None
    os.chmod(path, 0o640)
    with pytest.raises(PermissionError):
        read_private_json(path)


# -- plugin wiring -----------------------------------------------------------------------------------
def test_plugins_register_everything(tmp_path):
    from couchloom_adapters.plugin import register as register_adapters

    from couchloom_media.plugin import register as register_media
    from couchloom_media.plugin import services

    registry = FakeRegistry(tmp_path)
    register_media(registry)
    register_adapters(registry)
    assert set(registry.players) == {
        "vacuumtube",
        "stremio",
        "couchside",
        "immich_viewer",
        "direct",
        "browser",
    }
    assert [r.id for _p, r in registry.resolvers] == ["immich", "music", "youtube", "film", "web"]
    assert set(registry.connections) == {"immich", "music_assistant", "airplay"}
    assert (
        registry.photo_source is services(registry).photos
        and registry.transfer_store
        and registry.mirror_receiver
    )
    assert registry.resolver_for("https://music.youtube.com/watch?v=v1oletH0urX").id == "music"
    assert registry.resolver_for("https://youtu.be/aLpInE1ight").id == "youtube"
    assert registry.resolver_for("https://www.imdb.com/title/tt9000002/").id == "film"
    assert registry.resolver_for("https://example.org/page").id == "web"
