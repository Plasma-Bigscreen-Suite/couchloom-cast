"""Streaming-service title pages → the same title in Stremio TV.

Netflix, Disney+, Prime Video (and Amazon's video pages), Apple TV, Max, Hulu, JustWatch and
Rotten Tomatoes. None of these services has a controllable client on the television, so a link is
never "played on Netflix": the page's *public* metadata (JSON-LD ``Movie``/``TVSeries``/
``TVEpisode``, else OpenGraph) says which title it is, and that title is looked up in Cinemeta,
the catalog Stremio TV itself uses:

- the page states one IMDb id → that title, checked in Cinemeta;
- else title, year and kind → an exact match (same normalised title, year within one, same kind)
  is one unambiguous candidate; several, or one found without a year, are a choice;
- an episode page with season and episode numbers → that episode of the series; else the series;
- nothing exact → ``no_match`` plus what really exists: catalog titles of a similar name (to
  confirm) and the page itself in the TV's browser; a page that gives no title (a sign-in wall, a
  region block, an error) → a problem and the browser choice, with the address's own words as a
  search when it has a readable slug (also to confirm).

Every candidate says where it came from ("Stremio TV · matched from a Netflix link"), so it is
never presented as playback on the service. ``Service.client`` is where a controllable client for
a service would take over (its player id first, Stremio TV after): none exists on this TV, so it
is ``None`` for every service. No sign-in, cookie or DRM is ever involved: only the public page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from urllib.parse import unquote, urlsplit

from couchloom_protocol.ports import Candidate, Media, Problem, Resolution

from .film import BY_TITLE, CONFIRM, FilmQuery, FilmResolver, _media, _norm, page_title, read_page
from .web import LOGIN_PATH

STREMIO = ("stremio",)
BROWSER_NOTE = "The TV can only open this page; playback is not verified"


@dataclass(frozen=True)
class Service:
    id: str
    label: str
    hosts: tuple[str, ...]
    client: str | None = None  # player id of a controllable client for this service, when one exists


SERVICES = (
    Service("netflix", "Netflix", ("netflix.com",)),
    Service("disney_plus", "Disney+", ("disneyplus.com",)),
    Service("prime_video", "Prime Video", ("primevideo.com",)),
    Service("amazon", "Prime Video", ("amazon.com", "amazon.co.uk", "amazon.de", "amazon.ca", "amazon.fr")),
    Service("apple_tv", "Apple TV", ("tv.apple.com",)),
    Service("max", "Max", ("max.com", "play.max.com", "hbomax.com", "play.hbomax.com")),
    Service("hulu", "Hulu", ("hulu.com",)),
    Service("justwatch", "JustWatch", ("justwatch.com",)),
    Service("rotten_tomatoes", "Rotten Tomatoes", ("rottentomatoes.com",)),
)

_SUFFIX = re.compile(
    r"\s*[|\-–—:]\s*(watch\s+)?(on\s+)?(netflix|disney\+|prime video|amazon|apple tv\+?|max|hbo max|hulu|"
    r"justwatch|rotten tomatoes)(?!\w).*$",
    re.I,
)
_PREFIX = re.compile(r"^(watch|stream|prime video:|amazon\.com:)\s+", re.I)
_YEAR = re.compile(r"\s*\(((?:19|20)\d{2})\)\s*$")


def service_for(url: str) -> Service | None:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = parts.path.lower()
    for service in SERVICES:
        if host in service.hosts:
            if service.id == "amazon" and "/gp/video/" not in path:
                return None  # an Amazon shop page, not a video title
            return service
    return None


def page_url(service: Service, url: str) -> str:
    """The public title page for a link: Netflix's ``/watch/<id>`` player is ``/title/<id>``."""
    parts = urlsplit(url)
    found = re.search(r"/watch/(\d{3,12})", parts.path)
    if service.id == "netflix" and found:
        return f"https://www.netflix.com/title/{found[1]}"
    return url


def clean_title(text: str) -> str:
    text = _SUFFIX.sub("", _PREFIX.sub("", text.strip())).strip()
    return _YEAR.sub("", text).strip("\"“”' ")


def title_year(text: str | None) -> int | None:
    """A year the page's own title states: "Alpine Light (2025) | Netflix"."""
    found = _YEAR.search(_SUFFIX.sub("", text or "").strip())
    return int(found[1]) if found else None


