#!/usr/bin/env bash
# A worker stops at its deadline or after a failed frame.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# shellcheck source=/dev/null
source "$PLUGIN_ROOT/scripts/lib/identity.sh"

setup_test "flasher_deadline"
_tabstatus_osc_try_write() {
  printf '%s\n' "$1" >> "$TEST_CAPTURE"
}
sleep() { SECONDS=$((SECONDS + 3600)); }
CLAUDE_PLUGIN_DATA="$TEST_DATA" _tabstatus_flasher_start "$TEST_CAPTURE" deadline
wait
assert_eq "$(cat "$TEST_CAPTURE")" "🔴 deadline" "deadline stops the worker before a second frame"
assert_no_file_matching "$(flasher_token)" "expired worker revokes its token"

_tabstatus_osc_try_write() { return 1; }
CLAUDE_PLUGIN_DATA="$TEST_DATA" _tabstatus_flasher_start "$TEST_CAPTURE" "failed frame"
wait
assert_no_file_matching "$(flasher_token)" "failed write revokes the token"

CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_SESSION_ID=no-terminal _tabstatus_flasher_start /dev/null "ignored"
assert_no_file_matching "$TEST_DATA/.flash-current.no-terminal" "no terminal does not register a worker"

touch -t 200001010000 "$TEST_DATA/.flash-token.old" \
  "$TEST_DATA/.flash-current.old" "$TEST_DATA/.flash-stage.old"
CLAUDE_PLUGIN_DATA="$TEST_DATA" _tabstatus_prune_state
assert_no_file_matching "$TEST_DATA/.flash-*.old" "SessionStart prunes abandoned worker state"
assert_file_exists "$TEST_DATA/.flash-current" "pruning preserves recent worker state"

(
  export CLAUDE_PLUGIN_DATA="$TEST_DATA"
  TAB_STATUS_SESSION_ID="live" _tabstatus_flasher_start "$TEST_CAPTURE" "live alert"
  wait
  live_generation="$(cat "$TEST_DATA/.flash-current.live")"
  _tabstatus_lock_fd() {
    local token
    for token in "$TEST_DATA"/.flash-token.*.live; do rm -f "$token"; done
  }
  TAB_STATUS_SESSION_ID="live" _tabstatus_flasher_start "$TEST_CAPTURE" "cancelled before publication"
  assert_eq "$(cat "$TEST_DATA/.flash-current.live")" "$live_generation" "revoked alert cannot publish over the selected generation"
)

touch -t 200001010000 "$TEST_DATA/.flash-current.busy"
if command -v perl >/dev/null 2>&1; then
  (
    command() {
      if [[ "$*" == '-v flock' ]]; then return 1; fi
      builtin command "$@"
    }
    exec 8>>"$TEST_DATA/perl-lock"
    exec 9>>"$TEST_DATA/perl-lock"
    _tabstatus_lock_fd 8 0.25
    if _tabstatus_lock_fd 9 0.1; then
      echo "FAIL: Perl lock was released while the owning descriptor remained open"
      exit 1
    fi
    exec 8>&-
    _tabstatus_lock_fd 9 0.25
  )
fi
(
  _tabstatus_flasher_can_lock() { return 0; }
  _tabstatus_lock_fd() { return 1; }
  CLAUDE_PLUGIN_DATA="$TEST_DATA" _tabstatus_prune_state
)
assert_file_exists "$TEST_DATA/.flash-current.busy" "pruning skips a busy generation lock"

(
  _tabstatus_flasher_can_lock() { return 1; }
  CLAUDE_PLUGIN_DATA="$TEST_DATA" _tabstatus_prune_state
  assert_file_exists "$TEST_DATA/.flash-current.busy" "pruning skips generation markers without locking"
  CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_SESSION_ID=no-lock \
    _tabstatus_flasher_start "$TEST_CAPTURE" "without lock support"
  wait
  assert_no_file_matching "$TEST_DATA/.flash-current.no-lock" "an unordered worker is not launched without locking"
)
teardown_test
