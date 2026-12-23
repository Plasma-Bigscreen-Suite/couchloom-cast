"""Connect this TV's receiver to Music Assistant (or another service) from a terminal on the TV.

::

    couchloom-cast-connect                                     # what is connected, and what is not
    couchloom-cast-connect music_assistant                     # asks for the address and the token
    couchloom-cast-connect music_assistant --from-couchside    # uses the ones Couchside already has
    couchloom-cast-connect music_assistant --speaker "Living Room"
    couchloom-cast-connect music_assistant --set url=http://ma.home.example:8095 --secret-stdin < token
    couchloom-cast-connect music_assistant --disconnect

It talks to the running receiver over its private local socket, which tests the settings before it
keeps them and stores them 0600. The token is read without echo or from standard input, never from
an argument (other processes can read those), and is never printed. Without a speaker the music plays
on this TV's own one, which the Bigscreen Bridge names.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from couchloom_media.plugin import runtime_dir

MUSIC = "music_assistant"
COUCHSIDE = "io.github.shreyasajj.Couchside"
MAX_LINE = 32 * 1024 * 1024  # the socket's first message is the TV's whole state


class ConnectError(Exception):
    """Told to the person as it is; never holds a secret."""


class Client:
    """The receiver's local socket: newline-delimited JSON, answers matched by id."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader, self.writer = reader, writer
        self.count = 0

    @classmethod
    async def open(cls, path: Path) -> Client:
        try:
            return cls(*await asyncio.open_unix_connection(str(path), limit=MAX_LINE))
        except OSError as exc:
            raise ConnectError("Couchloom Cast is not running on this TV for this user") from exc

    async def call(self, command: str, **arguments: Any) -> Any:
        self.count += 1
        self.writer.write(json.dumps({"id": self.count, "command": command, **arguments}).encode() + b"\n")
        await self.writer.drain()
        async with asyncio.timeout(30):
            while line := await self.reader.readline():
                answer = json.loads(line)
                if answer.get("id") == self.count and "ok" in answer:
                    if answer["ok"]:
                        return answer.get("result")
                    raise ConnectError(str((answer.get("error") or {}).get("message") or "Refused"))
        raise ConnectError("Couchloom Cast closed the connection")


def couchside_folders() -> list[Path]:
    home = Path.home()
    return [home / ".var/app" / COUCHSIDE / "config/couchside", home / ".config/couchside"]


def from_couchside(folders: list[Path]) -> dict[str, str]:
    """The Music Assistant address and token Couchside is signed in with, read only."""

    def read(path: Path) -> dict[str, Any]:
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    for folder in folders:
        try:
            token = (folder / "token").read_text().strip()
        except OSError:
            continue
        # the typed address wins, else the server the token was made for
        url = read(folder / "settings.json").get("server_url") or read(folder / "token_server.json").get(
            "base_url"
        )
        if token and isinstance(url, str):
            return {"url": url, "token": token}
    raise ConnectError("Couchside is not signed in to Music Assistant here, or its settings cannot be read")


def speaker_id(wanted: str, choices: list[dict[str, str]]) -> str:
    found = [c["id"] for c in choices if wanted == c["id"] or wanted.casefold() == c["name"].casefold()]
    if len(found) == 1:
        return found[0]
    names = ", ".join(sorted(c["name"] for c in choices)) or "none"
    raise ConnectError(
        f"{'Several speakers are' if found else 'No speaker is'} called {wanted}. Speakers: {names}"
    )


def show(entry: dict[str, Any]) -> None:
    print(f"{entry['id']}: {entry['state']}" + (f" ({entry['detail']})" if entry.get("detail") else ""))


async def entry_of(client: Client, connection: str) -> dict[str, Any]:
    entries = await client.call("connections.list")
    found = next((e for e in entries if e["id"] == connection), None)
    if found is None:
        raise ConnectError(f"No connection {connection}. Choose from {', '.join(e['id'] for e in entries)}")
    return found


def ask(fields: list[dict[str, Any]], given: dict[str, str], prompt: Callable, secret: Callable) -> dict:
    """What is still missing, from the person. An empty answer keeps what is there."""
    for field in fields:
        if field["key"] in given or "choices" in field:
            continue
        known = "set" if field.get("set") else field.get("value")
        label = f"{field['label']}{f' [{known}]' if known else ''}: "
        answer = (secret if field.get("secret") else prompt)(label).strip()
        if answer:
            given[field["key"]] = answer
        elif field.get("value"):
            given[field["key"]] = field["value"]
    return given


async def run(args: argparse.Namespace) -> int:
    client = await Client.open(args.socket or runtime_dir() / "ui.sock")
    if args.connection is None:
        for entry in await client.call("connections.list"):
            show(entry)
        return 0
    entry = await entry_of(client, args.connection)
    if args.disconnect:
        show(await client.call("connections.disconnect", connection=args.connection))
        return 0
    fields = list((entry.get("fields") or {}).get("fields") or [])
    values = dict(pair.split("=", 1) for pair in args.set)
    secrets = [f["key"] for f in fields if f.get("secret")]
    if set(values) & set(secrets):
        raise ConnectError("A secret in an argument can be read by other processes; use --secret-stdin")
    if args.from_couchside is not None:
        folders = [args.from_couchside] if str(args.from_couchside) else couchside_folders()
        values = {**from_couchside(folders), **values}
    if args.secret_stdin and secrets:
        values[secrets[0]] = sys.stdin.readline().strip()
    if not values and args.speaker is None:
        values = ask(fields, values, input, getpass.getpass)
    if values:
        result = await client.call("connections.configure", connection=args.connection, values=values)
        show(result)
        if result["state"] != "connected":
            return 1
    if args.connection == MUSIC:
        await client.call("connections.test", connection=MUSIC)
        fields = (await entry_of(client, MUSIC))["fields"]["fields"]
        choices = next((f["choices"] for f in fields if "choices" in f), [])
        if args.speaker is None:
            print("Speakers: " + (", ".join(sorted(c["name"] for c in choices)) or "none"))
            return 0
        chosen = {"player_id": speaker_id(args.speaker, choices)}
        result = await client.call("connections.configure", connection=MUSIC, values=chosen)
        show(result)
        return 0 if result["state"] == "connected" else 1
    return 0


def pair(text: str) -> str:
    if "=" not in text:
        raise argparse.ArgumentTypeError("use key=value")
    return text


def main() -> None:
    parser = argparse.ArgumentParser(prog="couchloom-cast-connect", description=__doc__.splitlines()[0])
    parser.add_argument("connection", nargs="?", help="music_assistant, immich, ...; none: list them")
    parser.add_argument("--socket", type=Path, help="the receiver's local socket")
    parser.add_argument("--set", action="append", default=[], type=pair, metavar="KEY=VALUE")
    parser.add_argument("--secret-stdin", action="store_true", help="read the token or key from stdin")
    parser.add_argument(
        "--from-couchside", nargs="?", const="", metavar="FOLDER", help="use Couchside's address and token"
    )
    parser.add_argument("--speaker", help="name or id of this TV's Music Assistant speaker")
    parser.add_argument("--disconnect", action="store_true")
    args = parser.parse_args()
    if args.from_couchside:
        args.from_couchside = Path(args.from_couchside)
    try:
        raise SystemExit(asyncio.run(run(args)))
    except (ConnectError, TimeoutError) as exc:
        print(str(exc) or "Couchloom Cast did not answer in time", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
