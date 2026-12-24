"""Sample data from the design (fixtures and tests only; never loaded in production)."""

from __future__ import annotations

import uuid

ALPINE_ID = "aLpInE1ight"  # 11 URL-safe characters, like a real video id
ALPINE_TITLE = "Alpine Light"
ALPINE_DURATION = 2707.0  # 45:07
ALPINE_START = 734.0  # 12:14
ALPINE_LINK = f"https://youtu.be/{ALPINE_ID}?t=734"
OTHER_ID = "c0astByRa1l"  # "Coast by Rail", appears first while loading in the wrong-item test
LIVE_ID = "L1veHarb0ur"

CROSSING = [
    {
        "id": "tt9000001",
        "imdb_id": "tt9000001",
        "type": "movie",
        "released": "1961-05-12T00:00:00.000Z",
        "name": "The Crossing",
        "releaseInfo": "1961",
        "genres": ["Mystery"],
        "runtime": "94 min",
        "poster": "https://images.example/the-crossing-1961.jpg",
    },
    {
        "id": "tt9000002",
        "imdb_id": "tt9000002",
        "type": "movie",
        "released": "2023-03-03T00:00:00.000Z",
        "name": "The Crossing",
        "releaseInfo": "2023",
        "genres": ["Drama"],
        "runtime": "113 min",
        "poster": "https://images.example/the-crossing-2023.jpg",
    },
]
SERIES = {
    "id": "tt9100001",
    "imdb_id": "tt9100001",
    "type": "series",
    "released": "2021-02-04T00:00:00.000Z",
    "moviedb_id": 4242,
    "name": "Harbour Lights",
    "releaseInfo": "2021–",
    "genres": ["Drama"],
    "poster": "https://images.example/harbour-lights.jpg",
    "videos": [
        {
            "id": f"tt9100001:{s}:{e}",
            "season": s,
            "episode": e,
            "name": "Low Tide" if (s, e) == (1, 2) else f"Episode {e}",
            "released": f"202{s}-02-0{e}T00:00:00.000Z",
        }
        for s in (1, 2)
        for e in (1, 2, 3)
    ],
}
SERIES_STUBBED = {
    **SERIES,
    "id": "tt9100002",
    "imdb_id": "tt9100002",
    "moviedb_id": 4343,
    "name": "Night Ferry",
    "videos": [{"id": "tt9100002:1:1", "season": 1, "episode": 1, "name": "Departure"}],
}
EPISODE_ID = "tt9100102"  # an episode of Harbour Lights
LOST_EPISODE_ID = "tt9100199"  # an episode nothing names the series of
# Wikidata's query service, by IMDb id: what its rows say (the live one's shape on 2026-12-23).
OPEN_DATA = {
    EPISODE_ID: {"series": "tt9100001", "season": "1", "number": "2", "episode": "true", "film": "false"},
}
# What the live catalog answers when asked for a *film* with the id of something else (seen
# 2026-12-23): for some series another film, the one whose TMDB film number is the series' TMDB
# series number; for others, and for episodes, a stub with the right name, typed "movie" and without
# "imdb_id". Neither has the "released" date of a real entry.
NOT_FILMS = [
    {
        "id": "tt9100001",
        "imdb_id": "tt9100001",
        "type": "movie",
        "moviedb_id": 4242,
        "name": "Coast by Rail",
        "releaseInfo": "1975",
        "genres": ["Drama"],
        "poster": "https://images.example/coast-by-rail.jpg",
    },
    {"id": "tt9100002", "type": "movie", "name": "Night Ferry", "releaseInfo": "2021–"},
    {"id": EPISODE_ID, "type": "movie", "name": "Low Tide", "releaseInfo": "2021"},
    {"id": LOST_EPISODE_ID, "type": "movie", "name": "Pilot", "releaseInfo": "2008"},
]

VIOLET = {
    "item_id": "1440000001",
    "provider": "apple_music",
    "name": "Violet Hour",
    "media_type": "track",
    "uri": "apple_music://track/1440000001",
    "duration": 227,
    "artists": [{"name": "June Vale", "item_id": "a1", "provider": "apple_music"}],
    "album": {"name": "Afterglow", "item_id": "1440000000", "uri": "apple_music://album/1440000000"},
    "external_ids": [["isrc", "USCL12400001"]],
    "metadata": {"images": [{"type": "thumb", "path": "https://images.example/violet-hour.jpg"}]},
}
VIOLET_APPLE_LINK = "https://music.apple.com/us/album/afterglow/1440000000?i=1440000001"
VIOLET_YTMUSIC_ID = "v1oletH0urX"
VIOLET_YTMUSIC_LINK = f"https://music.youtube.com/watch?v={VIOLET_YTMUSIC_ID}&si=share"
VIOLET_YTMUSIC = {
    **VIOLET,
    "item_id": VIOLET_YTMUSIC_ID,
    "provider": "ytmusic",
    "uri": f"ytmusic://track/{VIOLET_YTMUSIC_ID}",
}
VIOLET_SPOTIFY = {
    **VIOLET,
    "item_id": "6violetHourSp",
    "provider": "spotify",
    "uri": "spotify://track/6violetHourSp",
}
VIOLET_SPOTIFY_LINK = "https://open.spotify.com/track/6violetHourSp?si=share"
ROOM_PLAYER = "living-room-sendspin"
KITCHEN_PLAYER = "kitchen-speaker"

ITALIAN_ALBUM = str(uuid.uuid5(uuid.NAMESPACE_URL, "fixture:album:italian-summer"))
ITALIAN = [str(uuid.uuid5(uuid.NAMESPACE_URL, f"fixture:asset:italian-summer-{n:02d}")) for n in range(1, 10)]
RED_BICYCLE = ITALIAN[3]  # item 4
SUMMER_VIDEO = ITALIAN[5]  # item 6, 0:24
LOCATIONS = [
    "Vernazza",
    "Vernazza",
    "Manarola",
    "Riomaggiore",
    "Corniglia",
    "Monterosso",
    "Monterosso",
    "Portovenere",
    "Lerici",
]
IMMICH_KEY = "fixture-immich-key-0123456789abcdef"
MA_TOKEN = "fixture-ma-token-0123456789abcdef"
BRIDGE_TOKEN = "fixture-bridge-token-0123456789abcdef0123"
