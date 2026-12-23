"""release-files.sh with a pip that downloads nothing: what goes into the release a TV installs."""

import os
import shutil
import subprocess
import sys
import tarfile

import pytest
from conftest import PACKAGING, stub

# "pip wheel" of one part, or of all wheels with their dependencies, and "pip download" of yt-dlp.
PIP = """
echo "$*" >> "$PIP_LOG"
case "$*" in
"- "*) exec "$REAL_PYTHON" "$@" ;;
*" download "*) for last; do :; done; : > "$last/yt_dlp-2026.12.12-py3-none-any.whl" ;;
*" --no-deps "*) for last; do :; done; : > "$6/couchloom_${last##*/}-0.1.0-py3-none-any.whl" ;;
*) while [ "$1" != -c ]; do shift; done; cp "$2" "$PIP_LOG.pins"; : > "$4/aiortc-1.18.0-py3-none-any.whl" ;;
esac
"""


def test_the_release_can_mirror_with_the_versions_ci_tested(tmp_path, monkeypatch):
    tar = subprocess.run(["tar", "--version"], capture_output=True, text=True, check=False).stdout
    if "GNU tar" not in tar or shutil.which("sha256sum") is None:
        if os.environ.get("CI"):
            pytest.fail("needs GNU tar and sha256sum")
        pytest.skip("releases are built on Linux: needs GNU tar and sha256sum")
    log = tmp_path / "pip.log"
    monkeypatch.setenv("PIP_LOG", str(log))
    monkeypatch.setenv("REAL_PYTHON", sys.executable)
    monkeypatch.setenv("PYTHON", str(stub(tmp_path / "bin", "python", PIP)))
    script = PACKAGING / "scripts/release-files.sh"
    done = subprocess.run(
        ["sh", str(script), "1.2.3", str(tmp_path / "dist")], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    [everything] = [line for line in log.read_text().splitlines() if " -c " in line]
    assert "/couchloom_media-0.1.0-py3-none-any.whl[mirror]" in everything
    assert everything.count("[") == 1 and everything.count(".whl") == 6
    pins = (tmp_path / "pip.log.pins").read_text().splitlines()
    assert {pin.split("==")[0] for pin in pins} >= {"aiortc", "aioice", "av", "aiohttp", "yt-dlp"}
    with tarfile.open(tmp_path / "dist/couchloom-cast-1.2.3.tar.gz") as release:
        locked = release.extractfile("couchloom-cast-1.2.3/wheels/requirements.txt").read().decode()
    assert "aiortc==1.18.0" in locked and "couchloom_media==0.1.0" in locked
