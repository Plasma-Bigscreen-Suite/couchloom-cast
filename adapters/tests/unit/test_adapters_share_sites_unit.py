"""Twitch and Vimeo, podcasts and short share links, with recorded public answers (sample data)."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest
from adapters_stubs import FakeMAClient, FakeMusic, StubFetcher, page
from couchloom_protocol.ports import Candidate, FetchResult, Media, Problem, Resolution

from couchloom_adapters.resolvers import podcast, video_sites
from couchloom_adapters.resolvers.music import MusicResolver
from couchloom_adapters.resolvers.shortlinks import ShortLinkResolver, is_short
from couchloom_adapters.resolvers.video_sites import VideoSiteResolver
from couchloom_adapters.resolvers.web import WebResolver

MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + b"\x00" * 400
MP4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41" + b"\x00" * 400
AUDIO = "https://media.example/ep1.mp3"


def html(*parts: str) -> tuple:
    return page(body="<html><head>" + "".join(parts) + "</head><body></body></html>")


def og(prop: str, value: str) -> str:
    return f'<meta property="{prop}" content="{value}">'


def audio(url: str = AUDIO) -> tuple[str, tuple]:
    return url, page(content_type="audio/mpeg", body=MP3)


# -- Twitch and Vimeo -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("url", "site", "kind", "item", "opens"),
    [
        (
            "https://www.twitch.tv/AlpineLight",
            "twitch",
            "channel",
            "alpinelight",
            "https://www.twitch.tv/alpinelight",
        ),
        (
            "https://m.twitch.tv/videos/1234567890",
            "twitch",
            "video",
            "1234567890",
            "https://www.twitch.tv/videos/1234567890",
        ),
        (
            "https://clips.twitch.tv/AlpineClip-AbCd",
            "twitch",
            "clip",
            "AlpineClip-AbCd",
            "https://clips.twitch.tv/AlpineClip-AbCd",
        ),
        (
            "https://www.twitch.tv/alpinelight/clip/AlpineClip-AbCd",
            "twitch",
            "clip",
            "AlpineClip-AbCd",
            "https://clips.twitch.tv/AlpineClip-AbCd",
        ),
        (
            "https://vimeo.com/76979871",
            "vimeo",
            "video",
            "76979871",
            "https://player.vimeo.com/video/76979871",
        ),
        (
            "https://vimeo.com/76979871/0a1b2c3d4e",
            "vimeo",
            "video",
            "76979871",
            "https://player.vimeo.com/video/76979871?h=0a1b2c3d4e",
        ),
        (
            "https://vimeo.com/channels/staffpicks/76979871",
            "vimeo",
            "video",
            "76979871",
            "https://player.vimeo.com/video/76979871",
        ),
        (
            "https://player.vimeo.com/video/76979871?h=0a1b2c3d4e",
            "vimeo",
            "video",
            "76979871",
            "https://player.vimeo.com/video/76979871?h=0a1b2c3d4e",
        ),
        (
            "https://player.vimeo.com/video/76979871?h=NOT-HEX",
            "vimeo",
            "video",
            "76979871",
            "https://player.vimeo.com/video/76979871",
        ),
    ],
)
def test_site_link_forms(url, site, kind, item, opens):
    link = video_sites.parse(url)
    assert (link.site, link.kind, link.item_id, link.page) == (site, kind, item, opens)


@pytest.mark.parametrize(
    "url",
    ["https://www.twitch.tv/directory", "https://www.twitch.tv/", "https://vimeo.com/channels/staffpicks"],
)
def test_site_links_that_name_nothing(url):
    with pytest.raises(ValueError):
        video_sites.parse(url)
    assert VideoSiteResolver(StubFetcher(), WebResolver(StubFetcher())).claims(url)


async def test_vimeo_opens_its_own_player_with_oembed_facts():
    fetcher = StubFetcher(
        {
            "https://vimeo.com/76979871": html(og("og:title", "Alpine Light on Vimeo")),
            video_sites.VIMEO_OEMBED.format(url="https%3A%2F%2Fvimeo.com%2F76979871"): page(
                content_type="application/json",
                body=json.dumps(
                    {
                        "title": "Alpine Light",
                        "author_name": "June Vale",
                        "thumbnail_url": "https://i.vimeocdn.com/a.jpg",
                    }
                ),
            ),
        }
    )
    sites = VideoSiteResolver(fetcher, WebResolver(fetcher))
    found = await sites.resolve("https://vimeo.com/76979871", room=None)
    [candidate] = found.candidates
    assert candidate.media.type == "webpage" and candidate.player_ids == ("browser",)
    assert candidate.media.ref == {"url": "https://player.vimeo.com/video/76979871"}
    assert (candidate.media.title, candidate.media.subtitle) == ("Alpine Light", "June Vale")
    assert candidate.media.artwork_url == "https://i.vimeocdn.com/a.jpg" and candidate.notes == (
        video_sites.NOTE,
    )


@pytest.mark.parametrize("answer", [page(status=404), page(body="not json"), page(body="[1]")])
async def test_vimeo_without_oembed_keeps_the_page_facts(answer):
    fetcher = StubFetcher(
        {
            "https://vimeo.com/76979871/0a1b2c3d4e": html(og("og:title", "Alpine Light")),
            video_sites.VIMEO_OEMBED.format(url="https%3A%2F%2Fvimeo.com%2F76979871%2F0a1b2c3d4e"): answer,
        }
    )
    found = await VideoSiteResolver(fetcher, WebResolver(fetcher)).resolve(
        "https://vimeo.com/76979871/0a1b2c3d4e", room=None
    )
    assert found.candidates[0].media.title == "Alpine Light"


async def test_twitch_channels_are_live_pages_and_clips_say_so():
    fetcher = StubFetcher(
        {
            "https://www.twitch.tv/alpinelight": html(og("og:title", "alpinelight - Twitch")),
            "https://clips.twitch.tv/AlpineClip-AbCd": html(og("og:title", "A clip")),
        }
    )
    sites = VideoSiteResolver(fetcher, WebResolver(fetcher))
    channel = (await sites.resolve("https://www.twitch.tv/alpinelight", room=None)).candidates[0]
    assert (
        channel.media.live and channel.media.subtitle == "Live channel" and channel.media.source == "Twitch"
    )
    clip = (await sites.resolve("https://clips.twitch.tv/AlpineClip-AbCd", room=None)).candidates[0]
    assert clip.media.subtitle == "Clip" and not clip.media.live


async def test_a_declared_public_stream_plays_in_the_video_player():
    fetcher = StubFetcher(
        {
            "https://www.twitch.tv/videos/1234567890": html(
                og("og:title", "Alpine Light VOD"), og("og:video", "https://media.example/vod.mp4")
            ),
            "https://media.example/vod.mp4": page(content_type="video/mp4", body=MP4),
        }
    )
    found = await VideoSiteResolver(fetcher, WebResolver(fetcher)).resolve(
        "https://www.twitch.tv/videos/1234567890", room=None
    )
    [candidate] = found.candidates
    assert candidate.media.type == "stream" and candidate.media.source == "Twitch"
    assert candidate.player_ids == ("direct", "browser")


async def test_site_problems_pass_through():
    fetcher = StubFetcher()
    sites = VideoSiteResolver(fetcher, WebResolver(fetcher))
    assert (await sites.resolve("https://www.twitch.tv/videos/1", room=None)).problem.code == "invalid_url"
    assert (await sites.resolve("https://www.twitch.tv/directory", room=None)).problem.code == "invalid_url"
    assert (await sites.resolve("https://cast.home.example/", room=None)).problem.code == "invalid_url"
    assert video_sites.parse("ftp://vimeo.com/1") is None and video_sites.parse("http://[::1") is None


# -- podcasts -------------------------------------------------------------------------------------
APPLE_SHOW = "https://podcasts.apple.com/us/podcast/alpine-light-radio/id1500000000"


def lookup(episodes: list[dict]) -> tuple[str, tuple]:
    results = [{"wrapperType": "track", "kind": "podcast", "collectionName": "Alpine Light Radio"}, *episodes]
    return podcast.LOOKUP.format(show="1500000000"), page(body=json.dumps({"results": results}))


def episode(n: int, **extra) -> dict:
    return {
        "wrapperType": "podcastEpisode",
        "trackId": 1000600000000 + n,
        "trackName": f"Episode {n}",
        "collectionName": "Alpine Light Radio",
        "episodeUrl": f"https://media.example/ep{n}.mp3",
        "releaseDate": f"2026-12-{n:02d}T00:00:00Z",
        "trackTimeMillis": 1_800_000,
        "artworkUrl600": "https://is1-ssl.mzstatic.com/a.jpg",
        **extra,
    }


def podcasts(pages: dict) -> podcast.PodcastResolver:
    fetcher = StubFetcher(pages)
    return podcast.PodcastResolver(fetcher, WebResolver(fetcher).media_at)


@pytest.mark.parametrize(
    ("url", "kind", "show", "item"),
    [
        (APPLE_SHOW + "?i=1000600000001", "apple", "1500000000", "1000600000001"),
        ("https://itunes.apple.com/podcast/id1500000000", "apple", "1500000000", None),
        ("https://pca.st/episode/0c1d2e3f", "page", None, None),
        ("https://overcast.fm/+AbCdEfGhI", "page", None, None),
    ],
)
def test_podcast_link_forms(url, kind, show, item):
    link = podcast.parse(url)
    assert (link.kind, link.show_id, link.episode_id) == (kind, show, item)


@pytest.mark.parametrize(
    "url", ["https://podcasts.apple.com/us/podcast/x", APPLE_SHOW + "?i=abc", "https://pca.st/"]
)
def test_podcast_links_that_name_nothing(url):
    with pytest.raises(ValueError):
        podcast.parse(url)
    assert podcasts({}).claims(url)


async def test_an_apple_episode_is_its_public_audio():
    resolver = podcasts(dict([lookup([episode(1), episode(2)]), audio("https://media.example/ep1.mp3")]))
    found = await resolver.resolve(APPLE_SHOW + "?i=1000600000001", room=None)
    [candidate] = found.candidates
    assert candidate.media.type == "stream" and candidate.media.ref == {
        "url": "https://media.example/ep1.mp3"
    }
    assert (candidate.media.title, candidate.media.subtitle, candidate.media.source) == (
        "Episode 1",
        "Alpine Light Radio",
        "Podcast",
    )
    assert candidate.media.duration == 1800.0 and candidate.player_ids == ("direct",)
    assert not found.ambiguous and found.problem is None


async def test_a_show_offers_its_latest_playable_episodes():
    pages = dict([lookup([episode(n) for n in range(1, 8)] + [episode(9, episodeUrl=None)])])
    pages.update(audio(f"https://media.example/ep{n}.mp3") for n in (7, 6, 4, 3))
    found = await podcasts(pages).resolve(APPLE_SHOW, room=None)
    assert found.ambiguous and found.problem is None
    assert [c.media.title for c in found.candidates] == ["Episode 7", "Episode 6", "Episode 4", "Episode 3"]
    assert all("confirm" in c.notes and podcast.CHOOSE in c.notes for c in found.candidates)


async def test_an_older_episode_and_empty_or_broken_directories():
    pages = dict([lookup([episode(1)]), audio("https://media.example/ep1.mp3")])
    older = await podcasts(pages).resolve(APPLE_SHOW + "?i=42", room=None)
    assert older.problem.code == "no_match" and [c.media.title for c in older.candidates] == ["Episode 1"]
    empty = await podcasts(dict([lookup([])])).resolve(APPLE_SHOW, room=None)
    assert empty.problem.code == "no_match"
    down = await podcasts({}).resolve(APPLE_SHOW, room=None)
    assert down.problem.code == "provider_unavailable"
    nonsense = {podcast.LOOKUP.format(show="1500000000"): page(body="<html>")}
    assert (await podcasts(nonsense).resolve(APPLE_SHOW, room=None)).problem.code == "provider_unavailable"
    listed = {podcast.LOOKUP.format(show="1500000000"): page(body="[]")}
    assert (await podcasts(listed).resolve(APPLE_SHOW, room=None)).problem.code == "no_match"
    unplayable = await podcasts(dict([lookup([episode(1)])])).resolve(APPLE_SHOW, room=None)
    assert unplayable.problem.message == "None of the show's latest episodes can be played"
    assert (await podcasts({}).resolve("https://cast.home.example/", room=None)).problem.code == "invalid_url"
    assert (await podcasts({}).resolve(APPLE_SHOW + "?i=x", room=None)).problem.code == "invalid_url"
    assert podcast.parse("ftp://pca.st/x") is None and podcast.parse("http://[::1") is None


async def test_pocket_casts_and_overcast_pages_declare_their_audio():
    pages = {
        "https://pca.st/episode/0c1d2e3f": html(
            og("og:title", "Episode 1 - Pocket Casts"),
            og("og:site_name", "Alpine Light Radio"),
            og("og:audio", AUDIO),
            og("og:image", "https://static.pocketcasts.com/a.jpg"),
        ),
        "https://overcast.fm/+AbCdEfGhI": page(
            body="<html><head><title>Episode 1 — Overcast</title></head><body>"
            f'<audio controls><source src="{AUDIO}#t=0" type="audio/mpeg"></audio></body></html>'
        ),
        **dict([audio()]),
    }
    resolver = podcasts(pages)
    pocket = (await resolver.resolve("https://pca.st/episode/0c1d2e3f", room=None)).candidates[0]
    assert (pocket.media.title, pocket.media.subtitle) == ("Episode 1", "Alpine Light Radio")
    assert pocket.media.artwork_url == "https://static.pocketcasts.com/a.jpg"
    overcast = (await resolver.resolve("https://overcast.fm/+AbCdEfGhI", room=None)).candidates[0]
    assert overcast.media.title == "Episode 1" and overcast.media.ref == {"url": AUDIO}


FEED = (
    '<?xml version="1.0"?><rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>'
    "<title>Alpine Light Radio</title><itunes:image href='https://cast.home.example/show.jpg'/>"
    "<item><title>Episode 2</title><enclosure url='https://media.example/ep2.mp3' type='audio/mpeg'/>"
    "<itunes:duration>1:02:03</itunes:duration><itunes:image href='http://plain.example/x.jpg'/></item>"
    "<item><title>Notes only</title></item>"
    "<item><title>Slides</title><enclosure url='https://media.example/s.pdf' type='application/pdf'/></item>"
    "<item><title>Episode 1</title><enclosure url='https://media.example/ep1.mp3'/>"
    "<itunes:duration>734</itunes:duration></item>"
    "</channel></rss>"
)


async def test_a_show_page_that_names_its_feed_and_one_that_offers_nothing():
    pages = {
        "https://pca.st/podcast/alpine": html(
            '<link rel="alternate" type="application/rss+xml" href="https://cast.home.example/feed.xml">'
        ),
        "https://cast.home.example/feed.xml": page(content_type="application/rss+xml", body=FEED),
        "https://pca.st/podcast/empty": html(og("og:title", "Nothing here")),
        **dict([audio("https://media.example/ep2.mp3"), audio("https://media.example/ep1.mp3")]),
    }
    resolver = podcasts(pages)
    found = await resolver.resolve("https://pca.st/podcast/alpine", room=None)
    assert [c.media.title for c in found.candidates] == ["Episode 2", "Episode 1"]
    assert [c.media.duration for c in found.candidates] == [3723.0, 734.0]
    assert found.candidates[0].media.artwork_url == "https://cast.home.example/show.jpg"
    nothing = await resolver.resolve("https://pca.st/podcast/empty", room=None)
    assert nothing.problem.code == "no_match"
    gone = await resolver.resolve("https://pca.st/podcast/gone", room=None)
    assert gone.problem.code == "provider_unavailable"


async def test_an_rss_feed_link_offers_its_latest_episodes():
    pages = {
        "https://cast.home.example/feeds/alpine-light.xml": page(
            content_type="application/rss+xml", body=FEED
        ),
        "https://cast.home.example/feeds/empty.xml": page(
            content_type="text/xml", body="<rss><channel></channel></rss>"
        ),
        **dict([audio("https://media.example/ep2.mp3"), audio("https://media.example/ep1.mp3")]),
    }
    web = WebResolver(StubFetcher(pages))
    found = await web.resolve("https://cast.home.example/feeds/alpine-light.xml", room=None)
    assert found.ambiguous and [c.media.subtitle for c in found.candidates] == ["Alpine Light Radio"] * 2
    empty = await web.resolve("https://cast.home.example/feeds/empty.xml", room=None)
    assert empty.problem.code == "unsupported_media"


def test_feeds_that_are_refused_or_broken():
    assert podcast.parse_feed(b'<!DOCTYPE rss [<!ENTITY a "x">]><rss/>') == (None, [])
    assert podcast.parse_feed(b"<rss><channel>") == (None, [])
    assert podcast.parse_feed(b"<rss></rss>") == (None, [])
    assert podcast.looks_like_feed(b"<rss><channel/></rss>") and not podcast.looks_like_feed(b"<html>")
    assert (
        podcast._seconds("abc") is None and podcast._seconds("0") is None and podcast._seconds("1:x") is None
    )


async def test_audio_that_does_not_check_out_is_not_offered():
    pages = {"https://pca.st/episode/bad": html(og("og:audio", "https://media.example/page.html"))}
    pages["https://media.example/page.html"] = html(og("og:title", "x"))
    found = await podcasts(pages).resolve("https://pca.st/episode/bad", room=None)
    assert found.problem.code == "unsupported_media" and not found.candidates


# -- Spotify podcasts -----------------------------------------------------------------------------
SPOTIFY_EPISODE = "https://open.spotify.com/episode/5Xt5DXGzch68nYYamXrNxZ"
SPOTIFY_SHOW = "https://open.spotify.com/show/2MAi0BvDc6GTFvKFPXnkCL"


def spotify(pages: dict) -> MusicResolver:
    fetcher = StubFetcher(pages)
    return MusicResolver(FakeMusic(FakeMAClient()), fetcher, WebResolver(fetcher).media_at)


def itunes(entity: str, term: str, results: list) -> tuple[str, tuple]:
    return podcast.SEARCH.format(entity=entity, term=term), page(body=json.dumps({"results": results}))


async def test_a_spotify_episode_is_offered_from_the_public_feed_only_as_a_substitute():
    pages = {
        SPOTIFY_EPISODE: html(
            og("og:title", "Episode 1 | Podcast on Spotify"),
            og("og:description", "Listen to this episode from Alpine Light Radio on Spotify. Mountains."),
        ),
        **dict(
            [
                itunes("podcastEpisode", "Alpine%20Light%20Radio%20Episode%201", [episode(1), episode(2)]),
                audio("https://media.example/ep1.mp3"),
            ]
        ),
    }
    found = await spotify(pages).resolve(SPOTIFY_EPISODE, room=None)
    [candidate] = found.candidates
    assert found.problem.code == "unsupported" and found.problem.alternatives == ("confirmed_match",)
    assert found.ambiguous and "substitute" in candidate.notes and candidate.media.title == "Episode 1"


async def test_a_spotify_show_offers_the_latest_episodes_of_the_one_show_of_that_name():
    pages = {
        SPOTIFY_SHOW: html(og("og:title", "Alpine Light Radio | Podcast on Spotify")),
        **dict(
            [
                itunes(
                    "podcast",
                    "Alpine%20Light%20Radio",
                    [{"collectionName": "Alpine Light Radio", "collectionId": 1500000000}, "junk"],
                ),
                lookup([episode(1)]),
                audio("https://media.example/ep1.mp3"),
            ]
        ),
    }
    found = await spotify(pages).resolve(SPOTIFY_SHOW, room=None)
    assert [c.media.title for c in found.candidates] == ["Episode 1"] and "substitute" in found.candidates[
        0
    ].notes


@pytest.mark.parametrize(
    "pages",
    [
        {},
        {SPOTIFY_EPISODE: html(og("og:title", "Episode 1"))},
        {SPOTIFY_EPISODE: html(og("og:description", "Listen to this episode from A on Spotify"))},
        {
            SPOTIFY_EPISODE: html(
                og("og:title", "E"), og("og:description", "Listen to this episode from A on Spotify")
            )
        },
    ],
)
async def test_spotify_episodes_without_a_confirmed_feed_episode(pages):
    found = await spotify(pages).resolve(SPOTIFY_EPISODE, room=None)
    assert found.problem.code == "unsupported" and not found.candidates and found.problem.alternatives == ()


@pytest.mark.parametrize(
    "extra",
    [
        {},
        dict([itunes("podcast", "Alpine%20Light%20Radio", [])]),
        dict(
            [
                itunes(
                    "podcast",
                    "Alpine%20Light%20Radio",
                    [{"collectionName": "Alpine Light Radio", "collectionId": 1}],
                )
            ]
        ),
    ],
)
async def test_spotify_shows_without_one_matching_show(extra):
    pages = {SPOTIFY_SHOW: html(og("og:title", "Alpine Light Radio | Podcast on Spotify")), **extra}
    assert not (await spotify(pages).resolve(SPOTIFY_SHOW, room=None)).candidates
    untitled = {SPOTIFY_SHOW: html()}
    assert not (await spotify(untitled).resolve(SPOTIFY_SHOW, room=None)).candidates


async def test_spotify_podcasts_without_a_fetcher_are_plainly_unsupported():
    found = await MusicResolver(FakeMusic(FakeMAClient())).resolve(SPOTIFY_SHOW, room=None)
    assert found.problem.message.startswith("Couchloom Cast cannot play this Spotify show")


# -- short links ----------------------------------------------------------------------------------
class Target:
    id = "target"
    priority = 10

    def __init__(self):
        self.seen: list[str] = []

    def claims(self, url: str) -> bool:
        return urlsplit(url).hostname == "open.spotify.com"

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        self.seen.append(url)
        media = Media("webpage", {"url": url}, title="Target")
        return Resolution(candidates=(Candidate(media, player_ids=("browser",)),))


SPOTIFY_TRACK = "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC"


async def test_short_links_lead_to_their_target():
    target = Target()
    fetcher = StubFetcher(
        {
            "https://spotify.link/redirected": page(body="", final=SPOTIFY_TRACK),
            "https://spotify.app.link/og": html(og("og:url", SPOTIFY_TRACK)),
            "https://boxd.it/refresh": page(
                body='<meta http-equiv="refresh" content="0; url=https://open.spotify.com/album/1">'
            ),
            "https://link.deezer.com/s/none": html(og("og:title", "Deezer")),
            "https://link.deezer.com/s/loop": html(og("og:url", "https://spotify.link/redirected")),
            "https://link.deezer.com/s/other": html(
                '<link rel="canonical" href="https://cast.home.example/x">'
            ),
            "https://deezer.page.link/gone": page(status=404),
        },
        blocked={"https://dzr.page.link/private": Problem("blocked_address", "Private network")},
    )
    short = ShortLinkResolver(fetcher, [target])
    assert short.claims("https://spotify.link/x") and not short.claims("https://open.spotify.com/x")
    assert not is_short("http://[::1")
    for url in ("https://spotify.link/redirected", "https://spotify.app.link/og", "https://boxd.it/refresh"):
        assert (await short.resolve(url, room=None)).candidates[0].media.title == "Target"
    assert target.seen == [SPOTIFY_TRACK, SPOTIFY_TRACK, "https://open.spotify.com/album/1"]
    problems = {
        url: (await short.resolve(url, room=None)).problem
        for url in (
            "https://link.deezer.com/s/none",
            "https://link.deezer.com/s/loop",
            "https://link.deezer.com/s/other",
            "https://deezer.page.link/gone",
            "https://dzr.page.link/private",
        )
    }
    assert problems["https://link.deezer.com/s/none"].message == "This short link does not say where it leads"
    assert problems["https://link.deezer.com/s/loop"].message == "This short link does not say where it leads"
    assert problems["https://link.deezer.com/s/other"].message.endswith("a page the TV cannot open")
    assert problems["https://deezer.page.link/gone"].message == "This short link leads nowhere"
    assert problems["https://dzr.page.link/private"].code == "blocked_address"
    bare = ShortLinkResolver(StubFetcher({"https://boxd.it/x": FetchResult(False)}), [])
    assert (await bare.resolve("https://boxd.it/x", room=None)).problem.code == "provider_unavailable"


def test_spotify_links_naming_nothing_are_still_claimed():
    assert spotify({}).claims("https://open.spotify.com/user/1")
