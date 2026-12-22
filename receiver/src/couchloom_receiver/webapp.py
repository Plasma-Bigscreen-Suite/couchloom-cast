"""The browser app (``web/src``) and the Android download, served by the browser listener only.

Only files under the configured directory with an allowed extension are served. Every request
path is checked segment by segment (no ``..``, no hidden names, no backslashes or NUL), then
resolved and confined to the directory, so neither traversal nor a symlink can leave it. Paths
of the app's own routes (``APP_PATHS`` in ``js/routes.js``) fall back to ``index.html``; ``/api/``
and ``/downloads/`` never do. Response headers are those listed in ``web/README.md``.

The native TLS listener serves none of this: a phone's browser would meet the TV's self-signed
certificate there, and nobody should be taught to accept a certificate warning.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiohttp import web

from .util import ApiError

LOG = logging.getLogger(__name__)

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; "
    "media-src 'self' blob:; connect-src 'self'; manifest-src 'self'; worker-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
STATIC_HEADERS = {
    "Content-Security-Policy": CSP,
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    # Cacheable, revalidated on every load (Last-Modified / If-Modified-Since): an update on the
    # TV shows up at once, and the service worker keeps the offline shell.
    "Cache-Control": "no-cache",
}
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}
APK_TYPE = "application/vnd.android.package-archive"
# Copy of web/src/js/routes.js APP_PATHS, used only when that file cannot be read.
DEFAULT_APP_PATHS = (
    "/", "/setup", "/setup/iphone", "/setup/iphone/shortcut", "/connect", "/connect/code", "/pair",
    "/pair/wait", "/help", "/cast", "/preview", "/open-with", "/sent/*", "/offline", "/remote", "/now",
    "/queue", "/more", "/history", "/tvs", "/tvs/players", "/mirror", "/photos", "/photos/*", "/file",
    "/g", "/g/request/*",
)  # fmt: skip
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")


def read_app_paths(root: Path) -> tuple[str, ...]:
    """``APP_PATHS`` from ``js/routes.js`` (the web app's source of truth)."""
    try:
        text = (root / "js" / "routes.js").read_text(encoding="utf-8")
    except OSError:
        return DEFAULT_APP_PATHS
    match = re.search(r"APP_PATHS\s*=\s*\[(.*?)\]", text, re.S)
    if not match:
        return DEFAULT_APP_PATHS
    found = tuple(re.findall(r"'([^']*)'|\"([^\"]*)\"", match.group(1)))
    paths = tuple(a or b for a, b in found)
    return paths if paths and all(p.startswith("/") for p in paths) else DEFAULT_APP_PATHS


def _pattern(paths: tuple[str, ...]) -> re.Pattern[str]:
    parts = [re.escape(p[:-1]) + r"[^/]+" if p.endswith("/*") else re.escape(p) for p in paths]
    return re.compile("(?:" + "|".join(parts) + ")")


@dataclass
class Apk:
    path: Path
    version: str
    extra: dict[str, Any]
    _digest: tuple[float, int, str] | None = None

    @property
    def name(self) -> str:
        return self.path.name

    def info(self) -> dict[str, Any] | None:
        """``{version, sha256, size, url, …}`` when the file exists, else None (no download)."""
        try:
            stat = self.path.stat()
        except OSError:
            return None
        if not self.path.is_file() or stat.st_size == 0:
            return None
        if self._digest is None or self._digest[:2] != (stat.st_mtime, stat.st_size):
            sha = hashlib.sha256()
            with self.path.open("rb") as stream:
                for block in iter(lambda: stream.read(1 << 20), b""):
                    sha.update(block)
            self._digest = (stat.st_mtime, stat.st_size, sha.hexdigest())
        return {
            "version": self.version,
            "sha256": self._digest[2],
            "size": stat.st_size,
            "url": f"/downloads/{self.name}",
            **self.extra,
        }


class WebApp:
    def __init__(self, root: Path | None, apk: Apk | None = None):
        self.root = root.resolve() if root is not None and (root / "index.html").is_file() else None
        self.apk = apk
        self.app_paths = read_app_paths(self.root) if self.root else DEFAULT_APP_PATHS
        self._app_route = _pattern(self.app_paths)
        if root is not None and self.root is None:
            LOG.warning("The web app directory has no index.html; the browser app is not served")

    @classmethod
    def from_config(cls, config: Any) -> WebApp:
        from .config import default_web_root

        root = Path(config.web_root) if config.web_root else default_web_root()
        apk = None
        if config.android_apk:
            data = dict(config.android_apk)
            apk = Apk(Path(data.pop("path")), data.pop("version"), data)
        return cls(root, apk)

    def _file(self, path: str) -> Path | None:
        """The file for a request path, confined to the root, or None."""
        if self.root is None or "\\" in path or "\x00" in path or not path.startswith("/"):
            return None
        segments = path[1:].split("/")
        if not all(_SEGMENT.fullmatch(s) for s in segments):
            return None  # rejects "", ".", "..", hidden names and anything unusual
        candidate = (self.root / Path(*segments)).resolve()
        if not candidate.is_relative_to(self.root) or not candidate.is_file():
            return None
        if candidate.suffix.lower() not in TYPES:
            return None
        return candidate

    def _respond(self, file: Path, extra: dict[str, str] | None = None) -> web.FileResponse:
        headers = {**STATIC_HEADERS, "Content-Type": TYPES[file.suffix.lower()], **(extra or {})}
        return web.FileResponse(file, headers=headers)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        if path.startswith("/api/"):
            raise ApiError("not_found", "No such route")
        if path.startswith("/downloads/"):
            return self._download(path)
        if self.root is None:
            raise ApiError("not_found", "The browser app is not installed on this TV")
        file = self._file(path)
        if file is not None:
            extra = {"Service-Worker-Allowed": "/"} if path == "/sw.js" else None
            return self._respond(file, extra)
        if self._app_route.fullmatch(path):
            return self._respond(self.root / "index.html")
        raise ApiError("not_found", "No such page")

    def _download(self, path: str) -> web.StreamResponse:
        info = self.apk.info() if self.apk else None
        if info is None or self.apk is None or path != info["url"]:
            raise ApiError("not_found", "No Android app is offered for download on this TV")
        headers = {
            "Content-Type": APK_TYPE,
            "Content-Disposition": f'attachment; filename="{self.apk.name}"',
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-cache",
        }
        return web.FileResponse(self.apk.path, headers=headers)
