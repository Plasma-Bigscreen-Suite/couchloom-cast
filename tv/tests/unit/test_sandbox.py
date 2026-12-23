"""The TV app inside the Flatpak: where ui.sock is, the window's desktop entry, kdeglobals, the
other TV apps through the bridge, and starting the receiver when nothing answers."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from couchloom_cast_tv import app as tv_app
from couchloom_cast_tv import hostapps, sandbox
from couchloom_cast_tv.model import CastModel
from couchloom_cast_tv.uisocket import Backend, default_socket_path

APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"


class Quiet(Backend):
    def start(self) -> None:
        pass

    def send(self, payload: dict) -> bool:
        return True

    def resync(self) -> None:
        pass


@pytest.fixture
def inside(monkeypatch, tmp_path):
    """This process as an instance of the Flatpak."""
    info = tmp_path / ".flatpak-info"
    info.write_text(f"[Application]\nname={APP_ID}\n", encoding="utf-8")
    monkeypatch.setattr(sandbox, "FLATPAK_INFO", info)
    monkeypatch.setenv("FLATPAK_ID", APP_ID)
    return info


@pytest.fixture
def outside(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "FLATPAK_INFO", tmp_path / "absent")


def test_the_app_id_from_the_variable_or_the_info_file(tmp_path):
    info = tmp_path / "info"
    assert sandbox.flatpak_id({"FLATPAK_ID": APP_ID}, info) is None  # no info file: the host
    info.write_text(f"[Application]\nname={APP_ID}\n", encoding="utf-8")
    assert sandbox.flatpak_id({}, info) == APP_ID
    assert sandbox.flatpak_id({"FLATPAK_ID": "other.App"}, info) == "other.App"
    info.write_text("[Application]\n", encoding="utf-8")
    assert sandbox.flatpak_id({}, info) is None


def test_ui_sock_is_in_the_shared_runtime_folder_inside_the_flatpak(inside, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert default_socket_path() == Path(f"/run/user/1000/app/{APP_ID}/couchloom-cast/ui.sock")


def test_ui_sock_on_the_host(outside, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert default_socket_path() == Path("/run/user/1000/couchloom-cast/ui.sock")


def test_the_window_belongs_to_the_flatpaks_desktop_entry(inside):
    assert tv_app.desktop_file_name() == APP_ID


def test_the_window_belongs_to_couchloom_cast_desktop_on_the_host(outside):
    assert tv_app.desktop_file_name() == "couchloom-cast"


def test_kdeglobals_is_the_hosts_inside_the_flatpak(inside, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / f"home/.var/app/{APP_ID}/config"))
    assert sandbox.config_home() == tmp_path / "home/.config"


def test_kdeglobals_follows_xdg_config_home_on_the_host(outside, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert sandbox.config_home() == tmp_path / "cfg"


def test_the_receiver_is_started_inside_the_flatpak_only_when_nothing_answers(tmp_path):
    info = tmp_path / "info"
    info.write_text(f"[Application]\nname={APP_ID}\n", encoding="utf-8")
    started = []

    def start(program, args):
        started.append([program, *args])
        return True

    sock = tmp_path / "ui.sock"
    assert sandbox.ensure_receiver(sock, lambda p: False, start, {}, info) is True
    # A new instance of the same Flatpak through the portal, not a child of this window.
    assert started == [["flatpak-spawn", "couchloom-castd"]]
    assert sandbox.ensure_receiver(sock, lambda p: True, start, {}, info) is False
    assert sandbox.ensure_receiver(sock, lambda p: False, start, {}, tmp_path / "absent") is False
    assert len(started) == 1


class FakeBridge:
    """The bridge's Control.Execute as a recording stand-in."""

    def __init__(self, state: dict, focus: dict | None = None, sent: bool = True):
        self.state, self.focus, self.sent = state, focus or {"ok": True, "result": {}}, sent
        self.requests: list[dict] = []
        self.pending = []

    def call(self, request):
        self.requests.append(request)
        return self.state

    def call_async(self, request, done):
        self.requests.append(request)
        if self.sent:
            focus = self.focus  # the answer the bridge gives to this request
            self.pending.append(lambda: done(focus))
        return self.sent


