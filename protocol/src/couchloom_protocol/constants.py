"""Names and enumerations of the contract (CONTRACT.md). Import these instead of retyping strings."""

from __future__ import annotations

from .ports import CAPABILITIES, MEDIA_TYPES, PROBLEM_CODES, STATUSES, TERMINAL_STATUSES, VOLUME_MODES

PROTOCOL = 1

__all__ = [
    "ACTIONS",
    "ACTIVE_STATUSES",
    "AIRPLAY_ACCESS",
    "AIRPLAY_KINDS",
    "AIRPLAY_PASSWORD_PATTERN",
    "AIRPLAY_REASONS",
    "CAPABILITIES",
    "CODE_ALPHABET",
    "CODE_LENGTH",
    "CONTROL_ACTIONS",
    "CSRF_HEADER",
    "DEFAULT_PERMISSIONS",
    "ERROR_CODES",
    "ERROR_HTTP_STATUS",
    "EVENTS",
    "INTERRUPT_RULES",
    "MEDIA_TYPES",
    "MIRROR_STATES",
    "PAIRING_STATES",
    "PERMISSIONS",
    "PHOTO_ACTIONS",
    "PLATFORMS",
    "PROBLEM_CODES",
    "PROTOCOL",
    "QUEUE_PAUSED_REASONS",
    "RECOVERY_ALTERNATIVES",
    "REMOTE_KEYS",
    "REQUEST_DECISIONS",
    "ROLES",
    "SENDER_ROLES",
    "SESSION_COOKIE",
    "SETTINGS_CHOICES",
    "SETTINGS_DEFAULTS",
    "STATUSES",
    "SURFACES",
    "TERMINAL_STATUSES",
    "TRANSFER_STATES",
    "UPDATE_BUSY",
    "UPDATE_OUTCOMES",
    "UPDATE_PHASES",
    "UPDATE_REASONS",
    "VOLUME_ACTIONS",
    "VOLUME_MODES",
    "format_code",
    "normalize_code",
]

ROLES = ("owner", "device", "guest")
SENDER_ROLES = (*ROLES, "integration")  # added 2026-12-21: Home Assistant through the UI socket
PLATFORMS = ("android", "ios", "web")

PERMISSIONS = ("interrupt", "wake", "remote", "private_albums", "history")
INTERRUPT_RULES = ("play_now", "ask", "queue_only", "block")
DEFAULT_PERMISSIONS = {
    "interrupt": "ask",  # new devices start at ask
    "wake": False,
    "remote": True,
    "private_albums": False,
    "history": True,
}

ACTIONS = ("play_now", "ask", "queue")
REQUEST_DECISIONS = ("play_now", "queue", "decline")
ACTIVE_STATUSES = ("opening", "ready", "playing", "paused")

ERROR_HTTP_STATUS = {
    "invalid_request": 400,
    "unauthorized": 401,
    "forbidden": 403,
    "not_found": 404,
    "conflict": 409,
    "stale_revision": 409,
    "rate_limited": 429,
    "expired": 410,
    "unavailable": 503,
    "unsupported": 422,
    "too_large": 413,
    "internal": 500,
}
ERROR_CODES = tuple(ERROR_HTTP_STATUS)

EVENTS = (
    "now_playing",
    "queue",
    "request",
    "command",
    "photos",
    "mirror",
    "transfer",
    "receiver",
    "permissions",
    "revoked",
    # owner only (local UI socket)
    "pairing_request",
    "pairing_offer",
    "guest_invite",
    "settings",
    "surface",
    "match",
    "recovery",
    "devices",
    "history",
    "update",  # added 2026-12-23: the host updater's progress (CONTRACT section 12)
    "airplay_pin",  # added 2026-12-23: the PIN an iPhone asks for (CONTRACT section 13)
    # a revision this viewer may not see; it keeps revisions gap-free per viewer
    "revision",
)

SURFACES = ("incoming_cast", "pairing_request", "match", "recovery", "mirror", "airplay_pin")
PAIRING_STATES = ("pending", "approved", "declined", "expired", "canceled")
QUEUE_PAUSED_REASONS = ("awaiting_person", "player_unavailable", "stopped")
TRANSFER_STATES = ("receiving", "validating", "ready", "failed", "canceled")
MIRROR_STATES = ("connecting", "live")
RECOVERY_ALTERNATIVES = ("find_in_stremio", "mirror", "choose_player", "retry", "close")

