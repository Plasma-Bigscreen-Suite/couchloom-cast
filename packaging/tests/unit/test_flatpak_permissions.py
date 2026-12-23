"""The Flatpak's permissions, read from the manifest: every D-Bus service the code talks to is
granted, and the README explains each one. (The bundle's own tests run in CI only.)"""

import re
from pathlib import Path

PACKAGING = Path(__file__).resolve().parents[2]

MANIFEST = PACKAGING / "flatpak/io.github.plasmabigscreensuite.CouchloomCast.yml"
README = PACKAGING / "flatpak/README.md"
SOURCES = ("integrations/src", "adapters/src", "tv/src")


def granted() -> list[str]:
    text = MANIFEST.read_text().split("finish-args:", 1)[1].split("cleanup-commands:", 1)[0]
    return re.findall(r"^  - (--\S+)$", text, re.M)


def test_every_service_the_code_talks_to_is_granted():
    code = "".join(
        path.read_text()
        for source in SOURCES
        for path in (PACKAGING.parent / source).rglob("*.py")
        if "testing" not in path.parts
    )
    # a service's own name, not its interfaces ("org.bigscreen.Bridge.Control")
    names = set(re.findall(r'"(org\.bigscreen\.[A-Z][a-z]+)"', code))
    assert {"org.bigscreen.Ambient", "org.bigscreen.Bridge", "org.bigscreen.Remote"} <= names
    own = {"org.bigscreen.Cast"}
    assert {f"--talk-name={n}" for n in names - own} <= set(granted())
    assert "--own-name=org.bigscreen.Cast" in granted()


def test_the_readme_explains_each_permission_and_no_other():
    table = README.read_text().split("## Permissions", 1)[1].split("\n## ", 1)[0]
    rows = [line.split(" | ")[0] for line in table.splitlines() if line.startswith("| `")]
    assert sorted(re.findall(r"`(--[^`]+)`", "".join(rows))) == sorted(granted())
