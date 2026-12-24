# couchloom-adapters

Resolvers and player adapters for Couchloom Cast. Installed as the `couchloom_cast.plugins`
entry point `adapters` (`couchloom_adapters.plugin:register`); it needs the `media` plugin
(`couchloom-media`) for the safe fetcher, the Immich source, Music Assistant, the transfer store
and the managed mpv player.

Settings: `<config>/adapters.json` (optional) `{"bridge_config": "<path>", "catalog": "<Cinemeta
base URL>" | null, "open_data": "<Wikidata query service URL>" | null}`. The Bigscreen Bridge token is read from the bridge's own
`~/.config/bigscreen-bridge/config.json` (0600 file in a 0700 folder) and never logged.

## Resolvers (priority order, highest first)

| Priority | Resolver | Claims | Result |
|---:|---|---|---|
| 300 | `short_link` | `spotify.link`, `spotify.app.link`, `boxd.it`, `link.deezer.com`, `deezer.page.link`, `dzr.page.link`, `imdb.to` | Followed through `SafeFetcher` (every hop checked, its redirect limit); when the last hop is still the short-link service, only the target its page declares (`og:url`, `al:web_url`, `twitter:url`, canonical, meta refresh). The target is then resolved by the resolver that claims it; a target that is another short link is refused |
| 200 | `immich` | Links on the **configured** Immich server only: `/photos/<id>`, `/albums/<id>`, `/albums/<id>/photos/<id>`, `/share/<key>` | `immich_assets` / `immich_album` (start index, live only for whole albums) |
| 100 | `music` | `music.youtube.com`, `music.apple.com`, `open.spotify.com` (also `/intl-xx/`), `tidal.com`, `deezer.com` (before YouTube); Spotify episodes and shows are not Music Assistant items here: `unsupported`, with the same episode from the show's public feed (iTunes Search, show and episode title equal) offered as a `substitute` | Music Assistant item by URI; when it cannot be played exactly (no account for that service, Music Assistant away, not found): a `music_search` for the public title and artist, shown in Couchside and never played, with the reason as its first note. Confirmed matches from other services (title + artist + album or ISRC must agree) follow as further candidates, a person's choice. `provider_unavailable` only when Couchside cannot show the search either |
| 60 | `podcast` | Apple Podcasts (`podcasts.apple.com/…/id<show>[?i=<episode>]`), Pocket Casts (`pca.st`, `pocketcasts.com`), Overcast (`overcast.fm/+…`) | The episode's public audio (iTunes Lookup API, or the page's `og:audio` / `<audio>` source), checked like any media address, as a `stream` for the video player (audio only) with title, show and artwork; a show offers its latest five playable episodes as a choice (`confirm`). RSS feeds are found by `web` (below); Spotify episodes and shows by `music` |
| 55 | `video_sites` | Twitch channels, `/videos/<id>`, clips; `vimeo.com/<id>[/<hash>]`, `player.vimeo.com/video/<id>` | The stream yt-dlp finds (`resolvers/site_streams.py`: its own process, allow-listed extractors, a canonical address rebuilt from the id, every request through the filtering proxy, `TIMEOUT` and `MAX_OUTPUT`), checked as in `web` → one `stream` for the video player whose `ref.url` is the page; the direct player finds the stream again at open time (`open_stream`). HLS master first, else the best MP4 with sound ≤1080 lines; title, uploader, artwork, duration and live from yt-dlp. On any failure, or without yt-dlp: a public stream the page declares, checked as in `web`; otherwise the page in the browser (Vimeo: its own embeddable player, `h=` kept for unlisted videos), playback not verified, with the reason as the first note. mpv itself keeps `--ytdl=no` |
| 50 | `youtube` | `youtube.com/watch`, `youtu.be`, `/shorts/`, `/live/`, `m.`, `/embed/`, `youtube-nocookie.com`; `t=`/`start=` in seconds or `1h2m3s`; `list=` | `youtube_video` (start time from the link; dropped for live), `youtube_playlist`; title via public oEmbed through the safe fetcher |
| 45 | `streaming` | Netflix (`/title/<id>`, `/watch/<id>` read as the title page), Disney+, Prime Video and Amazon `/gp/video/`, Apple TV, Max, Hulu, JustWatch, Rotten Tomatoes | The title the page's public metadata states (JSON-LD `Movie`/`TVSeries`/`TVEpisode`, else OpenGraph), mapped to **Stremio TV**: a stated IMDb id directly; else Cinemeta by title, year (±1) and kind: one exact match is one candidate, sourced "Stremio TV · matched from a Netflix link"; several, or none with a year, are a choice; an episode with season and episode numbers maps to that episode. No match, a sign-in wall or no title → `no_match` with similar titles to confirm and the page in the browser. `Service.client` is where a controllable client for a service would take over; none exists on this TV |
| 40 | `film` | IMDb, `stremio://`, `web.stremio.com`, `app.strem.io`, TMDB, Trakt, Letterboxd | Known ids first. An IMDb link does not say film or series, so both are asked at once and the records decide (`_which`): the only one with a release date; else the series when the film is a stub or has the same name and the series lists episodes; else both, a person chooses. A stub alone, which is all the catalog has for an episode's id, is never opened as a film on that word: **Wikidata** (`https://query.wikidata.org/sparql`, public, no account or key; only that IMDb id is sent, through `SafeFetcher`, at most 6 s, `"open_data": null` turns it off) says that it is a film, or an episode of which series (`resolvers/episodes.py`). The series' own list in the catalog then gives the episode: number and name agree, or the name alone is there once → that episode; the number under another name → `confirm`; neither → the series' page, saying so, with `confirm`. No series known → `no_match` that says why, and no candidate. IMDb person pages are refused plainly; TMDB/Trakt/Letterboxd pages are read for the one IMDb id (JSON-LD `sameAs` or a single IMDb title link) and the year they state; a title match without a year carries `confirm`; titles through **Cinemeta** (`https://v3-cinemeta.strem.io`, Stremio's official metadata add-on, no account or key; only the title/id is sent, through `SafeFetcher`). One exact match → candidate; several → `ambiguous` (T08); none → `no_match` with `manual_search`. Episodes are exact (`series_id` + `video_id`) |
| -100 | `web` | Any other `http(s)` link | Direct media (content type **and** magic bytes / manifest), HLS/DASH (nested hosts checked, master playlists probed one level for live/DRM), OpenGraph/oEmbed pages, else a `webpage` for the browser. Problems: `sign_in_required`, `drm`, `unsupported_media`, `expired`, `invalid_url`, `blocked_address`, each with recovery alternatives |

