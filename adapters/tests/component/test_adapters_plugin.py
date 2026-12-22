"""The ``couchloom_cast.plugins`` entry point registers resolvers in priority order and every player."""

from __future__ import annotations

import json
from importlib.metadata import entry_points

from couchloom_adapters.plugin import register
from couchloom_adapters.resolvers.film import CINEMETA


def test_the_entry_point_is_installed():
    [plugin] = [e for e in entry_points(group="couchloom_cast.plugins") if e.name == "adapters"]
    assert plugin.load() is register


def test_register_with_defaults(registry):
    register(registry)
    assert [r.id for _p, r in registry.resolvers] == ["immich", "music", "youtube", "film", "web"]
    assert [p for p, _r in registry.resolvers] == [200, 100, 50, 40, -100]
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
    bridge = registry.players["vacuumtube"].bridge
    assert bridge.config_path.parts[-2:] == ("bigscreen-bridge", "config.json")
    assert registry.players["stremio"].bridge is bridge and registry.players["couchside"].bridge is bridge


def test_register_with_settings(registry, tmp_path):
    (registry.config_dir / "adapters.json").write_text(
        json.dumps({"bridge_config": str(tmp_path / "bridge.json"), "catalog": None})
    )
    register(registry)
    film = next(r for _p, r in registry.resolvers if r.id == "film")
    assert film.catalog.base is None
    assert registry.players["vacuumtube"].bridge.config_path == tmp_path / "bridge.json"
    assert registry.resolver_for("stremio:///detail/movie/tt9000002").id == "film"
