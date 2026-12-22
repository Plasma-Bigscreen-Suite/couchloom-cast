"""The real couchloom-castd process with the integrations plugin loaded from its entry point.

The daemon runs as its own process with private HOME, XDG and runtime folders and a private
dbus-daemon, where the fakes of Bigscreen Bridge and Couchloom Remote stand in for the TV's
services. What is checked here is the plugin's life in a real receiver: it owns
``org.bigscreen.Cast`` while the process runs and gives it up when it stops, it reads its settings
from the receiver's configuration folder, Home Assistant's requests reach the receiver through
its real UI socket, and a receiver started without a session bus still runs.
"""

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from dbus_next.service import ServiceInterface, method

from couchloom_integrations.receiver_client import UiSocketReceiver
from couchloom_integrations.testing import FakeBridge, FakeRemote
from couchloom_integrations.testing.fakes import Tv, connect

START_S = 40


class Castd:
    def __init__(self, root: Path, bus_env: dict[str, str]) -> None:
        self.root = root
        self.ui = Path(os.environ["XDG_RUNTIME_DIR"]) / "couchloom-cast" / "ui.sock"
        self.ready = root / "ready.json"
        self.log_path = root / "castd.log"
        env = {key: value for key, value in os.environ.items() if not key.startswith(("DBUS_", "DISPLAY"))}
        env.update(bus_env, COUCHLOOM_CAST_TEST="1", PYTHONUNBUFFERED="1")
        self.env = env
        self.process: subprocess.Popen | None = None

    async def start(self) -> "Castd":
        code = "import sys; from couchloom_receiver.daemon import main; sys.exit(main())"
        arguments = ["--native-port", "0", "--browser-port", "0", "--native-host", "127.0.0.1"]
        arguments += ["--no-mdns", "--ui-socket", str(self.ui), "--ready-file", str(self.ready)]
        with self.log_path.open("wb") as log:
            self.process = subprocess.Popen(  # noqa: ASYNC220 - starts and returns at once
                [sys.executable, "-c", code, *arguments],
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        deadline = time.monotonic() + START_S
        while not self.ready.exists():
            if self.process.poll() is not None or time.monotonic() > deadline:
                self.stop()
                raise RuntimeError("couchloom-castd did not start:\n" + self.log()[-4000:])
            await asyncio.sleep(0.1)
        return self

    def log(self) -> str:
        return self.log_path.read_text(encoding="utf-8", errors="replace")

    def stop(self) -> int | None:
        if self.process is None:
            return None
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)  # only the receiver this test started
            try:
                self.process.wait(15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(5)
        code, self.process = self.process.returncode, None
        return code

    async def call(self, command: str, **arguments):
        return await UiSocketReceiver(self.ui, timeout_s=10).request(command, **arguments)


def write_settings(**values) -> None:
    folder = Path(os.environ["XDG_CONFIG_HOME"]) / "couchloom-cast"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "home-assistant.json").write_text(json.dumps(values), encoding="utf-8")


async def until(condition, within=10.0):
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if await condition():
            return True
        await asyncio.sleep(0.05)
    return False


@pytest.fixture
async def started(private_bus, tmp_path):
    made = []

    async def start(env=None):
        castd = await Castd(tmp_path, private_bus.env() if env is None else env).start()
        made.append(castd)
        return castd

    yield start
    for castd in made:
        castd.stop()


async def test_home_assistant_reaches_the_receiver_through_the_plugin(private_bus, started):
    write_settings(enabled=True, allow_stop=True)
    bridge = await FakeBridge().start(private_bus.address)
    remote = await FakeRemote(Tv(power="standby", source="other")).start(private_bus.address)
    castd = await started()

    async def listed():
        return "cast" in bridge.components

    assert await until(listed), castd.log()[-2000:]
    component = bridge.components["cast"]
    assert component["component"] == "cast" and component["enabled"] is True
    assert "stop" in component["capabilities"]

    # Home Assistant -> bridge -> org.bigscreen.Cast in couchloom-castd -> the receiver's own UI
    # socket -> the receiver's address checks, and the refusal back in the components' closed list.
    refused = await bridge.cast("enqueue", id="ha-1", url="http://127.0.0.1/alpine-light.mp4")
    assert refused == {
        "id": "ha-1",
        "ok": False,
        "error": {"code": "unavailable", "message": "That address is on a private or local network"},
    }
    # Nothing plays: stop and pause are not offered, so they never reach the receiver.
    assert (await bridge.cast("stop", id="ha-2"))["error"]["code"] == "unsupported"
    assert (await bridge.cast("control", id="ha-3", action="pause"))["error"]["code"] == "unsupported"

    # The room control of the plugin reads the (fake) Remote for the receiver's snapshot.
    cec = (await castd.call("state"))["receiver"]["cec"]
    assert cec == {"connected": True, "tv_power": "standby", "active_source": False}

    status = await castd.call("connections.test", connection="home_assistant")
    assert (status["state"], status["detail"]) == ("connected", None)
    assert remote.tv.calls == []  # reading and refusing never wakes the TV

    assert castd.stop() == 0

    async def gone():
        return "cast" not in bridge.components

    assert await until(gone)  # the name went with the process: the bridge forgets the component
    log = castd.log()
    assert "Traceback" not in log and "Living Room" not in log
    bridge.stop()
    remote.stop()


class Squatter(ServiceInterface):
    def __init__(self):
        super().__init__("org.bigscreen.Cast")

    @method()
    def Execute(self, request: "s") -> "s":
        data = json.loads(request)
        return json.dumps({"id": data["id"], "ok": True, "result": {"component": "cast", "state": "other"}})


async def test_a_name_already_taken_leaves_the_receiver_running(private_bus, started):
    write_settings(enabled=True)
    squatter = await connect(private_bus.address)
    squatter.export("/org/bigscreen/Cast", Squatter())
    await squatter.request_name("org.bigscreen.Cast")
    bridge = await FakeBridge().start(private_bus.address)
    castd = await started()

    async def warned():
        return "org.bigscreen.Cast is taken" in castd.log()

    await castd.call("connections.test", connection="home_assistant")  # asks for the name again
    assert await until(warned)
    assert (await bridge.refresh_cast())["state"] == "other"  # the first owner still answers
    assert (await castd.call("state"))["tv"]["name"]
    bridge.stop()
    squatter.disconnect()


async def test_without_a_session_bus_the_receiver_still_runs(started):
    write_settings(enabled=True)
    castd = await started(env={})
    status = await castd.call("connections.test", connection="home_assistant")
    assert (status["state"], status["detail"]) == ("error", "No session bus")
    assert (await castd.call("state"))["tv"]["name"]