Every network read goes through the receiver's `SafeFetcher` (`registry.fetcher`): public
addresses only, every redirect hop re-checked, no cookies, size caps. Nothing in this package
opens its own HTTP connection except to the Bigscreen Bridge on `127.0.0.1`.

## Player adapters: capability matrix

"Fake" = verified by tests against fakes that speak the real wire format (the Bigscreen Bridge
WebSocket and `org.bigscreen.Bridge.Control` D-Bus envelope, the VacuumTube/Stremio/Couchside
hook states, the Music Assistant WebSocket API, the Immich REST API). "Real" = needs the real
app on the television, which was **not** exercised (see the end of this file).

| Adapter | Open | Start time | Transport | Volume | Live | Verified by | Needs the real app for |
|---|---|---|---|---|---|---|---|
| `vacuumtube` | Bridge WS `open` (video / playlist), once per `command_id` | One `seek` only after **this** video is playing, seek is advertised, duration is known and not growing (live detection), `start < duration` | play / pause / seek (Control over D-Bus when present, else WS) | `volume_set`, `volume_mute` over WS | Shown as live, no seek | Fake (wrong video first, live, slow readiness, dropped socket after open → `uncertain`, D-Bus Control on a private bus) | Real hook timing, ads, the real seek accuracy |
| `stremio` | Bridge WS `open` movie / series / episode (`{series_id, video_id}`), no `resume` | none (Stremio shows the detail page; status `ready`) | Via the bridge when Stremio plays | via the bridge | n/a | Fake | Detail page → stream choice in the real app |
| `couchside` | One Music Assistant `player_queues/play_media` (option `play`) on the room's player, then Bridge `open couchside now_playing` (UI only; when that fails the music goes on and `show()` tries the screen again). `music_search`: Bridge `open couchside search`, plays nothing | n/a | `players/cmd/*` | Music Assistant player volume | n/a | Fake MA (schema 28 auth, events), fake bridge | Real Music Assistant providers and Sendspin output |
| `immich_viewer` | Session in the receiver (no external app) | Start index / start asset | play, pause, next, previous, goto, stop; options | n/a | Live album refresh (whole albums only) | Fake Immich (every request recorded; read-only proven) | Real Immich server versions |
| `direct` | Managed mpv child through the filtering proxy | `start` before load (not for live) | play, pause, seek, stop | mpv volume / mute | Duration unknown → live | **Real mpv 0.37 on the build host** with `--vo=null --ao=null` (MP4 from a start time, HLS, private-address segment and redirect refused, local-file playlist refused) | Picture and sound on the real screen |
| `browser` | `xdg-open` / `gio open` / `kde-open` (argv, no shell) | none | none | none | n/a | Unit (launcher injected) | Anything: `verified_playback = False`; status is `ready`, never `playing` |

