"""Music links → Music Assistant items, through the providers configured in Music Assistant.

Checked *before* YouTube (``music.youtube.com`` is music, not a video). A link becomes a Music
Assistant URI ``<provider>://<track|album|playlist>/<id>`` that MA itself resolves with
``music/item_by_uri``; nothing is played while resolving.

When the link's provider is not set up (or not working) in Music Assistant, the answer is a
``provider_unavailable`` problem that says which one. Only then, and only when the public page
of the link gives a title and artist, MA is searched for the *same* recording on the providers
that do work: a result counts only when title and artist match exactly (after case and
punctuation folding), the album/release too when the link names one, and the ISRC when both
sides know it. Such results are returned as explicit, ambiguous candidates marked as a
substitute; nothing is ever played in place of the original without a person choosing it.
"""

from __future__ import annotations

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
from .page import parse_page

LABELS = {
    "ytmusic": "YouTube Music",
    "apple_music": "Apple Music",
    "spotify": "Spotify",
    "tidal": "Tidal",
    "deezer": "Deezer",
}
TYPES = {"track": "music_track", "album": "music_album", "playlist": "music_playlist"}
_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")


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

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        try:
            link = parse(url)
        except ValueError as exc:
            return Resolution(problem=Problem("invalid_url", str(exc)))
        if link is None:
            return Resolution(problem=Problem("invalid_url", "This is not a music link"))
        if link.kind == "artist":
            return Resolution(
                problem=Problem("unsupported", "Send a song, album or playlist rather than an artist")
            )
        if link.kind in ("episode", "show"):
            return await self._podcast(link)
        label = LABELS[link.provider]
        try:
            client = await self.music.get_client()
            providers = await client.command("providers")
        except MAError as exc:
            message = str(exc) if self.music.settings() else "Music Assistant is not connected on this TV"
            return Resolution(problem=Problem("provider_unavailable", message, ("connections",)))
        configured = [p for p in providers or [] if isinstance(p, dict) and p.get("domain") == link.provider]
        working = [p for p in configured if p.get("available") is not False]
        if not working:
            reason = (
                f"{label} is set up in Music Assistant but is not working right now"
                if configured
                else f"Music Assistant has no {label} account set up, so it cannot play this link"
            )
            usable = {
                p.get("domain")
                for p in providers or []
                if isinstance(p, dict) and p.get("available") is not False
            }
            matches = await self._confirmed_matches(client, link, usable)
            return Resolution(
                candidates=tuple(matches),
                ambiguous=bool(matches),
                problem=Problem("provider_unavailable", reason, ("confirmed_match",) if matches else ()),
            )
        try:
            item = await client.command("music/item_by_uri", uri=link.uri)
        except MAError:
            item = None
        if not isinstance(item, dict) or not item.get("name"):
            return Resolution(problem=Problem("no_match", f"Music Assistant could not find this on {label}"))
        candidate = Candidate(media_from(item, link.kind, link.uri), player_ids=("couchside",))
        return Resolution(candidates=(candidate,))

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
        if link.provider == "ytmusic":
            watch = f"https://www.youtube.com/watch?v={link.item_id}"
            result = await self.fetcher.fetch(
                "https://www.youtube.com/oembed?format=json&url=" + quote(watch, safe=""), max_bytes=65536
            )
            if result.ok and result.status == 200:
                try:
                    data = json.loads(result.body)
                except ValueError:
                    data = {}
                if isinstance(data, dict):
                    facts["title"] = data.get("title")
                    facts["artist"] = str(data.get("author_name") or "").removesuffix(" - Topic") or None
            return facts
        result = await fetch_head(self.fetcher, link.url, max_bytes=1_048_576)
        if not result.ok or result.status != 200:
            return facts
        meta = parse_page(result.body, result.final_url or link.url)
        props = meta.props
        facts["title"] = props.get("music:song") or meta.title
        facts["artist"] = (
            props.get("music:musician_description")
            or props.get("music:musician")
            or props.get("twitter:audio:artist_name")
        )
        facts["album"] = props.get("music:album") if "://" not in props.get("music:album", "://") else None
        facts["isrc"] = props.get("music:isrc")
        title = facts.get("title") or ""
        if " by " in title:  # Apple's og:title reads "Violet Hour by June Vale"
            head, tail = title.rsplit(" by ", 1)
            if not facts.get("artist") or fold(tail) == fold(facts["artist"]):
                facts["title"], facts["artist"] = head, facts.get("artist") or tail
        return facts

    async def _confirmed_matches(self, client: Any, link: MusicLink, usable: set) -> list[Candidate]:
        facts = await self._public_facts(link)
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
            if not isinstance(item, dict) or item.get("provider") == link.provider:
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
