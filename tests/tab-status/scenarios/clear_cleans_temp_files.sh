#!/usr/bin/env bash
# /clear sweeps stray .tally.tmp.* / .subrepo-cache.tmp.* files.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# shellcheck source=/dev/null
source "$PLUGIN_ROOT/scripts/lib/identity.sh"

setup_test "clear_cleans_temp_files"
use_fixture single-repo

# Hand-create stray temp files (e.g. left by a crashed write)
mkdir -p "$TEST_DATA"
echo '{"garbage' > "$TEST_DATA/.tally.tmp.99999"
echo '{"more-garbage' > "$TEST_DATA/.subrepo-cache.tmp.88888"
echo '{"valid":"file"}' > "$TEST_DATA/.tally"
printf 'pending cache write\n' > "$TEST_DATA/.tty.another-session.tmp.1234.1"

feed_event tab-clear.sh '{"hook_event_name":"SessionStart","matcher":"clear"}' >/dev/null

assert_no_file_matching "$TEST_DATA/.tally" "primary .tally removed"
assert_no_file_matching "$TEST_DATA/.tally.tmp.*" "no stray tally temp files"
assert_no_file_matching "$TEST_DATA/.subrepo-cache.tmp.*" "no stray cache temp files"
assert_file_exists "$TEST_DATA/.tty.another-session.tmp.1234.1" "another session's pending TTY cache survives"

# tally reader returns empty
out="$(CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_format_suffix)"
assert_eq "$out" "" "tally reader returns empty after clear"

teardown_test
echo "clear_cleans_temp_files: OK"
