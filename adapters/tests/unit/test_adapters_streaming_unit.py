"""Streaming-service title pages mapped to Stremio TV, and the page facts film links use.

Recorded public metadata with sample titles (Alpine Light, Harbour Lights), never real catalog
entries."""

from __future__ import annotations

import json

import pytest
from adapters_stubs import StubFetcher, page

from couchloom_adapters.resolvers.film import (
    CINEMETA,
    Catalog,
    FilmQuery,
    FilmResolver,
    page_title,
    read_page,
)
from couchloom_adapters.resolvers.page import one_imdb_id, parse_page
from couchloom_adapters.resolvers.streaming import (
    SERVICES,
    Service,
    StreamingResolver,
    _slug,
    clean_title,
    page_url,
    service_for,
    title_year,
)

ALPINE = {"id": "tt9900001", "name": "Alpine Light", "releaseInfo": "2025", "genres": ["Documentary"]}
ALPINE_1970 = {"id": "tt9900003", "name": "Alpine Light", "releaseInfo": "1970"}
STORIES = {"id": "tt9900002", "name": "Alpine Light Stories", "releaseInfo": "2023"}
HARBOUR = {
    "id": "tt9100001",
    "name": "Harbour Lights",
    "releaseInfo": "2021–",
    "videos": [{"id": "tt9100001:1:2", "season": 1, "episode": 2, "name": "Low Tide"}],
}
SEARCH = CINEMETA + "/catalog/{kind}/top/search={q}.json"


def ld(obj) -> str:
    return f'<script type="application/ld+json">{json.dumps(obj)}</script>'


def html(*parts: str) -> tuple:
    return page(body="<html><head>" + "".join(parts) + "</head><body></body></html>")


def og(prop: str, value: str) -> str:
    return f'<meta property="{prop}" content="{value}">'


def search(kind: str, q: str, metas) -> tuple[str, tuple]:
    return SEARCH.format(kind=kind, q=q), page(body=json.dumps({"metas": metas}))


def meta(kind: str, item) -> tuple[str, tuple]:
    return f"{CINEMETA}/meta/{kind}/{item['id']}.json", page(body=json.dumps({"meta": item}))


def resolver(pages: dict) -> tuple[StreamingResolver, StubFetcher]:
    fetcher = StubFetcher(pages)
    return StreamingResolver(FilmResolver(Catalog(fetcher))), fetcher


ALPINE_SEARCH = dict(
    [
        search("movie", "Alpine%20Light", [ALPINE, ALPINE_1970, STORIES]),
        search("movie", "alpine%20light", [ALPINE, ALPINE_1970, STORIES]),  # a slug, as typed
    ]
)


async def test_netflix_page_with_title_and_year_is_one_exact_title():
    url = "https://www.netflix.com/title/80000001"
    films, _ = resolver(
        {
            url: html(
                ld(
                    {
                        "@context": "https://schema.org",
                        "@type": "Movie",
                        "name": "Alpine Light",
                        "dateCreated": "2025-03-01",
                    }
                )
            ),
            **ALPINE_SEARCH,
        }
    )
    found = await films.resolve(url, room=None)
    [candidate] = found.candidates
    assert not found.ambiguous and found.problem is None
    assert candidate.media.ref == {"imdb_id": "tt9900001"} and candidate.player_ids == ("stremio",)
    assert candidate.media.source == "Stremio TV · matched from a Netflix link"
    assert candidate.notes == ()


async def test_netflix_watch_links_read_the_public_title_page():
    films, fetcher = resolver({})
    found = await films.resolve("https://www.netflix.com/watch/80000001?trackId=1", room=None)
    assert fetcher.fetched[0][0] == "https://www.netflix.com/title/80000001"
    assert found.problem.code == "no_match" and "does not say which title" in found.problem.message
    [browser] = found.candidates
    assert browser.media.type == "webpage" and browser.player_ids == ("browser",)
    assert browser.media.ref == {"url": "https://www.netflix.com/title/80000001"}
    assert found.problem.alternatives == ("find_in_stremio",)


async def test_a_page_without_a_year_is_a_choice_to_confirm():
    url = "https://www.disneyplus.com/movies/alpine-light/1a2b3c4d5e6f"
    films, _ = resolver(
        {
            url: html(og("og:title", "Watch Alpine Light | Disney+"), og("og:type", "video.movie")),
            **ALPINE_SEARCH,
        }
    )
    found = await films.resolve(url, room=None)
    assert found.ambiguous and found.problem is None
    assert [c.media.ref["imdb_id"] for c in found.candidates] == ["tt9900001", "tt9900003"]
    assert all("confirm" in c.notes for c in found.candidates)
    assert all(c.media.source == "Stremio TV · matched from a Disney+ link" for c in found.candidates)


