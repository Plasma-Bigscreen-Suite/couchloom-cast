"""Twitch and Vimeo links: their stream in the video player, else the page in the TV's browser.

Neither has an app on the television and VacuumTube plays YouTube only. The video player itself
runs with ``--ytdl=no``; the stream is found here instead, by yt-dlp restricted to these two
sites (``site_streams``):

1. the stream yt-dlp finds for the link, checked like any shared media address → a ``stream``
   for the video player whose ``ref.url`` is the page (``SiteLink.page``), never the signed
   stream address: the stream is found again when the item is opened (``open_stream``);
2. when yt-dlp is not installed or finds nothing (offline channel, sign-in, a site change, a
   timeout, a stream that fails the checks), exactly what happens without it, with the reason as
   a note: a public stream the page itself declares (OpenGraph/Twitter player stream) that passes
   the web resolver's checks → the video player;
3. otherwise the page in the TV's browser, playback not verified: for Vimeo its embeddable player
   (``player.vimeo.com/video/<id>``, with ``h=`` kept for unlisted videos), for Twitch the
   channel, video or clip page. Title and artwork come from Vimeo's public oEmbed and the pages'
   OpenGraph tags.

Twitch channels are live: no start time is ever applied. Problems from the page (sign-in,
blocked address, gone) are passed on unchanged.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from urllib.parse import parse_qs, quote, urlsplit

from couchloom_protocol.ports import Candidate, Media, Problem, Resolution, SafeFetcher

from .site_streams import SiteStreams, Stream
from .web import WebResolver

TWITCH_RESERVED = {
    "directory",
    "videos",
    "settings",
    "subscriptions",
    "inventory",
    "wallet",
    "search",
    "p",
    "downloads",
    "jobs",
    "turbo",
    "prime",
    "login",
    "signup",
    "messages",
    "friends",
    "drops",
    "store",
}
VIMEO_OEMBED = "https://vimeo.com/api/oembed.json?url={url}"
NOTE = "The TV opens this in its web browser; playback is not verified"


@dataclass(frozen=True)
class SiteLink:
    site: str  # twitch | vimeo
    kind: str  # channel | video | clip
    item_id: str
    page: str  # what the browser opens
    hash: str | None = None


def parse(url: str) -> SiteLink | None:
    """None when this is not a Twitch or Vimeo link; ValueError when it is one naming nothing."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower()
    seg = [s for s in parts.path.split("/") if s]
    if host in ("twitch.tv", "www.twitch.tv", "m.twitch.tv", "clips.twitch.tv"):
        if host == "clips.twitch.tv" and len(seg) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{4,100}", seg[0]):
            return SiteLink("twitch", "clip", seg[0], f"https://clips.twitch.tv/{seg[0]}")
        if len(seg) >= 2 and seg[0] == "videos" and seg[1].isdigit():
            return SiteLink("twitch", "video", seg[1], f"https://www.twitch.tv/videos/{seg[1]}")
        if len(seg) >= 3 and seg[1] == "clip" and re.fullmatch(r"[A-Za-z0-9_-]{4,100}", seg[2]):
            return SiteLink("twitch", "clip", seg[2], f"https://clips.twitch.tv/{seg[2]}")
        if len(seg) == 1 and seg[0].lower() not in TWITCH_RESERVED and re.fullmatch(r"\w{3,25}", seg[0]):
            channel = seg[0].lower()
            return SiteLink("twitch", "channel", channel, f"https://www.twitch.tv/{channel}")
        raise ValueError("This Twitch link does not name a channel, video or clip")
    if host in ("vimeo.com", "www.vimeo.com", "player.vimeo.com"):
        ids = [s for s in seg if s.isdigit()]
        if not ids:
            raise ValueError("This Vimeo link does not name a video")
        video = ids[0]
        after = seg[seg.index(video) + 1 :] if host != "player.vimeo.com" else []
        unlisted = (parse_qs(parts.query).get("h") or [None])[0]
        if after and re.fullmatch(r"[0-9a-f]{6,20}", after[0]):
            unlisted = after[0]
        if unlisted is not None and not re.fullmatch(r"[0-9a-f]{6,20}", unlisted):
            unlisted = None
        page = f"https://player.vimeo.com/video/{video}" + (f"?h={unlisted}" if unlisted else "")
        return SiteLink("vimeo", "video", video, page, unlisted)
    return None


