# Test plan

Levels, and what each may claim. Every result in the final report is labelled with one of these.

| Label | Meaning |
|---|---|
| `automated` | Runs in CI with fakes and fixtures, in one of the three levels below. |
| `rendered` | A real screen rendered offscreen from a fixture and captured (TV: Qt offscreen at 1920×1080; web: headless browser at 390×844@3x; Android: JVM screenshot tests). |
| `emulator` | Ran on an Android emulator or iOS simulator. |
| `hardware` | Ran on the real television or a real phone. Says which. |
| `untested` | Written but not run for lack of hardware, credentials or an owner account. Says what is needed. |

Rules: never touch the live TV session, its bus, its services or its config; tests on the TV box
use a private `HOME`, private `XDG_*`, `dbus-run-session` and the offscreen platform. Fixtures hold
no real credentials or private media. Fakes of VacuumTube, Stremio TV, Couchside, Music Assistant,
Immich, Couchloom Remote and Home Assistant speak the real wire formats from the suite docs.

## Automated levels

Every part has its tests in `tests/unit`, `tests/component` and `tests/integration` (rules in
`AGENTS.md`). CI runs each level as its own job and gates 100% combined line coverage over every
shipped source file (`docs/COVERAGE.md`).

| Part | unit | component | integration |
|---|---|---|---|
| protocol | types, validators | fixture folders, schema export | (through every other part) |
| receiver | config, views, pairing and guest rules, principals, fetcher rules, fakes, the update block from the updater's `state.json` and the request after a start-up, the browser address and proxy rules; the assistant from a phone: the audio rate, seen command ids and conversations | the receiver in process: real listeners on loopback, private bus, faked ports; `update.request`/`update.status` and the `update` event over the UI socket; browser access and its test through a stand-in HTTPS proxy with each fault (another site, bad certificates, lost headers, cookies or WebSocket); the assistant from a phone (`test_voice.py`): both listeners, every refusal and limit, isolation of two phones, withdrawal and removal in each state, broken sockets, nothing said in the log | the real `couchloom-castd` process: start, signals, pairing, revocation; a proxy on the LAN port with and without its secret |
| media | sniffing, slideshow, netguard rules, Immich/Music Assistant/mirror/mpv mapping | transfers, private files, the filtering proxy, mpv over its IPC socket with a stub binary, Immich and Music Assistant over loopback, WebRTC mirroring (aiortc loopback: turning, stalling, dying and hanging windows, a phone that vanishes, sound with a stand-in output), AirPlay with a stub `uxplay` (that ends, hangs, never gets ready or loses its name), a fake Avahi and a fake screen saver on a private bus, its log on a stand-in journal socket | the real mpv (`--vo=null --ao=null`) and ffmpeg through the proxy |
| adapters | resolvers, link parsing, the ledger, every adapter rule on in-memory stand-ins | adapters against the wire-level fakes on a private bus; the bridge link; the shipped fakes | `tools/try_open.py` as its own process with the real plugins |
| integrations | redaction, settings, notices, refusals | Remote, Home Assistant, Glance and focus on private buses; Assist's stream and descriptors, with every flow it shares with plasma-assist | the real `couchloom-castd` with the plugin from its entry point |
| packaging | privacy rules, doctor rules, the Flatpak's lock-to-sources rules (`pydeps.py`), the updater's rules and whole runs with stand-ins (versions, checksums, never older, waiting while busy, Update now, a second run, trying again after a start-up) | install/uninstall (per user and `--flatpak`, with the updater's units) and `get.sh` with stub `systemctl`, `flatpak` and `curl`; `stop-receiver.sh` against real processes in a stand-in `/proc`; `release-files.sh` with a pip that downloads nothing; the updater against a stand-in UI socket, GitHub as a loopback HTTPS site and as a process; the doctor against stand-ins and a loopback TLS site; `pydeps.py` against a stub PyPI; the UxPlay bump with a stand-in `gh` | the doctor and the privacy check against the real `couchloom-castd`; Update now from the TV's socket through the real receiver to the updater and back; the flatpak job: the built bundle installed into a private user installation (castd `--version`, imports and plugins, QML modules offscreen, the receiver in fixture mode on its socket and over HTTP, the TV app offscreen, the doctor inside and on the host, the bundled mpv (a file, and mirrored pictures in two sizes), `couchloom-cast-connect`, metainfo and desktop entry validation, the updater and its units inside, Update now from the sandboxed receiver into the host-visible folder, the updater's `flatpak info` and `install --bundle --or-update` with a bundle of a newer commit of the installed app, and the receiver's unit under the CI machine's `systemd --user`: the unit of 0.3.0 leaving its receiver behind, the update from it, restart, stop and a hung receiver) |
| tv | formats, snapshot, images, fixture, the model on an in-memory backend | the model against a fake receiver socket; the app offscreen on KDE Bigscreen UI (T16's update rows: wording, Update now, the question while something plays, the 1080p picture; T23–T26 browser access; how AirPlay does; T12: the remote's keys with the controls shown and hidden, turning, a silent phone, a lost receiver, Home, AirPlay); `python -m couchloom_cast_tv` | the model and app against the real `couchloom-castd` |
| web, Shortcut | core logic, router, screens in a DOM shim (happy-dom), the generator | the app against the mock receiver over loopback HTTP and WebSocket, the service worker, the generator as a program | the app against the real `couchloom-castd` |
| all | | | `tests/e2e`: acceptance scenarios 1–6, below |

The Playwright WebKit suites (`web/tests/browser`, `web/tests/receiver`) are run by hand for the
`rendered` label and accessibility checks; they are not a CI level.

`tests/interop` is run by hand too (`sh tests/interop/run.sh`, Docker): screen mirroring with a
real libwebrtc sender (Playwright's Chromium) against the real `couchloom-castd`, signalling as the
Android app does (offer, trickled host candidates, end of candidates) over the native events
socket. The receiver's own mirror window feeds a recording `mpv` (`tests/e2e/harness/screen.py`), which
proves that whole pictures arrive, that a landscape start stays landscape, that turning the phone
mid-stream changes the picture inside the same window with its shape kept, and that motion after a
still screen is smooth at once. It is not a CI level because it needs a browser build; the aiortc
loopback tests in `media/tests/component` and `tests/e2e/test_streams_mirror.py` cover the same code in
CI. `tests/interop/bench_mirror.py` measures (rates, gaps, sound against picture, a bad link) and is not
a test: its numbers are in `media/README.md`, with the machine they came from.

## Acceptance scenarios

Acceptance scenarios (brief, "Acceptance tests") map to `tests/e2e/`:

1. `test_youtube.py`: 734 s link → one open, seek to 12:14 only after the right video id is ready, reported time is the observed one; missing default player; other room; live without seek; direct video T06.
2. `test_guest_interruption.py`: Alex/Alpine Light, Jules/Coast by Rail, T05 ⇄ P24 same request, queue order Violet Hour, Coast by Rail, Into the blue; races of approve vs cancel, restart, expiry, duplicate; never a second cast.
3. `test_film_music.py`: The Crossing 1961/2023 → T08 → details, no autoplay; exact episode; unknown title; Apple Music and YouTube Music through Music Assistant, right room, one command, provider down. `test_routing.py`: IMDb to Stremio TV's details; Spotify played once and shown in Couchside, or a Couchside search without a Spotify account; YouTube Music to Couchside and YouTube to VacuumTube; an app that is closed, missing, without its hook or does not start; Music Assistant away; music without its screen, shown again without playing twice; the same command twice; links never in the log; `couchloom-cast-connect` as a process.
4. `test_photos.py`: one asset only; nine-item album from photo four; video six; live album without reordering; zero Immich writes on the wire; transfer canceled at 42% leaves no file.
5. `test_streams_mirror.py`: playable page, playlist, sign-in page, invalid URL, expired media; current show survives; AirPlay availability honest; a phone's screen over WebRTC to the TV's one window, beside AirPlay's watch, which never takes it for a fault: capabilities, sound asked for on a TV without an output (said, and the picture goes on), turned, measured from the phone and the TV, ended. A capture the person refuses never reaches the receiver: that is the phone's (couchloom-cast-android). `test_airplay.py`: with a stand-in `uxplay`, the PIN on the TV, mirroring and Stop, music and a cast in its place, changing access while a phone is connected, a crash and the log, the screen saver and Home.
6. `test_room_controls.py`: trusted interruption, guest denial, scoped sessions, history deletion, private playback, CEC disconnected, HDMI select, Home Assistant updates, credentials revoked mid-session, certificate renewal, identity change.
7. UI: screenshots against T01–T20 and P01–P24; D-pad/OK/Back walk of every TV route; accessibility checks.
8. `test_take_the_sound.py`: a film that holds the sound output and casts with sound over it: it lets go first, nothing happens before the TV allows a phone that has to ask, keep paused or resume, also when the receiver is killed; bridges from before.
9. `test_voice.py`: the assistant from a phone (CONTRACT section 17): every flow of `protocol` fixtures `voice/flows` over the pinned listener, the real plugin and a fake Assist on a private bus; who may not; a second phone learns nothing; the connection or the assistant goes away; a full start buffer at once and live audio after it; a restart remembers nothing and nothing is on disk.
