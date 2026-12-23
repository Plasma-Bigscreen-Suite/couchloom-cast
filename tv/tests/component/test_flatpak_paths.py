"""Inside the Flatpak, for real: the bridge over the private session bus (a stand-in bridge
process), the probe of ui.sock against a real local server, and starting the receiver through
``flatpak-spawn`` (a stub on PATH that records its arguments)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import pump
from fake_receiver import FakeReceiver

from couchloom_cast_tv import app as tv_app
from couchloom_cast_tv import hostapps, sandbox

HERE = Path(__file__).resolve().parent


@pytest.fixture
def bridge(tmp_path):
    log = tmp_path / "bridge.jsonl"
    process = subprocess.Popen(
        [sys.executable, str(HERE / "fake_bridge.py"), str(log)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert process.stdout.readline().strip() == "ready"
        yield log
    finally:
        process.terminate()
        process.wait(10)


def requests(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_installed_apps_and_launching_through_the_bridge_on_the_bus(qapp, bridge):
    apps = hostapps.BridgeApps(hostapps.DBusBridge())
    assert apps.installed("couchside") and not apps.installed("stremio")
    failures = []
    assert apps.launch("couchside", lambda: failures.append("couchside")) is True
    assert pump(5, lambda: len(requests(bridge)) == 2)
    assert apps.launch("stremio", lambda: failures.append("stremio")) is True
    assert pump(5, lambda: failures == ["stremio"])
    sent = [{k: v for k, v in r.items() if k != "id"} for r in requests(bridge)]
    assert sent == [
        {"command": "get_state"},
        {"command": "focus", "app": "couchside"},
        {"command": "focus", "app": "stremio"},
    ]


def test_without_the_bridge_on_the_bus_nothing_is_installed_and_starting_fails(qapp):
    apps = hostapps.BridgeApps(hostapps.DBusBridge())
    assert not apps.installed("couchside")
    failures = []
    assert apps.launch("couchside", lambda: failures.append(1)) is True  # sent; the bus says no
    assert pump(5, lambda: failures == [1])


def test_the_socket_probe_sees_a_listening_receiver(qapp, tmp_path):
    path = tmp_path / "ui.sock"
    assert tv_app._socket_answers(path) is False
    receiver = FakeReceiver(path, {"type": "snapshot"})
    try:
        assert tv_app._socket_answers(path) is True
    finally:
        receiver.server.close()


def test_inside_the_flatpak_the_app_starts_the_receiver_through_flatpak_spawn(qapp, monkeypatch, tmp_path):
    app_id = "io.github.plasmabigscreensuite.CouchloomCast"
    info = tmp_path / ".flatpak-info"
    info.write_text(f"[Application]\nname={app_id}\n", encoding="utf-8")
    monkeypatch.setattr(sandbox, "FLATPAK_INFO", info)
    monkeypatch.setenv("FLATPAK_ID", app_id)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    bin_dir, log = tmp_path / "bin", tmp_path / "spawned.txt"
    bin_dir.mkdir()
    stub = bin_dir / "flatpak-spawn"
    stub.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\n', encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    _app, engine, model, backend = tv_app.build(tv_app.parse_args([]))
    try:
        assert backend.path == tmp_path / f"run/app/{app_id}/couchloom-cast/ui.sock"
        assert isinstance(model._host_apps, hostapps.BridgeApps)
        assert pump(5, lambda: log.exists())
        assert log.read_text().splitlines() == ["couchloom-castd"]
    finally:
        engine.deleteLater()
        pump(0.1)
