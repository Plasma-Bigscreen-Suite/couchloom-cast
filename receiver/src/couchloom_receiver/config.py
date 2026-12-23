"""Paths, receiver configuration (``receiver.json``) and per-TV settings (``settings.json``)."""

from __future__ import annotations

import ipaddress
import os
import re
import tempfile
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from couchloom_protocol.constants import SETTINGS_CHOICES, SETTINGS_DEFAULTS, SHORTCUT_URL_PATTERN
from couchloom_protocol.sandbox import shared_runtime

from .fetcher import CGNAT
from .util import ApiError, private_dir, read_json, write_json_private

APP = "couchloom-cast"


@dataclass
class Paths:
    config_dir: Path
    state_dir: Path
    cache_dir: Path
    runtime_dir: Path

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None, info: Path | None = None) -> Paths:
        env = dict(os.environ if env is None else env)
        home = Path(env.get("HOME") or Path.home())
        runtime = env.get("XDG_RUNTIME_DIR") or os.path.join(tempfile.gettempdir(), f"{APP}-{os.getuid()}")
        # Inside the Flatpak only $XDG_RUNTIME_DIR/app/<app id> is shared with the TV app.
        runtime = shared_runtime(Path(runtime), env, info)
        return cls(
            config_dir=Path(env.get("XDG_CONFIG_HOME") or home / ".config") / APP,
            state_dir=Path(env.get("XDG_DATA_HOME") or home / ".local" / "share") / APP,
            cache_dir=Path(env.get("XDG_CACHE_HOME") or home / ".cache") / APP,
            runtime_dir=Path(runtime) / APP,
        )

    def create(self) -> None:
        for path in (self.config_dir, self.state_dir, self.cache_dir, self.runtime_dir):
            private_dir(path)


@dataclass
class ReceiverConfig:
    """``receiver.json``: how the daemon runs. Every key is optional."""

    native_host: str = "0.0.0.0"
    native_port: int = 8771
    browser_host: str = "127.0.0.1"
    browser_port: int = 8772
    # TLS for a reverse proxy on another machine; opened only while browser.proxy_address is set
    browser_lan_port: int = 8773
    # Accept https://<private address> as browser.origin (a private CA on your own phones)
    browser_allow_ip_origin: bool = False
    ui_socket: str | None = None  # default: <runtime>/ui.sock
    mdns: bool = True
    tv_app_command: list[str] = field(default_factory=lambda: ["couchloom-cast"])
    tv_app_launch: bool = True
    ask_timeout: float = 120.0  # an unanswered "Ask on TV" expires and leaves playback alone
    # the same for a phone that wants to mirror: it waits for the answer, and gives up after 35 s
    mirror_ask_timeout: float = 25.0
    match_timeout: float = 300.0
    pairing_timeout: float = 120.0  # an unanswered T17 is a decline
    offer_lifetime: float = 300.0
    guest_minutes: float = 120.0
    guest_extend_minutes: float = 30.0
    guest_idle_minutes: float = 30.0
    preview_lifetime: float = 900.0
    max_body: int = 65536
    transfer_chunk: int = 1_048_576
    transfer_max_bytes: int = 4 * 1024**3
    photos_poll_seconds: float = 60.0
    plugins: bool = True
    plugins_disabled: list[str] = field(default_factory=list)
    log_level: str = "INFO"
    # Static web app served by the browser listener; None: the installed copy (see default_web_root).
    web_root: str | None = None
    # The Android app offered at /downloads/<file name> on the browser listener, or None:
    # {"path": "/…/couchloom-cast-1.0.0.apk", "version": "1.0.0", "signer_sha256"?: "<64 hex>",
    #  "min_android"?: 26, "package"?: "io.example.app"}
    android_apk: dict[str, Any] | None = None

    @classmethod
    def load(cls, path: Path) -> ReceiverConfig:
        data = read_json(path, {})
        if not isinstance(data, dict):
            raise ValueError(f"{path} must hold a JSON object")
        known = {f.name: f for f in fields(cls)}
        unknown = set(data) - set(known)
        if unknown:
            raise ValueError(f"{path}: unknown keys {', '.join(sorted(unknown))}")
        config = cls()
        for key, value in data.items():
            default = getattr(config, key)
            if (
                default is not None
                and not isinstance(value, type(default))
                and not (isinstance(default, float) and isinstance(value, int))
            ):
                raise ValueError(f"{path}: {key} has the wrong type")
            setattr(config, key, float(value) if isinstance(default, float) else value)
        config.check_optional(path)
        return config

    def check_optional(self, path: Path | str = "receiver.json") -> None:
        if self.web_root is not None and not isinstance(self.web_root, str):
            raise ValueError(f"{path}: web_root must be a directory path")
        apk = self.android_apk
        if apk is None:
            return
        allowed = {"path", "version", "signer_sha256", "min_android", "package"}
        if (
            not isinstance(apk, dict)
            or set(apk) - allowed
            or not isinstance(apk.get("path"), str)
            or not isinstance(apk.get("version"), str)
            or not re.fullmatch(r"[0-9A-Za-z._+-]{1,32}", apk["version"])
            or not Path(apk["path"]).name.endswith(".apk")
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", Path(apk["path"]).name)
            or ("signer_sha256" in apk and not re.fullmatch(r"[0-9a-f]{64}", str(apk["signer_sha256"])))
            or (
                "min_android" in apk
                and (type(apk["min_android"]) is not int or not 1 <= apk["min_android"] <= 100)
            )
            or (
                "package" in apk
                and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+", str(apk["package"]))
            )
        ):
            raise ValueError(
                f"{path}: android_apk needs path (a .apk file), version, and optionally signer_sha256, "
                "min_android, package"
            )