async def test_a_year_in_the_page_title_counts_and_one_year_off_still_matches():
    url = "https://www.primevideo.com/detail/0ALPINELIGHT0/"
    films, _ = resolver({url: html(og("og:title", "Prime Video: Alpine Light (2024)")), **ALPINE_SEARCH})
    found = await films.resolve(url, room=None)
    [candidate] = found.candidates
    assert candidate.media.ref == {"imdb_id": "tt9900001"} and not found.ambiguous


async def test_a_stated_imdb_id_is_used_directly():
    url = "https://tv.apple.com/us/movie/alpine-light/umc.cmc.0alpinelight0"
    films, fetcher = resolver(
        {
            url: html(
                ld(
                    {
                        "@type": "Movie",
                        "name": "Alpine Light",
                        "sameAs": ["https://www.imdb.com/title/tt9900001/"],
                    }
                )
            ),
            **dict([meta("movie", ALPINE)]),
        }
    )
    found = await films.resolve(url, room=None)
    assert found.candidates[0].media.ref == {"imdb_id": "tt9900001"}
    assert not any("search=" in u for u, _h, _t in fetcher.fetched)


async def test_an_episode_page_maps_to_that_episode_of_the_series():
    url = "https://www.hulu.com/series/harbour-lights-0c1d2e3f"
    episode = {
        "@type": "TVEpisode",
        "name": "Low Tide",
        "episodeNumber": 2,
        "partOfSeason": {"@type": "TVSeason", "seasonNumber": 1},
        "partOfSeries": {"@type": "TVSeries", "name": "Harbour Lights", "startDate": "2021-01-01"},
    }
    films, _ = resolver(
        {
            url: html(ld({"@graph": [{"@type": "WebPage"}, episode]})),
            **dict([search("series", "Harbour%20Lights", [HARBOUR]), meta("series", HARBOUR)]),
        }
    )
    found = await films.resolve(url, room=None)
    [candidate] = found.candidates
    assert candidate.media.type == "episode" and candidate.media.ref["video_id"] == "tt9100001:1:2"
    assert candidate.media.source == "Stremio TV · matched from a Hulu link"


async def test_a_sign_in_wall_offers_the_address_words_as_a_search_and_the_page():
    url = "https://play.max.com/movie/0c1d2e3f-alpine-light"
    films, _ = resolver(
        {url: html('<title>Sign in</title></head><body><input type="password">'), **ALPINE_SEARCH}
    )
    found = await films.resolve(url, room=None)
    assert found.problem.code == "no_match" and "needs a sign-in" in found.problem.message
    assert found.ambiguous
    refs = [c.media.ref for c in found.candidates]
    assert refs == [{"imdb_id": "tt9900001"}, {"imdb_id": "tt9900003"}, {"url": url}]
    assert all("confirm" in c.notes for c in found.candidates[:2])
    assert found.candidates[0].media.source == "Stremio TV · search for alpine light"


async def test_no_exact_match_offers_similar_titles_and_the_page():
    url = "https://www.justwatch.com/us/movie/alpine-light"
    films, _ = resolver(
        {
            url: html(ld({"@type": "Movie", "name": "Alpine Light", "datePublished": "2025"})),
            **dict([search("movie", "Alpine%20Light", [STORIES])]),
        }
    )
    found = await films.resolve(url, room=None)
    assert found.problem.code == "no_match"
    assert found.problem.message == "Stremio TV has no exact match for Alpine Light (2025)"
    assert [c.media.type for c in found.candidates] == ["movie", "webpage"] and found.ambiguous
    assert found.candidates[0].media.title == "Alpine Light Stories"


async def test_no_match_without_a_title_keeps_the_catalog_message():
    url = "https://www.rottentomatoes.com/m/alpine_light"
    films, _ = resolver(
        {
            url: html(
                ld({"@type": "Movie", "name": "Alpine Light", "sameAs": "https://imdb.com/title/tt0000042/"})
            )
        }
    )
    found = await films.resolve(url, room=None)
    assert found.problem.message == "Stremio TV has no exact match for Alpine Light"
    assert [c.media.type for c in found.candidates] == ["webpage"]


