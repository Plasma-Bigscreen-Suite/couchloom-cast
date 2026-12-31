#!/usr/bin/env python3
"""couchloom-cast-update: install a newer Couchloom Cast release, never while something plays.

Run by the host's systemd user units (packaging/systemd): ``couchloom-cast-update.timer`` every
night, and ``couchloom-cast-update.path`` when a ``request`` file appears in the folder the
receiver shares with the host: the TV app's Update now, or the receiver itself, which asks once
after a start-up or waking when the last run did not end with the TV up to date (``"auto": true``;
receiver/src/couchloom_receiver/updates.py). Standard library only, so the host's python3 runs it
for the Flatpak as well as for the per-user install.

It asks GitHub for this repository's latest release and nothing else (no telemetry), compares it
with the installed version and never goes back to an older one. It downloads over HTTPS, checks
the files' SHA-256 before anything is installed, asks the receiver over its local UI socket
whether something is playing, mirroring or receiving a file (and waits, every 10 minutes for up
to 4 hours, as Bigscreen Bridge's updater does), installs, and restarts the receiver only when it
installed something. A second run while one is at work ends at once; a run cut off half way
leaves the installed version as it was (``flatpak install`` and install.sh switch over only at
the end), and one cut off after that is finished by the next run (the ``installing`` file). Each
step is written to ``state.json`` next to the request, which the receiver shows on the TV.

    couchloom-cast-update            what the timer and the path unit run
    couchloom-cast-update --now      a person asked: do not wait for playback to end
    couchloom-cast-update --check    only say whether there is a newer release
    couchloom-cast-update --init     only record the installed version (install.sh runs this)
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import http.client
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

APP = "couchloom-cast"
APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"
REPO = "Plasma-Bigscreen-Suite/couchloom-cast"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
RECEIVER = "couchloom-castd.service"
TIMER = "couchloom-cast-update.timer"
# Host files the Flatpak carries for itself (packaging/flatpak/README.md), refreshed after an update.
FLATPAK_FILES = {
    "couchloom-castd.service": "units",
    "couchloom-cast-update.service": "units",
    "couchloom-cast-update.timer": "units",
    "couchloom-cast-update.path": "units",
    "couchloom-cast-update": "bin",
}
FLATPAK, USER = "flatpak", "user"
# Installing a newer bundle over the installed app (packaging/tests/integration/test_flatpak_bundle.py
# runs exactly this against a real bundle with a newer commit).
FLATPAK_INSTALL = ["flatpak", "install", "--user", "--bundle", "--noninteractive", "--or-update", "-y"]
WAIT_SECONDS = 600
MAX_WAITS = 24  # 24 x 10 minutes = 4 hours
STEP_SECONDS = 5  # while waiting, how often a new request is looked for
# A run nobody pressed for often starts as the TV wakes, before its network is back.
NETWORK_WAITS = (5, 10, 15, 30)
# "Stop what plays" is meant for what plays now: systemd can hold a request back for 5 minutes.
FORCE_SECONDS = 120
UNKNOWN = "unknown"  # the receiver is there but does not say whether something plays
VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


class UpdateError(Exception):
    """A run that ends without installing; ``reason`` is one of the contract's UPDATE_REASONS."""

    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


class Unreachable(UpdateError):
    """No answer from GitHub at all, as before the network is up."""


