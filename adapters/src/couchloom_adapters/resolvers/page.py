"""Public page metadata: OpenGraph, Twitter cards, JSON-LD, oEmbed discovery and sign-in detection."""

from __future__ import annotations

import contextlib
import html
import json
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
    canonical: str | None = None
    linked_data: list[dict] = field(default_factory=list)
    audio_sources: list[str] = field(default_factory=list)
    imdb_ids: list[str] = field(default_factory=list)
    feeds: list[str] = field(default_factory=list)


class _Parser(HTMLParser):
    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.meta = PageMeta()
        self._in_title = False
        self._title: list[str] = []
        self._in_ld = False
        self._ld: list[str] = []
        self._in_audio = False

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
        elif tag == "link" and "alternate" in a.get("rel", "").lower() and "rss+xml" in a.get("type", ""):
            if a.get("href"):
                self.meta.feeds.append(urljoin(self.base, a["href"]))
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split() and a.get("href"):
            self.meta.canonical = self.meta.canonical or urljoin(self.base, a["href"])
        elif tag == "input" and a.get("type", "").lower() == "password":
            self.meta.password_field = True
        elif tag == "title":
            self._in_title = True
        elif tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._in_ld = True
            self._ld.append("")
        elif tag == "audio":
            self._in_audio = True
            if a.get("src"):
                self.meta.audio_sources.append(urljoin(self.base, a["src"]))
        elif tag == "source" and self._in_audio and a.get("src"):
            self.meta.audio_sources.append(urljoin(self.base, a["src"]))
        elif tag == "a" and a.get("href"):
            found = IMDB_LINK.search(a["href"])
            if found:
                self.meta.imdb_ids.append(found[1])

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag == "script":
            self._in_ld = False
        elif tag == "audio":
            self._in_audio = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title.append(data)
        elif self._in_ld:
            self._ld[-1] += data


IMDB_LINK = re.compile(r"^(?:https?:)?//(?:www\.|m\.)?imdb\.com/title/(tt\d{5,10})(?:[/?#]|$)", re.I)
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
    for block in parser._ld[:20]:
        with contextlib.suppress(ValueError, RecursionError):
            meta.linked_data.extend(_ld_objects(json.loads(block)))
    meta.sign_in_words = bool(SIGN_IN.search("".join(parser._title) + " " + (meta.title or "")))
    return meta


def _ld_objects(data: object, depth: int = 0) -> list[dict]:
    """Every JSON-LD object of a block: top level, arrays and ``@graph`` (bounded)."""
    if depth > 3:
        return []
    if isinstance(data, list):
        return [o for item in data[:50] for o in _ld_objects(item, depth + 1)]
    if not isinstance(data, dict):
        return []
    found = [data]
    if isinstance(data.get("@graph"), list):
        found += _ld_objects(data["@graph"], depth + 1)
    return found


def ld_types(obj: dict) -> set[str]:
    kind = obj.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return {k.rsplit("/", 1)[-1] for k in kinds if isinstance(k, str)}


def one_imdb_id(meta: PageMeta) -> str | None:
    """The IMDb title id the page states, only when it states exactly one: JSON-LD ``sameAs`` /
    ``url`` values and links to an IMDb title page. A page that links several titles (lists,
    recommendations) states none."""
    ids = set(meta.imdb_ids)
    for obj in meta.linked_data:
        same = obj.get("sameAs")
        for value in same if isinstance(same, list) else [same]:
            if isinstance(value, str):
                found = IMDB_LINK.search(value)
                if found:
                    ids.add(found[1])
    return ids.pop() if len(ids) == 1 else None
