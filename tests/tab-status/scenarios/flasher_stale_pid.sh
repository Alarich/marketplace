#!/usr/bin/env bash
# An interrupted generation does not block the next permission alert.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test "flasher_stale_generation"
use_fixture single-repo
STALE="$TEST_DATA/.flash-token.001122334455"
printf '%s\n' "$TEST_CAPTURE" > "$STALE"
printf '%s\n' "${STALE##*/}" > "$TEST_DATA/.flash-current"
feed_event tab-red.sh '{}' >/dev/null
TOKEN="$(flasher_token)"
[[ "$TOKEN" != "$STALE" ]] || { echo "FAIL: interrupted generation remained current"; exit 1; }
assert_file_exists "$TOKEN" "the new alert was registered"
feed_event tab-green.sh '{}' >/dev/null
assert_no_file_matching "$TOKEN" "current token revoked"
assert_no_file_matching "$STALE" "interrupted token revoked"
teardown_test
