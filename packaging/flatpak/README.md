# Couchloom Cast as a Flatpak

One sandboxed app, `io.github.plasmabigscreensuite.CouchloomCast`, with everything Couchloom
Cast runs on a TV: the receiver (`couchloom-castd`), the TV app (`couchloom-cast`, the default
command), the web app the receiver serves, the doctor (`couchloom-cast-doctor`), mpv for the
direct player, UxPlay for AirPlay, KDE Bigscreen UI at the suite's pinned commit and layer-shell-qt. Each release
attaches `couchloom-cast-X.Y.Z-x86_64.flatpak` and its `.sha256`.

## Install

Per user, no root. Needs `flatpak`, `curl` and a systemd user session (Plasma Bigscreen has both):

```sh
curl -fsSL https://github.com/Plasma-Bigscreen-Suite/couchloom-cast/releases/latest/download/get.sh | sh -s -- --flatpak
```

`get.sh --flatpak` downloads `install.sh`, the bundle and their checksums, checks both, then runs
`install.sh --flatpak BUNDLE`, which:

1. adds Flathub for the user (the bundle names it as its runtime's repository) and runs
   `flatpak install --user` of the bundle, which also fetches `org.kde.Platform//6.11`;
2. once, when a per-user install exists and the Flatpak has no settings yet, copies its settings,
   pairings, TV identity and history into `~/.var/app/io.github.plasmabigscreensuite.CouchloomCast/`,
   so phones stay paired;
3. writes the host's user unit `~/.config/systemd/user/couchloom-castd.service` (read out of the
   installed Flatpak) and enables and starts it. It replaces a per-user install's unit, so only
   one receiver runs;
