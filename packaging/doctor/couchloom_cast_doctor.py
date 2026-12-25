#!/usr/bin/env python3
"""couchloom-cast-doctor: what is running, what listens, what expires soon, and what to do.

Standard library only; reads, never changes anything. Exit status 1 when something is broken
(a ``fail`` line), else 0. ``--offline`` skips the one network check: the receiver's own test of
the browser address (Settings, Browser access, Test on the TV), or only its certificate when the
receiver does not answer. ``--peer ADDRESS`` adds what the TV can tell about its way to a phone, with
three pings (docs/NETWORK.md says what mirroring needs of the network). ``--proxy-config caddy`` (or
``nginx``) prints the reverse proxy's configuration instead; it may hold the proxy's shared secret, so
it is printed only when asked.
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
import ctypes
import datetime as dt
import errno
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
from dataclasses import dataclass, field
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

# `flatpak run` leaves the service's control group, so `journalctl -u` has only systemd's lines.
FLATPAK_LOG = "journalctl --user _COMM=couchloom-castd -n 50"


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


def check_sound_hold(places: Places) -> list[Finding]:
    """While a cast plays with sound: whether the app from before let go of the sound output
    (protocol/CONTRACT.md section 15). Nothing to say at any other time."""
    sound = ui_snapshot(places.runtime / "ui.sock").get("sound")
    if not isinstance(sound, dict):
        return []
    if not sound.get("message"):
        return [Finding("ok", "The cast that plays now has the sound output")]
    return [
        Finding(
            "warn",
            sound["message"],
            "Stop the other app on the TV; docs/TROUBLESHOOTING.md, No sound while something else holds it",
        )
    ]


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
            advice += f". The receiver's own lines: {FLATPAK_LOG}. No service yet? {SERVICE_SETUP}"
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
                "With automatic updates on it is tried again at the next start-up. "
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


NO_MPV = "direct videos and files cannot play, and phones cannot mirror their screen"


def check_players(kind: str = NATIVE, location=None) -> list[Finding]:
    if kind == FLATPAK:
        files = (location or flatpak_location)()
        if files is not None and (files / "files/bin/mpv").is_file():
            return [Finding("ok", "mpv is in the Flatpak (direct videos, files and mirroring)")]
        return [Finding("warn", f"The Flatpak has no mpv: {NO_MPV}", "Install it again")]
    if shutil.which("mpv"):
        return [Finding("ok", "mpv is installed (direct videos, files and mirroring)")]
    return [Finding("warn", f"mpv is not installed: {NO_MPV}", "Install mpv")]


def package_version(roots: list[Path], package: str) -> str | None:
    """The version of the Python ``package`` installed under one of ``roots`` (a prefix), or None."""
    for root in roots:
        for info in sorted(root.glob(f"lib/python3*/site-packages/{package}-*.dist-info")):
            if (info.parent / package / "__init__.py").is_file():
                return info.name.removeprefix(f"{package}-").removesuffix(".dist-info")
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
    version = package_version(roots, "yt_dlp")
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


# -- mirroring and the network (docs/NETWORK.md) --------------------------------------------------
#
# Mirroring is WebRTC inside the home: the receiver offers the phone the TV's home-network addresses,
# each on one UDP port, and never asks a server outside. These checks read what decides whether that
# can work. None of them can prove that the phone's packets reach the TV; only a mirror that connects
# does. The rules are couchloom_media.mirror_net's, copied: this script imports nothing of the project.

LAN_NETWORKS = tuple(  # the addresses mirroring uses, of the TV and of the phone
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")
)
VIRTUAL_INTERFACES = re.compile(  # no phone is behind these: offered only when there is no other
    r"(docker|br-|veth|virbr|vnet|vmnet|vboxnet|lxc|lxd|podman|cni|flannel|cali|tun|tap|wg|tailscale|zt|ppp|utun)",
    re.I,
)
IFF_UP = 0x1
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def is_lan(address: Address) -> bool:
    return any(address.version == net.version and address in net for net in LAN_NETWORKS)


@dataclass
class Interface:
    name: str
    kind: str = "network"  # network, bridge, tunnel
    addresses: list[ipaddress.IPv4Interface | ipaddress.IPv6Interface] = field(default_factory=list)


class _IfAddrs(ctypes.Structure):
    pass


_IfAddrs._fields_ = [
    ("next", ctypes.POINTER(_IfAddrs)),
    ("name", ctypes.c_char_p),
    ("flags", ctypes.c_uint),
    ("addr", ctypes.c_void_p),
    ("netmask", ctypes.c_void_p),
    ("dstaddr", ctypes.c_void_p),
    ("data", ctypes.c_void_p),
]


def _family(pointer: int) -> int:
    raw = ctypes.string_at(pointer, 2)  # BSD puts a length byte before a one-byte family
    return struct.unpack("=H", raw)[0] if sys.platform == "linux" else raw[1]


def _packed_address(pointer: int, family: int) -> bytes:
    """The address bytes of a sockaddr_in or sockaddr_in6."""
    return ctypes.string_at(pointer + 4, 4) if family == socket.AF_INET else ctypes.string_at(pointer + 8, 16)


def interface_kind(name: str, sys_net: Path) -> str:
    """What the kernel says an interface is: a ``network``, or a virtual ``bridge`` or ``tunnel``.
    A bridge that a network card belongs to carries the home network, so it counts as one."""
    folder = sys_net / name
    if (folder / "bridge").is_dir():
        cards = [port for port in folder.glob("brif/*") if (sys_net / port.name / "device").exists()]
        return "network" if cards else "bridge"
    try:
        devtype = (folder / "uevent").read_text()
    except OSError:
        devtype = ""
    if (folder / "tun_flags").exists() or "DEVTYPE=wireguard" in devtype:
        return "tunnel"
    return "network"


def interfaces(sys_net: Path = Path("/sys/class/net")) -> list[Interface]:
    """The interfaces that are up and their addresses, from getifaddrs(3), as the receiver's WebRTC
    library reads them (``ip`` is not in the Flatpak). Loopback and IPv6 link-local are left out:
    they are not offered to phones."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.freeifaddrs.argtypes = [ctypes.POINTER(_IfAddrs)]
    first = ctypes.POINTER(_IfAddrs)()
    if libc.getifaddrs(ctypes.byref(first)) != 0:
        return []
    found: dict[str, Interface] = {}
    entry = first
    while entry:
        item, entry = entry.contents, entry.contents.next
        usable = item.addr and item.netmask and item.flags & IFF_UP
        if not usable or _family(item.addr) not in (socket.AF_INET, socket.AF_INET6):
            continue
        family = _family(item.addr)
        address = ipaddress.ip_address(_packed_address(item.addr, family))
        if address.is_loopback or (address.version == 6 and address.is_link_local):
            continue
        prefix = int.from_bytes(_packed_address(item.netmask, family)).bit_count()
        name = item.name.decode(errors="replace")
        card = found.setdefault(name, Interface(name, interface_kind(name, sys_net)))
        card.addresses.append(ipaddress.ip_interface(f"{address}/{prefix}"))
    libc.freeifaddrs(first)
    return list(found.values())


