#!/usr/bin/env bash
# tab-session-start.sh emits the one-time CLAUDE_CODE_DISABLE_TERMINAL_TITLE
# warning as SessionStart hook JSON (`systemMessage`, which the user sees),
# writes .env-warned only after the message went out, and never re-warns.
# PostToolUse (tab-green.sh) no longer prints it where nobody sees it.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

PAYLOAD='{"session_id":"warn-s","hook_event_name":"SessionStart","source":"startup"}'

# run_start [extra env assignments...] — runs tab-session-start.sh
run_start() {
  env CLAUDE_PROJECT_DIR="$TEST_PROJECT" \
    CLAUDE_PLUGIN_DATA="$TEST_DATA" \
    TAB_STATUS_TTY="$TEST_CAPTURE" \
    TAB_STATUS_TEST=1 \
    CLAUDE_CODE_DISABLE_TERMINAL_TITLE="" \
    "$@" "$SCRIPTS_DIR/tab-session-start.sh" <<<"$PAYLOAD"
}

setup_test "env_warned_first_run"
use_fixture single-repo
out="$(run_start)"
msg="$(printf '%s' "$out" | jq -er '.systemMessage')" || { echo "FAIL: output is not hook JSON with systemMessage: $out"; exit 1; }
assert_contains "$msg" "CLAUDE_CODE_DISABLE_TERMINAL_TITLE" "systemMessage names the env var"
assert_file_exists "$TEST_DATA/.env-warned" "sentinel created after emitting"
out2="$(run_start)"
assert_eq "$out2" "" "second session start does not re-warn"
teardown_test

setup_test "env_warned_concurrent_starts"
use_fixture single-repo
pids=()
for i in {1..8}; do
  run_start > "$TEST_TMP/warn-$i" &
  pids+=("$!")
done
wait "${pids[@]}"
warning_count="$(cat "$TEST_TMP"/warn-* | wc -l)"
assert_eq "$((warning_count))" "1" "concurrent starts emit one warning"
assert_file_exists "$TEST_DATA/.env-warned" "one start records the warning"
teardown_test

setup_test "env_warned_not_marked_when_emit_fails"
use_fixture single-repo
# stdout closed: the message cannot be delivered, so it must not be marked shown.
# Close it after env, because the Rust env in Ubuntu 26.04 reopens it as /dev/null.
# shellcheck disable=SC2016  # $0 is the script that run_start appends
run_start bash -c 'exec "$0" >&-' 2>/dev/null || true
assert_no_file_matching "$TEST_DATA/.env-warned" "sentinel NOT written when the warning could not be emitted"
out="$(run_start)"
assert_contains "$out" "systemMessage" "warning retried on the next session start"
teardown_test

setup_test "env_warned_when_var_set"
use_fixture single-repo
out="$(run_start CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1)"
assert_eq "$out" "" "no warning when env var set"
assert_no_file_matching "$TEST_DATA/.env-warned" "no sentinel when nothing was shown"
teardown_test

setup_test "session_start_prunes_after_seven_days"
use_fixture single-repo
old="$TEST_DATA/.tally.old"
recent="$TEST_DATA/.tally.recent"
touch "$old" "$recent"
python3 - "$old" "$recent" <<'PY'
import os
import sys
import time

for path, days in zip(sys.argv[1:], (7.5, 6.5)):
    modified = time.time() - days * 86400
    os.utime(path, (modified, modified))
PY
run_start CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1
assert_no_file_matching "$old" "state idle for 7.5 days is pruned"
assert_file_exists "$recent" "state idle for 6.5 days survives"
teardown_test

setup_test "env_warned_not_on_post_tool_use"
use_fixture single-repo
out="$(
  CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  TAB_STATUS_TTY="$TEST_CAPTURE" TAB_STATUS_TEST=1 CLAUDE_CODE_DISABLE_TERMINAL_TITLE="" \
    "$SCRIPTS_DIR/tab-green.sh" <<<'{"session_id":"warn-s","tool_name":"Read"}'
)"
assert_eq "$out" "" "PostToolUse prints nothing"
assert_no_file_matching "$TEST_DATA/.env-warned" "PostToolUse does not consume the one-time warning"
teardown_test

echo "test_env_warned: OK"
