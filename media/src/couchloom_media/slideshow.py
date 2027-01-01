"""Photo and slideshow session: the exact items, in their original order, and where we are.

Rules (brief: Immich row, T09–T11, P13–P14):

- The items are exactly the ones resolved, in the order given; nothing is added from elsewhere.
- ``index`` always names the photo on screen. Moving, live updates and option changes never
  move it except by an explicit next/previous/goto or the slideshow clock.
- ``live`` (follow the album) is allowed only for a whole album, and only by an explicit
  request: a partial selection, or single assets, cannot go live.
- A live update appends new asset ids at the end, in the server's order, skipping ids already
  present; items removed from the album are dropped (the TV must stop showing what is no longer
  shared), except the one on screen, which stays until the viewer moves on.
- A video item lasts its own duration (when known) instead of the photo duration.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any

from couchloom_protocol.ports import PhotoItem

TRANSITIONS = ("crossfade", "slide", "none")
FITS = ("fit", "fill")


class SessionError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class Options:
    duration: int = 8  # whole seconds, and an int: phones cannot read 8.0 (CONTRACT section 7)
    transition: str = "crossfade"
    loop: bool = True
    fit: str = "fit"
    live: bool = False

    def validated(self) -> Options:
        if not isinstance(self.duration, (int, float)) or not 2 <= self.duration <= 600:
            raise SessionError("unsupported", "Photo duration must be between 2 seconds and 10 minutes")
        if self.duration != int(self.duration):
            raise SessionError("unsupported", "Photo duration must be a whole number of seconds")
        if self.transition not in TRANSITIONS:
            raise SessionError("unsupported", "Unknown transition")
        if self.fit not in FITS:
            raise SessionError("unsupported", "Unknown fit")
        if not isinstance(self.loop, bool) or not isinstance(self.live, bool):
            raise SessionError("unsupported", "Loop and live are on or off")
        return replace(self, duration=int(self.duration))


class PhotoSession:
    def __init__(
        self,
        items: Sequence[PhotoItem],
        *,
        start_index: int = 0,
        album: tuple[str, str] | None = None,  # (album id, title) when the whole album was chosen
        whole_album: bool = False,
        options: Options | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        if not items:
            raise SessionError("no_match", "There is nothing to show")
        seen: set[str] = set()
        unique = [i for i in items if not (i.asset_id in seen or seen.add(i.asset_id))]
        if not 0 <= start_index < len(unique):
            raise SessionError("unsupported", "The starting photo is not in this selection")
        self.items: list[PhotoItem] = unique
        self.index = start_index
        self.album = album
        self.whole_album = bool(whole_album and album)
        self.clock = clock
        self.options = (options or Options()).validated()
        if self.options.live and not self.whole_album:
            raise SessionError("unsupported", "Only a whole album can follow new photos")
        self.playing = len(self.items) > 1
        self._shown_at = clock()
        self.revision = 0
        self.listeners: list[Callable[[PhotoSession], None]] = []

    # -- state ---------------------------------------------------------------------------------
    @property
    def current(self) -> PhotoItem:
        return self.items[self.index]

    def _changed(self, reset_clock: bool = True) -> None:
        if reset_clock:
            self._shown_at = self.clock()
        self.revision += 1
        for listener in list(self.listeners):
            listener(self)

    def snapshot(self) -> dict[str, Any]:
        """The ``photos`` block of the contract, minus receiver-made thumbnail URLs."""
        album = None
        if self.album:
            album = {"id": self.album[0], "title": self.album[1], "count": len(self.items)}
        return {
            "album": album,
            "items": [
                {"asset_id": i.asset_id, "kind": i.kind, "duration": i.duration, "location": i.location}
                for i in self.items
            ],
            "index": self.index,
            "playing": self.playing,
            "options": asdict(self.options),
        }

    # -- navigation ----------------------------------------------------------------------------
    def goto(self, index: int) -> None:
        if type(index) is not int or not 0 <= index < len(self.items):
            raise SessionError("unsupported", "There is no photo at that position")
        self.index = index
        self._changed()

    def next(self) -> bool:
        if self.index + 1 < len(self.items):
            self.index += 1
        elif self.options.loop and len(self.items) > 1:
            self.index = 0
        else:
            self.playing = False
            self._changed(reset_clock=False)
            return False
        self._changed()
        return True

    def previous(self) -> bool:
        if self.index > 0:
            self.index -= 1
        elif self.options.loop and len(self.items) > 1:
            self.index = len(self.items) - 1
        else:
            return False
        self._changed()
        return True

    def play(self) -> None:
        self.playing = True
        self._changed()

    def pause(self) -> None:
        self.playing = False
        self._changed(reset_clock=False)

    def dwell(self) -> float:
        item = self.current
        if item.kind == "video" and item.duration:
            return float(item.duration)
        return self.options.duration

    def tick(self) -> bool:
        """Advance when the current item's time is up. Returns True when it moved."""
        if self.playing and self.clock() - self._shown_at >= self.dwell():
            return self.next()
        return False

    def video_ended(self, asset_id: str) -> bool:
        """The viewer reports a video finished; ignored unless it is the current item."""
        if self.playing and self.current.asset_id == asset_id and self.current.kind == "video":
            return self.next()
        return False

    # -- options and live updates ---------------------------------------------------------------
    def set_options(self, **changes: Any) -> Options:
        unknown = set(changes) - {"duration", "transition", "loop", "fit", "live"}
        if unknown:
            raise SessionError("unsupported", "Unknown slideshow option")
        options = replace(self.options, **changes).validated()
        if options.live and not self.whole_album:
            raise SessionError("unsupported", "Only a whole album can follow new photos")
        self.options = options
        self._changed(reset_clock=False)
        return options

    def apply_album(self, album_items: Sequence[PhotoItem]) -> int:
        """A fresh read of the album while live. Returns how many items were added."""
        if not self.options.live:
            return 0
        current = self.current.asset_id
        present = {i.asset_id for i in album_items}
        kept = [i for i in self.items if i.asset_id in present or i.asset_id == current]
        known = {i.asset_id for i in kept}
        added = []
        for item in album_items:
            if item.asset_id not in known:
                known.add(item.asset_id)
                added.append(item)
        changed = len(kept) != len(self.items) or added
        self.items = kept + added
        self.index = next(n for n, i in enumerate(self.items) if i.asset_id == current)
        if changed:
            self._changed(reset_clock=False)
        return len(added)
