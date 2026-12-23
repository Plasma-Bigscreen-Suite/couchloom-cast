"""Film and series links and the Cinemeta lookups, with an in-memory catalog."""

from __future__ import annotations

import json

import pytest
from adapters_stubs import StubFetcher, page
from couchloom_protocol.ports import FetchResult, Problem

from couchloom_adapters.resolvers.film import CINEMETA, Catalog, FilmQuery, FilmResolver, parse

SERIES = {
    "id": "tt9100001",
    "name": "Harbour Lights",
    "releaseInfo": "2021–",
    "poster": "http://images.example/plain-http.jpg",
    "videos": [
        {"id": "tt9100001:1:1", "season": 1, "episode": 1, "name": "Arrival"},
        {"id": "tt9100001:1:2", "season": 1, "number": 2, "title": "Low Tide"},
        "junk",
        {"id": 7, "season": 2, "episode": 1},
    ],
}
SPECIAL = {"id": "kitsu:4242", "name": "Harbour Lights", "year": 2022, "genre": ["Animation"]}


def catalog(*pages: tuple[str, object]) -> Catalog:
    return Catalog(StubFetcher({CINEMETA + path: answer for path, answer in pages}))


def meta(path: str, data) -> tuple[str, object]:
    return path, page(body=json.dumps({"meta": data}))


def search(path: str, metas) -> tuple[str, object]:
    return path, page(body=json.dumps({"metas": metas}))


@pytest.mark.parametrize(
    ("url", "query"),
    [
        ("stremio:///detail/movie/tt9000002", FilmQuery("movie", known_id="tt9000002")),
        ("https://www.imdb.com/de/title/tt9000002/?ref_=ext_shr", FilmQuery(None, known_id="tt9000002")),
        ("https://m.imdb.com/es-es/title/tt9000002/", FilmQuery(None, known_id="tt9000002")),
        (
            "https://app.strem.io/#/detail/series/tt9100001/tt9100001%3A1%3A2",
            FilmQuery("series", known_id="tt9100001", video_id="tt9100001:1:2"),
        ),
        ("https://web.strem.io/#/search?search=Harbour%20Lights", FilmQuery(None, title="Harbour Lights")),
        (
            "https://trakt.tv/shows/harbour-lights/seasons/1/episodes/2",
            FilmQuery("series", title="harbour lights", season=1, episode=2),
        ),
        (
            "https://www.themoviedb.org/tv/4242-harbour-lights-2021",
            FilmQuery("series", title="harbour lights", year=2021),
        ),
        (
            "https://letterboxd.com/film/the_crossing-2023/",
            FilmQuery("movie", title="the crossing", year=2023),
        ),
    ],
)
def test_link_forms(url, query):
    assert parse(url) == query


@pytest.mark.parametrize(
    "url",
    [
        "stremio:///search?search=",
        "https://www.themoviedb.org/person/1",
        "https://trakt.tv/users/alex",
        "https://letterboxd.com/alex/list/films",
    ],
)
def test_links_of_film_sites_that_name_no_title_are_claimed_and_explained(url):
    with pytest.raises(ValueError):
        parse(url)
    resolver = FilmResolver(catalog())
    assert resolver.claims(url)


async def test_unclaimed_links():
    resolver = FilmResolver(catalog())
    for url in ("https://cast.home.example/film", "ftp://imdb.com/title/tt9000002", "http://[::1"):
        assert parse(url) is None and not resolver.claims(url)
    assert (await resolver.resolve("https://cast.home.example/", room=None)).problem.code == "invalid_url"
    bad = await resolver.resolve("https://trakt.tv/users/alex", room=None)
    assert bad.problem.code == "invalid_url" and bad.problem.alternatives == ("manual_search",)


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (page(status=500, body="{}"), "cannot be reached"),
        (page(body="<html>"), "nonsense"),
        (FetchResult(False, problem=Problem("blocked_address", "Private network")), "Private network"),
        (FetchResult(False), "cannot be reached"),
    ],
)
async def test_a_broken_catalog_is_provider_unavailable(answer, message):
    resolver = FilmResolver(catalog(("/meta/movie/tt9000002.json", answer)))
    resolution = await resolver.lookup(FilmQuery(None, known_id="tt9000002"))
    assert resolution.problem.code == "provider_unavailable" and message in resolution.problem.message
    known = await resolver.lookup(FilmQuery("movie", known_id="tt9000002"))  # id and kind: no need to ask
    assert known.problem is None and known.candidates[0].media.ref == {"imdb_id": "tt9000002"}


def imdb(link_path: str, body: str, *pages) -> FilmResolver:
    films = catalog(*pages)
    films.fetcher.pages[f"https://www.imdb.com{link_path}"] = page(body=body)
    return FilmResolver(films)


def ld(data: dict) -> str:
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


async def test_a_title_the_catalog_does_not_know_is_what_imdb_says_it_is():
    body = ld({"@type": "TVSeries", "name": "Alpine Light", "datePublished": "2026-11-01"})
    found = await imdb("/title/tt9900009/", body).resolve("https://www.imdb.com/title/tt9900009/", room=None)
    [candidate] = found.candidates
    assert candidate.media.type == "series" and candidate.media.ref == {"imdb_id": "tt9900009"}
    assert (candidate.media.title, candidate.media.subtitle) == ("Alpine Light", "2026")
    body = (
        '<meta property="og:title" content="Alpine Light (TV Movie 2025) ⭐ 7.9 | Documentary">'
        '<meta property="og:type" content="video.movie">'
    )
    found = await imdb("/title/tt9900010/", body).resolve("https://www.imdb.com/title/tt9900010/", room=None)
    assert found.candidates[0].media.title == "Alpine Light" and found.candidates[0].media.type == "movie"