def offered(cards: list[Interface]) -> list[Interface]:
    """The interfaces whose home-network addresses the receiver offers to a phone that mirrors."""
    lan = [card for card in cards if any(is_lan(a.ip) for a in card.addresses)]
    return [card for card in lan if not VIRTUAL_INTERFACES.match(card.name)] or lan


def describe_interface(card: Interface) -> str:
    """Home-network addresses by family; public ones only counted (this text gets shared)."""
    parts = []
    for version in (4, 6):
        lan = [str(a.ip) for a in card.addresses if a.version == version and is_lan(a.ip)]
        public = sum(a.version == version and not is_lan(a.ip) for a in card.addresses)
        if lan:
            parts.append(f"IPv{version} {', '.join(lan)}")
        if public:
            parts.append(f"{public} other IPv{version} address(es), not offered")
    return f"{card.name}: {'; '.join(parts)}"


def check_interfaces(cards: list[Interface]) -> list[Finding]:
    if not cards:
        return [
            Finding("fail", "The TV has no network address", "Connect it to the network; see docs/NETWORK.md")
        ]
    used = offered(cards)
    found = [Finding("ok", f"Mirroring offers phones {describe_interface(card)}") for card in used]
    if not used:
        what = "The TV has no home-network address: phones cannot mirror their screen"
        found.append(Finding("warn", what, "Mirroring never uses a public address; see docs/NETWORK.md"))
    if not any(a.version == 4 and is_lan(a.ip) for card in cards for a in card.addresses):
        found.append(
            Finding(
                "warn",
                "The TV has no private IPv4 address",
                "Phones reach the receiver over IPv4 only; give the TV a home-network IPv4 address",
            )
        )
    virtual = [f"{card.name} ({card.kind})" for card in used if card.kind != "network"]
    if virtual:
        found.append(
            Finding(
                "warn",
                f"Mirroring also offers addresses of virtual interfaces: {', '.join(virtual)}",
                "Harmless when mirroring connects: phones skip addresses that do not answer. If it "
                "does not connect, try with containers, virtual machines and VPNs stopped",
            )
        )
    real = [card.name for card in used if card.kind == "network"]
    if len(real) > 1:
        found.append(
            Finding(
                "warn",
                f"The TV is on more than one network: {', '.join(real)}",
                "The phone must reach at least one of them, and the TV must answer the same way back. "
                "If mirroring does not connect, keep only one connected",
            )
        )
    return found


