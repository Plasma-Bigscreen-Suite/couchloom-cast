"""Any other web address: status problems, manifests and page metadata, with an in-memory fetcher."""

from __future__ import annotations

import json

import pytest
from adapters_stubs import StubFetcher, page
from couchloom_protocol.ports import FetchResult, Problem

from couchloom_adapters.resolvers.web import WebResolver
from couchloom_adapters.testing.web import MP4_HEAD

SITE = "https://media.home.example"
HLS = "application/vnd.apple.mpegurl"
BLOCKED = Problem("blocked_address", "That address is on a private network")


def hls(*lines: str) -> tuple:
    return page(content_type=HLS, body="#EXTM3U\n" + "\n".join(lines) + "\n")


def html(*tags: str, title: str | None = None, final=None) -> tuple:
    head = "".join(tags) + (f"<title>{title}</title>" if title else "")
    return page(body=f"<html><head>{head}</head><body></body></html>", final=final)


def mp4() -> tuple:
    return page(content_type="video/mp4", body=MP4_HEAD)


async def resolve(pages: dict, url: str, blocked: dict | None = None):
    return await WebResolver(StubFetcher(pages, blocked)).resolve(url, room=None)


def test_only_http_addresses_are_claimed():
    web = WebResolver(StubFetcher())
    assert web.claims(f"{SITE}/a") and web.claims("http://cast.home.example/")
    assert not web.claims("ftp://media.home.example/a") and not web.claims("http://[::1")


@pytest.mark.parametrize(
    ("status", "code"),
    [(403, "sign_in_required"), (500, "provider_unavailable"), (418, "provider_unavailable")],
)
async def test_status_problems(status, code):
    resolution = await resolve({f"{SITE}/a": page(status=status)}, f"{SITE}/a")
    assert resolution.problem.code == code and not resolution.candidates


async def test_a_fetch_that_fails_explains_itself():
    url = f"{SITE}/huge.bin"
    too_large = FetchResult(False, problem=Problem("too_large", "The answer is too large"))
    assert (await resolve({url: too_large}, url)).problem.code == "unsupported_media"
    assert (await resolve({url: FetchResult(False)}, url)).problem.code == "provider_unavailable"
    assert (await resolve({}, url, {url: BLOCKED})).problem == BLOCKED


async def test_a_master_playlist_whose_variant_is_missing_or_not_a_playlist():
    master = hls("#EXT-X-STREAM-INF:BANDWIDTH=1", "v1.m3u8")
    missing = await resolve({f"{SITE}/show/master.m3u8": master}, f"{SITE}/show/master.m3u8")
    assert missing.problem.code == "invalid_url"
    odd = await resolve(
        {f"{SITE}/show/master.m3u8": master, f"{SITE}/show/v1.m3u8": mp4()}, f"{SITE}/show/master.m3u8"
    )
    [candidate] = odd.candidates
    assert (
        candidate.media.type == "stream"
        and candidate.media.title == "master.m3u8"
        and not candidate.media.live
    )


async def test_a_protected_or_leaking_variant_is_refused():
    master = hls("#EXT-X-STREAM-INF:BANDWIDTH=1", "v1.m3u8")
    drm = hls('#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://key"', "#EXTINF:4.0,", "seg0.ts", "#EXT-X-ENDLIST")
    protected = await resolve({f"{SITE}/master.m3u8": master, f"{SITE}/v1.m3u8": drm}, f"{SITE}/master.m3u8")
    assert protected.problem.code == "drm"
    leaky = hls("#EXTINF:4.0,", "https://cdn.home.example/seg0.ts", "#EXT-X-ENDLIST")
    blocked = {"https://cdn.home.example/seg0.ts": Problem("timeout", "The address did not answer")}
    leak = await resolve(
        {f"{SITE}/master.m3u8": master, f"{SITE}/v1.m3u8": leaky}, f"{SITE}/master.m3u8", blocked
    )
    assert leak.problem.code == "timeout" and leak.problem.message == "The address did not answer"


