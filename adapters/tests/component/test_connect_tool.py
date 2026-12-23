"""``couchloom-cast-connect`` over a local socket like the receiver's, with the real Music Assistant
connection behind it and the fake server. No secret is ever printed."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from couchloom_media.music_assistant import MusicAssistantConnection

from couchloom_adapters.testing import fixtures as fx
from couchloom_adapters.tools import connect


@pytest.fixture
async def receiver(tmp_path):
    """The receiver's ``connections.*`` commands, on a real socket with a snapshot sent first."""
    conn = MusicAssistantConnection(tmp_path / "config")
    folder = Path(tempfile.mkdtemp(prefix="cl-"))  # AF_UNIX paths are short
    path = folder / "ui.sock"
    values = []

    async def answer(data):
        command = data["command"]
        if command == "connections.list":
            status = await conn.status()
            music = {"id": status.id, "state": status.state, "detail": status.detail}
            other = {"id": "airplay", "state": "not_configured", "detail": None, "fields": {}}
            return [{**music, "fields": conn.describe()}, other]
        if data["connection"] != "music_assistant":
            return {"id": data["connection"], "state": "connected", "detail": None}
        if command == "connections.configure":
            values.append(data["values"])
            status = await conn.configure(data["values"])
        elif command == "connections.test":
            status = await conn.test()
        else:
            status = await conn.disconnect()
        return {"id": status.id, "state": status.state, "detail": status.detail}

    async def serve(reader, writer):
        writer.write(b'{"type": "snapshot", "revision": 1}\n')
        while line := await reader.readline():
            data = json.loads(line)
            reply = {"id": data["id"], "ok": True, "result": await answer(data)}
            writer.write(b'{"event": "revision", "data": {}}\n' + json.dumps(reply).encode() + b"\n")
        writer.close()

    server = await asyncio.start_unix_server(serve, path=str(path))
    server.conn, server.path, server.values = conn, path, values
    yield server
    server.close()
    await conn.disconnect()
    shutil.rmtree(folder)


async def tool(monkeypatch, capsys, receiver, *args, stdin="") -> tuple[int, str]:
    """``main()`` as the shell would call it, on a thread of its own loop."""
    monkeypatch.setattr(sys, "argv", ["couchloom-cast-connect", "--socket", str(receiver.path), *args])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    with pytest.raises(SystemExit) as done:
        await asyncio.to_thread(connect.main)
    out = capsys.readouterr()
    assert fx.MA_TOKEN not in out.out + out.err
    return done.value.code, out.out + out.err


async def test_list_connect_choose_a_speaker_and_disconnect(monkeypatch, capsys, receiver, ma):
    code, out = await tool(monkeypatch, capsys, receiver)
    assert code == 0 and "music_assistant: not_configured" in out and "airplay: not_configured" in out
    url = f"url={ma.url}"
    args = ("music_assistant", "--set", url, "--secret-stdin")
    code, out = await tool(monkeypatch, capsys, receiver, *args, stdin="wrong-token-0123456789\n")
    assert code == 1 and "music_assistant: error (Music Assistant refused the token)" in out
    code, out = await tool(monkeypatch, capsys, receiver, *args, stdin=fx.MA_TOKEN + "\n")
    assert code == 0 and "music_assistant: connected" in out
    assert "Speakers: Kitchen, Living Room speaker" in out
    code, out = await tool(monkeypatch, capsys, receiver, "music_assistant", "--speaker", "kitchen")
    assert code == 0 and "connected (Speaker: Kitchen)" in out
    assert receiver.conn.players() == {"": fx.KITCHEN_PLAYER}
    code, out = await tool(monkeypatch, capsys, receiver, "music_assistant", "--speaker", "Attic")
    assert code == 1 and "No speaker is called Attic. Speakers: Kitchen, Living Room speaker" in out
    code, out = await tool(monkeypatch, capsys, receiver, "music_assistant", "--disconnect")
    assert code == 0 and "music_assistant: not_configured" in out


