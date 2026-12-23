#!/bin/sh
# Compile requirements.txt from requirements.in: hashes for every platform, Python 3.13 (the
# Flatpak runtime's), constrained to the versions of the CI lock (../../requirements-test.txt).
# Needs uv. Run from anywhere.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
pins=$(mktemp)
trap 'rm -f "$pins"' EXIT
grep -E '^[A-Za-z0-9_.-]+==' "$here/../../requirements-test.txt" | cut -d' ' -f1 > "$pins"
cd "$here"
uv pip compile --quiet --universal --python-version 3.13 --generate-hashes --strip-extras \
    --no-annotate --custom-compile-command "sh packaging/flatpak/lock.sh" \
    -c "$pins" -o requirements.txt requirements.in
