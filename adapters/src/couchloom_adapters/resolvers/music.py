"""Music links → Music Assistant items, through the providers configured in Music Assistant.

Checked *before* YouTube (``music.youtube.com`` is music, not a video). A link becomes a Music
Assistant URI ``<provider>://<track|album|playlist>/<id>`` that MA itself resolves with
``music/item_by_uri``; nothing is played while resolving.

When Music Assistant cannot play exactly that item (not connected, no account of that service,
not available to it, or an artist link), the link's public page usually still says what it is.
Then the answer is a ``music_search`` for those words, shown in Couchside, with the reason as its
note: opening a search plays nothing, so it needs no question. When the page says nothing either,
the answer is the problem itself.

After the search come exact recordings from the providers that do work: a result counts only when
title and artist match exactly (after case and punctuation folding), the album/release too when
the link names one, and the ISRC when both sides know it. They are marked as a substitute; nothing
is ever played in place of the original without a person choosing it.
"""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from couchloom_media.music_assistant import MAError, MusicAssistantConnection
from couchloom_protocol.ports import Candidate, Media, Problem, Resolution, SafeFetcher

from .fetching import fetch_head
from .page import PageMeta, parse_page

LABELS = {
    "ytmusic": "YouTube Music",
    "apple_music": "Apple Music",
    "spotify": "Spotify",
    "tidal": "Tidal",
    "deezer": "Deezer",
}
TYPES = {"track": "music_track", "album": "music_album", "playlist": "music_playlist"}
_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
# Together below the receiver's 20 s for one link.
MA_TIMEOUT = 8.0
FACTS_TIMEOUT = 6.0
MATCHES_TIMEOUT = 3.0
MAX_QUERY = 200
NOT_CONNECTED = "Music Assistant is not connected on this TV"
SEARCH_NOTE = "Couchside shows a search for it; nothing plays by itself"
_VERSION = re.compile(
    r"\s*[(\[][^)\]]*\b(official|lyrics?|video|audio|visuali[sz]er|hd|4k)\b[^)\]]*[)\]]", re.I
)
_GENERIC = {"undefined", "spotify", "youtube music", "apple music", "tidal", "deezer", "web player", "log in"}
_SPOTIFY_ALBUM = re.compile(r"Listen to (.+) - (?:Album|Single|EP|Compilation) by (.+) \| Spotify")
_DEEZER = re.compile(r"(.+) - (?:song|album|single|ep) - ", re.I)
_YTMUSIC = re.compile(r"(?:Album|Single|EP|Song) • ([^•]+)")


@dataclass(frozen=True)
class MusicLink:
    provider: str
    kind: str  # track album playlist artist
    item_id: str
    url: str

    @property
    def uri(self) -> str:
        return f"{self.provider}://{self.kind}/{self.item_id}"


def parse(url: str) -> MusicLink | None:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower()
    seg = [s for s in parts.path.split("/") if s]
    query = {k: v[0] for k, v in parse_qs(parts.query).items() if v}

    def link(provider: str, kind: str, item: str | None) -> MusicLink:
        if not item or not _ID.fullmatch(item):
            raise ValueError("This music link has no valid id")
        return MusicLink(provider, kind, item, url)

    if host == "music.youtube.com":
        if seg[:1] == ["watch"]:
            return link("ytmusic", "track", query.get("v"))
        if seg[:1] == ["playlist"]:
            return link("ytmusic", "playlist", query.get("list"))
        if seg[:1] == ["browse"] and len(seg) > 1 and seg[1].startswith("MPREb_"):
            return link("ytmusic", "album", seg[1])
        if seg[:1] == ["channel"] and len(seg) > 1:
            return link("ytmusic", "artist", seg[1])
        raise ValueError("This YouTube Music link does not name a song, album or playlist")
    if host in ("music.apple.com", "itunes.apple.com"):
        if len(seg) >= 2 and len(seg[0]) == 2:
            seg = seg[1:]
        kind = seg[0] if seg else ""
        last = seg[-1] if len(seg) > 1 else None
        if kind == "album":
            return (
                link("apple_music", "track", query["i"])
                if "i" in query
                else link("apple_music", "album", last)
            )
        if kind == "song":
            return link("apple_music", "track", last)
        if kind == "playlist":
            return link("apple_music", "playlist", last)
        if kind == "artist":
            return link("apple_music", "artist", last)
        raise ValueError("This Apple Music link does not name a song, album or playlist")
    if host == "open.spotify.com":
        if seg and seg[0].startswith("intl-"):
            seg = seg[1:]
        if len(seg) >= 2 and seg[0] in ("track", "album", "playlist", "artist", "episode", "show"):
            return link("spotify", seg[0], seg[1])
        raise ValueError("This Spotify link does not name a song, album or playlist")
    if host in ("tidal.com", "www.tidal.com", "listen.tidal.com"):
        if seg[:1] == ["browse"]:
            seg = seg[1:]
        if len(seg) >= 2 and seg[0] in ("track", "album", "playlist", "artist"):
            return link("tidal", seg[0], seg[1])
        raise ValueError("This Tidal link does not name a song, album or playlist")
    if host in ("deezer.com", "www.deezer.com"):
        if seg and len(seg[0]) == 2:
            seg = seg[1:]
        if len(seg) >= 2 and seg[0] in ("track", "album", "playlist", "artist"):
            return link("deezer", seg[0], seg[1])
        raise ValueError("This Deezer link does not name a song, album or playlist")
    return None