def default_web_root() -> Path | None:
    """Where the web app is installed: the first of ``<prefix>/share/couchloom-cast/web``,
    ``/app/share/…`` (the Flatpak, whose Python is the runtime's), ``/usr/local/share/…``,
    ``/usr/share/…`` and, in a source checkout, ``web/src``."""
    import sys

    candidates = [
        Path(sys.prefix) / "share" / "couchloom-cast" / "web",
        Path("/app/share/couchloom-cast/web"),
        Path("/usr/local/share/couchloom-cast/web"),
        Path("/usr/share/couchloom-cast/web"),
        Path(__file__).resolve().parents[3] / "web" / "src",
    ]
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


_LABEL = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)")


def check_origin(value: Any, allow_ip: bool = False) -> str | None:
    """A browser origin is ``https://name[:port]``, normalised as browsers write it (lower case, no
    final slash, no ``:443``, international names in their ASCII form), or None.

    A private address is refused unless ``browser_allow_ip_origin`` is on: no public certificate
    exists for one, so phones would refuse it."""
    if value is None:
        return None
    problem = ApiError("invalid_request", "The browser address must look like https://cast.example.org")
    if not isinstance(value, str) or len(value) > 255 or not value.isprintable():
        raise problem
    try:
        parts = urlsplit(value.strip())
        port = parts.port
        host = (parts.hostname or "").rstrip(".")
    except ValueError as error:
        raise problem from error
    if parts.scheme != "https" or not host or parts.path not in ("", "/") or port == 0:
        raise problem
    if parts.query or parts.fragment or parts.username is not None or parts.password is not None:
        raise problem
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            name = host.encode("idna").decode("ascii").lower()
        except UnicodeError as error:
            raise problem from error
        labels = name.split(".")
        # one label ("localhost", "tv") or a numeric ending can never be a name with a certificate
        if len(labels) < 2 or labels[-1].isdigit() or not all(_LABEL.fullmatch(x) for x in labels):
            raise problem from None
    else:
        if not address.is_global and not allow_ip:
            raise ApiError("invalid_request", "Use a name such as https://cast.example.org, not an address")
        name = f"[{address}]" if address.version == 6 else str(address)
    return f"https://{name}" + (f":{port}" if port not in (None, 443) else "")


def check_proxy_address(value: Any) -> str | None:
    """The one address the owner's reverse proxy connects from: on the home network (or a private
    mesh such as Tailscale's 100.64.0.0/10), never this TV, never the internet. None: on this TV."""
    if value is None:
        return None
    try:
        address = ipaddress.ip_address(value.strip() if isinstance(value, str) else "")
    except ValueError as error:
        raise ApiError("invalid_request", "The proxy's address must look like 192.168.1.5") from error
    address = getattr(address, "ipv4_mapped", None) or address
    mesh = address.version == 4 and address in CGNAT
    if (
        not (address.is_private or mesh)
        or address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_reserved
        or address.is_multicast
    ):
        raise ApiError("invalid_request", "The proxy's address must be on your home network")
    return str(address)


class Settings:
    """Per-TV preferences (CONTRACT §8), persisted in ``settings.json``."""

    def __init__(self, path: Path, defaults: dict[str, Any] | None = None, *, allow_ip_origin: bool = False):
        self.path = path
        self.allow_ip_origin = allow_ip_origin
        stored = read_json(path, {})
        self.values: dict[str, Any] = dict(SETTINGS_DEFAULTS)
        self.stored = set(stored) if isinstance(stored, dict) else set()  # what a person or start chose
        if defaults:
            self.values.update(defaults)
        if isinstance(stored, dict):
            for key, value in stored.items():
                try:
                    self.values[key] = self.check(key, value)
                except ApiError:
                    continue

    def __getitem__(self, key: str) -> Any:
        return self.values[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def all(self) -> dict[str, Any]:
        return {k: v for k, v in self.values.items() if not k.startswith("players.default.")}

    def player_defaults(self) -> dict[str, str]:
        return {k.split(".", 2)[2]: v for k, v in self.values.items() if k.startswith("players.default.")}

    def check(self, key: str, value: Any) -> Any:
        if key.startswith("players.default."):
            if value is not None and (not isinstance(value, str) or not 0 < len(value) <= 64):
                raise ApiError("invalid_request", "A player id is required")
            return value
        if key not in SETTINGS_DEFAULTS:
            raise ApiError("not_found", "Unknown setting")
        if key == "tv.name":
            if (
                not isinstance(value, str)
                or not 0 < len(value.strip()) <= 64
                or any(ord(c) < 32 for c in value)
            ):
                raise ApiError("invalid_request", "A room name of 1-64 characters is required")
            return value.strip()
        if key == "browser.origin":
            return check_origin(value, self.allow_ip_origin)
        if key == "browser.proxy_address":
            return check_proxy_address(value)
        if key == "shortcut.url":
            if value is not None and (
                not isinstance(value, str) or not re.fullmatch(SHORTCUT_URL_PATTERN, value)
            ):
                raise ApiError(
                    "invalid_request",
                    "shortcut.url must be https://www.icloud.com/shortcuts/<32 hex characters>",
                )
            return value
        if key in SETTINGS_CHOICES:
            if value not in SETTINGS_CHOICES[key]:
                raise ApiError("invalid_request", f"{key} must be one of " + ", ".join(SETTINGS_CHOICES[key]))
            return value
        if not isinstance(value, bool):
            raise ApiError("invalid_request", f"{key} must be true or false")
        return value

    def set(self, key: str, value: Any) -> Any:
        checked = self.check(key, value)
        if checked is None and key.startswith("players.default."):
            self.values.pop(key, None)
        else:
            self.values[key] = checked
        self.save()
        return checked

    def save(self) -> None:
        write_json_private(self.path, self.values)
