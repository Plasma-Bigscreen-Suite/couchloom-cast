"""Ports: the small interfaces the receiver core calls and the adapters implement.

The receiver (receiver/) depends only on this module, never on adapters/, media/ or
integrations/ directly. Those packages register implementations through the entry point group
``couchloom_cast.plugins`` (a callable ``register(registry: Registry) -> None``).

Units: seconds (float) for time, 0..1 for volume, timezone-aware UTC datetimes for instants.
Every method is cancellable and must bound its own waiting; none may raise for an ordinary
failure: return the result type with ``ok=False`` and a code from ``PROBLEM_CODES``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

MEDIA_TYPES = (
    "youtube_video",
    "youtube_playlist",
    "youtube_live",
    "movie",
    "series",
    "episode",
    "music_track",
    "music_album",
    "music_playlist",
    "music_search",  # added 2026-12-23: a search shown in the music app, never played
    "immich_assets",
    "immich_album",
    "file",
    "stream",
    "webpage",
    "mirror",
)

STATUSES = (
    "queued",
    "awaiting_approval",
    "opening",
    "ready",
    "playing",
    "paused",
    "ended",
    "declined",
    "expired",
    "canceled",
    "failed",
)
TERMINAL_STATUSES = ("ended", "declined", "expired", "canceled", "failed")

# How usable a player is right now (added 2026-12-23). Only ready and launchable players are ever a
# default: ready answers now, launchable is closed (or still starting) but can be opened and
# controlled, unreachable should answer and does not (temporary), uncontrollable is installed
# without a working control hook or connection, missing is not installed.
AVAILABILITIES = ("ready", "launchable", "unreachable", "uncontrollable", "missing")
USABLE = ("ready", "launchable")

# What an app was observed to show, and how far a command has come (added 2026-12-23).
SHOWN = ("item", "search", "now_playing", "app")
PHASES = ("resolving", "opening_app", "searching", "shown", "playing")

CAPABILITIES = ("play", "pause", "seek", "stop", "next", "previous", "captions", "shuffle", "repeat")
VOLUME_MODES = ("absolute", "step", "none")

PROBLEM_CODES = (
    "sign_in_required",
    "drm",
    "unsupported_media",
    "expired",
    "invalid_url",
    "blocked_address",
    "no_match",
    "provider_unavailable",
    "player_missing",
    "player_unreachable",
    "not_ready",
    "timeout",
    "wrong_item",
    "unsupported",
    "no_space",
    "too_large",
    "canceled",
    "internal",
)


@dataclass(frozen=True, slots=True)
class Media:
    """What is to be shown. ``ref`` is typed per ``type`` and safe to persist."""

    type: str
    ref: Mapping[str, Any]
    title: str | None = None
    subtitle: str | None = None
    source: str | None = None
    artwork_url: str | None = None  # upstream URL; the receiver proxies it as /api/v1/art/<opaque>
    duration: float | None = None
    live: bool = False


@dataclass(frozen=True, slots=True)
class Problem:
    code: str
    message: str
    alternatives: Sequence[str] = ()  # e.g. ("find_in_stremio", "mirror", "choose_player")


@dataclass(frozen=True, slots=True)
class Candidate:
    media: Media
    start_time: float | None = None  # only from the link or a verified saved position
    start_time_source: str | None = None  # "link" | "saved" | None
    player_ids: Sequence[str] = ()  # compatible players, best first
    notes: Sequence[str] = ()


@dataclass(frozen=True, slots=True)
class Resolution:
    candidates: Sequence[Candidate] = ()
    ambiguous: bool = False  # more than one candidate and a person must choose (T08)
    problem: Problem | None = None


@dataclass(frozen=True, slots=True)
class Availability:
    """Added 2026-12-23. ``note`` says why in plain words; ``code`` is the problem code to report
    when a person's cast cannot be opened because of it."""

    state: str  # one of AVAILABILITIES
    note: str | None = None
    code: str = "player_unreachable"

    @property
    def usable(self) -> bool:
        return self.state in USABLE


