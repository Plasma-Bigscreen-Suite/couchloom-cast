"""Podcast links → the episode's public audio file, played in the video player (audio only).

- Apple Podcasts (``podcasts.apple.com/<cc>/podcast/<name>/id<show>?i=<episode>``): the public
  iTunes Lookup API (no account or key) lists the show's latest episodes with their audio
  address; ``i`` picks one;
- Pocket Casts (``pca.st/…``, ``pocketcasts.com/…``) and Overcast (``overcast.fm/+…``): the
  episode page's public ``og:audio`` or ``<audio>`` source;
- an RSS feed (``looks_like_feed``, through the web resolver) or a show page that names its feed;
- Spotify episodes and shows (claimed by the music resolver): only as an explicit substitute, the
  same episode from the show's public feed found through the iTunes Search API with the show and
  episode title both equal (``spotify_substitutes``).

Every audio address is checked like any shared media address (public hosts only, every redirect
hop, the first bytes must be audio or video) before it is offered. An episode is one candidate;
a show without an episode offers its latest episodes as a choice (marked ``confirm``).
"""

from __future__ import annotations

import asyncio
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit, urlunsplit

from couchloom_protocol.ports import Candidate, Problem, Resolution, SafeFetcher

from .fetching import fetch_head
from .film import CONFIRM
from .music import fold
from .page import parse_page

MediaAt = Callable[[str], Awaitable[Resolution]]
LOOKUP = "https://itunes.apple.com/lookup?id={show}&media=podcast&entity=podcastEpisode&limit=200"
SEARCH = "https://itunes.apple.com/search?media=podcast&entity={entity}&limit=25&term={term}"
LATEST = 5
CHOOSE = "One of the show's latest episodes"
_ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


@dataclass(frozen=True)
class PodcastLink:
    kind: str  # apple | page
    url: str
    show_id: str | None = None
    episode_id: str | None = None


@dataclass(frozen=True)
class Episode:
    title: str
    show: str | None
    audio: str
    artwork: str | None = None
    duration: float | None = None


def parse(url: str) -> PodcastLink | None:
    """None when this is not a podcast app link; ValueError when it is one that names nothing."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().removeprefix("www.")
    seg = [s for s in parts.path.split("/") if s]
    if host in ("podcasts.apple.com", "itunes.apple.com") and "podcast" in seg:
        show = next((s[2:] for s in seg if re.fullmatch(r"id\d{3,15}", s)), None)
        if show is None:
            raise ValueError("This Apple Podcasts link does not name a show")
        episode = (parse_qs(parts.query).get("i") or [None])[0]
        if episode is not None and not episode.isdigit():
            raise ValueError("This Apple Podcasts episode id is not valid")
        return PodcastLink("apple", url, show, episode)
    if host in ("pca.st", "pocketcasts.com", "play.pocketcasts.com") or host == "overcast.fm":
        if not seg:
            raise ValueError("This podcast link does not name an episode or show")
        return PodcastLink("page", url)
    return None


def _https(url: Any) -> str | None:
    return url if isinstance(url, str) and url.startswith("https://") else None


def _no_fragment(url: str) -> str:
    return urlunsplit(urlsplit(url)._replace(fragment=""))


def _seconds(value: Any) -> float | None:
    text = str(value or "").strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text) or None
    parts = text.split(":")
    if 1 < len(parts) <= 3 and all(p.isdigit() for p in parts):
        total = 0
        for p in parts:
            total = total * 60 + int(p)
        return float(total) or None
    return None


def looks_like_feed(body: bytes) -> bool:
    head = body[:4096].lstrip().lower()
    return b"<rss" in head and b"<channel" in body[:65536].lower()


def parse_feed(body: bytes) -> tuple[str | None, list[Episode]]:
    """The show title and its episodes with an audio enclosure, newest first as the feed lists
    them. A feed that declares a DTD or entities is refused rather than expanded."""
    if b"<!doctype" in body[:4096].lower() or b"<!entity" in body.lower():
        return None, []
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return None, []
    channel = root.find("channel")
    if channel is None:
        return None, []
    show = (channel.findtext("title") or "").strip() or None
    image = channel.find(f"{_ITUNES}image")
    artwork = _https(image.get("href") if image is not None else None) or _https(
        channel.findtext("image/url")
    )
    episodes = []
    for item in channel.findall("item")[:200]:
        enclosure = item.find("enclosure")
        audio = enclosure.get("url") if enclosure is not None else None
        kind = (enclosure.get("type") or "audio/") if enclosure is not None else ""
        title = (item.findtext("title") or "").strip()
        if not audio or not title or not kind.startswith(("audio/", "video/")):
            continue
        own = item.find(f"{_ITUNES}image")
        episodes.append(
            Episode(
                title[:300],
                show,
                audio.strip(),
                _https(own.get("href") if own is not None else None) or artwork,
                _seconds(item.findtext(f"{_ITUNES}duration")),
            )
        )
    return show, episodes


async def episode_candidate(media_at: MediaAt, episode: Episode, notes: tuple[str, ...] = ()) -> Resolution:
    """The episode's audio, checked, as one direct-player candidate; or the problem."""
    checked = await media_at(_no_fragment(episode.audio))
    if not checked.candidates:
        return checked
    found = checked.candidates[0]
    media = replace(
        found.media,
        title=episode.title,
        subtitle=episode.show,
        source="Podcast",
        artwork_url=_https(episode.artwork),
        duration=episode.duration or found.media.duration,
    )
    return Resolution(candidates=(Candidate(media, player_ids=("direct",), notes=notes),))


