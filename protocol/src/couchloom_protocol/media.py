"""Typed media references (CONTRACT.md §5): what may be stored in ``Media.ref`` for each type.

A ref is small, typed and safe to persist: never a signed URL, a token or a local path. Every
function here is pure; the receiver validates every ref it accepts from a client or a plugin.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from .ports import MEDIA_TYPES, Media

__all__ = [
    "MediaError",
    "is_signed_url",
    "media_from_wire",
    "media_key",
    "media_to_wire",
    "url_problem",
    "validate_media",
    "validate_ref",
]

MAX_URL = 2048
MAX_TEXT = 300

_YT_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_YT_LIST = re.compile(r"[A-Za-z0-9_-]{2,64}")
_IMDB = re.compile(r"tt\d{5,10}")
_STREMIO_ID = re.compile(r"[A-Za-z0-9:._-]{1,96}")
_PROVIDER = re.compile(r"[a-z0-9_-]{1,32}")
_ASSET = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SIGNED_KEYS = re.compile(
    r"^(sig|signature|token|access_token|auth|key|expires|exp|policy|x-amz-.*|x-goog-.*|se|sp|sv|sr|st|hmac)$",
    re.IGNORECASE,
)


class MediaError(ValueError):
    """A ref or media object that does not match its type."""


def url_problem(url: object) -> str | None:
    """Why ``url`` may not be used, or None. Syntax only; the SafeFetcher checks addresses."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL:
        return "A link of at most 2048 characters is required"
    if _CONTROL.search(url) or " " in url:
        return "The link contains spaces or control characters"
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "The link is not a valid web address"
    if parts.scheme not in ("http", "https"):
        return "Only http and https links are supported"
    if not parts.hostname:
        return "The link has no host"
    if parts.username is not None or parts.password is not None:
        return "Links with a user name or password are not accepted"
    if port is not None and not 0 < port < 65536:
        return "The link has an invalid port"
    return None


def is_signed_url(url: str) -> bool:
    """True when the URL looks signed or tokenized, so it must not be persisted."""
    try:
        query = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    except ValueError:
        return True
    return any(_SIGNED_KEYS.match(k) for k, _ in query)


def _text(
    ref: Mapping[str, Any], key: str, pattern: re.Pattern[str] | None = None, *, required=True
) -> str | None:
    value = ref.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value or len(value) > MAX_TEXT or _CONTROL.search(value):
        raise MediaError(f"ref.{key} must be a short string")
    if pattern is not None and not pattern.fullmatch(value):
        raise MediaError(f"ref.{key} has an invalid format")
    return value


def _int(ref: Mapping[str, Any], key: str, low: int, high: int) -> int | None:
    value = ref.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise MediaError(f"ref.{key} must be an integer from {low} to {high}")
    return value


def _url(ref: Mapping[str, Any]) -> str:
    url = ref.get("url")
    problem = url_problem(url)
    if problem:
        raise MediaError(problem)
    return url  # type: ignore[return-value]


