#!/bin/sh
# Couchloom Cast installer, per user, no root.
#
#   install.sh --package DIR    install the wheels of a release (what get.sh unpacked)
#   install.sh --source DIR     install from a checkout (development)
#   install.sh --flatpak FILE   install the release's Flatpak bundle (get.sh --flatpak)
#   options: --version V   --no-start (do not enable or start the services)
#            --no-auto-update (no nightly update; Update now on the TV still works)
#            --skip-python (layout, units, desktop entry and checks only; for tests)
#
# Folders: ~/.local/share/couchloom-cast/releases/<version> (virtual environment), "current" link,
# ~/.local/bin/couchloom-cast (TV app), couchloom-castd, couchloom-cast-doctor and
# couchloom-cast-connect (Music Assistant from a terminal), the user unit couchloom-castd.service,
# the desktop entry and icon. Settings, pairings and history stay in ~/.config/couchloom-cast and
# ~/.local/share/couchloom-cast/*.db and are never touched here.
#
# Updates (both installs, README "Updates"): ~/.local/bin/couchloom-cast-update and the user units
# couchloom-cast-update.service, .timer (every night) and .path (the TV app's Update now). The
# timer is enabled unless --no-auto-update, or unless it was turned off before (a reinstall keeps
# it off).
#
# The Flatpak (--flatpak, packaging/flatpak/README.md): `flatpak install --user` of the bundle
# (Flathub is added for its runtime), the user unit couchloom-castd.service that runs
# `flatpak run --command=couchloom-castd`, read out of the installed Flatpak, and, once, a copy of
# a per-user install's settings, pairings and TV identity into the Flatpak's own folders. The
# Flatpak's unit replaces the per-user install's, so only one receiver runs.
set -eu

package=""
source_dir=""
bundle=""
version=""
start=1
auto_update=1
python_install=1
while [ $# -gt 0 ]; do
    case "$1" in
    --package) package=$2; shift 2 ;;
    --source) source_dir=$2; shift 2 ;;
    --flatpak) bundle=$2; shift 2 ;;
    --version) version=$2; shift 2 ;;
    --no-start) start=0; shift ;;
    --no-auto-update) auto_update=0; shift ;;
    --skip-python) python_install=0; shift ;;
    -h | --help) sed -n '2,28p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done

if [ "$(id -u)" = 0 ]; then
    echo "Run this as the television's user, not as root." >&2
    exit 1
fi

