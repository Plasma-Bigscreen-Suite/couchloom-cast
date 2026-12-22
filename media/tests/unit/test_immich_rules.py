"""Read-only Immich by construction: the allow-list, the request checks and the asset mapping."""

from __future__ import annotations

import pytest
from couchloom_adapters.testing import fixtures as fx

from couchloom_media.immich import (
    ImmichError,
    ImmichPhotoSource,
    ReadOnlyHttp,
    ReadOnlyViolation,
    _duration,
    _raise_for,
    allowed,
    item_from,
)

ASSET = fx.RED_BICYCLE


def test_allow_list():
    assert allowed("GET", f"/api/assets/{ASSET}") and allowed("GET", f"/api/assets/{ASSET}/original")
    assert allowed("GET", "/api/server/version") and allowed("GET", f"/api/albums/{fx.ITALIAN_ALBUM}")
    assert allowed("POST", "/api/search/metadata")
    for method, path in [
        ("PUT", f"/api/assets/{ASSET}"),
        ("DELETE", f"/api/assets/{ASSET}"),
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


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", f"/api/assets/{ASSET}", {"isFavorite": True}),
        ("DELETE", f"/api/assets/{ASSET}", None),
        ("POST", "/api/albums", {"albumName": "x"}),
        ("POST", "/api/search/metadata", {"albumIds": [], "isFavorite": True}),
        ("POST", "/api/search/metadata", None),
        ("GET", "/api/albums", {"x": 1}),
    ],
)
def test_request_check_refuses_writes(method, path, body):
    http = ReadOnlyHttp("https://photos.home.example", fx.IMMICH_KEY)
    with pytest.raises(ReadOnlyViolation):
        http._check(method, path, body)


def test_request_check_accepts_reads_and_album_searches():
    http = ReadOnlyHttp("https://photos.home.example/immich/", fx.IMMICH_KEY)
    assert http.origin == "https://photos.home.example" and http.prefix == "/immich"
    http._check("GET", "/api/albums", None)
    http._check("POST", "/api/search/metadata", {"albumIds": [fx.ITALIAN_ALBUM], "page": 1})


@pytest.mark.parametrize(
    "url", ["ftp://photos.example", "http://", "https://user:pw@photos.example", "photos.example"]
)
def test_server_address_rules(url):
    with pytest.raises(ValueError):
        ReadOnlyHttp(url, fx.IMMICH_KEY)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "sign_in_required"),
        (403, "sign_in_required"),
        (400, "no_match"),
        (404, "no_match"),
        (500, "provider_unavailable"),
        (502, "provider_unavailable"),
    ],
)
def test_status_mapping(status, code):
    with pytest.raises(ImmichError) as info:
        _raise_for(status)
    assert info.value.code == code and info.value.status == status


def test_success_statuses_pass():
    assert _raise_for(200) is None and _raise_for(304) is None


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        ("0:00:24.000000", 24.0),
        ("1:02:03.5", 3723.5),
        ("0:00:00.00000", None),
        (None, None),
        (24, None),
        ("24 seconds", None),
    ],
)
def test_duration(value, seconds):
    assert _duration(value) == seconds


def test_item_mapping():
    video = item_from(
        {
            "id": ASSET,
            "type": "VIDEO",
            "duration": "0:00:24.000000",
            "exifInfo": {"state": "Liguria", "exifImageWidth": 1920, "exifImageHeight": 1080},
        }
    )
    assert (video.kind, video.duration, video.location, video.width, video.height) == (
        "video",
        24.0,
        "Liguria",
        1920,
        1080,
    )
    photo = item_from({"id": ASSET, "type": "IMAGE", "duration": "0:00:24", "width": 800, "height": "tall"})
    assert photo.kind == "photo" and photo.duration is None and photo.location is None
    assert photo.width == 800 and photo.height is None
    assert item_from({"id": ASSET, "exifInfo": {"country": 7}}).location is None


@pytest.mark.parametrize(
    "asset",
    [
        {"id": "not-a-uuid"},
        {"id": 7},
        {},
        {"id": ASSET, "isTrashed": True},
        {"id": ASSET, "visibility": "locked"},
        {"id": ASSET, "visibility": "hidden"},
    ],
)
def test_items_the_tv_must_not_show(asset):
    assert item_from(asset) is None


async def test_unconfigured_source_refuses_plainly():
    source = ImmichPhotoSource()
    with pytest.raises(ImmichError) as info:
        await source.albums()
    assert info.value.code == "provider_unavailable"
    status = await source.status()
    assert not status.ok and status.problem.message == "Immich is not set up on this TV"


async def test_ids_are_checked_before_any_request():
    source = ImmichPhotoSource()  # not even configured: the id check comes first
    for call in (source.album("nope"), source.shared_link("!")):
        with pytest.raises(ImmichError):
            await call
    with pytest.raises(ImmichError) as info:
        await source.album("")
    assert info.value.code == "no_match"
    assert await source.thumbnail("nope") is None
    assert await source.thumbnail(ASSET, "huge") is None
    for stream in (source.original("x"), source.video("x")):
        with pytest.raises(ImmichError):
            [c async for c in stream]
