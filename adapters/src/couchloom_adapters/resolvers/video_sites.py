"""Twitch and Vimeo links: the page (or Vimeo's own player) in the TV's browser.

Neither has an app on the television, VacuumTube plays YouTube only, and the video player runs
with ``--ytdl=no`` (no stream extraction). So a link plays only what is honestly there:

1. a public stream the page itself declares (OpenGraph/Twitter player stream) that passes the web
   resolver's checks (public hosts, the first bytes are media, no DRM) → the video player;
2. otherwise the page in the TV's browser, playback not verified: for Vimeo its embeddable player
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

    def __init__(self, fetcher: SafeFetcher, web: WebResolver):
        self.fetcher = fetcher
        self.web = web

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
