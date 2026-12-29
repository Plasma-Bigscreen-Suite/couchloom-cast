"""The plugin registry handed to ``register(registry)`` of each ``couchloom_cast.plugins`` entry point."""

from __future__ import annotations

import logging
from collections.abc import Callable
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from couchloom_protocol.ports import (
    Assistant,
    Connection,
    MirrorReceiver,
    PhotoSource,
    PlayerAdapter,
    Resolver,
    RoomControl,
    SafeFetcher,
    SoundOutput,
    StatePublisher,
    TransferStore,
)

LOG = logging.getLogger(__name__)
GROUP = "couchloom_cast.plugins"


class Registry:
    def __init__(self, fetcher: SafeFetcher, config_dir: Path, state_dir: Path, cache_dir: Path):
        self.fetcher = fetcher
        self.config_dir, self.state_dir, self.cache_dir = config_dir, state_dir, cache_dir
        self.players: dict[str, PlayerAdapter] = {}
        self.resolvers: list[tuple[int, int, Resolver]] = []
        self.photo_source: PhotoSource | None = None
        self.transfer_store: TransferStore | None = None
        self.room_control: RoomControl | None = None
        self.mirror_receiver: MirrorReceiver | None = None
        self.connections: dict[str, Connection] = {}
        self.publishers: list[StatePublisher] = []
        self.loaded: list[str] = []
        self.failed: list[str] = []
        # The room name (str or callable returning str); the receiver fills it in from tv.name.
        self.tv_name: str | Callable[[], str] | None = None
        self.surface_coordinator: Any = None  # optional SurfaceCoordinator (focus guard and restore)
        self.sound_output: SoundOutput | None = None
        self.assistant: Assistant | None = None

    def add_player(self, adapter: PlayerAdapter) -> None:
        self.players[adapter.id] = adapter

    def add_resolver(self, resolver: Resolver, *, priority: int = 0) -> None:
        self.resolvers.append((priority, len(self.resolvers), resolver))
        self.resolvers.sort(key=lambda entry: (-entry[0], entry[1]))

    def ordered_resolvers(self) -> list[Resolver]:
        return [entry[2] for entry in self.resolvers]

    def set_photo_source(self, source: PhotoSource) -> None:
        self.photo_source = source

    def set_transfer_store(self, store: TransferStore) -> None:
        self.transfer_store = store

    def set_room_control(self, room: RoomControl) -> None:
        self.room_control = room

    def set_mirror_receiver(self, receiver: MirrorReceiver) -> None:
        self.mirror_receiver = receiver

    def add_connection(self, connection: Connection) -> None:
        self.connections[connection.id] = connection

    def add_publisher(self, publisher: StatePublisher) -> None:
        self.publishers.append(publisher)

    def set_surface_coordinator(self, coordinator: Any) -> None:
        self.surface_coordinator = coordinator

    def set_sound_output(self, output: SoundOutput) -> None:
        self.sound_output = output

    def set_assistant(self, assistant: Assistant) -> None:
        self.assistant = assistant

    def set_fetcher(self, fetcher: SafeFetcher) -> None:
        self.fetcher = fetcher

    def load_entry_points(self, disabled: list[str] | None = None) -> None:
        """Load every installed plugin; one that fails is logged and skipped."""
        for entry in sorted(entry_points(group=GROUP), key=lambda e: e.name):
            if entry.name in (disabled or []):
                LOG.info("Plugin %s disabled by configuration", entry.name)
                continue
            try:
                entry.load()(self)
            except Exception as error:  # a broken plugin must not stop the receiver
                LOG.error("Plugin %s failed to load: %s", entry.name, type(error).__name__)
                self.failed.append(entry.name)
            else:
                self.loaded.append(entry.name)
        LOG.info("Plugins loaded: %s", ", ".join(self.loaded) or "none")