async def test_a_catalog_that_cannot_be_reached_leaves_the_page():
    url = "https://www.rottentomatoes.com/m/alpine_light"
    films, _ = resolver(
        {
            url: html(og("og:title", "Alpine Light")),
            SEARCH.format(kind="movie", q="Alpine%20Light"): page(status=500, body="{}"),
            SEARCH.format(kind="series", q="Alpine%20Light"): page(status=500, body="{}"),
        }
    )
    found = await films.resolve(url, room=None)
    assert found.problem.code == "provider_unavailable" and found.problem.alternatives == ()
    assert [c.media.type for c in found.candidates] == ["webpage"]


async def test_a_page_without_title_nor_slug_and_a_search_that_finds_nothing():
    films, _ = resolver({})
    walled = await films.resolve("https://www.hulu.com/movie/alpine-light-0c1d2e3f", room=None)
    assert [c.media.type for c in walled.candidates] == ["webpage"]
    assert (await films.resolve("https://cast.home.example/", room=None)).problem.code == "invalid_url"


def test_services_and_their_addresses():
    assert service_for("https://www.amazon.com/gp/video/detail/B0ALPINE01/").label == "Prime Video"
    assert service_for("https://www.amazon.com/dp/B0ALPINE01") is None  # a shop page
    assert service_for("ftp://netflix.com/title/1") is None and service_for("http://[::1") is None
    assert service_for("https://cast.home.example/") is None
    assert {s.client for s in SERVICES} == {None}  # no controllable client on this TV
    netflix = SERVICES[0]
    assert (
        page_url(netflix, "https://www.netflix.com/de-en/watch/80000001")
        == "https://www.netflix.com/title/80000001"
    )
    assert page_url(SERVICES[1], "https://www.disneyplus.com/watch/1") == "https://www.disneyplus.com/watch/1"


def test_a_controllable_client_would_come_first():
    films = StreamingResolver(FilmResolver(Catalog(StubFetcher())))
    assert films._players(Service("x", "X", ("x.example",), client="x_app")) == ("x_app", "stremio")
    assert films.claims("https://www.netflix.com/title/1") and not films.claims("https://cast.home.example/")


@pytest.mark.parametrize(
    ("raw", "clean", "year"),
    [
        ("Watch Alpine Light | Netflix Official Site", "Alpine Light", None),
        ("Alpine Light (2025) - Rotten Tomatoes", "Alpine Light", 2025),
        ("Prime Video: Alpine Light", "Alpine Light", None),
        ("“Alpine Light” on Hulu", "Alpine Light” on Hulu", None),
        ("Alpine Light | Stream on Max", "Alpine Light | Stream on Max", None),
    ],
)
def test_title_cleaning(raw, clean, year):
    assert clean_title(raw) == clean and title_year(raw) == year


def test_slug_titles():
    assert _slug("https://www.hulu.com/movie/alpine-light-0c1d2e3f") == ("alpine light", "movie")
    assert _slug("https://www.justwatch.com/us/tv-show/harbour-lights") == ("harbour lights", "series")
    assert _slug("https://tv.apple.com/us/movie/umc.cmc.0abc") == (None, None)
    assert _slug("https://www.netflix.com/title/80000001") == (None, None)
    assert title_year(None) is None


# -- page facts ---------------------------------------------------------------------------------
def test_page_title_from_linked_data_and_opengraph():
    def facts(*parts):
        return page_title(parse_page(("<html><head>" + "".join(parts)).encode(), "https://x.example/"))

    season = facts(
        ld({"@type": ["TVSeason"], "name": "Season 1", "partOfSeries": {"name": "Harbour Lights"}})
    )
    assert (season.kind, season.title) == ("series", "Harbour Lights")
    lone_season = facts(ld({"@type": "TVSeason", "name": "Season 1"}))
    assert lone_season.title == "Season 1"
    no_series = facts(ld({"@type": "TVEpisode", "name": "Low Tide"}), og("og:title", "Low Tide"))
    assert no_series.title == "Low Tide" and no_series.kind is None
    half = facts(
        ld({"@type": "TVEpisode", "name": "x", "episodeNumber": "two", "partOfSeries": {"name": "H"}})
    )
    assert (half.title, half.season, half.episode) == ("H", None, None)
    unnamed = facts(ld({"@type": "Movie"}), og("og:type", "video.episode"))
    assert unnamed.title is None and unnamed.kind == "series"
    released = facts(ld({"@type": "Movie", "name": "A", "releasedEvent": [{"startDate": "1999"}]}))
    assert released.year == 1999
    dated = facts(og("og:title", "A"), og("og:type", "video.movie"), og("video:release_date", "2025-01-01"))
    assert (dated.kind, dated.year) == ("movie", 2025)
    assert facts().title is None