def _slug(url: str) -> tuple[str | None, str | None]:
    """A readable title in the address (``/movies/alpine-light/…``), and its kind, or Nones."""
    seg = [unquote(s) for s in urlsplit(url).path.split("/") if s]
    kinds = {"movie": "movie", "movies": "movie", "m": "movie", "film": "movie"}
    kinds |= {
        "series": "series",
        "show": "series",
        "tv": "series",
        "tv-show": "series",
        "tv-series": "series",
    }
    for i, part in enumerate(seg[:-1]):
        if part.lower() in kinds:
            words = re.sub(r"[-_]+", " ", seg[i + 1])
            words = re.sub(r"\b[0-9a-f]{6,}\b|\bumc\.\S+", "", words).strip()
            if re.search(r"[A-Za-z]{2}", words):
                return words, kinds[part.lower()]
    return None, None


class StreamingResolver:
    id = "streaming"
    priority = 45  # before films (no shared hosts) and long before any web page

    def __init__(self, films: FilmResolver):
        self.films = films

    def claims(self, url: str) -> bool:
        return service_for(url) is not None

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        service = service_for(url)
        if service is None:
            return Resolution(problem=Problem("invalid_url", "This is not a streaming-service link"))
        target = page_url(service, url)
        browser = self._browser(service, target)
        meta = await read_page(self.films.catalog.fetcher, target)
        walled = meta is not None and (
            meta.password_field or bool(LOGIN_PATH.search(urlsplit(meta.canonical or target).path))
        )
        facts = page_title(meta, clean_title) if meta is not None and not walled else None
        if facts is None or not (facts.title or facts.known_id):
            slug, slug_kind = _slug(target)
            reason = (
                f"The {service.label} page needs a sign-in, so the TV cannot tell which title it is"
                if walled
                else f"The {service.label} page does not say which title it is"
            )
            if slug:
                found = await self._search(service, slug, slug_kind, None)
                if found:
                    return self._choices(found, browser, Problem("no_match", reason, ("find_in_stremio",)))
            return Resolution(
                candidates=(browser,), problem=Problem("no_match", reason, ("find_in_stremio",))
            )
        if facts.year is None and not facts.known_id:
            facts = replace(facts, year=title_year(meta.title))
        if facts.known_id:
            query = FilmQuery(facts.kind, known_id=facts.known_id, season=facts.season, episode=facts.episode)
        else:
            query = FilmQuery(
                facts.kind, title=facts.title, year=facts.year, season=facts.season, episode=facts.episode
            )
        found = await self.films.lookup(query)
        if found.candidates:
            return Resolution(
                candidates=tuple(self._mark(c, service) for c in found.candidates), ambiguous=found.ambiguous
            )
        problem = found.problem or Problem("no_match", "No match")
        if problem.code == "provider_unavailable":
            return Resolution(candidates=(browser,), problem=replace(problem, alternatives=()))
        named = f"{facts.title} ({facts.year})" if facts.title and facts.year else facts.title
        message = f"Stremio TV has no exact match for {named}" if named else problem.message
        similar = await self._search(service, facts.title, facts.kind, facts.year) if facts.title else []
        return self._choices(similar, browser, Problem("no_match", message, ("find_in_stremio",)))

    def _players(self, service: Service) -> tuple[str, ...]:
        return (service.client, *STREMIO) if service.client else STREMIO

    def _mark(self, candidate: Candidate, service: Service) -> Candidate:
        media = replace(candidate.media, source=f"Stremio TV · matched from a {service.label} link")
        return replace(candidate, media=media, player_ids=self._players(service))

    def _browser(self, service: Service, url: str) -> Candidate:
        host = urlsplit(url).hostname or service.label
        media = Media(
            "webpage",
            {"url": url},
            title=f"{service.label} page",
            subtitle=host,
            source=f"{service.label} page",
        )
        return Candidate(media, player_ids=("browser",), notes=(BROWSER_NOTE,))

    async def _search(
        self, service: Service, title: str, kind: str | None, year: int | None
    ) -> list[Candidate]:
        """Catalog titles of a similar name, at most five, each to confirm."""
        kinds = [kind] if kind in ("movie", "series") else ["movie", "series"]
        found: list[Candidate] = []
        try:
            for k in kinds:
                for meta in (await self.films.catalog.search(k, title))[:5]:
                    media = _media(k, meta)
                    media = replace(media, source=f"Stremio TV · search for {title}")
                    found.append(
                        Candidate(media, player_ids=self._players(service), notes=(CONFIRM, BY_TITLE))
                    )
        except LookupError:
            return []
        exact = [c for c in found if _norm(c.media.title) == _norm(title)]
        return (exact or found)[:5]

    @staticmethod
    def _choices(found: list[Candidate], browser: Candidate, problem: Problem) -> Resolution:
        candidates = (*found, browser)
        return Resolution(candidates=candidates, ambiguous=len(candidates) > 1, problem=problem)
