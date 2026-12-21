"""Pytest fixtures over the fakes, shared by the adapters, media and end-to-end tests.

Use with ``from couchloom_adapters.testing.pytest_fixtures import *`` in a ``conftest.py``.
"""

from __future__ import annotations

import os

import pytest
from couchloom_media.immich import ImmichConnection, ImmichPhotoSource
from couchloom_media.music_assistant import MusicAssistantConnection
from couchloom_media.netguard import GuardedFetcher
from couchloom_media.private import write_private_json

from couchloom_adapters.bridge import BridgeLink
from couchloom_adapters.testing import FakeRegistry, PlainFetcher
from couchloom_adapters.testing import fixtures as fx
from couchloom_adapters.testing.fake_bridge import FakeBridge
from couchloom_adapters.testing.fake_immich import FakeImmich
from couchloom_adapters.testing.fake_ma import FakeMusicAssistant
from couchloom_adapters.testing.network import TestNetwork, policy_for
from couchloom_adapters.testing.web import Sites


@pytest.fixture(autouse=True)
def private_env(tmp_path, monkeypatch):
    """Never the machine's home, session bus or config."""
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(home / name.lower()))
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    if not os.environ.get("COUCHLOOM_TEST_PRIVATE_BUS"):
        monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    yield


@pytest.fixture
def network():
    return TestNetwork()


@pytest.fixture
def fetcher(network):
    return PlainFetcher(GuardedFetcher(policy_for(network), timeout=5))


@pytest.fixture
async def sites(network):
    async with Sites(network) as s:
        yield s


@pytest.fixture
async def bridge():
    fake = await FakeBridge(sendspin_player=fx.ROOM_PLAYER).start()
    yield fake
    await fake.stop()


@pytest.fixture
async def link(bridge):
    link = BridgeLink(url=bridge.url, token=bridge.token, control=bridge.control, timeout=10)
    yield link
    await link.close()


@pytest.fixture
async def ma():
    fake = await FakeMusicAssistant().start()
    yield fake
    await fake.stop()


@pytest.fixture
async def music(tmp_path, ma):
    conn = MusicAssistantConnection(tmp_path / "config")
    write_private_json(
        conn.path,
        {
            "url": ma.url,
            "token": fx.MA_TOKEN,
            "player_id": fx.ROOM_PLAYER,
            "rooms": {"Kitchen": fx.KITCHEN_PLAYER},
        },
    )
    yield conn
    if conn.client is not None:
        await conn.client.close()


@pytest.fixture
async def immich():
    fake = await FakeImmich().start()
    yield fake
    await fake.stop()


@pytest.fixture
async def photos(tmp_path, immich):
    source = ImmichPhotoSource()
    conn = ImmichConnection(tmp_path / "config", source)
    status = await conn.configure({"url": immich.url, "api_key": fx.IMMICH_KEY})
    assert status.state == "connected", status
    return source


@pytest.fixture
def registry(tmp_path, fetcher):
    return FakeRegistry(tmp_path / "registry", fetcher)
