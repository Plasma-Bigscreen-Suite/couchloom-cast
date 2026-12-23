#!/bin/sh
# Run a command for the TV app in a private, offscreen session: private HOME and XDG_* dirs,
# its own D-Bus session (dbus-run-session), Qt's offscreen platform, low priority. Nothing of
# the machine's own session (bus, display, config, services) is touched.
#
#   tools/tv-run.sh python3 -m pytest tests
#
# Waits while the load average is above 4, so a live TV is never starved. COUCHLOOM_CAST_MAX_LOAD
# sets another limit (CI, where no TV runs, does not wait).
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd)
while [ "$(cut -d' ' -f1 /proc/loadavg | cut -d. -f1)" -ge "${COUCHLOOM_CAST_MAX_LOAD:-4}" ]; do
    echo "load is high; waiting" >&2
    sleep 20
done
PRIVATE=$(mktemp -d "${TMPDIR:-/tmp}/couchloom-cast-tv.XXXXXX")
# A portal started on the private bus may leave its document mount in the private runtime dir.
cleanup() {
    fusermount3 -u "$PRIVATE/runtime/doc" 2>/dev/null || true
    rm -rf "$PRIVATE" 2>/dev/null || true
}
trap cleanup EXIT INT TERM
mkdir -p "$PRIVATE/home" "$PRIVATE/config" "$PRIVATE/data" "$PRIVATE/cache" "$PRIVATE/state" "$PRIVATE/runtime"
chmod 700 "$PRIVATE/runtime"
export HOME="$PRIVATE/home"
export XDG_CONFIG_HOME="$PRIVATE/config"
export XDG_DATA_HOME="$PRIVATE/data"
export XDG_CACHE_HOME="$PRIVATE/cache"
export XDG_STATE_HOME="$PRIVATE/state"
export XDG_RUNTIME_DIR="$PRIVATE/runtime"
export XDG_CURRENT_DESKTOP="${XDG_CURRENT_DESKTOP_TEST:-KDE}"
unset WAYLAND_DISPLAY DISPLAY DBUS_SESSION_BUS_ADDRESS SESSION_MANAGER
SCREEN_W="${SCREEN_W:-1920}"
SCREEN_H="${SCREEN_H:-1080}"
printf '{"synchronousWindowSystemEvents": true, "screens": [{"name": "tv", "x": 0, "y": 0, "width": %s, "height": %s, "logicalDpi": 96, "dpr": 1}]}' \
    "$SCREEN_W" "$SCREEN_H" > "$PRIVATE/screens.json"
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM_TEST:-offscreen:configfile=$PRIVATE/screens.json}"
export QT_SCALE_FACTOR="${QT_SCALE_FACTOR:-1.5}"
export QT_QUICK_CONTROLS_STYLE="${QT_QUICK_CONTROLS_STYLE:-org.kde.desktop}"
export PYTHONDONTWRITEBYTECODE=1
export COUCHLOOM_CAST_PRIVATE="$PRIVATE"  # tests keep their temporary files in here too
export PYTHONPATH="$HERE/src${PYTHONPATH:+:$PYTHONPATH}"
cd "$HERE"
# Not `exec`: the shell has to stay to run the cleanup trap when the command ends.
status=0
nice -n 15 dbus-run-session -- "$@" || status=$?
exit "$status"