4. copies the updater (`~/.local/bin/couchloom-cast-update`) and its units
   (`couchloom-cast-update.service`, `.timer`, `.path`) out of the Flatpak the same way and
   enables the timer and the path unit ([Updates](#updates)). They need `python3` on the host;
   without it the install says so and goes on without automatic updates.

From a downloaded bundle instead:

```sh
sh install.sh --flatpak couchloom-cast-X.Y.Z-x86_64.flatpak
```

Or by hand, with nothing but `flatpak` and `systemctl`:

```sh
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --user -y couchloom-cast-X.Y.Z-x86_64.flatpak
mkdir -p ~/.config/systemd/user && flatpak run --command=cat io.github.plasmabigscreensuite.CouchloomCast /app/share/couchloom-cast/couchloom-castd.service > ~/.config/systemd/user/couchloom-castd.service && systemctl --user daemon-reload && systemctl --user enable --now couchloom-castd.service
```

Check it:

```sh
flatpak run --command=couchloom-cast-doctor io.github.plasmabigscreensuite.CouchloomCast
```

The launcher shows **Couchloom Cast**; `flatpak run io.github.plasmabigscreensuite.CouchloomCast`
opens the TV app.

## Updates

A bundle is not tied to a Flatpak remote, so `flatpak update` does not update it. The host's
updater does instead, every night (`couchloom-cast-update.timer`, 03:00 plus up to an hour) and
when **Update now** is pressed in TV preferences: it reads the release on GitHub, downloads
`couchloom-cast-X.Y.Z-ARCH.flatpak` and its `.sha256`, checks it, runs
`flatpak install --user --bundle --noninteractive --or-update` (settings and pairings stay; flatpak
refuses a bundle of the commit already installed, which never happens for a newer release), refreshes
its own copy and the units from the new Flatpak, and restarts `couchloom-castd.service`. It waits while something plays
(Update now asks on the TV first). Installing the newer bundle by hand (`get.sh --flatpak` again)
still works.

```sh
couchloom-cast-update --now                                  # update now, from the host
systemctl --user disable --now couchloom-cast-update.timer   # no nightly updates
journalctl --user -u couchloom-cast-update                   # what it did
```

**How Update now reaches the host.** The button is in the sandboxed TV app; installing a Flatpak
and restarting the receiver's host unit can only be done on the host. The options were:

| Way | What the sandbox would get |
|---|---|
| `flatpak-spawn --host couchloom-cast-update` | `--talk-name=org.freedesktop.Flatpak`: any command on the host, as the user. A sandbox escape by design. |
| Start the unit over D-Bus | `--talk-name=org.freedesktop.systemd1`: start, stop and change every user unit. |
| **A file in the app's own data folder** (chosen) | Nothing new. |

The receiver writes `update/request` (`{"force", "at"}`) into its own data folder, which the
sandbox always may write and which the host sees as
`~/.var/app/io.github.plasmabigscreensuite.CouchloomCast/data/couchloom-cast/update/`. The host's
`couchloom-cast-update.path` (`PathExists=` that file) starts the updater, which removes the
request at once, so each press runs it once. The updater writes `update/state.json` (step, last
result, versions) into the same folder; the receiver reads it every 2 seconds and sends it to the
TV app (CONTRACT section 12). The worst a compromised sandbox can do this way is ask for an
update to GitHub's latest release of this repository, checked against its checksum, which the
timer does every night anyway. The same files, under `~/.local/share/couchloom-cast/update/`,
serve the per-user install, so both share one updater and one set of units.

**After a start-up.** When the last run did not end with the TV up to date, the receiver leaves the
same request by itself, with `"auto": true`, a minute after it starts or the TV wakes. The updater
treats it as a night run: not with automatic updates or the host's timer off, never while something plays.

**Busy.** Before installing, the updater asks the receiver over its socket
(`$XDG_RUNTIME_DIR/app/<app id>/couchloom-cast/ui.sock`, `update.status`) whether something is
playing, mirroring or receiving a file, or a phone's request to the assistant runs. A night run waits; Update now while something plays
is refused by the receiver until the person confirms on the TV (`force`).

## Uninstall

```sh
sh packaging/uninstall.sh --flatpak            # keeps settings and pairings
sh packaging/uninstall.sh --flatpak --purge    # deletes them too
```

Without a checkout:

```sh
systemctl --user disable --now couchloom-castd.service; rm -f ~/.config/systemd/user/couchloom-castd.service; systemctl --user daemon-reload
systemctl --user disable --now couchloom-cast-update.timer couchloom-cast-update.path; rm -f ~/.config/systemd/user/couchloom-cast-update.* ~/.local/bin/couchloom-cast-update
flatpak uninstall --user -y io.github.plasmabigscreensuite.CouchloomCast    # add --delete-data to remove settings and pairings
```

## Decisions

**App ID.** `io.github.plasmabigscreensuite.CouchloomCast`: the suite's GitHub organisation
reversed, as the Android app's `io.github.plasmabigscreensuite.couchloomcast`, in the
Flathub-style CamelCase of its name. The desktop entry, icon, metainfo and Wayland app id all use
it.

**Runtime.** `org.kde.Platform//6.11` with the base app `io.qt.PySide.BaseApp//6.11` (PySide6
built against this runtime's Qt, as Couchside does). KDE Bigscreen UI, Kirigami (in the runtime),
layer-shell-qt and PySide6 then share one Qt, which the QML plugins need. The runtime's Python is
3.13; CI also tests the packages on 3.12. The runtime has FFmpeg but no mpv, libass,
libplacebo, LuaJIT, libXpresent, layer-shell-qt or KDE Bigscreen UI, so those are built here from
pinned commits or checksummed tarballs. `runtime-version`, `base-version` and the two Qt
modules (bigscreen-ui and layer-shell-qt use Qt-private symbols) move together. The base app's
Qt WebEngine and Qt WebView, and the LLVM and libclang only PySide's code generator uses, are
removed (`cleanup-commands`): nothing here loads them, and they were more than half of the app.

**Python packages.** `requirements.in` lists the runtime dependencies of the five packages (not
PySide6, which the base app has); `lock.sh` locks them with hashes for every platform into
`requirements.txt`, at the versions of the CI lock. At build time `pydeps.py` turns each locked
pin into the wheel for each architecture (`only-arches`), with the sha256 from the lock, as
flatpak-builder sources (`python-deps.json`, not committed). The build installs them with
`pip install --no-index --require-hashes`: nothing is resolved and nothing is fetched during the
build. Couchloom Cast's own packages are then installed from the checkout with `--no-deps`.
yt-dlp has a lock of its own, `packaging/yt-dlp/requirements.txt`, which `pydeps.py` reads as
well (below).

**yt-dlp.** Twitch and Vimeo links play in the direct player with the stream yt-dlp finds
(`adapters/src/couchloom_adapters/resolvers/site_streams.py`). It is the pure-Python wheel with no
extras and no dependencies, and it is allowed to do exactly this:

- read the public metadata of a Twitch channel, video or clip or a Vimeo video
  (`--dump-single-json`): never download, never a playlist;
- only with the extractors `twitch:stream`, `twitch:vod`, `twitch:clips` and `vimeo`
  (`--use-extractors`), on an address the receiver rebuilt from the link's id on the site's own
  host; never YouTube (VacuumTube plays it), never any other page, never its generic reader;
- no cookies, `.netrc`, accounts or passwords, no geo-bypass (`--xff never`), no configuration
  files (`--ignore-config`), no plugins, no JavaScript runtimes and no remote components fetched at
  run time; its cache in `~/.var/app/<app id>/cache/couchloom-cast/yt-dlp`;
- in a process of its own with a minimal environment, killed after 12 seconds or 4 MiB of
  output, at most two at a time;
- every request it makes goes through the direct player's filtering proxy, which refuses
  addresses that are not public, exactly as for mpv. The stream it returns is then checked like
  any shared media address (every redirect hop, the first bytes, HLS/DASH nested hosts, no DRM)
  and is never stored: the queue and history keep the page, and the stream is found again when
  the item starts. mpv itself still runs with `--ytdl=no`.

Sites change their pages often and an older yt-dlp then stops finding their streams, so it is
updated more often than anything else: Dependabot checks its lock daily, without the usual
seven-day cooldown, the update is auto-merged once CI passes, and every merge to `main` is a
release that the nightly updater installs. A broken yt-dlp never breaks a cast: the link opens in
the browser as it would without yt-dlp, with the reason. The doctor prints the bundled version.

**AirPlay.** UxPlay (pinned tag and commit, GPL-3.0-or-later) is built from source as a program
of its own: the receiver starts it and reads its output, nothing links to it, and Couchloom Cast's code
stays MIT. Its licence, and those of llhttp (MIT, inside it), libplist (LGPL-2.1-or-later) and Avahi's
DNS-SD library (LGPL-2.1-or-later), are in `/app/share/licenses/<app id>/`. The runtime lacks only those
two libraries. It has OpenSSL and every GStreamer element UxPlay uses: H.264, H.265, AAC and ALAC from
gst-libav, VA-API (`vah264dec`, used when the GPU offers it), playbin3 with HLS, `waylandsink` and
`pulsesink`. `-DNO_MARCH_NATIVE=ON` keeps the build from being tuned to the build machine's processor.

Dependabot does not read Flatpak manifests, so `.github/workflows/uxplay-update.yml` looks for a newer
UxPlay every day (`packaging/uxplay/couchloom_uxplay_bump.py`): a full release that is a week old gets a
pull request that changes the tag and the commit. CI builds that UxPlay into the Flatpak, runs it under
the receiver, kills it and expects it back. These pull requests are not merged by themselves, unlike
yt-dlp's: the receiver knows what UxPlay does only from the lines it prints, so somebody should read
what changed. Merging makes a release, which the nightly updater installs. By hand:
`python3 packaging/uxplay/couchloom_uxplay_bump.py --write` (needs `gh`).

**The background receiver.** The receiver must keep a cast alive when the TV view closes and
start with the TV's session. A Flatpak cannot install a systemd unit, so the host's user unit
(`couchloom-castd.service`, shipped in the Flatpak at `/app/share/couchloom-cast/`) runs
`flatpak run --command=couchloom-castd io.github.plasmabigscreensuite.CouchloomCast`, with
`Restart=on-failure`. It is wanted by `graphical-session.target`, so the session's display and
bus are known when the sandbox is made.

`flatpak run` moves itself out of the service into a scope of its own
(`app-flatpak-<app id>-<pid>.scope`), so systemd alone cannot stop the receiver: it would signal only
the outer `bwrap`, and the receiver would keep running and hold ports 8771 and 8772. The unit's
`ExecStop=` therefore runs `stop-receiver.sh` out of the installed Flatpak. It finds the receiver's
process by its name, its command line and the app id in its sandbox's `.flatpak-info`, sends it
SIGTERM, and SIGKILL after 10 seconds. `ExecStartPre=` runs it too, so a receiver left behind (by the
unit of 0.3.0 and older, which could not stop it) is ended before the new one needs the ports.
The other ways were:

| Way | Why not |
|---|---|
| `flatpak kill <app id>` | Kills every instance, the TV app's too. |
| `flatpak kill <instance>` | SIGKILL at once, for the whole sandbox: no clean end, and a TV app the receiver opened in it goes too. |
| `flatpak run --die-with-parent` | The same SIGKILL for the whole sandbox, also when the receiver ends by itself. |
| Stopping the scope | SIGTERM to everything in it, a TV app the receiver opened included; the scope's name is flatpak's own business. |

The Background portal's autostart was not used: it
starts the app's default command at login, gives no restarts, and cannot run a second command.

**Finding each other.** Flatpak gives every sandbox instance its own `XDG_RUNTIME_DIR`; only
`$XDG_RUNTIME_DIR/app/<app id>/` is shared between instances and with the host. The receiver and
the TV app put `couchloom-cast/ui.sock` there (protocol CONTRACT section 11). The TV app checks
that the socket answers; if not, it starts the receiver with `flatpak-spawn couchloom-castd`
(a new instance of this same app, through the Flatpak portal, which every app may use). The
receiver starts the TV app for decision surfaces as `couchloom-cast` in its own sandbox.

**Host apps.** Inside the sandbox nothing on the host can be started directly. The TV app checks
whether Couchside or Stremio TV is installed, and starts them, through Bigscreen Bridge
(`org.bigscreen.Bridge`, `Control.Execute`: `get_state` and `focus`), which already opens and
controls every TV app for the receiver's adapters. The browser adapter opens web pages with
`xdg-open`, which the OpenURI portal handles. So neither `--talk-name=org.freedesktop.Flatpak` nor
`flatpak-spawn --host` is needed.

**The doctor** knows three installs: per user, the Flatpak seen from the host (`--install
flatpak`; files inside `flatpak info --show-location`, the service judged by the host unit), and
inside the sandbox (`--install sandbox`, chosen by itself when `/.flatpak-info` exists; the
service is judged by its socket answering, since `systemctl` is out of reach).

## Permissions

Each permission in the manifest and why it is needed. Nothing else of the host is visible: no home
folder (one folder of Couchside's settings, read only), no devices beyond the GPU, and one name on the system bus.

| Permission | Why |
|---|---|
| `--share=network` | Phones connect to the receiver (TLS on 8771, every interface); AirPlay (TCP and UDP 7100-7102); the browser upstream on 127.0.0.1:8772, and TLS on 8773 only while the owner has set a reverse proxy on another computer; mDNS announcements; Bigscreen Bridge's loopback WebSocket; Music Assistant, Immich and Home Assistant; the media the direct player streams. Listening needs the host's network namespace. |
| `--socket=wayland`, `--socket=fallback-x11`, `--share=ipc` | The TV app's window, mpv's and UxPlay's video. X11 only where there is no Wayland. |
| `--device=dri` | Qt Quick and mpv render on the GPU; mpv and UxPlay decode with VA-API. |
| `--socket=pulseaudio` | The direct player's, AirPlay's and a mirrored phone's sound, the last through the runtime's own `libpulse-simple` (PipeWire's PulseAudio server). |
| `--own-name=org.bigscreen.Cast` | The session-bus name Home Assistant's bridge and the suite use to reach Couchloom Cast. |
| `--talk-name=org.bigscreen.Bridge` | Opening and controlling the TV apps, focus around decision surfaces, and starting Couchside and Stremio TV from the TV app. |
| `--talk-name=org.bigscreen.Remote` | Couchloom Remote: CEC wake and input switch, volume, the allow-listed navigation keys. |
| `--talk-name=org.bigscreen.Glance` | Glance toasts for new requests. |
| `--talk-name=org.bigscreen.Ambient` | Ends a screen saver (Couchloom Ambient) that already shows when a phone's screen or an iPhone's AirPlay session starts (`stop` only). Holding it off meanwhile goes through the desktop portal and needs no permission. |
| `--talk-name=org.bigscreen.Assist` | The TV's assistant (Couchloom Assist): the speech or typed request of a paired phone the owner allowed (`Open`), and whether it can be used (`get_state`). `Open` hands over one end of a private socket, which passes the sandbox's bus proxy, so the assistant needs no `--filesystem` here. |
| `--system-talk-name=org.freedesktop.Avahi` | UxPlay registers `_airplay._tcp` and `_raop._tcp` with the host's `avahi-daemon`; the receiver asks it whether the name is really on the network before it says so. Avahi can also browse the network's services, which `--share=network` allows anyway. |
| `--talk-name=org.freedesktop.ScreenSaver` | Keeps the screen on while an iPhone mirrors or plays a video (`Inhibit`, `UnInhibit`). |
| `--filesystem=xdg-config/bigscreen-bridge:ro` | Bigscreen Bridge's token (`config.json`), read only. |
| `--filesystem=~/.var/app/io.github.shreyasajj.Couchside/config/couchside:ro` | **This lets the receiver read Couchside's sign-in to Music Assistant**: the server's address and the token, which can control everything Music Assistant does. Read only; nothing of Couchside's is changed. It is there so that music can be connected on the TV without typing a long token with a remote. The receiver reads it only when a person at the TV chooses "Use Couchside's sign-in" (or runs `couchloom-cast-connect … --from-couchside`), then keeps its own copy (0600) and never shows or logs it. The whole folder, not single files, because Couchside replaces those. Take it away with `flatpak override --user --nofilesystem='~/.var/app/io.github.shreyasajj.Couchside/config/couchside' io.github.plasmabigscreensuite.CouchloomCast`; the sign-in is then typed. |
| `--filesystem=xdg-config/kdeglobals:ro` | The person's colour scheme, so a high-contrast theme wins over the app's colours. Read only. |

Transfers, settings, pairings, history and the TV identity live in the sandbox's own
`~/.var/app/io.github.plasmabigscreensuite.CouchloomCast/`. Updates need no permission at all
([Updates](#updates)): no `org.freedesktop.Flatpak`, no `flatpak-spawn --host`, no
`org.freedesktop.systemd1`.

## What differs from the per-user install

- **AirPlay** is part of the Flatpak and on after the install, with a PIN for each new device; the
  per-user install uses the distribution's `uxplay` when there is one, and starts with AirPlay off.
- **Avahi.** The receiver announces `_couchloom-cast._tcp` itself over the network (zeroconf), as in
  the per-user install; only AirPlay goes through the host's Avahi daemon. Both share UDP 5353.
- **Updates** come from a newer bundle installed by the host's updater ([Updates](#updates)),
  not `flatpak update` (no Flatpak remote is published).
- **Architectures.** Releases carry an x86_64 bundle. `build.sh --arch aarch64` builds one for
  ARM (the lock and `pydeps.py` cover both).

## Build

```sh
sh packaging/flatpak/build.sh [--version X.Y.Z] [--arch ARCH] OUT
```

Needs `flatpak`, `flatpak-builder`, `git` and Python with `packaging`; installs the SDK, the
runtime and the base app for the user, and writes `couchloom-cast-VERSION-ARCH.flatpak` and its
`.sha256` into `OUT`. Set `WORK=folder` to keep flatpak-builder's downloads and build cache. In a
container it needs `--privileged` (bubblewrap); the script already passes
`--disable-rofiles-fuse`.

Bundle tests (marker `flatpak`; the CI job `flatpak` runs them on every push and pull request):

```sh
COUCHLOOM_CAST_FLATPAK_BUNDLE=OUT/couchloom-cast-dev-x86_64.flatpak \
    dbus-run-session -- python -m pytest packaging/tests/integration -m flatpak
```

They install the bundle into a private user installation and check: `couchloom-castd
--version`; the imports and the three plugins; Kirigami, KDE Bigscreen UI and layer-shell-qt
loading offscreen; the receiver in fixture mode answering on its socket and over HTTP; the TV app
running offscreen; the doctor inside and from the host; the bundled mpv playing a file and taking a
mirrored screen's pictures; `couchloom-cast-connect` reaching the receiver; UxPlay starting, its
GStreamer elements and licences; the web app, icons and licences inside; `appstreamcli validate` and
`desktop-file-validate` on the installed metainfo and desktop entry.

One of them runs the receiver's unit in your own `systemd --user`, because `flatpak run` talks to no
other: the unit of 0.3.0 leaving its receiver behind, the update from it, restarting, stopping, and
a receiver that hangs. Another one runs the bundled UxPlay in it, with the machine's Avahi, and kills
it. Both are skipped unless `COUCHLOOM_CAST_TEST_USER_MANAGER=1` is set. Never set
that on a TV: it takes the place of `couchloom-castd.service`.

To update the Python lock: edit `requirements.in`, then `sh packaging/flatpak/lock.sh`.
