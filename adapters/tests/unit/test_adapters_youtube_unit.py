"""YouTube link forms, start times and titles, with an in-memory fetcher."""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest
from adapters_stubs import StubFetcher, page
from couchloom_protocol.ports import FetchResult, Problem

from couchloom_adapters.resolvers.youtube import YouTubeResolver, parse, parse_time

ALPINE = "aLpInE1ight"
PLAYLIST = "PLharbourLights01"


def oembed(url: str) -> str:
    return "https://www.youtube.com/oembed?format=json&url=" + quote(url, safe="")


WATCH = f"https://www.youtube.com/watch?v={ALPINE}"


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (None, None),
        ("", None),
        ("734", 734.0),
        ("734s", 734.0),
        (" 12M14S ", 734.0),
        ("1h2m3s", 3723.0),
        ("2h", 7200.0),
        ("12:14", 734.0),
        ("1:02:03", 3723.0),
        ("soon", None),
        ("1x", None),
    ],
)
def test_start_times(value, seconds):
    assert parse_time(value) == seconds


@pytest.mark.parametrize(
    ("url", "video", "playlist", "start", "live", "short", "index"),
    [
        (f"https://youtu.be/{ALPINE}?t=734", ALPINE, None, 734.0, False, False, None),
        (f"https://m.youtube.com/watch?v={ALPINE}#t=1m", ALPINE, None, 60.0, False, False, None),
        (f"https://www.youtube.com/shorts/{ALPINE}", ALPINE, None, None, False, True, None),
        (f"https://www.youtube.com/live/{ALPINE}?start=5", ALPINE, None, 5.0, True, False, None),
        (f"https://www.youtube-nocookie.com/embed/{ALPINE}", ALPINE, None, None, False, False, None),
        (f"https://youtube.com/playlist?list={PLAYLIST}", None, PLAYLIST, None, False, False, None),
        (f"{WATCH}&list={PLAYLIST}&index=4", ALPINE, PLAYLIST, None, False, False, 4),
        (f"{WATCH}&list=WL&t=5", ALPINE, None, 5.0, False, False, None),  # Watch later is private
        (f"{WATCH}&list=PL!", ALPINE, None, None, False, False, None),
        (f"{WATCH}&time_continue=9", ALPINE, None, 9.0, False, False, None),
        (f"{WATCH}&t=soon#start=8", ALPINE, None, 8.0, False, False, None),
        (f"{WATCH}&list={PLAYLIST}&index=last", ALPINE, PLAYLIST, None, False, False, None),
    ],
)
def test_link_forms(url, video, playlist, start, live, short, index):
    link = parse(url)
    assert (link.video_id, link.playlist_id, link.start, link.live, link.short, link.index) == (
        video,
        playlist,
        start,
        live,
        short,
        index,
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/feed/subscriptions",
        "https://www.youtube.com/watch?v=short",
        "https://www.youtube.com/playlist?list=PL!",
        "https://www.youtube.com/playlist?list=WL",
        "https://www.youtube.com/playlist",
        "https://youtu.be/",
    ],
)
def test_malformed_youtube_links_are_claimed_and_explained(url):
    with pytest.raises(ValueError):
        parse(url)
    assert YouTubeResolver().claims(url)


def test_other_links_are_not_youtube():
    for url in ("https://vimeo.com/1", "ftp://youtube.com/watch?v=x", "http://[::1", "mailto:a@b"):
        assert parse(url) is None
        assert not YouTubeResolver().claims(url)


async def test_a_video_with_its_public_title_and_start_time():
    fetcher = StubFetcher(
        {oembed(WATCH): page(body=json.dumps({"title": "Alpine Light", "author_name": "Nature"}))}
    )
    resolution = await YouTubeResolver(fetcher).resolve(f"https://youtu.be/{ALPINE}?t=734", room=None)
    [candidate] = resolution.candidates
    assert candidate.media.type == "youtube_video" and candidate.media.title == "Alpine Light"
    assert candidate.media.subtitle == "Nature" and candidate.start_time == 734.0
    assert candidate.start_time_source == "link" and candidate.player_ids == ("vacuumtube",)
    assert candidate.media.artwork_url == f"https://i.ytimg.com/vi/{ALPINE}/hqdefault.jpg"


@pytest.mark.parametrize(
    "answer",
    [
        page(body="not json"),
        page(body="[1, 2]"),
        page(status=500, body="{}"),
        FetchResult(False, problem=Problem("blocked_address", "No")),
        page(body=json.dumps({"title": 5, "author_name": None})),
    ],
)
async def test_a_missing_title_never_stops_the_cast(answer):
    fetcher = StubFetcher({oembed(WATCH): answer})
    [candidate] = (await YouTubeResolver(fetcher).resolve(WATCH, room=None)).candidates
    assert candidate.media.title is None and candidate.media.subtitle is None and candidate.start_time is None


async def test_without_a_fetcher_titles_are_unknown():
    [candidate] = (await YouTubeResolver().resolve(WATCH, room=None)).candidates
    assert candidate.media.title is None


async def test_playlist_context_is_noted_and_kept():
    resolution = await YouTubeResolver().resolve(f"{WATCH}&list={PLAYLIST}&index=4&t=10", room=None)
    [candidate] = resolution.candidates
    assert candidate.media.ref == {"video_id": ALPINE, "playlist_id": PLAYLIST, "index": 4}
    assert "not queued" in candidate.notes[0] and candidate.start_time == 10.0
    [without_index] = (await YouTubeResolver().resolve(f"{WATCH}&list={PLAYLIST}", room=None)).candidates
    assert without_index.media.ref == {"video_id": ALPINE, "playlist_id": PLAYLIST}


async def test_a_live_link_drops_its_start_time():
    [candidate] = (
        await YouTubeResolver().resolve(f"https://youtube.com/live/{ALPINE}?t=60", room=None)
    ).candidates
    assert candidate.media.type == "youtube_live" and candidate.media.live and candidate.start_time is None
    assert candidate.start_time_source is None and any("Live video" in n for n in candidate.notes)


async def test_a_whole_playlist():
    url = f"https://www.youtube.com/playlist?list={PLAYLIST}"
    title = page(body=json.dumps({"title": "Harbour Lights", "author_name": "Harbour Channel"}))
    fetcher = StubFetcher({oembed(url): title})
    [candidate] = (await YouTubeResolver(fetcher).resolve(f"{url}&t=30", room=None)).candidates
    assert candidate.media.type == "youtube_playlist" and candidate.media.ref == {"playlist_id": PLAYLIST}
    assert candidate.media.title == "Harbour Lights" and candidate.start_time is None


async def test_unusable_links_are_problems():
    resolver = YouTubeResolver()
    assert (await resolver.resolve("https://www.youtube.com/feed", room=None)).problem.code == "invalid_url"
    assert (await resolver.resolve("https://vimeo.com/1", room=None)).problem.code == "invalid_url"


@pytest.mark.parametrize(
    ("url", "label"),
    [
        (WATCH, "YouTube video"),
        (f"https://www.youtube.com/shorts/{ALPINE}", "YouTube short"),
        (f"https://www.youtube.com/live/{ALPINE}", "YouTube live"),
        (f"https://www.youtube.com/playlist?list={PLAYLIST}", "YouTube playlist"),
    ],
)
def test_log_labels_say_the_kind_and_never_the_id(url, label):
    assert YouTubeResolver().label(url) == label
