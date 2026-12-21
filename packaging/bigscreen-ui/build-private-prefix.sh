#!/bin/sh
# Build KDE Bigscreen UI (org.kde.bigscreen.ui) at the suite's pinned commit into the private
# prefix, without root: path 3 of plasma-bigscreen-suite's BIGSCREEN_UI_DEPENDENCIES.md.
#
#   build-private-prefix.sh [--versions PATH/versions.toml] [--prefix DIR] [--work DIR]
#
# The suite's versions.toml ([libraries.bigscreen-ui] commit) is the pin; give it with --versions.
# PINNED below is a copy for when it is not at hand and must equal it (moving the pin changes both).
# Needs the development packages the dependency document lists (cmake, g++, ECM, Qt 6 and KF6 dev).
set -eu
PINNED=ef7d939b8de6485ae2a64a7bce21182cd7991df6  # copy of versions.toml [libraries.bigscreen-ui] commit
URL=https://invent.kde.org/libraries/bigscreen-ui.git
versions=""
prefix=${XDG_DATA_HOME:-$HOME/.local/share}/bigscreen-suite/bigscreen-ui
work=${TMPDIR:-/tmp}/bigscreen-ui-build
while [ $# -gt 0 ]; do
    case "$1" in
    --versions) versions=$2; shift 2 ;;
    --prefix) prefix=$2; shift 2 ;;
    --work) work=$2; shift 2 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done
commit=$PINNED
if [ -n "$versions" ]; then
    commit=$(python3 - "$versions" <<'PY'
import sys, tomllib
with open(sys.argv[1], "rb") as f:
    print(tomllib.load(f)["libraries"]["bigscreen-ui"]["commit"])
PY
)
    [ "$commit" = "$PINNED" ] || echo "Note: versions.toml pins $commit; this script's copy says $PINNED." >&2
fi
case "$commit" in *[!0-9a-f]* | "") echo "Bad commit: $commit" >&2; exit 2 ;; esac
[ ${#commit} -eq 40 ] || { echo "Need a full 40-character commit" >&2; exit 2; }

mkdir -p "$work"
src=$work/bigscreen-ui
[ -d "$src/.git" ] || git clone --quiet "$URL" "$src"
git -C "$src" fetch --quiet origin "$commit" 2>/dev/null || git -C "$src" fetch --quiet origin
git -C "$src" -c advice.detachedHead=false checkout --quiet "$commit"
[ "$(git -C "$src" rev-parse HEAD)" = "$commit" ] || { echo "Checkout is not $commit" >&2; exit 1; }
git -C "$src" clean -qfdx

# Same inputs, same output: fixed build type, no install rpath, the commit's own time, and the
# work folder mapped away (debug info would otherwise carry it, so two folders gave two libraries).
SOURCE_DATE_EPOCH=$(git -C "$src" log -1 --format=%ct)
export SOURCE_DATE_EPOCH
rm -rf "$src/build"
map="-ffile-prefix-map=$src=bigscreen-ui"
nice cmake -S "$src" -B "$src/build" -DCMAKE_BUILD_TYPE=RelWithDebInfo \
    -DCMAKE_INSTALL_PREFIX="$prefix" -DKDE_INSTALL_USE_QT_SYS_PATHS=OFF \
    -DCMAKE_SKIP_INSTALL_RPATH=ON -DBUILD_TESTING=OFF \
    -DCMAKE_C_FLAGS="$map" -DCMAKE_CXX_FLAGS="$map"
nice cmake --build "$src/build" -j"${JOBS:-4}"
cmake --install "$src/build"
qml=$prefix/lib/$(gcc -dumpmachine)/qml/org/kde/bigscreen/ui
[ -f "$qml/qmldir" ] || { echo "The module's qmldir was not installed under $qml" >&2; exit 1; }
# Required: doctor reads the commit and the full Qt version from here.
printf 'commit=%s\nqt=%s\n' "$commit" "$(qtpaths6 --query QT_VERSION)" > "$qml/BUILD-INFO"
echo "KDE Bigscreen UI $commit is in $prefix"
