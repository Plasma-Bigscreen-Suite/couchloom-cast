"""The UxPlay bump as it runs in its workflow, with a stand-in ``gh`` that answers from a file: a
listing of upstream releases, and this repository's branches, files and pull requests."""

import base64
import datetime as dt
import json
import os
import subprocess
import sys

import couchloom_uxplay_bump as bump
import pytest

NOW = dt.datetime(2026, 12, 23, tzinfo=dt.UTC)
REPO = "example/couchloom-cast"
COMMIT = "a" * 40
GH = """\
import json, os, sys
folder = os.environ["FAKE_GH"]
method, endpoint = sys.argv[3], sys.argv[4]
data = json.load(sys.stdin) if "--input" in sys.argv else None
with open(os.path.join(folder, "calls"), "a") as f:
    f.write(json.dumps([method, endpoint, data]) + "\\n")
with open(os.path.join(folder, "answers")) as f:
    answers = json.load(f)
if f"{method} {endpoint}" not in answers:
    sys.exit("gh: Not Found (HTTP 404)")
print(json.dumps(answers[f"{method} {endpoint}"]))
"""


@pytest.fixture
def github(tmp_path, monkeypatch):
    """The stand-in, a checkout that pins v1.73.7, and an upstream that has v1.74."""
    binary = tmp_path / "bin" / "gh"
    binary.parent.mkdir()
    binary.write_text(f"#!{sys.executable}\n{GH}")
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", f"{binary.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_GH", str(tmp_path))
    text = bump.bumped((bump.ROOT / bump.MANIFEST).read_text(encoding="utf-8"), "v1.73.7", "0" * 40)

    class GitHub:
        root = tmp_path / "checkout"
        manifest = root / bump.MANIFEST
        branch = "deps/uxplay-v1.74"
        answers = {  # noqa: RUF012
            f"GET repos/{bump.UPSTREAM}/releases?per_page=50": [
                {
                    "tag_name": "v1.74",
                    "draft": False,
                    "prerelease": False,
                    "published_at": "2026-12-01T00:00:00Z",
                }
            ],
            f"GET repos/{bump.UPSTREAM}/git/ref/tags/v1.74": {"object": {"type": "tag", "sha": "b" * 40}},
            f"GET repos/{bump.UPSTREAM}/git/tags/{'b' * 40}": {"object": {"type": "commit", "sha": COMMIT}},
            f"GET repos/{REPO}": {"default_branch": "main"},
            f"GET repos/{REPO}/pulls?state=all&head=example:{branch}": [],
            f"GET repos/{REPO}/git/ref/heads/main": {"object": {"sha": "c" * 40}},
            f"POST repos/{REPO}/git/refs": {},
            f"GET repos/{REPO}/contents/{bump.MANIFEST}?ref={branch}": {
                "content": base64.b64encode(text.encode()).decode(),
                "sha": "d" * 40,
            },
            f"PUT repos/{REPO}/contents/{bump.MANIFEST}": {},
            f"POST repos/{REPO}/pulls": {"html_url": "https://github.example/pull/1"},
        }

        def run(self, *args):
            (tmp_path / "answers").write_text(json.dumps(self.answers))
            return bump.run(list(args), root=self.root, now=NOW)

        def writes(self):
            calls = [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()]
            return {f"{m} {e}": d for m, e, d in calls if m != "GET"}

    made = GitHub()
    made.answers = dict(made.answers)
    made.manifest.parent.mkdir(parents=True)
    made.manifest.write_text(text, encoding="utf-8")
    return made


def test_it_says_what_is_due_and_changes_nothing(github, capsys):
    before = github.manifest.read_text()
    assert github.run() == 0
    assert f"v1.73.7 is pinned; v1.74 is due (commit {COMMIT})" in capsys.readouterr().out
    assert github.manifest.read_text() == before and not github.writes()


def test_it_changes_the_checkout_when_asked(github, capsys):
    assert github.run("--write") == 0
    pin = bump.pinned(github.manifest.read_text())
    assert (pin["tag"], pin["commit"]) == ("v1.74", COMMIT)
    assert github.run() == 0
    assert "no newer release is due" in capsys.readouterr().out


def test_it_opens_one_pull_request(github, capsys):
    assert github.run("--pull-request", REPO) == 0
    assert "opened https://github.example/pull/1" in capsys.readouterr().out
    writes = github.writes()
    assert writes[f"POST repos/{REPO}/git/refs"] == {"ref": f"refs/heads/{github.branch}", "sha": "c" * 40}
    change = writes[f"PUT repos/{REPO}/contents/{bump.MANIFEST}"]
    assert (change["branch"], change["sha"]) == (github.branch, "d" * 40)
    assert bump.pinned(base64.b64decode(change["content"]).decode())["commit"] == COMMIT
    pull = writes[f"POST repos/{REPO}/pulls"]
    assert pull["title"] == change["message"] == "fix(deps): bump UxPlay from 1.73.7 to 1.74"
    assert (pull["head"], pull["base"]) == (github.branch, "main")
    assert "compare/v1.73.7...v1.74" in pull["body"] and COMMIT in pull["body"]


def test_one_that_is_there_or_was_closed_is_left_alone(github, capsys):
    github.answers[f"GET repos/{REPO}/pulls?state=all&head=example:{github.branch}"] = [
        {"html_url": "https://github.example/pull/1", "state": "closed"}
    ]
    assert github.run("--pull-request", REPO) == 0
    assert "already there (closed)" in capsys.readouterr().out and not github.writes()


def test_a_run_that_was_cut_off_is_finished(github):
    key = f"GET repos/{REPO}/contents/{bump.MANIFEST}?ref={github.branch}"
    done = bump.bumped(github.manifest.read_text(), "v1.74", COMMIT)
    github.answers[key] = {"content": base64.b64encode(done.encode()).decode(), "sha": "e" * 40}
    github.answers[f"GET repos/{REPO}/git/ref/heads/{github.branch}"] = {"object": {"sha": "f" * 40}}
    assert github.run("--pull-request", REPO) == 0
    assert list(github.writes()) == [f"POST repos/{REPO}/pulls"]


def test_an_error_of_github_ends_the_run(github):
    del github.answers[f"GET repos/{bump.UPSTREAM}/git/ref/tags/v1.74"]
    with pytest.raises(SystemExit, match=r"git/ref/tags/v1\.74: gh: Not Found"):
        github.run()


def test_it_runs_as_a_program():
    script = bump.ROOT / "packaging/uxplay/couchloom_uxplay_bump.py"
    helped = subprocess.run(
        [sys.executable, str(script), "--help"], capture_output=True, text=True, timeout=60
    )
    assert helped.returncode == 0 and "--pull-request OWNER/REPO" in helped.stdout
