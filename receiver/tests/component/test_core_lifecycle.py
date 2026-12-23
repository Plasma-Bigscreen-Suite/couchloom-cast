"""The receiver's start, stop and restart paths, its background work, surfaces and identity."""

from __future__ import annotations

import asyncio
import logging
import uuid

import pytest

import couchloom_receiver.core as core_module
import couchloom_receiver.db as db_module
from couchloom_receiver.util import ApiError

from ..conftest import COAST, YT, cast, fakes_of, guest, make_receiver, pair, settle, trust
from .test_local_extras import FakeCoordinator, watching

CROSSING = "https://films.example/the-crossing"


async def never_answers(*args, **kwargs):
    await asyncio.Event().wait()


async def test_leftover_transfer_files_are_removed_at_start(paths, caplog):
    receiver, fakes = make_receiver(paths)
    fakes.transfers.root.mkdir(parents=True)
    leftover = fakes.transfers.root / "t-0001.part"
    leftover.write_bytes(b"half a file")
    with caplog.at_level(logging.INFO, logger="couchloom_receiver.core"):
        await receiver.start()
    try:
        assert not leftover.exists()
        assert "Removed 1 leftover transfer file(s)" in caplog.text
    finally:
        await receiver.stop()


async def test_shutdown_goes_on_when_guards_and_players_fail(paths, caplog):
    class Stuck(FakeCoordinator):
        async def close_all(self):
            raise RuntimeError("bus gone")

    receiver, fakes = make_receiver(paths)
    receiver.registry.set_surface_coordinator(Stuck())
    closed = []

    async def close_broken():
        raise OSError("mpv already gone")

    async def close_ok():
        closed.append("browser")

    fakes.players["direct"].close = close_broken
    fakes.players["browser"].close = close_ok
    for connection, close in zip(
        receiver.registry.connections.values(), (close_broken, close_ok), strict=False
    ):
        connection.close = close
    await receiver.start()
    with caplog.at_level(logging.WARNING, logger="couchloom_receiver.core"):
        await receiver.stop()
    assert receiver.state == "stopped" and closed == ["browser", "browser"]
    assert "Ending surface guards failed: RuntimeError" in caplog.text
    assert "Closing player direct failed: OSError" in caplog.text
    assert "Closing connection " in caplog.text


async def test_a_failed_background_task_is_logged(rx, caplog):
    async def broken():
        raise ValueError("bad state")

    with caplog.at_level(logging.ERROR, logger="couchloom_receiver.core"):
        rx._spawn(broken())
        await rx.idle()
    assert "Background task failed: ValueError" in caplog.text


async def test_the_sweeper_survives_a_failing_sweep(rx, caplog, monkeypatch):
    swept = asyncio.Event()
    calls = []

    def sweep():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("store busy")
        swept.set()

    monkeypatch.setattr(rx, "sweep", sweep)
    with caplog.at_level(logging.ERROR, logger="couchloom_receiver.core"):
        await asyncio.wait_for(swept.wait(), 5)
    assert "Sweep failed: RuntimeError" in caplog.text


async def test_restart_expires_a_match_nobody_chose(paths):
    first, _ = make_receiver(paths)
    await first.start()
    alex, _ = await pair(first)
    trust(first, alex, interrupt="play_now")
    result = await cast(first, alex, CROSSING, candidate=None)
    assert result["status"] == "awaiting_approval" and first.match is not None
    await first.stop()
    second, _ = make_receiver(paths)
    await second.start()
    try:
        status = second.command_status(second.owner(), result["command_id"])
        assert status["status"] == "expired" and status["detail"]["message"] == "The receiver restarted"
        assert second.match is None
    finally:
        await second.stop()


