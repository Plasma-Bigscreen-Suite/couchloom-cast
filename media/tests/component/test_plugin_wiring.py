"""The media plugin's registration and its shared services, with the adapters plugin beside it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from couchloom_adapters.testing import FakeRegistry

from couchloom_media import plugin
from couchloom_media.mirror_audio import PulseOutput
from couchloom_media.mirror_video import MpvWindow


def test_plugins_register_everything(tmp_path):
    from couchloom_adapters.plugin import register as register_adapters

    registry = FakeRegistry(tmp_path)
    plugin.register(registry)
    register_adapters(registry)
    assert set(registry.players) == {
        "vacuumtube",
        "stremio",
        "couchside",
        "immich_viewer",
        "direct",
        "browser",
    }
    assert [r.id for _p, r in registry.resolvers] == [
        "short_link",
        "immich",
        "music",
        "podcast",
        "video_sites",
        "youtube",
        "streaming",
        "film",
        "web",
    ]
    assert set(registry.connections) == {"immich", "music_assistant", "airplay"}
    shared = plugin.services(registry)
    assert registry.photo_source is shared.photos and registry.transfer_store is shared.transfers
    assert registry.mirror_receiver is shared.mirror
    assert registry.resolver_for("https://music.youtube.com/watch?v=v1oletH0urX").id == "music"
    assert registry.resolver_for("https://youtu.be/aLpInE1ight").id == "youtube"
    assert registry.resolver_for("https://www.imdb.com/title/tt9000002/").id == "film"
    assert registry.resolver_for("https://example.org/page").id == "web"
    # AirPlay announces the TV's own name; the player's home is in the cache, its socket in the runtime dir.
    assert shared.airplay.room_name() == "Living Room TV"
    assert shared.player.process.home == registry.cache_dir / "player-home"
    assert shared.player.process.runtime_dir == plugin.runtime_dir() / "player"
    assert shared.player.proxy_url() == shared.proxy.url


def test_mirroring_needs_mpv_and_uses_the_sound_library_that_is_there(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "find_mpv", lambda: None)
    monkeypatch.setattr(plugin, "load_pulse", lambda: None)
    blind = plugin.build(FakeRegistry(tmp_path / "a")).mirror
    assert blind.window is None and blind.output is None  # it refuses to start; it does not pretend
    assert blind.refusal() is not None
    monkeypatch.setattr(plugin, "find_mpv", lambda: "/usr/bin/mpv")
    opened = []
    library = SimpleNamespace(pa_simple_new=lambda *_args: opened.append(1) or 7)
    monkeypatch.setattr(plugin, "load_pulse", lambda: library)
    registry = FakeRegistry(tmp_path / "b")
    mirror = plugin.build(registry).mirror
    window = mirror.window()
    assert isinstance(window, MpvWindow) and window.binary == "/usr/bin/mpv"
    assert window.env["HOME"] == str(registry.cache_dir / "player-home")
    assert window.fill() is True  # the setting's default, until the receiver says otherwise
    mirror.fill_landscape(False)
    assert window.fill() is False  # the window that is open follows
    assert isinstance(mirror.output(), PulseOutput) and opened == [1]
    assert mirror.network == {"ports": None}


def test_a_firewalled_tv_can_fix_the_ports(tmp_path, caplog):
    path = tmp_path / "media" / "mirror.json"
    path.parent.mkdir()
    assert plugin.mirror_ports(tmp_path) is None
    path.write_text('{"ports": "47800-47819"}')
    assert plugin.mirror_ports(tmp_path) == (47800, 47819)
    path.write_text("{}")
    assert plugin.mirror_ports(tmp_path) is None and not caplog.text
    for bad in ('{"ports": "80-90"}', "not json", "[1]"):
        path.write_text(bad)
        caplog.clear()
        assert plugin.mirror_ports(tmp_path) is None
        assert "mirror.json is ignored" in caplog.text and str(tmp_path) not in caplog.text


class SlotRegistry:
    """A registry object that cannot be weakly referenced (no ``__weakref__`` slot)."""

    __slots__ = ("cache_dir", "config_dir", "state_dir", "tv_name")

    def __init__(self, root: Path) -> None:
        self.config_dir, self.state_dir, self.cache_dir = root / "config", root / "state", root / "cache"
        self.tv_name = "Den TV"


def test_services_are_built_once_per_registry(tmp_path):
    first = FakeRegistry(tmp_path / "a")
    assert plugin.services(first) is plugin.services(first)
    assert plugin.services(first) is not plugin.services(FakeRegistry(tmp_path / "b"))
    slots = SlotRegistry(tmp_path / "c")
    shared = plugin.services(slots)
    assert plugin.services(slots) is shared and shared.airplay.room_name() == "Den TV"