async def test_a_live_variant_makes_the_stream_live():
    master = hls("#EXT-X-STREAM-INF:BANDWIDTH=1", "live.m3u8")
    live = hls("#EXT-X-TARGETDURATION:4", "#EXTINF:4.0,", "seg9.ts")
    resolution = await resolve(
        {f"{SITE}/master.m3u8": master, f"{SITE}/live.m3u8": live}, f"{SITE}/master.m3u8"
    )
    [candidate] = resolution.candidates
    assert candidate.media.live and candidate.notes == ("live",)


async def test_a_redirect_to_a_sign_in_page_needs_a_sign_in():
    url = f"{SITE}/films/harbour"
    login = html(title="Harbour", final=f"{SITE}/account/login?next=/films/harbour")
    assert (await resolve({url: login}, url)).problem.code == "sign_in_required"
    login_page = f"{SITE}/login"
    page_ = await resolve({login_page: html(title="Welcome")}, login_page)
    assert page_.candidates[0].media.type == "webpage"  # asked for the login page itself


async def test_a_youtube_video_on_a_page_goes_to_vacuumtube():
    url = f"{SITE}/blog/alpine"
    tags = (
        '<meta property="og:video" content="https://www.youtube.com/feed">'
        '<meta property="og:video:url" content="https://www.youtube.com/playlist?list=PLharbourLights01">'
        '<meta property="og:video:secure_url" content="https://www.youtube.com/embed/aLpInE1ight">'
    )
    resolution = await resolve({url: html(tags, title="Alpine Light")}, url)
    [candidate] = resolution.candidates
    assert candidate.media.type == "youtube_video" and candidate.media.ref == {"video_id": "aLpInE1ight"}
    assert candidate.media.title == "Alpine Light" and candidate.player_ids == ("vacuumtube",)


async def test_page_media_that_turns_out_unusable_leaves_a_page_opener():
    url = f"{SITE}/blog/harbour"
    tags = (
        '<meta property="og:video" content="/clip.m3u8">'
        '<meta property="og:audio" content="/song.mp3">'
        '<meta property="og:image" content="http://images.example/plain.jpg">'
    )
    clip = hls("#EXTINF:4.0,", "https://cdn.home.example/seg0.ts", "#EXT-X-ENDLIST")
    pages = {
        url: html(tags, title="Harbour"),
        f"{SITE}/clip.m3u8": clip,
        f"{SITE}/song.mp3": page(content_type="text/plain", body="hello"),
    }
    resolution = await resolve(pages, url, {"https://cdn.home.example/seg0.ts": BLOCKED})
    [candidate] = resolution.candidates
    assert candidate.media.type == "webpage" and candidate.media.title == "Harbour"
    assert candidate.media.artwork_url is None and candidate.player_ids == ("browser",)


async def test_protected_page_media_is_reported_as_drm():
    url = f"{SITE}/blog/protected"
    drm = hls('#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://key"', "#EXTINF:4.0,", "seg0.ts", "#EXT-X-ENDLIST")
    pages = {url: html('<meta property="og:video" content="/drm.m3u8">'), f"{SITE}/drm.m3u8": drm}
    assert (await resolve(pages, url)).problem.code == "drm"


@pytest.mark.parametrize(
    ("answer", "title"),
    [
        (
            page(content_type="application/json", body=json.dumps({"title": "Harbour at dawn"})),
            "Harbour at dawn",
        ),
        (page(content_type="application/json", body="[1]"), "media.home.example"),
        (page(content_type="application/json", body="nope"), "media.home.example"),
        (page(status=404), "media.home.example"),
    ],
)
async def test_an_untitled_page_borrows_its_oembed_title(answer, title):
    url = f"{SITE}/watch/7"
    link = '<link rel="alternate" type="application/json+oembed" href="/oembed?id=7">'
    pages = {url: html(link), f"{SITE}/oembed?id=7": answer}
    [candidate] = (await resolve(pages, url)).candidates
    assert candidate.media.type == "webpage" and candidate.media.title == title
