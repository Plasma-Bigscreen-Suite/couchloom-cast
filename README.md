# Couchloom Cast

Local casting and control for KDE Plasma Bigscreen. Share a link, a photo or a file from a phone;
the television opens it in the right app, at the supplied time, and keeps playing when the phone
is put down. Everything stays on the home network.

| Part | Folder | What it is |
|---|---|---|
| Receiver | [receiver/](receiver/README.md) | `couchloom-castd`, a per-user service: TV identity, pairing, guests, permissions, the queue, history, the phone and browser gateway. It keeps a cast alive when the TV view closes. |
| Contract | [protocol/](protocol/README.md) | [CONTRACT.md](protocol/CONTRACT.md), the ports the plugins implement, schemas and fixtures. |
| TV app | [tv/](tv/README.md) | `couchloom-cast`, a KDE Bigscreen UI application (screens T01–T26). |
| Android | [couchloom-cast-android](https://github.com/Plasma-Bigscreen-Suite/couchloom-cast-android) | Kotlin and Compose app in its own repository; no Google Play services; works on GrapheneOS. |
| Browser | [web/](web/README.md) | Safari web app and guest page, served by the receiver behind your own HTTPS name. |
| Apple Shortcut | [shortcuts/](shortcuts/README.md) | `Cast to Couchloom` for the iPhone Share Sheet. |
| Players and sources | [adapters/](adapters/README.md), [media/](media/README.md) | VacuumTube, Stremio TV, Couchside and Music Assistant, read-only Immich, direct playback with mpv, file transfers, mirroring, AirPlay (UxPlay, in the Flatpak). |
| Suite glue | [integrations/](integrations/README.md) | Couchloom Remote (CEC, volume, navigation keys), Home Assistant, Glance. Changes in the other suite repositories: [UPSTREAM.md](integrations/UPSTREAM.md). |
| Packaging | [packaging/](packaging/) | Installer, service unit, launch entry, release files, doctor, the [updater](#updates), [diagnostics](packaging/docs/DIAGNOSTICS.md), the [Flatpak](packaging/flatpak/README.md). |

## Install on a television

Per user, no root. It uses the system's mpv (videos, files and mirroring) and `libpulse-simple` (a
mirrored phone's sound; package `libpulse0` on KDE neon). From a checkout:

```sh
sh packaging/install.sh --source .      # service, TV app, launch entry "Couchloom Cast"
couchloom-cast-doctor                   # what is missing and what to do about it
sh packaging/uninstall.sh               # settings and pairings are kept
```

The TV app needs KDE Bigscreen UI (`org.kde.bigscreen.ui`) at the suite's pinned revision. Where
the distribution has no package, `packaging/bigscreen-ui/build-private-prefix.sh` builds it
without root. A missing module never stops the service; the installer says what to do.

### As a Flatpak

Every release also carries `couchloom-cast-X.Y.Z-x86_64.flatpak`: the receiver, the TV app, mpv
and KDE Bigscreen UI in one sandboxed app (`io.github.plasmabigscreensuite.CouchloomCast`) on the KDE runtime from Flathub. Per user, no
root:

```sh
curl -fsSL https://github.com/Plasma-Bigscreen-Suite/couchloom-cast/releases/latest/download/get.sh | sh -s -- --flatpak
flatpak run --command=couchloom-cast-doctor io.github.plasmabigscreensuite.CouchloomCast
sh packaging/uninstall.sh --flatpak     # or: --flatpak --purge to delete settings and pairings
```

The installer also sets up the background service on the host (a systemd user unit that runs
`flatpak run --command=couchloom-castd io.github.plasmabigscreensuite.CouchloomCast`). Permissions, manual steps and what differs from
the per-user install: [packaging/flatpak/README.md](packaging/flatpak/README.md).

### iPhones and guests

Android phones work right after pairing. iPhones and guests use the web app, and Safari only runs it on
an HTTPS address with a trusted certificate. You need a domain name and a reverse proxy (Caddy, nginx
or one you already run, on the TV or on another computer). Then, on the TV, **Settings → Browser
access** takes the address, writes the proxy's configuration, tests every step and shows the codes that
set up an iPhone. Step by step: [web/docs/DEPLOY.md](web/docs/DEPLOY.md).

### Updates

Both installs update themselves at night and from a button on the TV. `install.sh` sets up
`couchloom-cast-update` on the host with three systemd user units:

- `couchloom-cast-update.timer`: every night at 03:00 plus a random delay of up to an hour
  (`Persistent=true`: a TV that was off looks when it is next on);
- `couchloom-cast-update.path`: **TV preferences → Update now** on the TV (T16), and the receiver's
  own request after a start-up (below);
- `couchloom-cast-update.service`: the updater itself, run by both.

The updater asks GitHub for this repository's latest release (nothing else is contacted and
nothing is sent), never installs an older version, downloads over HTTPS and checks the file's
SHA-256 before installing (the tarball against `SHA256SUMS`, the Flatpak bundle against its
`.sha256`). It installs the per-user release with its own `install.sh`, or the Flatpak with
`flatpak install --user --bundle --or-update`, and restarts the receiver only when it installed
something. While something is playing, mirroring or receiving a file, or a phone's request to the assistant runs, it waits (every 10 minutes,
for up to 4 hours; it looks again before it installs and before it restarts the receiver) and otherwise tries again at the next start-up
or night. Update now while something plays
asks on the TV first. T16 shows the version, the last check and its result, and the step under
way. Why it works this way inside the Flatpak: [packaging/flatpak/README.md](packaging/flatpak/README.md#updates).

**An update that did not finish is tried again at the next start-up**, without anyone pressing
anything: no network, still playing after 4 hours, a failed download or install, or the TV switched
off half way (also after the new version was installed: the rest is then finished). A minute after the receiver starts (so also after the TV or its session starts) or the
TV wakes from sleep, the receiver looks at the last result and, unless it was "up to date" or
"updated", asks the updater to run as at night. It asks once for each start-up and never within 15
minutes of the last try. With no answer from GitHub the updater also tries for about a minute by itself
and then every 5 minutes while the TV is on. With **Automatic updates** off in TV preferences, or the timer off
on the host, a start-up updates nothing. The receiver must be running for this; if it is not, the
nightly timer still updates.

```sh
couchloom-cast-update --now                                    # update now, by hand
couchloom-cast-update --check                                  # only say whether there is a newer release
journalctl --user -u couchloom-cast-update                     # what it did
systemctl --user disable --now couchloom-cast-update.timer     # no nightly updates (Update now still works)
systemctl --user enable --now couchloom-cast-update.timer      # nightly updates again
```

**Going back to an older release**, with automatic updates off, or the next night brings the newer one again:

```sh
curl -fsSL https://github.com/Plasma-Bigscreen-Suite/couchloom-cast/releases/latest/download/get.sh |
    COUCHLOOM_CAST_VERSION=v0.4.1 sh -s -- --no-auto-update              # with the Flatpak: --flatpak --no-auto-update
```

Pairings, settings and connections stay. What each release changes for an upgrade and a way back is in
[DIAGNOSTICS.md](packaging/docs/DIAGNOSTICS.md#upgrading-and-going-back).

The same switch is **Automatic updates** in TV preferences; `install.sh --no-auto-update`
installs with the timer off, and a reinstall keeps it the way it was.

A new installation starts private: no phones, no guest invite, no history, no browser
access until you give the TV an HTTPS name ([web/docs/DEPLOY.md](web/docs/DEPLOY.md)).

## Phones

- **Android and GrapheneOS**: the app from [couchloom-cast-android](https://github.com/Plasma-Bigscreen-Suite/couchloom-cast-android).
- **iPhone and iPad**: the web app from the TV's QR code, the Shortcut once you have signed it on
  an Apple device, or [AirPlay](#airplay).
- **Guests**: scan the guest QR; nothing to install.

## AirPlay

The Flatpak brings [UxPlay](https://github.com/FDH2/UxPlay), a separate program under the
GPL-3.0 that the receiver starts and watches; its licence is in the Flatpak. AirPlay is on after the
install, under the TV's name. With the per-user install, install the distribution's packages
(Debian, Ubuntu, KDE neon: `uxplay gstreamer1.0-libav avahi-daemon`) and turn it on.

| From an iPhone, iPad or Mac | |
|---|---|
| The screen, with sound | Control Center, **Screen Mirroring**, then the TV |
| Music and other sound | AirPlay in the music app; title, artist and cover show on the TV and phones |
| Videos | AirPlay in the **YouTube** app. It is the only app whose videos UxPlay supports. Netflix, Disney+, Apple TV and other protected apps cannot send theirs, and mirror as a black picture |
| Links | not through AirPlay: use the Shortcut or the web app, which need the browser address in Settings |

**Who can use it**: on the TV, Settings, Connections, **AirPlay receiver**: Off, Anyone on this
network, **PIN shown on the TV** (the default: once for each new device) or Password. The PIN keeps
ordinary iPhones, iPads and Macs out until someone reads it off the TV, but UxPlay lets a purpose-made
sender on your network past it; the password is checked before any mirroring or sound. Changing it while a phone is
connected asks first. With Anyone on this network, a phone that would interrupt something is disconnected and the
TV asks; allow it, then connect again.

**After it**: a film that a cast with sound paused stays paused. Settings, TV preferences, **After a cast ends**
changes that.

**Is it alive**: the same place shows since when AirPlay runs and how often it had to be started again; the
receiver restarts it when it ends or stops answering. `journalctl --user -t couchloom-uxplay` is its log.
Ports and problems: [DIAGNOSTICS](packaging/docs/DIAGNOSTICS.md#airplay).

## The TV's assistant from a phone

A paired phone can be the microphone and the keyboard of the TV's assistant, Couchloom Assist (plasma-assist): hold or
tap the microphone in the app and speak, or type. The TV shows and speaks the answer, or only the phone
shows it. The TV needs no microphone of its own. It needs Couchloom Assist, set up with Home Assistant,
in a version that takes requests from Couchloom Cast; until then the app says why it cannot.

**Off until you allow it**, for each phone, on the TV under the phone's permissions. An update gives no phone
anything, and guests never have it:

| Permission | Allows |
|---|---|
| `assist_use` | Using the assistant at all. The other two do nothing without it. |
| `assist_remote_audio` | Sending what this phone's microphone hears while its button is in use. |
| `assist_text` | Sending typed requests. |

Whoever has them can ask for anything the TV's own assistant can do in your home. Home Assistant decides that, by what
you expose to it, not Couchloom Cast.

**What happens to what is said**: it goes over the paired, encrypted connection to the TV and from there to your Home
Assistant, like the TV's own microphone. The phone gets no Home Assistant credential. The receiver holds
speech, transcripts, typed text and answers in memory for that one request only: never on disk, in the history, in
the log or in Home Assistant's view of Couchloom Cast, and only the phone that asked gets them. The log has
one line for each request: the device's id, how it was sent, how long it took and how it ended. Taking the
permission away or removing the phone stops a running request at once. What Home Assistant and
its speech services keep is set there.

How a client speaks to it: [protocol/CONTRACT.md](protocol/CONTRACT.md), section 17. When it does not work:
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md#the-assistant-from-a-phone).

## Share links from a phone

On Android, share a link from any app (IMDb, Netflix, Spotify, YouTube, a podcast app, a web
page) and choose **Cast to TV**, or the TV itself in the share sheet's top row. With quick share
on (the default) and only one TV (or a default TV for sharing), a link that resolves to one clear
result is sent at once and the phone shows "Sent to Living Room TV" with Undo and Change; when
there is anything to choose, the full preview opens instead. Details: the Android repository's
README. On the TV the receiver resolves the link only through public pages and catalogs:

| Shared link | On the TV |
|---|---|
| IMDb title (`imdb.com`, `m.imdb.com`), Stremio, TMDB, Trakt, Letterboxd (`boxd.it` too) | The title's page in Stremio TV (IMDb id stated by the page when there is one; a match by title alone is confirmed first). A link to one episode opens that episode; its series is looked up on Wikidata by the IMDb id, and when it is not known there the TV says so instead of opening something else. IMDb person pages: "not a film or series" |
| Netflix, Disney+, Prime Video, Apple TV, Max, Hulu, JustWatch, Rotten Tomatoes | The same title in Stremio TV, matched from the page's public title and year ("Stremio TV · matched from a Netflix link"); several or no exact matches become a choice, with the page in the TV's browser as the last one. There is no Netflix/Disney+/Prime app on the TV |
| Spotify (`open.spotify.com`, `spotify.link`, `spotify:` URIs rewritten by the phone), Apple Music, Tidal, Deezer, YouTube Music | Music Assistant, played through Couchside, when Music Assistant is connected and has that service. Otherwise a Couchside search for the title and artist, which plays nothing by itself, with the reason and, where public facts allow, the exact same song from another of its services as a choice (`provider_unavailable` only when Couchside cannot show the search either) |
| Spotify podcast episodes and shows | Not played through Spotify: the same episode from the show's public feed, as a choice |
| Apple Podcasts, Pocket Casts, Overcast, an RSS feed | The episode's public audio in the video player; a show offers its latest episodes |
| YouTube (`youtu.be`, `/watch`, `/shorts`, `/live`) | VacuumTube |
| Twitch (live channels, videos, clips), Vimeo (videos, `player.vimeo.com` embeds) | The stream in the video player, found by the bundled yt-dlp and checked like any media address (live channels as live HLS, videos as HLS or an MP4 of at most 1080 lines), sent at once by quick share. When there is none (an offline channel, sign-in or subscribers only, a site change), the page (Vimeo's own player) in the TV's browser with the reason, playback not verified |
| Any other page or media address | Direct media in the video player; a page in the TV's browser |

The full table of tested share payloads is `protocol/fixtures/share/payloads.json`; both apps test
against it.

**Twitch and Vimeo.** yt-dlp is used for these two sites only (never YouTube, never any other
page), to read the public stream address the way the sites' own players do: no download, no
account, no cookies, nothing protected. What a site's terms allow is the owner's responsibility:
check Twitch's and Vimeo's terms before sharing their links to the TV. Without yt-dlp (an older
install) those links open in the browser as before. How it is restricted:
`packaging/flatpak/README.md` (yt-dlp).

## Develop and test

Python 3.12, one workspace:

```sh
uv sync --all-packages --extra test
uv run pytest protocol/tests receiver/tests media/tests adapters/tests integrations/tests packaging/tests
uv run pytest tests/e2e                 # the acceptance scenarios against the real receiver
```

Each part's tests are split into `tests/unit`, `tests/component` and `tests/integration`; CI runs
every level on its own and requires 100% combined line coverage (rules in `AGENTS.md`, what
counts in [docs/COVERAGE.md](docs/COVERAGE.md)). The bus, mpv and real-process tests need Linux
with `dbus-daemon`, mpv and ffmpeg.

The TV app's tests need Qt, PySide6 and KDE Bigscreen UI (`tv/README.md`); the web tests need
Node 24 (`web/README.md`). The Android app and its tests live in their own repository.
What each level of testing may claim is in [docs/TEST-PLAN.md](docs/TEST-PLAN.md); what has
actually been run, and on what, is in [docs/REPORT.md](docs/REPORT.md) and
[tests/e2e/MATRIX.md](tests/e2e/MATRIX.md).

## Screens

| Screens | Source index | Pictures |
|---|---|---|
| T01–T20 (television) | [tv/docs/SCREENS.md](tv/docs/SCREENS.md) | `tv/docs/screens/`, `tv/docs/compare/` |
| P01–P24 (browser) | [web/docs/SCREENS.md](web/docs/SCREENS.md) | `web/docs/screens/`, `web/docs/screens/compare/` |
| P01–P23 (Android) | [couchloom-cast-android](https://github.com/Plasma-Bigscreen-Suite/couchloom-cast-android) | `docs/screens/` in that repository |

The supplied design is in [design/](design/START-HERE.md). Its pictures, names, codes and
addresses are sample data and are used in fixtures and screenshot tests only.
