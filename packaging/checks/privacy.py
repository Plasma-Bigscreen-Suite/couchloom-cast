#!/usr/bin/env python3
"""Privacy check: logs, fixtures and the history schema hold no secrets or private places.

    python packaging/checks/privacy.py                    # protocol/fixtures and the history schema
    python packaging/checks/privacy.py --log castd.log    # also these logs (repeatable)

Looks for: tokens and keys (values of secret-named fields, bearer headers, long random strings),
signed URLs (signature, token or expiry parameters), private paths (home folders, /tmp, /run/user,
file URLs) and real host names (LAN names and addresses; only sample and public service names are
allowed). Fixtures must carry only the documented sample data (AGENTS.md): the room "Living Room
TV", the code 7KQ4-MXD2, the address cast.home.example and the pictures in design/Artwork.
Exit status 1 with one line per finding; standard library only (couchloom_protocol is optional).
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parents[2]

SAMPLE_TV_NAMES = {"Living Room TV"}
SAMPLE_CODES = {"7KQ4-MXD2"}
SAMPLE_ORIGINS = {"https://cast.home.example"}
FIXTURE_SECRET = re.compile(r"^fixture-[a-z0-9-]+$")  # documented fake tokens (protocol/CHANGES.md)
SECRET_KEYS = re.compile(
    r"(?i)(^|_)(token|secret|password|passwd|api_?key|cookie|authorization|csrf|credential)s?$"
)
SIGNED_PARAMS = re.compile(
    r"(?i)^(sig|signature|x-amz-signature|x-amz-credential|x-goog-signature|token|access_token|authsig|"
    r"key|api_key|expires|policy|key-pair-id|hmac|hdnts|se|sp|sv)$"
)
URL = re.compile(r"\b(?:https?|wss?)://[^\s\"'<>\\]+")
PRIVATE_PATH = re.compile(
    r"(?<![\w/])(?:/home/[^/\s\"']+|/Users/[^/\s\"']+|/root|/tmp|/var/tmp|/run/user/\d+|"
    r"/private/var|file://)(?:/[^\s\"']*)?"
)
BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}")
LONG_RANDOM = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-])")
HOST_IN_TEXT = re.compile(
    r"\b(?:[a-z0-9-]+\.)+(?:local|lan|home|internal|localdomain|intranet|corp)(?![\w.-])", re.I
)
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

# Public services a link may name, and the sample and loopback names.
ALLOWED_HOSTS = (
    "example",
    "example.com",
    "example.org",
    "example.net",
    "localhost",
    "youtube.com",
    "youtu.be",
    "music.youtube.com",
    "music.apple.com",
    "open.spotify.com",
    "letterboxd.com",
    "trakt.tv",
    "imdb.com",
    "themoviedb.org",
    "strem.io",
    "stremio.com",
    "icloud.com",
    # services whose shared links the receiver resolves (protocol/fixtures/share/payloads.json)
    "netflix.com",
    "disneyplus.com",
    "primevideo.com",
    "amazon.com",
    "apple.com",
    "max.com",
    "hulu.com",
    "justwatch.com",
    "rottentomatoes.com",
    "twitch.tv",
    "vimeo.com",
    "spotify.link",
    "spotify.app.link",
    "boxd.it",
    "imdb.to",
    "deezer.com",
    "tidal.com",
    "pca.st",
    "pocketcasts.com",
    "overcast.fm",
    "github.com",
    "couchloom-cast.local",  # the receiver's own placeholder before an address is set
)
ALLOWED_ADDRESSES = ("127.0.0.1", "0.0.0.0")
# Ids that look random by design and are not secrets: pins (public), hashes of artwork, UUIDs.
NOT_SECRET_KEYS = re.compile(r"(?i)^(pin|fp|sha256|signer_sha256|id|.*_id|revision|etag|thumb|artwork|qr)$")


@dataclass(frozen=True)
class Finding:
    where: str
    what: str

    def __str__(self) -> str:
        return f"{self.where}: {self.what}"


def host_allowed(host: str) -> bool:
    host = host.lower().rstrip(".")
    if host in ALLOWED_ADDRESSES:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)
    return address.is_loopback or (address.is_global and str(address).startswith("93.184.216."))


def scan_text(text: str, where: str, *, lan_addresses: bool = True) -> list[Finding]:
    """A log or any text: signed URLs, private paths, LAN names and addresses, bearer tokens.

    ``lan_addresses=False`` for fixtures: an SDP answer must carry a LAN address, and a generic one
    in a fixture says nothing about anyone; in a log it is the owner's real network."""
    found: list[Finding] = []
    for match in URL.finditer(text):
        url = match.group(0).rstrip(".,;)")
        parts = urlsplit(url)
        if parts.hostname and not host_allowed(parts.hostname):
            found.append(Finding(where, f"real host name in a URL: {parts.hostname}"))
        signed = [k for k, _ in parse_qsl(parts.query, keep_blank_values=True) if SIGNED_PARAMS.match(k)]
        if signed or "/api/camera_proxy" in parts.path:
            found.append(Finding(where, f"signed URL (parameters {', '.join(signed) or 'camera proxy'})"))
        if parts.username or parts.password:
            found.append(Finding(where, "URL with credentials"))
    for match in PRIVATE_PATH.finditer(text):
        found.append(Finding(where, f"private path: {match.group(0)[:60]}"))
    for _match in BEARER.finditer(text):
        found.append(Finding(where, "bearer token"))
    for match in HOST_IN_TEXT.finditer(text):
        if not host_allowed(match.group(0)):
            found.append(Finding(where, f"LAN host name: {match.group(0)}"))
    for match in IPV4.finditer(text) if lan_addresses else ():
        try:
            address = ipaddress.ip_address(match.group(0))
        except ValueError:
            continue
        if address.is_private and not address.is_loopback and str(address) not in ALLOWED_ADDRESSES:
            found.append(Finding(where, f"LAN address: {address}"))
    return found