# The updater's units: enabled when the services are started. The timer stays off when asked, or
# when it was off before this (re)install; the path unit (Update now) is always on.
enable_updates() {
    command -v systemctl >/dev/null 2>&1 || return 0
    if [ "$auto_update" = 1 ] && [ "$timer_was_off" = 0 ]; then
        systemctl --user enable --now couchloom-cast-update.timer ||
            echo "Warning: the nightly update could not be turned on." >&2
    else
        systemctl --user disable --now couchloom-cast-update.timer 2>/dev/null || true
        echo "Nightly updates are off. Turn them on: systemctl --user enable --now couchloom-cast-update.timer"
    fi
    systemctl --user enable --now couchloom-cast-update.path ||
        echo "Warning: Update now on the TV will not work (couchloom-cast-update.path did not start)." >&2
}
timer_was_off=0
if [ -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/couchloom-cast-update.timer" ] &&
    command -v systemctl >/dev/null 2>&1 && ! systemctl --user -q is-enabled couchloom-cast-update.timer 2>/dev/null; then
    timer_was_off=1
fi

if [ -n "$bundle" ]; then
    app_id=io.github.plasmabigscreensuite.CouchloomCast
    [ -f "$bundle" ] || { echo "No such Flatpak bundle: $bundle" >&2; exit 2; }
    command -v flatpak >/dev/null 2>&1 || { echo "Couchloom Cast's Flatpak needs flatpak." >&2; exit 1; }
    data=${XDG_DATA_HOME:-$HOME/.local/share}
    config=${XDG_CONFIG_HOME:-$HOME/.config}
    units=$config/systemd/user
    var=$HOME/.var/app/$app_id
    umask 077
    # The runtime (org.kde.Platform) comes from Flathub; the bundle names it as its runtime repo.
    flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
    flatpak install --user -y --noninteractive --reinstall "$bundle"
    # Once: a per-user install's settings, pairings and the TV's identity move with it, so phones
    # stay paired. The per-user files stay where they are (uninstall.sh removes them).
    if [ -d "$config/couchloom-cast" ] && [ ! -e "$var/config/couchloom-cast" ]; then
        mkdir -p "$var/config"
        cp -Rp "$config/couchloom-cast" "$var/config/couchloom-cast"
        echo "Copied the settings and pairings of the per-user install into the Flatpak."
    fi
    if [ -d "$data/couchloom-cast" ] && [ ! -e "$var/data/couchloom-cast" ]; then
        mkdir -p "$var/data/couchloom-cast"
        for item in "$data/couchloom-cast"/* "$data/couchloom-cast"/.[!.]*; do
            [ -e "$item" ] || continue
            case "${item##*/}" in releases | current | update) continue ;; esac  # the per-user program
            cp -Rp "$item" "$var/data/couchloom-cast/"
        done
    fi
    mkdir -p "$units"
    flatpak run --command=cat "$app_id" /app/share/couchloom-cast/couchloom-castd.service > "$units/couchloom-castd.service.new"
    grep -q "flatpak run --command=couchloom-castd $app_id" "$units/couchloom-castd.service.new" ||
        { rm -f "$units/couchloom-castd.service.new"; echo "The Flatpak has no service file." >&2; exit 1; }
    chmod 0644 "$units/couchloom-castd.service.new"
    mv "$units/couchloom-castd.service.new" "$units/couchloom-castd.service"
    # The updater and its units, as this Flatpak carries them. They run on the host with its
    # python3 (flatpak install and restarting the receiver cannot be done from inside the sandbox).
    updates=1
    mkdir -p "$HOME/.local/bin"
    for name in couchloom-cast-update.service couchloom-cast-update.timer couchloom-cast-update.path couchloom-cast-update; do
        case "$name" in *.*) dest=$units/$name; mode=0644 ;; *) dest=$HOME/.local/bin/$name; mode=0755 ;; esac
        if flatpak run --command=cat "$app_id" "/app/share/couchloom-cast/$name" > "$dest.new" 2>/dev/null && [ -s "$dest.new" ]; then
            chmod "$mode" "$dest.new"
            mv "$dest.new" "$dest"
        else
            rm -f "$dest.new"
            updates=0
        fi
    done
    if ! command -v python3 >/dev/null 2>&1; then
        echo "Warning: automatic updates need python3 on the TV; update with get.sh --flatpak instead." >&2
        updates=0
    elif [ "$updates" = 0 ]; then
        echo "Warning: this Flatpak carries no updater; update with get.sh --flatpak instead." >&2
    else
        "$HOME/.local/bin/couchloom-cast-update" --init || echo "Warning: the updater could not read the installed version." >&2
    fi
    if [ "$start" = 1 ] && command -v systemctl >/dev/null 2>&1; then
        systemctl --user daemon-reload || echo "Warning: systemctl --user is not available." >&2
        systemctl --user enable --now couchloom-castd.service ||
            echo "Warning: couchloom-castd did not start; run: flatpak run --command=couchloom-cast-doctor $app_id" >&2
        systemctl --user restart couchloom-castd.service 2>/dev/null || true
        [ "$updates" = 0 ] || enable_updates
    fi
    echo "Couchloom Cast's Flatpak is installed. Open Couchloom Cast on the TV to pair a phone."
    exit 0
fi
here=$(cd "$(dirname "$0")" && pwd)
[ -n "$package$source_dir" ] || source_dir=$(cd "$here/.." && pwd)
root=${package:-$source_dir}
[ -n "$version" ] || version=$(cat "$root/VERSION" 2>/dev/null || echo 0.0.0-dev)
case "$version" in *[!A-Za-z0-9.+-]*) echo "Bad version: $version" >&2; exit 2 ;; esac

data=${XDG_DATA_HOME:-$HOME/.local/share}
config=${XDG_CONFIG_HOME:-$HOME/.config}
share=$data/couchloom-cast
# A new folder per install: a venv cannot move, and the running release is never overwritten.
release=$share/releases/$version-$(date +%Y%m%d%H%M%S)
bin=$HOME/.local/bin
units=$config/systemd/user
umask 077
mkdir -p "$share/releases" "$bin" "$units" "$data/applications" "$data/icons/hicolor/scalable/apps"

warn() { printf 'Warning: %s\n' "$*" >&2; }

# Python 3.12: the receiver and the TV app are tested with it (the TV runs 3.12.3).
python=""
for candidate in python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1 &&
        "$candidate" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' 2>/dev/null; then
        python=$(command -v "$candidate")
        break
    fi
done

