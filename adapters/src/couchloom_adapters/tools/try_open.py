"""One-shot check of a real player: resolve a link, open it once, print the observed state.

For the owner's go-ahead verification on the television only (it talks to the real bridge,
apps and services and shows the result on the real screen)::

    python -m couchloom_adapters.tools.try_open [--config DIR] [--seconds N] PLAYER URL

``PLAYER`` is ``vacuumtube``, ``stremio``, ``couchside``, ``immich_viewer``, ``direct`` or
``browser``. ``--config`` is the receiver's config folder (Immich and Music Assistant
connections live there); by default a new private folder is used, so only the bridge and the
public resolvers work. Nothing is written except under that folder. Secrets are never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import tempfile
import uuid
from pathlib import Path

from couchloom_protocol.ports import OpenRequest

from ..plugin import register as register_adapters
from ..testing import FakeRegistry


async def run(player_id: str, url: str, config: Path | None, seconds: float) -> int:
    from couchloom_media.plugin import register as register_media

    root = Path(tempfile.mkdtemp(prefix="couchloom-try-"))
    registry = FakeRegistry(root)
    if config is not None:
        registry.config_dir = config
    register_media(registry)
    register_adapters(registry)
    player = registry.players.get(player_id)
    if player is None:
        print(f"unknown player {player_id}; choose from {', '.join(sorted(registry.players))}")
        return 2
    print("player info:", await player.info())
    resolver = registry.resolver_for(url)
    resolution = await resolver.resolve(url, room=None)
    print("resolver:", resolver.id, "problem:", resolution.problem, "ambiguous:", resolution.ambiguous)
    candidate = next((c for c in resolution.candidates if player_id in c.player_ids), None)
    if candidate is None:
        print("no candidate for this player:", [c.player_ids for c in resolution.candidates])
        return 1
    print("candidate:", candidate.media.type, dict(candidate.media.ref), "start:", candidate.start_time)
    request = OpenRequest(f"try-{uuid.uuid4()}", candidate.media, start_time=candidate.start_time)
    print("open:", await player.open(request))
    for _ in range(int(seconds)):
        await asyncio.sleep(1)
        state = await player.state()
        if state is not None:
            print(f"{state.status:8} pos={state.position} dur={state.duration} live={state.live} "
                  f"caps={','.join(state.capabilities)} problem={state.problem}")  # fmt: skip
    await player.close()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="try_open", description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("player")
    parser.add_argument("url")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.player, args.url, args.config, args.seconds)))


if __name__ == "__main__":
    main()
