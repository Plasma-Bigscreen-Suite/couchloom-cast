#!/bin/sh
# One test level of the TV app in CI, in the container tools/ci-setup.sh prepared:
#
#   sh tv/tools/ci-tests.sh unit|component|integration
#
# JUnit XML goes into $CI_RESULTS_DIR (tv-LEVEL.xml) and Cobertura XML of tv/src, with branches,
# into $CI_COVERAGE_DIR (tv-LEVEL-coverage.xml); both must be set. The run goes through
# tools/tv-run.sh (private HOME, XDG folders and D-Bus session, offscreen Qt).
#
# Each level is one pytest process. The levels must not share one: on Fedora's PySide6 6.12.1
# with Python 3.15, the UI tests abort in the binding when they run in the same process after
# the tests against the real receiver (integration), so a level is never merged into another.
# Child processes the tests start (the app's `python -m couchloom_cast_tv`, tools/shoot.py)
# are measured too ([tool.coverage.run] patch in pyproject.toml) and combined into the level's
# report.
set -eu
level=${1:?usage: ci-tests.sh unit|component|integration}
case "$level" in
unit | component | integration) ;;
*)
    echo "ci-tests.sh: unknown level $level" >&2
    exit 2
    ;;
esac
results=${CI_RESULTS_DIR:?set CI_RESULTS_DIR}
coverage_dir=${CI_COVERAGE_DIR:?set CI_COVERAGE_DIR}
mkdir -p "$results" "$coverage_dir"
here=$(cd "$(dirname "$0")/.." && pwd)
if [ "$level" = integration ]; then
    COUCHLOOM_CASTD=${COUCHLOOM_CASTD:-$(command -v couchloom-castd || true)}
    if [ -z "$COUCHLOOM_CASTD" ]; then
        echo "ci-tests.sh: the integration level needs couchloom-castd (tools/ci-setup.sh)" >&2
        exit 1
    fi
    export COUCHLOOM_CASTD
fi
# Coverage data stays outside the checkout (COVERAGE_FILE may name a place to keep it).
data=$(mktemp -d "${TMPDIR:-/tmp}/couchloom-cast-tv-coverage.XXXXXX")
trap 'rm -rf "$data"' EXIT INT TERM
COVERAGE_FILE=${COVERAGE_FILE:-$data/.coverage}
export COVERAGE_FILE
cd "$here"
sh tools/tv-run.sh python3 -m pytest -p no:cacheprovider -ra \
    --junitxml="$results/tv-$level.xml" \
    --cov=src --cov-branch --cov-report=term-missing:skip-covered \
    --cov-report=xml:"$coverage_dir/tv-$level-coverage.xml" \
    "tests/$level"
