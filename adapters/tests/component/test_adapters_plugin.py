"""The ``couchloom_cast.plugins`` entry point registers resolvers in priority order and every player."""

from __future__ import annotations

import json
from importlib.metadata import entry_points

from couchloom_adapters.plugin import register
from couchloom_adapters.resolvers.episodes import WIKIDATA
from couchloom_adapters.resolvers.film import CINEMETA


def test_the_entry_point_is_installed():
    [plugin] = [e for e in entry_points(group="couchloom_cast.plugins") if e.name == "adapters"]
    assert plugin.load() is register


def test_register_with_defaults(registry):
    register(registry)
    ids = [r.id for _p, r in registry.resolvers]
    assert ids == [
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
    assert [p for p, _r in registry.resolvers] == [300, 200, 100, 60, 55, 50, 45, 40, -100]
    short = registry.resolvers[0][1]
    assert [r.id for r in short.resolvers] == ids[1:]  # a short link's target goes to the others
    web = next(r for _p, r in registry.resolvers if r.id == "web")
    music = next(r for _p, r in registry.resolvers if r.id == "music")
    assert music.media_at == web.media_at
    sites = next(r for _p, r in registry.resolvers if r.id == "video_sites")
    assert sites.streams.media_at == web.media_at and sites.web is web
    assert sites.streams.cache_dir == registry.cache_dir / "yt-dlp"
    assert sites.streams.command[1:] == ["-m", "yt_dlp"]
    assert registry.players["direct"].site_stream == sites.open_stream
    assert set(registry.players) == {
        "vacuumtube",
        "stremio",
        "couchside",
        "immich_viewer",
        "direct",
        "browser",
    }
    film = next(r for _p, r in registry.resolvers if r.id == "film")
    assert film.catalog.base == CINEMETA and film.catalog.fetcher is registry.fetcher
    assert film.open_data.base == WIKIDATA and film.open_data.fetcher is registry.fetcher
    bridge = registry.players["vacuumtube"].bridge
    assert bridge.config_path.parts[-2:] == ("bigscreen-bridge", "config.json")
    assert registry.players["stremio"].bridge is bridge and registry.players["couchside"].bridge is bridge


def test_register_with_settings(registry, tmp_path):
    (registry.config_dir / "adapters.json").write_text(
        json.dumps({"bridge_config": str(tmp_path / "bridge.json"), "catalog": None, "open_data": None})
    )
    register(registry)
    film = next(r for _p, r in registry.resolvers if r.id == "film")
    assert film.catalog.base is None and film.open_data is None
    assert registry.players["vacuumtube"].bridge.config_path == tmp_path / "bridge.json"
    assert registry.resolver_for("stremio:///detail/movie/tt9000002").id == "film"
    assert registry.resolver_for("https://www.netflix.com/title/80000001").id == "streaming"
    assert registry.resolver_for("https://spotify.link/AbCdEf12345").id == "short_link"
    assert registry.resolver_for("https://vimeo.com/76979871").id == "video_sites"
    assert registry.resolver_for("https://pca.st/episode/0c1d2e3f").id == "podcast"
