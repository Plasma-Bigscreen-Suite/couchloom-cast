"""Films, series and episodes → exact Stremio TV ids.

Known ids first, no lookup needed beyond confirming the title exists:
``imdb.com/title/tt…`` (also ``m.`` and with a language, ``/de/title/…``),
``stremio:///detail/<movie|series>/<id>[/<video id>]``,
``web.stremio.com/#/detail/…`` and ``app.strem.io/#/detail/…``.

Title lookups (TMDB, Trakt and Letterboxd pages carry the title, often the year, in the
address; ``stremio:///search?search=`` and web search links carry a query): the authorized
catalog is **Cinemeta**, Stremio's own official metadata add-on
(``https://v3-cinemeta.strem.io``), which Stremio TV itself installs by default. It needs no
account or key; only the title (or id) is sent, through the receiver's ``SafeFetcher``. The base
URL is configurable, and ``None`` disables lookups (known ids are then opened without a check).

Before a title search, the public page of a TMDB, Trakt or Letterboxd link is read (through the
``SafeFetcher``): when it states exactly one IMDb title id (JSON-LD ``sameAs`` or a link to the
IMDb title page) that id is used, and its JSON-LD/OpenGraph year fills in a year the address
lacks. A page that cannot be read changes nothing.

A known id never fails for want of the catalog: when its kind is known (from the link, or from the
IMDb page itself) Stremio TV is asked to open it without a check.

An IMDb link does not say whether its id is a film or a series, and Cinemeta often answers both
questions: for a series the film answer is the same series called a film, or even another film. So
both are asked at once and the records decide, never the order (``_which``).

A single episode's id gives only a stub: the episode's name, typed "movie". Such an id is never
opened as a film on that word alone. Open data (``episodes.OpenData``) says whether it is a film, or
an episode of which series; the series' own list in the catalog then has the episode, and the number
and the name check each other (``_in_series``). Without a series there is no candidate, but a problem
that says so.

Outcomes: one exact match (same normalised title, year within one when a year is known, same
kind) → one candidate; several → ``ambiguous`` (T08), never a guess; a match found by title
alone, with no year to check, carries the ``confirm`` marker so a person confirms it; none →
``no_match`` offering ``manual_search``. Episodes are exact: the series' own video list must
contain that season and episode, and the candidate carries ``series_id`` and ``video_id``.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from couchloom_protocol.ports import Candidate, Media, Problem, Resolution, SafeFetcher

from .episodes import Facts, OpenData
from .fetching import fetch_head
from .page import PageMeta, ld_types, one_imdb_id, parse_page

IMDB = re.compile(r"tt\d{5,10}")
STREMIO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,255}")
CINEMETA = "https://v3-cinemeta.strem.io"
MANUAL = ("manual_search",)
IMDB_HOSTS = ("imdb.com", "www.imdb.com", "m.imdb.com")
_LANGUAGE = re.compile(r"[a-z]{2}(-[A-Za-z]{2})?")
_SERVICES = {
    "imdb.com": "IMDb",
    "themoviedb.org": "TMDB",
    "trakt.tv": "Trakt",
    "letterboxd.com": "Letterboxd",
}
CONFIRM = "confirm"  # Candidate.notes marker: a person must confirm this match (CHANGES 2026-12-23)
BY_TITLE = "Matched by title only; check it is the right one"
NOT_KNOWN = "Stremio's catalog does not know this title"
OTHER_NAME = "The series lists this episode under another name; check it is the right one"


@dataclass(frozen=True)
class FilmQuery:
    kind: str | None  # movie | series | None (either)
    known_id: str | None = None
    video_id: str | None = None
    title: str | None = None
    year: int | None = None
    season: int | None = None
    episode: int | None = None


def _slug_title(slug: str) -> tuple[str, int | None]:
    slug = unquote(slug)
    slug = re.sub(r"^\d+-", "", slug)  # TMDB "12345-the-crossing"
    year = None
    found = re.search(r"-((?:19|20)\d{2})$", slug)
    if found:
        year, slug = int(found[1]), slug[: found.start()]
    return re.sub(r"[-_]+", " ", slug).strip(), year


def parse(url: str) -> FilmQuery | None:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    seg = [s for s in parts.path.split("/") if s]
    if parts.scheme == "stremio" or host in ("web.stremio.com", "app.strem.io", "web.strem.io"):
        route = (
            (parts.path + (f"?{parts.query}" if parts.query else ""))
            if parts.scheme == "stremio"
            else parts.fragment
        )
        route_parts = urlsplit(route)
        rseg = [unquote(s) for s in route_parts.path.split("/") if s]
        if rseg[:1] == ["detail"] and len(rseg) >= 3 and rseg[1] in ("movie", "series"):
            video = rseg[3] if len(rseg) > 3 else None
            return FilmQuery(rseg[1], known_id=rseg[2], video_id=video)
        if rseg[:1] == ["search"]:
            text = (parse_qs(route_parts.query).get("search") or [""])[0]
            if text:
                return FilmQuery(None, title=text[:200])
        raise ValueError("This Stremio link does not name a title")
    if parts.scheme not in ("http", "https"):
        return None
    if host in IMDB_HOSTS:
        if len(seg) >= 2 and _LANGUAGE.fullmatch(seg[0]):
            seg = seg[1:]
        if len(seg) >= 2 and seg[0] == "title" and IMDB.fullmatch(seg[1]):
            return FilmQuery(None, known_id=seg[1])
        if seg[:1] == ["name"]:
            raise ValueError("This IMDb link is a person, not a film or series")
        raise ValueError("This IMDb link does not name a title")
    if host in ("themoviedb.org", "www.themoviedb.org"):
        if len(seg) >= 2 and seg[0] in ("movie", "tv"):
            title, year = _slug_title(seg[1])
            season = episode = None
            if len(seg) >= 6 and seg[2] == "season" and seg[4] == "episode":
                season, episode = int(seg[3]), int(seg[5])
            if title and not title.isdigit():
                return FilmQuery(
                    "movie" if seg[0] == "movie" else "series",
                    title=title,
                    year=year,
                    season=season,
                    episode=episode,
                )
        raise ValueError("This TMDB link has no title in it; search for it in Stremio instead")
    if host in ("trakt.tv", "www.trakt.tv", "app.trakt.tv"):
        if len(seg) >= 2 and seg[0] in ("movies", "shows"):
            title, year = _slug_title(seg[1])
            season = episode = None
            if len(seg) >= 6 and seg[2] == "seasons" and seg[4] == "episodes":
                season, episode = int(seg[3]), int(seg[5])
            return FilmQuery(
                "movie" if seg[0] == "movies" else "series",
                title=title,
                year=year,
                season=season,
                episode=episode,
            )
        raise ValueError("This Trakt link does not name a title")
    if host in ("letterboxd.com", "www.letterboxd.com"):
        if len(seg) >= 2 and seg[0] == "film":
            title, year = _slug_title(seg[1])
            return FilmQuery("movie", title=title, year=year)
        raise ValueError("This Letterboxd link does not name a film")
    return None


def _year(meta: dict) -> int | None:
    found = re.match(r"(\d{4})", str(meta.get("releaseInfo") or meta.get("year") or ""))
    return int(found[1]) if found else None


def _runtime(meta: dict) -> float | None:
    found = re.match(r"(\d+)\s*min", str(meta.get("runtime") or ""))
    return float(int(found[1]) * 60) if found else None


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


def _about(meta: dict, item_id: str) -> bool:
    """The record is about the id that was asked for, by everything it says of its own id."""
    own = meta.get("imdb_id")
    return meta.get("id") == item_id and not (IMDB.fullmatch(item_id) and own and own != item_id)


def _stub(meta: dict) -> bool:
    """Name and year only: such an answer is typed "movie" for films, series and episodes alike."""
    return bool(IMDB.fullmatch(meta["id"])) and not meta.get("imdb_id")


def _episodes(meta: dict) -> bool:
    return any(isinstance(v, dict) and v.get("season") is not None for v in meta.get("videos") or [])


def _videos(meta: dict) -> list[dict]:
    return [v for v in meta.get("videos") or [] if isinstance(v, dict) and isinstance(v.get("id"), str)]


def _numbered(meta: dict, season: int | None, episode: int | None) -> dict | None:
    return next(
        (
            v
            for v in _videos(meta)
            if v.get("season") == season and (v.get("episode") or v.get("number")) == episode
        ),
        None,
    )


def _unplaced(name: str | None, episode: bool) -> Resolution:
    """An id that is, or may be, a single episode, and nothing says of which series."""
    what = f"“{name}”" if name else "This"
    if episode:
        text = f"{what} is a single episode, and its series was not found"
    else:
        text = f"{what} may be a single episode: Stremio's catalog does not say, or of which series"
    return Resolution(problem=Problem("no_match", f"{text}. Share the series, or search for it", MANUAL))


def _which(film: dict, series: dict) -> list[tuple[str, dict]]:
    """Which of the two records for one id is the title; both when they do not settle it.

    1. The one with a release date, when only one has it. Cinemeta's own entries carry ``released``;
       the substitutes it makes up for the other kind do not. (Those take the title's TMDB number for
       one of the other kind, so "Breaking Bad" as a film is "Mirror", 1975, and a film could come back
       as a series with episodes: episodes alone prove nothing.)
    2. The series, when the film is only a stub, or has the same name and the series lists episodes.
    3. Else both, for a person to choose.
    """
    both = [("series", series), ("movie", film)]
    dated = [(kind, meta) for kind, meta in both if meta.get("released")]
    if len(dated) == 1:
        return dated
    same = _norm(film.get("name")) == _norm(series.get("name"))
    if _stub(film) or (same and _episodes(series)):
        return both[:1]
    return both if _episodes(series) else both[::-1]


class Catalog:
    """Cinemeta through the SafeFetcher."""

    def __init__(self, fetcher: SafeFetcher, base: str | None = CINEMETA):
        self.fetcher = fetcher
        self.base = base.rstrip("/") if base else None

    async def _get(self, path: str) -> dict | None:
        if self.base is None:
            return None
        result = await self.fetcher.fetch(self.base + path, max_bytes=4 * 1024 * 1024)
        if not result.ok:
            raise LookupError(result.problem.message if result.problem else "The catalog cannot be reached")
        if result.status == 404:
            return {}
        if result.status != 200:
            raise LookupError("The catalog cannot be reached")
        try:
            data = json.loads(result.body)
        except ValueError as exc:
            raise LookupError("The catalog answered nonsense") from exc
        return data if isinstance(data, dict) else {}

    async def meta(self, kind: str, item_id: str) -> dict | None:
        data = await self._get(f"/meta/{kind}/{quote(item_id, safe=':')}.json")
        if data is None:
            return None
        meta = data.get("meta")
        return meta if isinstance(meta, dict) and meta.get("id") else {}

    async def search(self, kind: str, title: str) -> list[dict]:
        data = await self._get(f"/catalog/{kind}/top/search={quote(title, safe='')}.json")
        metas = (data or {}).get("metas") or []
        return [m for m in metas if isinstance(m, dict) and isinstance(m.get("id"), str)]


def _media(kind: str, meta: dict) -> Media:
    item_id = meta["id"]
    ref = {"imdb_id": item_id} if IMDB.fullmatch(item_id) else {"stremio_id": item_id}
    genre = (meta.get("genres") or meta.get("genre") or [None])[0]
    subtitle = " · ".join(str(x) for x in (_year(meta), genre) if x) or None
    return Media(
        kind,
        ref,
        title=meta.get("name"),
        subtitle=subtitle,
        source="Stremio TV",
        artwork_url=meta.get("poster") if str(meta.get("poster", "")).startswith("https://") else None,
        duration=_runtime(meta) if kind == "movie" else None,
    )


def _episode(meta: dict, video: dict) -> Media:
    """The title names the series and the episode: many screens show a title and nothing else."""
    label = f"S{video.get('season')} E{video.get('episode') or video.get('number')}"
    name = video.get("name") or video.get("title")
    year = re.match(r"\d{4}", str(video.get("released") or video.get("firstAired") or ""))
    ref = {
        "series_id": meta["id"],
        "video_id": video["id"],
        "season": video.get("season"),
        "episode": video.get("episode") or video.get("number"),
    }
    return Media(
        "episode",
        ref,
        title=" · ".join(str(x) for x in (meta.get("name"), label, name) if x)[:300],
        subtitle=year[0] if year else None,
        source="Stremio TV",
        artwork_url=meta.get("poster") if str(meta.get("poster", "")).startswith("https://") else None,
    )


class FilmResolver:
    id = "film"
    priority = 40

    def __init__(self, catalog: Catalog, open_data: OpenData | None = None):
        self.catalog = catalog
        self.open_data = open_data

    def claims(self, url: str) -> bool:
        try:
            return parse(url) is not None
        except ValueError:
            return True

    def label(self, url: str) -> str:
        host = (urlsplit(url).hostname or "").lower()
        service = next((n for h, n in _SERVICES.items() if host == h or host.endswith(f".{h}")), "Stremio")
        return f"{service} title"

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        try:
            query = parse(url)
        except ValueError as exc:
            return Resolution(problem=Problem("invalid_url", str(exc), MANUAL))
        if query is None:
            return Resolution(problem=Problem("invalid_url", "This is not a film or series link"))
        if query.title and query.season is None and urlsplit(url).scheme in ("http", "https"):
            query = await self._from_page(url, query)
        found = await self.lookup(query)
        unsure = found.problem is not None or found.ambiguous or CONFIRM in found.candidates[0].notes
        if unsure and (urlsplit(url).hostname or "").lower() in IMDB_HOSTS:
            return await self._imdb_page(url, query, found)
        return found

    async def _imdb_page(self, url: str, query: FilmQuery, found: Resolution) -> Resolution:
        """The catalog is away, does not know this id (a new title, an episode) or does not settle what
        it is: what IMDb's own page says, when it can be read. Else the catalog's answer stands."""
        meta = await read_page(self.catalog.fetcher, url)
        facts = page_title(meta, _imdb_name) if meta is not None else PageTitle()
        if facts.season is not None:  # an episode's id opens nothing; its series and numbers do
            query = FilmQuery("series", None, None, facts.title, facts.year, facts.season, facts.episode)
            episode = await self.lookup(query)
            return episode if episode.candidates or not found.candidates else found
        if meta is not None and (
            meta.og_type == "video.episode" or any("TVEpisode" in ld_types(o) for o in meta.linked_data)
        ):
            itself = any(c.media.ref.get("imdb_id") == query.known_id for c in found.candidates)
            return _unplaced(None, True) if itself else found  # an episode's own id opens nothing
        if facts.kind is None:
            return found
        for candidate in found.candidates:
            if candidate.media.type == facts.kind:
                return Resolution(candidates=(replace(candidate, notes=()),))
        media = Media(
            facts.kind,
            {"imdb_id": query.known_id},
            title=facts.title,
            subtitle=str(facts.year) if facts.year else None,
            source="Stremio TV",
        )
        return Resolution(candidates=(Candidate(media, player_ids=("stremio",)),))

    async def _from_page(self, url: str, query: FilmQuery) -> FilmQuery:
        """The IMDb id (exactly one) and the year the page itself states, when it can be read."""
        meta = await read_page(self.catalog.fetcher, url)
        if meta is None:
            return query
        facts = page_title(meta)
        if facts.known_id:
            return FilmQuery(query.kind, known_id=facts.known_id)
        if query.year is None and facts.year is not None and _norm(facts.title) == _norm(query.title):
            return FilmQuery(query.kind, title=facts.title, year=facts.year)
        return query

    async def lookup(self, query: FilmQuery) -> Resolution:
        try:
            if query.known_id:
                return await self._known(query)
            return await self._by_title(query)
        except LookupError as exc:
            if query.known_id and query.kind and query.season is None:
                return self._trusted(query, query.kind)
            return Resolution(problem=Problem("provider_unavailable", str(exc), MANUAL))

    @staticmethod
    def _trusted(q: FilmQuery, kind: str) -> Resolution:
        """The link's own id and kind, not checked with the catalog."""
        if q.video_id:
            ref = {"series_id": q.known_id, "video_id": q.video_id}
            media = Media("episode", ref, source="Stremio TV")
        else:
            key = "imdb_id" if IMDB.fullmatch(q.known_id or "") else "stremio_id"
            media = Media(kind, {key: q.known_id}, source="Stremio TV")
        return Resolution(candidates=(Candidate(media, player_ids=("stremio",)),))

    async def _known(self, q: FilmQuery) -> Resolution:
        if not STREMIO_ID.fullmatch(q.known_id or "") or (
            q.video_id and not STREMIO_ID.fullmatch(q.video_id)
        ):
            return Resolution(problem=Problem("invalid_url", "This id is not valid", MANUAL))
        kind = q.kind or ("series" if q.video_id or q.season is not None else None)
        if kind is None:
            return await self._either(q)
        meta = await self.catalog.meta(kind, q.known_id)
        if meta is None:  # lookups disabled: trust the explicit id
            return self._trusted(q, kind)
        if meta:
            if q.video_id or q.season is not None:
                if q.video_id:
                    video = next((v for v in _videos(meta) if v["id"] == q.video_id), None)
                else:
                    video = _numbered(meta, q.season, q.episode)
                if video is None:
                    return Resolution(
                        problem=Problem("no_match", "That episode is not in this series", MANUAL)
                    )
                return Resolution(candidates=(Candidate(_episode(meta, video), player_ids=("stremio",)),))
            return Resolution(candidates=(Candidate(_media(kind, meta), player_ids=("stremio",)),))
        return Resolution(problem=Problem("no_match", NOT_KNOWN, MANUAL))

    async def _either(self, q: FilmQuery) -> Resolution:
        """An id whose link does not say film or series: ask for both, then decide by the records."""

        async def ask(kind: str) -> dict | LookupError | None:
            try:
                meta = await self.catalog.meta(kind, q.known_id)
            except LookupError as exc:
                return exc
            return {} if meta and not _about(meta, q.known_id) else meta

        film, series = await asyncio.gather(ask("movie"), ask("series"))
        if film is None or series is None:  # lookups disabled: nothing tells which
            choices = []
            for kind, words in (("movie", "As a film"), ("series", "As a series")):
                [choice] = self._trusted(q, kind).candidates
                choices.append(replace(choice, media=replace(choice.media, subtitle=words)))
            return Resolution(candidates=tuple(choices), ambiguous=True)
        for failed, kind, other in ((film, "series", series), (series, "movie", film)):
            if isinstance(failed, LookupError):
                if isinstance(other, LookupError) or not other.get("released"):
                    raise failed  # half an answer may be the wrong half
                return Resolution(candidates=(Candidate(_media(kind, other), player_ids=("stremio",)),))
        if film and series:
            found = _which(film, series)
        else:
            found = [(kind, meta) for kind, meta in (("movie", film), ("series", series)) if meta]
        if not found:
            return Resolution(problem=Problem("no_match", NOT_KNOWN, MANUAL))
        if not series and _stub(film):
            return await self._from_stub(film)
        candidates = [Candidate(_media(k, m), player_ids=("stremio",)) for k, m in found]
        return Resolution(candidates=tuple(candidates), ambiguous=len(candidates) > 1)

    async def _from_stub(self, stub: dict) -> Resolution:
        """The catalog has a name for this id and no more, as it has for every episode."""
        facts = await self.open_data.about(stub["id"]) if self.open_data else Facts()
        if facts.kind == "movie":
            return Resolution(candidates=(Candidate(_media("movie", stub), player_ids=("stremio",)),))
        if facts.series_id:
            series = await self.catalog.meta("series", facts.series_id)
            if series and _about(series, facts.series_id):
                candidate = self._in_series(series, facts, stub.get("name"))
                return Resolution(candidates=(candidate,))
        return _unplaced(stub.get("name"), facts.kind == "episode")

    @staticmethod
    def _in_series(series: dict, facts: Facts, name: str | None) -> Candidate:
        """The episode in the series' own list. Two sources can number a series differently, so the
        name decides when it is there once; a number without the name is for a person to check; and
        without either it is the series, said plainly."""
        numbered = _numbered(series, facts.season, facts.number) if facts.season is not None else None
        wanted = _norm(name)
        named = [v for v in _videos(series) if wanted and _norm(v.get("name") or v.get("title")) == wanted]
        if numbered is not None and numbered in named:
            return Candidate(_episode(series, numbered), player_ids=("stremio",))
        if len(named) == 1:
            return Candidate(_episode(series, named[0]), player_ids=("stremio",))
        if numbered is not None:
            media = _episode(series, numbered)
            return Candidate(media, player_ids=("stremio",), notes=(CONFIRM, OTHER_NAME))
        which = f"the episode “{name}”"[:200] if name else "the episode"
        media = replace(_media("series", series), subtitle=f"The series page, not {which}")
        note = f"The link is for {which}, which was not found in the series: this opens the series"
        return Candidate(media, player_ids=("stremio",), notes=(CONFIRM, note))

    async def _by_title(self, q: FilmQuery) -> Resolution:
        if not q.title:
            return Resolution(problem=Problem("no_match", "There is no title to look up", MANUAL))
        kinds = [q.kind] if q.kind else ["movie", "series"]
        if q.season is not None:
            kinds = ["series"]
        found: list[tuple[str, dict]] = []
        for kind in kinds:
            for meta in await self.catalog.search(kind, q.title):
                if _norm(meta.get("name")) != _norm(q.title):
                    continue
                year = _year(meta)
                if q.year is not None and year is not None and abs(year - q.year) > 1:
                    continue
                found.append((kind, meta))
        if not found:
            return Resolution(
                problem=Problem("no_match", f"No film or series called {q.title} was found", MANUAL)
            )
        if q.season is None:
            notes = () if q.year is not None else (CONFIRM, BY_TITLE)
            candidates = [
                Candidate(_media(kind, meta), player_ids=("stremio",), notes=notes) for kind, meta in found
            ]
            return Resolution(candidates=tuple(candidates), ambiguous=len(candidates) > 1)
        candidates = []
        for _kind, summary in found:
            meta = await self.catalog.meta("series", summary["id"]) or {}
            video = _numbered(meta, q.season, q.episode)
            if video is not None:
                candidates.append(Candidate(_episode(meta, video), player_ids=("stremio",)))
        if not candidates:
            return Resolution(
                problem=Problem("no_match", f"Season {q.season} episode {q.episode} was not found", MANUAL)
            )
        return Resolution(candidates=tuple(candidates), ambiguous=len(candidates) > 1)


