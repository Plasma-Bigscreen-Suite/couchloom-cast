"""Immich links and picker selections against an in-memory photo source."""

from __future__ import annotations

from adapters_stubs import StubHttp, StubPhotos
from couchloom_media.immich import ImmichError

from couchloom_adapters.resolvers.immich import ImmichResolver

ALBUM = "4a3c1f0e-1111-4000-8000-000000000001"
PHOTOS = [f"4a3c1f0e-2222-4000-8000-00000000000{n}" for n in range(1, 6)]
OUTSIDE = "4a3c1f0e-3333-4000-8000-000000000001"
ORIGIN = "https://photos.home.example"


def source(**kw) -> StubPhotos:
    photos = StubPhotos(ALBUM, "Italian summer", PHOTOS, extra=[OUTSIDE], **kw)
    photos.videos[OUTSIDE] = 24.0
    return photos


def test_only_links_of_the_configured_server_are_claimed():
    assert not ImmichResolver(source(http=False)).claims(f"{ORIGIN}/photos/{PHOTOS[0]}")
    resolver = ImmichResolver(source())
    assert resolver.claims(f"{ORIGIN}/photos/{PHOTOS[0]}") and resolver.claims(
        "HTTPS://PHOTOS.HOME.EXAMPLE/x"
    )
    assert not resolver.claims("http://photos.home.example/x") and not resolver.claims("http://[::1")


async def test_links_under_a_path_prefix():
    photos = source()
    photos.http = StubHttp(prefix="/immich")
    resolver = ImmichResolver(photos)
    one = await resolver.resolve(f"{ORIGIN}/immich/photos/{OUTSIDE}", room=None)
    [candidate] = one.candidates
    assert candidate.media.title == "1 photo" and candidate.media.duration == 24.0  # one video: its length
    assert (await resolver.resolve(f"{ORIGIN}/photos/{PHOTOS[0]}", room=None)).candidates


async def test_a_shared_album_link_opens_the_album_or_falls_back_to_its_assets():
    photos = source()
    photos.shares = {
        "albumShare01": (ALBUM, []),
        "goneAlbum01": ("4a3c1f0e-1111-4000-8000-0000000000ff", [PHOTOS[1]]),
    }
    resolver = ImmichResolver(photos)
    whole = await resolver.resolve(f"{ORIGIN}/share/albumShare01", room=None)
    assert (
        whole.candidates[0].media.type == "immich_album"
        and whole.candidates[0].media.title == "Italian summer"
    )
    fallback = await resolver.resolve(f"{ORIGIN}/share/goneAlbum01", room=None)
    assert fallback.candidates[0].media.ref == {"asset_ids": [PHOTOS[1]], "start_index": 0}
    refused = await resolver.resolve(f"{ORIGIN}/share/unknownKey", room=None)
    assert refused.problem.code == "sign_in_required"


async def test_selection_problems():
    resolver = ImmichResolver(source())
    assert (await resolver.resolve_selection(asset_ids=[])).problem.code == "no_match"
    live = await resolver.resolve_selection(asset_ids=PHOTOS[:2], live=True)
    assert live.problem.code == "unsupported"
    beyond = await resolver.resolve_selection(asset_ids=PHOTOS[:2], start_index=2)
    assert beyond.problem.code == "unsupported"
    two = await resolver.resolve_selection(asset_ids=[PHOTOS[1], PHOTOS[0], PHOTOS[1]], start_index=1)
    media = two.candidates[0].media
    assert (
        media.title == "2 items"
        and media.ref["asset_ids"] == [PHOTOS[1], PHOTOS[0]]
        and media.duration is None
    )
    empty_pick = await resolver.resolve_selection(album_id=ALBUM, asset_ids=[])
    assert empty_pick.problem.code == "no_match"
    stranger = await resolver.resolve_selection(album_id=ALBUM, asset_ids=[OUTSIDE])
    assert stranger.problem.code == "no_match"
    nowhere = await resolver.resolve_selection(album_id=ALBUM, start_index=9)
    assert nowhere.problem.code == "no_match" and "nothing to show" in nowhere.problem.message


async def test_a_partial_album_selection_keeps_album_order_and_its_start():
    resolver = ImmichResolver(source())
    picked = await resolver.resolve_selection(
        album_id=ALBUM, asset_ids=[PHOTOS[4], PHOTOS[1]], start_asset=PHOTOS[4]
    )
    [candidate] = picked.candidates
    assert candidate.media.ref == {
        "album_id": ALBUM,
        "start_index": 1,
        "live": False,
        "asset_ids": [PHOTOS[1], PHOTOS[4]],
    }
    assert candidate.media.subtitle == "2 items" and "Partial selection" in candidate.notes[0]


async def test_immich_errors_become_problems():
    photos = source()
    photos.error = ImmichError("provider_unavailable", "Immich cannot be reached")
    resolver = ImmichResolver(photos)
    assert (await resolver.resolve_selection(asset_ids=PHOTOS[:1])).problem.code == "provider_unavailable"
    assert (
        await resolver.resolve(f"{ORIGIN}/albums/{ALBUM}", room=None)
    ).problem.code == "provider_unavailable"
    junk = await resolver.resolve(f"{ORIGIN}/albums/not-an-id", room=None)
    assert junk.problem.code == "invalid_url"
