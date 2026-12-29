# Verification matrix

What ran, where, on 2026-12-23. Labels as in `docs/TEST-PLAN.md`. A cell names the test that ran;
an empty cell means nothing of that kind ran. **automated** here means: the real receiver process
(`couchloom-castd`, test mode) with the real plugins from `media/` and `adapters/`, the adapters'
wire fakes, and this suite's fakes on a private `dbus-daemon`, in a private HOME and XDG folders,
on Linux (the TV box, Python 3.12.3, run as an ordinary user in private folders, nothing installed
or enabled) and, for the parts that need no bus, on macOS.

Results: `tests/e2e`: **55 passed** on the TV box (Linux) and 54 passed, 1 skipped (Linux only) on macOS,
with the log check after every test (no token, cookie, CSRF value, bridge token, Music Assistant
token or Immich key in the receiver's log, and `packaging/checks/privacy.py` finds nothing in it).
`integrations/tests`: 155 passed, `packaging/tests`: 225 passed (Linux; the Flatpak bundle's own tests run
in CI only).

The **rendered** and **emulator** columns belong to the TV, web and Android suites (`tv/`, `web/`,
`android/`); this suite ran none of those, so they are left to those suites' own matrices.

| Feature | automated | rendered | emulator | hardware | untested: needs |
|---|---|---|---|---|---|
| Pair a phone: code, matching confirmation number on phone and TV (T17), SPKI pin checked on every connection, 401 before pairing | `test_youtube` first path | | | | a real phone on the LAN |
| YouTube link at 734 s: one open, one seek to 734 after `playing`, observed time reported, VacuumTube via the bridge | `test_youtube` (adapters' `FakeBridge`) | | | | real VacuumTube and bridge on the TV |
| Retry with the same `command_id` is the same command | `test_youtube`, `test_guest_interruption` | | | | |
| Pause from the phone reaches the player | `test_youtube` | | | | |
| Phone remote keys: the 7 allowed keys through `org.bigscreen.Remote.Navigation.Press`, never raw CEC; `KEY_POWER` 400; guest 403 | `test_youtube`, `test_room_controls` (private-bus `FakeRemote`) | | | | Couchloom Remote with the Navigation patch on the TV (UPSTREAM.md) |
| Wake: `PowerOn` + `MakeActiveSource` only when needed, then a no-op; needs the permission and a connected Remote | `test_room_controls` | | | | real CEC: TV in standby, other HDMI input selected |
| Guest joins from Safari, asks over playing media, T05 and P24 show one request, owner queues; Glance "Added to queue by Jules" | `test_guest_interruption` | | | | a second real phone |
| Cancel racing the owner's answer: one outcome; second answer refused; unanswered request expires | `test_guest_interruption` | | | | |
| Ambiguous film (The Crossing 1961/2023) → T08 → Stremio opens details of the choice, no play, no seek | `test_film_music` | | | | Stremio on the TV |
| Exact episode; unknown title gives a problem with alternatives | `test_film_music` | | | | |
| Music (Apple Music, YouTube Music, Spotify) through Music Assistant, this room, one command, shown in Couchside | `test_film_music`, `test_routing` | | | | a real Music Assistant |
| Music it cannot play exactly: a Couchside search, nothing plays by itself | `test_routing` | | | | a real Music Assistant without that account |
| The right app, closed, missing, without its hook, or not starting; the reason on the phone | `test_routing` | | | | the real apps and bridge |
| Music without its screen: said, and shown again without a second play | `test_routing` | | | | |
| Music Assistant connected from a terminal (`couchloom-cast-connect`) | `test_routing` | | | | a real token |
| A phone's screen: one window, turned, measured, ended; sound asked for on a TV without an output | `test_streams_mirror` (aiortc sender, stand-in window) | | | | a real phone, Wi-Fi and TV: `docs/DEVICE-TESTS.md` |
| A 20:9 phone on its side fills the screen; turned, and with the setting off, the whole picture; one window | `test_streams_mirror` (aiortc sender, stand-in window) | | | | the same on a real TV: `docs/DEVICE-TESTS.md` V15 |
| The phone's control connection breaks off while its picture comes: the mirror goes on and the next one takes it over; closed by the phone: it ends | `test_streams_mirror` (aiortc sender) | | | | a real phone on Wi-Fi |
| Photos: one asset, a nine-item album from photo four, zero Immich writes on the wire | `test_photos` | | | | a real Immich server |
| Transfer cancelled at 42% leaves no file | `test_photos` | | | | |
| Skip starts the next item and Stop leaves it waiting, for a cast that was interrupted and one that was queued | `test_queue` (direct player, stand-in mpv) | | | | the same from a real phone |
| A shared photo stays `playing` with stop only, and the phone stops it | `test_photos` (stand-in mpv) | | | | the picture full screen on the TV |
| Direct mp4 and HLS go to the direct player (mpv stand-in) | `test_streams_mirror` | | | | real mpv output on the TV screen |
| Honest problems: sign-in page, gone file, local and rebinding addresses, DRM; current show survives; invalid URL | `test_streams_mirror` | | | | |
| AirPlay availability is honest (UxPlay unavailable) | `test_streams_mirror` | | | | |
| Casts with sound over a film nobody cast: the bridge has it let go first; a phone that has to ask, a guest and open AirPlay wait for the TV; keep paused or resume, also after a crash; older bridges | `test_take_the_sound` (private-bus `FakeBridge`) | | | | a soundbar with a Dolby film (docs/DEVICE-TESTS.md, T01-T11) |
| AirPlay with a stand-in `uxplay`: the PIN on the TV, mirroring as T12, Stop, music as what plays, a cast in between, changing access | `test_airplay` | | | | an iPhone, iPad or Mac: PIN entry, mirroring with sound, music, a YouTube video |
| Home Assistant: redacted `cast` view, no updates from progress alone, control only when allowed, stop works | `test_room_controls`; bridge and HA worktrees' own suites (UPSTREAM.md) | | | | a real Home Assistant with the patched integration |
| Private session: Home Assistant sees nothing identifying | `test_room_controls` | | | | |
| History: off by default, deletable; revoked device gets 401 | `test_room_controls` | | | | |
| Certificate renewal keeps the pin; a new identity makes the old pin fail | `test_room_controls` | | | | |
| Safari through a TLS reverse proxy: forwarded `Host`, `X-Forwarded-Proto https`, `X-Forwarded-For`; a foreign origin and a missing CSRF header are refused | `test_proxy_and_socket` with `harness/proxy.py` (a Python stand-in that forwards as `packaging/caddy/Caddyfile.example` does) | | | | **Caddy itself**: see below |
| `ui.sock` 0600 in a 0700 folder; same user gets owner rights; SO_PEERCRED reports this user | `test_proxy_and_socket` (Linux) | | | | **another user refused**: a second account |
| mDNS advertisement `_couchloom-cast._tcp` | | | | | the LAN: see below (all tests run with `--no-mdns`) |
| Focus restore of the previous app when a TV surface closes | integrations unit and component tests of the helper only | | | | the receiver does not call the helper yet (integrations/README.md) |
| Install, uninstall, doctor, privacy check | `packaging/tests` (stub `systemctl`, private HOME) | | | | a real `systemctl --user` session on the TV |
| KDE Bigscreen UI at `ef7d939b…` in a private prefix | `packaging/bigscreen-ui/build-private-prefix.sh` on the TV box: two builds in different folders gave identical bytes (78 files); `qml6` offscreen loaded the module's `qmldir` and plugin from the private prefix (strace) | | | | |
| The assistant from a phone (added 2026-12-29): speech and typed text, answer only to the phone that asked, one turn for the TV, permissions off until granted and withdrawn mid-turn, broken connections, nothing kept or logged | `test_voice` (private-bus `FakeAssist`); by hand on macOS also the real `plasma-assist-voice` (its `feat/voice`, b78922e) with its fake Home Assistant: every `voice/flows` fixture | | | | a real phone, microphone and Home Assistant: A01-A11 in `docs/DEVICE-TESTS.md` |

## Needs the owner (exact steps)

Run each only on purpose; they touch the real TV, LAN or accounts.

1. **Caddy reverse proxy.** Downloading a Caddy release to the TV box was not permitted for this
   work. With Caddy installed by the owner: copy `packaging/caddy/Caddyfile.example`, replace
   `cast.home.example` with the real name, `caddy run --config Caddyfile`; on the TV set Settings →
   browser address to `https://<name>`; open it in Safari, pair, cast a YouTube link; then
   `couchloom-cast-doctor` must say the certificate is valid. Renewal: `caddy` renews by itself;
   check `journalctl -u caddy` near expiry, and the doctor warns 14 days before.
2. **mDNS.** With the receiver running normally (no `--no-mdns`): `avahi-browse -rt
   _couchloom-cast._tcp` on the TV lists it with `tv_id`, `name`, `protocol=1`, `fp` and nothing
   secret; the Android app finds it without typing an address.
3. **Another user on `ui.sock`.** As a second local account: `python3 -c "import socket;
   s=socket.socket(socket.AF_UNIX); s.connect('/run/user/<owner uid>/couchloom-cast/ui.sock')"`
   must fail with permission denied (the 0700 folder); if the folder is opened up on purpose, the
   receiver's log says "Refused a local UI client of another user".
4. **CEC and HDMI.** TV in standby: wake from the phone; the TV turns on and selects this input.
   Again with the TV on another input: it switches. With the TV already on this input: nothing is
   sent (Couchloom Remote's log). Volume from the phone moves in steps only.
5. **Home Assistant.** Install the bridge and HA worktrees' changes (UPSTREAM.md), restart the
   bridge after the receiver: the Couchloom Cast sensor shows the state and title, the stop button
   stops, nothing appears for a private session.
6. **Real VacuumTube, Stremio, mpv, Immich, Music Assistant.** The first path with a real YouTube
   link at `?t=734`; a film title; an album; a music link.
7. **Phones.** Pair a real Android phone and an iPhone (Safari through the proxy); a guest from a
   second phone.
