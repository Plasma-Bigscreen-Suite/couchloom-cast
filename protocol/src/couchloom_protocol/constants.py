"""Names and enumerations of the contract (CONTRACT.md). Import these instead of retyping strings."""

from __future__ import annotations

from .ports import (
    AVAILABILITIES,
    CAPABILITIES,
    MEDIA_TYPES,
    PHASES,
    PROBLEM_CODES,
    SHOWN,
    STATUSES,
    TERMINAL_STATUSES,
    VOLUME_MODES,
)

PROTOCOL = 1

__all__ = [
    "ACTIONS",
    "ACTIVE_STATUSES",
    "AIRPLAY_ACCESS",
    "AIRPLAY_KINDS",
    "AIRPLAY_PASSWORD_PATTERN",
    "AIRPLAY_REASONS",
    "ASSIST_AUDIO",
    "ASSIST_CANCEL_REASONS",
    "ASSIST_CLOSE_CODES",
    "ASSIST_DESTINATIONS",
    "ASSIST_ERRORS",
    "ASSIST_FRAME_MS",
    "ASSIST_LIMITS",
    "ASSIST_MODES",
    "ASSIST_PERMISSIONS",
    "ASSIST_PROTOCOL",
    "ASSIST_SOURCES",
    "ASSIST_STATES",
    "ASSIST_UNAVAILABLE",
    "AVAILABILITIES",
    "BROWSER_REASONS",
    "BROWSER_STATES",
    "BROWSER_STEPS",
    "BROWSER_STEP_STATES",
    "CAPABILITIES",
    "CODE_ALPHABET",
    "CODE_LENGTH",
    "CONTROL_ACTIONS",
    "CSRF_HEADER",
    "DEFAULT_PERMISSIONS",
    "DEVICE_SETTINGS",
    "ERROR_CODES",
    "ERROR_HTTP_STATUS",
    "EVENTS",
    "INTERRUPT_RULES",
    "MEDIA_TYPES",
    "MIRROR_AUDIO",
    "MIRROR_STATES",
    "PAIRING_STATES",
    "PERMISSIONS",
    "PHASES",
    "PHOTO_ACTIONS",
    "PLATFORMS",
    "PROBLEM_CODES",
    "PROTOCOL",
    "PROXY_HEADER",
    "PROXY_KINDS",
    "QUEUE_PAUSED_REASONS",
    "RECOVERY_ALTERNATIVES",
    "REMOTE_KEYS",
    "REQUEST_DECISIONS",
    "REQUEST_DEFAULTS",
    "ROLES",
    "SENDER_ROLES",
    "SESSION_COOKIE",
    "SETTINGS_CHOICES",
    "SETTINGS_DEFAULTS",
    "SHOWN",
    "SOUND_OUTPUTS",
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

# "configure" added 2026-12-23: this phone may set up browser access (CONTRACT section 13)
# "assist_*" added 2026-12-29: the assistant from this phone (CONTRACT section 17). A guest never has them.
ASSIST_PERMISSIONS = ("assist_use", "assist_remote_audio", "assist_text")
PERMISSIONS = ("interrupt", "wake", "remote", "private_albums", "history", "configure", *ASSIST_PERMISSIONS)
INTERRUPT_RULES = ("play_now", "ask", "queue_only", "block")
DEFAULT_PERMISSIONS = {
    "interrupt": "ask",  # new devices start at ask
    "wake": False,
    "remote": True,
    "private_albums": False,
    "history": True,
    "configure": False,
    # Off for every device, also one paired before they existed: only the owner grants them, on the TV.
    "assist_use": False,
    "assist_remote_audio": False,
    "assist_text": False,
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
    "airplay_pin",  # added 2026-12-23: the PIN an iPhone asks for (CONTRACT section 14)
    "browser",  # added 2026-12-23: browser access and its test (CONTRACT section 13)
    "sound",  # added 2026-12-23: whether a cast got the sound output (CONTRACT section 15)
    "assist",  # added 2026-12-29: whether the assistant can be used (CONTRACT section 17)
    # a revision this viewer may not see; it keeps revisions gap-free per viewer
    "revision",
)

SURFACES = ("incoming_cast", "pairing_request", "match", "recovery", "mirror", "airplay_pin")
PAIRING_STATES = ("pending", "approved", "declined", "expired", "canceled")
# "tv_in_use" added 2026-12-23: a film plays that nobody cast, and the next sender has to ask first
QUEUE_PAUSED_REASONS = ("awaiting_person", "player_unavailable", "stopped", "tv_in_use")
REQUEST_DEFAULTS = ("queue", "decline")  # "decline" added 2026-12-23: it cannot wait in the queue
TRANSFER_STATES = ("receiving", "validating", "ready", "failed", "canceled")
MIRROR_STATES = ("connecting", "live")
MIRROR_AUDIO = ("off", "playing", "unavailable")  # added 2026-12-23
# Whether what played let go of the sound output for a cast (CONTRACT section 15, added 2026-12-23).
SOUND_OUTPUTS = ("free", "busy", "unknown")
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
    "airplay.access": "pin",  # added 2026-12-23: who may use AirPlay (CONTRACT section 14)
    "browser.origin": None,
    "setup.done": False,
    "shortcut.url": None,  # added 2026-12-21: the owner's iCloud link to the signed Shortcut
    "update.auto": True,  # added 2026-12-23: the nightly update (CONTRACT section 12)
    # added 2026-12-23: the reverse proxy's address when it runs on another machine; null: on this TV
    # (CONTRACT section 13)
    "browser.proxy_address": None,
    "cast.after": "keep_paused",  # added 2026-12-23: what a cast with sound paused (section 15)
    "mirror.fill_landscape": True,  # added 2026-12-27: a landscape phone fills the screen (section 10)
}
# What a phone with the "configure" permission may read and change (GET and PUT /api/v1/settings).
DEVICE_SETTINGS = ("browser.origin", "browser.proxy_address", "shortcut.url")
SHORTCUT_URL_PATTERN = r"https://www\.icloud\.com/shortcuts/[0-9a-f]{32}"
# AirPlay (CONTRACT section 14, added 2026-12-23).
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
    "not_answering",  # it runs, but takes no connections; it is started again
    "failing",  # it ended several times in a row; it is tried again every few minutes
)
SETTINGS_CHOICES = {
    "airplay.access": AIRPLAY_ACCESS,
    "guest.decision": ("ask", "queue_only", "block"),
    "artwork.colors": ("artwork", "theme"),
    "cast.after": ("keep_paused", "resume"),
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
UPDATE_BUSY = ("playing", "mirroring", "transfer", "assistant")

# Browser access (CONTRACT section 13, added 2026-12-23).
BROWSER_STATES = ("off", "set_up", "problem")  # "set_up": see `last` for whether it was tested
BROWSER_STEPS = ("name", "connection", "certificate", "receiver", "headers", "cookies", "websocket", "page")
BROWSER_STEP_STATES = ("pass", "warn", "fail", "skipped")
BROWSER_REASONS = (
    "dns",  # the name does not resolve on the TV's network
    "dns_unusable",  # it resolves to an address phones cannot use (loopback, link-local)
    "unreachable",  # nothing answers at the address and port
    "tls",  # something answers, but not with TLS
    "cert_untrusted",  # self-signed, or from an authority this TV does not know
    "cert_expired",
    "cert_name",  # the certificate is for another name
    "cert_expiring",  # a warning: renewal should have run by now
    "no_answer",  # the connection opened and then nothing usable came back
    "proxy_unreachable",  # the proxy answers 502, 503 or 504: it cannot reach the TV
    "proxy_address",  # the proxy came from another address than `browser.proxy_address`
    "proxy_secret",  # the proxy did not send this TV's X-Couchloom-Proxy header
    "redirect",  # the address sends browsers somewhere else
    "blocked",  # the proxy refuses or asks for its own sign-in
    "other_site",  # another site, or another TV, answers there
    "host_header",  # the proxy does not pass the browser's host
    "origin_header",  # the proxy changes or drops Origin
    "forwarded_for",  # a warning: no X-Forwarded-For, so every phone looks like the proxy
    "cookie_dropped",
    "cookie_changed",  # Secure, HttpOnly, SameSite=Strict, Path=/ or "no Domain" was lost
    "websocket_blocked",
    "page_missing",  # the web app is not served at /
    "page_headers",  # the proxy removes the page's security headers
    "listener",  # the port for the proxy could not be opened on this TV
)
PROXY_KINDS = ("caddy", "nginx")  # the configurations browser.config writes
PROXY_HEADER = "X-Couchloom-Proxy"  # carries the shared secret to the LAN upstream

# The assistant from a phone (CONTRACT section 17, added 2026-12-29).
ASSIST_PROTOCOL = 1
ASSIST_SOURCES = ("phone_microphone", "text")
ASSIST_MODES = ("tap", "hold")
ASSIST_DESTINATIONS = ("tv", "silent")
ASSIST_STATES = ("listening", "processing", "executing", "responding")
ASSIST_AUDIO = {"encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1}  # the only format
ASSIST_FRAME_MS = 20  # recommended length of one binary frame
ASSIST_UNAVAILABLE = (
    "not_installed",  # nobody owns org.bigscreen.Assist on this TV
    "outdated",  # it is too old to take a phone's request
    "not_configured",  # it is not set up with Home Assistant
    "disconnected",  # Home Assistant does not answer
    "locked",  # the TV's screen is locked
)
ASSIST_CANCEL_REASONS = ("client", "tv", "locked", "revoked", "permission", "shutdown")
# Every `error` message of a session: its code and the precise reasons that come with it.
ASSIST_ERRORS = {
    "invalid_request": ("malformed", "unexpected"),
    "forbidden": ("permission",),
    "conflict": ("busy", "duplicate"),
    "unavailable": (*ASSIST_UNAVAILABLE, "assist_gone", "stalled"),
    "unsupported": ("source", "destination", "encoding"),
    "too_large": ("too_long", "overflow"),
    "expired": ("no_speech", "timeout"),
    "internal": ("speech", "intent", "internal"),
}
ASSIST_CLOSE_CODES = {
    "done": 1000,  # after a terminal message
    "shutdown": 1001,
    "protocol": 1008,
    "revoked": 4401,  # also signed out, token rotated, identity changed
    "permission": 4403,
    "no_start": 4408,
    "overflow": 4409,
}
# What the receiver enforces, in seconds and bytes unless the name says otherwise.
ASSIST_LIMITS = {
    "starts_per_minute": 12,
    "start_timeout": 5,
    "text_chars": 500,
    "frame_min": 320,
    "frame_max": 3200,
    "bytes_per_second": 32000,
    "burst_ms": 2000,  # what may be sent at once after `ready`: the phone's start buffer
    "bucket": 96000,
    "hold_extra": 2,  # audio beyond the hold time
    "tap_extra": 60,  # audio beyond the listening time, which only counts until speech starts
    "audio_seconds": 90,
    "stall": 3,
    "session": 200,
    "buffer": 160000,  # receiver to assistant: a full start buffer and three seconds of live audio
    "buffer_full": 1,
    "events": 64,
    "message_max": 8192,
    "heartbeat": 10,
    "command_id_age": 600,  # and never fewer: `starts_per_minute` bounds how many there are
    "message_text": 4000,  # a transcript or an answer
}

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