def fold(text: Any) -> str:
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\s*[\(\[](feat\.?|ft\.?|with)[^\)\]]*[\)\]]", "", text)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _artists(item: dict) -> list[str]:
    names = [a.get("name") for a in item.get("artists") or [] if isinstance(a, dict)]
    if item.get("artist_str"):
        names.append(item["artist_str"])
    return [fold(n) for n in names if n]


def _isrc(item: dict) -> str | None:
    for pair in item.get("external_ids") or []:
        if isinstance(pair, (list, tuple)) and len(pair) == 2 and str(pair[0]).lower() == "isrc":
            return str(pair[1]).upper()
    value = item.get("isrc")
    return str(value).upper() if value else None


def media_from(item: dict, kind: str, fallback_uri: str) -> Media:
    album = item.get("album") if isinstance(item.get("album"), dict) else {}
    artists = ", ".join(a.get("name", "") for a in item.get("artists") or [] if isinstance(a, dict))
    images = (
        ((item.get("metadata") or {}).get("images") or []) if isinstance(item.get("metadata"), dict) else []
    )
    image = next(
        (i.get("path") for i in images if isinstance(i, dict) and str(i.get("path", "")).startswith("http")),
        None,
    )
    provider = item.get("provider") or fallback_uri.split("://", 1)[0]
    ref = {
        "uri": item.get("uri") or fallback_uri,
        "provider": provider,
        "item_id": str(item.get("item_id") or ""),
    }
    duration = item.get("duration")
    subtitle = " · ".join(x for x in (artists, album.get("name") if kind == "track" else None) if x) or None
    return Media(
        TYPES[kind],
        ref,
        title=item.get("name"),
        subtitle=subtitle,
        source=LABELS.get(provider, "Music Assistant"),
        artwork_url=image,
        duration=float(duration) if isinstance(duration, (int, float)) and duration > 0 else None,
    )


def _words(value: Any) -> str | None:
    """Text a page gives as a name: not a link (several services put one there), not a placeholder."""
    text = re.sub(r"\s+", " ", str(value or "")).strip("\u200e ")
    return None if not text or "://" in text or fold(text) in _GENERIC else text


def _named(title: str | None, artist: str | None) -> tuple[str | None, str | None]:
    """ "June Vale - Violet Hour (Official Video)" from June Vale is "Violet Hour"."""
    title = _VERSION.sub("", title).strip() or title if title else None
    head, dash, tail = (title or "").partition(" - ")
    if dash and tail and artist and fold(head) == fold(artist):
        title = tail
    return title, artist


def page_facts(link: MusicLink, meta: PageMeta) -> dict[str, Any]:
    """Title, artist, album and ISRC as each service's public page states them."""
    props = meta.props
    title = _words(props.get("music:song")) or _words(meta.title)
    about = props.get("og:description") or ""
    artist = (
        _words(props.get("music:musician_description"))
        or _words(props.get("music:musician"))
        or _words(props.get("twitter:audio:artist_name"))
    )
    if title and link.provider == "apple_music":
        title = title.removesuffix(" on Apple Music")
    if link.provider == "spotify":
        listen = _SPOTIFY_ALBUM.fullmatch(title or "")
        if listen:
            title, artist = listen[1], artist or listen[2]
        elif " · " in about:  # "June Vale · Afterglow · Song · 2024"
            artist = artist or _words(about.split(" · ", 1)[0])
    elif link.provider in ("deezer", "ytmusic"):
        found = (_DEEZER if link.provider == "deezer" else _YTMUSIC).match(about)
        artist = artist or (_words(found[1]) if found else None)
    elif link.provider == "tidal" and not artist and title and " - " in title:
        artist, title = title.split(" - ", 1)
    if title and " by " in title:  # Apple's og:title reads "Violet Hour by June Vale"
        head, tail = title.rsplit(" by ", 1)
        if link.kind != "artist" and (not artist or fold(tail) == fold(artist)):
            title, artist = head, artist or tail
    title, artist = _named(title, artist)
    facts = {
        "title": title,
        "artist": None if link.kind == "artist" else artist,
        "album": _words(props.get("music:album")),
        "isrc": props.get("music:isrc"),
    }
    if str(meta.image or "").startswith("https://"):
        facts["image"] = meta.image
    return facts


