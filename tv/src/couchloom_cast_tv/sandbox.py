"""The TV app on the host or inside the Couchloom Cast Flatpak.

The same rules as ``couchloom_protocol.sandbox`` (the TV app does not depend on that package):
a Flatpak instance has ``/.flatpak-info`` and ``FLATPAK_ID``; only ``$XDG_RUNTIME_DIR/app/<app
id>`` is shared between the receiver's instance and this one, so ``ui.sock`` is found there.

Inside the Flatpak the app also

- names its window after the app id (the Flatpak's desktop entry is ``<app id>.desktop``),
- reads ``kdeglobals`` from the host's ``~/.config`` (exposed read-only by the manifest),
- reaches Couchside and Stremio TV through Bigscreen Bridge (``hostapps.py``), and
- starts the receiver as a new instance of the same Flatpak (``flatpak-spawn``, the Flatpak
  portal, which needs no extra permission) when nothing answers on ``ui.sock``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path

FLATPAK_INFO = Path("/.flatpak-info")
APP = "couchloom-cast"


def flatpak_id(env: Mapping[str, str] | None = None, info: Path | None = None) -> str | None:
    env = os.environ if env is None else env
    info = FLATPAK_INFO if info is None else info
    if not info.is_file():
        return None
    app_id = env.get("FLATPAK_ID", "")
    if not app_id:
        for line in info.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("name="):
                app_id = line.split("=", 1)[1].strip()
                break
    return app_id or None


def runtime_dir(env: Mapping[str, str] | None = None, info: Path | None = None) -> Path:
    """``$XDG_RUNTIME_DIR/couchloom-cast``, or its shared counterpart inside the Flatpak."""
    env = os.environ if env is None else env
    base = Path(env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    app_id = flatpak_id(env, info)
    return (base / "app" / app_id if app_id else base) / APP


def config_home(env: Mapping[str, str] | None = None, info: Path | None = None) -> Path:
    """Where the person's desktop settings (``kdeglobals``) are: the host's ``~/.config`` inside
    the Flatpak, else ``$XDG_CONFIG_HOME``."""
    env = os.environ if env is None else env
    home = Path(env.get("HOME") or Path.home())
    if flatpak_id(env, info):
        return home / ".config"
    return Path(env.get("XDG_CONFIG_HOME") or home / ".config")


def ensure_receiver(
    socket: Path,
    answers: Callable[[Path], bool],
    start: Callable[[str, list[str]], bool],
    env: Mapping[str, str] | None = None,
    info: Path | None = None,
) -> bool:
    """Inside the Flatpak, start ``couchloom-castd`` when nothing answers on ``socket``.

    It runs as its own instance of the Flatpak (``flatpak-spawn couchloom-castd``), so it keeps
    running after this window closes, as the systemd unit's receiver would. On the host the
    receiver is the service's business and nothing is started. Returns whether it started one."""
    if not flatpak_id(env, info) or answers(socket):
        return False
    return start("flatpak-spawn", ["couchloom-castd"])
