"""A fake Music Assistant server on MA's real WebSocket API (music-assistant-client 1.8 wire).

Server info first, ``auth`` from schema 28, ``{"message_id","command","args"}`` →
``{"message_id","result"}`` / ``{"message_id","error_code","details"}``, events
``{"event","object_id","data"}``. Players: this TV's Sendspin player and a kitchen speaker.
Providers can be removed or marked unavailable to test "provider down". Every command is
recorded in ``commands``; ``plays`` lists the ``player_queues/play_media`` calls only.
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any

from aiohttp import web

from . import fixtures as fx


class FakeMusicAssistant:
    def __init__(self, *, schema: int = 28, token: str = fx.MA_TOKEN, start_delay: float = 0.05):
        self.schema = schema
        self.tasks: set[asyncio.Future] = set()  # keeps scheduled playback changes alive
        self.token = token
        self.start_delay = start_delay
        self.providers = [
            {
                "type": "music",
                "domain": "apple_music",
                "name": "Apple Music",
                "instance_id": "apple_music--1",
                "supported_features": [],
                "available": True,
            },
            {
                "type": "music",
                "domain": "ytmusic",
                "name": "YouTube Music",
                "instance_id": "ytmusic--1",
                "supported_features": [],
                "available": True,
            },
            {
                "type": "music",
                "domain": "spotify",
                "name": "Spotify",
                "instance_id": "spotify--1",
                "supported_features": [],
                "available": True,
            },
        ]
        self.items = {i["uri"]: i for i in (fx.VIOLET, fx.VIOLET_YTMUSIC, fx.VIOLET_SPOTIFY)}
        self.players = {
            fx.ROOM_PLAYER: {
                "player_id": fx.ROOM_PLAYER,
                "name": "Living Room speaker",
                "available": True,
                "playback_state": "idle",
                "volume_level": 42,
                "volume_muted": False,
            },
            fx.KITCHEN_PLAYER: {
                "player_id": fx.KITCHEN_PLAYER,
                "name": "Kitchen",
                "available": True,
                "playback_state": "idle",
                "volume_level": 30,
                "volume_muted": False,
            },
        }
        self.queues = {
            pid: {"queue_id": pid, "state": "idle", "current_item": None, "elapsed_time": 0}
            for pid in self.players
        }
        self.commands: list[tuple[str, dict]] = []
        self.plays: list[dict] = []
        self.clients: set[web.WebSocketResponse] = set()
        self.runner: web.AppRunner | None = None
        self.port = 0
        self.drop_play = False  # close the socket after receiving play_media (an uncertain outcome)

    def provider(self, domain: str, *, available: bool | None = None, remove: bool = False) -> None:
        if remove:
            self.providers = [p for p in self.providers if p["domain"] != domain]
        for p in self.providers:
            if p["domain"] == domain and available is not None:
                p["available"] = available

    async def _emit(self, event: str, object_id: str, data: Any) -> None:
        for ws in list(self.clients):
            if not ws.closed:
                await ws.send_json({"event": event, "object_id": object_id, "data": data})

    async def _start_playing(self, player_id: str, uri: str) -> None:
        await asyncio.sleep(self.start_delay)
        item = self.items[uri]
        self.queues[player_id].update(
            state="playing",
            elapsed_time=0,
            current_item={
                "queue_item_id": "q1",
                "name": item["name"],
                "duration": item.get("duration"),
                "media_item": item,
            },
        )
        self.players[player_id]["playback_state"] = "playing"
        await self._emit("queue_updated", player_id, self.queues[player_id])
        await self._emit("player_updated", player_id, self.players[player_id])

    async def command(self, ws: web.WebSocketResponse, name: str, args: dict) -> Any:
        self.commands.append((name, copy.deepcopy(args)))
        available = {p["domain"] for p in self.providers if p["available"]}
        if name == "providers":
            return self.providers
        if name == "players/all":
            return list(self.players.values())
        if name == "players/get":
            return self.players.get(args["player_id"])
        if name == "player_queues/get":
            return self.queues.get(args["queue_id"])
        if name == "music/item_by_uri":
            item = self.items.get(args["uri"])
            if item is None or item["provider"] not in available:
                raise LookupError("Item not found")
            return item
        if name == "music/search":
            query = args["search_query"].lower()
            tracks = [
                i for i in self.items.values() if i["name"].lower() in query and i["provider"] in available
            ]
            return {"tracks": tracks, "albums": [], "artists": [], "playlists": []}
        if name == "player_queues/play_media":
            self.plays.append(copy.deepcopy(args))
            if self.drop_play:
                await ws.close()
                return None
            uri = args["media"][0] if isinstance(args["media"], list) else args["media"]
            if uri not in self.items:
                raise LookupError("Item not found")
            self.tasks.add(asyncio.ensure_future(self._start_playing(args["queue_id"], uri)))
            return None
        if name.startswith("players/cmd/"):
            player = self.players[args["player_id"]]
            verb = name.rsplit("/", 1)[1]
            if verb in ("play", "pause"):
                player["playback_state"] = "playing" if verb == "play" else "paused"
            elif verb == "volume_set":
                player["volume_level"] = args["volume_level"]
            await self._emit("player_updated", player["player_id"], player)
            return None
        raise KeyError(name)

    async def _ws(self, request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json(
            {
                "server_id": "fixture-ma",
                "server_version": "2.7.0",
                "schema_version": self.schema,
                "min_supported_schema_version": 24,
                "base_url": "http://ma.local:8095",
            }
        )
        authed = self.schema < 28
        try:
            async for msg in ws:
                if msg.type != web.WSMsgType.TEXT:
                    break
                data = msg.json()
                mid, name, args = data.get("message_id"), data.get("command"), data.get("args") or {}
                if name == "auth":
                    authed = args.get("token") == self.token
                    if authed:
                        self.clients.add(ws)
                        await ws.send_json({"message_id": mid, "result": {"authenticated": True}})
                    else:
                        await ws.send_json({"message_id": mid, "error_code": 20, "details": "Invalid token"})
                    continue
                if not authed:
                    await ws.send_json(
                        {"message_id": mid, "error_code": 20, "details": "Authentication required"}
                    )
                    continue
                self.clients.add(ws)
                try:
                    result = await self.command(ws, name, args)
                    if not ws.closed:
                        await ws.send_json({"message_id": mid, "result": result})
                except (LookupError, KeyError) as exc:
                    await ws.send_json({"message_id": mid, "error_code": 999, "details": str(exc)})
        finally:
            self.clients.discard(ws)
        return ws

    async def start(self) -> FakeMusicAssistant:
        app = web.Application()
        app.router.add_get("/ws", self._ws)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        return self

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def stop(self) -> None:
        for ws in list(self.clients):
            await ws.close()
        if self.runner:
            await self.runner.cleanup()
