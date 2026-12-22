"""The ledger (one open per command) and what every adapter shares."""

from __future__ import annotations

import asyncio

import pytest
from couchloom_protocol.ports import Media, OpenRequest, OpenResult, PlaybackState

from couchloom_adapters.base import AdapterBase, Ledger, fail, problem, refuse


def test_problem_helpers():
    assert problem("no_match", "Nothing", "manual_search").alternatives == ("manual_search",)
    failed = fail("player_missing", "Not installed", "choose_player")
    assert not failed.ok and failed.status == "failed" and failed.problem.code == "player_missing"
    refused = refuse("unsupported", "No")
    assert not refused.ok and refused.problem.message == "No"


async def test_a_command_runs_once_and_later_calls_get_its_result():
    ledger = Ledger()
    runs = []

    async def run():
        runs.append(1)
        await asyncio.sleep(0)
        return OpenResult(True, "opening", item_key="Alpine Light")

    first, second = await asyncio.gather(ledger.once("cmd-1", run), ledger.once("cmd-1", run))
    assert first == second and first.item_key == "Alpine Light" and runs == [1]
    assert await ledger.once("cmd-1", run) == first and runs == [1]


async def test_the_oldest_commands_are_forgotten_beyond_the_size():
    ledger = Ledger(size=2)
    calls = []

    async def run(n):
        calls.append(n)
        return OpenResult(True, "ready", item_key=str(n))

    for n in (1, 2, 3):
        await ledger.once(f"cmd-{n}", lambda n=n: run(n))
    assert list(ledger._results) == ["cmd-2", "cmd-3"]
    await ledger.once("cmd-1", lambda: run(1))  # forgotten: runs again
    assert calls == [1, 2, 3, 1]


async def test_a_failing_open_is_an_uncertain_internal_problem_and_never_reruns():
    ledger = Ledger()
    calls = []

    async def broken():
        calls.append(1)
        raise RuntimeError("adapter bug")

    result = await ledger.once("cmd-x", broken)
    assert not result.ok and result.uncertain and result.problem.code == "internal"
    assert (await ledger.once("cmd-x", broken)) == result and calls == [1]


async def test_an_interrupted_open_is_uncertain_for_everyone_waiting():
    ledger = Ledger()
    started = asyncio.Event()

    async def slow():
        started.set()
        await asyncio.Event().wait()

    task = asyncio.ensure_future(ledger.once("cmd-slow", slow))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    later = await ledger.once("cmd-slow", slow)
    assert later.uncertain and later.problem.code == "timeout" and not later.ok


async def test_an_adapter_without_an_open_reports_an_internal_problem():
    adapter = AdapterBase()
    result = await adapter.open(
        OpenRequest("cmd-none", Media("stream", {"url": "https://cast.home.example/a"}))
    )
    assert result.uncertain and result.problem.code == "internal"


async def test_listeners_get_states_and_a_failing_listener_does_not_stop_the_others():
    adapter = AdapterBase()
    adapter.id = "direct"
    seen = []

    def broken(_pid, _state):
        raise ValueError("listener bug")

    adapter.subscribe(broken)
    unsubscribe = adapter.subscribe(lambda pid, state: seen.append((pid, state)))
    state = PlaybackState("playing", "direct:1")
    adapter.emit(state)
    assert seen == [("direct", state)]
    unsubscribe()
    unsubscribe()  # twice is harmless
    adapter.emit(None)
    assert seen == [("direct", state)]


async def test_close_cancels_the_adapters_own_tasks():
    adapter = AdapterBase()
    forever = adapter.spawn(asyncio.Event().wait())
    done = adapter.spawn(asyncio.sleep(0))
    await done
    assert done not in adapter._tasks  # finished tasks are forgotten
    await adapter.close()
    assert forever.cancelled() and not adapter._tasks
