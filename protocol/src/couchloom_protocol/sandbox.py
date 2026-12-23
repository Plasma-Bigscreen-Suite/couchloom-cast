"""Where Couchloom Cast runs: on the host, or inside its Flatpak (CONTRACT section 11).

A Flatpak instance has a ``/.flatpak-info`` file and ``FLATPAK_ID`` in its environment. Each
``flatpak run`` gets a private ``$XDG_RUNTIME_DIR``; only ``$XDG_RUNTIME_DIR/app/<app id>`` is
shared between the instances of one app (the receiver, the TV app) and the host. The runtime
folder that holds ``ui.sock`` is therefore under that directory inside the Flatpak.

Every function takes the environment and the info file as arguments so that tests decide which
side they are on; the defaults read this process's environment and ``FLATPAK_INFO``, looked up at
each call.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

FLATPAK_INFO = Path("/.flatpak-info")


def flatpak_id(env: Mapping[str, str] | None = None, info: Path | None = None) -> str | None:
    """The Flatpak's app id when this process runs inside one, else None."""
    env = os.environ if env is None else env
    info = FLATPAK_INFO if info is None else info
    if not info.is_file():
        return None
    app_id = env.get("FLATPAK_ID", "")
    if not app_id:
        # flatpak sets FLATPAK_ID for every process it starts; the info file names it too.
        for line in info.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("name="):
                app_id = line.split("=", 1)[1].strip()
                break
    return app_id or None


def shared_runtime(base: Path, env: Mapping[str, str] | None = None, info: Path | None = None) -> Path:
    """The part of the runtime folder ``base`` that every process of this install sees."""
    app_id = flatpak_id(env, info)
    return base / "app" / app_id if app_id else base


def host_config_home(env: Mapping[str, str] | None = None, info: Path | None = None) -> Path:
    """The person's own config folder: the host's ``~/.config`` inside the Flatpak (whose
    ``XDG_CONFIG_HOME`` is the app's private one), else ``$XDG_CONFIG_HOME``."""
    env = os.environ if env is None else env
    home = Path(env.get("HOME") or Path.home())
    if flatpak_id(env, info):
        return home / ".config"
    return Path(env.get("XDG_CONFIG_HOME") or home / ".config")