class Skipped(Exception):
    """A run that stops because it should not go on now: ``reason`` is ``busy`` or ``auto_off``."""

    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def now_iso(clock: Callable[[], float] = time.time) -> str:
    return dt.datetime.fromtimestamp(clock(), dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_version(text: str | None) -> tuple[int, int, int] | None:
    match = VERSION.fullmatch(text or "")
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


# -- where things are ------------------------------------------------------------------------------


@dataclass
class Places:
    kind: str
    home: Path
    config: Path  # the receiver's config folder (settings.json)
    data: Path  # the receiver's data folder (update/ lives here)
    runtime: Path  # the receiver's runtime folder (ui.sock)
    units: Path
    bin: Path

    @property
    def folder(self) -> Path:
        return self.data / "update"

    @classmethod
    def for_kind(cls, kind: str, env: dict[str, str] | None = None) -> Places:
        env = dict(os.environ if env is None else env)
        home = Path(env.get("HOME") or Path.home())
        config_home = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
        runtime = Path(env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        units, binary = config_home / "systemd/user", home / ".local/bin"
        if kind == FLATPAK:
            var = home / ".var/app" / APP_ID
            return cls(
                kind,
                home,
                var / "config" / APP,
                var / "data" / APP,
                runtime / "app" / APP_ID / APP,
                units,
                binary,
            )
        data_home = Path(env.get("XDG_DATA_HOME") or home / ".local/share")
        return cls(kind, home, config_home / APP, data_home / APP, runtime / APP, units, binary)


def install_kind(env: dict[str, str] | None = None) -> str | None:
    """Which install the receiver's unit runs: the Flatpak, the per-user install, or neither."""
    env = dict(os.environ if env is None else env)
    home = Path(env.get("HOME") or Path.home())
    unit = Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "systemd/user" / RECEIVER
    try:
        text = unit.read_text()
    except OSError:
        return None
    if f"flatpak run --command=couchloom-castd {APP_ID}" in text:
        return FLATPAK
    return USER if "couchloom-cast/current/bin/couchloom-castd" in text else None


# -- the state file the receiver reads -------------------------------------------------------------


@dataclass
class State:
    path: Path
    clock: Callable[[], float] = time.time
    values: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        try:
            values = json.loads(self.path.read_text())
        except (OSError, ValueError):
            values = {}
        self.values = values if isinstance(values, dict) else {}

    def write(self, **changes: Any) -> None:
        """Merge ``changes`` and write the whole file at once (the receiver never sees half of it)."""
        if "phase" in changes:
            changes.setdefault("phase_at", now_iso(self.clock))
        self.values.update(changes)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}")
        try:
            temporary.write_text(json.dumps(self.values, indent=1, sort_keys=True) + "\n")
            os.replace(temporary, self.path)
        except OSError:  # a full disk
            temporary.unlink(missing_ok=True)
            raise

    def finish(self, outcome: str, trigger: str, *, reason=None, detail=None, to=None) -> None:
        self.write(
            phase="idle",
            last={
                "outcome": outcome,
                "reason": reason,
                "detail": detail,
                "from": self.values.get("version"),
                "to": to,
                "trigger": trigger,
                "at": now_iso(self.clock),
            },
        )


def request_files(places: Places) -> dict[str, Path]:
    """Where the path unit looks for a request: this install's folder and the other one's."""
    return {
        kind: (places if kind == places.kind else Places.for_kind(kind, {"HOME": str(places.home)})).folder
        / "request"
        for kind in (FLATPAK, USER)
    }


def take_request(places: Places) -> dict | None:
    """The receiver's request, removed so the path unit does not start the updater again for it. A
    request left in the other install's folder is removed too: nothing else would ever take it."""
    found = None
    for kind, path in request_files(places).items():
        if not path.exists():
            continue
        try:
            body = json.loads(path.read_text())
        except (OSError, ValueError):
            body = {}
        with contextlib.suppress(OSError):
            path.unlink()
        if kind == places.kind:
            found = body if isinstance(body, dict) else {}
    return found


def forced(request: dict | None, clock: Callable[[], float]) -> bool:
    """Whether a person has just confirmed that the update may stop what plays."""
    if not request or request.get("force") is not True:
        return False
    try:
        at = dt.datetime.fromisoformat(str(request.get("at"))).timestamp()
    except ValueError:
        return False
    return abs(clock() - at) <= FORCE_SECONDS


def auto_enabled(places: Places) -> bool:
    try:
        settings = json.loads((places.config / "settings.json").read_text())
    except (OSError, ValueError):
        return True
    return not (isinstance(settings, dict) and settings.get("update.auto") is False)


def timer_enabled(runner: Runner) -> bool:
    """False when the nightly timer was turned off on the host (install.sh --no-auto-update, or
    systemctl). Only a run a person asked for goes on then: neither the receiver's request after a
    start-up, which cannot see the timer, nor systemd's retry of an Update now that failed."""
    return runner(["systemctl", "--user", "is-enabled", TIMER]).returncode == 0


def automatic(places: Places, runner: Runner) -> bool:
    return auto_enabled(places) and timer_enabled(runner)


# -- asking the receiver whether something plays ---------------------------------------------------


def receiver_busy(sock: Path, timeout: float = 5.0) -> str | None:
    """``update.status`` over ui.sock: what an update would interrupt, or None. Without a receiver
    nothing can be interrupted; one that is there and does not answer in time is ``UNKNOWN``."""
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(timeout)
            client.connect(str(sock))
            client.sendall(json.dumps({"id": "updater", "command": "update.status"}).encode() + b"\n")
            reader = client.makefile("rb")
            for line in reader:
                message = json.loads(line)
                if message.get("id") == "updater":
                    busy = (message.get("result") or {}).get("busy") if message.get("ok") else None
                    return busy if isinstance(busy, str) else None
    except TimeoutError:
        return UNKNOWN
    except (OSError, ValueError):
        return None
    return None


# -- GitHub ----------------------------------------------------------------------------------------


class HttpsOnly(urllib.request.HTTPRedirectHandler):
    """GitHub sends downloads on to its file servers; never anywhere that is not HTTPS."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise UpdateError("no_release", "GitHub redirected to a page that is not HTTPS")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, accept: str = "application/vnd.github+json") -> bytes:
    if not url.startswith("https://"):
        raise UpdateError("no_release", "Refusing a download that is not HTTPS")
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "couchloom-cast-update"})
    opener = urllib.request.build_opener(HttpsOnly)
    try:
        with opener.open(request, timeout=60) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        if error.code in (403, 429):
            raise UpdateError("rate_limited", "GitHub rate limit reached; trying again next time") from error
        if error.code == 404:
            raise UpdateError(
                "no_release", f"GitHub answered HTTP 404 for {url.rsplit('/', 1)[-1]}"
            ) from error
        raise UpdateError("offline", f"GitHub answered HTTP {error.code}") from error
    except (OSError, http.client.HTTPException) as error:  # URLError, a timeout, a download cut short
        raise Unreachable("offline", f"GitHub unreachable ({type(error).__name__})") from error


def latest_release(get: Callable[[str], bytes]) -> tuple[str, dict[str, str]]:
    """The latest release's version and its files (name -> download address on GitHub)."""
    try:
        release = json.loads(get(LATEST))
    except ValueError as error:
        raise UpdateError("no_release", "Unreadable answer from GitHub") from error
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if not parse_version(tag) or release.get("draft") or release.get("prerelease"):
        raise UpdateError("no_release", f"The latest release has an unexpected tag ({str(tag)[:40]})")
    files = {}
    for asset in release.get("assets") or []:
        url = str(asset.get("browser_download_url") or "")
        if url.startswith(f"{DOWNLOADS}{tag}/"):
            files[str(asset.get("name"))] = url
    return tag.removeprefix("v"), files


def ask_github(world: World, patient: bool) -> tuple[str, dict[str, str]]:
    """``latest_release``; a ``patient`` run gives the network a minute to come up first."""
    for seconds in NETWORK_WAITS if patient else ():
        try:
            return latest_release(world.get)
        except Unreachable:
            world.say(f"GitHub is not reachable yet; trying again in {seconds} seconds")
            world.sleep(seconds)
    return latest_release(world.get)


def checked(data: bytes, sums: str, name: str) -> bytes:
    """``data`` when its SHA-256 is the one ``sums`` (sha256sum format) gives for ``name``."""
    wanted = None
    for line in sums.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name:
            wanted = parts[0].lower()
    if wanted is None or hashlib.sha256(data).hexdigest() != wanted:
        raise UpdateError("checksum", f"{name} does not match its checksum")
    return data


# -- the two installs ------------------------------------------------------------------------------

Runner = Callable[..., subprocess.CompletedProcess]


def run_quiet(command: list[str], **options: Any) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, check=False, timeout=1800, **options)


