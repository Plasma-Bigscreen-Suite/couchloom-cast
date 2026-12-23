"""The TV's sound output for casts (CONTRACT section 15).

A film may have the sound output to itself (Dolby passthrough), so before a cast makes sound the
receiver takes the output, waits until the film let go of it, and gives it back when the cast is
over. This is the one place that does so, for the two casts that can sound at the same time:

- ``cast``: what plays now, in the receiver's own player or through AirPlay. It is held until no cast
  plays any more, so the film does not start between two items of the queue;
- ``mirror``: a phone's mirrored screen with its sound, which leaves what plays now as it is.

Each has an interruption of its own at the bridge, which resumes a film only when none holds it. One
shared, counted hold would not do: a film started again during the first cast has to let go for the
second one too.

Whatever happens here, the cast plays. When the film was not seen to let go, the ``sound`` block of
the owner's snapshot and the log say that the cast may stay silent.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from couchloom_protocol.ports import SoundHold

if TYPE_CHECKING:
    from .core import Receiver

LOG = logging.getLogger(__name__)
CASTS = ("cast", "mirror")
LOOK_TIMEOUT = 5.0
TAKE_TIMEOUT = 10.0  # the bridge answers within 3 s; an older one is asked a second time
RELEASE_TIMEOUT = 12.0
WORST_FIRST = ("busy", "unknown", "free")
MESSAGES = {
    "busy": "{apps} did not let go of the TV’s sound in time. The cast may be silent until it does.",
    "unknown": "{apps} cannot say whether it let go of the TV’s sound. The cast may be silent until it does.",
}


class Sound:
    def __init__(self, receiver: Receiver):
        self.rx = receiver
        self._holds: dict[str, SoundHold] = {}
        self._locks = {cast: asyncio.Lock() for cast in CASTS}  # a release waits for the take before it

    @property
    def output(self) -> Any:
        return self.rx.registry.sound_output

    @property
    def resume(self) -> bool:
        return self.rx.settings["cast.after"] == "resume"

    async def playing(self) -> tuple[str, ...]:
        """The apps that play now, whoever started them. Empty without a bridge to ask."""
        if self.output is None:
            return ()
        try:
            return tuple(await asyncio.wait_for(self.output.playing(), LOOK_TIMEOUT))
        except Exception as error:
            LOG.warning("What plays on the TV is not known: %s", type(error).__name__)
            return ()

    async def take(self, cast: str) -> None:
        """Before ``cast`` makes sound. Taken again for the next item, as a person may have started
        the film meanwhile; the hold before it ends after the new one began, so nothing resumes."""
        output = self.output
        if output is None:
            return
        async with self._locks[cast]:
            hold = None
            try:
                hold = await asyncio.wait_for(output.take(resume=self.resume), TAKE_TIMEOUT)
            except Exception as error:
                LOG.warning("Taking the sound output failed: %s", type(error).__name__)
            before = self._holds.pop(cast, None)
            if hold is not None:
                self._holds[cast] = hold
                message = _message(hold)
                LOG.log(
                    logging.WARNING if message else logging.INFO,
                    "Sound output for a %s: %s",
                    cast,
                    message or hold.output,
                )
            self._emit()
            if before is not None:
                await self._end(before)

    def release(self, cast: str) -> None:
        """``cast`` is over and its own output closed."""
        if cast in self._holds or self._locks[cast].locked():
            self.rx._spawn(self._release(cast))

    async def _release(self, cast: str) -> None:
        async with self._locks[cast]:
            hold = self._holds.pop(cast, None)
            if hold is not None:
                self._emit()
                await self._end(hold)

    async def _end(self, hold: SoundHold) -> None:
        try:
            await asyncio.wait_for(self.output.release(hold, resume=self.resume), RELEASE_TIMEOUT)
        except Exception as error:
            LOG.warning("Giving the sound output back failed: %s", type(error).__name__)

    async def close(self) -> None:
        for cast in CASTS:
            await self._release(cast)

    def view(self) -> dict[str, Any] | None:
        """The owner snapshot's ``sound``: null while no cast holds the output."""
        if not self._holds:
            return None
        hold = min(self._holds.values(), key=lambda h: WORST_FIRST.index(h.output))
        return {"output": hold.output, "apps": list(hold.apps), "message": _message(hold)}

    def _emit(self) -> None:
        view = self.view()
        self.rx._emit("sound", lambda v: view, owner_only=True)


def _message(hold: SoundHold) -> str | None:
    template = MESSAGES.get(hold.output) if hold.apps else None
    return template and template.format(apps=" and ".join(hold.apps[:3]))
