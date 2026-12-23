#!/usr/bin/env python3
"""Turn the Flatpak's hashed lock into flatpak-builder sources, so the build installs exactly the
locked files and never resolves or downloads anything itself.

    python3 pydeps.py [--lock requirements.txt --lock ../yt-dlp/requirements.txt] [--out python-deps.json]

For each pinned package and each architecture the Flatpak is built for, it picks the file that
pip would install on the runtime (CPython 3.13, glibc 2.42): a wheel for that architecture, a
pure-Python wheel, or else the source archive. Only files whose sha256 is in the lock are
considered, so PyPI cannot hand over anything the lock did not pin. A file used on every
architecture is listed once; the others carry ``only-arches``. The lock itself is a source too:
the module installs with ``pip --require-hashes -r requirements.txt --no-index`` from these
files, so pip checks every hash once more inside the build. By default it reads two locks: this
folder's ``requirements.txt`` and ``packaging/yt-dlp/requirements.txt`` (yt-dlp, which Dependabot
updates daily); a package pinned in both is refused.

Needs the ``packaging`` library (in the CI lock) and PyPI's JSON API (file URLs are not in the
lock). The output is generated at build time (packaging/flatpak/build.sh) and not committed, so a
Dependabot update of requirements.txt reaches the next build by itself.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from packaging.markers import Marker
from packaging.tags import Tag
from packaging.utils import canonicalize_name, parse_wheel_filename

HERE = Path(__file__).resolve().parent
LOCKS = (HERE / "requirements.txt", HERE.parent / "yt-dlp" / "requirements.txt")
ARCHES = ("x86_64", "aarch64")
PYTHON = (3, 13)
GLIBC = (2, 42)

Fetch = Callable[[str], dict]


@dataclass
class Pin:
    name: str
    version: str
    hashes: set[str] = field(default_factory=set)
    marker: str | None = None


def parse_lock(text: str) -> list[Pin]:
    """The ``name==version [; marker]`` entries of a ``--generate-hashes`` lock with their hashes."""
    pins: list[Pin] = []
    for raw in text.replace("\\\n", " ").splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith(("#", "-")):
            continue
        requirement, _, options = line.partition(" --hash=")
        options = "--hash=" + options if options else ""
        spec, _, marker = requirement.partition(";")
        name, _, version = spec.strip().partition("==")
        if not version:
            raise ValueError(f"not pinned with ==: {spec.strip()}")
        hashes = {word.split(":", 1)[1] for word in options.split() if word.startswith("--hash=sha256:")}
        if not hashes:
            raise ValueError(f"no sha256 hash for {name}")
        pins.append(Pin(canonicalize_name(name), version.strip(), hashes, marker.strip() or None))
    return pins


def environment(arch: str) -> dict[str, str]:
    """PEP 508 marker values of the Flatpak's Python on ``arch``."""
    version = "{}.{}".format(*PYTHON)
    return {
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        "python_version": version,
        "python_full_version": version + ".0",
        "implementation_version": version + ".0",
        "sys_platform": "linux",
        "platform_system": "Linux",
        "os_name": "posix",
        "platform_machine": arch,
    }


def applies(pin: Pin, arch: str) -> bool:
    return pin.marker is None or Marker(pin.marker).evaluate(environment(arch))


def _platform_fits(platform: str, arch: str) -> bool:
    if platform == "any":
        return True
    legacy = {"manylinux1": (2, 5), "manylinux2010": (2, 12), "manylinux2014": (2, 17)}
    for prefix, glibc in legacy.items():
        if platform == f"{prefix}_{arch}":
            return glibc <= GLIBC
    head = "manylinux_"
    if not platform.startswith(head) or not platform.endswith("_" + arch):
        return False
    major, _, minor = platform[len(head) : -len(arch) - 1].partition("_")
    return major.isdigit() and minor.isdigit() and (int(major), int(minor)) <= GLIBC


def _tag_rank(tag: Tag, arch: str) -> int | None:
    """Lower is better, as pip prefers: this CPython's own ABI, then the stable ABI, then pure."""
    if not _platform_fits(tag.platform, arch):
        return None
    cp = "cp{}{}".format(*PYTHON)
    if tag.interpreter == cp and tag.abi == cp:
        return 0
    if tag.abi == "abi3" and tag.interpreter.startswith("cp3"):
        minor = tag.interpreter[3:]
        return 1 if minor.isdigit() and int(minor) <= PYTHON[1] else None
    if tag.abi == "none" and tag.interpreter in ("py3", "py{}{}".format(*PYTHON), cp):
        return 2 if tag.platform != "any" else 3
    return None


