"""The supervised AirPlay receiver: a stub ``uxplay`` on PATH, private settings, and the Avahi check
against a fake Avahi on a private ``dbus-daemon`` standing in for the system bus."""

from __future__ import annotations

import json
import os
import shutil

import pytest
from couchloom_integrations.testing import PrivateBus
from dbus_next import Message
from dbus_next.aio import MessageBus

from couchloom_media.airplay import NOTES, Advertisement, UxPlayConnection, _decoders
from couchloom_media.private import read_private_json, write_private_json


class FakeAdvertisement:
    """Stands in for Avahi: names that are announced on the network."""

    def __init__(self) -> None:
        self.names: set[str] = set()
        self.asked: list[str] = []

    async def announced(self, name: str) -> bool:
        self.asked.append(name)
        return name in self.names


FAKE_UXPLAY = """\
import json, os, sys, time
with open(os.path.join(os.getcwd(), "argv.json"), "w") as f:
    json.dump(sys.argv[1:], f)
if os.environ.get("FAKE_UXPLAY_EXIT"):
    sys.exit(3)
time.sleep(30)
"""


@pytest.fixture
def uxplay(stub_binary):
    return stub_binary("uxplay", FAKE_UXPLAY)


def connection(tmp_path, uxplay, *, decoders=("avdec_h264", "avdec_aac"), ad=None, **options):
    async def found() -> set[str]:
        return set(decoders)

    return UxPlayConnection(
        tmp_path / "config",
        tmp_path / "state",
        room_name=lambda: "Living room",
        advertisement=ad or FakeAdvertisement(),
        decoders=found,
        which=lambda name: str(uxplay) if uxplay and name == "uxplay" else None,
        settle=0.3,
        **options,
    )


def read_argv(root):
    return json.loads((root / "state" / "airplay" / "argv.json").read_text())


async def test_off_until_turned_on(tmp_path, uxplay):
    conn = connection(tmp_path, uxplay)
    assert (await conn.status()).state == "off" and not conn.running
    assert (await conn.test()).state == "off"
    form = conn.describe()
    assert {f["key"] for f in form["fields"]} >= {"enabled", "name", "pin", "allow", "block", "takeover"}
    assert not any(f["secret"] for f in form["fields"])
    assert form["fields"][1]["value"] == "Living room"
    assert any("7100–7102" in n for n in form["notes"]) and len(form["notes"]) == len(NOTES)


async def test_reachable_only_when_really_advertised(tmp_path, uxplay):
    ad = FakeAdvertisement()
    ad.names.add("Living room")  # someone else already uses the room name
    conn = connection(tmp_path, uxplay, ad=ad)
    started = await conn.configure(
        {"enabled": "on", "allow": "aa:bb:cc:dd:ee:ff", "block": ["11:22:33:44:55:66"], "takeover": True}
    )
    try:
        assert conn.running and conn.name == "Living room 2"
        assert started.state == "error" and "not visible" in started.detail
        argv = read_argv(tmp_path)
        assert argv[:6] == ["-n", "Living room 2", "-nh", "-p", "7100", "-fs"]
        assert "-pin" in argv and argv[argv.index("-reg") + 1].endswith("airplay/registered")
        assert argv[argv.index("-allow") + 1] == "AA:BB:CC:DD:EE:FF" and "-restrict" in argv
        assert argv[argv.index("-block") + 1] == "11:22:33:44:55:66" and "-nohold" in argv
        ad.names.add("Living room 2")
        status = await conn.status()
        assert status.state == "connected" and status.detail == "Visible as Living room 2"
        proc = conn.proc
        assert (await conn.start()) == status and conn.proc is proc  # already running: not started twice
        assert (tmp_path / "config" / "media" / "airplay.json").stat().st_mode & 0o777 == 0o600
        assert (tmp_path / "state" / "airplay").stat().st_mode & 0o777 == 0o700
        described = conn.describe()
        assert described["fields"][4]["value"] == ["AA:BB:CC:DD:EE:FF"]
    finally:
        off = await conn.disconnect()
    assert off.state == "off" and not conn.running
    assert read_private_json(tmp_path / "config" / "media" / "airplay.json")["enabled"] is False


async def test_names_taken_up_to_nine_times(tmp_path, uxplay):
    ad = FakeAdvertisement()
    ad.names.update({"Den", *(f"Den {n}" for n in range(2, 10))})
    conn = connection(tmp_path, uxplay, ad=ad)
    assert await conn.unique_name("Den") == "Den 9"  # gives up after nine tries
    assert ad.asked == ["Den", *(f"Den {n}" for n in range(2, 9))]


async def test_refusals(tmp_path, uxplay, monkeypatch):
    missing = connection(tmp_path / "a", None)
    refused = await missing.configure({"enabled": True})
    assert refused.state == "unsupported" and refused.detail == "UxPlay is not installed on this TV"
    assert (await missing.status()).state == "unsupported"
    no_codecs = connection(tmp_path / "b", uxplay, decoders=("autovideosink", "avdec_h264"))
    refused = await no_codecs.configure({"enabled": True})
    assert refused.state == "unsupported" and "decoders" in refused.detail and not no_codecs.running
    assert (await no_codecs.status()).detail == refused.detail  # the reason is kept
    conn = connection(tmp_path / "c", uxplay)
    assert (await conn.configure({"name": "x" * 60})).state == "error"
    assert (await conn.configure({"name": "Den\nTV"})).state == "error"
    assert (await conn.configure({"allow": "not-a-device"})).state == "error"
    assert (await conn.configure({"block": [7]})).state == "error"
    monkeypatch.setenv("FAKE_UXPLAY_EXIT", "1")
    crashed = await conn.configure({"enabled": True, "pin": False, "name": "Den"})
    assert crashed.state == "error" and crashed.detail == "UxPlay stopped (exit 3)"
    argv = read_argv(tmp_path / "c")
    assert "-pin" not in argv and "-reg" not in argv and argv[1] == "Den"
    configured = connection(tmp_path / "d", uxplay)
    os.makedirs(tmp_path / "d" / "config" / "media", mode=0o700)
    await configured.configure({"enabled": False})
    data = read_private_json(configured.path)
    data["binary"] = str(tmp_path / "nowhere")
    write_private_json(configured.path, {**data, "enabled": True})
    assert configured.binary() is None and (await configured.status()).state == "unsupported"
    data["binary"] = str(uxplay)
    write_private_json(configured.path, {**data, "enabled": True})
    assert configured.binary() == str(uxplay)
    assert (await configured.status()).detail == "Not running"


