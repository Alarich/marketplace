#!/usr/bin/env bash
# Concurrent permission hooks converge to one active token.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test "flasher_race"
use_fixture single-repo
pids=()
for _ in 1 2 3 4 5; do
  feed_event tab-red.sh '{}' >/dev/null &
  pids+=("$!")
done
failed=0
for pid in "${pids[@]}"; do
  wait "$pid" || failed=1
done
assert_eq "$failed" 0 "each permission hook succeeds"
TOKEN="$(flasher_token)"
assert_file_exists "$TOKEN" "winning generation has a token"

# Let workers observe the winning generation and retire.
sleep 1.2
set -- "$TEST_DATA"/.flash-token.*
assert_eq "$#" 1 "one generation survives"
assert_eq "$1" "$TOKEN" "only the current generation survives"
feed_event tab-green.sh '{}' >/dev/null
assert_no_file_matching "$TOKEN" "PostToolUse revokes the winning token"
teardown_test
