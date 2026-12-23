#!/usr/bin/env bash
# Source the lib in a `set -e` shell, invoke every public function with both
# successful and failure-inducing inputs, assert no abort.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

LIB="$(cd "$TESTS_DIR/../../tab-status" && pwd)/scripts/lib/identity.sh"

setup_test "lib_under_set_e"
trap teardown_test EXIT

# Source the lib under set -e in a subshell. If any internal command leaks a
# non-zero exit and is unwrapped, the subshell aborts before reaching `echo OK`.
out="$(
  set -e
  # shellcheck source=/dev/null
  source "$LIB"

  # _tabstatus_tty: success + missing-env case
  CLAUDE_PLUGIN_DATA="$TEST_DATA" _tabstatus_tty >/dev/null
  unset TAB_STATUS_TTY TAB_STATUS_TEST
  _tabstatus_tty >/dev/null

  # _tabstatus_osc_write: live target, dead target, and the no-path default
  CLAUDE_PLUGIN_DATA="$TEST_DATA" _tabstatus_osc_write "live" "$TEST_TMP/cap"
  mkfifo "$TEST_TMP/dead"
  CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_WRITE_TIMEOUT_MS=100 \
    timeout 10 bash -e -c 'source "$1"; _tabstatus_osc_write "dead" "$2"' _ "$LIB" "$TEST_TMP/dead"
  CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_WRITE_TIMEOUT_MS=nonsense \
    _tabstatus_osc_write "malformed budget" "$TEST_TMP/cap"
  TAB_STATUS_NO_DISCOVERY=1 _tabstatus_osc_write "no path arg"

  # Cancellation works with no state and with a token to revoke.
  CLAUDE_PLUGIN_DATA="$TEST_DATA" flasher_kill
  : > "$TEST_DATA/.flash-token.001122334455"
  CLAUDE_PLUGIN_DATA="$TEST_DATA" flasher_kill

  echo OK
)"

assert_eq "$out" "OK" "set -e-safe library should not abort"
teardown_test

echo "test_lib_under_set_e: OK"
