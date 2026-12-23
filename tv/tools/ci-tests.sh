#!/bin/sh
# One test level of the TV app in CI, in the container tools/ci-setup.sh prepared:
#
#   sh tv/tools/ci-tests.sh unit|component|integration
#
# JUnit XML goes into $CI_RESULTS_DIR (tv-LEVEL.xml) and Cobertura XML of tv/src, with branches,
# into $CI_COVERAGE_DIR (tv-LEVEL-coverage.xml); both must be set. Every pytest process goes
# through a tools/tv-run.sh of its own (private HOME, XDG folders and D-Bus session, offscreen Qt).
#
# Unit and integration are one pytest process each. The levels must not share one: on Fedora's
# PySide6 6.12.1 with Python 3.15, the UI tests abort in the binding (an assertion in
# PySide::getWrapperForQObject) depending on what ran before them in the same process, so a level
# is never merged into another.
#
# For the same reason the component level never shares a process between UI tests: each test of
# test_ui.py is a pytest process of its own, and each other file is one. They mostly wait for the
# app's animations, so CI_TESTS_JOBS of them (default: 4) run at a time. Each writes its own
# JUnit file (tv-component-N.xml); their coverage is combined into the one report.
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
# No TV to spare here: tools/tv-run.sh need not wait for a low load.
export COUCHLOOM_CAST_MAX_LOAD=1000
# Coverage data stays outside the checkout (COVERAGE_FILE may name a place to keep it).
data=$(mktemp -d "${TMPDIR:-/tmp}/couchloom-cast-tv-coverage.XXXXXX")
trap 'rm -rf "$data"' EXIT INT TERM
COVERAGE_FILE=${COVERAGE_FILE:-$data/.coverage}
export COVERAGE_FILE
cd "$here"
if [ "$level" != component ]; then
    sh tools/tv-run.sh python3 -m pytest -p no:cacheprovider -ra \
        --junitxml="$results/tv-$level.xml" \
        --cov=src --cov-branch --cov-report=term-missing:skip-covered \
        --cov-report=xml:"$coverage_dir/tv-$level-coverage.xml" \
        "tests/$level"
    exit 0
fi

# What each process runs, one per line: a test id for the UI tests, a file for the others.
sh tools/tv-run.sh python3 -m pytest -p no:cacheprovider --collect-only -q \
    tests/component/test_ui.py > "$data/collected"
grep '::' "$data/collected" > "$data/targets"
find tests/component -name 'test_*.py' ! -name test_ui.py | sort >> "$data/targets"
mkdir "$data/parts"
part=$data/parts/$(basename "$COVERAGE_FILE")
export results data part
# shellcheck disable=SC2016 # expanded by the inner shell
run_one='
    set -eu
    n=$1 log=$data/$1.log status=0
    target=$(sed -n "${n}p" "$data/targets")
    COVERAGE_FILE="$part.$n" sh tools/tv-run.sh python3 -m pytest \
        -p no:cacheprovider -q -ra --junitxml="$results/tv-component-$n.xml" \
        --cov=src --cov-branch --cov-report= "$target" > "$log" 2>&1 || status=$?
    # A log goes out whole, so parallel runs do not mix their lines; a passed one is only named.
    if [ "$status" = 0 ]; then
        printf "%s\n" "ok $target: $(grep -E "^[0-9]+ (passed|skipped)" "$log")"
    else
        printf "%s\n" "FAILED (exit $status) $target" "$(cat "$log")"
        exit 1
    fi'
status=0
# xargs passes line numbers, not the ids: it would split an id at its spaces and drop its backslashes.
awk '{ print NR }' "$data/targets" |
    xargs -P "${CI_TESTS_JOBS:-4}" -n 1 sh -c "$run_one" run_one || status=$?
python3 -m coverage combine -q "$data/parts"
python3 -m coverage report --show-missing --skip-covered
python3 -m coverage xml -q -o "$coverage_dir/tv-component-coverage.xml"
exit "$status"
