"""What every player adapter shares: one open per command, listeners, problem helpers."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable

from couchloom_protocol.ports import ControlResult, OpenRequest, OpenResult, PlaybackState, Problem

log = logging.getLogger("couchloom_adapters")


def problem(code: str, message: str, *alternatives: str) -> Problem:
    return Problem(code, message, tuple(alternatives))


def fail(code: str, message: str, *alternatives: str) -> OpenResult:
    return OpenResult(False, "failed", problem=problem(code, message, *alternatives))


def refuse(code: str, message: str) -> ControlResult:
    return ControlResult(False, problem(code, message))


class Ledger:
    """``command_id`` → the first outcome. A second ``open`` with the same id never reaches the
    app: it waits for the first one or returns its result, including an uncertain one."""

    def __init__(self, size: int = 512):
        self.size = size
        self._results: OrderedDict[str, asyncio.Future[OpenResult]] = OrderedDict()

    async def once(self, command_id: str, run: Callable[[], Awaitable[OpenResult]]) -> OpenResult:
        future = self._results.get(command_id)
        if future is None:
            future = asyncio.get_running_loop().create_future()
            self._results[command_id] = future
            while len(self._results) > self.size:
                self._results.popitem(last=False)
            try:
                future.set_result(await run())
            except asyncio.CancelledError:
                future.set_result(
                    OpenResult(
                        False,
                        "failed",
                        uncertain=True,
                        problem=problem("timeout", "The request was interrupted"),
                    )
                )
                raise
            except Exception:
                log.exception("open failed")
                future.set_result(
                    OpenResult(
                        False,
                        "failed",
                        uncertain=True,
                        problem=problem("internal", "The player adapter failed"),
                    )
                )
        return await asyncio.shield(future)

    def known(self, command_id: str) -> bool:
        return command_id in self._results


class AdapterBase:
    id = ""
    name = ""

    def __init__(self) -> None:
        self.ledger = Ledger()
        self._listeners: list[Callable[[str, PlaybackState | None], None]] = []
        self._tasks: set[asyncio.Task] = set()

    def subscribe(self, listener: Callable[[str, PlaybackState | None], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def emit(self, state: PlaybackState | None) -> None:
        for listener in list(self._listeners):
            try:
                listener(self.id, state)
            except Exception:
                log.exception("state listener failed")

    def spawn(self, coroutine: Awaitable) -> asyncio.Task:
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def open(self, request: OpenRequest) -> OpenResult:
        return await self.ledger.once(request.command_id, lambda: self._open(request))

    async def _open(self, request: OpenRequest) -> OpenResult:  # pragma: no cover - abstract
        raise NotImplementedError

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
