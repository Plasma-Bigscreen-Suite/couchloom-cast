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
| `mpv` | `MpvProcess`: an `mpv` child (`argv`, no shell, minimal environment, private IPC socket 0600, `--no-config`, `--ytdl=no`, no scripts, no cookies, nothing written to HOME, FFmpeg `protocol_whitelist=[http,https,tls,tcp,httpproxy,crypto]`). `DirectPlayer`: loads one item, start time before load, maps mpv properties to `PlaybackState`; it belongs to the receiver, so playback continues when the phone disconnects | Fake mpv (IPC) everywhere; **real mpv 0.37.0** on the build host |
| `sniff` | Content type **and** magic bytes / manifest: MP4/M4A/HEIC/AVIF, Matroska/WebM, MPEG-TS, MP3/FLAC/Ogg/WAV/AAC, images, HLS (live, master, nested URIs, SAMPLE-AES/Key formats → DRM), DASH (dynamic, ContentProtection → DRM), HTML | Tests |
| `transfers` | `FileTransferStore`: bounded size (4 GiB) and free-space reserve (1 GiB), files 0600 in a 0700 folder, sequential chunks (retransmissions acknowledged), validation on finish (sniffed kind must match the claimed family; no HTML, no DRM, no playlists), removal on cancel, idle expiry, ready lifetime (extendable while queued), session end (`end_owner`) and on start-up after a crash (`cleanup(startup=True)`, also unknown files) | Tests |
| `slideshow` | `PhotoSession`: items, start index, dwell (videos dwell their duration and advance on end), loop, transitions, fit, live refresh for whole albums only (new items appended, removed ones dropped except the one on screen), `snapshot()` = contract `photos` block | Tests |
| `immich` | Read-only by construction: an allow-list of GET paths plus `POST /api/search/metadata` with a key allow-list, checked **before** any I/O (`ReadOnlyViolation`); same-origin redirects only; `x-api-key` header never logged. Albums, exact asset lists in order, shared links, thumbnails, originals, video playback. `ImmichConnection`: address + key stored 0600, tested before saving, never echoed | Fake Immich recording every request |
| `music_assistant` | `MAClient` for the Music Assistant WebSocket API (server info, `auth` from schema 28, commands, partial results, events). `MusicAssistantConnection`: address, token, the TV's speaker and room → player map, stored 0600, tried on a connection of its own before saving, so settings that fail change nothing. `import_from("couchside")` uses Couchside's sign-in (`couchside.py`) | Fake MA |
| `mirror` | `WebRTCMirrorReceiver` on aiortc: one session at a time, LAN-only candidates (RFC 1918, link-local, IPv6 ULA, `.local`; srflx/relay dropped), receive-only answer, frames to a sink (`MpvY4MSink` in production), audio reported as unsupported, closed on timeout, failure or the phone hanging up | **aiortc loopback** (a real WebRTC peer, VP8 frames over the LAN address) on macOS and on the build host |
| `airplay` | `UxPlayConnection`: off by default; detects the `uxplay` binary and the GStreamer decoders; unique name (`"<room> 2"` when the name is taken); `-pin`, `-reg`, `-restrict/-allow`, `-block`, `-nohold`; `connected` only while our child runs **and** Avahi resolves the name as `_airplay._tcp` | Fake uxplay + fake advertisement |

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

### Screen mirroring (WebRTC) evaluation

The television has GStreamer 1.24.2 without `webrtcbin`, `nicesrc`, `dtlsdec` or `srtpdec`
(gst-plugins-bad / libnice are not installed and there is no sudo), so a GStreamer pipeline is
not possible there today. aiortc 1.18.0 installs from wheels for Python 3.12 (`pip install
couchloom-media[mirror]`) and is used when importable; without it `start` returns `unsupported`
("Screen mirroring is not installed on this TV"). The transport is verified by a loopback test
(a real aiortc peer sends VP8 frames over the machine's LAN address; the receiver answers and
decodes them). Showing the frames on the real screen (`MpvY4MSink`) and a real phone browser
(Safari/Chrome getDisplayMedia, H.264 vs VP8 negotiation) are **not verified**.

### AirPlay notes (shown in the setup screen)

- Protected video (Apple TV app and other DRM services) cannot be shown; UxPlay cannot decrypt it.
- AirPlay mirrors the picture: the TV never learns the link, the YouTube video or the app, so it
  never hands them to VacuumTube or Stremio. Use the Couchloom Shortcut for that.
- Audio-only AirPlay and Screen Mirroring work; "AirPlay video" hand-off depends on the app.
- Open TCP and UDP 7100–7102 (base port configurable) and UDP 5353 if a firewall runs.
- `uxplay` and `gstreamer1.0-libav` are **not installed** on the television; the receiver says
  so (`unsupported`) instead of pretending.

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