def installed_version(places: Places, runner: Runner = run_quiet) -> str | None:
    if places.kind == FLATPAK:
        done = runner(["flatpak", "info", "--user", APP_ID])
        for line in (done.stdout or "").splitlines() if done.returncode == 0 else []:
            key, _, value = line.strip().partition(":")
            if key.strip() == "Version" and parse_version(value.strip()):
                return value.strip()
        return None
    # install.sh names each release folder <version>-<timestamp> and points "current" at it.
    with contextlib.suppress(OSError):
        version = os.readlink(places.data / "current").rsplit("/", 1)[-1].rsplit("-", 1)[0]
        return version if parse_version(version) else None
    return None


def machine() -> str:
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine())


def download(
    places: Places, version: str, files: dict[str, str], get: Callable[..., bytes], arch: str
) -> Path:
    """The release's file for this install, checked, in ``update/work``. Returns its path."""
    if places.kind == FLATPAK:
        name, sums = f"{APP}-{version}-{arch}.flatpak", f"{APP}-{version}-{arch}.flatpak.sha256"
    else:
        name, sums = f"{APP}-{version}.tar.gz", "SHA256SUMS"
    if name not in files or sums not in files:
        raise UpdateError("no_package", f"Release {version} has no {name}")
    work = places.folder / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    data = checked(
        get(files[name], "application/octet-stream"),
        get(files[sums], "application/octet-stream").decode(),
        name,
    )
    path = work / name
    path.write_bytes(data)
    return path


