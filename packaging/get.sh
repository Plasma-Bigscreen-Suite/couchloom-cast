#!/bin/sh
# Download, verify and install the latest Couchloom Cast release, per user, no root:
#   curl -fsSL https://github.com/Plasma-Bigscreen-Suite/couchloom-cast/releases/latest/download/get.sh | sh
# COUCHLOOM_CAST_VERSION=vX.Y.Z picks a release (the suite's versions.toml sets it).
set -eu
repo=${COUCHLOOM_CAST_REPO:-Plasma-Bigscreen-Suite/couchloom-cast}
tag=${COUCHLOOM_CAST_VERSION:-}
if [ -z "$tag" ]; then
    tag=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/$repo/releases/latest")
    tag=${tag##*/}
fi
case "$tag" in v[0-9]*.[0-9]*.[0-9]*) ;; *) echo "No release found ($tag)" >&2; exit 1 ;; esac
version=${tag#v}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
base="https://github.com/$repo/releases/download/$tag"
cd "$work"
for file in SHA256SUMS "couchloom-cast-$version.tar.gz"; do
    curl -fsSL --proto '=https' -o "$file" "$base/$file"
done
# Every file is checked against SHA256SUMS before anything runs.
grep " couchloom-cast-$version.tar.gz\$" SHA256SUMS | sha256sum -c -
tar -xzf "couchloom-cast-$version.tar.gz"
sh "couchloom-cast-$version/packaging/install.sh" --package "$work/couchloom-cast-$version" --version "$version" "$@"
