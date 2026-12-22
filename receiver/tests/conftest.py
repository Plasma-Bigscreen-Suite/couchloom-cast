"""Shared fixtures: a receiver with every port faked, in private directories, and small helpers."""

from __future__ import annotations

import asyncio
import json
import tempfile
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
from couchloom_receiver.util import Clock

ORIGIN = "https://cast.home.example"
YT = "https://www.youtube.com/watch?v=ALPINELIGHT&t=734"
COAST = "https://www.youtube.com/watch?v=COASTBYRAIL"


class FakeClock(Clock):
    """Wall and monotonic time that move only when a test says so."""

    def __init__(self, now: float = 1_800_000_000.0):
        self.now = now
        self.mono = 1000.0

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.now += seconds
        self.mono += seconds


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


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """A small installed web app, with files that must never be served."""
    root = tmp_path / "web"
    (root / "js").mkdir(parents=True)
    (root / "icons").mkdir()
    (root / "index.html").write_text("<!doctype html><title>app</title>")
    (root / "sw.js").write_text("// sw")
    (root / "manifest.webmanifest").write_text("{}")
    (root / "icons" / "mark.svg").write_text("<svg/>")
    (root / "js" / "routes.js").write_text("export const APP_PATHS = ['/', '/cast', '/sent/*', '/g'];\n")
    (root / ".env").write_text("hidden")
    (root / "notes.txt").write_text("not an allowed type")
    (tmp_path / "secret.html").write_text("outside")
    (root / "escape.html").symlink_to(tmp_path / "secret.html")
    return root


def table(mapping):
    """A resolver answering from ``mapping`` (host -> addresses); it records each lookup."""
    calls = []

    async def resolve(host, port):
        calls.append(host)
        if host not in mapping:
            raise OSError("NXDOMAIN")
        return mapping[host]

    resolve.calls = calls
    return resolve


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


class UiClient:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader, self.writer = reader, writer
        self.events: list[dict[str, Any]] = []
        self.counter = 0

    @classmethod
    async def connect(cls, path) -> UiClient:
        reader, writer = await asyncio.open_unix_connection(str(path), limit=2**22)
        return cls(reader, writer)

    async def read(self) -> dict[str, Any]:
        return json.loads(await asyncio.wait_for(self.reader.readline(), 5))

    async def call(self, command: str, **args: Any) -> dict[str, Any]:
        self.counter += 1
        ident = self.counter
        self.writer.write(json.dumps({"id": ident, "command": command, **args}).encode() + b"\n")
        await self.writer.drain()
        while True:
            message = await self.read()
            if message.get("id") == ident and "ok" in message:
                return message
            self.events.append(message)

    async def ok(self, command: str, **args: Any) -> Any:
        reply = await self.call(command, **args)
        assert reply["ok"], reply
        return reply["result"]

    async def close(self) -> None:
        self.writer.close()


def short_socket_dir() -> Path:
    """AF_UNIX paths are limited to about 100 bytes; pytest's tmp_path can be longer."""
    return Path(tempfile.mkdtemp(prefix="cl-"))
