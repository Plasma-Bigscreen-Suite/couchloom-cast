#!/bin/sh
# Remove Couchloom Cast for this user. Settings, pairings and history are kept unless --purge.
#   uninstall.sh [--purge]              the per-user install (install.sh --package/--source)
#   uninstall.sh --flatpak [--purge]    the Flatpak and its service (--purge: its data too)
# Each leaves the other install alone: the per-user uninstall keeps a unit that runs the Flatpak,
# and the updater (couchloom-cast-update and its units) goes with the install it serves.
set -eu
purge=0
flatpak_mode=0
for arg in "$@"; do
    case "$arg" in
    --purge) purge=1 ;;
    --flatpak) flatpak_mode=1 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done
data=${XDG_DATA_HOME:-$HOME/.local/share}
config=${XDG_CONFIG_HOME:-$HOME/.config}
cache=${XDG_CACHE_HOME:-$HOME/.cache}
unit=$config/systemd/user/couchloom-castd.service
app_id=io.github.plasmabigscreensuite.CouchloomCast
if [ -f "$unit" ] && grep -q "flatpak run" "$unit"; then
    unit_is_flatpak=1
else
    unit_is_flatpak=0
fi
stop_unit() {
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --user disable --now couchloom-castd.service 2>/dev/null || true
    fi
    rm -f "$unit"
    # The updater serves the install whose receiver this was.
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --user disable --now couchloom-cast-update.timer couchloom-cast-update.path 2>/dev/null || true
    fi
    for name in service timer path; do
        rm -f "$config/systemd/user/couchloom-cast-update.$name"
    done
    rm -f "$HOME/.local/bin/couchloom-cast-update"
    command -v systemctl >/dev/null 2>&1 && systemctl --user daemon-reload 2>/dev/null || true
}
if [ "$flatpak_mode" = 1 ]; then
    if [ "$unit_is_flatpak" = 1 ]; then
        stop_unit
        # The unit of 0.3.0 and older leaves the receiver running.
        sh "$(dirname "$0")/flatpak/stop-receiver.sh" || true
    fi
    if command -v flatpak >/dev/null 2>&1; then
        if [ "$purge" = 1 ]; then
            flatpak uninstall --user -y --noninteractive --delete-data "$app_id" || true
        else
            flatpak uninstall --user -y --noninteractive "$app_id" || true
        fi
    fi
    rm -rf "$HOME/.var/app/$app_id/data/couchloom-cast/update"
    if [ "$purge" = 1 ]; then
        rm -rf "$HOME/.var/app/$app_id"
        echo "Couchloom Cast's Flatpak and all its data are removed."
    else
        echo "Couchloom Cast's Flatpak is removed. Its settings and pairings are kept in ~/.var/app/$app_id; --purge removes them too."
    fi
    exit 0
fi
[ "$unit_is_flatpak" = 1 ] || stop_unit
rm -f "$HOME/.local/bin/couchloom-cast" "$HOME/.local/bin/couchloom-castd" "$HOME/.local/bin/couchloom-cast-doctor" \
    "$HOME/.local/bin/couchloom-cast-connect"
rm -f "$data/applications/couchloom-cast.desktop" "$data/icons/hicolor/scalable/apps/couchloom-cast.svg"
rm -rf "$data/couchloom-cast/releases" "$data/couchloom-cast/current" "$data/couchloom-cast/update" "$cache/couchloom-cast"
if [ "$purge" = 1 ]; then
    # Pairings, the TV's identity (phones must pair again), history and settings.
    rm -rf "$config/couchloom-cast" "$data/couchloom-cast"
    echo "Couchloom Cast and all its data are removed."
else
    echo "Couchloom Cast is removed. Settings and pairings are kept; --purge removes them too."
fi