STATE = {
    "id": "x",
    "ok": True,
    "result": {
        "apps": [
            {"id": "couchside", "name": "Couchside", "installed": True},
            {"id": "stremio", "name": "Stremio", "installed": False},
            {"id": "vacuumtube", "installed": "yes"},
            "junk",
        ]
    },
}


def test_installed_apps_come_from_the_bridges_state():
    assert hostapps.installed_apps(STATE) == {"couchside"}
    assert hostapps.installed_apps({"ok": False, "error": {}}) == set()
    assert hostapps.installed_apps({"ok": True, "result": []}) == set()
    assert hostapps.installed_apps({"ok": True, "result": {"apps": None}}) == set()


@pytest.mark.parametrize("text", [None, "not json", "[1, 2]", 7])
def test_an_unreadable_reply_is_a_refusal(text):
    assert hostapps.parse_reply(text)["ok"] is False


def test_the_state_is_asked_once_in_a_while():
    now = [100.0]
    bridge = FakeBridge(STATE)
    apps = hostapps.BridgeApps(bridge, clock=lambda: now[0])
    assert apps.installed("couchside") and not apps.installed("stremio")
    assert [r["command"] for r in bridge.requests] == ["get_state"]
    assert len(bridge.requests[0]["id"]) == 36  # a fresh UUID per request
    now[0] += hostapps.CACHE_SECONDS + 1
    assert apps.installed("couchside")
    assert len(bridge.requests) == 2


def test_launching_asks_the_bridge_to_focus_by_its_fixed_id():
    bridge = FakeBridge(STATE)
    failures = []
    apps = hostapps.BridgeApps(bridge)
    assert apps.launch("stremio", lambda: failures.append(1)) is True
    assert {k: v for k, v in bridge.requests[0].items() if k != "id"} == {
        "command": "focus",
        "app": "stremio",
    }
    bridge.pending.pop()()
    assert failures == []
    bridge.focus = {"ok": False, "error": {"code": "not_found", "message": "not installed"}}
    apps.launch("stremio", lambda: failures.append(1))
    bridge.pending.pop()()
    assert failures == [1]


NOW = datetime(2026, 12, 21, 20, 42, tzinfo=UTC)


def test_the_model_uses_the_bridge_inside_the_flatpak(qapp):
    bridge = FakeBridge(STATE)
    model = CastModel(Quiet(), clock=NOW, host_apps=hostapps.BridgeApps(bridge))
    notices = []
    model.notice.connect(lambda *args: notices.append(args))
    assert model.appInstalled("couchside") and not model.appInstalled("stremio")
    assert not model.appInstalled("browser")  # not one the TV hands over to
    assert model.launchApp("couchside") is True
    bridge.pending.pop()()
    assert notices == []
    bridge.focus = {"ok": False, "error": {"code": "timeout", "message": "slow"}}
    model.launchApp("couchside")
    bridge.pending.pop()()
    assert notices == [("That app couldn’t be started.", "dialog-warning-symbolic")]
    bridge.sent = False  # no session bus: said at once
    assert model.launchApp("stremio") is False and len(notices) == 2
    assert model.launched == []


def test_the_model_picks_the_bridge_by_itself_inside_the_flatpak(qapp, inside):
    model = CastModel(Quiet(), clock=NOW)
    assert isinstance(model._host_apps, hostapps.BridgeApps)


def test_the_model_finds_apps_itself_on_the_host(qapp, outside):
    assert CastModel(Quiet(), clock=NOW)._host_apps is None


class FakeBus:
    def isConnected(self):
        return False


def test_without_a_session_bus_the_bridge_is_not_reached(qapp):
    bridge = hostapps.DBusBridge(FakeBus())
    assert bridge.call({"command": "get_state"})["ok"] is False
    assert bridge.call_async({"command": "focus"}, lambda reply: None) is False