def _title_id(ref: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    imdb = _text(ref, "imdb_id", _IMDB, required=False)
    stremio = _text(ref, "stremio_id", _STREMIO_ID, required=False)
    if imdb is None and stremio is None:
        raise MediaError("ref needs imdb_id or stremio_id")
    if imdb:
        out["imdb_id"] = imdb
    if stremio:
        out["stremio_id"] = stremio
    return out


def _asset_ids(ref: Mapping[str, Any]) -> list[str]:
    ids = ref.get("asset_ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 500:
        raise MediaError("ref.asset_ids must list 1 to 500 assets")
    if not all(isinstance(a, str) and _ASSET.fullmatch(a) for a in ids):
        raise MediaError("ref.asset_ids has an invalid id")
    if len(set(ids)) != len(ids):
        raise MediaError("ref.asset_ids repeats an asset")
    return list(ids)


def validate_ref(media_type: str, ref: object) -> dict[str, Any]:
    """Return a normalized copy of ``ref`` for ``media_type`` or raise ``MediaError``.

    Unknown keys are refused so nothing unexpected (a signed URL, a path) is ever persisted.
    """
    if media_type not in MEDIA_TYPES:
        raise MediaError("Unknown media type")
    if not isinstance(ref, Mapping):
        raise MediaError("ref must be an object")
    allowed: tuple[str, ...]
    out: dict[str, Any]
    if media_type in ("youtube_video", "youtube_live"):
        allowed = ("video_id", "playlist_id", "index")
        out = {"video_id": _text(ref, "video_id", _YT_ID)}
        if (p := _text(ref, "playlist_id", _YT_LIST, required=False)) is not None:
            out["playlist_id"] = p
        if (i := _int(ref, "index", 0, 5000)) is not None:
            out["index"] = i
    elif media_type == "youtube_playlist":
        allowed = ("playlist_id", "video_id", "index")
        out = {"playlist_id": _text(ref, "playlist_id", _YT_LIST)}
        if (v := _text(ref, "video_id", _YT_ID, required=False)) is not None:
            out["video_id"] = v
        if (i := _int(ref, "index", 0, 5000)) is not None:
            out["index"] = i
    elif media_type in ("movie", "series"):
        allowed = ("imdb_id", "stremio_id")
        out = _title_id(ref)
    elif media_type == "episode":
        allowed = ("series_id", "video_id", "season", "episode")
        out = {
            "series_id": _text(ref, "series_id", _STREMIO_ID),
            "video_id": _text(ref, "video_id", _STREMIO_ID),
        }
        for key in ("season", "episode"):
            if (n := _int(ref, key, 0, 10000)) is not None:
                out[key] = n
    elif media_type in ("music_track", "music_album", "music_playlist"):
        allowed = ("provider", "item_id", "uri")
        out = {"provider": _text(ref, "provider", _PROVIDER), "item_id": _text(ref, "item_id")}
        if (uri := _text(ref, "uri", required=False)) is not None:
            out["uri"] = uri
    elif media_type == "music_search":
        allowed = ("query",)
        query = _text(ref, "query") or ""
        if not query.strip():
            raise MediaError("ref.query must have words to search for")
        out = {"query": query.strip()}
    elif media_type == "immich_assets":
        allowed = ("asset_ids", "start_index")
        ids = _asset_ids(ref)
        out = {"asset_ids": ids}
        if (i := _int(ref, "start_index", 0, len(ids) - 1)) is not None:
            out["start_index"] = i
    elif media_type == "immich_album":
        # asset_ids (added 2026-12-21): a partial selection from the album, which never goes live
        allowed = ("album_id", "start_index", "live", "asset_ids")
        out = {"album_id": _text(ref, "album_id", _ASSET)}
        if ref.get("asset_ids") is not None:
            out["asset_ids"] = _asset_ids(ref)
            if ref.get("live"):
                raise MediaError("Only a whole album can follow new photos")
        if (i := _int(ref, "start_index", 0, 100000)) is not None:
            out["start_index"] = i
        live = ref.get("live")
        if live is not None:
            if not isinstance(live, bool):
                raise MediaError("ref.live must be true or false")
            out["live"] = live
    elif media_type == "file":
        allowed = ("transfer_id",)
        out = {"transfer_id": _text(ref, "transfer_id", _ASSET)}
    elif media_type in ("stream", "webpage"):
        allowed = ("url", "format")
        out = {"url": _url(ref)}
        fmt = ref.get("format")
        if fmt is not None:
            if fmt not in ("mp4", "webm", "hls", "dash", "audio"):
                raise MediaError("ref.format is not supported")
            out["format"] = fmt
    else:  # mirror
        allowed = ("mirror_id",)
        out = {"mirror_id": _text(ref, "mirror_id", _ASSET)}
    extra = set(ref) - set(allowed)
    if extra:
        raise MediaError("ref has unknown keys: " + ", ".join(sorted(extra)))
    return out


def media_key(media_type: str, ref: Mapping[str, Any]) -> str:
    """The item key an adapter reports for this ref (``PlaybackState.item_key``)."""
    if media_type in ("youtube_video", "youtube_live"):
        return str(ref["video_id"])
    if media_type == "youtube_playlist":
        return str(ref.get("video_id") or ref["playlist_id"])
    if media_type in ("movie", "series"):
        return str(ref.get("imdb_id") or ref.get("stremio_id"))
    if media_type == "episode":
        return str(ref["video_id"])
    if media_type == "music_search":
        return str(ref["query"])
    if media_type.startswith("music_"):
        return str(ref.get("uri") or f"{ref['provider']}:{ref['item_id']}")
    if media_type == "immich_assets":
        return ",".join(ref["asset_ids"])
    if media_type == "immich_album":
        return str(ref["album_id"])
    if media_type == "file":
        return str(ref["transfer_id"])
    if media_type in ("stream", "webpage"):
        return str(ref["url"])
    return str(ref.get("mirror_id"))


def _opt_text(value: object, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_TEXT or _CONTROL.search(value):
        raise MediaError(f"{name} must be a short string")
    return value


def validate_media(data: object) -> dict[str, Any]:
    """Validate a wire Media object (``artwork`` is the receiver's opaque path or null)."""
    if not isinstance(data, Mapping):
        raise MediaError("media must be an object")
    allowed = {"type", "ref", "title", "subtitle", "source", "artwork", "duration", "live"}
    extra = set(data) - allowed
    if extra:
        raise MediaError("media has unknown keys: " + ", ".join(sorted(extra)))
    media_type = data.get("type")
    if not isinstance(media_type, str):
        raise MediaError("media.type is required")
    out: dict[str, Any] = {"type": media_type, "ref": validate_ref(media_type, data.get("ref"))}
    for key in ("title", "subtitle", "source", "artwork"):
        out[key] = _opt_text(data.get(key), "media." + key)
    duration = data.get("duration")
    if duration is not None and (
        isinstance(duration, bool) or not isinstance(duration, int | float) or not 0 <= duration < 1e7
    ):
        raise MediaError("media.duration must be seconds or null")
    out["duration"] = float(duration) if duration is not None else None
    live = data.get("live", False)
    if not isinstance(live, bool):
        raise MediaError("media.live must be true or false")
    out["live"] = live
    return out


def media_to_wire(media: Media, artwork: str | None = None) -> dict[str, Any]:
    """Wire form of a port ``Media``; ``artwork`` is the receiver-served opaque path."""
    return {
        "type": media.type,
        "ref": dict(media.ref),
        "title": media.title,
        "subtitle": media.subtitle,
        "source": media.source,
        "artwork": artwork,
        "duration": media.duration,
        "live": media.live,
    }


def media_from_wire(data: Mapping[str, Any], artwork_url: str | None = None) -> Media:
    """Port ``Media`` from a validated wire object."""
    checked = validate_media(data)
    return Media(
        type=checked["type"],
        ref=checked["ref"],
        title=checked["title"],
        subtitle=checked["subtitle"],
        source=checked["source"],
        artwork_url=artwork_url,
        duration=checked["duration"],
        live=checked["live"],
    )
