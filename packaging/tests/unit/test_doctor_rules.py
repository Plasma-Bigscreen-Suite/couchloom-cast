"""The doctor's rules without the machine: what each answer of systemd and each date means."""

import datetime as dt
import os
from pathlib import Path

import couchloom_cast_doctor as doctor
import pytest


def test_a_finding_prints_its_advice_on_the_next_line():
    assert doctor.Finding("ok", "mpv is installed").line() == "ok    mpv is installed"
    assert doctor.Finding("fail", "Nothing listens", "Restart it").line() == (
        "fail  Nothing listens\n      → Restart it"
    )


def test_places_follow_the_xdg_folders():
    places = doctor.Places.from_env(
        {
            "HOME": "/srv/tv",
            "XDG_CONFIG_HOME": "/srv/tv/conf",
            "XDG_DATA_HOME": "/srv/tv/data",
            "XDG_RUNTIME_DIR": "/srv/run",
        }
    )
    assert places == doctor.Places(
        Path("/srv/tv/conf/couchloom-cast"),
        Path("/srv/tv/data/couchloom-cast"),
        Path("/srv/run/couchloom-cast"),
    )
    defaults = doctor.Places.from_env({"HOME": "/srv/tv"})
    assert defaults.config == Path("/srv/tv/.config/couchloom-cast")
    assert defaults.data == Path("/srv/tv/.local/share/couchloom-cast")
    assert defaults.runtime == Path(f"/run/user/{os.getuid()}/couchloom-cast")


def test_days_left_counts_whole_days():
    now = dt.datetime(2026, 12, 21, 12, tzinfo=dt.UTC)
    assert doctor.days_left(now + dt.timedelta(days=3, hours=23), now) == 3
    assert doctor.days_left(now - dt.timedelta(hours=1), now) == -1


@pytest.mark.parametrize(
    ("active", "enabled", "expected"),
    [
        ("active", "enabled", [("ok", "The receiver (couchloom-castd) is running")]),
        ("active", "static", [("ok", "The receiver (couchloom-castd) is running")]),
        (
            "active",
            "disabled",
            [
                ("ok", "The receiver (couchloom-castd) is running"),
                ("warn", "The receiver does not start with the session"),
            ],
        ),
        ("failed", "enabled", [("fail", "The receiver is not running (failed)")]),
        ("unavailable", "unavailable", [("warn", "systemd --user is not available here")]),
    ],
)
def test_service_states(monkeypatch, active, enabled, expected):
    answers = {"is-active": active, "is-enabled": enabled}
    monkeypatch.setattr(doctor, "systemctl", lambda command, unit: answers[command])
    assert [(f.level, f.what) for f in doctor.check_service()] == expected


# -- the Flatpak ---------------------------------------------------------------------------------

APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"


def test_places_of_the_flatpak_seen_from_the_host():
    places = doctor.Places.from_env(
        {"HOME": "/srv/tv", "XDG_CONFIG_HOME": "/srv/tv/conf", "XDG_RUNTIME_DIR": "/srv/run"},
        kind=doctor.FLATPAK,
    )
    var = Path(f"/srv/tv/.var/app/{APP_ID}")
    assert places == doctor.Places(
        var / "config/couchloom-cast",
        var / "data/couchloom-cast",
        Path(f"/srv/run/app/{APP_ID}/couchloom-cast"),
    )


def test_places_inside_the_flatpak():
    var = f"/srv/tv/.var/app/{APP_ID}"
    env = {
        "HOME": "/srv/tv",
        "XDG_CONFIG_HOME": f"{var}/config",
        "XDG_DATA_HOME": f"{var}/data",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "FLATPAK_ID": APP_ID,
    }
    places = doctor.Places.from_env(env, kind=doctor.SANDBOX)
    assert places.config == Path(f"{var}/config/couchloom-cast")
    assert places.runtime == Path(f"/run/user/1000/app/{APP_ID}/couchloom-cast")
    del env["FLATPAK_ID"]
    assert doctor.Places.from_env(env, kind=doctor.SANDBOX).runtime == places.runtime


def test_which_install_is_checked(tmp_path):
    env = {"HOME": str(tmp_path)}
    nowhere, there = (lambda: None), (lambda: tmp_path / "files-of-the-flatpak")
    info = tmp_path / ".flatpak-info"
    assert doctor.install_kind(env, info, nowhere) == doctor.NATIVE  # nothing installed: the default
    assert doctor.install_kind(env, info, there) == doctor.FLATPAK
    (tmp_path / ".local/share/couchloom-cast/current").mkdir(parents=True)
    assert doctor.install_kind(env, info, there) == doctor.NATIVE  # the per-user install wins
    info.write_text(f"[Application]\nname={APP_ID}\n")
    assert doctor.install_kind(env, info, there) == doctor.SANDBOX


