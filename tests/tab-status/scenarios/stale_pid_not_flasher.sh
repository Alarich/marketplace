#!/usr/bin/env bash
# Legacy PID files are never used to signal a process.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test "legacy_pid_ignored"
use_fixture single-repo
sleep 30 &
VICTIM=$!
trap 'kill "$VICTIM" 2>/dev/null || true; teardown_test' EXIT
printf '%s\n%s\n' "$VICTIM" "$TEST_CAPTURE" > "$TEST_DATA/.flash-pid.sess-old"
for hook in tab-red.sh tab-session-start.sh tab-clear.sh tab-green.sh tab-ready.sh; do
  feed_event "$hook" '{"session_id":"sess-old"}' >/dev/null
  kill -0 "$VICTIM"
done
assert_file_exists "$TEST_DATA/.flash-pid.sess-old" "legacy data is not used for cancellation"
