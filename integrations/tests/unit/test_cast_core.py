"""The Cast component's request handling, permissions and deduplication, without a bus."""

import asyncio
import json
from pathlib import Path

import pytest

from couchloom_integrations.home_assistant import CastCore
from couchloom_integrations.receiver_client import ReceiverError
from couchloom_integrations.settings import HomeAssistantSettings

FIXTURE = Path(__file__).resolve().parents[3] / "protocol" / "fixtures" / "household.json"


class FakeReceiver:
    def __init__(self, fail=None):
        self.submitted = []
        self.controlled = []
        self.fail = fail

    async def submit(self, *, command_id, url, action, start_time):
        await asyncio.sleep(0)
        if self.fail:
            raise ReceiverError(self.fail, "refused")
        self.submitted.append((command_id, url, action, start_time))
        return {"command_id": command_id, "status": "awaiting_approval" if action == "ask" else "queued"}

    async def control(self, action):
        self.controlled.append(action)
        return {}


def core(receiver=None, **settings):
    made = CastCore(HomeAssistantSettings(**settings), receiver or FakeReceiver())
    made.update(json.loads(FIXTURE.read_text(encoding="utf-8")))
    return made


async def run(made, **request):
    return await made.execute(json.dumps(request))


async def test_get_state_is_the_view():
    made = core(enabled=True)
    reply = await run(made, id="1", command="get_state")
    assert reply["ok"] and reply["result"]["state"] == "playing"


async def test_nothing_but_get_state_while_disabled():
    receiver = FakeReceiver()
    reply = await run(core(receiver), id="1", command="send", url="https://youtu.be/x")
    assert reply["error"]["code"] == "unsupported"
    assert receiver.submitted == []


@pytest.mark.parametrize(
    ("rule", "asked", "sent"),
    [
        ("ask", "play_now", "ask"),
        ("play_now", "play_now", "play_now"),
        ("play_now", "ask", "ask"),
        ("queue_only", "play_now", "queue"),
    ],
)
async def test_interruption_rule_applies(rule, asked, sent):
    receiver = FakeReceiver()
    reply = await run(
        core(receiver, enabled=True, interrupt=rule),
        id="1",
        command="send",
        url="https://youtu.be/x",
        action=asked,
    )
    assert reply["ok"], reply
    assert receiver.submitted[0][2] == sent


async def test_blocked_cannot_send():
    reply = await run(core(enabled=True, interrupt="block"), id="1", command="send", url="https://youtu.be/x")
    assert reply["error"]["code"] == "unsupported"


async def test_same_request_id_sends_once_and_command_id_is_stable():
    receiver = FakeReceiver()
    made = core(receiver, enabled=True)
    first, second = await asyncio.gather(
        run(made, id="dup", command="enqueue", url="https://youtu.be/x"),
        run(made, id="dup", command="enqueue", url="https://youtu.be/x"),
    )
    third = await run(made, id="dup", command="enqueue", url="https://youtu.be/x")
    assert first == second == third
    assert len(receiver.submitted) == 1
    other = core(FakeReceiver(), enabled=True)
    again = await run(other, id="dup", command="enqueue", url="https://youtu.be/x")
    assert again["result"]["command_id"] == first["result"]["command_id"]


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "https://user:pw@example.com/", "javascript:alert(1)", "https://", "x" * 3000, 5],
)
async def test_bad_urls_are_refused(url):
    receiver = FakeReceiver()
    reply = await run(core(receiver, enabled=True), id="1", command="enqueue", url=url)
    assert reply["error"]["code"] == "invalid_request"
    assert receiver.submitted == []


async def test_malformed_requests():
    made = core(enabled=True)
    assert (await made.execute("not json"))["error"]["code"] == "invalid_request"
    assert (await made.execute(json.dumps({"command": "get_state"})))["id"] == ""
    assert (await made.execute("x" * 20000))["error"]["code"] == "invalid_request"
    unknown = await run(made, id="1", command="enqueue", url="https://a.example/", extra=1)
    assert unknown["error"]["code"] == "invalid_request"
    assert (await run(made, id="2", command="reboot"))["error"]["code"] == "unsupported"
    bad_start = await run(made, id="3", command="send", url="https://a.example/", start_time=True)
    assert bad_start["error"]["code"] == "invalid_request"


async def test_stop_needs_permission_and_targets_the_current_item():
    receiver = FakeReceiver()
    assert (await run(core(receiver, enabled=True), id="1", command="stop"))["error"]["code"] == "unsupported"
    made = core(receiver, enabled=True, allow_stop=True)
    assert (await run(made, id="2", command="stop"))["ok"]
    assert receiver.controlled == ["stop"]


async def test_private_session_cannot_be_controlled():
    receiver = FakeReceiver()
    made = core(receiver, enabled=True, allow_stop=True, allow_control=True)
    made.update({"receiver": {"state": "ready"}, "now_playing": {"private": True, "status": "playing"}})
    assert (await run(made, id="1", command="stop"))["error"]["code"] == "unsupported"
    assert (await run(made, id="2", command="control", action="pause"))["error"]["code"] == "unsupported"
    assert receiver.controlled == []


async def test_receiver_errors_map_to_closed_codes():
    reply = await run(
        core(FakeReceiver(fail="forbidden"), enabled=True),
        id="1",
        command="enqueue",
        url="https://a.example/",
    )
    assert reply["error"]["code"] == "unsupported"
    reply = await run(
        core(FakeReceiver(fail="weird"), enabled=True), id="1", command="enqueue", url="https://a.example/"
    )
    assert reply["error"]["code"] == "unavailable"


async def test_identical_snapshots_do_not_change_the_view():
    made = core(enabled=True)
    snapshot = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert made.update(snapshot) is False
    snapshot["now_playing"]["position"] = 1000.0
    assert made.update(snapshot) is False
    snapshot["queue"]["items"].pop()
    assert made.update(snapshot) is True
