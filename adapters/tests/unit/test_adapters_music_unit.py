"""Music links, Music Assistant lookups and confirmed substitutes, with an in-memory MA and fetcher."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import quote

import pytest
from adapters_stubs import FakeMAClient, FakeMusic, StubFetcher, ma_down, page

from couchloom_adapters.resolvers import music as music_module
from couchloom_adapters.resolvers.music import (
    MusicLink,
    MusicResolver,
    _isrc,
    fold,
    media_from,
    page_facts,
    parse,
)
from couchloom_adapters.resolvers.page import parse_page

APPLE_SONG = "https://music.apple.com/us/song/violet-hour/1440000001"
VIOLET = {
    "item_id": "1440000001",
    "provider": "apple_music",
    "name": "Violet Hour",
    "uri": "apple_music://track/1440000001",
    "duration": 227,
    "artists": [{"name": "June Vale"}],
    "album": {"name": "Afterglow"},
    "external_ids": [["isrc", "uscl12400001"]],
}


def provider(domain, available=True):
    return {"domain": domain, "available": available}


def resolver(handlers, fetcher=None, **music) -> tuple[MusicResolver, FakeMAClient]:
    client = FakeMAClient(handlers)
    return MusicResolver(FakeMusic(client, **music), fetcher), client


@pytest.mark.parametrize(
    ("url", "uri"),
    [
        ("https://music.youtube.com/channel/UCjuneVale", "ytmusic://artist/UCjuneVale"),
        ("https://music.apple.com/artist/june-vale/77", "apple_music://artist/77"),
        ("https://itunes.apple.com/us/playlist/road/pl.road", "apple_music://playlist/pl.road"),
        ("https://open.spotify.com/album/2afterglow", "spotify://album/2afterglow"),
        ("https://listen.tidal.com/track/42", "tidal://track/42"),
        ("https://deezer.com/playlist/9", "deezer://playlist/9"),
    ],
)
def test_more_link_forms(url, uri):
    assert parse(url).uri == uri


def test_not_music_links():
    for url in ("http://[::1", "ftp://open.spotify.com/track/1", "https://cast.home.example/song"):
        assert parse(url) is None
        assert not MusicResolver(FakeMusic()).claims(url)
    assert MusicResolver(FakeMusic()).claims("https://open.spotify.com/show/1")  # malformed: still ours


def test_folding_artists_and_isrc():
    assert fold("Violet Hour (feat. Someone)") == "violet hour" and fold("Café, Noir!") == "cafe noir"
    assert _isrc(VIOLET) == "USCL12400001"
    assert _isrc({"external_ids": ["isrc", ("upc", "1")], "isrc": "gbxyz"}) == "GBXYZ"
    assert _isrc({}) is None


def test_media_from_an_item():
    item = {
        **VIOLET,
        "metadata": {"images": [{"path": "/local.jpg"}, "junk", {"path": "https://images.example/v.jpg"}]},
    }
    media = media_from(item, "track", "x://y")
    assert media.title == "Violet Hour" and media.subtitle == "June Vale · Afterglow"
    assert media.artwork_url == "https://images.example/v.jpg" and media.duration == 227.0
    assert media.source == "Apple Music"
    bare = media_from({"metadata": "none", "duration": 0, "album": "flat"}, "album", "tidal://album/1")
    assert bare.ref == {"uri": "tidal://album/1", "provider": "tidal", "item_id": ""}
    assert bare.source == "Tidal" and bare.duration is None and bare.subtitle is None
    assert media_from({"provider": "soundcloud"}, "playlist", "s://p").source == "Music Assistant"


async def test_link_problems_before_music_assistant_is_asked():
    resolver_, client = resolver({})
    assert (
        await resolver_.resolve("https://open.spotify.com/user/1", room=None)
    ).problem.code == "invalid_url"
    assert (await resolver_.resolve("https://cast.home.example/", room=None)).problem.code == "invalid_url"
    artist = await resolver_.resolve("https://open.spotify.com/artist/7june", room=None)
    assert artist.problem.code == "unsupported" and not client.commands


async def test_music_assistant_unreachable():
    music = FakeMusic()
    music.error = ma_down()
    resolution = await MusicResolver(music).resolve(APPLE_SONG, room=None)
    assert (
        resolution.problem.code == "provider_unavailable"
        and "cannot be reached" in resolution.problem.message
    )
    assert resolution.problem.alternatives == ("connections",)


async def test_the_item_is_looked_up_by_uri_and_unknown_items_are_no_match():
    resolver_, client = resolver({"providers": [provider("apple_music")], "music/item_by_uri": VIOLET})
    [candidate] = (await resolver_.resolve(APPLE_SONG, room=None)).candidates
    assert candidate.media.ref["uri"] == VIOLET["uri"] and candidate.player_ids == ("couchside",)
    assert client.commands[-1] == ("music/item_by_uri", {"uri": "apple_music://track/1440000001"})
    client.handlers["music/item_by_uri"] = ma_down(sent=True)
    missing = await resolver_.resolve(APPLE_SONG, room=None)
    assert missing.problem.code == "no_match" and "Apple Music" in missing.problem.message
    client.handlers["music/item_by_uri"] = {"name": ""}
    assert (await resolver_.resolve(APPLE_SONG, room=None)).problem.code == "no_match"


def oembed(video_id):
    watch = f"https://www.youtube.com/watch?v={video_id}"
    return "https://www.youtube.com/oembed?format=json&url=" + quote(watch, safe="")


YT_LINK = "https://music.youtube.com/watch?v=v1oletH0urX"


@pytest.mark.parametrize("body", ["not json", "[]", None])
async def test_without_public_facts_there_is_no_substitute(body):
    pages = {} if body is None else {oembed("v1oletH0urX"): page(body=body)}
    handlers = {"providers": [provider("ytmusic", available=False), provider("spotify")]}
    resolver_, client = resolver(handlers, StubFetcher(pages))
    resolution = await resolver_.resolve(YT_LINK, room=None)
    assert resolution.problem.code == "provider_unavailable" and "not working" in resolution.problem.message
    assert not resolution.candidates and resolution.problem.alternatives == ()
    assert "music/search" not in [n for n, _ in client.commands]


async def test_no_fetcher_and_playlists_never_get_substitutes():
    handlers = {"providers": [provider("spotify")]}
    resolver_, _client = resolver(handlers)
    resolution = await resolver_.resolve(APPLE_SONG, room=None)
    assert "no Apple Music account" in resolution.problem.message and not resolution.candidates
    page_ = page(body='<meta property="og:title" content="Road Songs by June Vale">')
    playlist = "https://music.apple.com/us/playlist/road-songs/pl.road"
    resolver_, client = resolver(handlers, StubFetcher({playlist: page_}))
    [search] = (await resolver_.resolve(playlist, room=None)).candidates
    assert search.media.type == "music_search" and search.media.ref == {"query": "Road Songs"}
    assert "music/search" not in [n for n, _ in client.commands]


APPLE_PAGE = (
    '<meta property="og:title" content="Violet Hour by June Vale">'
    '<meta property="music:album" content="Afterglow">'
    '<meta property="music:isrc" content="USCL12400001">'
)


def candidate(provider_, **changes):
    return {**VIOLET, "provider": provider_, "uri": f"{provider_}://track/v", **changes}


async def test_only_exact_recordings_on_working_providers_are_offered():
    found = [
        "junk",
        candidate("apple_music"),  # the provider that is down
        candidate("deezer"),  # not set up and not mapped
        candidate("soundcloud", provider_mappings=[{"provider_domain": "spotify"}, "junk"]),
        candidate("spotify", name="Violet Hour (Live)"),
        candidate("spotify", available=False),
        candidate("spotify", artists=[{"name": "Someone Else"}]),
        candidate("spotify", album={"name": "Other Album"}),
        candidate("spotify", external_ids=[["isrc", "GB0000000000"]]),
        candidate("spotify", item_id="ok", artist_str="June Vale", artists=[]),
    ]
    handlers = {
        "providers": [provider("apple_music", available=False), provider("spotify")],
        "music/search": {"tracks": found},
    }
    resolver_, client = resolver(handlers, StubFetcher({APPLE_SONG: page(body=APPLE_PAGE)}))
    resolution = await resolver_.resolve(APPLE_SONG, room=None)
    first, *others = resolution.candidates  # the search first: it plays nothing, so nothing is asked
    assert resolution.problem is None and not resolution.ambiguous
    assert first.media.ref == {"query": "June Vale Violet Hour"} and "not working" in first.notes[0]
    assert [c.media.source for c in others] == ["Music Assistant", "Spotify"]
    assert [c.media.ref["item_id"] for c in others] == ["1440000001", "ok"]
    assert all(c.notes[0] == "substitute" and "the same song" in c.notes[1] for c in others)
    [(_name, args)] = [c for c in client.commands if c[0] == "music/search"]
    assert args["search_query"] == "June Vale Violet Hour" and args["media_types"] == ["track"]


async def test_page_facts_from_other_tags_and_a_failed_search():
    album_page = (
        '<meta property="og:title" content="Afterglow">'
        '<meta property="music:musician" content="June Vale">'
        '<meta property="music:album" content="https://music.apple.com/album/1">'
    )
    link = "https://music.apple.com/us/album/afterglow/1440000000"
    handlers = {"providers": [provider("spotify")], "music/search": ma_down(sent=True)}
    resolver_, _client = resolver(handlers, StubFetcher({link: page(body=album_page)}))
    facts = await resolver_._public_facts(parse(link))
    assert facts == {"title": "Afterglow", "artist": "June Vale", "album": None, "isrc": None}
    [search] = (await resolver_.resolve(link, room=None)).candidates  # no substitutes, still a search
    assert search.media.ref == {"query": "June Vale Afterglow"}
    by = (
        '<meta property="og:title" content="Violet Hour by The Band">'
        '<meta name="twitter:audio:artist_name" content="June Vale">'
    )
    resolver_, _client = resolver(handlers, StubFetcher({APPLE_SONG: page(body=by)}))
    facts = await resolver_._public_facts(parse(APPLE_SONG))
    assert facts["title"] == "Violet Hour by The Band" and facts["artist"] == "June Vale"  # not split
    resolver_, _client = resolver(handlers, StubFetcher({APPLE_SONG: page(status=404)}))
    assert await resolver_._public_facts(parse(APPLE_SONG)) == {}


async def test_youtube_music_facts_come_from_oembed():
    body = json.dumps({"title": "Violet Hour", "author_name": "June Vale - Topic"})
    resolver_, _client = resolver({}, StubFetcher({oembed("v1oletH0urX"): page(body=body)}))
    assert await resolver_._public_facts(parse(YT_LINK)) == {"title": "Violet Hour", "artist": "June Vale"}
    link = MusicLink("ytmusic", "track", "v1oletH0urX", YT_LINK)
    resolver_, _client = resolver({}, StubFetcher({oembed("v1oletH0urX"): page(status=500)}))
    assert await resolver_._public_facts(link) == {}


def tags(**props):
    return "".join(f'<meta property="{k.replace("__", ":")}" content="{v}">' for k, v in props.items())


@pytest.mark.parametrize(
    ("url", "props", "title", "artist"),
    [
        (  # links stand where one expects names
            "https://open.spotify.com/track/6violet",
            {
                "og__title": "Violet Hour",
                "og__description": "June Vale · Afterglow · Song · 2024",
                "music__musician": "https://open.spotify.com/artist/7june",
                "music__album": "https://open.spotify.com/album/2after",
            },
            "Violet Hour",
            "June Vale",
        ),
        (
            "https://open.spotify.com/album/2afterglow",
            {
                "og__title": "Listen to Afterglow - Album by June Vale | Spotify",
                "music__song": "https://open.spotify.com/track/6violet",
            },
            "Afterglow",
            "June Vale",
        ),
        ("https://open.spotify.com/artist/7june", {"og__title": "June Vale"}, "June Vale", None),
        ("https://open.spotify.com/track/6violet", {"og__title": "Spotify"}, None, None),
        (
            "https://music.apple.com/us/album/afterglow/144?i=1440000001",
            {
                "og__title": "Violet Hour by June Vale on Apple Music",
                "music__song": "https://music.apple.com/us/song/violet-hour/1440000001",
            },
            "Violet Hour",
            "June Vale",
        ),
        (
            "https://www.deezer.com/us/track/99",
            {"og__title": "Violet Hour", "og__description": "June Vale - song - 2024"},
            "Violet Hour",
            "June Vale",
        ),
        ("https://tidal.com/track/42", {"og__title": "June Vale - Violet Hour"}, "Violet Hour", "June Vale"),
        (
            "https://music.youtube.com/browse/MPREb_after",
            {"og__title": "Afterglow", "og__description": "Album • June Vale"},
            "Afterglow",
            "June Vale",
        ),
        ("https://music.youtube.com/channel/UCjune", {"og__title": "undefined"}, None, None),
    ],
)
def test_what_each_services_page_says(url, props, title, artist):
    facts = page_facts(parse(url), parse_page(tags(**props).encode(), url))
    assert (facts["title"], facts["artist"]) == (title, artist)


def test_a_cover_picture_is_kept_when_it_is_secure():
    link = parse(APPLE_SONG)
    for image, kept in (("https://images.example/v.jpg", True), ("http://images.example/v.jpg", False)):
        body = tags(og__title="Violet Hour", og__image=image).encode()
        assert ("image" in page_facts(link, parse_page(body, APPLE_SONG))) is kept


async def test_an_artist_link_searches_for_the_artist():
    link = "https://open.spotify.com/artist/7june"
    resolver_, client = resolver({}, StubFetcher({link: page(body=tags(og__title="June Vale"))}))
    [search] = (await resolver_.resolve(link, room=None)).candidates
    assert search.media.ref == {"query": "June Vale"} and not client.commands
    assert "artist" in search.notes[0]


async def test_music_assistant_not_connected_still_finds_the_song_in_couchside():
    pages = StubFetcher({APPLE_SONG: page(body=APPLE_PAGE)})
    music = FakeMusic(configured=False)
    music.error = ma_down()
    found = await MusicResolver(music, pages).resolve(APPLE_SONG, room=None)
    [search] = found.candidates
    assert search.notes[0] == "Music Assistant is not connected on this TV" and found.problem is None


async def test_an_item_this_account_may_not_play_is_never_played():
    blocked = {**VIOLET, "provider_mappings": [{"provider_domain": "apple_music", "available": False}]}
    handlers = {"providers": [provider("apple_music")], "music/item_by_uri": blocked}
    resolver_, _client = resolver(handlers, StubFetcher({APPLE_SONG: page(body=APPLE_PAGE)}))
    [search] = (await resolver_.resolve(APPLE_SONG, room=None)).candidates
    assert search.media.type == "music_search" and "does not let this TV" in search.notes[0]
    resolver_, _client = resolver(handlers)
    assert (await resolver_.resolve(APPLE_SONG, room=None)).problem.code == "provider_unavailable"


async def test_every_wait_is_bounded(monkeypatch):
    async def never(*_args, **_kwargs):
        await asyncio.sleep(60)

    for name in ("MA_TIMEOUT", "FACTS_TIMEOUT", "MATCHES_TIMEOUT"):
        monkeypatch.setattr(music_module, name, 0.02)
    music = FakeMusic()
    music.get_client = never
    slow = MusicResolver(music, StubFetcher({APPLE_SONG: page(body=APPLE_PAGE)}))
    [search] = (await slow.resolve(APPLE_SONG, room=None)).candidates
    assert "did not answer in time" in search.notes[0]
    slow._public_facts = never
    assert (await slow.resolve(APPLE_SONG, room=None)).problem.code == "provider_unavailable"
    resolver_, _client = resolver({}, StubFetcher({APPLE_SONG: page(body=APPLE_PAGE)}))
    resolver_._confirmed_matches = never
    assert len((await resolver_.resolve(APPLE_SONG, room=None)).candidates) == 1


async def test_a_music_video_upload_is_named_like_the_song():
    title = "June Vale - Violet Hour (Official Video) [4K Remaster]"
    body = json.dumps({"title": title, "author_name": "June Vale"})
    resolver_, _client = resolver({}, StubFetcher({oembed("v1oletH0urX"): page(body=body)}))
    assert await resolver_._public_facts(parse(YT_LINK)) == {"title": "Violet Hour", "artist": "June Vale"}


def test_log_labels_say_service_and_kind_only():
    label = MusicResolver(FakeMusic()).label
    assert label(YT_LINK) == "YouTube Music track" and label("https://cast.home.example/") == "music link"
