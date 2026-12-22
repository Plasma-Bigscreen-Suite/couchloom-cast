"""install.sh and uninstall.sh in a private HOME (no Python install, no real systemd)."""

import os
import subprocess
from pathlib import Path

from conftest import PACKAGING, stub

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


# -- the Flatpak (install.sh --flatpak, uninstall.sh --flatpak, get.sh --flatpak) -----------------

APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"
UNIT = (PACKAGING / "flatpak/couchloom-castd.service").read_text()


def fake_flatpak(home, folder: Path) -> Path:
    """A ``flatpak`` that records its arguments and, for ``run --command=cat``, prints the unit the
    real Flatpak carries (packaging/flatpak/couchloom-castd.service)."""
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "flatpak.log"
    unit = folder / "unit.service"
    unit.write_text(UNIT)
    stub(
        folder,
        "flatpak",
        f'echo "$*" >> "{log}"\n'
        f'case "$*" in "run --command=cat {APP_ID} /app/share/couchloom-cast/couchloom-castd.service") '
        f'cat "{unit}" ;; esac\n',
    )
    return log


def with_path(folder: Path) -> dict:
    env = os.environ.copy()
    env["PATH"] = f"{folder}:{env['PATH']}"
    return env


def test_the_flatpak_is_installed_with_its_service(home, tmp_path):
    log = fake_flatpak(home, tmp_path / "fp")
    bundle = tmp_path / "couchloom-cast-1.2.3-x86_64.flatpak"
    bundle.write_bytes(b"bundle")
    done = run(str(PACKAGING / "install.sh"), "--flatpak", str(bundle), env=with_path(tmp_path / "fp"))
    assert done.returncode == 0, done.stderr
    calls = log.read_text().splitlines()
    assert (
        calls[0]
        == "remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo"
    )
    assert calls[1] == f"install --user -y --noninteractive --reinstall {bundle}"
    unit = home / ".config/systemd/user/couchloom-castd.service"
    assert unit.read_text() == UNIT and (unit.stat().st_mode & 0o777) == 0o644
    assert f"ExecStart=/usr/bin/flatpak run --command=couchloom-castd {APP_ID}" in UNIT
    assert "enable --now couchloom-castd.service" in home.log.read_text()
    # No per-user program is laid out for the Flatpak.
    assert not (home / ".local/share/couchloom-cast").exists() and not (home / ".local/bin").exists()


def test_the_flatpak_takes_over_the_per_user_installs_pairings_once(home, tmp_path):
    assert (
        run(str(PACKAGING / "install.sh"), "--source", str(SOURCE), "--skip-python", "--no-start").returncode
        == 0
    )
    (home / ".config/couchloom-cast").mkdir(parents=True, exist_ok=True)
    (home / ".config/couchloom-cast/settings.json").write_text('{"tv.name": "Den"}')
    (home / ".local/share/couchloom-cast/identity.cert.pem").write_text("identity")
    (home / ".local/share/couchloom-cast/.secret").write_text("hidden file")
    fake_flatpak(home, tmp_path / "fp")
    bundle = tmp_path / "b.flatpak"
    bundle.write_bytes(b"bundle")
    done = run(
        str(PACKAGING / "install.sh"), "--flatpak", str(bundle), "--no-start", env=with_path(tmp_path / "fp")
    )
    assert done.returncode == 0 and "Copied the settings and pairings" in done.stdout
    var = home / f".var/app/{APP_ID}"
    assert (var / "config/couchloom-cast/settings.json").read_text() == '{"tv.name": "Den"}'
    assert (var / "data/couchloom-cast/identity.cert.pem").read_text() == "identity"
    assert (var / "data/couchloom-cast/.secret").exists()
    assert (
        not (var / "data/couchloom-cast/releases").exists()
        and not (var / "data/couchloom-cast/current").exists()
    )
    # The Flatpak's unit replaced the per-user one: one receiver, the Flatpak's.
    assert "flatpak run" in (home / ".config/systemd/user/couchloom-castd.service").read_text()
    # A second install never overwrites what the Flatpak has made of its own data since.
    (var / "config/couchloom-cast/settings.json").write_text('{"tv.name": "Flatpak"}')
    again = run(
        str(PACKAGING / "install.sh"), "--flatpak", str(bundle), "--no-start", env=with_path(tmp_path / "fp")
    )
    assert again.returncode == 0 and "Copied" not in again.stdout
    assert (var / "config/couchloom-cast/settings.json").read_text() == '{"tv.name": "Flatpak"}'
    # Removing the per-user install leaves the Flatpak's service in place.
    removed = run(str(PACKAGING / "uninstall.sh"))
    assert removed.returncode == 0 and (home / ".config/systemd/user/couchloom-castd.service").exists()
    assert not (home / ".local/share/couchloom-cast/releases").exists()