CONTROL_ACTIONS = (
    "play",
    "pause",
    "stop",
    "seek",
    "seek_by",
    "next",
    "previous",
    "volume_set",
    "volume_up",
    "volume_down",
    "mute",
    "unmute",
    "captions",
    "shuffle",
    "repeat",
)
VOLUME_ACTIONS = ("volume_set", "volume_up", "volume_down", "mute", "unmute")
REMOTE_KEYS = ("up", "down", "left", "right", "ok", "back", "home")
PHOTO_ACTIONS = ("next", "previous", "goto", "play", "pause", "options")

SETTINGS_DEFAULTS = {
    "tv.name": "Living Room TV",
    "cec.wake_and_switch": False,
    "guest.decision": "ask",
    "history.enabled": False,
    "artwork.colors": "artwork",
    "airplay.enabled": False,
    "airplay.access": "pin",  # added 2026-12-23: who may use AirPlay (CONTRACT section 13)
    "browser.origin": None,
    "setup.done": False,
    "shortcut.url": None,  # added 2026-12-21: the owner's iCloud link to the signed Shortcut
    "update.auto": True,  # added 2026-12-23: the nightly update (CONTRACT section 12)
}
SHORTCUT_URL_PATTERN = r"https://www\.icloud\.com/shortcuts/[0-9a-f]{32}"
# AirPlay (CONTRACT section 13, added 2026-12-23).
AIRPLAY_ACCESS = ("anyone", "pin", "password")
AIRPLAY_KINDS = ("screen", "audio", "video")
# Printable ASCII without spaces, quotes or backslashes, and not starting with a dash (UxPlay's rules).
AIRPLAY_PASSWORD_PATTERN = r"(?!-)[!#-&(-\[\]-~]{6,64}"
AIRPLAY_REASONS = (
    "not_installed",  # no UxPlay on this TV (the per-user install without the distribution's package)
    "codecs",  # GStreamer lacks the H.264 or AAC decoders
    "password_missing",  # password access without a password
    "access_unsupported",  # the installed UxPlay is too old for this kind of access
    "port_in_use",  # another program holds the AirPlay ports
    "no_mdns",  # Avahi is not running, so phones cannot find the TV
    "starting",
    "stopped",  # it ended by itself and is being started again
    "not_visible",  # it runs, but its name does not show up on the network
)
SETTINGS_CHOICES = {
    "airplay.access": AIRPLAY_ACCESS,
    "guest.decision": ("ask", "queue_only", "block"),
    "artwork.colors": ("artwork", "theme"),
}

# Updates (CONTRACT section 12, added 2026-12-23). What the host's updater is doing ("requested"
# is the receiver's own: asked, not started yet), how its last run ended and why.
UPDATE_PHASES = ("idle", "requested", "checking", "waiting", "downloading", "installing", "restarting")
UPDATE_OUTCOMES = ("updated", "up_to_date", "skipped", "failed")
UPDATE_REASONS = (
    "busy",  # something was playing, mirroring or receiving a file
    "auto_off",  # automatic updates are off (a night run only)
    "offline",  # GitHub could not be reached
    "rate_limited",  # GitHub asked to come back later
    "no_release",  # no published release, or one with an unexpected tag
    "no_package",  # the release has no file for this install (or this machine's architecture)
    "checksum",  # a downloaded file did not match its checksum
    "install_failed",  # flatpak or install.sh failed
    "unknown_version",  # the installed version could not be read (a development install)
    "not_started",  # the updater did not pick up a request within a minute
    "interrupted",  # the updater stopped in the middle (it was stopped or the TV turned off)
)
# Why the receiver counts as busy: an update would interrupt it.
UPDATE_BUSY = ("playing", "mirroring", "transfer")

SESSION_COOKIE = "__Host-couchloom"
CSRF_HEADER = "X-Couchloom-CSRF"

CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # no 0/O, 1/I/L or U: readable from a sofa
CODE_LENGTH = 8


def normalize_code(code: object) -> str | None:
    """What a person typed, without spaces, dashes or case; None when it cannot be a code."""
    if not isinstance(code, str) or len(code) > 32:
        return None
    cleaned = "".join(c for c in code if c not in " -\t").upper()
    if len(cleaned) != CODE_LENGTH or any(c not in CODE_ALPHABET for c in cleaned):
        return None
    return cleaned


def format_code(code: str) -> str:
    """``7KQ4MXD2`` -> ``7KQ4-MXD2``."""
    return code[:4] + "-" + code[4:]
