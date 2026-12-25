"""install.sh and uninstall.sh in a private HOME (no Python install, no real systemd)."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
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
    connect = home / ".local/bin/couchloom-cast-connect"
    assert os.readlink(connect) == str(share / "couchloom-cast/current/bin/couchloom-cast-connect")
    desktop = (share / "applications/couchloom-cast.desktop").read_text()
    assert "Name=Couchloom Cast" in desktop and "X-KDE-FormFactors=mediacenter" in desktop
    assert (share / "icons/hicolor/scalable/apps/couchloom-cast.svg").exists()
    # A missing KDE Bigscreen UI is a warning that points to doctor, never a failure.
    assert ("run: bigscreen-suite doctor" in done.stderr) is not system_module()
    assert "enable --now couchloom-castd.service" in home.log.read_text()
    # Nothing was written outside HOME.
    assert all(Path(p).is_relative_to(home) for p in (unit, launcher))


# A Python 3.12 that installs nothing: it logs what it is asked; "-m venv DIR" puts itself there.
PYTHON = """
case "$*" in
"-m venv "*) mkdir -p "$3/bin" && cp "$0" "$3/bin/python" ;;
*"-m pip "*) echo "$*" >> "$PIP_LOG" ;;
*libpulse-simple*) exit 1 ;;
*sysconfig*) mkdir -p "$HOME/site" && echo "$HOME/site" ;;
esac
"""


def test_the_python_install_can_mirror(home, tmp_path, monkeypatch):
    log = tmp_path / "pip.log"
    monkeypatch.setenv("PIP_LOG", str(log))
    monkeypatch.setenv(
        "PATH", f"{stub(tmp_path / 'python', 'python3.12', PYTHON).parent}:{os.environ['PATH']}"
    )
    done = run(str(PACKAGING / "install.sh"), "--source", str(SOURCE), "--no-start", "--version", "1.2.3")
    assert done.returncode == 0, done.stderr
    installed = [line.rsplit("/", 1)[1] for line in log.read_text().splitlines()]
    assert installed[:5] == ["protocol", "receiver", "media[mirror]", "adapters", "integrations"]
    assert "a phone's screen is mirrored without its sound" in done.stderr  # libpulse-simple, a warning only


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
    assert not os.path.lexists(home / ".local/bin/couchloom-cast-connect")
    assert (home / ".config/couchloom-cast/settings.json").exists()
    assert "disable --now couchloom-castd.service" in home.log.read_text()
    assert run(str(PACKAGING / "uninstall.sh"), "--purge").returncode == 0
    assert not (home / ".config/couchloom-cast").exists()


# -- the Flatpak (install.sh --flatpak, uninstall.sh --flatpak, get.sh --flatpak) -----------------

APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"
UNIT = (PACKAGING / "flatpak/couchloom-castd.service").read_text()


# What the Flatpak carries in /app/share/couchloom-cast for the host (the manifest installs these).
CARRIED = {
    "couchloom-castd.service": PACKAGING / "flatpak/couchloom-castd.service",
    "couchloom-cast-update.service": PACKAGING / "systemd/couchloom-cast-update.service",
    "couchloom-cast-update.timer": PACKAGING / "systemd/couchloom-cast-update.timer",
    "couchloom-cast-update.path": PACKAGING / "systemd/couchloom-cast-update.path",
    "couchloom-cast-update": PACKAGING / "update/couchloom_cast_update.py",
}


def fake_flatpak(home, folder: Path, updater: bool = True) -> Path:
    """A ``flatpak`` that records its arguments and, for ``run --command=cat``, prints the files the
    real Flatpak carries for the host: the receiver's unit and (``updater``) the updater and its units."""
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "flatpak.log"
    cases = "".join(
        f'"run --command=cat {APP_ID} /app/share/couchloom-cast/{name}") cat "{path}" ;;\n'
        for name, path in CARRIED.items()
        if updater or name == "couchloom-castd.service"
    )
    stub(folder, "flatpak", f'echo "$*" >> "{log}"\ncase "$*" in\n{cases}esac\n')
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
    # No per-user program is laid out for the Flatpak: only its updater, read out of the Flatpak.
    assert not (home / ".local/share/couchloom-cast").exists()
    assert sorted(p.name for p in (home / ".local/bin").iterdir()) == ["couchloom-cast-update"]
    updater = home / ".local/bin/couchloom-cast-update"
    assert updater.read_text() == CARRIED["couchloom-cast-update"].read_text() and os.access(updater, os.X_OK)
    for name in ("service", "timer", "path"):
        installed = home / f".config/systemd/user/couchloom-cast-update.{name}"
        assert installed.read_text() == CARRIED[f"couchloom-cast-update.{name}"].read_text()
    systemctl = home.log.read_text()
    assert "enable --now couchloom-cast-update.timer" in systemctl
    assert "enable --now couchloom-cast-update.path" in systemctl
    # install.sh asked the updater to record the installed version for the TV
    state = json.loads((home / f".var/app/{APP_ID}/data/couchloom-cast/update/state.json").read_text())
    assert state["install"] == "flatpak" and state["phase"] == "idle"
    assert f"info --user {APP_ID}" in log.read_text()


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
    # the updater went with the Flatpak's service
    assert not (home / ".local/bin/couchloom-cast-update").exists()
    assert not list((home / ".config/systemd/user").glob("couchloom-cast-update.*"))
    assert not (home / f".var/app/{APP_ID}/data/couchloom-cast/update").exists()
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