async def choices(
    media_at: MediaAt, episodes: list[Episode], problem: Problem | None = None, notes=(CONFIRM, CHOOSE)
) -> Resolution:
    """The latest episodes whose audio checks out, as a choice."""
    checked = await asyncio.gather(*(episode_candidate(media_at, e, notes) for e in episodes[:LATEST]))
    candidates = tuple(c for r in checked for c in r.candidates)
    if not candidates:
        return Resolution(
            problem=problem or Problem("no_match", "None of the show's latest episodes can be played")
        )
    return Resolution(candidates=candidates, ambiguous=True, problem=problem)


async def feed_choices(media_at: MediaAt, body: bytes) -> Resolution:
    _show, episodes = parse_feed(body)
    if not episodes:
        return Resolution(problem=Problem("unsupported_media", "This feed lists no episodes the TV can play"))
    return await choices(media_at, episodes)


async def _json(fetcher: SafeFetcher, url: str) -> dict:
    result = await fetcher.fetch(url, max_bytes=2 * 1024 * 1024)
    if not result.ok or result.status != 200:
        raise LookupError("The podcast directory cannot be reached")
    try:
        data = json.loads(result.body)
    except ValueError as exc:
        raise LookupError("The podcast directory answered nonsense") from exc
    return data if isinstance(data, dict) else {}


def _episodes(results: list, show: str | None = None) -> list[tuple[str, Episode]]:
    """(trackId, Episode) for every episode with a public audio address, newest first."""
    rows = [r for r in results if isinstance(r, dict) and r.get("wrapperType") == "podcastEpisode"]
    rows.sort(key=lambda r: str(r.get("releaseDate") or ""), reverse=True)
    found = []
    for r in rows:
        audio, title = r.get("episodeUrl"), r.get("trackName")
        if not isinstance(audio, str) or not isinstance(title, str):
            continue
        millis = r.get("trackTimeMillis")
        found.append(
            (
                str(r.get("trackId")),
                Episode(
                    title[:300],
                    str(r.get("collectionName") or show or "") or None,
                    audio,
                    _https(r.get("artworkUrl600")),
                    millis / 1000 if isinstance(millis, (int, float)) and millis > 0 else None,
                ),
            )
        )
    return found


