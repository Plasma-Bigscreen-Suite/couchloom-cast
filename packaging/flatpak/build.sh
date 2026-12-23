#!/bin/sh
# Build the Couchloom Cast Flatpak and its single-file bundle, from this checkout:
#
#   sh packaging/flatpak/build.sh [--version X.Y.Z] [--arch ARCH] OUT
#
# OUT gets couchloom-cast-VERSION-ARCH.flatpak and its .sha256 (sha256sum format). VERSION is the
# release (CI's version job); without it the metainfo's own release is used and the file is named
# couchloom-cast-dev-ARCH.flatpak. The version goes into the staged copy's metainfo only; it is
# never committed.
#
#   sh packaging/flatpak/build.sh --runtime-commits
#
# prints Flathub's current commits of the SDK, runtime and BaseApp and builds nothing. They are part
# of every module's checksum in flatpak-builder's cache, so CI keys that cache on them.
#
# Steps: Flathub and the SDK, runtime and PySide BaseApp (user installation); a copy of the
# checkout (tracked and not-ignored files) in a work folder; python-deps.json from the hashed lock
# (pydeps.py, needs Python with `packaging` and PyPI's JSON API); flatpak-builder into a local
# OSTree repo; flatpak build-bundle with Flathub as the runtime's repository, so
# `flatpak install --user FILE` fetches org.kde.Platform by itself.
#
# Needs flatpak, flatpak-builder, git and python3. The build itself has no network: every source
# is listed with its commit or sha256. WORK (default: a new temporary folder) keeps
# flatpak-builder's download and ccache state between runs when set.
set -eu
APP_ID=io.github.plasmabigscreensuite.CouchloomCast
BRANCH=stable
FLATHUB=https://dl.flathub.org/repo/flathub.flatpakrepo
RUNTIMES="org.kde.Sdk//6.11 org.kde.Platform//6.11 io.qt.PySide.BaseApp//6.11"
version=""
arch=$(flatpak --default-arch)
if [ "${1:-}" = --runtime-commits ]; then
    flatpak remote-add --user --if-not-exists flathub "$FLATHUB"
    for ref in $RUNTIMES; do
        commit=$(flatpak remote-info --user --arch="$arch" --show-commit flathub "$ref")
        echo "$ref $commit"
    done
    exit 0
fi
while [ $# -gt 1 ]; do
    case "$1" in
    --version) version=$2; shift 2 ;;
    --arch) arch=$2; shift 2 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done
[ $# -eq 1 ] || { echo "usage: build.sh [--version X.Y.Z] [--arch ARCH] OUT" >&2; exit 2; }
case "$version" in "" | [0-9]*.[0-9]*.[0-9]*) ;; *) echo "VERSION must be X.Y.Z" >&2; exit 2 ;; esac
out=$(mkdir -p "$1" && cd "$1" && pwd)
top=$(cd "$(dirname "$0")/../.." && pwd)
python=${PYTHON:-python3}
work=${WORK:-$(mktemp -d "${TMPDIR:-/tmp}/couchloom-cast-flatpak.XXXXXX")}
mkdir -p "$work"

flatpak remote-add --user --if-not-exists flathub "$FLATHUB"
# --no-related: building needs none of their extensions (translations, GL drivers, codecs).
# shellcheck disable=SC2086 # three refs
flatpak install --user -y --noninteractive --no-related --arch="$arch" flathub $RUNTIMES

# The checkout as git sees it (no node_modules, build folders or caches).
rm -rf "$work/src"
mkdir -p "$work/src"
git -c safe.directory="$top" -C "$top" ls-files -z --cached --others --exclude-standard |
    (cd "$top" && xargs -0 tar --no-recursion -cf - --) | tar -xf - -C "$work/src"
manifest=$work/src/packaging/flatpak/$APP_ID.yml
if [ -n "$version" ]; then
    # The release entry of the metainfo becomes this release, dated today (UTC).
    metainfo=$work/src/packaging/flatpak/$APP_ID.metainfo.xml
    sed -i "0,/<release version=\"[^\"]*\" date=\"[^\"]*\"/s//<release version=\"$version\" date=\"$(date -u +%F)\"/" "$metainfo"
    grep -q "<release version=\"$version\"" "$metainfo" || { echo "metainfo was not stamped" >&2; exit 1; }
fi
"$python" "$work/src/packaging/flatpak/pydeps.py" --out "$work/src/packaging/flatpak/python-deps.json"

flatpak-builder --user --arch="$arch" --default-branch="$BRANCH" --disable-rofiles-fuse --force-clean \
    --state-dir="$work/state" --repo="$work/repo" "$work/build" "$manifest"

name=couchloom-cast-${version:-dev}-$arch.flatpak
echo "Making the bundle $name" >&2
flatpak build-bundle --arch="$arch" --runtime-repo="$FLATHUB" "$work/repo" "$out/$name" "$APP_ID" "$BRANCH"
(cd "$out" && sha256sum "$name" > "$name.sha256")
echo "$out/$name"
