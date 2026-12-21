#!/bin/sh
# Remove Couchloom Cast for this user. Settings, pairings and history are kept unless --purge.
set -eu
purge=0
[ "${1:-}" = "--purge" ] && purge=1
data=${XDG_DATA_HOME:-$HOME/.local/share}
config=${XDG_CONFIG_HOME:-$HOME/.config}
cache=${XDG_CACHE_HOME:-$HOME/.cache}
if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now couchloom-castd.service 2>/dev/null || true
fi
rm -f "$config/systemd/user/couchloom-castd.service"
command -v systemctl >/dev/null 2>&1 && systemctl --user daemon-reload 2>/dev/null || true
rm -f "$HOME/.local/bin/couchloom-cast" "$HOME/.local/bin/couchloom-castd" "$HOME/.local/bin/couchloom-cast-doctor"
rm -f "$data/applications/couchloom-cast.desktop" "$data/icons/hicolor/scalable/apps/couchloom-cast.svg"
rm -rf "$data/couchloom-cast/releases" "$data/couchloom-cast/current" "$cache/couchloom-cast"
if [ "$purge" = 1 ]; then
    # Pairings, the TV's identity (phones must pair again), history and settings.
    rm -rf "$config/couchloom-cast" "$data/couchloom-cast"
    echo "Couchloom Cast and all its data are removed."
else
    echo "Couchloom Cast is removed. Settings and pairings are kept; --purge removes them too."
fi
