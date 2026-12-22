#!/usr/bin/env python3
"""couchloom-cast-doctor: what is running, what listens, what expires soon, and what to do.

Standard library only; reads, never changes anything. Exit status 1 when something is broken
(a ``fail`` line), else 0. ``--offline`` skips the one network check (the browser address's
certificate, which the reverse proxy renews).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

APP = "couchloom-cast"
UNIT = "couchloom-castd.service"
RENEW_WARN_DAYS = 14


@dataclass
class Finding:
    level: str  # ok, warn, fail
    what: str
    advice: str = ""

    def line(self) -> str:
        text = f"{self.level:<4}  {self.what}"
        return text + (f"\n      → {self.advice}" if self.advice else "")


@dataclass
class Places:
    config: Path
    data: Path
    runtime: Path

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Places:
        env = dict(os.environ if env is None else env)
        home = Path(env.get("HOME") or Path.home())
        runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        return cls(
            Path(env.get("XDG_CONFIG_HOME") or home / ".config") / APP,
            Path(env.get("XDG_DATA_HOME") or home / ".local/share") / APP,
            Path(runtime) / APP,
        )


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def systemctl(*args: str) -> str:
    if shutil.which("systemctl") is None:
        return "unavailable"
    try:
        done = subprocess.run(
            ["systemctl", "--user", *args], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    return done.stdout.strip() or done.stderr.strip() or "unknown"


def check_service() -> list[Finding]:
    active = systemctl("is-active", UNIT)
    enabled = systemctl("is-enabled", UNIT)
    if active == "active":
        found = [Finding("ok", "The receiver (couchloom-castd) is running")]
    elif active == "unavailable":
        return [Finding("warn", "systemd --user is not available here", "Start couchloom-castd yourself")]
    else:
        found = [
            Finding(
                "fail",
                f"The receiver is not running ({active})",
                f"journalctl --user -u {UNIT} -n 50; then systemctl --user restart {UNIT}",
            )
        ]
    if enabled not in ("enabled", "static", "unavailable"):
        found.append(
            Finding("warn", "The receiver does not start with the session", f"systemctl --user enable {UNIT}")
        )
    return found


def listening(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_ports(places: Places, native: int | None, browser: int | None) -> list[Finding]:
    config = read_json(places.config / "receiver.json")
    native = native or int(config.get("native_port", 8771))
    browser = browser or int(config.get("browser_port", 8772))
    found = []
    if listening("127.0.0.1", native):
        found.append(Finding("ok", f"Phones can connect: TLS on port {native}"))
    else:
        found.append(
            Finding(
                "fail",
                f"Nothing listens on port {native} (phones)",
                "Is the receiver running? Is another program using the port? ss -ltnp | grep " + str(native),
            )
        )
    origin = read_json(places.config / "settings.json").get("browser.origin")
    if listening("127.0.0.1", browser):
        found.append(Finding("ok", f"The browser upstream listens on 127.0.0.1:{browser}"))
    elif origin:
        found.append(
            Finding(
                "fail",
                f"Nothing listens on 127.0.0.1:{browser}",
                "The reverse proxy has nothing to forward to",
            )
        )
    sock = places.runtime / "ui.sock"
    if sock.is_socket():
        mode = sock.stat().st_mode & 0o777
        if mode & 0o077:
            found.append(
                Finding("fail", f"ui.sock is readable by others ({oct(mode)})", "Restart the receiver")
            )
        else:
            found.append(Finding("ok", "The TV app's local socket is private"))
    else:
        found.append(Finding("warn", "The TV app's local socket is missing", "The receiver is not running"))
    return found


# The receiver's identity.renew (ui.sock) makes a new certificate with the same key; the TV app has
# no control for it yet (see tests/e2e/MATRIX.md), so the hint names the command.
RENEW_HINT = "Renew it with the receiver's identity.renew command; the pin and paired phones stay"


def cert_not_after(path: Path) -> dt.datetime | None:
    try:
        info = ssl._ssl._test_decode_cert(str(path))  # type: ignore[attr-defined]
    except (OSError, ssl.SSLError, AttributeError):
        return None
    return dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(info["notAfter"]), dt.UTC)


def days_left(when: dt.datetime, now: dt.datetime | None = None) -> int:
    return int((when - (now or dt.datetime.now(dt.UTC))).total_seconds() // 86400)


def check_identity(places: Places, now: dt.datetime | None = None) -> list[Finding]:
    cert = places.data / "identity.cert.pem"
    if not cert.exists():
        return [Finding("warn", "The TV has no identity certificate yet", "It is made at the first start")]
    expires = cert_not_after(cert)
    if expires is None:
        return [Finding("fail", "The TV's certificate cannot be read", RENEW_HINT)]
    left = days_left(expires, now)
    if left < 0:
        return [
            Finding(
                "fail",
                "The TV's certificate has expired",
                RENEW_HINT,
            )
        ]
    if left < 30:
        return [
            Finding(
                "warn", f"The TV's certificate expires in {left} days", "Renew it; the pin and pairings stay"
            )
        ]
    return [Finding("ok", f"The TV's certificate is valid for {left} more days")]


def remote_cert(host: str, port: int = 443, timeout: float = 5.0) -> dt.datetime | None:
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        with (
            socket.create_connection((host, port), timeout=timeout) as raw,
            context.wrap_socket(raw, server_hostname=host) as tls,
        ):
            info = tls.getpeercert()
    except (OSError, ssl.SSLError):
        return None
    return dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(info["notAfter"]), dt.UTC)


def check_browser(places: Places, offline: bool, now: dt.datetime | None = None) -> list[Finding]:
    origin = read_json(places.config / "settings.json").get("browser.origin")
    if not origin:
        return [Finding("ok", "Browser access is off (iPhone and guests need it; see packaging/caddy)")]
    host = urlsplit(origin).hostname or ""
    if offline:
        return [Finding("ok", f"Browser address {origin} (certificate not checked: --offline)")]
    expires = remote_cert(host, urlsplit(origin).port or 443)
    if expires is None:
        return [
            Finding(
                "fail",
                f"{origin} does not answer with a valid certificate",
                "Is the reverse proxy running, and does the name resolve on this network? See DIAGNOSTICS.md",
            )
        ]
    left = days_left(expires, now)
    if left < RENEW_WARN_DAYS:
        return [
            Finding(
                "warn",
                f"The certificate of {host} expires in {left} days",
                "Check the proxy's automatic renewal (Caddy: journalctl -u caddy)",
            )
        ]
    return [Finding("ok", f"The certificate of {host} is valid for {left} more days")]


def check_ui_module(env: dict[str, str] | None = None) -> list[Finding]:
    env = dict(os.environ if env is None else env)
    data = Path(env.get("XDG_DATA_HOME") or Path(env.get("HOME", "~")).expanduser() / ".local/share")
    candidates = [
        *data.glob("bigscreen-suite/bigscreen-ui/lib/*/qml"),
        *map(Path, ("/usr/lib/qt6/qml", "/usr/lib64/qt6/qml")),
        *Path("/usr/lib").glob("*/qt6/qml"),
    ]
    if any((c / "org/kde/bigscreen/ui/qmldir").is_file() for c in candidates):
        return [Finding("ok", "KDE Bigscreen UI is installed")]
    return [
        Finding(
            "warn",
            "KDE Bigscreen UI (org.kde.bigscreen.ui) is not installed: the TV app shows only a message",
            "Casting keeps working. To see what to install, run: bigscreen-suite doctor",
        )
    ]


def check_players() -> list[Finding]:
    if shutil.which("mpv"):
        return [Finding("ok", "mpv is installed (direct videos and files)")]
    return [Finding("warn", "mpv is not installed: direct videos and files cannot play", "Install mpv")]


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="couchloom-cast-doctor", description=__doc__.splitlines()[0])
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--native-port", type=int)
    parser.add_argument("--browser-port", type=int)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    places = Places.from_env()
    findings = [
        *check_service(),
        *check_ports(places, args.native_port, args.browser_port),
        *check_identity(places),
        *check_browser(places, args.offline),
        *check_ui_module(),
        *check_players(),
    ]
    if args.json:
        print(json.dumps([f.__dict__ for f in findings], indent=2))
    else:
        print("\n".join(f.line() for f in findings))
    return 1 if any(f.level == "fail" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(run())
