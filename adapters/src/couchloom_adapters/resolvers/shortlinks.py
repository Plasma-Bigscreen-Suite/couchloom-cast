"""Short share links (``spotify.link``, ``spotify.app.link``, ``imdb.to``, ``boxd.it``, Deezer's) → the
page they lead to, then handled like that page's own link.

The redirect is followed only through the receiver's ``SafeFetcher``: public addresses only,
every hop checked again, at most its redirect limit, no cookies. When the last hop is still a
page of the short-link service, only the target that page itself declares is used (OpenGraph
``og:url``, ``al:web_url``, ``twitter:url``, ``<link rel=canonical>`` or a meta refresh), never
an address guessed from scripts. The target must be another resolver's link; a short link that
leads to another short link is refused rather than followed in a loop.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urljoin, urlsplit

from couchloom_protocol.ports import Problem, Resolution, SafeFetcher

from .fetching import fetch_head
from .page import parse_page

HOSTS = (
    "spotify.link",
    "spotify.app.link",
    "imdb.to",
    "boxd.it",
    "link.deezer.com",
    "deezer.page.link",
    "dzr.page.link",
)
_REFRESH = re.compile(
    r"""<meta[^>]+http-equiv=["']?refresh["']?[^>]+content=["']?\d+\s*;\s*url=([^"'>\s]+)""", re.I
)


def is_short(url: str) -> bool:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and (parts.hostname or "").lower() in HOSTS


class ShortLinkResolver:
    id = "short_link"
    priority = 300  # first: the target decides who resolves it

    def __init__(self, fetcher: SafeFetcher, resolvers: Sequence[Any]):
        self.fetcher = fetcher
        self.resolvers = sorted(resolvers, key=lambda r: -r.priority)

    def claims(self, url: str) -> bool:
        return is_short(url)

    def label(self, url: str) -> str:
        return "short link"

    async def target(self, url: str) -> str | Problem:
        result = await fetch_head(self.fetcher, url, max_bytes=262144)
        if not result.ok:
            return result.problem or Problem("provider_unavailable", "The short link cannot be followed")
        final = result.final_url or url
        if not is_short(final):
            return final
        if result.status != 200:
            return Problem("invalid_url", "This short link leads nowhere")
        meta = parse_page(result.body, final)
        props = meta.props
        refresh = _REFRESH.search(result.body[:262144].decode("utf-8", "replace"))
        declared = (
            props.get("og:url")
            or props.get("al:web_url")
            or props.get("twitter:url")
            or meta.canonical
            or (urljoin(final, refresh[1]) if refresh else None)
        )
        if not declared or is_short(declared) or urlsplit(declared).scheme not in ("http", "https"):
            return Problem("invalid_url", "This short link does not say where it leads")
        return declared

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        target = await self.target(url)
        if isinstance(target, Problem):
            return Resolution(problem=target)
        for resolver in self.resolvers:
            if resolver.claims(target):
                return await resolver.resolve(target, room=room)
        return Resolution(
            problem=Problem("invalid_url", "This short link leads to a page the TV cannot open")
        )
