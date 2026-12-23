#!/usr/bin/env bash
# A failed directory walk cannot silently skip a suite.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test suite_discovery_failure
trap teardown_test EXIT
suite="$TEST_TMP/tests/tab-status"
mkdir -p "$suite/unit" "$TEST_TMP/bin" "$TEST_TMP/tab-status"
cp "$TESTS_DIR/run.sh" "$suite/"
cp -R "$TESTS_DIR/lib" "$suite/"
cat > "$TEST_TMP/bin/find" <<'FIND'
#!/bin/sh
echo "synthetic directory read failure" >&2
exit 1
FIND
chmod +x "$TEST_TMP/bin/find"
if out="$(PATH="$TEST_TMP/bin:$PATH" bash "$suite/run.sh" 2>&1)"; then
  echo "FAIL: a failed directory walk reported success"
  exit 1
fi
assert_contains "$out" "cannot discover tests in unit" "failed discovery is attributed to the suite directory"