class VideoSiteResolver:
    id = "video_sites"
    priority = 55  # before films, after YouTube (no shared hosts)

    def __init__(self, fetcher: SafeFetcher, web: WebResolver, streams: SiteStreams | None = None):
        self.fetcher = fetcher
        self.web = web
        self.streams = streams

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
            return Resolution(problem=Problem("invalid_url", "This is not a Twitch or Vimeo link"))
        reason = None
        if self.streams is not None and self.streams.available():
            found = await self.streams.find(link)
            if isinstance(found, Stream):
                return Resolution(candidates=(_direct(link, found),))
            reason = found.message
        page = await self._page(url, link, room)
        if reason is None or not page.candidates or page.candidates[0].media.type != "webpage":
            return page
        first = page.candidates[0]
        return Resolution(candidates=(replace(first, notes=(reason, *first.notes)),))

    async def open_stream(self, url: str) -> str | Problem | None:
        """For the video player at open time: the checked stream address of a Twitch or Vimeo
        page, the problem, or None when ``url`` is no such page (any other stream)."""
        try:
            link = parse(url)
        except ValueError:
            return None
        if link is None or link.page != url:
            return None
        if self.streams is None:
            return Problem(
                "player_missing", "Twitch and Vimeo links need yt-dlp, which this TV does not have"
            )
        found = await self.streams.stream_for(link)
        return found.url if isinstance(found, Stream) else found.problem()

    async def _page(self, url: str, link: SiteLink, room: str | None) -> Resolution:
        public = url if link.site == "twitch" else f"https://vimeo.com/{link.item_id}"
        if link.hash:
            public += f"/{link.hash}"
        page = await self.web.resolve(public, room=room)
        label = "Twitch" if link.site == "twitch" else "Vimeo"
        if page.problem is not None or not page.candidates:
            return page
        found = page.candidates[0]
        title, author, artwork = found.media.title, None, found.media.artwork_url
        if link.site == "vimeo":
            facts = await self._vimeo(public)
            title = facts.get("title") or title
            author = facts.get("author_name")
            artwork = facts.get("thumbnail_url") or artwork
        if found.media.type == "stream":  # a public stream the page declares, already checked
            media = replace(found.media, title=title, subtitle=author or found.media.subtitle, source=label)
            return Resolution(candidates=(replace(found, media=media),))
        live = link.kind == "channel"
        subtitle = author or (
            "Live channel" if live else "Clip" if link.kind == "clip" else found.media.subtitle
        )
        media = Media(
            "webpage",
            {"url": link.page},
            title=(title or label)[:300],
            subtitle=subtitle,
            source=label,
            artwork_url=artwork if isinstance(artwork, str) and artwork.startswith("https://") else None,
            live=live,
        )
        return Resolution(candidates=(Candidate(media, player_ids=("browser",), notes=(NOTE,)),))

    async def _vimeo(self, public: str) -> dict:
        result = await self.fetcher.fetch(VIMEO_OEMBED.format(url=quote(public, safe="")), max_bytes=65536)
        if not result.ok or result.status != 200:
            return {}
        try:
            data = json.loads(result.body)
        except ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: data[k] for k in ("title", "author_name", "thumbnail_url") if isinstance(data.get(k), str)}


def _direct(link: SiteLink, found: Stream) -> Candidate:
    label = "Twitch" if link.site == "twitch" else "Vimeo"
    live = found.live
    media = Media(
        "stream",
        {"url": link.page},
        title=(found.title or label)[:300],
        subtitle=found.uploader or ("Live channel" if live else "Clip" if link.kind == "clip" else None),
        source=label,
        artwork_url=found.thumbnail,
        duration=None if live else found.duration,
        live=live,
    )
    return Candidate(media, player_ids=("direct", "browser"), notes=("live",) if live else ())
