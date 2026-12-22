"""Immich links and picker selections → exact, authorized photo media.

Only links on the *configured* Immich server are claimed (``/photos/<asset>``,
``/albums/<album>``, ``/albums/<album>/photos/<asset>``, ``/share/<key>``). Every asset is
re-read with the TV's own key, so a link can never show something the key cannot read.
``resolve_selection`` serves the receiver's ``{"kind": "immich"}`` input (P13): one asset alone
stays one asset; a partial album selection keeps its album order but can never follow the
album; ``live`` is accepted only for the whole album.
"""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urlsplit

from couchloom_media.immich import ASSET_ID, ImmichError, ImmichPhotoSource
from couchloom_protocol.ports import Candidate, Media, Problem, Resolution

PLAYER = ("immich_viewer",)


class ImmichResolver:
    id = "immich"
    priority = 200

    def __init__(self, source: ImmichPhotoSource):
        self.source = source

    def _origin(self) -> str | None:
        return self.source.http.origin if self.source.http else None

    def claims(self, url: str) -> bool:
        origin = self._origin()
        if origin is None:
            return False
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        return f"{parts.scheme}://{parts.netloc}".lower() == origin.lower()

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        parts = urlsplit(url)
        prefix = self.source.http.prefix if self.source.http else ""
        path = parts.path[len(prefix) :] if prefix and parts.path.startswith(prefix) else parts.path
        seg = [s for s in path.split("/") if s]
        try:
            if len(seg) == 2 and seg[0] == "photos" and ASSET_ID.fullmatch(seg[1]):
                return await self.resolve_selection(asset_ids=[seg[1]])
            if len(seg) >= 2 and seg[0] == "albums" and ASSET_ID.fullmatch(seg[1]):
                start_asset = seg[3] if len(seg) == 4 and seg[2] == "photos" else None
                return await self.resolve_selection(album_id=seg[1], start_asset=start_asset)
            if len(seg) == 2 and seg[0] == "share":
                album_id, assets = await self.source.shared_link(seg[1])
                if album_id and ASSET_ID.fullmatch(album_id):
                    whole = await self.resolve_selection(album_id=album_id)
                    if whole.problem is None:
                        return whole
                return await self.resolve_selection(asset_ids=assets)
        except ImmichError as exc:
            return Resolution(problem=Problem(exc.code, str(exc)))
        return Resolution(problem=Problem("invalid_url", "This Immich link does not name a photo or album"))

    async def resolve_selection(
        self,
        *,
        album_id: str | None = None,
        asset_ids: Sequence[str] | None = None,
        start_index: int = 0,
        start_asset: str | None = None,
        live: bool = False,
    ) -> Resolution:
        try:
            if album_id is None:
                ids = list(dict.fromkeys(asset_ids or []))
                if not ids:
                    return Resolution(problem=Problem("no_match", "No photos were chosen"))
                items = await self.source.items(ids)
                if len(items) != len(ids):
                    return Resolution(
                        problem=Problem("no_match", "Some chosen photos are not available to this TV")
                    )
                if live:
                    return Resolution(
                        problem=Problem("unsupported", "Only a whole album can follow new photos")
                    )
                if not 0 <= start_index < len(items):
                    return Resolution(
                        problem=Problem("unsupported", "The starting photo is not in the selection")
                    )
                first = items[start_index]
                title = "1 photo" if len(items) == 1 else f"{len(items)} items"
                media = Media(
                    "immich_assets",
                    {"asset_ids": [i.asset_id for i in items], "start_index": start_index},
                    title=title,
                    source="Immich",
                    duration=first.duration if len(items) == 1 else None,
                )
                return Resolution(candidates=(Candidate(media, player_ids=PLAYER),))
            album, items = await self.source.album(album_id)
            order = [i.asset_id for i in items]
            partial = asset_ids is not None
            if partial:
                wanted = set(asset_ids or [])
                if not wanted or not wanted <= set(order):
                    return Resolution(problem=Problem("no_match", "Some chosen photos are not in this album"))
                order = [a for a in order if a in wanted]
                if live:
                    return Resolution(
                        problem=Problem("unsupported", "Only a whole album can follow new photos")
                    )
            if start_asset is not None:
                if start_asset not in order:
                    return Resolution(problem=Problem("no_match", "That photo is not in this album"))
                start_index = order.index(start_asset)
            if not order or not 0 <= start_index < len(order):
                return Resolution(problem=Problem("no_match", "There is nothing to show at that position"))
            ref: dict = {"album_id": album.id, "start_index": start_index, "live": bool(live)}
            if partial:
                ref["asset_ids"] = order
            media = Media(
                "immich_album", ref, title=album.title, subtitle=f"{len(order)} items", source="Immich"
            )
            notes = ("Partial selection: new photos in the album are not added",) if partial else ()
            return Resolution(candidates=(Candidate(media, player_ids=PLAYER, notes=notes),))
        except ImmichError as exc:
            return Resolution(problem=Problem(exc.code, str(exc)))
