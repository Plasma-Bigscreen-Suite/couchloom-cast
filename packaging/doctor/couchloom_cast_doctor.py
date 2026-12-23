#!/usr/bin/env python3
"""couchloom-cast-doctor: what is running, what listens, what expires soon, and what to do.

Standard library only; reads, never changes anything. Exit status 1 when something is broken
(a ``fail`` line), else 0. ``--offline`` skips the one network check: the receiver's own test of
the browser address (Settings, Browser access, Test on the TV), or only its certificate when the
receiver does not answer. ``--proxy-config caddy`` (or ``nginx``) prints the reverse proxy's
configuration instead; it may hold the proxy's shared secret, so it is printed only when asked.
``--airplay-log`` prints what the AirPlay program said last and stops.

It knows three installs (``--install``, found by itself when not given):

- ``native``: install.sh's per-user install (``~/.local/share/couchloom-cast/current``);
- ``flatpak``: the Flatpak, checked from the host: its folders under ``~/.var/app/<app id>``, its
  runtime folder ``$XDG_RUNTIME_DIR/app/<app id>/couchloom-cast``, the host's systemd unit that
  runs it, and KDE Bigscreen UI, mpv and yt-dlp inside the Flatpak's files;
- ``sandbox``: inside the Flatpak (``flatpak run --command=couchloom-cast-doctor <app id>``),
  where systemd cannot be asked, so the receiver counts as running when its socket answers.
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
APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"
FLATPAK_INFO = Path("/.flatpak-info")
NATIVE, FLATPAK, SANDBOX = "native", "flatpak", "sandbox"
# The host's user unit that keeps the Flatpak's receiver running (packaging/flatpak/README.md).
SERVICE_SETUP = (
    "mkdir -p ~/.config/systemd/user && "
    f"flatpak run --command=cat {APP_ID} /app/share/couchloom-cast/{UNIT} "
    f"> ~/.config/systemd/user/{UNIT} && "
    f"systemctl --user daemon-reload && systemctl --user enable --now {UNIT}"
)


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
    def from_env(cls, env: dict[str, str] | None = None, kind: str = NATIVE) -> Places:
        env = dict(os.environ if env is None else env)
        home = Path(env.get("HOME") or Path.home())
        runtime = Path(env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        if kind == FLATPAK:
            # From the host: the sandbox's own folders and the runtime folder its instances share.
            var = home / ".var/app" / APP_ID
            return cls(var / "config" / APP, var / "data" / APP, runtime / "app" / APP_ID / APP)
        if kind == SANDBOX:
            runtime = runtime / "app" / (env.get("FLATPAK_ID") or APP_ID)
        return cls(
            Path(env.get("XDG_CONFIG_HOME") or home / ".config") / APP,
            Path(env.get("XDG_DATA_HOME") or home / ".local/share") / APP,
            runtime / APP,
        )


def flatpak_location() -> Path | None:
    """Where the installed Flatpak's files are (``flatpak info --show-location``), or None."""
    if shutil.which("flatpak") is None:
        return None
    try:
        done = subprocess.run(
            ["flatpak", "info", "--show-location", APP_ID],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    location = done.stdout.strip()
    return Path(location) if done.returncode == 0 and location else None


def install_kind(env: dict[str, str] | None = None, info: Path | None = None, location=None) -> str:
    """Which install to check: inside the Flatpak, the per-user install, or the Flatpak."""
    env = dict(os.environ if env is None else env)
    if (FLATPAK_INFO if info is None else info).is_file():
        return SANDBOX
    data = Path(env.get("XDG_DATA_HOME") or Path(env.get("HOME") or Path.home()) / ".local/share")
    if (data / APP / "current").exists():
        return NATIVE
    return FLATPAK if (location or flatpak_location)() is not None else NATIVE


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


def ui_answers(sock: Path, timeout: float = 2.0) -> bool:
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(timeout)
            client.connect(str(sock))
            return True
    except OSError:
        return False


def ui_snapshot(sock: Path, timeout: float = 5.0) -> dict:
    """The receiver's own state: the first line it sends on ui.sock."""
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(timeout)
            client.connect(str(sock))
            data = json.loads(client.makefile("rb").readline())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


AIRPLAY_TAG = "couchloom-uxplay"  # its lines in the journal, for every kind of install
# Why AirPlay does not work (`receiver.airplay.reason`, protocol/CONTRACT.md section 14): what to do.
AIRPLAY_ADVICE = {
    "codecs": "Install GStreamer's libav plugins (gst-libav, or gstreamer1.0-libav)",
    "password_missing": "Set a password: TV settings, Connections, AirPlay receiver",
    "access_unsupported": "Update uxplay, or choose another access in TV settings, Connections",
    "port_in_use": "See which program has the ports: ss -lntup | grep -E ':710[0-2]'",
    "no_mdns": "Start Avahi: sudo systemctl enable --now avahi-daemon",
    "starting": "Run this again in a minute",
    "stopped": f"See why: couchloom-cast-doctor --airplay-log, or journalctl --user -t {AIRPLAY_TAG}",
    "not_visible": "Phones must be on the same network (not a guest network or another VLAN)",
}
AIRPLAY_PORTS = "TCP and UDP 7100-7102, and UDP 5353 for finding the TV"


def check_airplay(places: Places) -> list[Finding]:
    """AirPlay as the receiver sees it. Nothing to say when it does not answer (reported above)."""
    receiver = ui_snapshot(places.runtime / "ui.sock").get("receiver")
    airplay = receiver.get("airplay") if isinstance(receiver, dict) else None
    if not isinstance(airplay, dict) or "available" not in airplay:
        return []
    if not airplay["available"]:
        return [Finding("ok", "AirPlay is not installed (optional: the distribution's uxplay package)")]
    if not airplay.get("enabled"):
        return [Finding("ok", "AirPlay is off (TV settings, Connections, AirPlay receiver)")]
    health = airplay_health(airplay.get("health"))
    if airplay.get("reachable"):
        return [Finding("ok", f"AirPlay is on; a firewall must let in {AIRPLAY_PORTS}"), *health]
    reason = airplay.get("reason") or "unknown"
    advice = AIRPLAY_ADVICE.get(reason, AIRPLAY_ADVICE["stopped"])
    return [Finding("warn", f"AirPlay does not work ({reason})", advice), *health]


def airplay_health(health: object) -> list[Finding]:
    """The AirPlay program's version, since when it runs, its restarts and the last check."""
    if not isinstance(health, dict):
        return []
    since, checked, last = health.get("running_since"), health.get("checked_at"), health.get("last_exit")
    parts = [
        f"UxPlay {health.get('version') or '(unknown version)'}",
        f"running since {since}" if since else "not running",
        f"last found working {checked}" if checked else "not found working yet",
        f"started again {health.get('restarts', 0)} times",
    ]
    if last:
        parts.append(f"last ended {last['at']} ({last['reason']}, exit status {last['status']})")
    return [Finding("ok" if since else "warn", ", ".join(parts))]


def print_airplay_log(places: Places) -> int:
    """The receiver's last lines about AirPlay (at most 200, without names, addresses or PINs)."""
    log = ask_receiver(places.runtime / "ui.sock", "airplay.log")
    if log is None:
        print(
            "The receiver does not answer, or has no AirPlay log. "
            f"Older lines: journalctl --user -t {AIRPLAY_TAG}",
            file=sys.stderr,
        )
        return 1
    for line in log["lines"]:
        print(line["at"], line["text"])
    print(f"({log['left_out']} other lines of UxPlay left out)")
    return 0


def check_service(kind: str = NATIVE, places: Places | None = None) -> list[Finding]:
    if kind == SANDBOX:
        # systemd is the host's; from inside, a receiver that answers on ui.sock is running.
        sock = (places or Places.from_env(kind=SANDBOX)).runtime / "ui.sock"
        if ui_answers(sock):
            return [Finding("ok", "The receiver (couchloom-castd) is running")]
        return [
            Finding(
                "fail",
                "The receiver is not running",
                f"On the TV, outside the app: systemctl --user restart {UNIT}. "
                f"If there is no such service, set it up: {SERVICE_SETUP}",
            )
        ]
    active = systemctl("is-active", UNIT)
    enabled = systemctl("is-enabled", UNIT)
    if active == "active":
        found = [Finding("ok", "The receiver (couchloom-castd) is running")]
    elif active == "unavailable":
        return [Finding("warn", "systemd --user is not available here", "Start couchloom-castd yourself")]
    else:
        advice = f"journalctl --user -u {UNIT} -n 50; then systemctl --user restart {UNIT}"
        if kind == FLATPAK:
            advice += f". No service yet? {SERVICE_SETUP}"
        found = [Finding("fail", f"The receiver is not running ({active})", advice)]
    if enabled not in ("enabled", "static", "unavailable"):
        found.append(
            Finding("warn", "The receiver does not start with the session", f"systemctl --user enable {UNIT}")
        )
    return found


def flatpak_receivers(proc: Path = Path("/proc")) -> list[tuple[int, str]]:
    """The Flatpak's running receivers as (process, commit of the Flatpak it was started from), from
    the ``.flatpak-info`` that flatpak puts in every sandbox."""
    found = []
    for comm in proc.glob("[0-9]*/comm"):
        try:
            if comm.read_text().strip() != "couchloom-castd":
                continue
            info = (comm.parent / "root/.flatpak-info").read_text().splitlines()
        except OSError:  # it ended meanwhile, is another user's, or runs outside a sandbox
            continue
        if f"name={APP_ID}" in info:
            commits = [line.partition("=")[2] for line in info if line.startswith("app-commit=")]
            found.append((int(comm.parent.name), "".join(commits)))
    return sorted(found)


def check_running_version(kind: str, location=None, proc: Path = Path("/proc")) -> list[Finding]:
    """The Flatpak only: a receiver left over from before an update keeps the ports, so the
    installed one cannot start."""
    receivers = flatpak_receivers(proc) if kind == FLATPAK else []
    files = (location or flatpak_location)() if receivers else None
    if files is None:
        return []
    # The installed Flatpak's folder is named after its commit.
    old = [pid for pid, commit in receivers if not files.name.startswith(commit)]
    if old:
        what = "A receiver from before the last update is still running"
    elif len(receivers) > 1:
        old, what = [pid for pid, _ in receivers], "More than one receiver is running"
    else:
        return [Finding("ok", "The running receiver is the installed version")]
    pids = " ".join(map(str, old))
    return [Finding("fail", f"{what} (process {pids})", f"kill {pids}; systemctl --user restart {UNIT}")]


def check_updates(kind: str = NATIVE, places: Places | None = None) -> list[Finding]:
    """The updater (README "Updates"): its units on the host, the TV's setting and its last run."""
    places = places or Places.from_env(kind=kind)
    found: list[Finding] = []
    if kind != SANDBOX:  # systemd is the host's
        timer = systemctl("is-enabled", "couchloom-cast-update.timer")
        path = systemctl("is-enabled", "couchloom-cast-update.path")
        if timer == "enabled":
            found.append(Finding("ok", "Nightly updates are on (couchloom-cast-update.timer)"))
        elif timer != "unavailable":
            found.append(
                Finding(
                    "warn",
                    f"Nightly updates are off ({timer})",
                    "Turn them on: systemctl --user enable --now couchloom-cast-update.timer",
                )
            )
        if path not in ("enabled", "unavailable"):
            found.append(
                Finding(
                    "warn",
                    "Update now on the TV will not start the updater",
                    "systemctl --user enable --now couchloom-cast-update.path",
                )
            )
    if read_json(places.config / "settings.json").get("update.auto") is False:
        found.append(Finding("ok", "Automatic updates are off in TV preferences; Update now still works"))
    state = read_json(places.data / "update" / "state.json")
    last = state.get("last") if isinstance(state.get("last"), dict) else None
    if not state:
        found.append(
            Finding("warn", "The updater has not run on this TV", "Install again with get.sh to set it up")
        )
    elif last and last.get("outcome") == "failed":
        found.append(
            Finding(
                "warn",
                f"The last update failed: {last.get('detail') or last.get('reason')}",
                "journalctl --user -u couchloom-cast-update -n 50; update now: couchloom-cast-update --now",
            )
        )
    else:
        outcome = (last or {}).get("outcome", "not checked yet").replace("_", " ")
        found.append(Finding("ok", f"Version {state.get('version') or '?'}; last update check: {outcome}"))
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
    settings = read_json(places.config / "settings.json")
    origin = settings.get("browser.origin")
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
    proxy = settings.get("browser.proxy_address")
    if origin and proxy:
        lan = int(config.get("browser_lan_port", 8773))
        if listening("127.0.0.1", lan):
            found.append(
                Finding("ok", f"Only the reverse proxy at {proxy} may connect from the network: port {lan}")
            )
        else:
            found.append(
                Finding(
                    "fail",
                    f"Nothing listens on port {lan} (the reverse proxy at {proxy})",
                    f"Is another program using the port? ss -ltnp | grep {lan}; then restart the receiver",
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


def ask_receiver(sock: Path, command: str, event: str = "", timeout: float = 60.0, **args) -> dict | None:
    """One command on ``ui.sock``: its result, or with ``event`` the first such event that is no
    longer ``checking``. None when the receiver is not there, refuses or does not know it."""
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(timeout)
            client.connect(str(sock))
            client.sendall(json.dumps({"id": 1, "command": command, **args}).encode() + b"\n")
            for line in client.makefile("rb"):
                message = json.loads(line)
                if message.get("id") == 1 and not (event and message.get("ok")):
                    return message.get("result") if message.get("ok") else None
                if event and message.get("event") == event and not message["data"].get("checking"):
                    return message["data"]
    except (OSError, ValueError):
        pass
    return None


# What each step of the browser test found, and what to do (CONTRACT section 13).
BROWSER_PROBLEMS = {
    "dns": ("the name does not resolve on this network", "Add a DNS record that points at the proxy"),
    "dns_unusable": (
        "the name points at an address phones cannot use",
        "Point it at the proxy's address on your network",
    ),
    "unreachable": ("nothing answers at the address", "Is the reverse proxy running and listening on 443?"),
    "tls": ("what answers does not speak HTTPS", "Check the proxy's port and its TLS settings"),
    "cert_untrusted": (
        "the certificate is not from a trusted authority",
        "Use a public certificate (DNS challenge); phones refuse this one",
    ),
    "cert_expired": ("the certificate has expired", "Check the proxy's automatic renewal"),
    "cert_name": ("the certificate is for another name", "Issue it for exactly the browser address"),
    "cert_expiring": (
        "the certificate should have been renewed by now",
        "Check the proxy's automatic renewal (Caddy: journalctl -u caddy)",
    ),
    "no_answer": ("the proxy did not answer in time", "Look at the proxy's log"),
    "proxy_unreachable": (
        "the proxy cannot reach this TV",
        "Forward to the address in Settings, Browser access, Proxy configuration",
    ),
    "proxy_address": (
        "the proxy connects from another address than the one set on the TV",
        "Set the proxy's address in Settings, Browser access",
    ),
    "proxy_secret": (
        "the proxy does not send this TV's X-Couchloom-Proxy header",
        "Copy the configuration again: couchloom-cast-doctor --proxy-config caddy",
    ),
    "redirect": ("the address redirects somewhere else", "Serve the TV at / without a redirect"),
    "blocked": (
        "the proxy refuses or asks for a sign-in",
        "Let this name through without the proxy's sign-in",
    ),
    "other_site": ("another site answers there", "Forward this name to the TV"),
    "host_header": ("the proxy does not pass the browser's host", "Send Host and X-Forwarded-Host unchanged"),
    "origin_header": ("the proxy changes the Origin header", "Pass Origin through unchanged"),
    "forwarded_for": (
        "the proxy does not say which phone asks",
        "Send X-Forwarded-For; until then all phones share one rate limit",
    ),
    "cookie_dropped": ("the proxy removes cookies", "Pass Set-Cookie and Cookie through unchanged"),
    "cookie_changed": ("the proxy weakens cookies", "Leave Secure, HttpOnly, SameSite and Path alone"),
    "websocket_blocked": ("WebSockets do not get through", "Pass the Upgrade and Connection headers"),
    "page_missing": ("the web app is not served there", "Forward everything, not only /api"),
    "page_headers": (
        "the proxy removes the page's security headers",
        "Leave Content-Security-Policy as the receiver sends it",
    ),
}


def browser_findings(origin: str, check: dict) -> list[Finding]:
    """The receiver's test as findings: one line when all is well, else one per problem."""
    found = []
    for step in check.get("steps", []):
        if step.get("state") not in ("warn", "fail"):
            continue
        what, advice = BROWSER_PROBLEMS.get(step.get("reason"), ("it does not work", "See DIAGNOSTICS.md"))
        detail = f" ({step['detail']})" if step.get("detail") else ""
        found.append(Finding(step["state"], f"{origin}: {what}{detail}", advice))
    if check.get("ok"):
        found.insert(0, Finding("ok", f"{origin} reaches this TV: certificate, cookies and WebSocket work"))
    return found


def check_browser(places: Places, offline: bool, now: dt.datetime | None = None) -> list[Finding]:
    origin = read_json(places.config / "settings.json").get("browser.origin")
    if not origin:
        return [Finding("ok", "Browser access is off (iPhone and guests need it: Settings, Browser access)")]
    host = urlsplit(origin).hostname or ""
    if offline:
        return [Finding("ok", f"Browser address {origin} (not tested: --offline)")]
    tested = ask_receiver(places.runtime / "ui.sock", "browser.test", event="browser")
    if tested and tested.get("last"):
        return browser_findings(origin, tested["last"])
    # The receiver is not running (or older): the certificate can still be looked at.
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


def check_ui_module(env: dict[str, str] | None = None, kind: str = NATIVE, location=None) -> list[Finding]:
    if kind == FLATPAK:
        files = (location or flatpak_location)()
        if files is not None and (files / "files/lib/qml/org/kde/bigscreen/ui/qmldir").is_file():
            return [Finding("ok", "KDE Bigscreen UI is in the Flatpak")]
        return [
            Finding(
                "fail",
                "The Flatpak has no KDE Bigscreen UI: the TV app shows only a message",
                "Install the release's Flatpak again: flatpak install --user --reinstall <file>.flatpak",
            )
        ]
    env = dict(os.environ if env is None else env)
    data = Path(env.get("XDG_DATA_HOME") or Path(env.get("HOME", "~")).expanduser() / ".local/share")
    candidates = [
        *data.glob("bigscreen-suite/bigscreen-ui/lib/*/qml"),
        *map(Path, ("/usr/lib/qt6/qml", "/usr/lib64/qt6/qml")),
        *Path("/usr/lib").glob("*/qt6/qml"),
        Path("/app/lib/qml"),  # inside the Flatpak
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


def check_players(kind: str = NATIVE, location=None) -> list[Finding]:
    if kind == FLATPAK:
        files = (location or flatpak_location)()
        if files is not None and (files / "files/bin/mpv").is_file():
            return [Finding("ok", "mpv is in the Flatpak (direct videos and files)")]
        return [
            Finding("warn", "The Flatpak has no mpv: direct videos and files cannot play", "Install it again")
        ]
    if shutil.which("mpv"):
        return [Finding("ok", "mpv is installed (direct videos and files)")]
    return [Finding("warn", "mpv is not installed: direct videos and files cannot play", "Install mpv")]


def ytdlp_version(roots: list[Path]) -> str | None:
    """The version of the yt-dlp installed under one of ``roots`` (a Python prefix), or None."""
    for root in roots:
        for info in sorted(root.glob("lib/python3*/site-packages/yt_dlp-*.dist-info")):
            if (info.parent / "yt_dlp" / "__init__.py").is_file():
                return info.name.removeprefix("yt_dlp-").removesuffix(".dist-info")
    return None


def check_extractor(
    kind: str = NATIVE, places: Places | None = None, location=None, app: Path = Path("/app")
) -> list[Finding]:
    """yt-dlp, which finds the streams of Twitch and Vimeo links (and nothing else)."""
    if kind == FLATPAK:
        files = (location or flatpak_location)()
        roots = [files / "files"] if files is not None else []
    elif kind == SANDBOX:
        roots = [app]
    else:
        roots = [(places or Places.from_env()).data / "current"]
    version = ytdlp_version(roots)
    if version:
        return [
            Finding("ok", f"yt-dlp {version} is bundled: Twitch and Vimeo links play in the video player")
        ]
    return [
        Finding(
            "warn",
            "yt-dlp is not bundled: Twitch and Vimeo links open in the web browser instead",
            "Install the latest release: couchloom-cast-update --now",
        )
    ]


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="couchloom-cast-doctor", description=__doc__.splitlines()[0])
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--native-port", type=int)
    parser.add_argument("--browser-port", type=int)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--proxy-config",
        choices=("caddy", "nginx"),
        help="print the reverse proxy's configuration for browser access and stop",
    )
    parser.add_argument("--airplay-log", action="store_true", help="print the last AirPlay lines and stop")
    parser.add_argument(
        "--install",
        choices=(NATIVE, FLATPAK, SANDBOX),
        help="which install to check (default: found by itself)",
    )
    args = parser.parse_args(argv)
    kind = args.install or install_kind()
    places = Places.from_env(kind=kind)
    if args.airplay_log:
        return print_airplay_log(places)
    if args.proxy_config:
        answer = ask_receiver(places.runtime / "ui.sock", "browser.config", proxy=args.proxy_config)
        if answer is None:
            print("Start the receiver and set the browser address first.", file=sys.stderr)
            return 1
        print(answer["text"], end="")
        return 0
    names = {
        NATIVE: "the per-user install",
        FLATPAK: f"the Flatpak {APP_ID}",
        SANDBOX: "inside the Flatpak",
    }
    findings = [
        Finding("ok", f"Checking {names[kind]}"),
        *check_service(kind, places),
        *check_running_version(kind),
        *check_ports(places, args.native_port, args.browser_port),
        *check_airplay(places),
        *check_identity(places),
        *check_browser(places, args.offline),
        *check_ui_module(kind=kind),
        *check_players(kind),
        *check_extractor(kind, places),
        *check_updates(kind, places),
    ]
    if args.json:
        print(json.dumps([f.__dict__ for f in findings], indent=2))
    else:
        print("\n".join(f.line() for f in findings))
    return 1 if any(f.level == "fail" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(run())