if [ "$python_install" = 1 ]; then
    [ -n "$python" ] || { echo "Couchloom Cast needs Python 3.12 (python3.12)." >&2; exit 1; }
    "$python" -m venv "$release"
    pip="$release/bin/python -m pip --disable-pip-version-check -q"
    if [ -n "$package" ]; then
        # Only the release's own wheels and their pinned dependencies (wheels/requirements.txt).
        $pip install --no-index --find-links "$package/wheels" -r "$package/wheels/requirements.txt"
    else
        for part in protocol receiver media adapters integrations tv; do
            [ -f "$source_dir/$part/pyproject.toml" ] || continue
            # media's extra is aiortc: without it phones cannot mirror their screen.
            case "$part" in media) extra="[mirror]" ;; *) extra="" ;; esac
            $pip install "$source_dir/$part$extra"
        done
    fi
    # The TV app ships as source until it has its own package.
    if [ ! -f "$root/tv/pyproject.toml" ] && [ -d "$root/tv/src/couchloom_cast_tv" ]; then
        mkdir -p "$release/share"
        cp -R "$root/tv/src/couchloom_cast_tv" "$release/share/"
        site=$("$release/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
        echo "$release/share" > "$site/couchloom-cast-tv.pth"
    fi
else
    mkdir -p "$release/bin"
fi
ln -sfn "releases/${release##*/}" "$share/current"

cat > "$bin/couchloom-cast" <<EOF
#!/bin/sh
exec "$share/current/bin/python" -m couchloom_cast_tv "\$@"
EOF
ln -sfn "$share/current/bin/couchloom-castd" "$bin/couchloom-castd"
ln -sfn "$share/current/bin/couchloom-cast-connect" "$bin/couchloom-cast-connect"
install -m 0755 "$here/doctor/couchloom_cast_doctor.py" "$bin/couchloom-cast-doctor"
install -m 0755 "$here/update/couchloom_cast_update.py" "$bin/couchloom-cast-update"
chmod 0755 "$bin/couchloom-cast"

# The Flatpak's receiver outlives its service (packaging/flatpak/stop-receiver.sh): it is stopped
# below, before this install's receiver needs the ports.
was_flatpak=0
if grep -qs "flatpak run" "$units/couchloom-castd.service"; then was_flatpak=1; fi
install -m 0644 "$here/systemd/couchloom-castd.service" "$units/couchloom-castd.service"
for unit in couchloom-cast-update.service couchloom-cast-update.timer couchloom-cast-update.path; do
    install -m 0644 "$here/systemd/$unit" "$units/$unit"
done
install -m 0644 "$here/desktop/couchloom-cast.desktop" "$data/applications/couchloom-cast.desktop"
icon=$root/tv/src/couchloom_cast_tv/data/couchloom-cast.svg
if [ -f "$icon" ]; then
    install -m 0644 "$icon" "$data/icons/hicolor/scalable/apps/couchloom-cast.svg"
else
    warn "the app icon was not found; the menu shows a generic one."
fi
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$data/applications" || true

# KDE Bigscreen UI: only the TV app's screens need it; the receiver never does. Warn, never fail.
qml_found=0
for dir in "$data/bigscreen-suite/bigscreen-ui/lib"/*/qml /usr/lib/*/qt6/qml /usr/lib/qt6/qml /usr/lib64/qt6/qml; do
    [ -f "$dir/org/kde/bigscreen/ui/qmldir" ] && qml_found=1
done
if [ "$qml_found" = 0 ]; then
    warn "KDE Bigscreen UI (org.kde.bigscreen.ui) is not installed, so the Couchloom Cast app will
show only a message. Casting from phones keeps working. To see what to install,
run: bigscreen-suite doctor"
fi
command -v mpv >/dev/null 2>&1 || warn "mpv is not installed: direct videos and music files cannot play on this TV, and phones cannot mirror their screen."
if [ "$python_install" = 1 ] && ! "$release/bin/python" -c 'import ctypes; ctypes.CDLL("libpulse-simple.so.0")' 2>/dev/null; then
    warn "libpulse-simple is not installed (libpulse0 on KDE neon): a phone's screen is mirrored without its sound."
fi

if [ "$start" = 1 ] && command -v systemctl >/dev/null 2>&1; then
    if [ "$was_flatpak" = 1 ]; then
        systemctl --user stop couchloom-castd.service 2>/dev/null || true
        sh "$here/flatpak/stop-receiver.sh" || true
    fi
    systemctl --user daemon-reload || warn "systemctl --user is not available; start couchloom-castd yourself."
    systemctl --user enable --now couchloom-castd.service ||
        warn "couchloom-castd did not start; run: couchloom-cast-doctor"
    systemctl --user restart couchloom-castd.service 2>/dev/null || true
    enable_updates
fi
# The updater's state.json, which the TV shows, starts with the installed version.
if command -v python3 >/dev/null 2>&1; then
    "$bin/couchloom-cast-update" --init || warn "the updater could not read the installed version."
else
    warn "automatic updates need python3; update with get.sh instead."
fi

# Older releases: keep the current one and the one before it.
# shellcheck disable=SC2012 # folder names are versions and timestamps written above
ls -1t "$share/releases" 2>/dev/null | tail -n +3 | while read -r old; do
    [ "$old" = "${release##*/}" ] || rm -rf "${share:?}/releases/$old"
done
echo "Couchloom Cast $version is installed. Open Couchloom Cast on the TV to pair a phone."