def unpack(archive: Path, dest: Path) -> Path:
    """The release tarball's one top folder, unpacked into ``dest`` (no links, nothing outside)."""
    try:
        with tarfile.open(archive) as tar:
            tops = {Path(member.name).parts[0] for member in tar.getmembers() if member.name}
            if len(tops) != 1:
                raise UpdateError("install_failed", f"{archive.name} is not one folder")
            tar.extractall(dest, filter="data")
    except (tarfile.TarError, OSError) as error:
        raise UpdateError(
            "install_failed", f"Could not unpack {archive.name}: {type(error).__name__}"
        ) from error
    return dest / tops.pop()


def install(places: Places, version: str, path: Path, runner: Runner = run_quiet) -> None:
    if places.kind == FLATPAK:
        done = runner([*FLATPAK_INSTALL, str(path)])
        if done.returncode != 0:
            raise UpdateError("install_failed", f"flatpak install exited with {done.returncode}")
        refresh_host_files(places, runner)
    else:
        top = unpack(path, places.folder / "work")
        script = top / "packaging" / "install.sh"
        done = runner(["sh", str(script), "--package", str(top), "--version", version, "--no-start"])
        if done.returncode != 0:
            raise UpdateError("install_failed", f"install.sh exited with {done.returncode}")
    runner(["systemctl", "--user", "daemon-reload"])


def refresh_host_files(places: Places, runner: Runner = run_quiet) -> None:
    """The units and this updater as the new Flatpak carries them (install.sh --flatpak does the
    same). A file the Flatpak does not have is left as it is."""
    for name, where in FLATPAK_FILES.items():
        done = runner(["flatpak", "run", "--command=cat", APP_ID, f"/app/share/{APP}/{name}"])
        if done.returncode != 0 or not done.stdout:
            continue
        folder = places.units if where == "units" else places.bin
        folder.mkdir(parents=True, exist_ok=True)
        temporary = folder / f".{name}.new"
        temporary.write_text(done.stdout)
        temporary.chmod(0o755 if where == "bin" else 0o644)
        os.replace(temporary, folder / name)


# -- one run ---------------------------------------------------------------------------------------


@dataclass
class World:
    """Everything a run touches outside its own files; tests pass stand-ins."""

    get: Callable[..., bytes] = fetch
    runner: Runner = run_quiet
    busy: Callable[[Path], str | None] = receiver_busy
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    arch: Callable[[], str] = machine
    say: Callable[[str], None] = lambda line: print(line, flush=True)


