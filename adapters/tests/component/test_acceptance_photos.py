"""Acceptance 4 (photos and phone files) at adapter level, with the recording fake Immich."""

from __future__ import annotations

import asyncio

import pytest
from couchloom_media.slideshow import SessionError
from couchloom_media.transfers import FileTransferStore
from couchloom_protocol.ports import OpenRequest

from couchloom_adapters.players.local import ImmichViewerAdapter
from couchloom_adapters.resolvers.immich import ImmichResolver
from couchloom_adapters.testing import fixtures as fx
from couchloom_adapters.testing.fake_immich import OUTSIDE, SHARE_KEY

READS = {"GET"}


def only_reads(immich) -> None:
    assert immich.requests, "the fake saw the traffic"
    assert immich.writes() == []
    for method, path in immich.requests:
        assert method == "GET" or (method == "POST" and path == "/api/search/metadata"), (method, path)


async def test_only_the_red_bicycle(photos, immich):
    resolver = ImmichResolver(photos)
    resolution = await resolver.resolve_selection(asset_ids=[fx.RED_BICYCLE])
    [candidate] = resolution.candidates
    assert candidate.media.type == "immich_assets" and candidate.media.ref["asset_ids"] == [fx.RED_BICYCLE]
    viewer = ImmichViewerAdapter(photos, tick=0.01)
    result = await viewer.open(OpenRequest("cmd-bike", candidate.media))
    assert result.ok and result.status == "playing"
    snap = viewer.session.snapshot()
    assert [i["asset_id"] for i in snap["items"]] == [fx.RED_BICYCLE] and snap["index"] == 0
    assert snap["album"] is None and not viewer.session.playing  # one photo: nothing to advance to
    asset_reads = [p for m, p in immich.requests if p.startswith("/api/assets/")]
    assert asset_reads == [f"/api/assets/{fx.RED_BICYCLE}"] * 2  # resolve + open, that asset only
    with pytest.raises(SessionError):
        viewer.session.set_options(live=True)
    only_reads(immich)
    await viewer.close()


async def test_whole_album_from_photo_four_with_video_six_and_live_updates(photos, immich):
    resolver = ImmichResolver(photos)
    resolution = await resolver.resolve_selection(album_id=fx.ITALIAN_ALBUM, start_index=3, live=True)
    [candidate] = resolution.candidates
    assert candidate.media.ref == {"album_id": fx.ITALIAN_ALBUM, "start_index": 3, "live": True}
    viewer = ImmichViewerAdapter(photos, tick=0.01, live_every=0.02)
    await viewer.open(OpenRequest("cmd-album", candidate.media))
    session = viewer.session
    snap = session.snapshot()
    assert [i["asset_id"] for i in snap["items"]] == fx.ITALIAN  # original order
    assert snap["index"] == 3 and session.current.asset_id == fx.RED_BICYCLE
    assert snap["album"] == {"id": fx.ITALIAN_ALBUM, "title": "Italian summer", "count": 9}
    assert snap["items"][5]["kind"] == "video" and snap["items"][5]["duration"] == 24.0
    assert snap["items"][3]["location"] == "Riomaggiore"
    assert snap["options"] == {
        "duration": 8.0,
        "transition": "crossfade",
        "loop": True,
        "fit": "fit",
        "live": True,
    }
    session.pause()
    assert (await viewer.control("next", None, viewer.key)).ok and (
        await viewer.control("next", None, None)
    ).ok
    assert (
        session.current.asset_id == fx.SUMMER_VIDEO and session.dwell() == 24.0
    )  # the video plays its length
    # A new photo arrives in the album and an old one is re-sent: appended once, current unmoved.
    new = "5e4b0c3a-0000-4000-8000-00000000abcd"
    from couchloom_adapters.testing.fake_immich import asset

    immich.assets[new] = asset(new, 10)
    immich.album_ids = [new, *fx.ITALIAN]  # the server lists it first; we still append it
    await asyncio.sleep(0.15)
    ids = [i.asset_id for i in session.items]
    assert ids == [*fx.ITALIAN, new] and session.current.asset_id == fx.SUMMER_VIDEO and session.index == 5
    await asyncio.sleep(0.1)
    assert [i.asset_id for i in session.items].count(new) == 1
    only_reads(immich)
    await viewer.close()


async def test_partial_selection_cannot_go_live(photos, immich):
    resolver = ImmichResolver(photos)
    chosen = [fx.ITALIAN[6], fx.ITALIAN[1]]
    refused = await resolver.resolve_selection(album_id=fx.ITALIAN_ALBUM, asset_ids=chosen, live=True)
    assert refused.problem.code == "unsupported"
    ok = await resolver.resolve_selection(album_id=fx.ITALIAN_ALBUM, asset_ids=chosen)
    media = ok.candidates[0].media
    assert media.ref["asset_ids"] == [fx.ITALIAN[1], fx.ITALIAN[6]]  # album order, not tap order
    viewer = ImmichViewerAdapter(photos, tick=0.01)
    await viewer.open(OpenRequest("cmd-part", media))
    assert len(viewer.session.items) == 2 and not viewer.session.whole_album
    assert not viewer.set_options(live=True).ok
    assert viewer.set_options(duration=5, transition="none").ok
    sneaky = media.__class__(media.type, {**media.ref, "live": True})
    assert (await viewer.open(OpenRequest("cmd-sneak", sneaky))).problem.code == "unsupported"
    only_reads(immich)
    await viewer.close()