class PodcastResolver:
    id = "podcast"
    priority = 60  # before YouTube and films (no shared hosts)

    def __init__(self, fetcher: SafeFetcher, media_at: MediaAt):
        self.fetcher = fetcher
        self.media_at = media_at

    def claims(self, url: str) -> bool:
        try:
            return parse(url) is not None
        except ValueError:
            return True

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        try:
            link = parse(url)
        except ValueError as exc:
            return Resolution(problem=Problem("invalid_url", str(exc)))
        if link is None:
            return Resolution(problem=Problem("invalid_url", "This is not a podcast link"))
        try:
            if link.kind == "apple":
                return await self._apple(link)
            return await self._page(link)
        except LookupError as exc:
            return Resolution(problem=Problem("provider_unavailable", str(exc)))

    async def _apple(self, link: PodcastLink) -> Resolution:
        data = await _json(self.fetcher, LOOKUP.format(show=link.show_id))
        episodes = _episodes(data.get("results") or [])
        if not episodes:
            return Resolution(
                problem=Problem("no_match", "Apple Podcasts lists no playable episodes for this show")
            )
        if link.episode_id is None:
            return await choices(self.media_at, [e for _i, e in episodes])
        chosen = next((e for i, e in episodes if i == link.episode_id), None)
        if chosen is None:
            problem = Problem("no_match", "This episode is not among the show's latest episodes")
            return await choices(self.media_at, [e for _i, e in episodes], problem)
        return await episode_candidate(self.media_at, chosen)

    async def _page(self, link: PodcastLink) -> Resolution:
        result = await fetch_head(self.fetcher, link.url, max_bytes=1_048_576)
        if not result.ok or result.status != 200:
            return Resolution(problem=Problem("provider_unavailable", "The podcast page cannot be reached"))
        meta = parse_page(result.body, result.final_url or link.url)
        audio = next(iter(meta.audios + meta.audio_sources), None)
        if audio is not None:
            title = re.split(r"\s+[-–—|]\s+(?:Pocket Casts|Overcast)\b", meta.title or "")[0].strip()
            show = meta.props.get("og:site_name")
            episode = Episode(title or "Podcast episode", show, audio, _https(meta.image))
            return await episode_candidate(self.media_at, episode)
        if meta.feeds:
            feed = await fetch_head(self.fetcher, meta.feeds[0], max_bytes=4 * 1024 * 1024)
            if feed.ok and feed.status == 200 and looks_like_feed(feed.body):
                return await feed_choices(self.media_at, feed.body)
        return Resolution(problem=Problem("no_match", "This podcast page does not offer the episode's audio"))


SPOTIFY_FROM = re.compile(r"Listen to this episode from (.+?) on Spotify", re.I)


async def spotify_substitutes(
    fetcher: SafeFetcher, media_at: MediaAt, url: str, kind: str
) -> list[Candidate]:
    """The same episode (or the show's latest episodes) from the show's public feed, found by
    exact show and episode title. Never played without a person choosing it."""
    result = await fetch_head(fetcher, url, max_bytes=1_048_576)
    if not result.ok or result.status != 200:
        return []
    meta = parse_page(result.body, result.final_url or url)
    title = re.sub(r"\s*\|\s*Podcast on Spotify$", "", meta.title or "").strip()
    if kind == "episode":
        found = SPOTIFY_FROM.search(meta.description or "")
        if not title or not found:
            return []
        show = found[1]
        term = quote(f"{show} {title}", safe="")
        try:
            data = await _json(fetcher, SEARCH.format(entity="podcastEpisode", term=term))
        except LookupError:
            return []
        same = [
            e
            for _i, e in _episodes(data.get("results") or [])
            if fold(e.title) == fold(title) and fold(e.show) == fold(show)
        ]
        notes = ("substitute", "Not the Spotify episode: the same episode from the show's public feed")
        resolution = await choices(media_at, same[:1], notes=notes)
        return list(resolution.candidates)
    if not title:
        return []
    try:
        data = await _json(fetcher, SEARCH.format(entity="podcast", term=quote(title, safe="")))
        shows = [
            r
            for r in data.get("results") or []
            if isinstance(r, dict) and fold(r.get("collectionName")) == fold(title) and r.get("collectionId")
        ]
        if len(shows) != 1:
            return []
        lookup = await _json(fetcher, LOOKUP.format(show=shows[0]["collectionId"]))
    except LookupError:
        return []
    notes = ("substitute", "Not on Spotify: one of the show's latest episodes from its public feed")
    resolution = await choices(media_at, [e for _i, e in _episodes(lookup.get("results") or [])], notes=notes)
    return list(resolution.candidates)
