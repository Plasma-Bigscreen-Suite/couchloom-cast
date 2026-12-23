"""Inside or outside the Flatpak: the app id, the shared runtime folder, the host's config folder."""

from __future__ import annotations

from pathlib import Path

from couchloom_protocol import sandbox

APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"


def _info(tmp_path: Path, text: str = f"[Application]\nname={APP_ID}\nruntime=runtime/org.kde.Platform\n"):
    info = tmp_path / ".flatpak-info"
    info.write_text(text)
    return info


def test_outside_the_flatpak_nothing_changes(tmp_path):
    missing = tmp_path / "no-info"
    env = {"FLATPAK_ID": APP_ID, "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "cfg")}
    # FLATPAK_ID alone (a variable left over in a shell) does not make a sandbox.
    assert sandbox.flatpak_id(env, missing) is None
    assert sandbox.shared_runtime(tmp_path / "run", env, missing) == tmp_path / "run"
    assert sandbox.host_config_home(env, missing) == tmp_path / "cfg"
    assert sandbox.host_config_home({"HOME": str(tmp_path)}, missing) == tmp_path / ".config"


def test_inside_the_flatpak_the_runtime_folder_is_the_apps_shared_one(tmp_path):
    info = _info(tmp_path)
    env = {"FLATPAK_ID": APP_ID}
    assert sandbox.flatpak_id(env, info) == APP_ID
    assert sandbox.shared_runtime(Path("/run/user/1000"), env, info) == Path(f"/run/user/1000/app/{APP_ID}")


def test_the_app_id_comes_from_the_info_file_without_the_variable(tmp_path):
    assert sandbox.flatpak_id({}, _info(tmp_path)) == APP_ID
    assert sandbox.flatpak_id({}, _info(tmp_path, "[Application]\nruntime=x\n")) is None


def test_inside_the_flatpak_the_bridge_config_is_read_from_the_hosts_folder(tmp_path):
    env = {"FLATPAK_ID": APP_ID, "HOME": "/home/tv", "XDG_CONFIG_HOME": f"/home/tv/.var/app/{APP_ID}/config"}
    assert sandbox.host_config_home(env, _info(tmp_path)) == Path("/home/tv/.config")


def test_the_defaults_read_this_process(monkeypatch, tmp_path):
    assert Path("/.flatpak-info") == sandbox.FLATPAK_INFO
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setattr(sandbox, "FLATPAK_INFO", tmp_path / "absent")
    assert sandbox.flatpak_id() is None
    assert sandbox.host_config_home() == tmp_path / "c"
    monkeypatch.setattr(sandbox, "FLATPAK_INFO", _info(tmp_path))
    monkeypatch.setenv("FLATPAK_ID", APP_ID)
    assert sandbox.flatpak_id() == APP_ID
