#!/bin/sh
# Runs tests/interop (real libwebrtc in Chromium against the real receiver) in a container.
#   sh tests/interop/run.sh [pytest arguments]
# Needs Docker. The image is tagged couchloom-cast-interop; remove it with
#   docker image rm couchloom-cast-interop
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
docker build -q -t couchloom-cast-interop -f "$root/tests/interop/Dockerfile" "$root" >/dev/null
exec docker run --rm --init -v "$root:/src" -w /src couchloom-cast-interop sh -c '
  pip install -q --no-deps --root-user-action=ignore --disable-pip-version-check \
    -e protocol -e receiver -e media -e adapters -e integrations
  cd tests/interop && exec python -m pytest -p no:cacheprovider -q "$@"' sh "$@"