async def test_links_of_the_configured_server_only(photos, immich):
    resolver = ImmichResolver(photos)
    assert resolver.claims(f"{immich.url}/photos/{fx.RED_BICYCLE}")
    assert not resolver.claims(f"https://photos.elsewhere.example/photos/{fx.RED_BICYCLE}")
    one = await resolver.resolve(f"{immich.url}/photos/{fx.RED_BICYCLE}", room=None)
    assert one.candidates[0].media.ref["asset_ids"] == [fx.RED_BICYCLE]
    from_album = await resolver.resolve(
        f"{immich.url}/albums/{fx.ITALIAN_ALBUM}/photos/{fx.RED_BICYCLE}", room=None
    )
    assert from_album.candidates[0].media.ref["start_index"] == 3
    shared = await resolver.resolve(f"{immich.url}/share/{SHARE_KEY}", room=None)
    assert shared.candidates[0].media.ref["asset_ids"] == [fx.RED_BICYCLE]
    bad_share = await resolver.resolve(f"{immich.url}/share/wrongKey0000", room=None)
    assert bad_share.problem.code == "sign_in_required"
    missing = await resolver.resolve_selection(
        asset_ids=[fx.RED_BICYCLE, "00000000-0000-4000-8000-000000000000"]
    )
    assert missing.problem.code == "no_match"
    not_in_album = await resolver.resolve_selection(album_id=fx.ITALIAN_ALBUM, start_asset=OUTSIDE)
    assert not_in_album.problem.code == "no_match"
    junk = await resolver.resolve(f"{immich.url}/people/x", room=None)
    assert junk.problem.code == "invalid_url"
    only_reads(immich)


async def test_zero_immich_mutations_on_the_wire_for_a_whole_session(photos, immich):
    viewer = ImmichViewerAdapter(photos, tick=0.01)
    await photos.albums()
    resolution = await ImmichResolver(photos).resolve_selection(album_id=fx.ITALIAN_ALBUM)
    await viewer.open(OpenRequest("cmd-all", resolution.candidates[0].media))
    for action in ("next", "previous", "pause", "play"):
        await viewer.control(action, None, None)
    assert (await viewer.control("goto", 8, None)).ok
    assert (await viewer.control("goto", 99, None)).problem.code == "unsupported"
    assert await photos.thumbnail(fx.RED_BICYCLE) is not None
    assert await photos.thumbnail("not-an-id") is None
    data = b"".join([chunk async for chunk in photos.original(fx.RED_BICYCLE)])
    assert data.startswith(b"\xff\xd8")
    video = b"".join([chunk async for chunk in photos.video(fx.SUMMER_VIDEO)])
    assert video
    assert (await viewer.control("stop", None, None)).ok and viewer.session is None
    assert (await viewer.control("next", None, None)).problem.code == "not_ready"
    only_reads(immich)
    await viewer.close()


async def test_album_listing_for_servers_without_embedded_assets(photos, immich):
    immich.embed_assets = False
    _album, items = await photos.album(fx.ITALIAN_ALBUM)
    assert [i.asset_id for i in items] == fx.ITALIAN
    assert ("POST", "/api/search/metadata") in immich.requests
    only_reads(immich)


async def test_transfer_canceled_at_42_percent_leaves_no_file(tmp_path):
    store = FileTransferStore(tmp_path / "cache", reserve=0)
    size = 1_000_000
    info = await store.create("device-alex", "Into the blue.mp4", size, "video/mp4")
    assert info.state == "receiving" and (tmp_path / "cache" / "transfers").stat().st_mode & 0o777 == 0o700
    part = store.files()[0]
    assert part.stat().st_mode & 0o777 == 0o600
    sent = 0
    chunk = b"\x00" * 20_000
    while sent < int(size * 0.42):
        info = await store.write(info.transfer_id, sent, chunk)
        sent += len(chunk)
    assert info.received == 420_000
    await store.cancel(info.transfer_id)
    assert store.files() == []
    assert (await store.get(info.transfer_id)).state == "canceled"
    late = await store.write(info.transfer_id, sent, chunk)  # a chunk still in flight
    assert late.problem is not None and store.files() == []


async def test_immich_viewer_info(photos, tmp_path):
    from couchloom_media.immich import ImmichPhotoSource

    assert (await ImmichViewerAdapter(photos).info()).reachable
    nothing = await ImmichViewerAdapter(ImmichPhotoSource()).info()
    assert not nothing.installed and "not connected" in nothing.note


async def test_no_photo_passes_by_while_the_tv_shows_something_else(photos, immich):
    resolution = await ImmichResolver(photos).resolve_selection(album_id=fx.ITALIAN_ALBUM)
    viewer = ImmichViewerAdapter(photos, tick=0.01)
    await viewer.background(True)  # nothing is shown
    await viewer.open(OpenRequest("cmd-album", resolution.candidates[0].media))
    session = viewer.session
    session.set_options(duration=3)
    now = [0.0]
    session.clock = lambda: now[0]
    session.goto(0)
    await viewer.background(True)
    await viewer.background(True)
    state = await viewer.state()
    assert state.status == "paused" and state.background and not session.playing
    now[0] = 60.0
    await asyncio.sleep(0.05)
    assert session.index == 0
    await viewer.background(False)
    state = await viewer.state()
    assert state.status == "playing" and not state.background
    now[0] = 64.0
    await asyncio.sleep(0.05)
    assert session.index == 1  # the clock goes on
    # paused by a person: it stays so in front
    session.pause()
    await viewer.background(True)
    await viewer.background(False)
    assert not session.playing and not (await viewer.state()).background
    session.play()
    await viewer.background(True)
    assert (await viewer.control("pause", None, None)).ok
    await viewer.background(False)
    assert not session.playing
    # and started by one, from another room
    await viewer.background(True)
    assert (await viewer.control("play", None, None)).ok and session.playing
    assert not (await viewer.state()).background
    await viewer.close()
