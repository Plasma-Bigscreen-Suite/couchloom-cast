#!/usr/bin/env python3
"""Move the Flatpak's UxPlay to the newest release, as a pull request somebody reads and merges.

Dependabot cannot read a Flatpak manifest, so .github/workflows/uxplay-update.yml runs this once a
day instead. It follows Dependabot's rules here: only full releases, a week old or more, and one
pull request per release, which CI checks (the flatpak job builds that UxPlay and runs it). A pull
request that was closed is not opened again. UxPlay has no other interface than the lines it
prints, so unlike yt-dlp's updates these are never merged by themselves.

    couchloom_uxplay_bump.py                           say which release is pinned and which is due
    couchloom_uxplay_bump.py --write                   also change the manifest in this checkout
    couchloom_uxplay_bump.py --pull-request OWNER/REPO open the pull request

Needs ``gh`` with a token (GH_TOKEN). Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

UPSTREAM = "FDH2/UxPlay"
MANIFEST = "packaging/flatpak/io.github.plasmabigscreensuite.CouchloomCast.yml"
ROOT = Path(__file__).resolve().parents[2]
COOLDOWN = dt.timedelta(days=7)
TAG = re.compile(r"v(\d+(?:\.\d+)+)")
PIN = re.compile(
    r"(?P<head>url: https://github\.com/FDH2/UxPlay\.git\n\s+tag: )(?P<tag>v[\d.]+)"
    r"(?P<middle>\n\s+commit: )(?P<commit>[0-9a-f]{40})\n"
)
BODY = """\
Updates [UxPlay](https://github.com/{upstream}), the AirPlay program in the Flatpak, from {old} to {new}.

- [Release notes](https://github.com/{upstream}/releases/tag/{new})
- [Changes](https://github.com/{upstream}/compare/{old}...{new})

The tag was resolved to commit `{commit}`. CI builds this UxPlay into the Flatpak, runs it there and
checks its options, its GStreamer elements and its licence.

Before merging, look in the changes for:

- log lines the receiver reads (`media/src/couchloom_media/airplay_output.py` and `airplay_log.py`);
- new libraries it needs, and licences that changed.

After the merge the TV gets it with its next nightly update.
"""


def gh(endpoint: str, method: str = "GET", data: Any = None, missing: Any = None) -> Any:
    """One GitHub API call; ``missing`` is the answer for a 404 (without it, that is an error)."""
    command = ["gh", "api", "--method", method, endpoint, *(["--input", "-"] if data is not None else [])]
    done = subprocess.run(
        command,
        input=None if data is None else json.dumps(data),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if done.returncode:
        if missing is not None and "HTTP 404" in done.stderr:
            return missing
        raise SystemExit(f"gh api {method} {endpoint}: {done.stderr.strip()}")
    return json.loads(done.stdout)


def number(tag: str) -> tuple[int, ...]:
    found = TAG.fullmatch(tag)
    return tuple(int(part) for part in found[1].split(".")) if found else ()


def pinned(manifest: str) -> re.Match[str]:
    found = PIN.findall(manifest)
    if len(found) != 1:
        raise SystemExit(f"{MANIFEST} does not pin UxPlay once by tag and commit")
    return PIN.search(manifest)  # type: ignore[return-value]


def due(releases: list[dict], current: str, now: dt.datetime) -> str | None:
    """The newest full release that is newer than ``current`` and has been out for a week."""
    tags = [
        release["tag_name"]
        for release in releases
        if not (release["draft"] or release["prerelease"])
        and number(release["tag_name"]) > number(current)
        and now - dt.datetime.fromisoformat(release["published_at"]) >= COOLDOWN
    ]
    return max(tags, key=number, default=None)


def commit_of(tag: str) -> str:
    target = gh(f"repos/{UPSTREAM}/git/ref/tags/{tag}")["object"]
    if target["type"] == "tag":  # an annotated tag names its commit
        target = gh(f"repos/{UPSTREAM}/git/tags/{target['sha']}")["object"]
    return target["sha"]


def bumped(manifest: str, tag: str, commit: str) -> str:
    pinned(manifest)
    return PIN.sub(lambda m: f"{m['head']}{tag}{m['middle']}{commit}\n", manifest)


def open_pull_request(repo: str, old: str, new: str, commit: str) -> str:
    """Branch, commit and pull request through the API, so nothing of this checkout is pushed. A run
    that was cut off is picked up where it ended."""
    branch = f"deps/uxplay-{new}"
    owner = repo.split("/")[0]
    if pulls := gh(f"repos/{repo}/pulls?state=all&head={owner}:{branch}"):
        return f"{pulls[0]['html_url']} is already there ({pulls[0]['state']})"
    base = gh(f"repos/{repo}")["default_branch"]
    if not gh(f"repos/{repo}/git/ref/heads/{branch}", missing={}):
        tip = gh(f"repos/{repo}/git/ref/heads/{base}")["object"]["sha"]
        gh(f"repos/{repo}/git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": tip})
    title = f"fix(deps): bump UxPlay from {old[1:]} to {new[1:]}"
    file = gh(f"repos/{repo}/contents/{MANIFEST}?ref={branch}")
    before = base64.b64decode(file["content"]).decode()
    after = bumped(before, new, commit)
    if after != before:
        content = base64.b64encode(after.encode()).decode()
        change = {"message": title, "content": content, "sha": file["sha"], "branch": branch}
        gh(f"repos/{repo}/contents/{MANIFEST}", "PUT", change)
    body = BODY.format(upstream=UPSTREAM, old=old, new=new, commit=commit)
    pull = gh(f"repos/{repo}/pulls", "POST", {"title": title, "head": branch, "base": base, "body": body})
    return f"opened {pull['html_url']}"


def run(argv: list[str] | None = None, root: Path = ROOT, now: dt.datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--pull-request", metavar="OWNER/REPO")
    args = parser.parse_args(argv)
    path = root / MANIFEST
    manifest = path.read_text(encoding="utf-8")
    current = pinned(manifest)["tag"]
    new = due(gh(f"repos/{UPSTREAM}/releases?per_page=50"), current, now or dt.datetime.now(dt.UTC))
    if new is None:
        print(f"UxPlay {current} is pinned; no newer release is due")
        return 0
    commit = commit_of(new)
    print(f"UxPlay {current} is pinned; {new} is due (commit {commit})")
    if args.write:
        path.write_text(bumped(manifest, new, commit), encoding="utf-8")
    if args.pull_request:
        print(open_pull_request(args.pull_request, current, new, commit))
    return 0


if __name__ == "__main__":
    sys.exit(run())
