"""What a resource really is, from its first bytes (and its declared type only as a hint).

``detect`` never trusts a file name or a ``Content-Type`` alone: an ``.mp4`` that starts with
``<html`` is a page, and a ``text/plain`` body that starts with ``#EXTM3U`` is HLS. A gzip body is
read as the HLS or DASH manifest it holds (some CDNs, Vimeo's among them, send playlists gzipped
even to a request that asked for no encoding, which FFmpeg reads as well); its first
``GZIP_LIMIT`` bytes only, so a small body cannot expand without bound.
"""

from __future__ import annotations

import re
import zlib
from dataclasses import dataclass, field
from urllib.parse import urljoin

GZIP_LIMIT = 1_048_576
MEDIA_KINDS = ("mp4", "webm", "matroska", "mpegts", "hls", "dash", "audio")
IMAGE_KINDS = ("jpeg", "png", "gif", "webp", "heic", "avif")


@dataclass(frozen=True, slots=True)
class Sniffed:
    kind: str  # mp4 webm matroska hls dash audio html image:<x> unknown
    mime: str | None = None
    drm: bool = False
    live: bool = False
    nested: tuple[str, ...] = ()  # absolute URLs a playlist/manifest refers to
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def playable(self) -> bool:
        return self.kind in MEDIA_KINDS and not self.drm


def _gunzip(body: bytes) -> bytes | None:
    try:
        return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(body, GZIP_LIMIT)
    except zlib.error:
        return None


def detect(body: bytes, content_type: str | None = None, url: str | None = None) -> Sniffed:
    if body[:2] == b"\x1f\x8b":
        inner = _gunzip(body)
        manifest = (b"#EXTM3U", b"<?xml", b"<MPD", b"<mpd")
        if inner is not None and inner.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(manifest):
            return detect(inner, content_type, url)
    head = body[:4096]
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if text.startswith(b"#EXTM3U"):
        return _hls(body, url)
    is_xml = text[:5].lower() == b"<?xml" or text[:4].lower() == b"<mpd"
    if is_xml and (b"<MPD" in body[:65536] or b"<mpd" in body[:65536]):
        return _dash(body, url)
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"mif1", b"msf1", b"hevc"):
            return Sniffed("image:heic", "image/heic")
        if brand == b"avif":
            return Sniffed("image:avif", "image/avif")
        # Protection boxes sit inside moov/trak; their four-letter types are distinctive enough to scan for.
        drm = any(k in body[:262144] for k in (b"pssh", b"encv", b"enca", b"tenc"))
        if brand in (b"M4A ", b"M4B ") or ctype.startswith("audio/"):
            return Sniffed("audio", "audio/mp4", drm=drm)
        return Sniffed("mp4", "video/mp4", drm=drm)
    if head[:4] == b"\x1a\x45\xdf\xa3":
        if b"webm" in head[:64]:
            return Sniffed("audio" if ctype.startswith("audio/") else "webm", "video/webm")
        return Sniffed("matroska", "video/x-matroska")
    if head[:3] == b"ID3" or (
        len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0 and head[1] & 0x06
    ):
        return Sniffed("audio", "audio/mpeg")
    if head[:4] == b"fLaC":
        return Sniffed("audio", "audio/flac")
    if head[:4] == b"OggS":
        return Sniffed("audio", "audio/ogg")
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return Sniffed("audio", "audio/wav")
    if len(head) > 1 and head[0] == 0xFF and head[1] & 0xF6 == 0xF0:
        return Sniffed("audio", "audio/aac")
    if head[:3] == b"\xff\xd8\xff":
        return Sniffed("image:jpeg", "image/jpeg")
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return Sniffed("image:png", "image/png")
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return Sniffed("image:gif", "image/gif")
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return Sniffed("image:webp", "image/webp")
    if head[:1] == b"G" and len(head) > 188 and head[188:189] == b"G":
        return Sniffed("mpegts", "video/mp2t")
    lowered = text[:512].lower()
    if lowered.startswith((b"<!doctype html", b"<html", b"<head", b"<body", b"<meta", b"<!--")) or (
        ctype in ("text/html", "application/xhtml+xml") and b"<" in lowered
    ):
        return Sniffed("html", "text/html")
    return Sniffed("unknown", ctype or None)


_ATTR = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')


def _attrs(line: str) -> dict[str, str]:
    return {k: v.strip('"') for k, v in _ATTR.findall(line.split(":", 1)[1] if ":" in line else "")}


def _hls(body: bytes, url: str | None) -> Sniffed:
    text = body.decode("utf-8", "replace")
    nested: list[str] = []
    drm = False
    live = True
    master = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-ENDLIST") or line.startswith("#EXT-X-PLAYLIST-TYPE:VOD"):
            live = False
        elif line.startswith("#EXT-X-STREAM-INF"):
            master = True
        elif line.startswith(("#EXT-X-KEY", "#EXT-X-SESSION-KEY")):
            attrs = _attrs(line)
            method = attrs.get("METHOD", "")
            keyformat = attrs.get("KEYFORMAT", "identity")
            if method.startswith("SAMPLE-AES") or keyformat not in ("identity", ""):
                drm = True
            if attrs.get("URI") and not attrs["URI"].startswith(("skd:", "data:")):
                nested.append(_abs(url, attrs["URI"]))
        elif line.startswith(("#EXT-X-MEDIA", "#EXT-X-I-FRAME-STREAM-INF", "#EXT-X-MAP")):
            uri = _attrs(line).get("URI")
            if uri:
                nested.append(_abs(url, uri))
        elif not line.startswith("#"):
            nested.append(_abs(url, line))
    if master:
        live = False  # decided by the variant playlists, which the player reads through the proxy
    return Sniffed("hls", "application/vnd.apple.mpegurl", drm=drm, live=live, nested=tuple(nested))


def _dash(body: bytes, url: str | None) -> Sniffed:
    text = body.decode("utf-8", "replace")
    drm = "<ContentProtection" in text  # any protection scheme means encrypted segments
    live = bool(re.search(r'type="dynamic"', text))
    nested = [_abs(url, m) for m in re.findall(r"<BaseURL>([^<]+)</BaseURL>", text)]
    for template in re.findall(r'(?:media|initialization)="([^"]+)"', text):
        if template.startswith(("http://", "https://")):
            nested.append(template.split("$", 1)[0])
    return Sniffed("dash", "application/dash+xml", drm=drm, live=live, nested=tuple(nested))


def _abs(base: str | None, ref: str) -> str:
    return urljoin(base, ref) if base else ref


FILE_EXTENSIONS = {
    "mp4": ".mp4",
    "webm": ".webm",
    "matroska": ".mkv",
    "audio": ".audio",
    "mpegts": ".ts",
    "image:jpeg": ".jpg",
    "image:png": ".png",
    "image:gif": ".gif",
    "image:webp": ".webp",
    "image:heic": ".heic",
    "image:avif": ".avif",
}
IMAGE_EXTENSIONS = tuple(FILE_EXTENSIONS[f"image:{kind}"] for kind in IMAGE_KINDS)