def test_linked_data_and_links_in_pages():
    body = (
        "<html><head>"
        '<link rel="canonical" href="/title/1"><link rel="alternate" type="application/rss+xml" href="/feed">'
        '<script type="application/ld+json">{broken</script>'
        + ld(
            [[[[[{"@type": "Movie", "name": "deep"}]]]]],
        )
        + '</head><body><a href="//www.imdb.com/title/tt9900001/?ref_=x">IMDb</a><a href="/x">x</a>'
        '<audio src="/a.mp3"><source src="/b.mp3"></audio><source src="/not-audio.mp4"></body></html>'
    )
    meta = parse_page(body.encode(), "https://x.example/page")
    assert meta.canonical == "https://x.example/title/1" and meta.feeds == ["https://x.example/feed"]
    assert meta.linked_data == []  # too deep, and the broken block is skipped
    assert meta.audio_sources == ["https://x.example/a.mp3", "https://x.example/b.mp3"]
    assert one_imdb_id(meta) == "tt9900001"
    two = parse_page(
        b'<a href="https://imdb.com/title/tt0000001/">a</a><a href="https://m.imdb.com/title/tt0000002">b</a>',
        "https://x.example/",
    )
    assert one_imdb_id(two) is None


async def test_film_pages_state_the_imdb_id_or_the_year():
    letterboxd = "https://letterboxd.com/film/alpine-light/"
    pages = {
        letterboxd: html('</head><body><a href="http://www.imdb.com/title/tt9900001/maindetails">IMDb</a>'),
        **dict([meta("movie", ALPINE)]),
    }
    films = FilmResolver(Catalog(StubFetcher(pages)))
    found = await films.resolve(letterboxd, room=None)
    assert found.candidates[0].media.ref == {"imdb_id": "tt9900001"} and found.candidates[0].notes == ()
    trakt = "https://trakt.tv/movies/alpine-light"
    pages = {
        trakt: html(ld({"@type": "Movie", "name": "Alpine Light", "datePublished": "2025"})),
        **ALPINE_SEARCH,
    }
    found = await FilmResolver(Catalog(StubFetcher(pages))).resolve(trakt, room=None)
    assert [c.media.ref["imdb_id"] for c in found.candidates] == ["tt9900001"] and not found.ambiguous
    other = {
        trakt: html(ld({"@type": "Movie", "name": "Something Else", "datePublished": "2025"})),
        **ALPINE_SEARCH,
    }
    found = await FilmResolver(Catalog(StubFetcher(other))).resolve(trakt, room=None)
    assert len(found.candidates) == 2 and all("confirm" in c.notes for c in found.candidates)


async def test_unreadable_pages_change_nothing():
    fetcher = StubFetcher({"https://x.example/a": page(content_type="application/json", body="{}")})
    assert await read_page(fetcher, "https://x.example/a") is None
    assert await read_page(fetcher, "https://x.example/missing") is None


async def test_known_ids_with_season_and_episode_and_people_links():
    films = FilmResolver(Catalog(StubFetcher(dict([meta("series", HARBOUR)]))))
    found = await films.lookup(FilmQuery("series", known_id="tt9100001", season=1, episode=2))
    assert found.candidates[0].media.ref["video_id"] == "tt9100001:1:2"
    person = await films.resolve("https://www.imdb.com/name/nm0000151/", room=None)
    assert person.problem.message == "This IMDb link is a person, not a film or series"


async def test_other_imdb_pages_and_odd_linked_data():
    films = FilmResolver(Catalog(StubFetcher()))
    chart = await films.resolve("https://www.imdb.com/chart/top/", room=None)
    assert chart.problem.message == "This IMDb link does not name a title"
    assert parse_page(ld("just text").encode(), "https://x.example/").linked_data == []


async def test_a_slug_search_with_the_catalog_down_still_offers_the_page():
    url = "https://www.hulu.com/movie/alpine-light-0c1d2e3f"
    films, _ = resolver({SEARCH.format(kind="movie", q="alpine%20light"): page(status=500, body="{}")})
    found = await films.resolve(url, room=None)
    assert [c.media.type for c in found.candidates] == ["webpage"] and found.problem.code == "no_match"