def check_lan_listener(cards: list[Interface], port: int) -> list[Finding]:
    """Whether the receiver listens on the TV's own network address, not only on loopback. A
    connection from the TV to itself does not pass the network, so this says nothing about it."""
    lan = [a.ip for card in cards if card.kind == "network" for a in card.addresses if a.version == 4]
    lan = [address for address in lan if is_lan(address)]
    if not lan or not listening("127.0.0.1", port):  # nothing to try, or check_ports has said so
        return []
    if any(listening(str(address), port) for address in lan):
        return [Finding("ok", f"The receiver listens on the TV's network address too (port {port})")]
    return [
        Finding(
            "warn",
            f"Port {port} answers on this TV only, not on its network address",
            'Is "native_host" set in receiver.json? Phones need the default, 0.0.0.0',
        )
    ]


def mirror_ports(places: Places) -> tuple[str | None, list[Finding]]:
    """The owner's port range in ``media/mirror.json``, as the receiver reads it when it starts: any
    mistake there means no range at all, which a firewall set up for one would then block."""
    path = places.config / "media" / "mirror.json"
    if not path.exists():
        return None, []
    try:
        value = json.loads(path.read_text()).get("ports")
        if value is None:
            return None, []
        first, last = (int(n) for n in re.fullmatch(r"\s*(\d{1,5})\s*-\s*(\d{1,5})\s*", value).groups())
        if not 1024 <= first <= last <= 65535:
            raise ValueError
    except (OSError, ValueError, AttributeError, TypeError):
        what = "media/mirror.json is not usable: mirroring takes any UDP port the system picks"
        advice = 'It should read {"ports": "47800-47819"}, between 1024 and 65535; then restart the receiver'
        return None, [Finding("warn", what, advice)]
    return f"{first}-{last}", [Finding("ok", f"Mirroring uses UDP {first}-{last} (media/mirror.json)")]


def udp_binds(address: Address, ports: str | None = None) -> bool:
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    first, last = (int(n) for n in ports.split("-")) if ports else (0, 0)
    for port in range(first, last + 1):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.bind((str(address), port))
                return True
        except OSError:
            continue
    return False