def _imdb_name(text: str) -> str:
    """IMDb's OpenGraph title reads "Alpine Light (2025) ⭐ 7.9 | Documentary"."""
    return re.split(r" \(\D*\d{4}| ⭐| \| | - IMDb", text)[0].strip()


async def read_page(fetcher: SafeFetcher, url: str) -> PageMeta | None:
    """The page's public metadata, or None when it cannot be read (blocked, an error, not HTML)."""
    result = await fetch_head(fetcher, url, max_bytes=1_048_576)
    if not result.ok or result.status != 200:
        return None
    if "html" not in (result.content_type or "text/html"):
        return None
    return parse_page(result.body, result.final_url or url)


_KINDS = {"Movie": "movie", "TVSeries": "series", "TVSeason": "series", "TVEpisode": "episode"}
_OG_KINDS = {"video.movie": "movie", "video.tv_show": "series", "video.episode": "episode"}


def _ld_year(obj: dict) -> int | None:
    event = obj.get("releasedEvent")
    if isinstance(event, list) and event and isinstance(event[0], dict):
        obj = {**obj, "startDate": obj.get("startDate") or event[0].get("startDate")}
    for key in ("datePublished", "dateCreated", "startDate", "releaseDate", "copyrightYear"):
        found = re.match(r"(\d{4})", str(obj.get(key) or ""))
        if found:
            return int(found[1])
    return None


