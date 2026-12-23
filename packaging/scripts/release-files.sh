#!/bin/sh
# release-files.sh VERSION DIST: the release assets in DIST:
#   couchloom-cast-VERSION.tar.gz  (packaging/, the TV app source, wheels/ with every wheel and a
#                                   requirements.txt that pins them), get.sh, install.sh, SHA256SUMS
# Built from a clean checkout with Python 3.12; the same inputs give the same files (sorted tar,
# fixed mtime from SOURCE_DATE_EPOCH or the last commit).
set -eu
version=$1
dist=$(mkdir -p "$2" && cd "$2" && pwd)
case "$version" in [0-9]*.[0-9]*.[0-9]*) ;; *) echo "VERSION must be X.Y.Z" >&2; exit 2 ;; esac
top=$(cd "$(dirname "$0")/../.." && pwd)
epoch=${SOURCE_DATE_EPOCH:-$(git -C "$top" log -1 --format=%ct 2>/dev/null || echo 0)}
export SOURCE_DATE_EPOCH="$epoch"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
name=couchloom-cast-$version
mkdir -p "$stage/$name/wheels" "$stage/$name/tv"
python=${PYTHON:-python3.12}
for part in protocol receiver media adapters integrations; do
    "$python" -m pip wheel -q --no-deps -w "$stage/$name/wheels" "$top/$part"
done
# yt-dlp exactly as its lock pins it, checked against the lock's hashes (pure-Python wheel only).
ytdlp_lock=$top/packaging/yt-dlp/requirements.txt
"$python" -m pip download -q --no-deps --only-binary=:all: --require-hashes -r "$ytdlp_lock" \
    -d "$stage/$name/wheels"
# The versions CI tested (requirements-test.txt), as the Flatpak's lock does: mirroring reaches into
# aiortc, so an untested one must not get in.
pins=$stage/pins.txt
cat "$top/requirements-test.txt" "$ytdlp_lock" | grep -E '^[A-Za-z0-9_.-]+==' | cut -d' ' -f1 > "$pins"
# Dependencies as wheels too: the TV installs with --no-index from this folder only. The extra
# [mirror] is aiortc: without it phones cannot mirror their screen.
set --
for wheel in "$stage/$name"/wheels/*.whl; do
    case "${wheel##*/}" in couchloom_media-*) set -- "$@" "${wheel}[mirror]" ;; *) set -- "$@" "$wheel" ;; esac
done
"$python" -m pip wheel -q -c "$pins" -w "$stage/$name/wheels" "$@"
# requirements.txt pins every wheel by name and version (name==version, sorted).
"$python" - "$stage/$name/wheels" <<'PY'
import pathlib, sys
folder = pathlib.Path(sys.argv[1])
pins = sorted({"{}=={}".format(*w.name.split("-")[:2]) for w in folder.glob("*.whl")})
(folder / "requirements.txt").write_text("\n".join(pins) + "\n")
PY
cp -R "$top/packaging" "$stage/$name/packaging"
cp -R "$top/tv/src" "$stage/$name/tv/src"
echo "$version" > "$stage/$name/VERSION"
find "$stage/$name" -name __pycache__ -prune -exec rm -rf {} +
tar --sort=name --mtime="@$epoch" --owner=0 --group=0 --numeric-owner -C "$stage" -cf - "$name" |
    gzip -n > "$dist/$name.tar.gz"
cp "$top/packaging/get.sh" "$top/packaging/install.sh" "$dist/"
(cd "$dist" && sha256sum "$name.tar.gz" get.sh install.sh > SHA256SUMS)
echo "Release files for $version in $dist"