def check_udp(cards: list[Interface], ports: str | None = None) -> list[Finding]:
    """Bind a UDP port on each address as the receiver does for each mirror; nothing is sent."""
    addresses = [(card.name, a.ip) for card in cards for a in card.addresses if is_lan(a.ip)]
    refused = sorted({name for name, address in addresses if not udp_binds(address, ports)})
    if not addresses:
        return []  # check_interfaces has said so
    if not refused:
        return [Finding("ok", "UDP ports for mirroring can be opened on every address")]
    advice = "An address that is still being set up refuses for a moment; run this again"
    if ports:
        advice += f". Or every port of {ports} is taken: choose others in media/mirror.json"
    return [
        Finding(
            "warn" if len(refused) < len({name for name, _ in addresses}) else "fail",
            f"No UDP port for mirroring could be opened on {', '.join(refused)}",
            advice,
        )
    ]


def udp_ports(proc: Path = Path("/proc"), ports: str | None = None) -> str:
    """The range mirroring's UDP ports come from, as ``first-last``: the owner's, or the system's."""
    if ports:
        return ports
    try:
        first, last = (proc / "sys/net/ipv4/ip_local_port_range").read_text().split()
    except (OSError, ValueError):
        return "32768-60999"  # Linux's default
    return f"{first}-{last}"