async def test_an_imdb_episode_opens_as_an_episode_of_its_series():
    episode = {
        "@type": "TVEpisode",
        "name": "Low Tide",
        "episodeNumber": 2,
        "partOfSeason": {"seasonNumber": 1},
        "partOfSeries": {"name": "Harbour Lights", "datePublished": "2021"},
    }
    pages = (
        search("/catalog/series/top/search=Harbour%20Lights.json", [SERIES]),
        meta("/meta/series/tt9100001.json", SERIES),
    )
    url = "https://www.imdb.com/title/tt9100102/"
    found = await imdb("/title/tt9100102/", ld(episode), *pages).resolve(url, room=None)
    assert found.candidates[0].media.ref["video_id"] == "tt9100001:1:2"
    del episode["episodeNumber"]  # which one is not said: never the episode's id as if it were a series
    unknown = await imdb("/title/tt9100102/", ld(episode), *pages).resolve(url, room=None)
    assert unknown.problem.code == "no_match" and not unknown.candidates


async def test_an_imdb_page_that_cannot_be_read_leaves_the_catalogs_answer():
    found = await FilmResolver(catalog()).resolve("https://www.imdb.com/title/tt9900009/", room=None)
    assert found.problem.code == "no_match" and found.problem.alternatives == ("manual_search",)


def test_log_labels_name_the_service_only():
    label = FilmResolver(catalog()).label
    assert label("https://m.imdb.com/title/tt9000002/") == "IMDb title"
    assert label("stremio:///detail/movie/tt9000002") == "Stremio title"


async def test_catalog_answers_that_are_not_objects_mean_unknown():
    films = catalog(
        ("/meta/movie/tt9000002.json", page(body="[]")), search("/catalog/movie/top/search=x.json", "nope")
    )
    assert await films.meta("movie", "tt9000002") == {}
    assert await films.search("movie", "x") == []
    assert await Catalog(StubFetcher(), None).search("movie", "x") == []


async def test_known_ids_are_checked_in_both_kinds_and_episodes_must_exist():
    resolver = FilmResolver(
        catalog(meta("/meta/series/kitsu:4242.json", SPECIAL), meta("/meta/series/tt9100001.json", SERIES))
    )
    special = await resolver.lookup(FilmQuery(None, known_id="kitsu:4242"))
    [candidate] = special.candidates
    assert candidate.media.type == "series" and candidate.media.ref == {"stremio_id": "kitsu:4242"}
    assert candidate.media.subtitle == "2022 · Animation" and candidate.media.duration is None
    episode = await resolver.lookup(FilmQuery("series", known_id="tt9100001", video_id="tt9100001:1:2"))
    [candidate] = episode.candidates
    assert candidate.media.subtitle == "S1 E2 · Low Tide" and candidate.media.ref["episode"] == 2
    assert candidate.media.artwork_url is None  # never a plain-http poster
    assert (await resolver.lookup(FilmQuery(None, known_id="bad id!"))).problem.code == "invalid_url"
    bad_video = FilmQuery("series", known_id="tt9100001", video_id="bad video!")
    assert (await resolver.lookup(bad_video)).problem.code == "invalid_url"


async def test_with_lookups_disabled_explicit_ids_open_unchecked():
    resolver = FilmResolver(Catalog(StubFetcher(), None))
    episode = await resolver.resolve("stremio:///detail/series/tt9100001/tt9100001:2:3", room=None)
    assert episode.candidates[0].media.ref == {"series_id": "tt9100001", "video_id": "tt9100001:2:3"}
    special = await resolver.lookup(FilmQuery("series", known_id="kitsu:4242"))
    assert special.candidates[0].media.ref == {"stremio_id": "kitsu:4242"}
    assert (await resolver.lookup(FilmQuery("movie", title="Anything"))).problem.code == "no_match"


async def test_title_lookups_match_exactly_and_respect_the_year():
    other_year = {**SPECIAL, "id": "tt9100009", "releaseInfo": "1999"}
    undated = {"id": "tt9100010", "name": "Harbour  Lights!"}
    films = catalog(
        search(
            "/catalog/series/top/search=Harbour%20Lights.json",
            [SPECIAL, other_year, undated, {"name": "Harbour Lights"}],
        ),
        search(
            "/catalog/movie/top/search=Harbour%20Lights.json", [{"id": "tt1", "name": "Harbour Lights 2"}]
        ),
    )
    resolver = FilmResolver(films)
    found = await resolver.lookup(FilmQuery(None, title="Harbour Lights", year=2022))
    assert [c.media.ref for c in found.candidates] == [{"stremio_id": "kitsu:4242"}, {"imdb_id": "tt9100010"}]
    assert found.ambiguous
    assert (await resolver.lookup(FilmQuery("movie", title=""))).problem.code == "no_match"


async def test_episode_lookups_need_the_exact_season_and_episode():
    films = catalog(
        search("/catalog/series/top/search=Harbour%20Lights.json", [SERIES]),
        meta("/meta/series/tt9100001.json", SERIES),
    )
    resolver = FilmResolver(films)
    found = await resolver.lookup(FilmQuery("movie", title="Harbour Lights", season=1, episode=1))
    [candidate] = found.candidates
    assert candidate.media.ref["video_id"] == "tt9100001:1:1" and not found.ambiguous
    assert candidate.media.subtitle == "S1 E1 · Arrival"
    missing = await resolver.lookup(FilmQuery(None, title="Harbour Lights", season=2, episode=1))
    assert missing.problem.code == "no_match" and "Season 2 episode 1" in missing.problem.message
