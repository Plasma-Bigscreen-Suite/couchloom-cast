# Couchloom Cast as a Flatpak

One sandboxed app, `io.github.plasmabigscreensuite.CouchloomCast`, with everything Couchloom
Cast runs on a TV: the receiver (`couchloom-castd`), the TV app (`couchloom-cast`, the default
command), the web app the receiver serves, the doctor (`couchloom-cast-doctor`), mpv for the
direct player, KDE Bigscreen UI at the suite's pinned commit and layer-shell-qt. Each release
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
   one receiver runs.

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

## Update

Install the newer bundle the same way (`get.sh --flatpak` again); `install.sh` reinstalls and
restarts the service. A bundle is not tied to a Flatpak remote, so `flatpak update` does not
update it.

## Uninstall

```sh
sh packaging/uninstall.sh --flatpak            # keeps settings and pairings
sh packaging/uninstall.sh --flatpak --purge    # deletes them too
```

Without a checkout:

```sh
systemctl --user disable --now couchloom-castd.service; rm -f ~/.config/systemd/user/couchloom-castd.service; systemctl --user daemon-reload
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
modules (bigscreen-ui and layer-shell-qt use Qt-private symbols) move together.

**Python packages.** `requirements.in` lists the runtime dependencies of the five packages (not
PySide6, which the base app has); `lock.sh` locks them with hashes for every platform into
`requirements.txt`, at the versions of the CI lock. At build time `pydeps.py` turns each locked
pin into the wheel for each architecture (`only-arches`), with the sha256 from the lock, as
flatpak-builder sources (`python-deps.json`, not committed). The build installs them with
`pip install --no-index --require-hashes`: nothing is resolved and nothing is fetched during the
build. Couchloom Cast's own packages are then installed from the checkout with `--no-deps`.

**The background receiver.** The receiver must keep a cast alive when the TV view closes and
start with the TV's session. A Flatpak cannot install a systemd unit, so the host's user unit
(`couchloom-castd.service`, shipped in the Flatpak at `/app/share/couchloom-cast/`) runs
`flatpak run --command=couchloom-castd io.github.plasmabigscreensuite.CouchloomCast`, with
`Restart=on-failure`. It is wanted by `graphical-session.target`, so the session's display and
bus are known when the sandbox is made. The Background portal's autostart was not used: it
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
folder, no devices beyond the GPU, no system bus.

| Permission | Why |
|---|---|
| `--share=network` | Phones connect to the receiver (TLS on 8771, every interface); the browser upstream on 127.0.0.1:8772; mDNS announcements; Bigscreen Bridge's loopback WebSocket; Music Assistant, Immich and Home Assistant; the media the direct player streams. Listening needs the host's network namespace. |
| `--socket=wayland`, `--socket=fallback-x11`, `--share=ipc` | The TV app's window and mpv's video. X11 only where there is no Wayland. |
| `--device=dri` | Qt Quick and mpv render on the GPU; mpv decodes with VA-API. |
| `--socket=pulseaudio` | The direct player's sound (PipeWire's PulseAudio server). |
| `--own-name=org.bigscreen.Cast` | The session-bus name Home Assistant's bridge and the suite use to reach Couchloom Cast. |
| `--talk-name=org.bigscreen.Bridge` | Opening and controlling the TV apps, focus around decision surfaces, and starting Couchside and Stremio TV from the TV app. |
| `--talk-name=org.bigscreen.Remote` | Couchloom Remote: CEC wake and input switch, volume, the allow-listed navigation keys. |
| `--talk-name=org.bigscreen.Glance` | Glance toasts for new requests. |
| `--filesystem=xdg-config/bigscreen-bridge:ro` | Bigscreen Bridge's token (`config.json`), read only. |
| `--filesystem=xdg-config/kdeglobals:ro` | The person's colour scheme, so a high-contrast theme wins over the app's colours. Read only. |

Transfers, settings, pairings, history and the TV identity live in the sandbox's own
`~/.var/app/io.github.plasmabigscreensuite.CouchloomCast/`.

## What differs from the per-user install

- **AirPlay** needs `uxplay`, which is not in the Flatpak; the AirPlay switch stays unavailable.
- **Avahi.** mDNS is announced by the receiver itself over the network (zeroconf), not through
  the host's Avahi daemon.
- **Updates** come from a newer bundle, not `flatpak update` (no Flatpak remote is published).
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
running offscreen; the doctor inside and from the host; the bundled mpv playing a file; the web
app, icons and licences inside; `appstreamcli validate` and `desktop-file-validate` on the
installed metainfo and desktop entry.

To update the Python lock: edit `requirements.in`, then `sh packaging/flatpak/lock.sh`.