# -- updates (README "Updates"): the updater and its units, both installs ---------------------------


def test_install_sets_up_nightly_updates_and_update_now(home):
    done = run(str(PACKAGING / "install.sh"), "--source", str(SOURCE), "--skip-python", "--version", "1.2.3")
    assert done.returncode == 0, done.stderr
    updater = home / ".local/bin/couchloom-cast-update"
    assert os.access(updater, os.X_OK)
    assert updater.read_text() == (PACKAGING / "update/couchloom_cast_update.py").read_text()
    units = home / ".config/systemd/user"
    for name in ("service", "timer", "path"):
        assert (units / f"couchloom-cast-update.{name}").read_text() == (
            PACKAGING / f"systemd/couchloom-cast-update.{name}"
        ).read_text()
    log = home.log.read_text()
    assert (
        "enable --now couchloom-cast-update.timer" in log and "enable --now couchloom-cast-update.path" in log
    )
    state = json.loads((home / ".local/share/couchloom-cast/update/state.json").read_text())
    assert state == {**state, "version": "1.2.3", "install": "user", "phase": "idle"}


def test_nightly_updates_stay_off_when_asked_or_turned_off_before(home):
    install = [str(PACKAGING / "install.sh"), "--source", str(SOURCE), "--skip-python"]
    off = run(*install, "--no-auto-update")
    assert off.returncode == 0 and "Nightly updates are off" in off.stdout
    log = home.log.read_text()
    assert "disable --now couchloom-cast-update.timer" in log
    assert "enable --now couchloom-cast-update.path" in log  # Update now still works
    # a reinstall keeps a timer that was turned off (the stub says "disabled") off ...
    home.log.unlink()
    again = run(*install)
    assert again.returncode == 0 and "enable --now couchloom-cast-update.timer" not in home.log.read_text()
    # ... and one that is on, on
    home.log.unlink()
    env = os.environ.copy()
    env["STUB_ENABLED"] = "enabled"
    on = run(*install, env=env)
    assert on.returncode == 0 and "enable --now couchloom-cast-update.timer" in home.log.read_text()


def test_uninstall_takes_the_updater_with_it(home):
    assert run(str(PACKAGING / "install.sh"), "--source", str(SOURCE), "--skip-python").returncode == 0
    (home / ".local/share/couchloom-cast/update/request").write_text("{}")
    assert run(str(PACKAGING / "uninstall.sh")).returncode == 0
    assert "disable --now couchloom-cast-update.timer couchloom-cast-update.path" in home.log.read_text()
    assert not (home / ".local/bin/couchloom-cast-update").exists()
    assert not list((home / ".config/systemd/user").glob("couchloom-cast-update.*"))
    assert not (home / ".local/share/couchloom-cast/update").exists()


def test_a_flatpak_without_an_updater_installs_without_one(home, tmp_path):
    fake_flatpak(home, tmp_path / "fp", updater=False)
    bundle = tmp_path / "b.flatpak"
    bundle.write_bytes(b"bundle")
    done = run(str(PACKAGING / "install.sh"), "--flatpak", str(bundle), env=with_path(tmp_path / "fp"))
    assert done.returncode == 0 and "carries no updater" in done.stderr
    assert not (home / ".local/bin/couchloom-cast-update").exists()
    assert "couchloom-cast-update" not in home.log.read_text()
    assert not list((home / ".config/systemd/user").glob("couchloom-cast-update.*"))


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="systemd only (Linux)")
def test_systemd_accepts_the_updaters_units(home):
    done = run(str(PACKAGING / "install.sh"), "--source", str(SOURCE), "--skip-python", "--no-start")
    assert done.returncode == 0, done.stderr
    units = [
        str(home / f".config/systemd/user/couchloom-cast-update.{n}") for n in ("service", "timer", "path")
    ]
    done = subprocess.run(
        ["systemd-analyze", "--user", "verify", *units],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