`info()` reports `installed`, `reachable` and a plain reason (`hook not installed`, `bridge not
reachable`, `Music Assistant not connected`, `mpv not installed` ...).

Availability of the bridge's apps (`bridge.AppWatch`): `ready` answers now; `launchable` is closed
(the bridge starts it) or has been silent for less than 20 s; `unreachable` runs without answering for
longer, or the bridge or the window manager is away; `uncontrollable` is installed without its hook;
`missing` is not installed. Only `ready` and `launchable` can be the default. Couchside differs per type:
a search needs only Couchside, playing needs Music Assistant.

Idempotency: every adapter runs `open` once per `command_id` (`base.Ledger`); a repeat or a
concurrent duplicate gets the first outcome. If the request may have reached the app but no
answer came back, the result is `uncertain=True` and the adapter reconciles from the observed
state (the bridge snapshot, Music Assistant events, mpv properties) instead of sending again.

## Connecting Music Assistant

Couchside's own sign-in does not connect the receiver. On the TV, as the user the receiver runs as:

```sh
couchloom-cast-connect                                     # what is connected
couchloom-cast-connect music_assistant                     # asks for the address and a long-lived token
couchloom-cast-connect music_assistant --from-couchside    # or the ones Couchside already has
couchloom-cast-connect music_assistant --speaker "Living Room"
```

It is a client of the running receiver (`tools/connect.py`): the settings are tested before they are kept,
stored 0600, and the token is never an argument and never printed. Without a speaker the TV's own one is
used, which the bridge names. The command for the Flatpak is at the end of this section.

On the TV itself, Settings, Connections, Music Assistant, "Use Couchside's sign-in" does the same as
`--from-couchside` (UI-socket command `connections.import`). A speaker chosen before is kept.
The Flatpak may read Couchside's config folder for it, and nothing else of Couchside
(`packaging/flatpak/README.md`, Permissions); a folder that is made after the receiver started is seen after
the receiver's next start.

```sh
flatpak run --command=couchloom-cast-connect \
  io.github.plasmabigscreensuite.CouchloomCast music_assistant --from-couchside
```

## Diagnostics for a failed playback

1. **Resolution**: the problem code says where it stopped: `blocked_address` (a private, local
   or rebinding host, including a nested HLS/DASH host or a redirect hop), `sign_in_required`
   (401/login redirect/password form), `expired` (403/410, signed link), `drm`, `unsupported_media`
   (HTML pretending to be video, unknown format), `no_match` / `ambiguous` (film catalog),
   `provider_unavailable` (Music Assistant lacks that service).
2. **Player info**: `GET` the receiver's player list; `installed=false` or `reachable=false`
   carries the reason. For VacuumTube/Stremio/Couchside it is the bridge snapshot
   (`installed`, `running`, `hook_installed`, `control_available`).
3. **Open result**: `not_ready` (app did not load in time), `timeout` with `uncertain=true`
   (sent, not confirmed; the state reconciles), `wrong_item` (another video stayed on screen),
   `player_unreachable` (bridge down or token refused).
4. **Direct player**: `FilteringProxy.decisions` lists every host the player asked for and the
   verdict (never paths or query strings). A `credential` row before each allowed request is
   FFmpeg's normal first try before it sends the proxy credential.
5. **Twitch and Vimeo**: the receiver's log has one line per yt-dlp run,
   `yt-dlp: <site> <kind> → <outcome> in <seconds> s` (`hls stream`/`mp4 stream`, or `offline`,
   `sign_in`, `subscribers`, `age`, `geo`, `embed_only`, `gone`, `refused`, `blocked`, `timeout`,
   `too_large`, `broken` after a site change, `unchecked` when the stream failed the address or
   media checks, `missing` without yt-dlp), never an address or a title. `broken` on links that
   used to work means the bundled yt-dlp is out of date: install the latest release.
6. **Bridge**: `BridgeLink.last_error` keeps the last bridge error code; bridge codes are mapped
   to contract problems (`readiness_timeout` → `timeout`, `not_installed` → `player_missing` ...).

## Fakes (`couchloom_adapters.testing`)

