#!/bin/sh
# One test level of the web app and the Shortcut generator, run from anywhere in the checkout:
#
#   sh web/tools/test-level.sh unit|component|integration
#
# Needs CI_RESULTS_DIR (JUnit XML is written there) and CI_COVERAGE_DIR (Cobertura XML only).
# Coverage counts every .js file under web/src and every file under shortcuts/build, loaded or not,
# so the three levels together show the real share of shipped lines run by a test.
#   unit         node --test, pure logic and screens in a DOM shim (happy-dom), no I/O
#   component    the app in the DOM shim against the mock receiver over HTTP and WebSocket on
#                loopback; the service worker against a fake `self` and caches; the Shortcut
#                generator run as a program
#   integration  the app against the real couchloom-castd (on PATH) in test mode
# Install first with `npm ci --prefix web`.
set -eu

level=${1:?usage: test-level.sh unit|component|integration}
root=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"

case $level in
  unit) set -- 'web/tests/unit/*.test.mjs' 'shortcuts/tests/unit/*.test.mjs' ;;
  component) set -- 'web/tests/component/*.test.mjs' 'shortcuts/tests/component/*.test.mjs' ;;
  integration) set -- 'web/tests/integration/*.test.mjs' ;;
  *) echo "unknown level: $level" >&2; exit 2 ;;
esac

results=${CI_RESULTS_DIR:?set CI_RESULTS_DIR}
coverage=${CI_COVERAGE_DIR:?set CI_COVERAGE_DIR}
mkdir -p "$results" "$coverage"
# c8 keeps its raw V8 files here; they must never land in the coverage directory.
tmp=${RUNNER_TEMP:-${TMPDIR:-/tmp}}/c8-web-$level
rm -rf "$tmp"

exec web/node_modules/.bin/c8 --all \
  --include='web/src/**/*.js' --include='shortcuts/build/**' \
  --reporter=cobertura --reporter=text-summary \
  --reports-dir="$coverage" --temp-directory="$tmp" \
  node --test --test-force-exit --test-timeout=120000 \
  --test-reporter=spec --test-reporter-destination=stdout \
  --test-reporter=junit --test-reporter-destination="$results/junit-web-$level.xml" \
  "$@"
