"""Any other http(s) link: direct media or a web page. Lowest priority.

The address is checked by the receiver's ``SafeFetcher`` (public addresses only, every redirect
hop), then the first bytes of the *actual* resource are read and identified (``sniff.detect``):
MP4, WebM/Matroska, MPEG-TS, HLS and DASH manifests, and audio. HLS/DASH manifests have their
nested playlist and segment hosts checked as well, and protected (DRM) ones are refused. A page
is never "media" because of its HTML: only its public metadata (OpenGraph ``og:video``/
``og:audio``, Twitter player streams, oEmbed) can point at media, which is then validated the
same way. A page with no usable media is offered to the browser as a page opener, with playback
explicitly unverified.

Problems: ``invalid_url``, ``blocked_address``, ``sign_in_required`` (401, a 403 that is not a
signed link, a sign-in form or a redirect to one), ``expired`` (410, a 403 or 404 on a signed or
expiring link), ``drm``, ``unsupported_media``.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from couchloom_media.netguard import looks_signed
from couchloom_media.sniff import Sniffed, detect
from couchloom_protocol.ports import Candidate, FetchResult, Media, Problem, Resolution, SafeFetcher

from . import podcast, youtube
from .fetching import fetch_head
from .page import PageMeta, parse_page

RECOVERY = ("find_in_stremio", "mirror", "close")
LOGIN_PATH = re.compile(r"/(login|signin|sign-in|sign_in|auth|account/login|users/sign_in)\b", re.I)
PAGE_BYTES = 1_048_576


def _status_problem(result: FetchResult, url: str) -> Problem | None:
    status = result.status
    signed = looks_signed(url) or looks_signed(result.final_url or url)
    if status == 401:
        return Problem("sign_in_required", "This needs a sign-in the TV does not have", RECOVERY)
    if status == 410 or (status in (403, 404) and signed):
        return Problem("expired", "This link has expired; get a fresh one on the phone", RECOVERY)
    if status == 403:
        return Problem("sign_in_required", "The site refused the TV; it may need a sign-in", RECOVERY)
    if status == 404:
        return Problem("invalid_url", "Nothing is at this address")
    if status >= 400:
        return Problem("provider_unavailable", "The site reported an error")
    return None


class WebResolver:
    id = "web"
    priority = -100  # everything else claims first

    def __init__(self, fetcher: SafeFetcher):
        self.fetcher = fetcher

    def claims(self, url: str) -> bool:
        try:
            return urlsplit(url).scheme in ("http", "https")
        except ValueError:
            return False

    async def _probe(
        self, url: str, max_bytes: int = PAGE_BYTES
    ) -> tuple[FetchResult, Sniffed | None, Problem | None]:
        blocked = await self.fetcher.check(url)
        if blocked is not None:
            return FetchResult(False, problem=blocked), None, blocked
        result = await fetch_head(self.fetcher, url, max_bytes=max_bytes)
        if not result.ok:
            problem = result.problem or Problem("provider_unavailable", "The site cannot be reached")
            if problem.code == "too_large":
                problem = Problem(
                    "unsupported_media", "The TV could not read the start of this file to check it"
                )
            return result, None, problem
        problem = _status_problem(result, url)
        if problem is not None:
            return result, None, problem
        return result, detect(result.body, result.content_type, result.final_url or url), None

    async def _nested(self, sniffed: Sniffed) -> Problem | None:
        """Every host a manifest points at must pass the same address rules."""
        seen: set[str] = set()
        for nested in sniffed.nested[:200]:
            host = urlsplit(nested).netloc
            if host in seen:
                continue
            seen.add(host)
            problem = await self.fetcher.check(nested)
            if problem is not None:
                return Problem(
                    problem.code,
                    "Part of this stream points into a private network"
                    if problem.code == "blocked_address"
                    else problem.message,
                )
        return None

    async def _media(
        self, url: str, sniffed: Sniffed, result: FetchResult, meta: PageMeta | None = None
    ) -> Resolution:
        if sniffed.drm:
            return Resolution(
                problem=Problem("drm", "This stream is copy-protected; the TV cannot play it", RECOVERY)
            )
        problem = await self._nested(sniffed)
        if problem is not None:
            return Resolution(problem=problem)
        variants = [n for n in sniffed.nested if urlsplit(n).path.endswith((".m3u8", ".m3u"))]
        if sniffed.kind == "hls" and variants:
            # A master playlist: read the first variant too, so live/DRM are known before playing.
            first = variants[0]
            _sub, sub_sniffed, sub_problem = await self._probe(first)
            if sub_problem is not None:
                return Resolution(problem=sub_problem)
            if sub_sniffed and sub_sniffed.kind == "hls":
                if sub_sniffed.drm:
                    return Resolution(problem=Problem("drm", "This stream is copy-protected", RECOVERY))
                problem = await self._nested(sub_sniffed)
                if problem is not None:
                    return Resolution(problem=problem)
                sniffed = Sniffed("hls", sniffed.mime, live=sub_sniffed.live, nested=sniffed.nested)
        host = urlsplit(url).hostname or ""
        title = (meta.title if meta else None) or urlsplit(url).path.rsplit("/", 1)[-1] or host
        media = Media(
            "stream",
            {"url": url},
            title=title[:300],
            subtitle=host,
            source="Website link",
            artwork_url=meta.image if meta and (meta.image or "").startswith("https://") else None,
            live=sniffed.live,
        )
        notes = ("live",) if sniffed.live else ()
        return Resolution(candidates=(Candidate(media, player_ids=("direct", "browser"), notes=notes),))

    async def media_at(self, url: str, max_bytes: int = 65536) -> Resolution:
        """``url`` as audio or video, checked like any shared media address, or the problem."""
        result, sniffed, problem = await self._probe(url, max_bytes)
        if problem is not None:
            return Resolution(problem=problem)
        assert sniffed is not None
        if not (sniffed.playable or sniffed.drm):
            return Resolution(problem=Problem("unsupported_media", "This is not an audio or video file"))
        return await self._media(url, sniffed, result)

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        result, sniffed, problem = await self._probe(url)
        if problem is not None:
            return Resolution(problem=problem)
        assert sniffed is not None
        final = result.final_url or url
        if sniffed.playable or sniffed.drm:
            return await self._media(url, sniffed, result)
        if sniffed.kind != "html" and podcast.looks_like_feed(result.body):
            return await podcast.feed_choices(self.media_at, result.body)
        if sniffed.kind != "html":
            return Resolution(
                problem=Problem("unsupported_media", "The TV cannot play this kind of file", RECOVERY)
            )
        if (result.content_type or "").startswith(("video/", "audio/")):
            return Resolution(
                problem=Problem(
                    "unsupported_media", "This address claims to be a video but is a web page", RECOVERY
                )
            )
        meta = parse_page(result.body, final)
        if LOGIN_PATH.search(urlsplit(final).path) and not LOGIN_PATH.search(urlsplit(url).path):
            return Resolution(problem=Problem("sign_in_required", "This page needs a sign-in", RECOVERY))
        for candidate in meta.videos + meta.audios:
            try:
                link = youtube.parse(candidate)
            except ValueError:
                link = None
            if link is not None and link.video_id:
                media = Media(
                    "youtube_video", {"video_id": link.video_id}, title=meta.title, source="YouTube"
                )
                return Resolution(
                    candidates=(Candidate(media, player_ids=("vacuumtube",), notes=("Found on the page",)),)
                )
            sub, sub_sniffed, sub_problem = await self._probe(candidate)
            if sub_problem is None and sub_sniffed is not None and (sub_sniffed.playable or sub_sniffed.drm):
                resolution = await self._media(candidate, sub_sniffed, sub, meta)
                if resolution.candidates or (resolution.problem and resolution.problem.code == "drm"):
                    return resolution
        if meta.oembed:
            oembed = await self._oembed(meta.oembed)
            if oembed:
                meta.title = meta.title or oembed.get("title")
        if meta.password_field or (meta.sign_in_words and not meta.videos):
            return Resolution(problem=Problem("sign_in_required", "This page needs a sign-in", RECOVERY))
        media = Media(
            "webpage",
            {"url": url},
            title=meta.title or urlsplit(final).hostname,
            subtitle=urlsplit(final).hostname,
            source="Website link",
            artwork_url=meta.image if (meta.image or "").startswith("https://") else None,
        )
        return Resolution(
            candidates=(
                Candidate(
                    media,
                    player_ids=("browser",),
                    notes=("The TV can only open this page; playback is not verified",),
                ),
            )
        )

    async def _oembed(self, oembed: str) -> dict | None:
        result = await self.fetcher.fetch(oembed, max_bytes=65536)
        if not result.ok or result.status != 200:
            return None
        try:
            data = json.loads(result.body)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