@dataclass(frozen=True, slots=True)
class PlayerInfo:
    id: str  # "vacuumtube" | "stremio" | "couchside" | "direct" | "immich_viewer" | "browser" | ...
    name: str
    installed: bool
    reachable: bool
    media_types: Sequence[str]
    verified_playback: bool = True  # False: it can only open a page (P23 "page opener")
    note: str | None = None  # why it is missing or limited, in plain words
    # Added 2026-12-23. None: derived from ``installed`` and ``reachable`` (an older adapter).
    availability: Availability | None = None
    # Media types whose availability differs (Couchside searches without Music Assistant being
    # connected here, but plays only with it).
    per_type: Mapping[str, Availability] = field(default_factory=dict)

    def available(self, media_type: str | None = None) -> Availability:
        """How usable this player is, for ``media_type`` when one is given."""
        found = self.per_type.get(media_type) if media_type else None
        found = found or self.availability
        if found is not None:
            return found
        if not self.installed:
            return Availability("missing", self.note, "player_missing")
        return Availability("ready" if self.reachable else "unreachable", self.note)


@dataclass(frozen=True, slots=True)
class Volume:
    mode: str = "none"
    level: float | None = None
    muted: bool | None = None
    target: str | None = None


@dataclass(frozen=True, slots=True)
class PlaybackState:
    """What the adapter observed. ``item_key`` identifies the content actually in the player."""

    status: str  # one of STATUSES the adapter can observe: opening, ready, playing, paused, ended, failed
    item_key: str | None  # e.g. the real YouTube video id; compared with the request before seek/report
    position: float | None = None
    position_at: datetime | None = None
    duration: float | None = None
    rate: float = 1.0
    live: bool = False
    capabilities: Sequence[str] = ()
    volume: Volume = field(default_factory=Volume)
    title: str | None = None
    subtitle: str | None = None
    artwork_url: str | None = None
    problem: Problem | None = None


@dataclass(frozen=True, slots=True)
class OpenRequest:
    command_id: str  # reuse as the adapter's idempotency key: the same id never opens twice
    media: Media
    start_time: float | None = None
    # None (or ""): this TV's own music destination (the Music Assistant player configured for this
    # TV, by default its Sendspin player). A name is set only when a request targets a specifically
    # configured destination; the receiver never passes the TV's display name here (2026-12-21).
    room: str | None = None
    local_path: Path | None = None  # for type "file": the managed temporary file


@dataclass(frozen=True, slots=True)
class OpenResult:
    ok: bool
    status: str = "failed"  # "opening" | "ready" | "playing" | "failed"
    item_key: str | None = None
    problem: Problem | None = None
    uncertain: bool = False  # the adapter does not know whether the app acted; reconcile, do not resend
    # Added 2026-12-23. What the adapter observed on the TV: one of SHOWN, or None when it saw
    # nothing yet (the open was accepted only).
    shown: str | None = None
    # Added 2026-12-23. Playback started and the app's own screen is not open yet: the receiver
    # calls ``AppScreen.show`` next, and again when a person retries. Never another play.
    show_next: bool = False


@dataclass(frozen=True, slots=True)
class ControlResult:
    ok: bool
    problem: Problem | None = None


StateListener = Callable[[str, PlaybackState | None], None]  # (player_id, state)


@runtime_checkable
class PlayerAdapter(Protocol):
    id: str

    async def info(self) -> PlayerInfo: ...
    async def open(self, request: OpenRequest) -> OpenResult: ...
    async def control(
        self, action: str, value: float | bool | str | None, item_key: str | None
    ) -> ControlResult:
        """``action`` is a capability, or volume_set/volume_up/volume_down/mute/unmute.

        Must fail with ``wrong_item`` when ``item_key`` is given and is not what is playing.
        """
        ...

    async def state(self) -> PlaybackState | None: ...
    def subscribe(self, listener: StateListener) -> Callable[[], None]: ...
    async def focus(self) -> ControlResult: ...
    async def close(self) -> None: ...


@runtime_checkable
class OwnSound(Protocol):
    """Optional extra of a ``PlayerAdapter`` (added 2026-12-23): the receiver runs this player itself,
    so nothing else frees the sound output for it. The TV's other apps take the screen, and with it
    the sound, from the app before them."""

    makes_sound: bool


@runtime_checkable
class AppScreen(Protocol):
    """Optional extra of a ``PlayerAdapter`` (added 2026-12-23): bring the app's screen for what
    already plays to the front. UI only: it never starts, repeats or changes playback."""

    async def show(self) -> ControlResult: ...


