# couchloom-media

Playback and photo services for Couchloom Cast: the safe fetcher's address rules, the filtering
proxy, the managed mpv player, the transfer store, the photo/slideshow session, the read-only
Immich source, Music Assistant, WebRTC screen mirroring and the optional AirPlay receiver.
Installed as the `couchloom_cast.plugins` entry point `media` (`couchloom_media.plugin:register`):
it sets the photo source, the transfer store and the mirror receiver, and adds the `immich`,
`music_assistant` and `airplay` connections. The `adapters` plugin builds on the same
`services(registry)`.

## Modules

| Module | What it does | Verified by |
|---|---|---|
| `netguard` | Address rules (`Policy`): only globally routable addresses; every answer of a lookup must be public (mixed answers refused); IPv4-mapped / 6to4 / Teredo unwrapped; numeric and octal IPv4 forms; no user info; IDN. `GuardedFetcher`: GET/HEAD only, redirects followed by hand (≤ 5) and re-checked per hop, the connection pinned to the checked address (no rebinding between check and connect), no cookies, no proxy environment, size caps, `truncate` for sniffing | Tests: SSRF table, rebinding host, redirect chains |
| `proxy` | `FilteringProxy` on `127.0.0.1` with a random per-run credential: plain HTTP GET/HEAD and `CONNECT` to 80/443/8443 only, each host resolved and checked with the same `Policy`, dialled at the checked address. `decisions` keeps host + verdict (never paths) | Tests + **real mpv** |
| `mpv` | `MpvProcess`: an `mpv` child (`argv`, no shell, minimal environment, private IPC socket 0600, `--no-config`, `--ytdl=no`, no scripts, no cookies, nothing written to HOME, FFmpeg `protocol_whitelist=[http,https,tls,tcp,httpproxy,crypto]`). `DirectPlayer`: loads one item, start time before load, maps mpv properties to `PlaybackState`; full screen, closed when an item has played to its end; a picture stays, with stop only, until stopped or replaced; it belongs to the receiver, so playback continues when the phone disconnects | Fake mpv (IPC) everywhere; **real mpv 0.37.0** on the build host |
| `sniff` | Content type **and** magic bytes / manifest: MP4/M4A/HEIC/AVIF, Matroska/WebM, MPEG-TS, MP3/FLAC/Ogg/WAV/AAC, images, HLS (live, master, nested URIs, SAMPLE-AES/Key formats → DRM), DASH (dynamic, ContentProtection → DRM), HTML | Tests |
| `transfers` | `FileTransferStore`: bounded size (4 GiB) and free-space reserve (1 GiB), files 0600 in a 0700 folder, sequential chunks (retransmissions acknowledged), validation on finish (sniffed kind must match the claimed family; no HTML, no DRM, no playlists), removal on cancel, idle expiry, ready lifetime (extendable while queued), session end (`end_owner`) and on start-up after a crash (`cleanup(startup=True)`, also unknown files) | Tests |
| `slideshow` | `PhotoSession`: items, start index, dwell (videos dwell their duration and advance on end), loop, transitions, fit, live refresh for whole albums only (new items appended, removed ones dropped except the one on screen), `snapshot()` = contract `photos` block | Tests |
| `immich` | Read-only by construction: an allow-list of GET paths plus `POST /api/search/metadata` with a key allow-list, checked **before** any I/O (`ReadOnlyViolation`); same-origin redirects only; `x-api-key` header never logged. Albums, exact asset lists in order, shared links, thumbnails, originals, video playback. `ImmichConnection`: address + key stored 0600, tested before saving, never echoed | Fake Immich recording every request |
| `music_assistant` | `MAClient` for the Music Assistant WebSocket API (server info, `auth` from schema 28, commands, partial results, events). `MusicAssistantConnection`: address, token, the TV's speaker and room → player map, stored 0600, tried on a connection of its own before saving, so settings that fail change nothing. `import_from("couchside")` uses Couchside's sign-in (`couchside.py`) | Fake MA |
| `mirror` | `WebRTCMirrorReceiver` on aiortc: one session at a time, receive-only, closed on timeout, failure or the phone hanging up. `mirror_net`: home network only, ports, bitrate feedback. `mirror_video`: the newest picture and mpv's window. `mirror_audio`: Opus to the TV's default output, in step. `mirror_splice`: that sound a little longer or shorter without a joint that stands out. `mirror_stats`: what is measured. See Screen mirroring below | **aiortc loopback** (a real WebRTC peer over the LAN address, with stalling, dying and hanging windows), the real mpv, **libwebrtc** (Chromium, `tests/interop`) |
| `airplay` | `UxPlayConnection`: finds `uxplay` and the GStreamer decoders, runs one UxPlay on a pseudo-terminal, starts it again after 1, 2, 5, 10, 30, 60 and then every 300 seconds, makes sure every 30 seconds that it takes a connection and is announced, and reads its output for the PIN and the session (`airplay_output.py`); unique name (`"<room> 2"` when the name is taken); access by `-pin -reg`, `-pw` or none; `connected` only while our child runs **and** Avahi resolves the name as `_airplay._tcp` | Stub uxplay, fake advertisement, Avahi and screen saver on a private bus |

