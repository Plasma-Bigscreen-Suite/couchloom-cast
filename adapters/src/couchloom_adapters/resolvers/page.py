"""Public page metadata: OpenGraph, Twitter cards, oEmbed discovery and sign-in detection."""

from __future__ import annotations

import contextlib
import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin


@dataclass
class PageMeta:
    title: str | None = None
    description: str | None = None
    image: str | None = None
    og_type: str | None = None
    videos: list[str] = field(default_factory=list)
    audios: list[str] = field(default_factory=list)
    oembed: str | None = None
    props: dict[str, str] = field(default_factory=dict)
    password_field: bool = False
    sign_in_words: bool = False
    year: int | None = None


class _Parser(HTMLParser):
    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.meta = PageMeta()
        self._in_title = False
        self._title: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            value = html.unescape(a.get("content", "")).strip()
            if not key or not value:
                return
            self.meta.props.setdefault(key, value[:2048])
            if key in ("og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"):
                self.meta.videos.append(urljoin(self.base, value))
            elif key in ("og:audio", "og:audio:url", "og:audio:secure_url"):
                self.meta.audios.append(urljoin(self.base, value))
        elif tag == "link" and "alternate" in a.get("rel", "").lower() and "json+oembed" in a.get("type", ""):
            self.meta.oembed = urljoin(self.base, a.get("href", ""))
        elif tag == "input" and a.get("type", "").lower() == "password":
            self.meta.password_field = True
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title.append(data)


SIGN_IN = re.compile(r"\b(sign in|log in|login|sign-in|subscribe to watch|members only)\b", re.I)


def parse_page(body: bytes, base: str) -> PageMeta:
    text = body.decode("utf-8", "replace")
    parser = _Parser(base)
    with contextlib.suppress(Exception):  # a broken page still yields what was read so far
        parser.feed(text[:1_000_000])
    meta = parser.meta
    props = meta.props
    meta.title = props.get("og:title") or props.get("twitter:title") or "".join(parser._title).strip() or None
    if meta.title:
        meta.title = meta.title[:300]
    meta.description = props.get("og:description") or props.get("description")
    meta.image = props.get("og:image") or props.get("twitter:image")
    meta.og_type = props.get("og:type")
    for key in ("video:release_date", "music:release_date", "og:video:release_date"):
        found = re.match(r"(\d{4})", props.get(key, ""))
        if found:
            meta.year = int(found[1])
            break
    meta.sign_in_words = bool(SIGN_IN.search("".join(parser._title) + " " + (meta.title or "")))
    return meta