async def test_asking_the_person_and_keeping_what_is_there(monkeypatch, capsys, receiver, ma):
    asked = []
    monkeypatch.setattr("builtins.input", lambda label: asked.append(label) or ma.url)
    monkeypatch.setattr(connect.getpass, "getpass", lambda label: asked.append(label) or fx.MA_TOKEN)
    code, _out = await tool(monkeypatch, capsys, receiver, "music_assistant")
    assert code == 0 and asked == ["Server address: ", "Long-lived token: "]
    monkeypatch.setattr("builtins.input", lambda label: "")
    monkeypatch.setattr(connect.getpass, "getpass", lambda label: asked.append(label) or "")
    code, _out = await tool(monkeypatch, capsys, receiver, "music_assistant")
    assert code == 0 and asked[-1] == "Long-lived token [set]: "
    assert receiver.values[-1] == {"url": ma.url}  # nothing typed: the token stays where it is


def couchside(folder: Path, settings: object, binding: object = None) -> Path:
    folder.mkdir(parents=True)
    (folder / "token").write_text(fx.MA_TOKEN + "\n")
    (folder / "settings.json").write_text(settings if isinstance(settings, str) else json.dumps(settings))
    if binding is not None:
        (folder / "token_server.json").write_text(json.dumps(binding))
    return folder


async def test_reusing_what_couchside_is_signed_in_with(monkeypatch, capsys, receiver, ma):
    code, out = await tool(monkeypatch, capsys, receiver, "music_assistant", "--from-couchside")
    assert code == 1 and "Couchside is not signed in" in out
    home = Path(os.environ["HOME"])
    couchside(home / ".config/couchside", {"server_url": None}, {"base_url": ma.url, "server_id": "x"})
    code, out = await tool(monkeypatch, capsys, receiver, "music_assistant", "--from-couchside")
    assert code == 0 and "music_assistant: connected" in out


def test_couchside_settings_that_say_nothing_are_passed_over(tmp_path):
    broken = couchside(tmp_path / "broken", "{", ["not", "an", "object"])
    typed = couchside(tmp_path / "typed", {"server_url": "http://a.home.example"}, {"base_url": "http://b"})
    folders = [tmp_path / "missing", broken, typed]
    assert connect.from_couchside(folders) == {"url": "http://a.home.example", "token": fx.MA_TOKEN}


async def test_mistakes_are_explained(monkeypatch, capsys, receiver):
    code, out = await tool(monkeypatch, capsys, receiver, "kodi")
    assert code == 1 and "No connection kodi. Choose from music_assistant, airplay" in out
    code, out = await tool(monkeypatch, capsys, receiver, "music_assistant", "--set", "token=whatever")
    assert code == 1 and "use --secret-stdin" in out
    code, out = await tool(monkeypatch, capsys, receiver, "music_assistant", "--set", "token")
    assert code == 2 and "use key=value" in out
    code, out = await tool(monkeypatch, capsys, receiver, "airplay", "--set", "enabled=true")
    assert code == 0 and "airplay: connected" in out
    twins = [{"id": "a", "name": "Den"}, {"id": "b", "name": "Den"}]
    with pytest.raises(connect.ConnectError, match="Several speakers are called den"):
        connect.speaker_id("den", twins)
    assert connect.speaker_id("b", twins) == "b"
    receiver.path = receiver.path.with_name("nobody.sock")
    code, out = await tool(monkeypatch, capsys, receiver)
    assert code == 1 and "not running on this TV" in out


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        (
            b'{"id": 1, "ok": false, "error": {"code": "internal", "message": "Something went wrong"}}\n',
            "wrong",
        ),
        (b"", "closed the connection"),
    ],
)
async def test_a_receiver_that_refuses_or_goes_away(answers, message):
    reader = asyncio.StreamReader()
    reader.feed_data(answers)
    reader.feed_eof()

    class Writer:
        def write(self, data):
            assert json.loads(data)["command"] == "connections.list"

        async def drain(self):
            return None

    with pytest.raises(connect.ConnectError, match=message):
        await connect.Client(reader, Writer()).call("connections.list")
