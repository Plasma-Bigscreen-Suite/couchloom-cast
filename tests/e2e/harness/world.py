"""One television for a test: the real receiver process and everything around it, all fakes.

- a private ``dbus-daemon`` (``PrivateBus``) with the fake Couchloom Remote, the fake Bigscreen
  Bridge local interfaces (Interruptions, Control, Status) and the fake Glance;
- the adapters' wire-level fakes: the bridge WebSocket with VacuumTube, Stremio TV and Couchside
  models (its ``Control`` answers through the D-Bus fake), Music Assistant, Immich and the public
  sites on a ``TestNetwork``;
- ``couchloom-castd`` (``castd.py``) with every installed plugin, in the private HOME and XDG
  folders of the test, ports chosen by the system, no mDNS, ``COUCHLOOM_CAST_TEST=1``.
"""

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from couchloom_adapters.testing import fixtures as fx
from couchloom_adapters.testing.fake_bridge import FakeBridge as AppBridge
from couchloom_adapters.testing.fake_immich import FakeImmich
from couchloom_adapters.testing.fake_ma import FakeMusicAssistant
from couchloom_adapters.testing.network import TestNetwork
from couchloom_adapters.testing.web import Sites
from couchloom_integrations.testing import FakeBridge, FakeGlance, FakeRemote, PrivateBus

from .clients import ORIGIN, BrowserClient, NativeClient, UiClient

CASTD = Path(__file__).with_name("castd.py")
ROOT = Path(__file__).resolve().parents[3]
REFUSE = "import sys\nsys.exit(1)\n"


def fake_mpv_source() -> str:
    """The media tests' fake mpv (JSON IPC, records its argv), read from their source without
    importing it; a program that refuses to start when it is not there."""
    import ast

    source = ROOT / "media" / "tests" / "component" / "test_mpv_process.py"
    try:
        tree = ast.parse(source.read_text())
    except (OSError, SyntaxError):
        return REFUSE
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "FAKE_MPV" for t in node.targets):
            return ast.literal_eval(node.value)
    return REFUSE


def stand_ins(folder: Path) -> Path:
    """``mpv`` and ``uxplay`` first on the receiver's PATH: the host's real players (the TV's own
    mpv on the build host) are never started by a test."""
    folder.mkdir(mode=0o700)
    for name, body in (("mpv", fake_mpv_source()), ("uxplay", REFUSE)):
        script = folder / name
        script.write_text(f"#!{sys.executable}\n{body}")
        script.chmod(0o700)
    return folder