async def test_restart_drops_a_queued_open_that_never_reached_the_player(paths):
    """The receiver stopped while a queue item was being opened: never resent, never stuck."""
    first, fakes = make_receiver(paths)
    await first.start()
    player = fakes.players["vacuumtube"]
    real_info = player.info
    answers = [1]  # the queue's own check is answered; the open's check never is

    async def info():
        if answers:
            answers.pop()
            return await real_info()
        await never_answers()

    queued = await cast(first, first.owner(), YT, action="queue")
    player.info = info  # before the queue starts: submit does not yield to the loop
    for _ in range(50):
        if first.command_status(first.owner(), queued["command_id"])["status"] == "opening":
            break
        await asyncio.sleep(0)
    await first.stop()
    second, fakes = make_receiver(paths)
    await second.start()
    try:
        failed = second.command_status(second.owner(), queued["command_id"])
        assert failed["status"] == "failed" and failed["detail"]["message"] == "The receiver restarted"
        assert [i["command_id"] for i in second.queue] == [queued["command_id"]]
        coast = await cast(second, second.owner(), COAST, action="queue")
        await settle(second)
        assert [i["command_id"] for i in second.queue] == []  # the stale item left the queue
        assert second.now["command_id"] == coast["command_id"]
        assert [o.command_id for o in fakes.players["vacuumtube"].opens] == [coast["command_id"]]
    finally:
        await second.stop()


def test_nothing_is_published_outside_the_event_loop(paths):
    receiver, fakes = make_receiver(paths)
    receiver.pairing_offer()  # an event with no running loop (a fixture load, a test)
    assert receiver._publish_handle is None and fakes.publisher.snapshots == []
    receiver.store.close()


async def test_publishers_first_see_the_state_at_start_not_the_state_at_the_first_round(paths):
    # Publishers diff each snapshot against the one before (Glance announces a newly queued item),
    # so their first snapshot must be the receiver as it started: a change made before the first
    # debounced round (0.2 s after the first event) is still a change, not part of the baseline.
    receiver, fakes = make_receiver(paths)
    await receiver.start()
    try:
        at_start = receiver.revision
        receiver.pairing_offer()  # a change at once, inside the first debounce window
        changed = receiver.revision
        for _ in range(100):
            if fakes.publisher.snapshots and fakes.publisher.snapshots[-1]["revision"] >= changed:
                break
            await asyncio.sleep(0.05)
        revisions = [s["revision"] for s in fakes.publisher.snapshots]
        assert revisions[0] == at_start and revisions[-1] >= changed > at_start
    finally:
        await receiver.stop()


async def test_a_failing_publisher_does_not_stop_the_others(rx, caplog):
    class Broken:
        async def publish(self, snapshot):
            raise ConnectionError("Home Assistant went away")

    class Recorder:
        def __init__(self):
            self.seen = asyncio.Event()

        async def publish(self, snapshot):
            self.seen.set()

    recorder = Recorder()
    rx.registry.publishers.insert(0, Broken())
    rx.registry.add_publisher(recorder)
    with caplog.at_level(logging.WARNING, logger="couchloom_receiver.core"):
        rx.pairing_offer()
        await asyncio.wait_for(recorder.seen.wait(), 5)
    assert "A state publisher failed: ConnectionError" in caplog.text


async def test_a_slow_publisher_does_not_let_a_newer_snapshot_overtake_an_older_one(rx):
    class SlowOnce:
        def __init__(self):
            self.entered, self.release, self.seen = asyncio.Event(), asyncio.Event(), []

        async def publish(self, snapshot):
            self.seen.append(id(snapshot))
            if len(self.seen) == 1:
                self.entered.set()
                await self.release.wait()

    class Recorder:
        def __init__(self):
            self.seen = []

        async def publish(self, snapshot):
            self.seen.append(id(snapshot))

    slow, recorder = SlowOnce(), Recorder()
    rx.registry.publishers.insert(0, slow)
    rx.registry.add_publisher(recorder)
    rx.pairing_offer()
    await asyncio.wait_for(slow.entered.wait(), 5)
    rx.pairing_cancel_offer()
    await asyncio.sleep(0.5)  # the second round is due while the first is still held
    slow.release.set()
    for _ in range(100):
        if len(recorder.seen) == 2:
            break
        await asyncio.sleep(0.05)
    assert len(recorder.seen) == 2 and recorder.seen == slow.seen


