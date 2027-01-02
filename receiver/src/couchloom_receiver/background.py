"""What plays in this TV's own players rests while the TV shows something else (CONTRACT section 16).

The direct player's film and the photo slideshow belong to Couchloom Cast's own windows. When the person
goes to the home screen or to another app, they would go on unseen. So they pause, and go on by themselves
once they are in front again. A cast in another app (Stremio TV, VacuumTube) is that app's affair, and a
mirror is told by the TV app (``Receiver.mirror_show``).

A window that lost the keyboard is not proof: a panel, the power menu or a decision of ours takes it as
well. So a cast only rests once something says that it cannot be seen:

- Bigscreen Bridge says that another app, or none, is in front, and no panel it knows is open;
- for photos, also: no window of the TV app is on the screen;
- a phone's mirrored screen is shown, over everything else. What rested for it (``under_mirror``) goes on
  when it ends, but not what the person had left before, or left with it by going to the home screen.

Without either, everything stays as it is. Only a cast that has been in front since it started can go to
the background: one that is still opening its window has not lost anything.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Receiver

LOG = logging.getLogger(__name__)
FILM, PHOTOS = "direct", "immich_viewer"
SETTLE = 1.0  # seconds: windows change places, and the bridge tells twice a second at most
AGAIN = 2.0  # between looks while the window has lost the keyboard and nothing says why
LOOK_TIMEOUT = 3.0
SOUND_WAIT = 1.0  # a cast that comes back waits no longer for a film to let go of the sound output


class Background:
    settle, again = SETTLE, AGAIN

    def __init__(self, receiver: Receiver):
        self.rx = receiver
        self._watches: dict[str, asyncio.Task[Any]] = {}
        self._turning = asyncio.Lock()
        self._front = False  # a window of the TV app has the keyboard
        self._shown = False  # its window is on the screen, or nobody says that it is not
        self._went: str | None = None  # the photos (their item) that were there when it went off the screen
        self._film_lost = False  # the film's window had it, and has not any more
        self._film_front = False  # it has it
        self._mirrored = False  # a mirror is shown over everything

    def start(self) -> None:
        film = self.rx.registry.players.get(FILM)
        if callable(getattr(film, "on_focus", None)):
            film.on_focus(self._film_focus)

    def _film_focus(self, focused: bool) -> None:
        self._film_lost, self._film_front = not focused, focused
        if focused:
            self._seen(FILM)
        else:
            self._lost(FILM)

    def tv_changed(self) -> None:
        """The TV app said something about its windows (``tv.window``), or left."""
        front = any(sub.front for sub in self.rx.subscribers)
        shown, self._shown = self._shown, any(s.tv_app and s.shown is not False for s in self.rx.subscribers)
        if shown and not self._shown and self.rx.now is not None:
            self._went = self.rx.now["item_id"]
        elif self._shown:
            self._went = None
        if front == self._front:
            if shown and not self._shown and not front:
                self._lost(PHOTOS)  # it lost the keyboard earlier, to a panel or a mirror
            return
        self._front = front
        if front:
            mirror, now = self.rx.mirror, self.rx.now
            if mirror is not None and mirror.get("background") and now is not None and now.get("background"):
                return  # the mirror comes back with the TV app, over what plays
            self._seen(FILM)
            self._seen(PHOTOS)
        else:
            self._lost(PHOTOS)
            if self._film_lost:
                self._lost(FILM)

    def mirror_changed(self, *, over: bool = False) -> None:
        """``over``: it ended, and what was in front before it is again."""
        mirror = self.rx.mirror
        shown = (
            mirror is not None
            and mirror["kind"] == "webrtc"  # AirPlay's is what plays now, in the film's place
            and mirror["state"] == "live"
            and not mirror.get("background")
        )
        if shown == self._mirrored:
            return
        self._mirrored = shown
        if shown:
            self.rx._spawn(self._turn(FILM, True, mirror=True))
            # What went off the screen just now was left; those whose window is still opening were not.
            left = self.rx.now is not None and self.rx.now["item_id"] == self._went
            self.rx._spawn(self._turn(PHOTOS, True, mirror=not left))
            return
        now = self.rx.now
        if not over and now is not None and now.pop("under_mirror", False):
            self.rx.emit_now_playing()
        if self._film_front:
            self._seen(FILM)
        elif over:
            self.rx._spawn(self._turn(FILM, False, mirror=True))
        # A film's window can be opened anew, also from here. The photos' belongs to the TV app: when it was
        # minimized the app opens it now, and says so.
        if self._front:
            self._seen(PHOTOS)
        elif over and self._shown:
            self.rx._spawn(self._turn(PHOTOS, False, mirror=True))

    def under_mirror(self) -> bool:
        """What plays now waits because a phone's screen is shown over it."""
        return self._mirrored and self.rx.now is not None and bool(self.rx.now.get("background"))

    def _seen(self, player_id: str) -> None:
        if (watch := self._watches.pop(player_id, None)) is not None:
            watch.cancel()
        self.rx._spawn(self._turn(player_id, False))

    def _lost(self, player_id: str) -> None:
        if player_id not in self._watches and self._playing(player_id):
            watch = self.rx._spawn(self._watch(player_id), loop=True)
            self._watches[player_id] = watch
            watch.add_done_callback(lambda task: self._ended(player_id, task))

    def _ended(self, player_id: str, watch: asyncio.Task[Any]) -> None:
        if self._watches.get(player_id) is watch:
            del self._watches[player_id]

    def _playing(self, player_id: str) -> bool:
        return self.rx.now is not None and self.rx.now["player"]["id"] == player_id

    async def _watch(self, player_id: str) -> None:
        await asyncio.sleep(self.settle)
        while self._playing(player_id):
            behind = await self._behind(player_id)
            if behind:
                # shielded: whoever comes back now waits for its turn instead of tearing this in two
                await asyncio.shield(self.rx._spawn(self._turn(player_id, True)))
            if behind is not False:
                return
            await asyncio.sleep(self.again)

    async def _behind(self, player_id: str) -> bool | None:
        """Whether the TV shows something else; None when nobody can say."""
        if self._mirrored:
            return True
        apps = [sub for sub in self.rx.subscribers if sub.tv_app]
        if player_id == PHOTOS and all(sub.shown is False for sub in apps):
            return True  # also while one of our questions is on the screen
        # An answered question stays on the screen until the TV app has come to taking it away. The bridge
        # does not know its window, and would call that the home screen.
        if self.rx.surfaces or any(sub.front or sub.asking for sub in apps):
            return False
        look = getattr(self.rx.registry.surface_coordinator, "in_front", None)
        if look is None:
            return None
        try:
            front = await asyncio.wait_for(look(), LOOK_TIMEOUT)
        except Exception as error:
            LOG.warning("What the TV shows is not known: %s", type(error).__name__)
            return None
        return None if front is None else front in ("app", "home")

    async def _turn(self, player_id: str, behind: bool, *, mirror: bool = False) -> None:
        """``mirror``: because one is shown over it; back again, only if it was that."""
        player: Any = self.rx.registry.players.get(player_id)
        async with self._turning:
            now = self.rx.now
            if (
                not callable(getattr(player, "background", None))
                or now is None
                or not self._playing(player_id)
            ):
                return
            if now.get("background", False) == behind or (self._mirrored and not behind):
                return
            if not behind and mirror and not now.get("under_mirror"):
                return
            if behind and mirror:
                now["under_mirror"] = True
            elif not behind:
                now.pop("under_mirror", None)
            if not behind and getattr(player, "makes_sound", False):
                await self.take_sound("cast")
            LOG.info("%s: %s", player.name, "in the background" if behind else "in front again")
            await self.rx._quiet(player.background(behind))

    async def take_sound(self, cast: str) -> None:
        """A film the person started meanwhile lets go of the output, but nobody waits long for that."""
        await asyncio.wait({self.rx._spawn(self.rx.sound.take(cast))}, timeout=SOUND_WAIT)