### Nested playlist, segment and redirect enforcement

The address rules apply to every request the player makes, not just the first URL:

1. Before opening, the `web` resolver fetches the manifest through `GuardedFetcher` and checks
   every nested host it names (variants, segments, keys, init sections); a master playlist's
   first variant is fetched and checked too.
2. While playing, mpv's FFmpeg sends **every** request (the manifest, each variant, segment and
   key, each redirect hop) to the `FilteringProxy` (`http-proxy`, set over IPC so the credential
   is not on the command line). The proxy resolves the host itself and refuses private, local
   and rebinding targets with 403. HTTPS goes through `CONNECT` to the checked address.
3. FFmpeg's `protocol_whitelist` keeps nested opens to network protocols: a playlist cannot
   point at `file:`, `data:`, `udp:` or `concat:`.

Verified with the real mpv 0.37.0 / FFmpeg 6.1.1 on the build host: an HLS playlist whose
second segment is `http://127.0.0.1:<port>/...` plays the first segment and the second is refused
(the local server receives nothing); a redirect to `127.0.0.1` fails; a playlist of `file://`
segments fails. Two findings from that run are fixed: FFmpeg only sends the proxy credential
after a `Proxy-Authenticate: Basic realm=...` challenge (a bare `Basic` is ignored), and mpv's
`--access-references=no` refuses every HLS stream, so it is not used (the protocol whitelist
does that job).

### Screen mirroring

**Needs** aiortc (`couchloom-media[mirror]`), mpv, and for sound `libpulse-simple.so.0` with a
PulseAudio or PipeWire server in the session. Without aiortc or mpv `start` refuses with the reason and
`capabilities.mirror` is `null`; without sound the picture is mirrored alone. (GStreamer is not an
option on the television: `webrtcbin`, `nicesrc`, `dtlsdec` and `srtpdec` are not installed.)

**Why it froze.** Two faults, each enough on its own, and each feeding the other:

1. *The phone was told to send almost nothing.* aiortc has no transport-wide congestion control, only
   REMB: its first estimate is what arrived in the first seconds, and it never allows more than 1.5
   times what arrives. A quiet screen needs 60 kbit/s, so that became the limit, and one new screen
   then took seconds. `LanBitrateEstimator` starts from what a home network carries and only goes down
   when packets queue up; `tune_answer` tells libwebrtc's encoder where to start.
2. *mpv waited for a second of stream.* The Y4M pipe claimed 30 pictures a second, and on an underrun
   mpv pauses until one second *of stream* is queued: 30 pictures, which at 5.9 a second is 5 seconds.
   The window now takes `pgmyuv` pictures and shows each when it comes (`MPV_ARGS`).