def write_private(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    path.write_text(json.dumps(data))
    os.chmod(path, 0o600)


@dataclass
class World:
    root: Path
    bus: PrivateBus
    remote: FakeRemote
    bridge: FakeBridge
    glance: FakeGlance
    apps: AppBridge
    network: TestNetwork
    sites: Sites
    ma: FakeMusicAssistant
    immich: FakeImmich
    process: subprocess.Popen | None = None
    ready: dict[str, Any] = field(default_factory=dict)
    ui: UiClient | None = None
    log_path: Path | None = None
    clients: list[Any] = field(default_factory=list)

    @property
    def tv_id(self) -> str:
        return self.ready["tv_id"]

    def android(self, name: str = "Alex’s Pixel") -> NativeClient:
        client = NativeClient(self.ready["native_port"], self.ready["pin"], name)
        self.clients.append(client)
        return client

    def browser(self, proxy: Any = None) -> BrowserClient:
        if proxy is not None:
            client = BrowserClient(proxy.port, ORIGIN, tls=proxy.client_context())
        else:
            client = BrowserClient(self.ready["browser_port"], ORIGIN)
        self.clients.append(client)
        return client

    async def allow_browsers(self) -> None:
        await self.ui.call("settings.set", key="browser.origin", value=ORIGIN)

    def secrets(self) -> list[str]:
        """Every secret a client holds, to check that none reaches a log."""
        found = []
        for client in self.clients:
            found += [
                getattr(client, "token", None),
                getattr(client, "cookie", None),
                getattr(client, "csrf", None),
            ]
        return [s for s in found if s]

    def log(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path and self.log_path.exists() else ""

    async def until(self, check, within: float = 15.0, step: float = 0.05) -> Any:
        async with asyncio.timeout(within):
            while True:
                value = check()
                if asyncio.iscoroutine(value):
                    value = await value
                if value:
                    return value
                await asyncio.sleep(step)


async def start_world(
    root: Path, *, receiver_args: tuple[str, ...] = (), receiver_config: dict[str, Any] | None = None
) -> World:
    bus = PrivateBus()
    bus.start()
    network = TestNetwork()
    sites = Sites(network)
    await sites.__aenter__()
    apps = await AppBridge(sendspin_player=fx.ROOM_PLAYER).start()
    ma = await FakeMusicAssistant().start()
    immich = await FakeImmich().start()
    remote = await FakeRemote().start(bus.address)
    bridge = await FakeBridge(active_app=None).start(bus.address)
    bridge.apps = apps.control
    glance = await FakeGlance().start(bus.address)
    world = World(root, bus, remote, bridge, glance, apps, network, sites, ma, immich)

    config_home = Path(os.environ["XDG_CONFIG_HOME"])
    if receiver_config:
        write_private(config_home / "couchloom-cast" / "receiver.json", receiver_config)
    write_private(
        config_home / "bigscreen-bridge" / "config.json",
        {"host": "127.0.0.1", "port": apps.port, "token": apps.token},
    )
    write_private(
        config_home / "couchloom-cast" / "media" / "music_assistant.json",
        {
            "url": ma.url,
            "token": fx.MA_TOKEN,
            "player_id": fx.ROOM_PLAYER,
            "rooms": {"Kitchen": fx.KITCHEN_PLAYER},
        },
    )
    table = root / "network.json"
    table.write_text(
        json.dumps({"hosts": network.hosts, "ports": {a: list(t) for a, t in network.ports.items()}})
    )
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    ui_path = runtime / "couchloom-cast" / "ui.sock"
    ready_file = root / "ready.json"
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("DBUS_", "DISPLAY", "WAYLAND", "XDG_SESSION", "PULSE_", "PIPEWIRE_"))
    }
    env.update(
        bus.env(),
        COUCHLOOM_CAST_TEST="1",
        COUCHLOOM_E2E_NETWORK=str(table),
        COUCHLOOM_CAST_VOLUME_TARGET="Living Room TV speakers",
        PYTHONUNBUFFERED="1",
    )
    env["PATH"] = f"{stand_ins(root / 'bin')}:{env.get('PATH', '/usr/bin:/bin')}"
    world.log_path = root / "castd.log"
    with world.log_path.open("wb") as log:
        world.process = subprocess.Popen(  # noqa: ASYNC220 - starts and returns at once
            [
                sys.executable,
                str(CASTD),
                "--native-port",
                "0",
                "--browser-port",
                "0",
                "--native-host",
                "127.0.0.1",
                "--no-mdns",
                "--ui-socket",
                str(ui_path),
                "--ready-file",
                str(ready_file),
                *receiver_args,
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    deadline = time.monotonic() + 40
    while not ready_file.exists():
        if world.process.poll() is not None or time.monotonic() > deadline:
            await stop_world(world)
            raise RuntimeError("couchloom-castd did not start:\n" + world.log()[-4000:])
        await asyncio.sleep(0.1)
    world.ready = json.loads(ready_file.read_text())
    world.ui = await UiClient(ui_path).connect()
    return world


async def stop_world(world: World) -> None:
    for client in world.clients:
        with contextlib.suppress(Exception):
            await client.close()
    if world.ui is not None:
        await world.ui.close()
    process = world.process
    if process is not None and process.poll() is None:
        process.send_signal(signal.SIGTERM)  # only the receiver this harness started
        try:
            await asyncio.to_thread(process.wait, 15)
        except subprocess.TimeoutExpired:
            process.kill()
            await asyncio.to_thread(process.wait, 5)
    for fake in (world.glance, world.bridge, world.remote):
        with contextlib.suppress(Exception):
            fake.stop()
    for fake in (world.immich, world.ma, world.apps):
        with contextlib.suppress(Exception):
            await fake.stop()
    with contextlib.suppress(Exception):
        await world.sites.__aexit__(None, None, None)
    world.bus.stop()
