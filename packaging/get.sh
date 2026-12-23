#!/bin/sh
# Download, verify and install the latest Couchloom Cast release, per user, no root:
#   curl -fsSL https://github.com/Plasma-Bigscreen-Suite/couchloom-cast/releases/latest/download/get.sh | sh
#   ... | sh -s -- --flatpak      the Flatpak instead (packaging/flatpak/README.md)
# COUCHLOOM_CAST_VERSION=vX.Y.Z picks a release (the suite's versions.toml sets it).
set -eu
repo=${COUCHLOOM_CAST_REPO:-Plasma-Bigscreen-Suite/couchloom-cast}
tag=${COUCHLOOM_CAST_VERSION:-}
flatpak=0
if [ "${1:-}" = "--flatpak" ]; then
    flatpak=1
    shift
fi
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
if [ "$flatpak" = 1 ]; then
    # Releases carry the x86_64 bundle; the name says the architecture it is for.
    arch=${COUCHLOOM_CAST_ARCH:-$(uname -m)}
    bundle="couchloom-cast-$version-$arch.flatpak"
    for file in SHA256SUMS install.sh "$bundle" "$bundle.sha256"; do
        curl -fsSL --proto '=https' -o "$file" "$base/$file" ||
            { echo "This release has no $file (is there a Flatpak for $arch?)" >&2; exit 1; }
    done
    # Both files are checked before anything runs: install.sh against SHA256SUMS, the bundle
    # against its own checksum file.
    grep ' install.sh$' SHA256SUMS | sha256sum -c -
    sha256sum -c "$bundle.sha256"
    sh install.sh --flatpak "$work/$bundle" "$@"
    exit 0
fi
for file in SHA256SUMS "couchloom-cast-$version.tar.gz"; do
    curl -fsSL --proto '=https' -o "$file" "$base/$file"
done
# Every file is checked against SHA256SUMS before anything runs.
grep " couchloom-cast-$version.tar.gz\$" SHA256SUMS | sha256sum -c -
tar -xzf "couchloom-cast-$version.tar.gz"
sh "couchloom-cast-$version/packaging/install.sh" --package "$work/couchloom-cast-$version" --version "$version" "$@"
