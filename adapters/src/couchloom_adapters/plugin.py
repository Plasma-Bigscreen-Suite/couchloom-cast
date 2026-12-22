"""Entry point ``couchloom_cast.plugins``: resolvers (in priority order) and player adapters.

Priorities (higher first): Immich links of the configured server 200, music hosts 100, YouTube
50, films and series 40, any other web address -100. Optional settings live in
``<config>/adapters.json``: ``{"bridge_config": "<path>", "catalog": "<Cinemeta base URL>" | null}``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from couchloom_media.plugin import services

from .bridge import BridgeLink
from .players.bridged import StremioAdapter, VacuumTubeAdapter
from .players.couchside import CouchsideAdapter
from .players.local import BrowserAdapter, DirectAdapter, ImmichViewerAdapter
from .resolvers.film import CINEMETA, Catalog, FilmResolver
from .resolvers.immich import ImmichResolver
from .resolvers.music import MusicResolver
from .resolvers.web import WebResolver
from .resolvers.youtube import YouTubeResolver


def settings(config_dir: Path) -> dict[str, Any]:
    path = Path(config_dir) / "adapters.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def register(registry: Any) -> None:
    s = services(registry)
    options = settings(registry.config_dir)
    bridge_path = options.get("bridge_config")
    bridge = BridgeLink(Path(bridge_path) if isinstance(bridge_path, str) else None)
    fetcher = registry.fetcher
    catalog = Catalog(fetcher, options.get("catalog", CINEMETA) if "catalog" in options else CINEMETA)

    for resolver in (
        ImmichResolver(s.photos),
        MusicResolver(s.music, fetcher),
        YouTubeResolver(fetcher),
        FilmResolver(catalog),
        WebResolver(fetcher),
    ):
        registry.add_resolver(resolver, priority=resolver.priority)
    registry.add_player(VacuumTubeAdapter(bridge))
    registry.add_player(StremioAdapter(bridge))
    registry.add_player(CouchsideAdapter(s.music, bridge))
    registry.add_player(ImmichViewerAdapter(s.photos))
    registry.add_player(
        DirectAdapter(s.player, fetcher, proxy_start=s.proxy.start, transfer_root=s.transfers.root)
    )
    registry.add_player(BrowserAdapter(fetcher))