Importable by other agents' tests: `FakeBridge` (WebSocket + Control envelope + optional
dbus-next `ServiceInterface`), `FakeVacuumTube` (`wrong_first`, live, slow readiness),
`FakeStremio`, `FakeCouchside`, `FakeMusicAssistant`, `FakeImmich`, `Sites` (media host with
MP4, HLS, DRM, sign-in, 403/410, redirect to `127.0.0.1`, a rebinding host), `TestNetwork`
(public-looking names that dial local servers), `FakeRegistry`, and fixtures (`fixtures.py`:
Alpine Light at 12:14 of 45:07, The Crossing 1961 Mystery / 2023 Drama, Violet Hour by June
Vale on Afterglow, Italian summer with 9 items: item 4 red bicycle, item 6 a 0:24 video).
`pytest_fixtures` provides an autouse private HOME/XDG/runtime environment and removes the
session bus address unless `COUCHLOOM_TEST_PRIVATE_BUS=1` (the adapters' own bus tests start a
private `dbus-daemon` instead).

## Tests

Three levels, each one pytest run (CI runs them as the `adapters` job's levels):

- `adapters/tests/unit`: resolvers, link parsing, the ledger and every adapter rule against
  in-memory stand-ins (`tests/unit/adapters_stubs.py`): no socket, process or bus.
- `adapters/tests/component`: adapters and resolvers against the wire-level fakes on loopback,
  the bridge link against a scripted WebSocket server, `Control.Execute` on a private
  `dbus-daemon` (needs `dbus-daemon`; required under `CI`), the browser launcher's child process.
- `adapters/tests/integration`: `python -m couchloom_adapters.tools.try_open` as its own process
  with the real media and adapters plugins against the fake Bigscreen Bridge.

```
pip install -r requirements-test.txt && pip install --no-deps -e protocol -e receiver -e media -e adapters -e integrations
python -m pytest adapters/tests/unit --cov=adapters/src --cov-branch
python -m pytest adapters/tests/component --cov=adapters/src --cov-branch
python -m pytest adapters/tests/integration --cov=adapters/src --cov-branch
```

Together with `tests/e2e` they cover every line of `adapters/src` (the CI gate is 100 % of lines,
combined).

## Suite revisions read

- Bigscreen Bridge `c87a354` (`ci/coverage-gate`): WS API, Control envelope, codes.
- VacuumTube `origin/bigscreen-bridge` `dcdf8c3` (checkout `ci/shared-ci` `f5661bd`): hook states.
- Stremio TV `5b012e8`: open movie/series/episode, `delivery: detail`.
- Couchside `05ace3b` (`feat/speaker-dials-music-assistant`): music-assistant-client 1.8, Sendspin.
- Plasma Ambient `69af5a9` (`feat/motion-scenery`): Immich use (random search only).
- UxPlay README 1.74 (options, ports, DRM limits).

## Real-app verification (not done: needs the owner's go-ahead)

These touch the live television, its session bus and its apps. Run them only when the owner
agrees and nobody is watching; each plays something on the real screen.

```
ssh <user>@<television>
cd ~/src/bigscreen-suite/couchloom-cast-adapters      # rsync of protocol/, media/, adapters/
~/.local/bin/uv venv -p 3.12 .venv
~/.local/bin/uv pip install -p .venv/bin/python -e ./protocol -e ./media -e ./adapters
T=".venv/bin/python -m couchloom_adapters.tools.try_open"
# 1. VacuumTube through the real bridge (real session bus and token): a link with t=734
$T vacuumtube 'https://youtu.be/<video id>?t=734'
# 2. Stremio detail page for a known IMDb id, and an exact episode
$T stremio 'https://www.imdb.com/title/<tt id>/'
$T stremio 'stremio:///detail/series/<tt id>/<tt id>:1:2'
# 3. Couchside / Music Assistant (Connections must hold the MA address and token)
$T --config ~/.config/couchloom-cast couchside 'https://music.apple.com/<country>/album/<name>/<id>?i=<track>'
# 4. Immich viewer (Connections must hold the Immich address and key)
$T --config ~/.config/couchloom-cast immich_viewer 'https://<immich host>/albums/<album id>'
# 5. Direct player on the real screen and speakers
$T direct 'https://<public test stream>/index.m3u8'
# 6. AirPlay: on by itself in the Flatpak; the per-user install needs uxplay and
#    gstreamer1.0-libav installed by the owner, then Settings -> Connections -> AirPlay receiver.
#    And an iPhone on the same network.
```

`try_open` resolves the link, opens it once with a new command id, prints the state every
second for 60 s (`--seconds`), then closes the adapter (it does not stop the app). It prints no
secrets.