def wheel_rank(filename: str, arch: str) -> int | None:
    """How well the wheel ``filename`` fits the runtime on ``arch``; None if pip would not use it."""
    ranks = [r for tag in parse_wheel_filename(filename)[3] if (r := _tag_rank(tag, arch)) is not None]
    return min(ranks) if ranks else None


def choose(pin: Pin, files: list[dict], arch: str) -> dict:
    """The locked file pip would install for ``pin`` on ``arch``."""
    locked = [f for f in files if f.get("digests", {}).get("sha256") in pin.hashes]
    wheels = [
        (rank, f["filename"], f)
        for f in locked
        if f["filename"].endswith(".whl") and (rank := wheel_rank(f["filename"], arch)) is not None
    ]
    if wheels:
        return min(wheels, key=lambda item: item[:2])[2]
    sdists = sorted((f["filename"], f) for f in locked if f["filename"].endswith((".tar.gz", ".zip")))
    if sdists:
        return sdists[0][1]
    raise SystemExit(f"{pin.name}=={pin.version}: no locked file fits CPython 3.13 on {arch}")


def sources(pin: Pin, files: list[dict], arches=ARCHES) -> list[dict]:
    chosen = {arch: choose(pin, files, arch) for arch in arches if applies(pin, arch)}
    by_file: dict[str, list[str]] = {}
    for arch, file in chosen.items():
        by_file.setdefault(file["filename"], []).append(arch)
    result = []
    for used_on in by_file.values():
        file = chosen[used_on[0]]
        entry = {"type": "file", "url": file["url"], "sha256": file["digests"]["sha256"]}
        if len(used_on) < len(arches):
            entry["only-arches"] = used_on
        result.append(entry)
    return result


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.load(response)


def fetch_json(url: str, get: Fetch = _get_json, sleep=time.sleep, attempts: int = 5) -> dict:
    """PyPI's JSON API with a few retries: one dropped connection must not fail a release."""
    for attempt in range(1, attempts + 1):
        try:
            return get(url)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            if attempt == attempts:
                raise
            print(f"retrying {url}: {error}", file=sys.stderr)
            sleep(2**attempt)
    raise ValueError("attempts must be at least 1")


def module(locks: list[Path], fetch: Fetch = fetch_json, base: Path | None = None) -> dict:
    """The flatpak-builder module that installs the locks' packages. ``base`` is the folder of the
    module file (the locks' paths are written relative to it): the first lock's by default."""
    base = base or locks[0].parent
    entries: list[dict] = []
    names: list[str] = []
    seen: set[str] = set()
    for index, lock in enumerate(locks):
        for pin in parse_lock(lock.read_text(encoding="utf-8")):
            if pin.name in seen:
                raise ValueError(f"{pin.name} is pinned in more than one lock")
            seen.add(pin.name)
            files = fetch(f"https://pypi.org/pypi/{pin.name}/{pin.version}/json")["urls"]
            entries.extend(sources(pin, files))
        name = lock.name if index == 0 else f"lock{index}-{lock.name}"
        source = {"type": "file", "path": os.path.relpath(lock, base)}
        entries.append(source if index == 0 else {**source, "dest-filename": name})
        names.append(name)
    install = (
        'pip3 install --no-index --find-links="file://${PWD}" --require-hashes --no-build-isolation'
        " --prefix=${FLATPAK_DEST} " + " ".join(f"-r {n}" for n in names)
    )
    return {"name": "python-deps", "buildsystem": "simple", "build-commands": [install], "sources": entries}


def main(argv: list[str] | None = None, fetch: Fetch = fetch_json) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lock", type=Path, action="append", help="repeatable (default: both locks)")
    parser.add_argument("--out", type=Path, default=HERE / "python-deps.json")
    args = parser.parse_args(argv)
    locks = args.lock or list(LOCKS)
    result = module(locks, fetch, args.out.resolve().parent)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{args.out}: {len(result['sources']) - len(locks)} files for {', '.join(ARCHES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
