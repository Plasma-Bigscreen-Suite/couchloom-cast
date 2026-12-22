"""couchloom-castd in-process: a fixture run without data directories, mDNS failures and renewals,
and fixtures that carry redacted rows."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import tempfile
from pathlib import Path

import pytest
from couchloom_protocol.fixtures import load_fixture

from couchloom_receiver import daemon as daemon_module

from ..conftest import UiClient, make_receiver


@pytest.fixture
def root(monkeypatch):
    path = Path(tempfile.mkdtemp(prefix="cl-"))  # short: AF_UNIX paths are limited
    for name, sub in (("XDG_CONFIG_HOME", "c"), ("XDG_CACHE_HOME", "k"), ("XDG_RUNTIME_DIR", "r")):
        monkeypatch.setenv(name, str(path / sub))
    monkeypatch.setenv("XDG_DATA_HOME", str(path / "d"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


async def start(args: list[str], ready: Path) -> tuple[asyncio.Task, asyncio.Event, dict]:
    stop = asyncio.Event()
    task = asyncio.ensure_future(daemon_module.run(daemon_module.parse_args(args), stop))
    for _ in range(200):
        if ready.exists():  # noqa: ASYNC240 - a tiny local file, polled
            return task, stop, json.loads(ready.read_text())  # noqa: ASYNC240
        if task.done():
            raise AssertionError(f"the receiver ended: {task.result()}")
        await asyncio.sleep(0.05)
    raise AssertionError("the receiver did not start")


LISTEN = ["--native-port", "0", "--browser-port", "0", "--native-host", "127.0.0.1"]


async def test_a_fixture_run_without_a_data_home_uses_a_scratch_directory(root, monkeypatch):
    monkeypatch.delenv("XDG_DATA_HOME")
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    task, stop, ready = await start(
        [*LISTEN, "--fixture", "household", "--ready-file", str(root / "ready.json")], root / "ready.json"
    )
    scratch = [p for p in root.iterdir() if p.name.startswith("couchloom-cast-fixture-")]
    assert len(scratch) == 1 and (scratch[0] / "state" / "receiver.db").exists()
    assert ready["tv_id"]
    stop.set()
    assert await asyncio.wait_for(task, 10) == 0


async def test_mdns_failure_at_start_and_a_renewed_identity(root, monkeypatch, caplog):
    updates: list[tuple] = []

    class Advertiser:
        def __init__(self, port):
            self.port = port

        async def update(self, tv_id, name, pin):
            updates.append((tv_id, name, pin))
            if len(updates) == 1:
                raise OSError("no multicast on this network")

        async def close(self):
            updates.append(("closed",))

    import couchloom_receiver.mdns as mdns

    monkeypatch.setattr(mdns, "Advertiser", Advertiser)
    ready_file = root / "ready.json"
    with caplog.at_level(logging.WARNING, logger="couchloom_receiver"):
        task, stop, ready = await start([*LISTEN, "--fakes", "--ready-file", str(ready_file)], ready_file)
    assert "mDNS advertisement failed: OSError" in caplog.text
    client = await UiClient.connect(ready["ui_socket"])
    assert (await client.read())["type"] == "snapshot"
    renewed = await client.ok("identity.renew")
    await client.ok("test.idle")
    assert updates[-1] == (ready["tv_id"], "Living Room TV", renewed["pin"])  # advertised again
    await client.close()
    stop.set()
    assert await asyncio.wait_for(task, 10) == 0
    assert updates[-1] == ("closed",)


async def test_fixture_rows_hidden_from_the_viewer_are_not_loaded(paths):
    receiver, _ = make_receiver(paths)
    await receiver.start()
    try:
        data = load_fixture("household")
        visible = [i["media"]["title"] for i in data["queue"]["items"]]
        data["queue"]["items"].append({"private": True, "item_id": None})
        receiver.load_fixture(data)
        assert [i["media"]["title"] for i in receiver.queue] == visible
    finally:
        await receiver.stop()
