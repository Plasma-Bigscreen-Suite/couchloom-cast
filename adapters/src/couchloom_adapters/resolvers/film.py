"""Films, series and episodes → exact Stremio TV ids.

Known ids first, no lookup needed beyond confirming the title exists:
``imdb.com/title/tt…`` (also ``m.``), ``stremio:///detail/<movie|series>/<id>[/<video id>]``,
``web.stremio.com/#/detail/…`` and ``app.strem.io/#/detail/…``.

Title lookups (TMDB, Trakt and Letterboxd pages carry the title, often the year, in the
address; ``stremio:///search?search=`` and web search links carry a query): the authorized
catalog is **Cinemeta**, Stremio's own official metadata add-on
(``https://v3-cinemeta.strem.io``), which Stremio TV itself installs by default. It needs no
account or key; only the title (or id) is sent, through the receiver's ``SafeFetcher``. The base
URL is configurable, and ``None`` disables lookups (known ids are then opened without a check).

Outcomes: one exact match → one candidate; several → ``ambiguous`` (T08), never a guess;
none → ``no_match`` offering ``manual_search``. Episodes are exact: the series' own video list
must contain that season and episode, and the candidate carries ``series_id`` and ``video_id``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from couchloom_protocol.ports import Candidate, Media, Problem, Resolution, SafeFetcher

IMDB = re.compile(r"tt\d{5,10}")
STREMIO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,255}")
CINEMETA = "https://v3-cinemeta.strem.io"
MANUAL = ("manual_search",)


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
    if host in ("imdb.com", "www.imdb.com", "m.imdb.com"):
        if len(seg) >= 2 and seg[0] == "title" and IMDB.fullmatch(seg[1]):
            return FilmQuery(None, known_id=seg[1])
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
    label = f"S{video.get('season')} E{video.get('episode') or video.get('number')}"
    name = video.get("name") or video.get("title")
    ref = {
        "series_id": meta["id"],
        "video_id": video["id"],
        "season": video.get("season"),
        "episode": video.get("episode") or video.get("number"),
    }
    return Media(
        "episode",
        ref,
        title=meta.get("name"),
        subtitle=" · ".join(str(x) for x in (label, name) if x),
        source="Stremio TV",
        artwork_url=meta.get("poster") if str(meta.get("poster", "")).startswith("https://") else None,
    )


class FilmResolver:
    id = "film"
    priority = 40

    def __init__(self, catalog: Catalog):
        self.catalog = catalog

    def claims(self, url: str) -> bool:
        try:
            return parse(url) is not None
        except ValueError:
            return True

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        try:
            query = parse(url)
        except ValueError as exc:
            return Resolution(problem=Problem("invalid_url", str(exc), MANUAL))
        if query is None:
            return Resolution(problem=Problem("invalid_url", "This is not a film or series link"))
        return await self.lookup(query)

    async def lookup(self, query: FilmQuery) -> Resolution:
        try:
            if query.known_id:
                return await self._known(query)
            return await self._by_title(query)
        except LookupError as exc:
            return Resolution(problem=Problem("provider_unavailable", str(exc), MANUAL))

    async def _known(self, q: FilmQuery) -> Resolution:
        if not STREMIO_ID.fullmatch(q.known_id or "") or (
            q.video_id and not STREMIO_ID.fullmatch(q.video_id)
        ):
            return Resolution(problem=Problem("invalid_url", "This id is not valid", MANUAL))
        kinds = [q.kind] if q.kind else ["movie", "series"]
        for kind in kinds:
            meta = await self.catalog.meta(kind, q.known_id)
            if meta is None:  # lookups disabled: trust the explicit id
                if q.video_id:
                    media = Media(
                        "episode", {"series_id": q.known_id, "video_id": q.video_id}, source="Stremio TV"
                    )
                else:
                    ref = (
                        {"imdb_id": q.known_id} if IMDB.fullmatch(q.known_id) else {"stremio_id": q.known_id}
                    )
                    media = Media(kind, ref, source="Stremio TV")
                return Resolution(candidates=(Candidate(media, player_ids=("stremio",)),))
            if not meta:
                continue
            if q.video_id:
                video = next(
                    (
                        v
                        for v in meta.get("videos") or []
                        if isinstance(v, dict) and v.get("id") == q.video_id
                    ),
                    None,
                )
                if video is None:
                    return Resolution(
                        problem=Problem("no_match", "That episode is not in this series", MANUAL)
                    )
                return Resolution(candidates=(Candidate(_episode(meta, video), player_ids=("stremio",)),))
            return Resolution(candidates=(Candidate(_media(kind, meta), player_ids=("stremio",)),))
        return Resolution(problem=Problem("no_match", "Stremio's catalog does not know this title", MANUAL))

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
                if q.year is not None and _year(meta) not in (q.year, None):
                    continue
                found.append((kind, meta))
        if not found:
            return Resolution(
                problem=Problem("no_match", f"No film or series called {q.title} was found", MANUAL)
            )
        if q.season is None:
            candidates = [Candidate(_media(kind, meta), player_ids=("stremio",)) for kind, meta in found]
            return Resolution(candidates=tuple(candidates), ambiguous=len(candidates) > 1)
        candidates = []
        for _kind, summary in found:
            meta = await self.catalog.meta("series", summary["id"]) or {}
            video = next(
                (
                    v
                    for v in meta.get("videos") or []
                    if isinstance(v, dict)
                    and v.get("season") == q.season
                    and (v.get("episode") or v.get("number")) == q.episode
                    and isinstance(v.get("id"), str)
                ),
                None,
            )
            if video is not None:
                candidates.append(Candidate(_episode(meta, video), player_ids=("stremio",)))
        if not candidates:
            return Resolution(
                problem=Problem("no_match", f"Season {q.season} episode {q.episode} was not found", MANUAL)
            )
        return Resolution(candidates=tuple(candidates), ambiguous=len(candidates) > 1)
