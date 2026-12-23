"""YouTube links → typed VacuumTube media. Music hosts are claimed earlier by the music resolver.

Accepted: ``youtube.com``/``www.``/``m.``, ``youtube-nocookie.com`` and ``youtu.be``; paths
``/watch?v=``, ``/shorts/<id>``, ``/live/<id>``, ``/embed/<id>``, ``/v/<id>``, ``/e/<id>``,
``/playlist?list=``; ``list`` and ``index`` keep the playlist context (a private list such as Watch
later, ``list=WL``, is left out and the video still opens); ``t``/``start``/``time_continue`` (query or
fragment) in seconds (``734``, ``734s``), ``1h2m3s`` or ``12:14`` form. ``/live/`` links are live: no start
time is ever applied to them. IDs follow the bridge's rules (video 11 chars, playlist 10–128).
"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, quote, urlsplit

from couchloom_protocol.ports import Candidate, Media, Problem, Resolution, SafeFetcher

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
PLAYLIST_ID = re.compile(r"[A-Za-z0-9_-]{10,128}")
HOSTS = (
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
    "youtu.be",
    "www.youtu.be",
)
_CLOCK = re.compile(r"(?:\d{1,3}:)?\d{1,3}:\d{2}")
_TIME = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?")


def parse_time(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip().lower()
    if value.isdigit():
        return float(int(value))
    if _CLOCK.fullmatch(value):
        return float(sum(int(part) * 60**i for i, part in enumerate(reversed(value.split(":")))))
    match = _TIME.fullmatch(value)
    if not match or not any(match.groups()):
        return None
    h, m, s = (int(g) if g else 0 for g in match.groups())
    return float(h * 3600 + m * 60 + s)


class YouTubeLink:
    def __init__(
        self,
        video_id: str | None,
        playlist_id: str | None,
        start: float | None,
        live: bool,
        index: int | None = None,
        short: bool = False,
    ):
        self.video_id = video_id
        self.playlist_id = playlist_id
        self.start = start
        self.live = live
        self.index = index
        self.short = short


def parse(url: str) -> YouTubeLink | None:
    """None when this is not a YouTube link; raises ValueError when it is one but malformed."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or host not in HOSTS:
        return None
    query = {k: v[0] for k, v in parse_qs(parts.query).items() if v}
    fragment = {k: v[0] for k, v in parse_qs(parts.fragment).items() if v}
    segments = [s for s in parts.path.split("/") if s]
    video = None
    live = short = False
    if host.endswith("youtu.be"):
        video = segments[0] if segments else None
    elif segments[:1] == ["watch"]:
        video = query.get("v")
    elif len(segments) >= 2 and segments[0] in ("shorts", "live", "embed", "v", "e"):
        video = segments[1]
        live = segments[0] == "live"
        short = segments[0] == "shorts"
    elif segments[:1] == ["playlist"]:
        video = None
    else:
        raise ValueError("This YouTube address does not name a video or playlist")
    playlist = query.get("list")
    if video is not None and not VIDEO_ID.fullmatch(video):
        raise ValueError("This YouTube video id is not valid")
    if playlist is not None and not PLAYLIST_ID.fullmatch(playlist):
        if video is not None:
            playlist = None
        elif playlist in ("WL", "LL", "LM"):
            raise ValueError("This YouTube list is private to its account; send a video or another playlist")
    if playlist is not None and not PLAYLIST_ID.fullmatch(playlist):
        raise ValueError("This YouTube playlist id is not valid")
    if video is None and playlist is None:
        raise ValueError("This YouTube address does not name a video or playlist")
    times = [found.get(key) for found in (query, fragment) for key in ("t", "start", "time_continue")]
    start = next((seconds for seconds in map(parse_time, times) if seconds is not None), None)
    index = query.get("index")
    return YouTubeLink(video, playlist, start, live, int(index) if index and index.isdigit() else None, short)


class YouTubeResolver:
    id = "youtube"
    priority = 50

    def __init__(self, fetcher: SafeFetcher | None = None):
        self.fetcher = fetcher

    def claims(self, url: str) -> bool:
        try:
            return parse(url) is not None
        except ValueError:
            return True

    def label(self, url: str) -> str:
        link = parse(url)
        if link is None or not link.video_id:
            return "YouTube playlist"
        return "YouTube live" if link.live else "YouTube short" if link.short else "YouTube video"

    async def _title(self, watch_url: str) -> tuple[str | None, str | None]:
        if self.fetcher is None:
            return None, None
        oembed = "https://www.youtube.com/oembed?format=json&url=" + quote(watch_url, safe="")
        result = await self.fetcher.fetch(oembed, max_bytes=65536)
        if not result.ok or result.status != 200:
            return None, None
        try:
            data = json.loads(result.body)
        except ValueError:
            return None, None
        if not isinstance(data, dict):
            return None, None
        title = data.get("title") if isinstance(data.get("title"), str) else None
        author = data.get("author_name") if isinstance(data.get("author_name"), str) else None
        return (title[:300] if title else None), (author[:200] if author else None)

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        try:
            link = parse(url)
        except ValueError as exc:
            return Resolution(problem=Problem("invalid_url", str(exc)))
        if link is None:
            return Resolution(problem=Problem("invalid_url", "This is not a YouTube link"))
        notes: list[str] = []
        if link.video_id:
            title, author = await self._title(f"https://www.youtube.com/watch?v={link.video_id}")
            ref: dict = {"video_id": link.video_id}
            if link.playlist_id:
                ref["playlist_id"] = link.playlist_id
                notes.append("VacuumTube opens the video itself; the rest of the playlist is not queued")
                if link.index is not None:
                    ref["index"] = link.index
            kind = "youtube_live" if link.live else "youtube_video"
            start = link.start
            if link.live and start is not None:
                notes.append("Live video: the start time in the link is not used")
                start = None
            media = Media(
                kind,
                ref,
                title=title,
                subtitle=author,
                source="YouTube",
                artwork_url=f"https://i.ytimg.com/vi/{link.video_id}/hqdefault.jpg",
                live=link.live,
            )
        else:
            title, author = await self._title(f"https://www.youtube.com/playlist?list={link.playlist_id}")
            media = Media(
                "youtube_playlist",
                {"playlist_id": link.playlist_id},
                title=title,
                subtitle=author,
                source="YouTube",
            )
            start = None
        candidate = Candidate(
            media,
            start_time=start,
            start_time_source="link" if start is not None else None,
            player_ids=("vacuumtube",),
            notes=tuple(notes),
        )
        return Resolution(candidates=(candidate,))
