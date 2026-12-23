"""Twitch and Vimeo streams found by yt-dlp, for the video player.

yt-dlp is used for exactly two sites and nothing else:

- **Allow-listed links only.** ``video_sites.parse`` recognises the link; yt-dlp is then given an
  address rebuilt from the parsed id on the site's canonical host (``source_url``), never the
  shared text, and is restricted to the extractors in ``EXTRACTORS`` (``--use-extractors``), so
  it can neither fall back to its generic page reader nor hand over to another site's extractor.
  YouTube stays with VacuumTube; any other page stays with the web resolver.
- **Metadata only.** ``--dump-single-json``: no download, no cookies or ``.netrc``, no account,
  no configuration files (``--ignore-config``; the only options read are the ones we send on
  stdin), no plugins, no JavaScript runtimes or remote components, ``--xff never`` (no
  geo-bypass), its cache in the app's own cache folder, a minimal environment.
- **Its own process.** ``TIMEOUT`` covers everything: waiting for one of the ``PARALLEL`` places,
  the run (a hung extractor is killed with its whole process group) and the checks of the stream.
  Output beyond ``MAX_OUTPUT`` is refused.
- **Public addresses only.** Every request yt-dlp makes goes through the direct player's
  filtering proxy (``couchloom_media.proxy``; ``--proxy`` sent on stdin, so its credential is
  never on a command line), which resolves each host itself and refuses non-public addresses.
  The stream address it returns is then checked exactly like any shared media address
  (``WebResolver.media_at``: the address rules on every hop, the actual first bytes sniffed,
  HLS/DASH nested hosts checked, protected streams refused) before it is offered, and mpv
  fetches it through the same proxy.
- **Never persisted.** Stream addresses are signed and expire: the ``Media`` keeps the page's
  address, and the stream is found again when the item is opened (a stream found while
  resolving is reused for ``KEEP`` seconds, in memory only). Logs carry the site, the kind of
  link and the outcome, never an address or a title.

Format choice: the HLS master playlist when there is one (live Twitch is always HLS), else the
best single MP4 with sound and picture of at most 1080 lines.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import os
import re
import shlex
import signal
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from couchloom_protocol.ports import Problem, Resolution

LOG = logging.getLogger("couchloom_adapters")

EXTRACTORS = ("twitch:stream", "twitch:vod", "twitch:clips", "vimeo")
LABELS = {"twitch": "Twitch", "vimeo": "Vimeo"}
TIMEOUT = 12.0  # the receiver gives a resolver 20 s, and the page fallback needs some of it
MAX_OUTPUT = 4 * 1024 * 1024
MAX_ERROR = 16384
PARALLEL = 2
KEEP = 120.0
MAX_HEIGHT = 1080
_CHANNEL = re.compile(r"[A-Za-z0-9_]{3,25}")
_CLIP = re.compile(r"[A-Za-z0-9_-]{4,100}")
_HASH = re.compile(r"[0-9a-f]{6,20}")
_STAMP = re.compile(r" \d{4}-\d\d-\d\d \d\d:\d\d$")
_PREFIX = re.compile(r"\[[a-z0-9:_+-]+\] \S+: ")  # "[twitch:stream] <channel>: ": a name is no reason


class SiteLink(Protocol):
    site: str
    kind: str
    item_id: str
    page: str
    hash: str | None


@dataclass(frozen=True)
class Stream:
    url: str  # signed and short-lived: memory only, never logged or stored
    kind: str  # hls | mp4
    title: str | None = None
    uploader: str | None = None
    thumbnail: str | None = None
    duration: float | None = None
    live: bool = False


@dataclass(frozen=True)
class Failure:
    reason: str
    code: str  # the contract's problem code
    message: str

    def problem(self) -> Problem:
        return Problem(self.code, self.message)


@dataclass(frozen=True)
class Run:
    code: int | None  # None: it did not finish in time
    out: bytes = b""
    err: bytes = b""
    too_large: bool = False


Runner = Callable[[Sequence[str], bytes, Mapping[str, str], float, int], Awaitable[Run]]


def source_url(link: SiteLink) -> str | None:
    """The address yt-dlp is given, rebuilt from the parsed id on the site's own host."""
    if link.site == "twitch":
        if link.kind == "channel" and _CHANNEL.fullmatch(link.item_id):
            return f"https://www.twitch.tv/{link.item_id.lower()}"
        if link.kind == "video" and link.item_id.isascii() and link.item_id.isdigit():
            return f"https://www.twitch.tv/videos/{link.item_id}"
        if link.kind == "clip" and _CLIP.fullmatch(link.item_id):
            return f"https://clips.twitch.tv/{link.item_id}"
        return None
    if link.site == "vimeo" and link.item_id.isascii() and link.item_id.isdigit():
        if link.hash is not None and not _HASH.fullmatch(link.hash):
            return None
        # Vimeo's own embeddable player: its page carries the stream for visitors without an
        # account, where yt-dlp's API route for vimeo.com/<id> needs a sign-in.
        return f"https://player.vimeo.com/video/{link.item_id}" + (f"?h={link.hash}" if link.hash else "")
    return None