async def test_tv_app_leaving_with_three_surfaces_gives_the_focus_back_once(rx):
    coordinator = FakeCoordinator()
    rx.registry.set_surface_coordinator(coordinator)
    alex = await watching(rx)
    jules, _ = await guest(rx)
    await cast(rx, jules, COAST)
    rx.pairing_offer()
    rx.pair_start(
        {
            "device_name": "Maya",
            "platform": "ios",
            "code": rx.pairing.current_offer().code,
            "client_nonce": "n" * 22,
        },
        address="10.0.0.7",
        transport="native",
    )
    await cast(rx, alex, CROSSING, candidate=None)
    sub, _ = rx.subscribe(rx.owner(), "ui")
    sub.tv_app = True
    await settle(rx)
    assert [c[1] for c in coordinator.calls] == ["incoming_cast", "pairing_request", "match"]
    rx.unsubscribe(sub)
    await settle(rx)
    closes = [c for c in coordinator.calls if c[0] == "closed"]
    assert sorted(c[2] for c in closes) == [1, 2, 3]
    assert [c[2] for c in closes if c[3]] == [1]  # only the first ticket restores the focus


async def test_approval_respects_the_device_limit(rx, monkeypatch):
    monkeypatch.setattr(core_module, "MAX_DEVICES", 1)
    started = []
    for name, address in (("Alex’s Pixel", "10.0.0.5"), ("Maya’s iPhone", "10.0.0.6")):
        offer = rx.pairing_offer()
        started.append(
            rx.pair_start(
                {"device_name": name, "platform": "android", "code": offer["code"], "client_nonce": "n" * 22},
                address=address,
                transport="native",
            )
        )
    rx.pair_decide(started[0]["pairing_id"], True)
    with pytest.raises(ApiError, match="32 paired devices") as full:
        rx.pair_decide(started[1]["pairing_id"], True)
    assert full.value.code == "conflict"
    assert rx.pairing.get(started[1]["pairing_id"]).state == "pending"


async def test_removing_a_mirroring_phone_stops_the_mirror_once(rx):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="ask")
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    rx.revoke(alex.id)
    await rx.mirror_stop(rx.owner())  # the TV stops it too, before the removal's own stop runs
    await rx.idle()
    assert rx.mirror is None and fakes_of(rx).mirror.stopped == [started["mirror_id"]]


async def test_private_session_reaches_open_sockets(rx):
    alex, token = await pair(rx)
    connection = rx.authenticate(token, "native")
    sub, _ = rx.subscribe(connection, "ws")
    other, _ = rx.subscribe(rx.owner(), "ui")
    rx.set_private(alex, True)
    assert sub.principal.private_session is True and other.principal.private_session is False


async def test_identity_changes_are_announced(rx):
    announced = []
    rx.on_identity_changed = lambda: announced.append(rx.identity.pin)
    renewed = rx.identity_renew()
    rotated = rx.identity_rotate()
    assert announced == [renewed["pin"], rotated["pin"]] and renewed["pin"] != rotated["pin"]


async def test_deciding_after_the_command_record_was_pruned(rx, monkeypatch):
    monkeypatch.setattr(db_module, "MAX_COMMANDS", 2)
    jules, _ = await guest(rx)
    asked = await cast(rx, jules, COAST)
    await cast(rx, jules, YT, action="queue")
    await cast(rx, jules, "https://youtu.be/dQw4w9WgXcQ", action="queue")
    with pytest.raises(ApiError) as gone:
        rx.decide_request(rx.owner(), asked["request_id"], "play_now")
    assert gone.value.code == "not_found"


async def test_unknown_and_finished_commands(rx):
    jules, _ = await guest(rx)
    with pytest.raises(ApiError) as unknown:
        rx.command_status(jules, "c-unknown")
    assert unknown.value.code == "not_found"
    with pytest.raises(ApiError):
        rx.command_to_queue(jules, "c-unknown")
    asked = await cast(rx, jules, COAST)
    assert rx.cancel_command(jules, asked["command_id"])["status"] == "canceled"
    assert rx.cancel_command(jules, asked["command_id"])["status"] == "canceled"  # repeating is harmless
    with pytest.raises(ApiError) as answered:
        rx.decide_request(rx.owner(), asked["request_id"], "queue")
    assert answered.value.code == "conflict"
