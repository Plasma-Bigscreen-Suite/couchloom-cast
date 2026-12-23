#!/bin/sh
# Stop the Flatpak's receiver (couchloom-castd), and only it. Runs on the host: from the user unit
# (couchloom-castd.service, ExecStartPre= and ExecStop=, read out of the installed Flatpak), and from
# install.sh and uninstall.sh.
#
# Why systemd cannot do it alone: `flatpak run` moves itself into a scope of its own
# (app-flatpak-<app id>-<pid>.scope), so the service's control group is empty. The one process
# systemd still knows is the outer bwrap, which dies of SIGTERM without passing it on, and the
# receiver inside goes on running and holding its ports.
#
# A process is the receiver when all of this is true; anything else is left alone:
#   - its name is couchloom-castd (the TV app's is python, the sandbox's own processes bwrap);
#   - it was started without options, as the unit and the TV app start it (not a test's or a
#     developer's receiver on other ports);
#   - the sandbox it runs in says it is this app (.flatpak-info, which flatpak writes and the app
#     cannot change).
# It gets SIGTERM and time to end its listeners and the player, then SIGKILL. Only the receiver's
# process is signalled, never the whole sandbox: a TV app it opened to show a decision lives there too.
set -u
app_id=io.github.plasmabigscreensuite.CouchloomCast
proc=${COUCHLOOM_CAST_PROC:-/proc}     # tests use a folder of their own
grace=${COUCHLOOM_CAST_STOP_GRACE:-10} # seconds; below the unit's TimeoutStopSec

receivers() {
    for dir in "$proc"/[0-9]*; do
        { read -r name < "$dir/comm"; } 2>/dev/null || continue
        [ "$name" = couchloom-castd ] || continue
        # A process that has ended but is not reaped yet has no command line.
        line=$({ tr '\0' ' ' < "$dir/cmdline"; } 2>/dev/null)
        case "$line" in *"/bin/couchloom-castd ") ;; *) continue ;; esac
        grep -qxF "name=$app_id" "$dir/root/.flatpak-info" 2>/dev/null || continue
        kill -0 "${dir##*/}" 2>/dev/null && echo "${dir##*/}"
    done
}

asked=" "
ticks=0 # of 0.2 seconds
while :; do
    running=$(receivers)
    # As ExecStop=, MAINPID is the sandbox's outer process. While it runs without a receiver, the
    # sandbox is still being made (a restart right after a start): wait for the receiver to appear.
    if [ -z "$running" ]; then
        [ -n "${MAINPID:-}" ] && kill -0 "$MAINPID" 2>/dev/null || exit 0
    fi
    [ "$ticks" -lt $((grace * 5)) ] || break
    for pid in $running; do
        case "$asked" in *" $pid "*) continue ;; esac
        echo "Stopping the receiver (process $pid)"
        kill -TERM "$pid" 2>/dev/null || true
        asked="$asked$pid "
    done
    sleep 0.2
    ticks=$((ticks + 1))
done
for pid in $running; do
    echo "The receiver (process $pid) did not stop within $grace seconds; killing it" >&2
    # Its players would go on without it.
    pkill -KILL -P "$pid" -x 'mpv|uxplay' 2>/dev/null || true
    kill -KILL "$pid" 2>/dev/null || true
done
exit 0
