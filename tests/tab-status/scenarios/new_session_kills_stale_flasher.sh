#!/usr/bin/env bash
# Session A ends mid-permission-prompt (Ctrl-C, crash) with its flasher still
# running. A new session B starts in the same terminal with a new session_id:
# its SessionStart must stop A's flasher, or A keeps painting "Permission
# needed" over B's titles until the worker deadline. A flasher on another
# terminal is left alone.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# feed <session-id> <capture> <script> [<source>]
feed() {
  local sid="$1" cap="$2" script="$3" src="${4:-startup}"
  CLAUDE_PROJECT_DIR="$TEST_PROJECT" \
  CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  TAB_STATUS_TTY="$cap" \
  TAB_STATUS_TEST=1 \
  CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1 \
    "$SCRIPTS_DIR/$script" <<<"{\"session_id\":\"$sid\",\"source\":\"$src\"}" >/dev/null
}

setup_test "new_session_kills_stale_flasher"
use_fixture wrapper
CAP_TAB="$TEST_TMP/tty-tab"; CAP_OTHER="$TEST_TMP/tty-other"
: > "$CAP_TAB"; : > "$CAP_OTHER"

feed sess-A "$CAP_TAB" tab-red.sh
feed sess-C "$CAP_OTHER" tab-red.sh
TOKEN_A="$(flasher_token sess-A)"
TOKEN_C="$(flasher_token sess-C)"
assert_file_exists "$TOKEN_A" "A's alert is registered"
assert_file_exists "$TOKEN_C" "C's alert is registered"
feed sess-B "$CAP_TAB" tab-session-start.sh startup
assert_no_file_matching "$TOKEN_A" "B's SessionStart revokes A's token on the same terminal"
assert_file_exists "$TOKEN_C" "B leaves the alert on the other terminal"
feed sess-C "$CAP_OTHER" tab-green.sh
assert_no_file_matching "$TOKEN_C" "C's own PostToolUse revokes C's token"

# hold_frame <token> <seconds>: act as a worker that is writing a frame when
# its token is revoked, and finishes <seconds> later.
hold_frame() {
  rm -f "$TEST_TMP/writing" "$TEST_TMP/written"
  (
    # shellcheck source=../../../tab-status/scripts/lib/identity.sh
    source "$SCRIPTS_DIR/lib/identity.sh"
    exec 9>>"$TEST_DATA/.flash.lock"
    _tabstatus_lock_fd 9 5
    : > "$TEST_TMP/writing"
    while [[ -e "$1" ]]; do sleep 0.02; done
    sleep "$2" 9>&- >/dev/null 2>&1
    : > "$TEST_TMP/written"
  ) &
  while [[ ! -e "$TEST_TMP/writing" ]] && kill -0 "$!" 2>/dev/null; do sleep 0.02; done
}

feed sess-A "$CAP_TAB" tab-red.sh
hold_frame "$(flasher_token sess-A)" 0.6
feed sess-B "$CAP_TAB" tab-session-start.sh startup
assert_file_exists "$TEST_TMP/written" "SessionStart waits for A's frame, so B's title comes last"
wait "$!"

# A stuck writer must not hold the hook until its 5-second limit.
feed sess-A "$CAP_TAB" tab-red.sh
hold_frame "$(flasher_token sess-A)" 6
holder="$!"
SECONDS=0
feed sess-B "$CAP_TAB" tab-session-start.sh startup
(( SECONDS < 4 )) || { echo "FAIL: SessionStart took ${SECONDS}s behind a stuck writer"; exit 1; }
assert_no_file_matching "$TEST_TMP/written" "the writer is still stuck"
kill "$holder"
wait "$holder" 2>/dev/null || true
teardown_test