def system_unit_active(unit: str) -> bool | None:
    """Whether a unit of the system (not the user) is active; None when systemd cannot be asked."""
    if shutil.which("systemctl") is None:
        return None
    try:
        done = subprocess.run(
            ["systemctl", "is-active", unit], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    answer = done.stdout.strip()
    return answer == "active" if answer in ("active", "inactive", "failed", "unknown") else None


def ufw_enabled(conf: Path = Path("/etc/ufw/ufw.conf")) -> bool | None:
    """ufw's own setting (its unit is active even while the firewall is off); None if not readable."""
    try:
        lines = conf.read_text().splitlines()
    except FileNotFoundError:
        return False  # not installed
    except OSError:
        return None
    return any(line.strip().lower() == "enabled=yes" for line in lines)


def check_firewall(
    kind: str,
    port: int,
    conf: Path = Path("/etc/ufw/ufw.conf"),
    proc: Path = Path("/proc"),
    ports: str | None = None,
) -> list[Finding]:
    """Which firewall is on, as far as an ordinary user can tell. Its rules need root to read."""
    needs = f"Phones need TCP {port} and UDP {udp_ports(proc, ports)} into the TV"
    rules = "sudo ufw status verbose, sudo firewall-cmd --list-all or sudo nft list ruleset"
    if kind == SANDBOX:
        what = "The TV's firewall cannot be checked from inside the Flatpak"
        return [Finding("warn", what, f"{needs}. To see its rules, on the TV: {rules}")]
    states = {
        "ufw": ufw_enabled(conf),
        "firewalld": system_unit_active("firewalld.service"),
        "nftables": system_unit_active("nftables.service"),
    }
    on = [name for name, state in states.items() if state]
    unknown = [name for name, state in states.items() if state is None]
    if on:
        what = f"A firewall is on ({', '.join(on)}); its rules cannot be read without root"
        return [Finding("warn", what, f"{needs}; see docs/NETWORK.md. To see the rules: {rules}")]
    if unknown:
        what = f"Could not check the firewall ({', '.join(unknown)})"
        return [Finding("warn", what, f"{needs}. To see its rules: {rules}")]
    what = "ufw, firewalld and nftables are off (rules other programs add need root to see)"
    return [Finding("ok", what)]


def check_webrtc(kind: str, places: Places, location=None, python: str = sys.executable) -> list[Finding]:
    """aiortc, which receives the phone's screen: loaded with the receiver's own Python, or, for the
    Flatpak seen from the host, found in its files."""
    if kind == FLATPAK:
        files = (location or flatpak_location)()
        version = package_version([files / "files"], "aiortc") if files is not None else None
        how = "is in the Flatpak"
    else:
        command = str(places.data / "current/bin/python") if kind == NATIVE else python
        try:
            done = subprocess.run(
                [command, "-c", "import aiortc; print(aiortc.__version__)"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            version = done.stdout.strip() if done.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            version = None
        how = "loads"
    if version:
        return [Finding("ok", f"aiortc {version} {how}: phones can mirror their screen")]
    return [
        Finding(
            "warn",
            "aiortc is missing or does not load: phones cannot mirror their screen",
            "Install the latest release: couchloom-cast-update --now",
        )
    ]


def default_sink() -> str | None:
    """The name of the default sound output, or None when no sound server answers."""
    for command in (["pactl", "get-default-sink"], ["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"]):
        if shutil.which(command[0]) is None:
            continue
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0 and done.stdout.strip():
            return done.stdout.strip()
    return None


def check_pulse(kind: str) -> list[Finding]:
    """The library the receiver plays a mirroring phone's sound with. From the host, the Flatpak's is
    its runtime's own; the picture is mirrored without it all the same."""
    if kind == FLATPAK:
        return []
    try:
        ctypes.CDLL("libpulse-simple.so.0")
    except OSError:
        what = "libpulse-simple is missing: a phone's screen is mirrored without its sound"
        return [Finding("warn", what, "Install PulseAudio's client libraries (libpulse0 on KDE neon)")]
    return [Finding("ok", "libpulse-simple loads: a phone's sound can play while it mirrors")]


def check_sound() -> list[Finding]:
    """The default output exists; its name is not printed (a Bluetooth one carries its address)."""
    if shutil.which("pactl") is None and shutil.which("wpctl") is None:
        what = "Could not check the sound output (neither pactl nor wpctl is here)"
        return [Finding("warn", what, "Play something on the TV to hear whether it has sound")]
    sink = default_sink()
    if sink is None or "auto_null" in sink:
        what = "No sound output" if sink else "The sound server (PipeWire or PulseAudio) does not answer"
        advice = "Run this in the TV's own session, and pick an output in System Settings → Sound"
        return [Finding("warn", what, advice)]
    return [Finding("ok", f"The TV has a sound output{' (HDMI)' if 'hdmi' in sink.lower() else ''}")]


def route_source(peer: Address) -> tuple[Address | None, int]:
    """The TV's address the system would use towards ``peer`` (connecting a UDP socket sends
    nothing), or None and the error number."""
    family = socket.AF_INET if peer.version == 4 else socket.AF_INET6
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.connect((str(peer), 9))
            return ipaddress.ip_address(sock.getsockname()[0]), 0
    except OSError as error:
        return None, error.errno or 0


def phone_connected(peer: Address, port: int, proc: Path = Path("/proc")) -> bool | None:
    """Whether ``peer`` has a TCP connection to the receiver now; None when that cannot be read.
    ``/proc/net/tcp`` writes an address as the hexadecimal of its 32 bits in the machine's order."""
    try:
        rows = (proc / "net/tcp").read_text().splitlines()[1:]
    except OSError:
        return None
    if peer.version == 6:
        return False  # the receiver listens on IPv4
    remote = f"{struct.unpack('=I', peer.packed)[0]:08X}"
    for row in rows:
        _, local, other, state = row.split()[:4]
        if state == "01" and local.endswith(f":{port:04X}") and other.startswith(f"{remote}:"):
            return True
    return False


def ping(peer: Address) -> bool | None:
    """Whether ``peer`` answers a ping; None when this place has no usable ``ping``."""
    if shutil.which("ping") is None:
        return None
    try:
        done = subprocess.run(
            ["ping", "-n", "-c", "3", "-W", "2", str(peer)], capture_output=True, timeout=20, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {0: True, 1: False}.get(done.returncode)


def check_peer(
    text: str, cards: list[Interface], port: int, proc: Path = Path("/proc"), ports: str | None = None
) -> list[Finding]:
    """What the TV can tell about its way to one phone, and what it cannot."""
    try:
        peer = ipaddress.ip_address(text)
    except ValueError:
        return [Finding("fail", "--peer needs the phone's IP address", "On the phone: Wi-Fi → its network")]
    found = []
    if not is_lan(peer):
        what = "The phone's address is not a home-network one: mirroring does not use it"
        found.append(Finding("warn", what, "Use its private address, on Wi-Fi and without a VPN"))
    source, error = route_source(peer)
    if source is None:
        reason = errno.errorcode.get(error, "error")
        return [*found, Finding("fail", f"The TV has no route to the phone ({reason})", "Check the router")]
    networks = [(card.name, a) for card in cards for a in card.addresses if a.version == peer.version]
    way = next((name for name, a in networks if a.ip == source), "another interface")
    if any(peer in a.network for _, a in networks):
        found.append(Finding("ok", f"The phone is on the TV's own network (through {way})"))
    else:
        what = f"The phone is on another network, reached through a router (through {way})"
        advice = (
            "Finding the TV by itself does not cross a router: enter its address on the phone. The "
            f"router must let the phone reach the TV on TCP {port} and UDP {udp_ports(proc, ports)}; see "
            "docs/NETWORK.md"
        )
        found.append(Finding("warn", what, advice))
    connected = phone_connected(peer, port, proc)
    if connected:
        found.append(Finding("ok", f"The phone is connected to the receiver now (TCP {port} gets through)"))
    elif connected is False:
        what = "The phone is not connected to the receiver at this moment"
        found.append(Finding("warn", what, "Open Couchloom Cast on the phone, then run this again"))
    answered = ping(peer)
    if answered:
        found.append(Finding("ok", "The phone answers a ping from the TV"))
    elif answered is None:
        found.append(Finding("warn", "Could not ping the phone from here", "Run ping on the TV itself"))
    else:
        what = "The phone does not answer a ping"
        found.append(Finding("warn", what, "Not proof of a fault: phones and routers may drop pings"))
    # Always said, so that nobody reads the lines above as more than they are.
    what = "Not checked: whether mirroring's UDP gets from the phone to the TV"
    advice = "Only mirroring shows it: start it and look for 'ICE completed' in the receiver's log"
    return [*found, Finding("warn", what, advice)]


def check_network(kind: str, places: Places, port: int, peer: str | None = None) -> list[Finding]:
    cards = interfaces()
    ports, configured = mirror_ports(places)
    return [
        *check_interfaces(cards),
        *check_lan_listener(cards, port),
        *configured,
        *check_udp(offered(cards), ports),
        *check_firewall(kind, port, ports=ports),
        *(check_peer(peer, cards, port, ports=ports) if peer is not None else []),
    ]


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="couchloom-cast-doctor", description=__doc__.splitlines()[0])
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--native-port", type=int)
    parser.add_argument("--browser-port", type=int)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--peer",
        metavar="ADDRESS",
        help="also check the TV's way to the phone with this IP address (pings it three times)",
    )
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
    native = args.native_port or int(read_json(places.config / "receiver.json").get("native_port", 8771))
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
        *check_sound_hold(places),
        *check_identity(places),
        *check_browser(places, args.offline),
        *check_ui_module(kind=kind),
        *check_players(kind),
        *check_extractor(kind, places),
        *check_webrtc(kind, places),
        *check_pulse(kind),
        *check_sound(),
        *check_network(kind, places, native, args.peer),
        *check_updates(kind, places),
    ]
    if args.json:
        print(json.dumps([f.__dict__ for f in findings], indent=2))
    else:
        print("\n".join(f.line() for f in findings))
    return 1 if any(f.level == "fail" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(run())