**The window** is one mpv per session, opened at the first picture: black, full screen, the
picture centred with its shape kept, no text, no keys, no cursor, and the TV does not dim or lock while
it is there. Each picture carries its own size, so turning the phone changes the picture inside the same
window. At most one decoded picture waits for the window; a newer one replaces it. With sound, pictures first
wait until theirs is about to be heard, 0.15 s at most (`PictureQueue`, `LipSync`); without, none does.
A landscape picture wider than the screen fills it (setting `mirror.fill_landscape`): `sides` leaves the same
number of columns out on its left and right before it is written, 134 of 1280 for a 1280x570 phone. The
shape of the screen is mpv's `display-width` and `display-height`, so the desktop's scale does not matter;
16:9 until mpv has said it. Every other picture is shown whole.
`Placement` moves the cut when a film is not in the middle of the phone's screen, as in players that keep
clear of the camera (178 black columns on one side and 87 on the other of 1280): the cut takes the black
first. Five times a second it looks at 24 rows, three tenths of the width from each side. A bar is black
(luma up to 28) and ends sharply at something light (40), in the same column (8 of 1280) in half of the
rows. The cut moves once, after 2 seconds of the same answer, and back after 2 seconds without bars.
More black beside known bars, which may be a dark scene, and content where the bars were, which may be a
player's buttons, have to stay for 10. When it is too dark to tell nothing moves. Another size starts in
the middle.
A window that dies or takes nothing for 8 seconds is replaced once a minute at most; then the session
ends and the phone is told. A phone that vanishes is `stalled` after 3 seconds without a single packet
and its session ends after 10. Its Wayland app id is
`io.github.plasmabigscreensuite.CouchloomCast.mirror`, its title "Couchloom Cast screen mirroring".

**In the background** (`background`). The window and the sound output are closed, and the encoded pictures and
packets of sound are dropped before the decoder. What comes before that stays: connection checks, counting,
feedback about bitrate and losses, so the phone's estimate of the link is as good as before when it returns.
Then a new window and output are opened and a whole picture is asked for; the cut and the wait for lip sync
start anew, without the phone's old sender reports: the stamps of a sound that was not recorded stood still.
A phone may say goodbye to its senders (RTCP BYE) while it waits; the tracks are kept.

**A minimized window** cannot be raised by its program. `raise_window` closes it and opens another, which the
compositor puts in front, and shows the last picture in it at once. mpv is not told that it was minimized, so
the keyboard has to tell: KWin gives it to every window that opens. One that lost it before the TV app's own
windows came (`lost`), or has not had it half a second after it opened (`had`, `opened`), went with the others
at Home and is replaced; one that was only covered is left alone. The new window is looked at in the same way,
once.

**Network.** UDP both ways on one port per home address of the TV, no STUN or TURN. The port is any the
system picks (`/proc/sys/net/ipv4/ip_local_port_range`), or one of a range for a firewall between
networks: `<config>/media/mirror.json` with `{"ports": "47800-47819"}`, read when the receiver starts.
The TV offers, answers and takes media from home addresses only (`mirror_net`).

**Measured** with `tests/interop/bench_mirror.py` (a libwebrtc sender in Chromium; no phone, no Wi-Fi):