@runtime_checkable
class LinkLabel(Protocol):
    """Optional extra of a ``Resolver`` (added 2026-12-23): what a link is, for the log. A fixed
    service name and kind ("spotify track"), never anything taken from the link."""

    def label(self, url: str) -> str: ...


@runtime_checkable
class Resolver(Protocol):
    """Turns one input into candidates. Never starts playback, never focuses an app."""

    id: str

    def claims(self, url: str) -> bool: ...
    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        """``room`` as in ``OpenRequest.room``: None means this TV's own destination."""
        ...


@dataclass(frozen=True, slots=True)
class FetchResult:
    ok: bool
    status: int = 0
    content_type: str | None = None
    final_url: str | None = None
    body: bytes = b""
    problem: Problem | None = None


@runtime_checkable
class SafeFetcher(Protocol):
    """The only way a resolver or the direct player may reach the network.

    Refuses loopback, link-local, private and otherwise non-public addresses (after DNS, on
    every redirect, pinning the connection to the checked address), non-HTTP(S) schemes,
    credentials in URLs, and bodies over ``max_bytes``. Owner-configured local services are
    reached through their own scoped adapter, never through this.
    """

    async def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        max_bytes: int = 1_048_576,
        headers: Mapping[str, str] | None = None,
        truncate: bool = False,  # added: return the first max_bytes instead of failing too_large
    ) -> FetchResult: ...
    async def check(self, url: str) -> Problem | None: ...


@dataclass(frozen=True, slots=True)
class PhotoItem:
    asset_id: str
    kind: str  # "photo" | "video"
    duration: float | None = None
    location: str | None = None
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True, slots=True)
class PhotoAlbum:
    id: str
    title: str
    count: int


@runtime_checkable
class PhotoSource(Protocol):
    """Read-only by construction: the interface has no method that writes, and the
    implementation's HTTP layer must refuse every verb but GET (and the documented read-only
    POST searches), which the network tests assert."""

    async def status(self) -> ControlResult: ...
    async def albums(self) -> Sequence[PhotoAlbum]: ...
    async def album_items(self, album_id: str) -> Sequence[PhotoItem]: ...
    async def items(self, asset_ids: Sequence[str]) -> Sequence[PhotoItem]: ...
    async def thumbnail(self, asset_id: str) -> tuple[bytes, str] | None: ...
    async def original(self, asset_id: str) -> AsyncIterator[bytes]: ...


@dataclass(frozen=True, slots=True)
class TransferInfo:
    transfer_id: str
    name: str
    size: int
    received: int
    state: str  # receiving | validating | ready | failed | canceled
    mime: str | None = None
    path: Path | None = None
    problem: Problem | None = None


@runtime_checkable
class TransferStore(Protocol):
    async def create(self, owner: str, name: str, size: int, mime: str | None) -> TransferInfo: ...
    async def write(self, transfer_id: str, offset: int, data: bytes) -> TransferInfo: ...
    async def finish(self, transfer_id: str) -> TransferInfo: ...  # validates the real content
    async def cancel(self, transfer_id: str) -> None: ...
    async def release(self, transfer_id: str) -> None: ...  # playback/queue no longer needs it
    async def cleanup(self, *, startup: bool = False) -> int: ...  # returns files removed
    async def get(self, transfer_id: str) -> TransferInfo | None: ...


@runtime_checkable
class TransferLifetimes(Protocol):
    """Optional extra of a ``TransferStore`` (added 2026-12-21). The receiver calls these when
    present; either may be a plain or an ``async`` method."""

    def end_owner(self, owner: str) -> Any: ...  # the session ended: drop everything it sent
    def extend(self, transfer_id: str, seconds: float) -> Any: ...  # a queued file must outlive its lifetime


@dataclass(frozen=True, slots=True)
class RoomState:
    cec_connected: bool = False
    tv_power: str = "unknown"  # on | standby | unknown
    active_source: bool = False
    volume: Volume = field(default_factory=Volume)


@runtime_checkable
class RoomControl(Protocol):
    """Couchloom Remote (org.bigscreen.Remote). Wake only when asked by the core, which has
    already checked approval, permission and the TV setting."""

    async def state(self) -> RoomState: ...
    async def wake_and_select(self) -> ControlResult: ...  # bounded retries; no-op when already on and active
    async def power_off(self) -> ControlResult: ...
    async def volume(self, action: str, value: float | None = None) -> ControlResult: ...
    async def key(self, key: str) -> ControlResult: ...  # closed list: up down left right ok back home
    async def text(self, text: str) -> ControlResult: ...  # only with a focused, authorized text field
    async def text_entry_active(self) -> bool: ...


