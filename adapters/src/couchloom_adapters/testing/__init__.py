"""Fakes that speak the real wire formats, for these packages' tests and the end-to-end suite.

- ``fake_bridge.FakeBridge``: Bigscreen Bridge WebSocket + ``Control.Execute`` (+ VacuumTube,
  Stremio TV and Couchside app models);
- ``fake_ma.FakeMusicAssistant``: Music Assistant's WebSocket API;
- ``fake_immich.FakeImmich``: Immich REST, recording every request;
- ``web.Sites``: a media host (MP4, HLS, sign-in, expired, redirects to private and rebinding
  hosts), Cinemeta, YouTube oEmbed and an Apple Music page, on ``network.TestNetwork``;
- ``fixtures``: Alpine Light, The Crossing, Violet Hour, Italian summer.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from couchloom_media.netguard import GuardedFetcher
from couchloom_protocol.ports import FetchResult, Problem


class PlainFetcher:
    """``GuardedFetcher`` for tests whose fake public sites speak plain HTTP: ``https://`` is
    rewritten to ``http://`` before the (unchanged) address checks."""

    def __init__(self, inner: GuardedFetcher):
        self.inner = inner

    @staticmethod
    def _plain(url: str) -> str:
        return "http://" + url[len("https://") :] if url.startswith("https://") else url

    async def check(self, url: str) -> Problem | None:
        return await self.inner.check(self._plain(url))

    async def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        max_bytes: int = 1_048_576,
        headers: Mapping[str, str] | None = None,
        truncate: bool = False,
    ) -> FetchResult:
        return await self.inner.fetch(
            self._plain(url), method=method, max_bytes=max_bytes, headers=headers, truncate=truncate
        )


class FakeRegistry:
    """The receiver's ``Registry`` as plugins see it; records what they register."""

    def __init__(self, root: Path, fetcher: Any = None, tv_name: str = "Living Room TV"):
        self.config_dir = root / "config"
        self.state_dir = root / "state"
        self.cache_dir = root / "cache"
        for d in (self.config_dir, self.state_dir, self.cache_dir):
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fetcher = fetcher or GuardedFetcher()
        self.tv_name = tv_name
        self.players: dict[str, Any] = {}
        self.resolvers: list[tuple[int, Any]] = []
        self.connections: dict[str, Any] = {}
        self.photo_source = self.transfer_store = self.mirror_receiver = self.room_control = None
        self.publishers: list[Any] = []

    def add_player(self, adapter: Any) -> None:
        self.players[adapter.id] = adapter

    def add_resolver(self, resolver: Any, *, priority: int = 0) -> None:
        self.resolvers.append((priority, resolver))
        self.resolvers.sort(key=lambda pair: -pair[0])

    def resolver_for(self, url: str) -> Any:
        return next((r for _p, r in self.resolvers if r.claims(url)), None)

    def set_photo_source(self, source: Any) -> None:
        self.photo_source = source

    def set_transfer_store(self, store: Any) -> None:
        self.transfer_store = store

    def set_room_control(self, room: Any) -> None:
        self.room_control = room

    def set_mirror_receiver(self, receiver: Any) -> None:
        self.mirror_receiver = receiver

    def add_connection(self, connection: Any) -> None:
        self.connections[connection.id] = connection

    def add_publisher(self, publisher: Any) -> None:
        self.publishers.append(publisher)

    def set_fetcher(self, fetcher: Any) -> None:
        self.fetcher = fetcher
