#!/bin/sh
# The CI `tv` job's tests (tv.yml), in the container tools/ci-setup.sh prepared:
#
#   sh tv/tools/ci-tests.sh RESULTS_DIR
#
# Each run goes through tools/tv-run.sh (private HOME, XDG folders and D-Bus session, offscreen
# Qt). The tests against the real receiver run in a pytest process of their own: on Fedora's
# PySide6 6.12.1 with Python 3.15, the UI tests abort in the binding when they share a process
# with them. Every run writes JUnit XML into RESULTS_DIR; the job fails if any run failed.
set -u
results=$1
here=$(cd "$(dirname "$0")/.." && pwd)
COUCHLOOM_CASTD=$(command -v couchloom-castd)
export COUCHLOOM_CASTD
cd "$here"
status=0
sh tools/tv-run.sh python3 -m pytest -p no:cacheprovider --junitxml="$results/tv.xml" \
    --ignore=tests/test_receiver_integration.py tests || status=1
sh tools/tv-run.sh python3 -m pytest -p no:cacheprovider --junitxml="$results/tv-receiver.xml" \
    tests/test_receiver_integration.py || status=1
exit "$status"
