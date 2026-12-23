"""Music: Music Assistant plays, Couchside shows it.

- The speaker is the room's Music Assistant player: by default this TV's own Sendspin player
  (the id Couchside's Sendspin daemon registers, also reported by the bridge as
  ``sendspin.player_id``), or a room mapping from the Music Assistant connection settings.
- Exactly one ``player_queues/play_media`` per cast (``option: "play"``) with the resolved
  Music Assistant URI. Music Assistant owns the music queue from then on; the Cast queue never
  sends a second command for the same item, and its "ended" comes from MA's real state.
- ``playing`` is reported only after MA's queue for that player shows the requested item (for
  a track: the same URI; for an album/playlist: a new current item whose album/playlist URI is
  the requested one, or failing that, a changed current item after our command) and the player
  state is ``playing``.
- Couchside is then asked (through the bridge, UI only) to show Now Playing: ``show``, called by
  the receiver, which tells the phone when it did not work and may be asked to try it again.
- While a video app is in front, the bridge keeps this TV's own speaker off. Then Now Playing is
  shown *first* and the music starts once the speaker is back.
- ``music_search`` opens a search in Couchside and plays nothing. It needs Couchside's own Music
  Assistant connection, not the receiver's.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from couchloom_media.music_assistant import MAError, MusicAssistantConnection
from couchloom_protocol.ports import (
    Availability,
    ControlResult,
    OpenRequest,
    OpenResult,
    PlaybackState,
    PlayerInfo,
    Volume,
)

from ..base import AdapterBase, fail, problem, refuse
from ..bridge import AppWatch, BridgeError, BridgeLink, request_id
from .bridged import _bridge_failure

MUSIC_TYPES = ("music_track", "music_album", "music_playlist")
SEARCH = "music_search"
NOT_CONNECTED = "Music Assistant is not connected on this TV"
NO_SPEAKER = "No Music Assistant speaker is set for this TV"
PLAYER_CMDS = {
    "play": "players/cmd/play",
    "pause": "players/cmd/pause",
    "stop": "players/cmd/stop",
    "next": "players/cmd/next",
    "previous": "players/cmd/previous",
}


def _state_of(player: dict[str, Any]) -> str:
    value = player.get("playback_state") or player.get("state")
    return str(getattr(value, "value", value) or "idle")


def _current_uri(queue: dict[str, Any] | None) -> tuple[str | None, str | None]:
    item = (queue or {}).get("current_item") or {}
    media = item.get("media_item") or {}
    album = media.get("album") or {}
    return media.get("uri"), album.get("uri") if isinstance(album, dict) else None


class CouchsideAdapter(AdapterBase):
    id = "couchside"
    name = "Couchside"

    def __init__(
        self,
        music: MusicAssistantConnection,
        bridge: BridgeLink | None,
        *,
        confirm_timeout: float = 15.0,
        speaker_timeout: float = 25.0,
        poll: float = 0.5,
        clock=time.monotonic,
    ):
        super().__init__()
        self.music = music
        self.bridge = bridge
        self.watch = AppWatch(bridge, "couchside", self.name) if bridge is not None else None
        self.confirm_timeout = confirm_timeout
        self.speaker_timeout = speaker_timeout
        self.poll = poll
        self.query: str | None = None  # the search on screen, while that is what was cast last
        self.searched = False  # Couchside was seen to show it
        self.clock = clock
        self.player_id: str | None = None
        self.expected: dict[str, Any] | None = None
        self.players: dict[str, dict] = {}
        self.queues: dict[str, dict] = {}
        self._changed = asyncio.Event()
        self._subscribed = None

    async def close(self) -> None:
        await super().close()
        if self.bridge is not None:
            await self.bridge.close()  # shared; closing it again does nothing

    # -- music assistant plumbing --------------------------------------------------------------
    async def _client(self):
        client = await self.music.get_client()
        if self._subscribed is not client:
            client.listeners.append(self._event)
            self._subscribed = client
        return client

    def _event(self, event: dict[str, Any]) -> None:
        name, data = event.get("event"), event.get("data")
        if name in ("player_updated", "player_added") and isinstance(data, dict) and data.get("player_id"):
            self.players[data["player_id"]] = data
        elif name in ("queue_updated", "queue_added") and isinstance(data, dict) and data.get("queue_id"):
            self.queues[data["queue_id"]] = data
        else:
            return
        self._changed.set()
        if self.player_id in (data.get("player_id"), data.get("queue_id")):
            self.emit(self._state_now())

    def target(self, room: str | None) -> str | None:
        rooms = self.music.players()
        if room and room in rooms:
            return rooms[room]
        if room is None or room == "":
            if rooms.get(""):
                return rooms[""]
            sendspin = ((self.bridge.snapshot or {}).get("sendspin") or {}) if self.bridge else {}
            return sendspin.get("player_id") or None
        return None

    async def _refresh(self, client, player_id: str) -> None:
        player = await client.command("players/get", player_id=player_id)
        if isinstance(player, dict):
            self.players[player_id] = player
        queue = await client.command("player_queues/get", queue_id=player_id)
        if isinstance(queue, dict):
            self.queues[player_id] = queue

    # -- port -----------------------------------------------------------------------------------
    async def _screen(self, *kinds: str) -> Availability:
        """Couchside itself, on the TV."""
        if self.watch is None:
            return Availability("missing", "Couchside is not installed on this TV", "player_missing")
        return await self.watch.check(kinds)

    async def _music(self) -> Availability:
        """Whether Music Assistant can play here. It plays with or without Couchside's screen."""
        if self.music.settings() is None:
            return Availability("uncontrollable", NOT_CONNECTED, "provider_unavailable")
        try:
            await self._client()
        except MAError as exc:
            state = "uncontrollable" if exc.code == "sign_in_required" else "unreachable"
            return Availability(state, str(exc), "provider_unavailable")
        screen = await self._screen("couchside_now_playing")
        if not self.target(None):
            return Availability("uncontrollable", NO_SPEAKER, "player_missing")
        if screen.state == "missing":
            note = "Music plays through Music Assistant; Couchside is not installed to show it"
            return Availability("ready", note)
        if not screen.usable:
            return Availability("ready", "Music plays through Music Assistant; Couchside cannot be shown now")
        return screen

    async def info(self) -> PlayerInfo:
        music, search = await self._music(), await self._screen("couchside_search")
        best = music if music.usable or not search.usable else search
        return PlayerInfo(
            self.id,
            self.name,
            self.music.settings() is not None or search.usable,
            best.usable,
            (*MUSIC_TYPES, SEARCH),
            note=music.note,
            availability=best,
            per_type={**dict.fromkeys(MUSIC_TYPES, music), SEARCH: search},
        )

    async def _open(self, request: OpenRequest) -> OpenResult:
        media = request.media
        if media.type == SEARCH:
            return await self._search(request)
        uri = (media.ref or {}).get("uri")
        if media.type not in MUSIC_TYPES or not isinstance(uri, str) or "://" not in uri:
            return fail(
                "unsupported", "Couchside plays Music Assistant tracks, albums and playlists", "choose_player"
            )
        player_id = self.target(request.room)
        if not player_id:
            room = f" for {request.room}" if request.room else ""
            return fail("player_missing", f"No Music Assistant speaker is set{room}", "choose_player")
        try:
            client = await self._client()
            await self._refresh(client, player_id)
            if self.bridge is not None:
                await self.bridge.fresh_app("couchside")  # its snapshot names this TV's own speaker
            shown = False
            if self.players.get(player_id, {}).get("available") is False:
                shown = await self._bring_back(client, player_id)
        except MAError as exc:
            return fail("provider_unavailable", str(exc))
        player = self.players.get(player_id) or {}
        if not player or player.get("available") is False:
            name = player.get("name") or "This room's speaker"
            return fail("player_unreachable", f"{name} is offline in Music Assistant", "choose_player")
        before = _current_uri(self.queues.get(player_id))
        self.player_id = player_id
        self.query = None
        self.expected = {
            "uri": uri,
            "type": media.type,
            "before": before,
            "confirmed": False,
            "command_id": request.command_id,
        }
        try:
            await client.command("player_queues/play_media", queue_id=player_id, media=[uri], option="play")
        except MAError as exc:
            if exc.sent:
                return OpenResult(
                    False,
                    "failed",
                    uncertain=True,
                    problem=problem("timeout", "Music Assistant did not confirm; checking the speaker"),
                )
            return fail("provider_unavailable", str(exc))
        status = await self._confirm(client, player_id)
        screen = await self._screen("couchside_now_playing")
        return OpenResult(
            True,
            status,
            item_key=uri,
            shown="now_playing" if shown else None,
            # with Couchside not installed there is no screen to open, and the preview said so
            show_next=not shown and screen.state != "missing",
        )

    def _matches(self, player_id: str) -> bool:
        expected = self.expected or {}
        current, album = _current_uri(self.queues.get(player_id))
        if expected.get("type") == "music_track":
            return current == expected.get("uri")
        if album == expected.get("uri"):
            return True
        return current is not None and (current, album) != tuple(expected.get("before") or (None, None))

    async def _confirm(self, client, player_id: str) -> str:
        deadline = self.clock() + self.confirm_timeout
        while self.clock() < deadline:
            if self._matches(player_id) and _state_of(self.players.get(player_id) or {}) == "playing":
                self.expected["confirmed"] = True
                return "playing"
            self._changed.clear()
            try:
                async with asyncio.timeout(min(1.0, max(0.05, deadline - self.clock()))):
                    await self._changed.wait()
            except TimeoutError:
                try:
                    await self._refresh(client, player_id)
                except MAError:
                    break
        return "opening"

    async def show(self) -> ControlResult:
        """Now Playing in front. A new request id each time: the bridge answers a repeated one from
        its cache. This never touches playback."""
        if self.bridge is None:
            return refuse("player_missing", "Couchside is not installed on this TV")
        try:
            await self.bridge.open_app(
                "couchside", "now_playing", "", rid=request_id(uuid.uuid4().hex, "show")
            )
        except BridgeError as exc:
            return refuse("timeout" if exc.sent else "player_unreachable", "Couchside could not be opened")
        return ControlResult(True)

    async def _bring_back(self, client, player_id: str) -> bool:
        """The bridge keeps this TV's own speaker off while a video app is in front, so it is
        offline in Music Assistant. Showing Couchside frees it; wait until it is back. Nothing has
        been played yet, so nothing can play twice."""
        snapshot = (self.bridge.snapshot or {}) if self.bridge else {}
        if (snapshot.get("sendspin") or {}).get("player_id") != player_id or not (await self.show()).ok:
            return False
        deadline = self.clock() + self.speaker_timeout
        while (self.players.get(player_id) or {}).get("available") is False:
            if self.clock() >= deadline:
                return False
            await asyncio.sleep(self.poll)
            await self._refresh(client, player_id)
        return True

    async def _search(self, request: OpenRequest) -> OpenResult:
        """Couchside's own search for these words. Nothing plays."""
        query = str((request.media.ref or {}).get("query") or "")[:512]
        if not query.strip():
            return fail("invalid_url", "There is nothing to search for")
        screen = await self._screen("couchside_search")
        if not screen.usable or self.bridge is None:
            return fail(screen.code, screen.note or "Couchside cannot be opened", "choose_player")
        self.query, self.searched = query, False
        try:
            result = await self.bridge.open_app(
                "couchside", "search", query, rid=request_id(request.command_id, "open")
            )
        except BridgeError as exc:
            if exc.code == "search_failed" or exc.code == "not_ready":
                message = "Couchside could not search; check that it is connected to Music Assistant"
                return fail("provider_unavailable", message, "retry")
            return _bridge_failure(exc, self.name)
        view = result.get("view") if isinstance(result, dict) else None
        if not isinstance(view, dict) or view.get("type") != "search":
            unconfirmed = problem("timeout", "Couchside did not confirm the search")
            return OpenResult(False, "failed", item_key=query, uncertain=True, problem=unconfirmed)
        self.searched = True
        return OpenResult(True, "ready", item_key=query, shown="search")

    def _search_state(self) -> PlaybackState | None:
        if not self.searched:
            view = ((self.bridge.app("couchside") if self.bridge else None) or {}).get("view") or {}
            if view.get("type") != "search" or view.get("id") != self.query:
                return None
            self.searched = True
        return PlaybackState("ready", self.query)

    def _state_now(self) -> PlaybackState | None:
        if self.query is not None:
            return self._search_state()
        if self.player_id is None or self.expected is None:
            return None
        player = self.players.get(self.player_id) or {}
        queue = self.queues.get(self.player_id) or {}
        mine = self.expected.get("confirmed") or self._matches(self.player_id)
        state = _state_of(player)
        if not mine:
            return PlaybackState("opening", self.expected["uri"])
        status = {"playing": "playing", "paused": "paused"}.get(
            state, "ended" if state == "idle" else "opening"
        )
        item = queue.get("current_item") or {}
        media = item.get("media_item") or {}
        artists = ", ".join(a.get("name", "") for a in media.get("artists") or [] if isinstance(a, dict))
        album = (media.get("album") or {}).get("name") if isinstance(media.get("album"), dict) else None
        elapsed = queue.get("elapsed_time")
        level = player.get("volume_level")
        caps = ["play", "pause", "stop", "next", "previous"]
        if item.get("duration") or media.get("duration"):
            caps.append("seek")
        return PlaybackState(
            status=status,
            item_key=self.expected["uri"],
            position=float(elapsed) if isinstance(elapsed, (int, float)) else None,
            position_at=datetime.now(UTC) if isinstance(elapsed, (int, float)) else None,
            duration=float(item.get("duration") or media.get("duration") or 0) or None,
            rate=1.0 if status == "playing" else 0.0,
            capabilities=tuple(caps),
            volume=Volume(
                "absolute",
                float(level) / 100 if isinstance(level, (int, float)) else None,
                player.get("volume_muted"),
                player.get("name"),
            ),
            title=media.get("name") or item.get("name"),
            subtitle=" · ".join(x for x in (artists, album) if x) or None,
        )

    async def state(self) -> PlaybackState | None:
        if self.query is None and self.player_id is not None:
            try:
                await self._refresh(await self._client(), self.player_id)
            except MAError:
                return None
        return self._state_now()

    async def control(
        self, action: str, value: float | bool | str | None, item_key: str | None
    ) -> ControlResult:
        if self.player_id is None:
            return refuse("not_ready", "Nothing is playing in this room")
        if item_key is not None and self.expected and item_key != self.expected.get("uri"):
            return refuse("wrong_item", "Something else is playing now")
        try:
            client = await self._client()
            if action in PLAYER_CMDS:
                await client.command(PLAYER_CMDS[action], player_id=self.player_id)
            elif action == "seek":
                await client.command(
                    "players/cmd/seek", player_id=self.player_id, position=int(float(value or 0))
                )
            elif action == "volume_set":
                level = round(min(1.0, max(0.0, float(value or 0))) * 100)
                await client.command("players/cmd/volume_set", player_id=self.player_id, volume_level=level)
            elif action in ("volume_up", "volume_down"):
                await client.command(f"players/cmd/{action}", player_id=self.player_id)
            elif action in ("mute", "unmute"):
                await client.command(
                    "players/cmd/volume_mute", player_id=self.player_id, muted=action == "mute"
                )
            else:
                return refuse("unsupported", f"Music Assistant does not offer {action} here")
        except MAError as exc:
            return refuse("provider_unavailable", str(exc))
        return ControlResult(True)

    async def focus(self) -> ControlResult:
        if self.bridge is None:
            return refuse("player_missing", "Couchside is not available")
        try:
            await self.bridge.control("focus", app="couchside")
        except BridgeError as exc:
            return refuse("player_unreachable", str(exc))
        return ControlResult(True)