def _playable(item: dict) -> bool:
    """Music Assistant knows the item; whether this TV's accounts may play it is on its mappings."""
    mappings = [m for m in item.get("provider_mappings") or [] if isinstance(m, dict)]
    return item.get("available") is not False and (
        not mappings or any(m.get("available") is not False for m in mappings)
    )


class MusicResolver:
    id = "music"
    priority = 100  # before YouTube

    def __init__(
        self,
        music: MusicAssistantConnection,
        fetcher: SafeFetcher | None = None,
        media_at: Callable[[str], Awaitable[Resolution]] | None = None,
    ):
        self.music = music
        self.fetcher = fetcher
        self.media_at = media_at  # checks a podcast episode's audio (the web resolver's media_at)

    def claims(self, url: str) -> bool:
        try:
            return parse(url) is not None
        except ValueError:
            return True

    def label(self, url: str) -> str:
        link = parse(url)
        return f"{LABELS[link.provider]} {link.kind}" if link else "music link"

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        try:
            link = parse(url)
        except ValueError as exc:
            return Resolution(problem=Problem("invalid_url", str(exc)))
        if link is None:
            return Resolution(problem=Problem("invalid_url", "This is not a music link"))
        if link.kind in ("episode", "show"):
            return await self._podcast(link)
        if link.kind == "artist":
            problem = Problem("unsupported", "Send a song, album or playlist rather than an artist")
            return await self._search_instead(link, problem, "An artist is not one thing to play")
        client: Any = None
        usable: set = set()
        try:
            async with asyncio.timeout(MA_TIMEOUT):
                client = await self.music.get_client()
                providers = [p for p in await client.command("providers") or [] if isinstance(p, dict)]
                usable = {p.get("domain") for p in providers if p.get("available") is not False}
                if link.provider in usable:
                    found = await self._exact(client, link)
                    if isinstance(found, Candidate):
                        return Resolution(candidates=(found,))
                    problem = found
                else:
                    problem = self._no_provider(link, providers)
        except (MAError, TimeoutError) as exc:
            message = str(exc) or "Music Assistant did not answer in time"
            if self.music.settings() is None:
                message = NOT_CONNECTED
            problem = Problem("provider_unavailable", message, ("connections",))
            client = None
        return await self._search_instead(link, problem, problem.message, client, usable)

    @staticmethod
    def _no_provider(link: MusicLink, providers: list[dict]) -> Problem:
        label = LABELS[link.provider]
        if any(p.get("domain") == link.provider for p in providers):
            reason = f"{label} is set up in Music Assistant but is not working right now"
        else:
            reason = f"Music Assistant has no {label} account set up, so it cannot play this link"
        return Problem("provider_unavailable", reason)

    @staticmethod
    async def _exact(client: Any, link: MusicLink) -> Candidate | Problem:
        label = LABELS[link.provider]
        try:
            item = await client.command("music/item_by_uri", uri=link.uri)
        except MAError:
            item = None
        if not isinstance(item, dict) or not item.get("name"):
            return Problem("no_match", f"Music Assistant could not find this on {label}")
        if not _playable(item):
            return Problem("provider_unavailable", f"{label} does not let this TV's account play this")
        return Candidate(media_from(item, link.kind, link.uri), player_ids=("couchside",))

    async def _search_instead(
        self, link: MusicLink, problem: Problem, reason: str, client: Any = None, usable: set | None = None
    ) -> Resolution:
        """A Couchside search for what the link's own page says it is, then exact recordings."""
        facts: dict[str, Any] = {}
        matches: list[Candidate] = []
        try:
            async with asyncio.timeout(FACTS_TIMEOUT):
                facts = await self._public_facts(link)
        except TimeoutError:
            pass  # the page is only a help: without it the reason itself is the answer
        title, artist = facts.get("title"), facts.get("artist")
        if not title:
            return Resolution(problem=problem)
        if client is not None:
            try:
                async with asyncio.timeout(MATCHES_TIMEOUT):
                    matches = await self._confirmed_matches(client, link, facts, usable or set())
            except TimeoutError:
                pass  # extra choices only
        names_artist = artist and link.kind != "playlist" and fold(artist) not in fold(title)
        query = f"{artist} {title}" if names_artist else title
        media = Media(
            "music_search",
            {"query": query[:MAX_QUERY]},
            title=title,
            subtitle=artist if link.kind != "playlist" else None,
            source=LABELS[link.provider],
            artwork_url=facts.get("image"),
        )
        search = Candidate(media, player_ids=("couchside",), notes=(reason, SEARCH_NOTE))
        return Resolution(candidates=(search, *matches))

    async def _podcast(self, link: MusicLink) -> Resolution:
        """Spotify podcasts are not Music Assistant items here: only the show's public feed, as
        an explicit substitute."""
        from . import podcast  # podcast imports this module

        found: list[Candidate] = []
        if self.fetcher is not None and self.media_at is not None:
            found = await podcast.spotify_substitutes(self.fetcher, self.media_at, link.url, link.kind)
        what = "episode" if link.kind == "episode" else "show"
        message = f"Couchloom Cast cannot play this Spotify {what}: Spotify podcasts do not play through it"
        return Resolution(
            candidates=tuple(found),
            ambiguous=bool(found),
            problem=Problem("unsupported", message, ("confirmed_match",) if found else ()),
        )

    async def _public_facts(self, link: MusicLink) -> dict[str, Any]:
        """Title, artist, album and ISRC from the link's public page (OpenGraph/oEmbed)."""
        facts: dict[str, Any] = {}
        if self.fetcher is None:
            return facts
        if link.provider == "ytmusic" and link.kind in ("track", "playlist"):
            path = f"watch?v={link.item_id}" if link.kind == "track" else f"playlist?list={link.item_id}"
            page = quote(f"https://www.youtube.com/{path}", safe="")
            result = await self.fetcher.fetch(
                f"https://www.youtube.com/oembed?format=json&url={page}", max_bytes=65536
            )
            if result.ok and result.status == 200:
                try:
                    data = json.loads(result.body)
                except ValueError:
                    data = {}
                if isinstance(data, dict):
                    author = str(data.get("author_name") or "").removesuffix(" - Topic").removesuffix("VEVO")
                    title, artist = _named(_words(data.get("title")), _words(author))
                    facts.update(title=title, artist=artist)
            return facts
        result = await fetch_head(self.fetcher, link.url, max_bytes=1_048_576)
        if not result.ok or result.status != 200:
            return facts
        return page_facts(link, parse_page(result.body, result.final_url or link.url))

    async def _confirmed_matches(
        self, client: Any, link: MusicLink, facts: dict[str, Any], usable: set
    ) -> list[Candidate]:
        title, artist = fold(facts.get("title")), fold(facts.get("artist"))
        if not title or not artist or link.kind == "playlist":
            return []
        kind_key = {"track": "tracks", "album": "albums"}[link.kind]
        try:
            found = await client.command(
                "music/search",
                search_query=f"{facts['artist']} {facts['title']}",
                media_types=[link.kind],
                limit=10,
            )
        except MAError:
            return []
        matches = []
        for item in (found or {}).get(kind_key) or []:
            if not isinstance(item, dict) or item.get("provider") == link.provider or not _playable(item):
                continue
            provider = item.get("provider")
            if provider not in usable and not any(
                isinstance(m, dict) and m.get("provider_domain") in usable
                for m in item.get("provider_mappings") or []
            ):
                continue
            if fold(item.get("name")) != title or artist not in _artists(item):
                continue
            album = (item.get("album") or {}).get("name") if isinstance(item.get("album"), dict) else None
            if link.kind == "track" and facts.get("album") and fold(album) != fold(facts["album"]):
                continue
            if facts.get("isrc") and _isrc(item) and _isrc(item) != str(facts["isrc"]).upper():
                continue
            media = media_from(item, link.kind, str(item.get("uri") or ""))
            note = (
                f"Not the original {LABELS[link.provider]} link: the same "
                f"{'song' if link.kind == 'track' else 'album'} from {media.source}"
            )
            matches.append(Candidate(media, player_ids=("couchside",), notes=("substitute", note)))
        return matches