def test_the_flatpak_install_refuses_what_it_cannot_use(home, tmp_path):
    missing = run(str(PACKAGING / "install.sh"), "--flatpak", str(tmp_path / "none.flatpak"))
    assert missing.returncode == 2 and "No such Flatpak bundle" in missing.stderr
    bundle = tmp_path / "b.flatpak"
    bundle.write_bytes(b"bundle")
    env = os.environ.copy()
    env["PATH"] = str(tmp_path / "empty")
    no_flatpak = subprocess.run(
        ["/bin/sh", str(PACKAGING / "install.sh"), "--flatpak", str(bundle)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert no_flatpak.returncode == 1 and "needs flatpak" in no_flatpak.stderr
    # A Flatpak without the unit file (not ours, or broken) leaves no unit behind.
    stub(tmp_path / "other", "flatpak", "exit 0\n")
    broken = run(str(PACKAGING / "install.sh"), "--flatpak", str(bundle), env=with_path(tmp_path / "other"))
    assert broken.returncode == 1 and "no service file" in broken.stderr
    assert not list((home / ".config/systemd/user").iterdir())


def test_uninstalling_the_flatpak(home, tmp_path):
    log = fake_flatpak(home, tmp_path / "fp")
    bundle = tmp_path / "b.flatpak"
    bundle.write_bytes(b"bundle")
    assert (
        run(
            str(PACKAGING / "install.sh"), "--flatpak", str(bundle), env=with_path(tmp_path / "fp")
        ).returncode
        == 0
    )
    var = home / f".var/app/{APP_ID}/config/couchloom-cast"
    var.mkdir(parents=True)
    kept = run(str(PACKAGING / "uninstall.sh"), "--flatpak", env=with_path(tmp_path / "fp"))
    assert kept.returncode == 0 and "settings and pairings are kept" in kept.stdout
    assert not (home / ".config/systemd/user/couchloom-castd.service").exists()
    assert "disable --now couchloom-castd.service" in home.log.read_text()
    assert f"uninstall --user -y --noninteractive {APP_ID}" in log.read_text()
    assert var.exists()
    purged = run(str(PACKAGING / "uninstall.sh"), "--flatpak", "--purge", env=with_path(tmp_path / "fp"))
    assert purged.returncode == 0 and not (home / ".var/app" / APP_ID).exists()
    assert f"uninstall --user -y --noninteractive --delete-data {APP_ID}" in log.read_text()
    assert run(str(PACKAGING / "uninstall.sh"), "--nope").returncode == 2


def test_uninstalling_the_flatpak_keeps_a_per_user_installs_service(home, tmp_path):
    assert (
        run(str(PACKAGING / "install.sh"), "--source", str(SOURCE), "--skip-python", "--no-start").returncode
        == 0
    )
    fake_flatpak(home, tmp_path / "fp")
    done = run(str(PACKAGING / "uninstall.sh"), "--flatpak", env=with_path(tmp_path / "fp"))
    assert done.returncode == 0
    assert (
        "current/bin/couchloom-castd" in (home / ".config/systemd/user/couchloom-castd.service").read_text()
    )


def test_get_sh_checks_both_files_before_installing_the_flatpak(home, tmp_path):
    """get.sh --flatpak against a stand-in for the release (curl copies from a folder)."""
    release = tmp_path / "release"
    release.mkdir()
    bundle = "couchloom-cast-1.2.3-x86_64.flatpak"
    (release / bundle).write_bytes(b"the bundle")
    (release / "install.sh").write_text((PACKAGING / "install.sh").read_text())
    subprocess.run(
        f"sha256sum install.sh > SHA256SUMS && sha256sum {bundle} > {bundle}.sha256",
        shell=True,
        cwd=release,
        check=True,
    )
    tools = tmp_path / "tools"
    stub(
        tools,
        "curl",
        f'while [ $# -gt 1 ]; do [ "$1" = -o ] && out=$2; shift; done\ncp "{release}/${{1##*/}}" "$out"\n',
    )
    log = fake_flatpak(home, tools)
    env = with_path(tools)
    env.update(COUCHLOOM_CAST_VERSION="v1.2.3", COUCHLOOM_CAST_ARCH="x86_64")
    done = run(str(PACKAGING / "get.sh"), "--flatpak", "--no-start", env=env)
    assert done.returncode == 0, done.stderr
    assert "install --user -y --noninteractive --reinstall " in log.read_text() and bundle in log.read_text()
    assert (home / ".config/systemd/user/couchloom-castd.service").read_text() == UNIT
    # A changed bundle is refused before anything is installed.
    log.unlink()
    (release / bundle).write_bytes(b"something else")
    refused = run(str(PACKAGING / "get.sh"), "--flatpak", env=env)
    assert refused.returncode != 0 and not log.exists()
    # A release without a Flatpak for this machine says so.
    env["COUCHLOOM_CAST_ARCH"] = "riscv64"
    absent = run(str(PACKAGING / "get.sh"), "--flatpak", env=env)
    assert absent.returncode == 1 and "is there a Flatpak for riscv64" in absent.stderr
