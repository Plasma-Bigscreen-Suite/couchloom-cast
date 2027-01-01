"""The real media and adapters plugins, loaded through the ``couchloom_cast.plugins`` entry points.

Skipped when ``couchloom-media`` / ``couchloom-adapters`` are not installed in the environment
(``uv pip install -e ../media -e ../adapters``). Nothing here reaches a real service: no Immich,
no Music Assistant, no bridge and no mpv are configured, so every adapter reports itself not ready.
"""

from __future__ import annotations

import json
import uuid

import pytest
from couchloom_protocol.fixtures import artwork_dir
from couchloom_protocol.ports import ControlResult

from couchloom_receiver.config import ReceiverConfig
from couchloom_receiver.core import Receiver
from couchloom_receiver.fetcher import SafeFetcher
from couchloom_receiver.registry import Registry
from couchloom_receiver.testing import install_fakes
from couchloom_receiver.util import ApiError

from ..conftest import fake_resolve, pair, settle, trust

pytest.importorskip("couchloom_media")
pytest.importorskip("couchloom_adapters")


def _real_registry(paths) -> Registry:
    registry = Registry(SafeFetcher(resolve=fake_resolve), paths.config_dir, paths.state_dir, paths.cache_dir)
    registry.load_entry_points([])
    return registry


async def test_entry_points_register_every_port(paths):
    registry = _real_registry(paths)
    assert {"adapters", "media"} <= set(registry.loaded) and registry.failed == []
    assert set(registry.players) >= {
        "vacuumtube",
        "stremio",
        "couchside",
        "immich_viewer",
        "direct",
        "browser",
    }
    assert len(registry.resolvers) >= 5
    assert registry.photo_source is not None and registry.transfer_store is not None
    assert registry.mirror_receiver is not None
    receiver = Receiver(paths, ReceiverConfig(mdns=False, tv_app_launch=False), registry=registry)
    assert registry.tv_name() == receiver.settings["tv.name"]
    await receiver.start()
    try:
        assert receiver._on_photo_session in registry.players["immich_viewer"].on_session
        players = await receiver.players_list(receiver.owner(), None)
        assert {p["id"] for p in players["players"]} >= {"direct", "immich_viewer"}
    finally:
        await receiver.stop()


async def test_mirroring_without_webrtc_is_reported_unavailable(paths, monkeypatch):
    import couchloom_media.mirror as mirror

    monkeypatch.setattr(mirror, "aiortc_available", lambda: False)
    registry = _real_registry(paths)
    receiver = Receiver(paths, ReceiverConfig(mdns=False, tv_app_launch=False), registry=registry)
    await receiver.start()
    try:
        alex, _ = await pair(receiver)
        with pytest.raises(ApiError) as error:
            await receiver.mirror_start(alex, {"command_id": uuid.uuid4().hex})
        assert error.value.code == "unavailable" and "not installed" in error.value.message
        assert receiver.mirror is None
    finally:
        await receiver.stop()


async def test_stop_closes_every_player(paths):
    registry = _real_registry(paths)
    closed = []
    for player in registry.players.values():
        original = player.close

        async def close(original=original, pid=player.id):
            closed.append(pid)
            await original()

        player.close = close
    receiver = Receiver(paths, ReceiverConfig(mdns=False, tv_app_launch=False), registry=registry)
    await receiver.start()
    await receiver.stop()
    assert sorted(closed) == sorted(registry.players)


class _Source:
    """Just enough of ``ImmichPhotoSource`` for the real viewer, backed by the fake library."""

    def __init__(self, fake):
        self.fake, self.http = fake, object()

    async def status(self):
        return ControlResult(True)

    async def items(self, ids):
        return await self.fake.items(ids)


def options_text(photos: dict) -> str:
    """As it goes to a phone. The Android app up to 0.5.0 cannot read 8.0, nor the rest of the state then."""
    return json.dumps(photos["options"])


async def test_slideshow_kept_by_the_real_viewer(paths):
    from couchloom_adapters.players.local import ImmichViewerAdapter

    registry = Registry(SafeFetcher(resolve=fake_resolve), paths.config_dir, paths.state_dir, paths.cache_dir)
    fakes = install_fakes(registry, artwork_dir=artwork_dir())
    viewer = ImmichViewerAdapter(_Source(fakes.photos), tick=3600)
    registry.add_player(viewer)
    rx = Receiver(paths, ReceiverConfig(mdns=False, tv_app_launch=False), registry=registry)
    rx.fakes = fakes  # type: ignore[attr-defined]
    await rx.start()
    try:
        alex, _ = await pair(rx)
        trust(rx, alex, private_albums=True)
        ids = ["a-italian-01", "a-italian-02", "a-italian-03"]
        preview = await rx.resolve(alex, {"input": {"kind": "immich", "asset_ids": ids}})
        body = {
            "command_id": uuid.uuid4().hex,
            "tv_id": rx.identity.tv_id,
            "preview_id": preview["preview_id"],
        }
        await rx.submit(alex, {**body, "action": "play_now"})
        await settle(rx)
        assert viewer.session is not None
        assert rx.photos["delegated"] and [i["asset_id"] for i in rx.photos["items"]] == ids
        assert rx.photos["items"][0]["thumb"].startswith("/api/v1/art/")
        phone, _ = rx.subscribe(alex, "ws")
        assert '"duration": 8,' in options_text(rx.snapshot(alex)["photos"])
        await rx.photos_control(alex, {"action": "next"})
        assert viewer.session.index == 1 and rx.photos["index"] == 1
        await rx.photos_control(alex, {"action": "goto", "index": 2})
        assert rx.photos["index"] == 2
        await rx.photos_control(alex, {"action": "pause"})
        assert rx.photos["playing"] is False
        result = await rx.photos_control(alex, {"action": "options", "options": {"duration": 12}})
        assert result["options"]["duration"] == 12
        told = [phone.queue.get_nowait() for _ in range(phone.queue.qsize())]
        last = [m["data"] for m in told if m.get("event") == "photos"][-1]
        for sent in (result, last, rx.snapshot(alex)["photos"]):
            assert '"duration": 12,' in options_text(sent)
        for bad in ({"action": "goto", "index": 9}, {"action": "options", "options": {"live": True}}):
            with pytest.raises(ApiError):
                await rx.photos_control(alex, bad)
        rx.photos["items"].append(dict(rx.photos["items"][0]))  # a stale view: the session itself refuses
        with pytest.raises(ApiError) as error:
            await rx.photos_control(alex, {"action": "goto", "index": 3})
        assert error.value.code == "unsupported"
        rx.photos["items"].pop()
        viewer.session.next()  # the adapter's own clock moves on: the snapshot follows
        assert rx.photos["index"] == 0
        await viewer.control("stop", None, None)
        assert rx.photos is None
    finally:
        await rx.stop()