def _ld_number(value: Any) -> int | None:
    if isinstance(value, dict):
        value = value.get("seasonNumber")
    try:
        return int(str(value))
    except ValueError:
        return None


@dataclass(frozen=True)
class PageTitle:
    """What a title page states about itself: never a guess from elsewhere."""

    kind: str | None = None  # movie | series | None
    title: str | None = None
    year: int | None = None
    known_id: str | None = None
    season: int | None = None
    episode: int | None = None


def page_title(meta: PageMeta, clean=lambda text: text) -> PageTitle:
    """JSON-LD ``Movie``/``TVSeries``/``TVSeason``/``TVEpisode`` first, then OpenGraph. An episode
    maps to its series, with the season and episode numbers when the page states both."""
    known = one_imdb_id(meta)
    for obj in meta.linked_data:
        kinds = [_KINDS[t] for t in ld_types(obj) if t in _KINDS]
        if not kinds or not isinstance(obj.get("name"), str):
            continue
        if kinds[0] == "episode":
            series = obj.get("partOfSeries") if isinstance(obj.get("partOfSeries"), dict) else {}
            name = series.get("name")
            if not isinstance(name, str):
                continue
            season = _ld_number(obj.get("partOfSeason"))
            episode = _ld_number(obj.get("episodeNumber"))
            both = season is not None and episode is not None
            return PageTitle(
                "series",
                clean(name),
                _ld_year(series),
                None,  # an episode page's own IMDb id is the episode's, not the series'
                season if both else None,
                episode if both else None,
            )
        if kinds[0] == "series" and "TVSeason" in ld_types(obj):
            series = obj.get("partOfSeries") if isinstance(obj.get("partOfSeries"), dict) else obj
            return PageTitle("series", clean(str(series.get("name"))), _ld_year(series), None)
        return PageTitle(kinds[0], clean(obj["name"]), _ld_year(obj), known)
    title = clean(meta.title) if meta.title else None
    kind = _OG_KINDS.get(meta.og_type or "")
    if kind == "episode":
        return PageTitle("series", None, None, None)
    return PageTitle(kind, title or None, meta.year, known)
