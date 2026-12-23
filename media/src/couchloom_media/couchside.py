"""The Music Assistant sign-in Couchside has on this TV: its address and token, only ever read.

Couchside keeps three files in its config folder: ``token`` (0600), ``settings.json`` with the
address a person typed (``server_url``, null when it found the server itself) and
``token_server.json`` with the address the token was used with (``base_url``). The folder is
``~/.var/app/<app id>/config/couchside`` for the Flatpak and ``~/.config/couchside`` otherwise.
Inside our own Flatpak they are visible only with a filesystem permission, and a folder that may not
be seen looks like one that is not there.

``SignInError`` is shown to the person as it is: it never holds a path or a secret.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

from couchloom_protocol.sandbox import flatpak_id, host_config_home

APP_ID = "io.github.shreyasajj.Couchside"
MAX_FILE = 256 * 1024
NOT_SIGNED_IN = "Couchside is not signed in to Music Assistant."
UNREADABLE = "Couchside's sign-in cannot be read."
HIDDEN = "Couchside is not signed in to Music Assistant, or Couchloom Cast may not read its sign-in."


class SignInError(Exception):
    """Told to the person as it is."""


def folders() -> list[Path]:
    home = Path.home()
    places = (home / ".var/app" / APP_ID / "config", host_config_home(), home / ".config")
    return [place / "couchside" for place in dict.fromkeys(places)]


def _read(path: Path) -> str | None:
    """The file's text, None when there is none. Never through a link: another app wrote this folder,
    and what it points at would be sent to the address next to it."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except (FileNotFoundError, NotADirectoryError):
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
            raise OSError("not a settings file")
        return handle.read(MAX_FILE).decode()


def sign_in(places: list[Path] | None = None) -> dict[str, str]:
    """``{"url", "token"}`` as Couchside uses them, from the first folder that has both."""
    places = folders() if places is None else places
    unreadable = False

    def setting(path: Path, key: str) -> str | None:
        nonlocal unreadable
        try:
            data: Any = json.loads(_read(path) or "{}")
        except (OSError, ValueError):
            unreadable = True
            return None
        value = data.get(key) if isinstance(data, dict) else None
        return value if isinstance(value, str) and value else None

    for folder in places:
        try:
            token = (_read(folder / "token") or "").strip()
        except (OSError, ValueError):
            unreadable = True
            continue
        if not token:
            continue
        # the typed address wins, else the server the token was used with
        url = setting(folder / "settings.json", "server_url") or setting(
            folder / "token_server.json", "base_url"
        )
        if url:
            return {"url": url, "token": token}
    if unreadable:
        raise SignInError(UNREADABLE)
    raise SignInError(HIDDEN if flatpak_id() and not any(p.is_dir() for p in places) else NOT_SIGNED_IN)