def walk(value, path: str = "$") -> Iterator[tuple[str, str, object]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield path, str(key), item
            yield from walk(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from walk(item, f"{path}[{index}]")


def scan_json(data, where: str) -> list[Finding]:
    found = scan_text(json.dumps(data, ensure_ascii=False), where, lan_addresses=False)
    for path, key, value in walk(data):
        if not isinstance(value, str) or not value:
            continue
        here = f"{where} {path}.{key}"
        if SECRET_KEYS.search(key) and not FIXTURE_SECRET.match(value):
            found.append(
                Finding(here, "secret-named field with a value that is not a documented fixture token")
            )
        elif (
            not NOT_SECRET_KEYS.match(key)
            and LONG_RANDOM.fullmatch(value)
            and not FIXTURE_SECRET.match(value)
        ):
            found.append(Finding(here, "long random-looking string (a token?)"))
    return found


def check_samples(data, where: str, artwork: set[str]) -> list[Finding]:
    """Fixtures carry only the documented sample data."""
    found = []
    for path, key, value in walk(data):
        here = f"{where} {path}.{key}"
        if key == "tv" and isinstance(value, dict) and value.get("name") not in SAMPLE_TV_NAMES | {None}:
            found.append(Finding(here, f"TV name is not sample data: {value.get('name')!r}"))
        if key in ("tv.name", "tv_name") and value not in SAMPLE_TV_NAMES | {None}:
            found.append(Finding(here, f"TV name is not sample data: {value!r}"))
        code = isinstance(value, str) and re.fullmatch(r"[0-9A-Z]{4}-[0-9A-Z]{4}", value)
        if key == "code" and code and value not in SAMPLE_CODES:
            found.append(Finding(here, f"pairing code is not the sample code: {value}"))
        if key in ("browser.origin", "browser_origin", "origin") and value not in SAMPLE_ORIGINS | {None}:
            found.append(Finding(here, f"browser address is not the sample one: {value!r}"))
        if isinstance(value, str) and value.startswith("fixture:") and value[8:] not in artwork:
            found.append(Finding(here, f"picture not in design/Artwork: {value[8:]}"))
    return found


def check_history_schema() -> list[Finding]:
    """The history row keeps no token, cookie, path or position of a person's file."""
    try:
        sys.path.insert(0, str(ROOT / "protocol" / "src"))
        from couchloom_protocol import schemas
    except ImportError:
        return [Finding("history schema", "couchloom_protocol not importable; not checked")]
    row = schemas.HISTORY_ROW
    keys = set(row.required) | set(row.optional)
    banned = {k for k in keys if re.search(r"(?i)token|secret|cookie|password|path|file|signed|sig", k)}
    return [Finding("history schema", f"history rows may carry {k}") for k in sorted(banned)]


def check(fixtures: Path, logs: list[Path]) -> list[Finding]:
    folder = ROOT / "design" / "Artwork"
    if not folder.is_dir():  # a partial checkout: say so once, rather than once per picture
        return [Finding("design/Artwork", "missing: the sample pictures cannot be checked")]
    artwork = {p.name for p in folder.glob("*")}
    found: list[Finding] = []
    for path in sorted(fixtures.rglob("*.json")):
        where = str(path.relative_to(fixtures.parent))
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            found.append(Finding(where, f"unreadable: {error}"))
            continue
        found += scan_json(data, where)
        found += check_samples(data, where, artwork)
    for log in logs:
        found += scan_text(log.read_text(encoding="utf-8", errors="replace"), str(log.name))
    found += check_history_schema()
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fixtures", type=Path, default=ROOT / "protocol" / "fixtures")
    parser.add_argument("--log", type=Path, action="append", default=[])
    args = parser.parse_args(argv)
    findings = [f for f in check(args.fixtures, args.log) if "not checked" not in f.what]
    for finding in findings:
        print(finding)
    print(
        f"{len(findings)} finding(s)"
        if findings
        else "No secrets, signed URLs, private paths or real host names."
    )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
