"""Shared fixtures: a receiver with every port faked, in private directories, and small helpers."""

from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from couchloom_protocol.fixtures import artwork_dir

from couchloom_receiver.config import Paths, ReceiverConfig
from couchloom_receiver.core import Receiver
from couchloom_receiver.fetcher import SafeFetcher
from couchloom_receiver.principal import Principal
from couchloom_receiver.registry import Registry
from couchloom_receiver.testing import Fakes, install_fakes

ORIGIN = "https://cast.home.example"
YT = "https://www.youtube.com/watch?v=ALPINELIGHT&t=734"
COAST = "https://www.youtube.com/watch?v=COASTBYRAIL"


@pytest.fixture(autouse=True)
def _private_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never touch the real home, runtime dir or session."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("COUCHLOOM_CAST_TEST", "1")
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return Paths(tmp_path / "config", tmp_path / "state", tmp_path / "cache", tmp_path / "run")


async def fake_resolve(host: str, port: int) -> list[str]:
    table = {"public.example.org": ["93.184.216.34"]}
    if host in table:
        return table[host]
    raise OSError("no such host")


def make_receiver(paths: Paths, **config: Any) -> tuple[Receiver, Fakes]:
    settings = {"mdns": False, "tv_app_launch": False, **config}
    registry = Registry(SafeFetcher(resolve=fake_resolve), paths.config_dir, paths.state_dir, paths.cache_dir)
    fakes = install_fakes(registry, artwork_dir=artwork_dir())
    receiver = Receiver(
        paths,
        ReceiverConfig(**settings),
        registry=registry,
        fixture_art_dir=artwork_dir(),
        sweep_interval=0.02,
    )
    receiver.fakes = fakes  # type: ignore[attr-defined]
    return receiver, fakes


@pytest.fixture
async def rx(paths: Paths):
    receiver, _ = make_receiver(paths)
    await receiver.start()
    yield receiver
    await receiver.stop()


def fakes_of(receiver: Receiver) -> Fakes:
    return receiver.fakes  # type: ignore[attr-defined]


async def settle(receiver: Receiver, rounds: int = 4) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0.01)
        await receiver.idle()


async def pair(
    receiver: Receiver, name: str = "Alex’s Pixel", transport: str = "native", platform: str = "android"
) -> tuple[Principal, str]:
    offer = receiver.pairing_offer()
    started = receiver.pair_start(
        {"device_name": name, "platform": platform, "code": offer["code"], "client_nonce": "n" * 22},
        address="10.0.0.5",
        transport=transport,
    )
    receiver.pair_decide(started["pairing_id"], True)
    done = await receiver.pair_wait(started["pairing_id"], wait=0, transport=transport)
    token = done["token"]
    principal = receiver.authenticate(token, transport)
    assert principal is not None
    return principal, token


def refresh(receiver: Receiver, token: str, transport: str = "native") -> Principal | None:
    return receiver.authenticate(token, transport)


async def guest(receiver: Receiver, name: str = "Jules") -> tuple[Principal, str]:
    if receiver.settings["browser.origin"] is None:
        receiver.settings.set("browser.origin", ORIGIN)
    if receiver.guests.current() is None:
        receiver.guest_open()
    invite = receiver.guests.current()
    assert invite is not None
    _, secret = receiver.guest_join({"invite": invite.token, "name": name}, address="10.0.0.9")
    principal = receiver.authenticate(secret, "browser")
    assert principal is not None
    return principal, secret


def trust(receiver: Receiver, principal: Principal, **permissions: Any) -> Principal:
    for key, value in permissions.items():
        receiver.set_permission(receiver.owner(), principal.id or "", key, value)
    principal.permissions.update(permissions)
    return principal


async def cast(
    receiver: Receiver,
    principal: Principal,
    url: str = YT,
    action: str = "play_now",
    command_id: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    preview = await receiver.resolve(principal, {"input": {"kind": "url", "url": url}})
    assert preview["preview_id"], preview
    body = {
        "command_id": command_id or uuid.uuid4().hex,
        "tv_id": receiver.identity.tv_id,
        "preview_id": preview["preview_id"],
        "candidate": extra.pop("candidate", 0),
        "action": action,
        **extra,
    }
    return await receiver.submit(principal, body)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if os.environ.get("COUCHLOOM_SKIP_INTEGRATION") == "1":
        skip = pytest.mark.skip(reason="COUCHLOOM_SKIP_INTEGRATION=1")
        for item in items:
            if "integration" in item.keywords:
                item.add_marker(skip)
