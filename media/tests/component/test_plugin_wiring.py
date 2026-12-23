"""The media plugin's registration and its shared services, with the adapters plugin beside it."""

from __future__ import annotations

from pathlib import Path

from couchloom_adapters.testing import FakeRegistry

from couchloom_media import plugin
from couchloom_media.mirror import MpvY4MSink, NullSink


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


def test_the_mirror_sink_follows_mpv(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "find_mpv", lambda: None)
    assert isinstance(plugin.build(FakeRegistry(tmp_path / "a")).mirror.sink_factory(), NullSink)
    monkeypatch.setattr(plugin, "find_mpv", lambda: "/usr/bin/mpv")
    sink = plugin.build(FakeRegistry(tmp_path / "b")).mirror.sink_factory()
    assert isinstance(sink, MpvY4MSink) and sink.binary == "/usr/bin/mpv"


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
