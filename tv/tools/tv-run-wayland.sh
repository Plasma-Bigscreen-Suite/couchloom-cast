#!/bin/sh
# Like tv-run.sh, but inside a nested, private KWin (kwin_wayland --virtual) with its own
# Wayland socket, so Qt Quick renders with the GPU (shadows, blur, layer-shell surfaces)
# instead of the offscreen software renderer. Private HOME, XDG_* dirs and D-Bus session; the
# TV's own session, display and services are never touched.
#
#   tools/tv-run-wayland.sh python3 tools/shoot.py OUT T02=household-owner
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd)
while [ "$(cut -d' ' -f1 /proc/loadavg | cut -d. -f1)" -ge 4 ]; do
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
export XDG_CURRENT_DESKTOP=KDE
# messages to our stderr, never to the system journal
export QT_FORCE_STDERR_LOGGING=1
unset WAYLAND_DISPLAY DISPLAY DBUS_SESSION_BUS_ADDRESS SESSION_MANAGER QT_QPA_PLATFORM
SOCKET="couchloom-test-$$"
W="${SCREEN_W:-1920}"
H="${SCREEN_H:-1080}"
STATUS="$PRIVATE/status"
cat > "$PRIVATE/session.sh" <<INNER
#!/bin/sh
export WAYLAND_DISPLAY="$SOCKET"
export QT_QPA_PLATFORM=wayland
export QT_SCALE_FACTOR="\${QT_SCALE_FACTOR:-1.5}"
export QT_QUICK_CONTROLS_STYLE="\${QT_QUICK_CONTROLS_STYLE:-org.kde.desktop}"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$HERE/src\${PYTHONPATH:+:\$PYTHONPATH}"
cd "$HERE"
$(printf '%s ' "$@")
echo \$? > "$STATUS"
INNER
chmod +x "$PRIVATE/session.sh"
cd "$HERE"
nice -n 15 dbus-run-session -- kwin_wayland --virtual --socket "$SOCKET" --width "$W" --height "$H" \
    --no-lockscreen --no-global-shortcuts --no-kactivities --exit-with-session "$PRIVATE/session.sh" \
    > "$PRIVATE/kwin.log" 2>&1 || true
if [ -n "${KWIN_LOG:-}" ]; then cat "$PRIVATE/kwin.log" >&2; fi
exit "$(cat "$STATUS" 2>/dev/null || echo 1)"