| What | Before | Now |
|---|---|---|
| 720p at 30 a second, 25 s, real mpv on the television | 3 pictures a second, 10 gaps over 0.5 s | 26 a second, largest gap 0.17 s |
| 1080p VP8 / H.264 with sound, same | not measured | 24 / 22 a second, largest gap 0.34 / 0.38 s, receiver 66 / 48 % of a core, mpv 20 / 17 % |
| 8 s still, then 12 s of motion, VP8 / H.264 (Mac, no window) | 35 / 2 pictures | 339 / 340 pictures, no gap over 0.1 s |
| mpv alone given 4 / 6 / 30 uneven pictures a second | stands still for 8.0 / 5.6 / 1.5 s | never longer than the gap in what it is given |
| The phone turns | a new mpv, 0.2 to 0.4 s | the same mpv, next picture after 0.13 s |
| mpv stopped for 5 s | about 150 old pictures replayed | the newest picture at once, 140 skipped |
| The link drops to 300 kbit/s for 3 s | 1 to 2 a second for good | 23 a second 2 to 3 s after it is back; 6 to 10 s when the whole screen moves |
| 2 % loss; 40 ms bursts with 1 % loss | 2 a second | 28 a second, largest gap 0.31 s |
| Sound behind the picture (flash against beep, private PipeWire with a null output) | no sound | 44 to 58 ms, at most 82 ms, less about 20 ms until the picture is on the panel |
| A tone with a phone's recorded jitter, a null output on the television | 5 minutes: 4 gaps of 20 ms, up to 0.105 % off pitch, every thread stopped for 60 ms about once a second | 11 minutes, the sound also 60 ms later within seconds as the phone's was: no gap, 179 ms from arrival to output (105 to 217); a tone for 5.5 minutes at most 0.041 % off pitch |
| The same on a quiet link | 160 ms at the start, 70 after five minutes | 79 ms eight seconds after the start, 71 later |
| Joints that follow such a network, 40 replays of 6 minutes (simulated output, generated programme) | 14 a minute, up to 18 in 5 s | 1.6 a minute, up to 6 in 5 s; the sound waits 184 ms on average instead of 160 |
| Of them, a stronger onset than any within 0.2 s: piano / held chord / strings / drums / speech (places without a joint: 7 to 14 %) | 67 / 67 / 34 / 6 / 5 % | 28 / 22 / 11 / 0 / 4 % |
| The same by at least a quarter (without a joint: 0 to 3 %) | 37 / 26 / 2 / 0 / 0 % | 1 / 0 / 0 / 0 / 0 % |
| A TV without time for a second, on a phone's timing (simulated output that takes 0.135 s as PipeWire does; speech / piano / held chord) | 0.36 / 0.32 / 0.31 s later than before; 0.08 / 0.10 / 0.25 s still there after two minutes | 0.28 s later; within 0.1 s of before after 5 / 9 / 9 s: speech by joints, the others by one cut of 0.28 s with a fade |
| That cut, a stronger onset by a quarter than any near it: piano / held chord / strings / drums / speech | 86 / 100 / 100 / 9 / 22 % (packets left out as they are) | 13 / 0 / 1 / 12 / 10 % |
| Sound behind the picture at the window, a Pixel's recorded sound delays of 11 minutes (simulated; flash and beep on the phone before: 44 ms, −8 to 107) | 46 ms, 36 % within 40 | 25 ms ahead, all within 40; 29 behind if the phone sends `sound_ahead`; pictures wait 101 ms, 47 with it |
| The same, sound 200 / 250 / 300 ms in the receiver, stamps that agree | 149 / 199 / 249 ms | 29 / 79 / 129 ms: pictures wait 150 ms at most |
| The receiver stopped for 0.14 to 5 s, on a quiet / busy TV (simulated sound server whose clock runs on as libpulse's does) | 18 / 44 of 72 replays still over 0.1 s late after ten seconds, up to 0.5 s, with up to 694 forced joints | 0 / 0 of 144; within 0.1 s of before after 4 s at most, up to 6 forced joints |
| `drift` against the flash and beep of a sender with exact time stamps | | 54 ms said, 63 ms measured; 54 and 76 from a sender that stamps sound when a packet is complete |

Below about 2 Mbit/s the picture still stutters. After a dip the phone's own congestion control sets the
pace: the TV has long allowed more by then.

Not verified without a phone: Android's hardware encoders, real Wi-Fi, and the TV's own sound output.

### AirPlay notes

- The Flatpak has the release its manifest pins (`packaging/uxplay` moves it). Options an older `uxplay` does not list in `-h` are left
  out; a kind of access it lacks is reported (`access_unsupported`), never silently weakened.
- It carries the screen (H.264) with sound, sound alone (ALAC, AAC) and, with `-hls`, the YouTube
  app's videos. Protected video (Netflix, the Apple TV app) cannot be shown.
- AirPlay mirrors the picture: the TV never learns the link or the app, so it never hands them to
  VacuumTube or Stremio. Use the Couchloom Shortcut for that.
- TCP and UDP 7100-7102 (`port` in `airplay.json` is the first) and UDP 5353.
- The password is in a private file UxPlay reads (`UXPLAYRC`), never in its arguments. Its output is
  not logged as it is: it holds device names, addresses and the PIN. `airplay_log.py` lets known lines
  through, masked, to the journal (tag `couchloom-uxplay`) and the last 200 to `airplay.log`.
- **Whether it works.** The receiver opens a connection to UxPlay's port and waits for UxPlay's own
  "Accepted … client" line; the kernel alone would accept for a program that hangs. It sends
  nothing: UxPlay takes any request with a `CSeq` for a phone and would refuse a real one meanwhile.
  Not done while a phone is connected.
- **PIN limit.** UxPlay accepts the older transient pairing also with `-pin`, so a purpose-made sender
  gets in without the PIN. Apple's own devices always ask for it. The password is checked when a
  mirroring or sound session is set up, whichever pairing was used (not again for a video address).
- `-scrsv` is not used: UxPlay 1.73.7 ends itself when the screen saver service refuses. The
  receiver holds the screen on instead (`org.freedesktop.ScreenSaver`).
- Verified with the Flatpak's build and a small test sender (not in the repository): Avahi
  registration from the sandbox, encrypted H.264 mirroring in landscape and portrait, ALAC sound with
  title, cover and position, the PIN on screen, the password refusing a sender without it. **Not
  verified** without an Apple device: entering the PIN, mirroring's AAC-ELD sound, YouTube's video.

## Diagnostics for a failed playback

- `DirectPlayer.state().problem`: `expired` (401/403 from the server), `unsupported_media`
  (format or a refused nested request), `internal` (mpv exited).
- `FilteringProxy.decisions`: which host was refused and why (a problem code such as `blocked_address`, or `port`, `scheme`, `method`, `unreachable`,
  `credential`). One `credential` row before each connection is normal (FFmpeg's first try).
- To see FFmpeg's own view, start `MpvProcess(..., extra_args=("--log-file=<private path>",
  "--msg-level=all=v"))`: it logs URLs (which may carry signed query strings), so keep that file
  private and delete it afterwards.

## Tests and results (2026-12-21)

```
python -m pytest adapters/tests media/tests --cov=couchloom_adapters --cov=couchloom_media
```

- macOS: 158 passed, 5 skipped (real mpv ×4, private D-Bus ×1); 89 % line coverage.
- Build host (Ubuntu 24.04, Python 3.12.3, mpv 0.37.0), private HOME and XDG folders,
  `dbus-run-session`, `--vo=null --ao=null`: 163 passed, 0 skipped, 90 %. Command:

```
P=$PWD/.private; mkdir -p -m 700 $P/home $P/run
env -i PATH=/usr/bin:/bin HOME=$P/home XDG_RUNTIME_DIR=$P/run XDG_CONFIG_HOME=$P/home/.config \
  XDG_CACHE_HOME=$P/home/.cache XDG_DATA_HOME=$P/home/.local/share XDG_STATE_HOME=$P/home/.local/state \
  LANG=C.UTF-8 COUCHLOOM_TEST_PRIVATE_BUS=1 \
  nice dbus-run-session -- .venv/bin/python -m pytest adapters/tests media/tests
```

Suite revisions read: see `adapters/README.md`.