async def test_code_without_remembering_and_names(tmp_path, uxplay):
    conn = connection(tmp_path, uxplay)
    try:
        await conn.configure(
            {"enabled": "yes", "remember": "0", "name": "  ", "allow": "", "takeover": "off"}
        )
        argv = read_argv(tmp_path)
        assert "-pin" in argv and "-reg" not in argv and "-restrict" not in argv and "-nohold" not in argv
        assert conn.name == "Living room" and conn.settings()["name"] is None
    finally:
        await conn.stop()


async def test_a_stubborn_receiver_is_killed(tmp_path):
    # A shell stub ignores SIGTERM from its first instruction, long before the settle time is over.
    stubborn = tmp_path / "uxplay-stubborn"
    stubborn.write_text("#!/bin/sh\ntrap '' TERM\nexec sleep 30\n")
    stubborn.chmod(0o700)
    conn = connection(tmp_path, stubborn, stop_timeout=0.2)
    await conn.configure({"enabled": True})
    proc = conn.proc
    assert conn.running
    await conn.stop()
    assert proc.returncode == -9 and conn.proc is None
    await conn.stop()  # nothing left to stop


def test_loose_or_broken_settings_are_ignored(tmp_path, uxplay):
    conn = connection(tmp_path, uxplay)
    write_private_json(conn.path, {"enabled": True, "port": "7100", "allow": ["bad", "AA:BB:CC:DD:EE:FF"]})
    settings = conn.settings()
    assert settings["enabled"] and settings["port"] == 7100 and settings["allow"] == ["AA:BB:CC:DD:EE:FF"]
    os.chmod(conn.path, 0o644)
    assert conn.settings()["enabled"] is False  # others could have changed it: not trusted
    conn.path.write_text("{oops")
    os.chmod(conn.path, 0o600)
    assert conn.settings()["enabled"] is False


async def test_uxplay_found_on_path(tmp_path, uxplay, monkeypatch):
    monkeypatch.setenv("PATH", f"{uxplay.parent}{os.pathsep}{os.environ['PATH']}")
    conn = UxPlayConnection(tmp_path / "config", tmp_path / "state")
    assert conn.binary() == str(uxplay) and conn.room_name() == "Living room"
    assert isinstance(conn.advertisement, Advertisement)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert conn.binary() is None


async def test_decoder_probe(stub_binary):
    probe = stub_binary(
        "python-probe",
        "import sys\nassert sys.argv[1:3] == ['-I', '-c'] and 'Gst.ElementFactory.find' in sys.argv[3]\n"
        "print('avdec_h264 avdec_aac autovideosink')\n",
    )
    assert await _decoders(str(probe)) == {"avdec_h264", "avdec_aac", "autovideosink"}
    assert await _decoders(str(probe.parent / "missing-python")) == set()
    failing = stub_binary(
        "python-without-gi", "import sys\nprint('Traceback', file=sys.stderr)\nsys.exit(1)\n"
    )
    assert await _decoders(str(failing)) == set()


# -- the Avahi check on a private bus ------------------------------------------------------------


@pytest.fixture
async def avahi(need, monkeypatch):
    """A fake ``org.freedesktop.Avahi`` on a private bus that the 'system bus' address points at."""
    need(PrivateBus.available() and shutil.which("dbus-daemon") is not None, "needs dbus-daemon")
    announced = {"Living Room TV"}
    calls = []
    with PrivateBus() as bus:
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", bus.address)
        service = await MessageBus(bus_address=bus.address).connect()
        await service.request_name("org.freedesktop.Avahi")

        def handler(message: Message):
            if message.member != "ResolveService":
                return None
            calls.append(message.body)
            name = message.body[2]
            if name not in announced:
                return Message.new_error(message, "org.freedesktop.Avahi.TimeoutError", "Timeout reached")
            return Message.new_method_return(
                message,
                "iissssisqaayu",
                [2, 0, name, "_airplay._tcp", "local", "tv.local", 0, "192.168.1.20", 7000, [], 0],
            )

        service.add_message_handler(handler)
        yield calls
        service.disconnect()


async def test_announced_names_resolve_through_avahi(avahi):
    probe = Advertisement()
    assert await probe.announced("Living Room TV")
    assert not await probe.announced("Kitchen TV")
    assert [c[2] for c in avahi] == ["Living Room TV", "Kitchen TV"]
    assert all(c[3:5] == ["_airplay._tcp", "local"] for c in avahi)
    # A name that cannot even be sent (not valid UTF-8) is simply not announced.
    assert not await probe.announced("Den \udc80")


async def test_no_system_bus_means_not_announced():
    # conftest points the system bus at a socket that does not exist: the machine's Avahi is never asked.
    assert not await Advertisement().announced("Living Room TV")
