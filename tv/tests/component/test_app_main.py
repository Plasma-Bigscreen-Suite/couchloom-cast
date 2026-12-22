"""The app as it starts: `couchloom-cast` (main), `python -m couchloom_cast_tv`, the live
backend, and handing over to the other Bigscreen apps through their desktop ids."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from conftest import TV, pump

from couchloom_cast_tv import app as tv_app


def quit_soon(qapp, seen: list[str], ms: int = 1500) -> None:
    """Close every window and quit the event loop once the app has been up for `ms`."""
    from PySide6.QtCore import QTimer

    def stop() -> None:
        for window in qapp.topLevelWindows():
            if window.isVisible():
                seen.append(window.title())
                window.close()
        qapp.quit()

    QTimer.singleShot(ms, stop)


def test_main_opens_the_window_and_runs_until_quit(qapp):
    seen: list[str] = []
    quit_soon(qapp, seen)
    assert tv_app.main(["--fixture", "household-owner", "--screen", "T02", "--windowed"]) == 0
    assert seen, "no window was shown"
    pump(0.2)


def test_main_refuses_fixtures_outside_tests(qapp, monkeypatch, capsys):
    monkeypatch.delenv("COUCHLOOM_CAST_TEST")
    assert tv_app.main(["--fixture", "household-owner"]) == 2
    assert "fixtures are for tests only" in capsys.readouterr().err


def test_main_fails_when_the_interface_does_not_load(qapp, monkeypatch, tmp_path):
    (tmp_path / "Main.qml").write_text("this is not QML\n", encoding="utf-8")
    monkeypatch.setattr(tv_app, "QML_DIR", tmp_path)
    assert tv_app.main(["--fixture", "household-owner"]) == 1


def test_the_module_runs_main_and_exits_with_its_code(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "COUCHLOOM_CAST_TEST"}
    env["PYTHONPATH"] = str(TV / "src")
    done = subprocess.run(
        [sys.executable, "-m", "couchloom_cast_tv", "--fixture", "household-owner"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 2
    assert "couchloom-cast: fixtures are for tests only" in done.stderr


def test_build_connects_to_the_receiver_socket_with_the_kde_style(qapp, monkeypatch, tmp_path):
    from PySide6.QtQuickControls2 import QQuickStyle

    from couchloom_cast_tv.uisocket import SocketBackend

    monkeypatch.delenv("QT_QUICK_CONTROLS_STYLE", raising=False)
    socket = tmp_path / "ui.sock"
    _app, engine, model, backend = tv_app.build(
        tv_app.parse_args(["--socket", str(socket), "--surface", "pairing_request", "--screen", "T07"])
    )
    try:
        assert isinstance(backend, SocketBackend) and backend.path == socket
        assert model._backend is backend and not model.fixtureMode
        assert QQuickStyle.name() == "org.kde.desktop"
        context = engine.rootContext()
        assert context.contextProperty("cast") is model
        assert context.contextProperty("surfaceOnly") is True
        assert context.contextProperty("startScreen") == ""  # screens are for fixtures only
        assert context.contextProperty("windowed") is False
        assert qapp.desktopFileName() == tv_app.APP_ID
    finally:
        engine.deleteLater()
        pump(0.1)


def test_build_without_a_socket_uses_the_runtime_dir(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    _app, engine, _model, backend = tv_app.build(tv_app.parse_args([]))
    try:
        assert backend.path == tmp_path / "couchloom-cast" / "ui.sock"
    finally:
        engine.deleteLater()
        pump(0.1)


# -- other Bigscreen apps ------------------------------------------------------------------------------


@pytest.fixture
def live_model(qapp, tmp_path):
    from couchloom_cast_tv.model import CastModel
    from couchloom_cast_tv.uisocket import SocketBackend

    return CastModel(SocketBackend(tmp_path / "none.sock"))


def test_installed_apps_are_found_by_their_desktop_files(live_model, monkeypatch, tmp_path):
    data = tmp_path / "data"
    (data / "applications").mkdir(parents=True)
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "nothing"))
    assert not live_model.appInstalled("couchside")
    (data / "applications" / "io.github.shreyasajj.Couchside.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Couchside\nExec=true\n", encoding="utf-8"
    )
    assert live_model.appInstalled("couchside")
    assert not live_model.appInstalled("stremio")
    assert not live_model.appInstalled("browser")  # not one the TV hands over to


def fake_launcher(folder, name: str, log) -> None:
    script = folder / name
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "{name} $*" >> "{log}"\n', encoding="utf-8")
    script.chmod(0o755)


def test_apps_start_with_kstart(live_model, monkeypatch, tmp_path):
    bin_dir, log = tmp_path / "bin", tmp_path / "launched.txt"
    bin_dir.mkdir()
    fake_launcher(bin_dir, "kstart", log)
    fake_launcher(bin_dir, "gtk-launch", log)
    monkeypatch.setenv("PATH", str(bin_dir))
    assert live_model.launchApp("couchside") is True
    assert pump(5, lambda: log.exists())
    assert log.read_text().splitlines() == ["kstart --application io.github.shreyasajj.Couchside"]
    assert live_model.launched == []  # only fixture mode records


def test_apps_start_with_gtk_launch_without_kstart(live_model, monkeypatch, tmp_path):
    bin_dir, log = tmp_path / "bin", tmp_path / "launched.txt"
    bin_dir.mkdir()
    fake_launcher(bin_dir, "gtk-launch", log)
    monkeypatch.setenv("PATH", str(bin_dir))
    assert live_model.launchApp("stremio") is True
    assert pump(5, lambda: log.exists())
    assert log.read_text().splitlines() == ["gtk-launch io.github.shreyasajj.StremioTV"]


def test_an_app_that_cannot_be_started_is_said(live_model, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    notices = []
    live_model.notice.connect(lambda *args: notices.append(args))
    assert live_model.launchApp("couchside") is False
    assert notices == [("That app couldn’t be started.", "dialog-warning-symbolic")]
    assert live_model.launchApp("browser") is False and len(notices) == 1
