"""Entry point ``couchloom_cast.plugins``: registers the media ports with the receiver.

``services(registry)`` builds the shared objects once per registry, so the adapters plugin
(which needs the Immich reader, Music Assistant and the direct player) uses the same instances
whichever plugin the receiver loads first.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from couchloom_protocol.sandbox import shared_runtime

from .airplay import UxPlayConnection
from .immich import ImmichConnection, ImmichPhotoSource
from .mirror import WebRTCMirrorReceiver
from .mirror_audio import PulseOutput, load_pulse, pulse_reachable
from .mirror_net import parse_ports
from .mirror_video import MpvWindow
from .mpv import DirectPlayer, MpvProcess, find_mpv
from .music_assistant import MusicAssistantConnection
from .netguard import Policy
from .proxy import FilteringProxy
from .transfers import FileTransferStore

LOG = logging.getLogger(__name__)

_SERVICES: weakref.WeakKeyDictionary[Any, Services] = weakref.WeakKeyDictionary()
_BY_ID: dict[int, Services] = {}


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return shared_runtime(Path(base)) / "couchloom-cast"


@dataclass
class Services:
    photos: ImmichPhotoSource
    immich: ImmichConnection
    music: MusicAssistantConnection
    transfers: FileTransferStore
    policy: Policy
    proxy: FilteringProxy
    player: DirectPlayer
    mirror: WebRTCMirrorReceiver
    airplay: UxPlayConnection
    extra: dict[str, Any] = field(default_factory=dict)


def _room_name(registry: Any) -> str:
    getter = getattr(registry, "tv_name", None)
    try:
        value = getter() if callable(getter) else getter
    except Exception:
        value = None
    return str(value) if value else socket.gethostname()


def mirror_ports(config_dir: Path) -> tuple[int, int] | None:
    """The UDP ports mirroring may use, from ``<config>/media/mirror.json`` (``{"ports":
    "47800-47819"}``), for a firewall that must be told. None: any the system picks."""
    path = Path(config_dir) / "media" / "mirror.json"
    try:
        settings = json.loads(path.read_text())
        return parse_ports(settings.get("ports"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError) as error:
        LOG.warning("%s is ignored: %s", path.name, error)
        return None


def build(registry: Any, *, policy: Policy | None = None) -> Services:
    photos = ImmichPhotoSource()
    policy = policy or Policy()
    proxy = FilteringProxy(policy)
    home = Path(registry.cache_dir) / "player-home"
    process = MpvProcess(runtime_dir() / "player", home=home)
    player = DirectPlayer(process, proxy_url=lambda: proxy.url)
    mpv = find_mpv()
    pulse = load_pulse()
    mirror = WebRTCMirrorReceiver(
        (lambda: MpvWindow(mpv, env={"HOME": str(home)}, fill=lambda: mirror.fill)) if mpv else None,
        output=(lambda: PulseOutput(pulse)) if pulse is not None else None,
        sound=pulse_reachable,
        ports=mirror_ports(registry.config_dir),
    )
    return Services(
        photos=photos,
        immich=ImmichConnection(registry.config_dir, photos),
        music=MusicAssistantConnection(registry.config_dir),
        transfers=FileTransferStore(registry.cache_dir),
        policy=policy,
        proxy=proxy,
        player=player,
        mirror=mirror,
        airplay=UxPlayConnection(
            registry.config_dir, registry.state_dir, room_name=lambda: _room_name(registry)
        ),
    )


def services(registry: Any) -> Services:
    try:
        found = _SERVICES.get(registry)
    except TypeError:
        found = _BY_ID.get(id(registry))
    if found is None:
        found = build(registry)
        try:
            _SERVICES[registry] = found
        except TypeError:
            _BY_ID[id(registry)] = found
    return found


def register(registry: Any) -> None:
    s = services(registry)
    registry.set_photo_source(s.photos)
    registry.set_transfer_store(s.transfers)
    registry.set_mirror_receiver(s.mirror)
    registry.add_connection(s.immich)
    registry.add_connection(s.music)
    registry.add_connection(s.airplay)