@dataclass
class Leave:
    """What a run may do: whether a person asked for it, whether it may stop what plays, and how
    often it still waits (4 hours in all)."""

    asked: bool
    force: bool
    waits: Iterator[int]


def doing(busy: str, still: str = "") -> str:
    return f"The assistant is{still} in use" if busy == "assistant" else f"Something is{still} {busy}"


def wait_until_free(places: Places, state: State, leave: Leave, world: World) -> None:
    """Return once nothing plays (or a person asked to go ahead); ``Skipped`` when something still
    plays after the last wait. A receiver that never says is updated then: it hangs."""
    while True:
        busy = None if leave.force else world.busy(places.runtime / "ui.sock")
        if busy is None:
            return
        if next(leave.waits, None) is None:
            if busy == UNKNOWN:
                return
            raise Skipped("busy", f"{doing(busy, ' still')}; trying again at the next start-up or tonight")
        state.write(phase="waiting")
        what = "The receiver does not answer" if busy == UNKNOWN else doing(busy)
        world.say(f"{what}; looking again in {WAIT_SECONDS // 60} minutes")
        for _ in range(WAIT_SECONDS // STEP_SECONDS):
            world.sleep(STEP_SECONDS)
            request = take_request(places)
            if request is not None:
                # Update now, pressed while this run waits: go ahead when the person said so,
                # else look again now (the TV app only asks without `force` when nothing plays).
                state.write(started_at=now_iso(world.clock))
                leave.force = forced(request, world.clock)
                leave.asked = leave.asked or request.get("auto") is not True
                break


def run(places: Places, *, now: bool = False, check: bool = False, world: World | None = None) -> int:
    world = world or World()
    places.folder.mkdir(parents=True, exist_ok=True)
    with open(places.folder / "lock", "w") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                # The path unit would start this again at once, and again, for a request that is
                # still there, until systemd gives up on both units: wait for the other run instead.
                if not any(path.exists() for path in request_files(places).values()):
                    world.say("Another update is already running")
                    return 0
                world.sleep(STEP_SECONDS)
        return _run(places, now=now, check=check, world=world)


def _run(places: Places, *, now: bool, check: bool, world: World) -> int:
    state = State(places.folder / "state.json", world.clock)
    request = take_request(places)
    trigger = "manual" if now or check else "timer"
    if request is not None and request.get("auto") is not True:
        trigger = "request"  # one after a start-up is an automatic run, as the timer's
    if trigger == "timer" and not timer_enabled(world.runner):
        world.say(f"Automatic updates are off ({TIMER})")
        return 0
    leave = Leave(trigger != "timer", now or forced(request, world.clock), iter(range(MAX_WAITS)))
    result: dict[str, Any]
    code = 0
    try:
        state.write(phase="checking", started_at=now_iso(world.clock), install=places.kind)
        result = _update(places, state, trigger, leave, check, world)
    except Skipped as skipped:
        world.say(skipped.detail)
        result = {"outcome": "skipped", "reason": skipped.reason}
        if skipped.reason == "busy":
            result["to"] = state.values.get("latest")
    except UpdateError as error:
        world.say(f"Update failed: {error.detail}")
        result = {"outcome": "failed", "reason": error.reason, "detail": error.detail[:300]}
        # The unit tries a network failure again in 5 minutes (Restart=on-failure), as an automatic
        # run: not when those are off. Everything else waits for the next start-up or night.
        if error.reason == "offline":
            code = int(trigger == "manual" or automatic(places, world.runner))
    except (OSError, subprocess.SubprocessError) as error:  # a full disk, a flatpak that hangs
        # Never the error's own text: it names files and whole command lines.
        what = type(error).__name__
        if isinstance(error, OSError) and error.errno is not None:
            what += f" (errno {error.errno})"
        world.say(f"Update failed: {what}")
        result = {"outcome": "failed", "reason": "install_failed", "detail": what}
    # The download goes first: on a full disk it is what leaves room to write the result.
    shutil.rmtree(places.folder / "work", ignore_errors=True)
    try:
        if result:
            state.finish(trigger=trigger, **result)
            if result["outcome"] == "updated":  # after the result, whose "from" is the old version
                state.write(version=result["to"])
        else:
            state.write(phase="idle")
    except OSError as error:
        # The receiver sees a run that stopped half way, and asks for another after a start-up.
        world.say(f"The result could not be written (errno {error.errno})")
    return code


def _update(
    places: Places, state: State, trigger: str, leave: Leave, check: bool, world: World
) -> dict[str, Any]:
    """The run itself. Returns what ``State.finish`` records; nothing for ``--check``."""
    installed = installed_version(places, world.runner)
    state.write(version=installed)
    if not leave.asked and not auto_enabled(places):
        raise Skipped("auto_off", "Automatic updates are off (TV preferences)")
    if installed is None:
        raise UpdateError("unknown_version", "Cannot tell which version is installed")
    latest, files = ask_github(world, patient=trigger == "timer")
    state.write(latest=latest, checked_at=now_iso(world.clock))
    # There from before an install until the receiver has been restarted on it. install.sh is run
    # again for the per-user install, so that needs the same release; the Flatpak has all it needs.
    marker = places.folder / "installing"
    newer = parse_version(latest) > parse_version(installed)
    cut_off = not newer and marker.exists() and (places.kind == FLATPAK or latest == installed)
    if not newer and not cut_off:
        world.say(f"Couchloom Cast {installed} is up to date (latest release: {latest})")
        return {"outcome": "up_to_date"}
    if check:
        world.say(
            f"Couchloom Cast {latest} is out ({installed} is installed)"
            if newer
            else f"The update to Couchloom Cast {installed} was cut off; the next run finishes it"
        )
        return {}
    wait_until_free(places, state, leave, world)
    if cut_off and places.kind == FLATPAK:
        world.say(f"Finishing the update to Couchloom Cast {installed}, which was cut off")
        state.write(phase="installing")
        latest = installed
        refresh_host_files(places, world.runner)
        world.runner(["systemctl", "--user", "daemon-reload"])
    else:
        state.write(phase="downloading")
        path = download(places, latest, files, world.get, world.arch())
        # Looked at again: something may have started during the download, and the owner may have
        # turned automatic updates off while this run waited.
        wait_until_free(places, state, leave, world)
        if not leave.asked and not automatic(places, world.runner):
            raise Skipped("auto_off", "Automatic updates were turned off meanwhile")
        state.write(phase="installing")
        world.say(f"Installing Couchloom Cast {latest} ({installed} is installed)")
        with open(marker, "w") as file:
            file.write(latest + "\n")
            file.flush()
            os.fsync(file.fileno())  # it is for a power cut
        install(places, latest, path, world.runner)
        shutil.rmtree(places.folder / "work", ignore_errors=True)
    # Something may have started during the install too. The old receiver goes on meanwhile; if it
    # still plays after the last wait, the next run finishes this one.
    wait_until_free(places, state, leave, world)
    state.write(phase="restarting")
    world.runner(["systemctl", "--user", "restart", RECEIVER])
    marker.unlink(missing_ok=True)
    world.say(f"Couchloom Cast {latest} is installed")
    return {"outcome": "updated", "to": latest}


def main(argv: list[str] | None = None, env: dict[str, str] | None = None, world: World | None = None) -> int:
    parser = argparse.ArgumentParser(prog="couchloom-cast-update", description=__doc__.splitlines()[0])
    parser.add_argument("--now", action="store_true", help="do not wait for playback to end")
    parser.add_argument("--check", action="store_true", help="only say whether there is a newer release")
    parser.add_argument("--init", action="store_true", help="only record the installed version")
    args = parser.parse_args(argv)
    kind = install_kind(env)
    if kind is None:
        print("Couchloom Cast's receiver service is not installed; nothing to update.", file=sys.stderr)
        return 1
    places = Places.for_kind(kind, env)
    if args.init:
        state = State(places.folder / "state.json")
        state.write(version=installed_version(places), install=kind)
        if "phase" not in state.values:
            state.write(phase="idle")
        return 0
    return run(places, now=args.now, check=args.check, world=world)


if __name__ == "__main__":
    sys.exit(main())
