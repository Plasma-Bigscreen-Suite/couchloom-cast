"""Which of the bridge's players a cast would interrupt."""

from types import SimpleNamespace

from dbus_next import MessageType

from couchloom_integrations import sound


def test_what_plays_leaves_music_out():
    """The bridge pauses no music from Music Assistant, so a cast interrupts none."""
    sessions = [
        {"id": "mpris:x", "app": "couchside", "state": "playing", "role": "music_assistant"},
        {"id": "app:vacuumtube", "app": "vacuumtube", "state": "playing", "available": False},
        {"id": "app:stremio", "app": "stremio", "state": "paused"},
        {"id": "mpris:y", "app": None, "name": "Sample player", "state": "playing"},
        "nonsense",
    ]
    assert sound.players_playing({"sessions": sessions}) == {"mpris:y": (None, "Sample player")}
    assert sound.players_playing({}) == {}


async def test_an_unreadable_status_says_nothing(monkeypatch):
    for text in ("not json", "[]", '{"snapshot": 3}'):

        async def call(*args, text=text, **kwargs):
            return SimpleNamespace(body=[text], message_type=MessageType.METHOD_RETURN)

        monkeypatch.setattr(sound, "call", call)
        assert await sound.SoundOutput._snapshot(None) == {}