@runtime_checkable
class MirrorReceiver(Protocol):
    async def start(
        self,
        mirror_id: str,
        send_signal: Callable[[dict], Awaitable[None]],
        *,
        audio: bool = False,  # added 2026-12-23: the phone wants its sound played too
        profile: str | None = None,  # added 2026-12-23: for the log; unknown values are fine
        # Also `sound_ahead: float`, added 2026-12-25: given only when the phone sent it, which it does
        # only if `capabilities()` says `sound_ahead`.
    ) -> ControlResult: ...
    async def signal(self, mirror_id: str, message: dict) -> None: ...
    async def stop(self, mirror_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class MirrorState:
    """Added 2026-12-21."""

    mirror_id: str
    state: str  # connecting | live | ended | failed
    width: int | None = None
    height: int | None = None
    audio: str = "off"  # off | playing | unavailable (changed 2026-12-23; was none | unsupported)
    problem: Problem | None = None
    stalled: bool = False  # added 2026-12-23: live, and nothing at all has come from the phone for seconds
    window: int = 0  # added 2026-12-23: how many picture windows have shown a picture so far


@runtime_checkable
class MirrorStateSource(Protocol):
    """Optional extra of a ``MirrorReceiver`` (added 2026-12-21). When present the receiver
    subscribes at start; ``send_signal({"state": ...})`` keeps working as well."""

    def state(self, mirror_id: str) -> MirrorState | None: ...
    def subscribe(self, listener: Callable[[MirrorState], None]) -> Callable[[], None]: ...


@runtime_checkable
class MirrorDetails(Protocol):
    """Optional extra of a ``MirrorReceiver`` (added 2026-12-23)."""

    def capabilities(self) -> Mapping[str, Any] | None: ...  # ``capabilities.mirror``; None: cannot mirror
    async def stats(self, mirror_id: str) -> Mapping[str, Any] | None: ...  # None: no such session


@runtime_checkable
class MirrorFill(Protocol):
    """Optional extra of a ``MirrorReceiver`` (added 2026-12-27): the setting ``mirror.fill_landscape``,
    given at start and at every change. A mirror that is running follows."""

    def fill_landscape(self, on: bool) -> None: ...


@runtime_checkable
class SlideshowSession(Protocol):
    """The ``immich_viewer`` adapter's slideshow (added 2026-12-21)."""

    listeners: list[Callable[[Any], None]]  # called with the session after every change

    def snapshot(self) -> Mapping[str, Any]: ...  # the contract ``photos`` block without ``thumb``


@runtime_checkable
class SlideshowPlayer(Protocol):
    """Optional extra of the ``immich_viewer`` player (added 2026-12-21). When present the
    adapter keeps the slideshow (clock, order, live album) and the receiver mirrors
    ``session.snapshot()`` into the ``photos`` block; ``control`` takes next, previous, goto
    (value = index), play, pause and stop; options go through ``set_options``."""

    session: SlideshowSession | None
    on_session: list[Callable[[SlideshowSession | None], None]]

    def set_options(self, **options: Any) -> ControlResult: ...


@runtime_checkable
class SurfaceCoordinator(Protocol):
    """Focus guard and restore around the TV app's decision surfaces (added 2026-12-21;
    ``integrations/README.md``). The receiver awaits ``opening(kind)`` before it emits the
    ``surface`` event that opens a surface, keeps one ticket per open surface, and after the
    closing event calls ``closed(ticket, restore_focus=...)``: True only when the last surface of
    a stack closes without starting something (the stack's first ticket, which remembers the app
    that was in front, is closed last); False after Play now, a chosen match or a recovery that
    opens something. When the TV app disconnects with surfaces open, every ticket is closed and
    the first restores the focus; at shutdown ``close_all()`` ends the guards without moving it."""

    async def opening(self, surface: str) -> Any: ...  # a ticket; kinds as in SURFACES
    async def closed(self, ticket: Any, *, restore_focus: bool = True) -> None: ...
    async def close_all(self) -> None: ...


@dataclass(frozen=True, slots=True)
class SoundHold:
    """What ``SoundOutput.take`` got (added 2026-12-23)."""

    hold_id: str  # the bridge's interruption
    output: str  # one of SOUND_OUTPUTS: free, busy (still held after the wait) or unknown
    apps: tuple[str, ...] = ()  # the apps that did not say they let go, by name
    options: bool = True  # False: a bridge from before `End` could say whether anything resumes
    left_paused: bool = False  # what it paused was paused again by command: nothing resumes it


@runtime_checkable
class SoundOutput(Protocol):
    """The TV's sound output, which one app may have to itself (added 2026-12-23, CONTRACT section 15).

    The receiver awaits ``take`` before a cast opens sound, and calls ``release`` with what it got
    after that cast's own output is closed. ``resume``: whether what was paused may go on; the value at
    ``take`` holds when the receiver crashes. None from ``take``: there is no bridge to ask."""

    async def playing(self) -> Sequence[str]: ...  # names of the apps that play now, films first
    async def take(self, *, resume: bool) -> SoundHold | None: ...
    async def release(self, hold: SoundHold, *, resume: bool) -> None: ...


@dataclass(frozen=True, slots=True)
class AssistState:
    """What the TV's assistant takes from a phone now (added 2026-12-29, CONTRACT section 17)."""

    reason: str | None = "not_installed"  # one of ASSIST_UNAVAILABLE, or None: it takes requests
    audio: bool = False
    text: bool = False
    destinations: tuple[str, ...] = ()  # of ASSIST_DESTINATIONS
    busy: bool = False
    live_transcription: bool = False
    listen_seconds: float = 15.0
    hold_seconds: float = 30.0
    reply_seconds: float = 30.0  # how long an answer to a question back is expected
    conversation_seconds: float = 300.0
    instance: str | None = None  # another one: the assistant restarted, its conversations may be gone


@dataclass(frozen=True, slots=True)
class AssistRequest:
    """One turn. Its text and conversation are private: they are not in the ``repr``."""

    source: str  # one of ASSIST_SOURCES
    destination: str
    label: str  # the device's name, for the TV
    mode: str | None = None  # one of ASSIST_MODES, for phone_microphone
    text: str | None = field(default=None, repr=False)
    conversation_id: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class AssistRefused:
    reason: str  # one of the reasons in ASSIST_ERRORS
    action_may_have_run: bool = False


@runtime_checkable
class AssistTurn(Protocol):
    """A running turn. ``receive`` gives what the assistant says (its own objects, with
    ``conversation_id``; the receiver decides what a phone sees), then None when it is gone.
    ``cancel`` takes effect at once and does not wait. ``close`` without ``cancel`` lets a turn whose
    audio has ended run on."""

    async def audio(self, data: bytes) -> bool: ...  # False: the assistant did not take it in time
    def end(self) -> None: ...
    async def receive(self) -> Mapping[str, Any] | None: ...
    def cancel(self) -> None: ...
    async def close(self) -> None: ...


@runtime_checkable
class Assistant(Protocol):
    """The TV's assistant (added 2026-12-29). ``state`` is what was last seen; listeners hear changes."""

    def state(self) -> AssistState: ...
    def subscribe(self, listener: Callable[[AssistState], None]) -> Callable[[], None]: ...
    async def refresh(self) -> None: ...
    async def open(self, request: AssistRequest) -> AssistTurn | AssistRefused: ...


@dataclass(frozen=True, slots=True)
class ServiceStatus:
    id: str  # immich | music_assistant | home_assistant | airplay
    name: str
    state: str  # connected | off | error | not_configured | unsupported
    detail: str | None = None  # never a credential


@runtime_checkable
class Connection(Protocol):
    id: str

    async def status(self) -> ServiceStatus: ...
    async def test(self) -> ServiceStatus: ...
    async def configure(self, values: Mapping[str, str]) -> ServiceStatus: ...
    async def disconnect(self) -> ServiceStatus: ...
    def describe(
        self,
    ) -> Mapping[str, Any]: ...  # field list for the setup form; secrets marked, never echoed


@dataclass(frozen=True, slots=True)
class AirPlaySession:
    """What an iPhone, iPad or Mac sends to the TV now (added 2026-12-23)."""

    session_id: str
    kind: str  # one of AIRPLAY_KINDS: screen (mirroring) | audio | video (an app handed over a stream)
    device: str | None = None  # the name the phone gives itself
    paused: bool = False
    title: str | None = None  # title to duration: audio only, when the app says them
    artist: str | None = None
    album: str | None = None
    artwork: bytes | None = None  # JPEG or PNG
    position: float | None = None
    duration: float | None = None


@dataclass(frozen=True, slots=True)
class AirPlayHealth:
    """How the AirPlay program has been doing since the receiver started (added 2026-12-23)."""

    version: str | None = None
    running_since: float | None = None  # epoch seconds, as the others; None while it does not run
    restarts: int = 0  # by itself after it ended or stopped working, not after a change of settings
    last_exit_at: float | None = None
    last_exit_reason: str | None = None  # one of AIRPLAY_REASONS
    last_exit_status: int | None = None  # negative: the signal that ended it


@dataclass(frozen=True, slots=True)
class AirPlayState:
    """Added 2026-12-23. ``reason`` is one of AIRPLAY_REASONS, or None when all is well or off."""

    available: bool  # the AirPlay program is there
    running: bool = False
    visible: bool = False  # phones can find the TV
    reason: str | None = None
    pin: str | None = None  # to show on the TV now
    session: AirPlaySession | None = None
    health: AirPlayHealth | None = None  # added 2026-12-23
    # added 2026-12-23: the name of a phone that is let in (past the PIN or password). It is there
    # before anything is shown or heard, so a phone that has to ask can be stopped in time.
    device: str | None = None


@runtime_checkable
class AirPlayReceiver(Protocol):
    """Optional extra of the ``airplay`` connection (added 2026-12-23). The receiver subscribes at
    start, then turns it on or off with ``configure``; the connection keeps the program running.

    Optional (added 2026-12-23; the receiver checks with getattr): ``checked_at``, when it last made
    sure that the program works (epoch seconds or None; a new time is not reported to listeners), and
    ``airplay_log()``, ``{"lines": [(epoch seconds, text)], "left_out": int}`` without private data."""

    bundled: bool  # part of this install (the Flatpak): AirPlay starts turned on

    def airplay_state(self) -> AirPlayState: ...
    def password_set(self) -> bool: ...
    def subscribe(self, listener: Callable[[AirPlayState], None]) -> Callable[[], None]: ...
    async def end_session(self) -> None: ...  # disconnects the phone; AirPlay stays on
    async def close(self) -> None: ...


@runtime_checkable
class SignInSource(Protocol):
    """Optional extra of a ``Connection`` (added 2026-12-23): connect with the sign-in another app on
    this TV has (``source``, "couchside" for Music Assistant). Like ``configure``: tried first, kept only
    when it works. A ``Problem`` when there is nothing to use; its message is shown on the TV, so it
    holds no path and no secret."""

    async def import_from(self, source: str) -> ServiceStatus | Problem: ...


@runtime_checkable
class StatePublisher(Protocol):
    """Home Assistant and similar: receives redacted snapshots (private sessions already removed)."""

    async def publish(self, snapshot: Mapping[str, Any]) -> None: ...


class Registry(Protocol):
    fetcher: SafeFetcher
    config_dir: Path
    state_dir: Path
    cache_dir: Path
    # Added 2026-12-21: the room name (the TV's name setting), as a callable; read it lazily,
    # because plugins are loaded before the receiver fills it in.
    tv_name: Callable[[], str] | str | None

    def add_player(self, adapter: PlayerAdapter) -> None: ...
    def add_resolver(
        self, resolver: Resolver, *, priority: int = 0
    ) -> None: ...  # higher first; music hosts before YouTube
    def set_photo_source(self, source: PhotoSource) -> None: ...
    def set_transfer_store(self, store: TransferStore) -> None: ...
    def set_room_control(self, room: RoomControl) -> None: ...
    def set_mirror_receiver(self, receiver: MirrorReceiver) -> None: ...
    def add_connection(self, connection: Connection) -> None: ...
    def add_publisher(self, publisher: StatePublisher) -> None: ...
    def set_fetcher(self, fetcher: SafeFetcher) -> None: ...
    # Optional (added 2026-12-21); the receiver offers it, plugins check with getattr first.
    def set_surface_coordinator(self, coordinator: SurfaceCoordinator) -> None: ...
    # Optional (added 2026-12-23), the same way.
    def set_sound_output(self, output: SoundOutput) -> None: ...
    # Optional (added 2026-12-29), the same way.
    def set_assistant(self, assistant: Assistant) -> None: ...
