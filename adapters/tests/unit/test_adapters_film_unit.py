"""Film and series links and the Cinemeta lookups, with an in-memory catalog."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from adapters_stubs import StubFetcher, page
from couchloom_protocol.ports import FetchResult, Problem

from couchloom_adapters.resolvers.episodes import WIKIDATA, OpenData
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
    assert candidate.media.title == "Harbour Lights · S1 E2 · Low Tide"
    assert candidate.media.ref["episode"] == 2 and candidate.media.subtitle is None
    assert candidate.media.artwork_url is None  # never a plain-http poster
    assert (await resolver.lookup(FilmQuery(None, known_id="bad id!"))).problem.code == "invalid_url"
    bad_video = FilmQuery("series", known_id="tt9100001", video_id="bad video!")
    assert (await resolver.lookup(bad_video)).problem.code == "invalid_url"


ID = "tt9100001"
DATED = {"released": "2021-02-04T00:00:00.000Z"}
SHOW = {**SERIES, **DATED, "imdb_id": ID}
UNDATED_SHOW = {**SERIES, "imdb_id": ID}
OTHER_FILM = {"id": ID, "imdb_id": ID, "name": "Coast by Rail", "releaseInfo": "1975"}
STUB = {"id": ID, "name": "Harbour Lights", "releaseInfo": "2021–"}  # no imdb_id: typed "movie" for anything
REAL_FILM = {**OTHER_FILM, **DATED}


def both_kinds(film, series) -> FilmResolver:
    answers = (("movie", film), ("series", series))
    return FilmResolver(catalog(*(meta(f"/meta/{k}/{ID}.json", m) for k, m in answers if m is not None)))


@pytest.mark.parametrize(
    ("film", "series", "kinds"),
    [
        (STUB, SHOW, ["series"]),  # Game of Thrones, Stranger Things, Friends, Severance
        (OTHER_FILM, SHOW, ["series"]),  # Breaking Bad → "Mirror", The Bear, The Witcher, Chernobyl
        (REAL_FILM, None, ["movie"]),  # Inception
        (OTHER_FILM, None, ["movie"]),  # Carmencita (1894): a real film without a date
        (None, SHOW, ["series"]),
        (REAL_FILM, UNDATED_SHOW, ["movie"]),  # the same mix-up the other way round
        (STUB, UNDATED_SHOW, ["series"]),  # an announced series
        ({**OTHER_FILM, "name": "Harbour Lights"}, UNDATED_SHOW, ["series"]),
        ({**OTHER_FILM, "name": "Harbour Lights"}, {**UNDATED_SHOW, "videos": []}, ["movie", "series"]),
        (OTHER_FILM, UNDATED_SHOW, ["series", "movie"]),
        (REAL_FILM, SHOW, ["series", "movie"]),
        ({**REAL_FILM, "imdb_id": "tt9000001"}, UNDATED_SHOW, ["series"]),  # says it is another title
        ({**REAL_FILM, "id": "tt9000001"}, SHOW, ["series"]),
    ],
)
async def test_what_an_imdb_id_is_comes_from_the_records_not_from_who_is_asked_first(film, series, kinds):
    found = await both_kinds(film, series).lookup(FilmQuery(None, known_id=ID))
    assert [c.media.type for c in found.candidates] == kinds and found.problem is None
    assert found.ambiguous is (len(kinds) > 1)  # two: a person chooses
    names = {"movie": (film or {}).get("name"), "series": "Harbour Lights"}
    assert [c.media.title for c in found.candidates] == [names[k] for k in kinds]
    assert all(c.media.ref == {"imdb_id": ID} and not c.notes for c in found.candidates)


async def test_an_id_neither_kind_knows_is_no_match():
    for film in (None, {**REAL_FILM, "id": "tt9000001"}):
        found = await both_kinds(film, None).lookup(FilmQuery(None, known_id=ID))
        assert found.problem.code == "no_match" and not found.candidates


EPISODE = "tt9100102"
EPISODE_URL = f"https://www.imdb.com/title/{EPISODE}/"
# What the live catalog answers for an episode's id: a film of the episode's name, and no series.
EPISODE_STUB = {
    "id": EPISODE,
    "type": "movie",
    "name": "Low Tide",
    "releaseInfo": "2021",
    "runtime": "58 min",
    "slug": "movie/low-tide-9100102",
    "behaviorHints": {"hasScheduledVideos": False},
}


def row(**values) -> dict:
    """One result as the live query service writes it."""
    row = {"episode": "false", "film": "false", **{k: v for k, v in values.items() if v is not None}}
    return {k: {"type": "literal", "value": v} for k, v in row.items()}


def an_episode(series="tt9100001", season="1", number="2") -> dict:
    return row(series=series, season=season, number=number, episode="true")


def episodes(*rows, stub=EPISODE_STUB, series=SHOW, answer=None) -> FilmResolver:
    films = catalog(meta(f"/meta/movie/{EPISODE}.json", stub))
    if series:
        films.fetcher.pages[f"{CINEMETA}/meta/series/{ID}.json"] = page(body=json.dumps({"meta": series}))
    data = OpenData(films.fetcher)
    films.fetcher.pages[data.address(EPISODE)] = answer or page(
        body=json.dumps({"results": {"bindings": list(rows)}})
    )
    return FilmResolver(films, data)


async def test_an_episodes_id_opens_that_episode_of_its_series():
    resolver = episodes(an_episode(), an_episode())
    found = await resolver.resolve(EPISODE_URL, room=None)
    [candidate] = found.candidates
    assert candidate.media.type == "episode" and found.problem is None and not found.ambiguous
    assert candidate.media.ref == {
        "series_id": ID,
        "video_id": f"{ID}:1:2",
        "season": 1,
        "episode": 2,
    }
    assert candidate.media.title == "Harbour Lights · S1 E2 · Low Tide" and not candidate.notes


@pytest.mark.parametrize(
    ("season", "number", "name", "video", "sure"),
    [
        ("2", "7", "Low Tide", "1:2", True),  # numbered another way than the catalog: the name tells
        (None, None, "Low Tide", "1:2", True),
        ("1", "x", "LOW TIDE!", "1:2", True),
        ("1", "1", "First Light", "1:1", False),  # called something else there: a person looks at it
        ("1", "1", "潮", "1:1", False),  # nothing to compare
    ],
)
async def test_the_number_and_the_name_of_an_episode_check_each_other(season, number, name, video, sure):
    resolver = episodes(an_episode(season=season, number=number), stub={**EPISODE_STUB, "name": name})
    [candidate] = (await resolver.resolve(EPISODE_URL, room=None)).candidates
    assert candidate.media.ref["video_id"] == f"{ID}:{video}"
    assert ("confirm" in candidate.notes) is not sure


async def test_an_episode_that_cannot_be_told_from_the_others_opens_its_series_and_says_so():
    for rows in (
        [an_episode(season=None, number=None)],
        [an_episode(season="9", number="9")],
        [an_episode(number="1"), an_episode(number="3")],  # two answers are none
    ):
        resolver = episodes(*rows, stub={**EPISODE_STUB, "name": "First Light"})
        [candidate] = (await resolver.resolve(EPISODE_URL, room=None)).candidates
        assert candidate.media.type == "series" and candidate.media.ref == {"imdb_id": ID}
        assert candidate.media.title == "Harbour Lights"
        assert candidate.media.subtitle == "The series page, not the episode “First Light”"
        assert candidate.notes[0] == "confirm" and "First Light" in candidate.notes[1]


async def test_a_nameless_stub_is_worded_without_a_name():
    nameless = {k: v for k, v in EPISODE_STUB.items() if k != "name"}
    resolver = episodes(an_episode(season=None, number=None), stub=nameless)
    [candidate] = (await resolver.resolve(EPISODE_URL, room=None)).candidates
    assert candidate.media.subtitle == "The series page, not the episode"
    assert "None" not in candidate.notes[1]
    found = await episodes(stub=nameless).resolve(EPISODE_URL, room=None)
    assert found.problem.message.startswith("This may be a single episode")


@pytest.mark.parametrize(
    ("rows", "series", "says"),
    [
        ([], SHOW, "may be a single episode"),  # not in the open data
        ([row()], SHOW, "may be a single episode"),  # there, as neither
        ([an_episode(series=None)], SHOW, "is a single episode"),
        ([an_episode(series="nonsense")], SHOW, "is a single episode"),
        ([an_episode(), an_episode(series="tt9100002")], SHOW, "is a single episode"),  # of two series
        ([an_episode()], None, "is a single episode"),  # the catalog does not have the series
        ([an_episode()], {**SHOW, "id": "tt9100009"}, "is a single episode"),  # answers about another
    ],
)
async def test_an_episode_without_a_known_series_is_never_opened_as_a_film(rows, series, says):
    found = await episodes(*rows, series=series).resolve(EPISODE_URL, room=None)
    assert not found.candidates and found.problem.code == "no_match"
    assert "Low Tide" in found.problem.message and says in found.problem.message
    assert found.problem.alternatives == ("manual_search",)


@pytest.mark.parametrize(
    "answer",
    [
        page(status=429, body=""),
        page(body="<html>"),
        page(body="[]"),
        page(body='{"results": {"bindings": "none"}}'),
        page(body='{"results": {"bindings": ["junk", {"film": "true"}]}}'),
        FetchResult(False, problem=Problem("timeout", "Too long")),
    ],
)
async def test_open_data_that_cannot_be_read_is_the_same_as_none(answer):
    found = await episodes(answer=answer).resolve(EPISODE_URL, room=None)
    assert not found.candidates and "may be a single episode" in found.problem.message


async def test_open_data_that_is_slow_does_not_hold_up_the_answer():
    resolver = episodes(an_episode())

    async def never(*_args, **_kwargs):
        await asyncio.Event().wait()

    resolver.open_data = OpenData(SimpleNamespace(fetch=never), timeout=0.01)
    assert (await resolver.resolve(EPISODE_URL, room=None)).problem.code == "no_match"


async def test_the_catalog_failing_after_the_series_is_known_is_said_as_such():
    resolver = episodes(an_episode())
    resolver.catalog.fetcher.pages[f"{CINEMETA}/meta/series/{ID}.json"] = page(status=500, body="{}")
    found = await resolver.resolve(EPISODE_URL, room=None)
    assert not found.candidates and found.problem.code == "provider_unavailable"


async def test_open_data_is_asked_only_about_an_id_the_catalog_leaves_open():
    films = both_kinds(REAL_FILM, None)
    films.open_data = OpenData(films.catalog.fetcher)
    await films.resolve(f"https://www.imdb.com/title/{ID}/", room=None)
    assert not [url for url, *_ in films.catalog.fetcher.fetched if url.startswith(WIKIDATA)]
    with pytest.raises(ValueError):
        films.open_data.address('tt9100102" } #')  # an id and nothing else goes into the query


async def test_a_film_the_catalog_has_only_a_stub_of_opens_when_something_else_says_it_is_one():
    [candidate] = (await episodes(row(film="true")).resolve(EPISODE_URL, room=None)).candidates
    assert candidate.media.type == "movie" and candidate.media.ref == {"imdb_id": EPISODE}
    assert not candidate.notes
    url = f"https://www.imdb.com/title/{ID}/"
    resolver = both_kinds(STUB, None)  # no open data at all
    assert (await resolver.resolve(url, room=None)).problem.code == "no_match"
    body = ld({"@type": "Movie", "name": "Harbour Lights", "datePublished": "2021"})
    resolver.catalog.fetcher.pages[url] = page(body=body)
    [candidate] = (await resolver.resolve(url, room=None)).candidates
    assert candidate.media.type == "movie" and not candidate.notes


async def test_imdbs_own_page_saying_episode_rules_out_the_film():
    url = f"https://www.imdb.com/title/{ID}/"
    resolver = both_kinds(REAL_FILM, SHOW)  # two records for the id: a choice, were it not an episode
    resolver.catalog.fetcher.pages[url] = page(body='<meta property="og:type" content="video.episode">')
    found = await resolver.resolve(url, room=None)
    assert not found.candidates and "single episode" in found.problem.message


async def test_the_series_page_offered_stands_when_imdb_only_says_it_is_an_episode():
    resolver = episodes(an_episode(season="9", number="9"), stub={**EPISODE_STUB, "name": "First Light"})
    pages = resolver.catalog.fetcher.pages
    pages[EPISODE_URL] = page(body='<meta property="og:type" content="video.episode">')
    assert (await resolver.resolve(EPISODE_URL, room=None)).candidates[0].media.type == "series"
    episode = {
        "@type": "TVEpisode",
        "name": "First Light",
        "episodeNumber": 9,
        "partOfSeason": {"seasonNumber": 9},
    }
    pages[EPISODE_URL] = page(body=ld({**episode, "partOfSeries": {"name": "Harbour Lights"}}))
    assert (await resolver.resolve(EPISODE_URL, room=None)).candidates[0].media.type == "series"


async def test_two_records_are_settled_by_imdbs_own_page_when_it_can_be_read():
    url = f"https://www.imdb.com/title/{ID}/"
    resolver = both_kinds({**REAL_FILM, "poster": "https://images.example/coast.jpg"}, SHOW)
    assert (await resolver.resolve(url, room=None)).ambiguous
    resolver.catalog.fetcher.pages[url] = page(body=ld({"@type": "Movie", "name": "Coast by Rail"}))
    found = await resolver.resolve(url, room=None)
    [candidate] = found.candidates
    assert candidate.media.type == "movie" and candidate.media.artwork_url and not found.ambiguous


@pytest.mark.parametrize(
    ("film", "series", "kind"),
    [
        (REAL_FILM, None, "movie"),
        (None, SHOW, "series"),
        (OTHER_FILM, None, None),
        (None, UNDATED_SHOW, None),
    ],
)
async def test_half_an_answer_counts_only_when_it_is_a_dated_record(film, series, kind):
    resolver = both_kinds(film, series)
    down = "series" if film else "movie"
    resolver.catalog.fetcher.pages[f"{CINEMETA}/meta/{down}/{ID}.json"] = page(status=500, body="{}")
    found = await resolver.lookup(FilmQuery(None, known_id=ID))
    if kind is None:
        assert found.problem.code == "provider_unavailable" and not found.candidates
    else:
        assert [c.media.type for c in found.candidates] == [kind]


async def test_an_episode_number_asks_for_the_series_only():
    found = await both_kinds(REAL_FILM, SHOW).lookup(FilmQuery(None, known_id=ID, season=1, episode=1))
    assert found.candidates[0].media.ref["video_id"] == "tt9100001:1:1"


async def test_with_lookups_disabled_an_id_of_unknown_kind_is_a_choice():
    found = await FilmResolver(Catalog(StubFetcher(), None)).lookup(FilmQuery(None, known_id=ID))
    assert [(c.media.type, c.media.subtitle) for c in found.candidates] == [
        ("movie", "As a film"),
        ("series", "As a series"),
    ]
    assert found.ambiguous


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
    assert candidate.media.title == "Harbour Lights · S1 E1 · Arrival"
    missing = await resolver.lookup(FilmQuery(None, title="Harbour Lights", season=2, episode=1))
    assert missing.problem.code == "no_match" and "Season 2 episode 1" in missing.problem.message