def test_the_flatpaks_receiver_advice_says_how_to_set_up_the_service(monkeypatch):
    monkeypatch.setattr(doctor, "systemctl", lambda command, unit: "inactive")
    [stopped, _not_enabled] = doctor.check_service(doctor.FLATPAK)
    assert stopped.level == "fail" and "No service yet?" in stopped.advice
    assert (
        f"flatpak run --command=cat {APP_ID} /app/share/couchloom-cast/couchloom-castd.service"
        in stopped.advice
    )
    [native, _] = doctor.check_service(doctor.NATIVE)
    assert "No service yet?" not in native.advice


def test_inside_the_flatpak_the_receiver_is_judged_by_its_socket(monkeypatch, tmp_path):
    places = doctor.Places(tmp_path / "c", tmp_path / "d", tmp_path / "r")
    monkeypatch.setattr(doctor, "ui_answers", lambda sock: sock == tmp_path / "r/ui.sock")
    assert [(f.level, f.what) for f in doctor.check_service(doctor.SANDBOX, places)] == [
        ("ok", "The receiver (couchloom-castd) is running")
    ]
    monkeypatch.setattr(doctor, "ui_answers", lambda sock: False)
    [stopped] = doctor.check_service(doctor.SANDBOX, places)
    assert stopped.level == "fail" and "outside the app" in stopped.advice
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("FLATPAK_ID", APP_ID)
    asked = []
    monkeypatch.setattr(doctor, "ui_answers", lambda sock: asked.append(sock))
    doctor.check_service(doctor.SANDBOX)
    assert asked == [tmp_path / f"run/app/{APP_ID}/couchloom-cast/ui.sock"]


def test_the_flatpaks_own_ui_module_and_mpv(tmp_path):
    files = tmp_path / "files-of-the-flatpak"
    there = lambda: files  # noqa: E731
    assert doctor.check_ui_module(kind=doctor.FLATPAK, location=lambda: None)[0].level == "fail"
    assert doctor.check_ui_module(kind=doctor.FLATPAK, location=there)[0].level == "fail"
    assert doctor.check_players(doctor.FLATPAK, location=there)[0].level == "warn"
    (files / "files/lib/qml/org/kde/bigscreen/ui").mkdir(parents=True)
    (files / "files/lib/qml/org/kde/bigscreen/ui/qmldir").write_text("module org.kde.bigscreen.ui\n")
    (files / "files/bin").mkdir(parents=True)
    (files / "files/bin/mpv").write_text("")
    assert doctor.check_ui_module(kind=doctor.FLATPAK, location=there) == [
        doctor.Finding("ok", "KDE Bigscreen UI is in the Flatpak")
    ]
    assert doctor.check_players(doctor.FLATPAK, location=there) == [
        doctor.Finding("ok", "mpv is in the Flatpak (direct videos and files)")
    ]


def bundle(root: Path, version: str, python: str = "python3.12", module: bool = True) -> None:
    site = root / "lib" / python / "site-packages"
    (site / f"yt_dlp-{version}.dist-info").mkdir(parents=True)
    if module:
        (site / "yt_dlp").mkdir()
        (site / "yt_dlp" / "__init__.py").write_text("")


def test_yt_dlp_is_reported_with_its_version_for_each_install(tmp_path):
    places = doctor.Places(tmp_path / "conf", tmp_path / "data", tmp_path / "run")
    [missing] = doctor.check_extractor(doctor.NATIVE, places)
    assert missing.level == "warn" and "open in the web browser" in missing.what
    assert missing.advice == "Install the latest release: couchloom-cast-update --now"
    bundle(places.data / "current", "2026.12.12")
    assert doctor.check_extractor(doctor.NATIVE, places) == [
        doctor.Finding("ok", "yt-dlp 2026.12.12 is bundled: Twitch and Vimeo links play in the video player")
    ]
    files = tmp_path / "flatpak"
    assert doctor.check_extractor(doctor.FLATPAK, location=lambda: None)[0].level == "warn"
    bundle(files / "files", "2026.12.31", "python3.13", module=False)  # metadata without the module
    assert doctor.check_extractor(doctor.FLATPAK, location=lambda: files)[0].level == "warn"
    bundle(tmp_path / "app", "2027.01.05", "python3.13")
    [inside] = doctor.check_extractor(doctor.SANDBOX, app=tmp_path / "app")
    assert inside.what.startswith("yt-dlp 2027.01.05 is bundled")
    assert doctor.ytdlp_version([tmp_path / "nowhere"]) is None
