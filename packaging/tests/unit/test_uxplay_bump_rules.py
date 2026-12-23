"""Which UxPlay release is due, and what changes in the manifest."""

import datetime as dt

import couchloom_uxplay_bump as bump
import pytest

NOW = dt.datetime(2026, 12, 23, tzinfo=dt.UTC)


def release(tag, days=30, **changes):
    published = (NOW - dt.timedelta(days=days)).isoformat().replace("+00:00", "Z")
    return {"tag_name": tag, "draft": False, "prerelease": False, "published_at": published, **changes}


@pytest.mark.parametrize(
    ("releases", "newest"),
    [
        ([], None),
        ([release("v1.73.7"), release("v1.73.6")], None),  # the pinned one and an older one
        ([release("v1.73.8"), release("v1.73.10"), release("v1.73.9")], "v1.73.10"),
        ([release("v1.74")], "v1.74"),
        ([release("v1.74", days=6), release("v1.73.8")], "v1.73.8"),  # not out for a week yet
        ([release("v1.74", prerelease=True), release("v1.75", draft=True)], None),
        ([release("v2-test"), release("nightly")], None),
    ],
)
def test_the_newest_full_release_after_a_week(releases, newest):
    assert bump.due(releases, "v1.73.7", NOW) == newest


def test_only_the_pin_changes():
    manifest = (bump.ROOT / bump.MANIFEST).read_text(encoding="utf-8")
    old = bump.pinned(manifest)
    changed = bump.bumped(manifest, "v9.9", "f" * 40)
    assert bump.pinned(changed)["tag"] == "v9.9" and bump.pinned(changed)["commit"] == "f" * 40
    assert changed.replace("v9.9", old["tag"]).replace("f" * 40, old["commit"]) == manifest


@pytest.mark.parametrize("times", [0, 2])
def test_a_manifest_without_exactly_one_pin_is_refused(times):
    pin = f"url: https://github.com/FDH2/UxPlay.git\n  tag: v1.0\n  commit: {'0' * 40}\n"
    with pytest.raises(SystemExit, match="does not pin UxPlay once"):
        bump.pinned(pin * times)