def arguments(command: Sequence[str], url: str, cache: Path) -> list[str]:
    return [
        *command,
        "--ignore-config",
        "--config-locations",
        "-",  # stdin: the proxy, so its credential is not on the command line
        "--no-plugin-dirs",
        "--no-js-runtimes",
        "--no-remote-components",
        "--use-extractors",
        ",".join(EXTRACTORS),
        "--no-cookies",
        "--no-cookies-from-browser",
        "--cache-dir",
        str(cache),
        "--xff",
        "never",
        "--no-playlist",
        "--no-warnings",
        "--no-progress",
        "--socket-timeout",
        "8",
        "--extractor-retries",
        "0",
        "--dump-single-json",
        "--",
        url,
    ]


def environment(cache: Path, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Only what Python needs to start; home and configuration point into the app's cache."""
    base = os.environ if base is None else base
    keep = ("PATH", "PYTHONPATH", "LANG", "LC_ALL", "LC_CTYPE")
    env = {k: v for k, v in base.items() if k in keep or k.startswith("COVERAGE_")}
    env.update(
        HOME=str(cache),
        XDG_CACHE_HOME=str(cache),
        XDG_CONFIG_HOME=str(cache / "config"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONIOENCODING="utf-8",
    )
    return env


async def _drain(stream: asyncio.StreamReader, limit: int) -> tuple[bytes, bool]:
    """Up to ``limit`` bytes; True when there was more (the rest is not kept)."""
    data = bytearray()
    while chunk := await stream.read(65536):
        if len(data) + len(chunk) > limit:
            data.extend(chunk[: limit - len(data)])
            return bytes(data), True
        data.extend(chunk)
    return bytes(data), False


def _kill(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


async def run_process(
    argv: Sequence[str], stdin: bytes, env: Mapping[str, str], timeout: float, limit: int
) -> Run:
    """``argv`` in a new session; killed with its whole group on timeout or oversized output."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=dict(env),
        start_new_session=True,
    )
    assert proc.stdin and proc.stdout and proc.stderr
    errors = asyncio.ensure_future(_drain(proc.stderr, MAX_ERROR))
    try:
        async with asyncio.timeout(timeout):
            proc.stdin.write(stdin)
            with contextlib.suppress(ConnectionError):
                await proc.stdin.drain()
            proc.stdin.close()
            out, over = await _drain(proc.stdout, limit)
            if over:
                return Run(None, too_large=True)
            err, _ = await errors
            return Run(await proc.wait(), out, err)
    except TimeoutError:
        return Run(None)
    finally:
        errors.cancel()
        if proc.returncode is None:
            _kill(proc)
            await proc.wait()


# -- reading yt-dlp's answer ------------------------------------------------------------------------
def _text(value: Any) -> str | None:
    return value.strip()[:300] or None if isinstance(value, str) else None


def _title(info: Mapping[str, Any], live: bool) -> str | None:
    """The title; for a live channel what the streamer called it. yt-dlp gives those as
    "<channel> (live) <date and time>" with the streamer's own title as the description."""
    title = _text(info.get("title"))
    if not live or title is None:
        return title
    plain = _STAMP.sub("", title)
    if plain.endswith(" (live)"):
        return _text(info.get("description")) or plain.removesuffix(" (live)")
    return plain


def _web(value: Any, schemes: tuple[str, ...] = ("https://", "http://")) -> str | None:
    return value if isinstance(value, str) and value.startswith(schemes) and len(value) <= 8192 else None


def _has(codec: Any) -> bool:
    return codec != "none"


def choose(info: Mapping[str, Any]) -> tuple[str, str] | None:
    """(address, kind): the HLS master playlist, else the best MP4 with sound and picture ≤1080."""
    formats = [f for f in info.get("formats") or () if isinstance(f, Mapping) and not f.get("has_drm")]
    for f in formats:
        protocol = str(f.get("protocol") or "")
        master = _web(f.get("manifest_url"))
        if protocol.startswith("m3u8") and master:
            return master, "hls"
    files = []
    for f in formats:
        url, height = _web(f.get("url")), f.get("height")
        if url is None or str(f.get("protocol") or "https") not in ("https", "http"):
            continue
        if f.get("ext") != "mp4" or not (_has(f.get("vcodec")) and _has(f.get("acodec"))):
            continue
        height = height if isinstance(height, int) and not isinstance(height, bool) else 0
        if height <= MAX_HEIGHT:
            rate = f.get("tbr") if isinstance(f.get("tbr"), int | float) else 0
            files.append((height, rate, url))
    if files:
        return max(files)[2], "mp4"
    return None


# What yt-dlp's error says, matched in order: (reason, problem code, message for "{site}").
RULES: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    ("offline", "no_match", ("not currently live",), "This {site} channel is offline"),
    ("subscribers", "sign_in_required", ("subscriber",), "{site} keeps this video for subscribers"),
    (
        "age",
        "sign_in_required",
        ("age-restricted", "age restricted", "confirm your age", "mature content"),
        "{site} asks to confirm age for this video",
    ),
    (
        "geo",
        "provider_unavailable",
        ("geo restriction", "not available from your location", "not available in your country"),
        "{site} does not offer this video in this country",
    ),
    (
        "embed_only",
        "sign_in_required",
        ("embed-only", "embedding url"),
        "{site} plays this video only on the page that embeds it",
    ),
    (
        "sign_in",
        "sign_in_required",
        ("logged", "log in", "login", "sign in", "registered users", "password", "private", "authentication"),
        "{site} needs sign-in for this video",
    ),
    (
        "blocked",
        "blocked_address",
        ("tunnel connection failed: 403",),
        "{site} sent the TV to an address it may not use",
    ),
    (
        "refused",
        "provider_unavailable",
        ("http error 403", "http error 429", "http error 5", "tls fingerprint"),
        "{site} refused the TV's request; try again later",
    ),
    (
        "gone",
        "no_match",
        ("does not exist", "not found", "no longer available", "unavailable", "http error 404"),
        "{site} has nothing at this link any more",
    ),
)


def classify(err: bytes, site: str) -> Failure:
    label = LABELS.get(site, site)
    text = _PREFIX.sub("", err.decode("utf-8", "replace").lower())
    for reason, code, words, message in RULES:
        if any(w in text for w in words):
            return Failure(reason, code, message.format(site=label))
    return Failure(
        "broken",
        "provider_unavailable",
        f"{label} could not be read; the site may have changed, and an update of Couchloom Cast may fix it",
    )


def read(run: Run, site: str) -> Stream | Failure:
    label = LABELS.get(site, site)
    if run.too_large:
        return Failure("too_large", "provider_unavailable", f"{label} answered with far too much data")
    if run.code is None:
        return Failure("timeout", "provider_unavailable", f"{label} took too long to answer")
    try:
        info = json.loads(run.out) if run.code == 0 else None
    except ValueError:
        info = None
    if not isinstance(info, dict):
        return classify(run.err, site)
    if info.get("_type") not in (None, "video"):
        return Failure("unsupported", "unsupported_media", f"This {label} link is not a single video")
    picked = choose(info)
    if picked is None:
        if any(isinstance(f, Mapping) and f.get("has_drm") for f in info.get("formats") or ()):
            return Failure("drm", "drm", f"This {label} video is copy-protected; the TV cannot play it")
        return Failure("no_format", "unsupported_media", f"{label} offers no format the TV can play")
    duration = info.get("duration")
    live = info.get("is_live") is True or info.get("live_status") == "is_live"
    return Stream(
        url=picked[0],
        kind=picked[1],
        title=_title(info, live),
        uploader=_text(info.get("uploader")) or _text(info.get("channel")),
        thumbnail=_web(info.get("thumbnail"), ("https://",)),
        duration=float(duration)
        if isinstance(duration, int | float) and not isinstance(duration, bool) and 0 < duration < 1e7
        else None,
        live=live,
    )


# -- the service ------------------------------------------------------------------------------------
class SiteStreams:
    """Finds and checks the stream of a Twitch or Vimeo link, in a yt-dlp process of its own.

    ``media_at`` is ``WebResolver.media_at`` (the checks for any shared media address); ``proxy``
    starts the filtering proxy and gives its address; ``command`` runs yt-dlp (default: this
    Python's ``-m yt_dlp``, when the module is installed)."""

    def __init__(
        self,
        media_at: Callable[[str], Awaitable[Resolution]],
        *,
        cache_dir: Path,
        proxy: Callable[[], Awaitable[str]],
        command: Sequence[str] | None = None,
        runner: Runner = run_process,
        timeout: float = TIMEOUT,
        max_output: int = MAX_OUTPUT,
        clock: Callable[[], float] = time.monotonic,
        installed: Callable[[], bool] | None = None,
    ):
        self.media_at = media_at
        self.cache_dir = Path(cache_dir)
        self.proxy = proxy
        self.command = list(command) if command is not None else [sys.executable, "-m", "yt_dlp"]
        self.runner = runner
        self.timeout = timeout
        self.max_output = max_output
        self.clock = clock
        self._installed = installed or (
            (lambda: True)
            if command is not None
            else (lambda: importlib.util.find_spec("yt_dlp") is not None)
        )
        self._slots = asyncio.Semaphore(PARALLEL)
        self._found: dict[str, tuple[Stream, float]] = {}

    def available(self) -> bool:
        return self._installed()

    async def _extract(self, url: str, site: str) -> Stream | Failure:
        self.cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        stdin = f"--proxy {shlex.quote(await self.proxy())}\n".encode()
        argv = arguments(self.command, url, self.cache_dir)
        async with self._slots:
            try:
                run = await self.runner(
                    argv, stdin, environment(self.cache_dir), self.timeout, self.max_output
                )
            except OSError:
                return Failure("missing", "player_missing", "yt-dlp could not be started on this TV")
        return read(run, site)

    async def _checked(self, link: SiteLink) -> Stream | Failure:
        label = LABELS.get(link.site, link.site)
        url = source_url(link)
        if url is None:
            return Failure("unsupported", "invalid_url", f"This {label} link is not valid")
        found = await self._extract(url, link.site)
        if isinstance(found, Stream):
            checked = await self.media_at(found.url)
            if checked.problem is not None:
                return Failure(
                    "unchecked",
                    checked.problem.code,
                    f"The stream {label} gave points into a private network"
                    if checked.problem.code == "blocked_address"
                    else f"The stream {label} gave did not pass the TV's checks: {checked.problem.message}",
                )
            if checked.candidates and checked.candidates[0].media.live and not found.live:
                found = replace(found, live=True, duration=None)
        return found

    async def find(self, link: SiteLink) -> Stream | Failure:
        """The checked stream of ``link``, or why there is none, within ``timeout``."""
        started = self.clock()
        try:
            async with asyncio.timeout(self.timeout):
                found = await self._checked(link)
        except TimeoutError:
            found = read(Run(None), link.site)
        took = self.clock() - started
        if isinstance(found, Stream):
            self._found[link.page] = (found, self.clock() + KEEP)
            LOG.info(
                "yt-dlp: %s %s → %s stream (live %s) in %.1f s",
                link.site,
                link.kind,
                found.kind,
                found.live,
                took,
            )
        else:
            LOG.info("yt-dlp: %s %s → %s in %.1f s", link.site, link.kind, found.reason, took)
        return found

    async def stream_for(self, link: SiteLink) -> Stream | Failure:
        """At open time: a stream found in the last ``KEEP`` seconds, else a fresh one."""
        now = self.clock()
        for page, (_stream, until) in list(self._found.items()):
            if until <= now:
                del self._found[page]
        kept = self._found.pop(link.page, None)
        if kept is not None:
            return kept[0]
        if not self.available():
            label = LABELS.get(link.site, link.site)
            return Failure(
                "missing",
                "player_missing",
                f"{label} links need yt-dlp, which this TV does not have; open the page in the web browser",
            )
        found = await self.find(link)
        self._found.pop(link.page, None)  # used now; the next open finds it again
        return found
