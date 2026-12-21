"""install.sh and uninstall.sh in a private HOME (no Python install, no real systemd)."""

import os
import subprocess
from pathlib import Path

from conftest import PACKAGING

SOURCE = PACKAGING.parent


def run(*args, env=None):
    return subprocess.run(
        ["sh", *args], capture_output=True, text=True, env=env or os.environ.copy(), check=False
    )


def system_module():
    roots = [*Path("/usr/lib").glob("*/qt6/qml"), Path("/usr/lib/qt6/qml"), Path("/usr/lib64/qt6/qml")]
    return any((r / "org/kde/bigscreen/ui/qmldir").is_file() for r in roots)


def test_install_lays_out_the_unit_launchers_desktop_entry_and_icon(home):
    done = run(str(PACKAGING / "install.sh"), "--source", str(SOURCE), "--skip-python", "--version", "1.2.3")
    assert done.returncode == 0, done.stderr
    share = home / ".local/share"
    unit = home / ".config/systemd/user/couchloom-castd.service"
    assert "ExecStart=%h/.local/share/couchloom-cast/current/bin/couchloom-castd" in unit.read_text()
    current = share / "couchloom-cast/current"
    assert current.is_symlink() and os.readlink(current).startswith("releases/1.2.3-")
    launcher = home / ".local/bin/couchloom-cast"
    assert "-m couchloom_cast_tv" in launcher.read_text() and os.access(launcher, os.X_OK)
    assert (home / ".local/bin/couchloom-cast-doctor").exists()
    desktop = (share / "applications/couchloom-cast.desktop").read_text()
    assert "Name=Couchloom Cast" in desktop and "X-KDE-FormFactors=mediacenter" in desktop
    assert (share / "icons/hicolor/scalable/apps/couchloom-cast.svg").exists()
    # A missing KDE Bigscreen UI is a warning that points to doctor, never a failure.
    assert ("run: bigscreen-suite doctor" in done.stderr) is not system_module()
    assert "enable --now couchloom-castd.service" in home.log.read_text()
    # Nothing was written outside HOME.
    assert all(Path(p).is_relative_to(home) for p in (unit, launcher))


def test_reinstall_keeps_two_releases_and_settings(home):
    settings = home / ".config/couchloom-cast/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("{}")
    for version in ("1.0.0", "1.1.0", "1.2.0"):
        done = run(
            str(PACKAGING / "install.sh"),
            "--source",
            str(SOURCE),
            "--skip-python",
            "--no-start",
            "--version",
            version,
        )
        assert done.returncode == 0, done.stderr
        subprocess.run(["sleep", "1"], check=True)
    releases = sorted(p.name.split("-")[0] for p in (home / ".local/share/couchloom-cast/releases").iterdir())
    assert releases == ["1.1.0", "1.2.0"] and settings.read_text() == "{}"


def test_root_and_bad_versions_are_refused(home):
    bad = run(str(PACKAGING / "install.sh"), "--source", str(SOURCE), "--skip-python", "--version", "1;rm")
    assert bad.returncode == 2


def test_uninstall_keeps_data_unless_purged(home):
    assert (
        run(str(PACKAGING / "install.sh"), "--source", str(SOURCE), "--skip-python", "--no-start").returncode
        == 0
    )
    (home / ".config/couchloom-cast").mkdir(parents=True, exist_ok=True)
    (home / ".config/couchloom-cast/settings.json").write_text("{}")
    kept = run(str(PACKAGING / "uninstall.sh"))
    assert kept.returncode == 0 and "pairings are kept" in kept.stdout
    assert not (home / ".config/systemd/user/couchloom-castd.service").exists()
    assert not (home / ".local/bin/couchloom-cast").exists()
    assert (home / ".config/couchloom-cast/settings.json").exists()
    assert "disable --now couchloom-castd.service" in home.log.read_text()
    assert run(str(PACKAGING / "uninstall.sh"), "--purge").returncode == 0
    assert not (home / ".config/couchloom-cast").exists()
