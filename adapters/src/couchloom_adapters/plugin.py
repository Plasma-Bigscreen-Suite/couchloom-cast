"""Entry point ``couchloom_cast.plugins``: resolvers (in priority order) and player adapters.

Priorities (higher first): short share links 300 (followed, then handled by the resolver of
the page they lead to), Immich links of the configured server 200, music hosts 100, podcast apps
60, Twitch and Vimeo 55 (their streams found by yt-dlp, ``resolvers/site_streams.py``), YouTube
50, streaming-service title pages 45, films and series 40, any other web address -100. Optional
settings live in ``<config>/adapters.json``:
``{"bridge_config": "<path>", "catalog": "<Cinemeta base URL>" | null,
"open_data": "<Wikidata query service URL>" | null}``.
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
from .resolvers.episodes import WIKIDATA, OpenData
from .resolvers.film import CINEMETA, Catalog, FilmResolver
from .resolvers.immich import ImmichResolver
from .resolvers.music import MusicResolver
from .resolvers.podcast import PodcastResolver
from .resolvers.shortlinks import ShortLinkResolver
from .resolvers.site_streams import SiteStreams
from .resolvers.streaming import StreamingResolver
from .resolvers.video_sites import VideoSiteResolver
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

    web = WebResolver(fetcher)

    async def proxy() -> str:
        await s.proxy.start()
        return s.proxy.url

    streams = SiteStreams(web.media_at, cache_dir=Path(registry.cache_dir) / "yt-dlp", proxy=proxy)
    sites = VideoSiteResolver(fetcher, web, streams)
    open_data = options.get("open_data", WIKIDATA)
    films = FilmResolver(catalog, OpenData(fetcher, open_data) if open_data else None)
    resolvers = [
        ImmichResolver(s.photos),
        MusicResolver(s.music, fetcher, web.media_at),
        PodcastResolver(fetcher, web.media_at),
        sites,
        YouTubeResolver(fetcher),
        StreamingResolver(films),
        films,
        web,
    ]
    for resolver in (ShortLinkResolver(fetcher, resolvers), *resolvers):
        registry.add_resolver(resolver, priority=resolver.priority)
    registry.add_player(VacuumTubeAdapter(bridge))
    registry.add_player(StremioAdapter(bridge))
    registry.add_player(CouchsideAdapter(s.music, bridge))
    registry.add_player(ImmichViewerAdapter(s.photos))
    registry.add_player(
        DirectAdapter(
            s.player,
            fetcher,
            proxy_start=s.proxy.start,
            transfer_root=s.transfers.root,
            site_stream=sites.open_stream,
        )
    )
    registry.add_player(BrowserAdapter(fetcher))
