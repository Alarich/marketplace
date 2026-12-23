#!/usr/bin/env bash
# _tabstatus_osc_write: writes the OSC frame to a live target, and on a target
# whose write never returns (a pty with no reader — simulated here by a FIFO
# with no reader, which blocks the same way at open()) it gives up within the
# budget and invalidates the observed TTY cache generation.
#
# Every call against the dead target runs under `timeout`: without the bound
# a regression would hang this file forever, and neither tests/run.sh nor
# devtools/validate imposes a deadline, so the suite would wedge rather than fail.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"
# shellcheck source=../../../tab-status/scripts/lib/identity.sh
source "$SCRIPTS_DIR/lib/identity.sh"
trap teardown_test EXIT

LIB="$SCRIPTS_DIR/lib/identity.sh"

wait_for_file() {
  local path="$1" attempt
  for ((attempt=0; attempt<100; attempt++)); do
    [[ -f "$path" ]] && return 0
    sleep 0.02
  done
  assert_file_exists "$path" "expected writer progress before deadline"
}

# write_to_dead_target <budget-ms> <fifo> <data-dir> <session-id>
# Runs one _tabstatus_osc_write against a reader-less FIFO in a child shell,
# hard-capped so a regression fails here instead of hanging the suite.
# Echoes the child's exit status: 124 means it blocked past the cap.
write_to_dead_target() {
  local budget="$1" fifo="$2" data="$3" session="$4" rc=0
  timeout 10 env \
    CLAUDE_PLUGIN_DATA="$data" \
    TAB_STATUS_HOOK_INPUT="{\"session_id\": \"$session\"}" \
    TAB_STATUS_WRITE_TIMEOUT_MS="$budget" \
    bash -c '
      source "$1"
      _tabstatus_cache_record() {
        cached_path="$fifo"
        cached_generation=100.1
      }
      fifo="$2"
      _tabstatus_osc_write "never lands" "$fifo"
    ' _ "$LIB" "$fifo" \
    > "$data/stdout" 2> "$data/stderr" || rc=$?
  printf '%s' "$rc"
}

# --- Case 1: live target — frame written, cache untouched ---
setup_test "osc_write_live_target"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "live"}'
export TAB_STATUS_HOOK_INPUT
(
  _tabstatus_cache_record() {
    cached_path="$TEST_CAPTURE"
    cached_generation=100.3
  }
  _tabstatus_osc_write "hello world" "$TEST_CAPTURE"
)
assert_no_file_matching "$TEST_DATA/.bad-tty.100.3" "successful write keeps its matching generation"
assert_eq "$(capture_read)" "hello world" "title frame written to explicit path"
unset TAB_STATUS_HOOK_INPUT CLAUDE_PLUGIN_DATA
teardown_test

# --- Case 2: default path comes from _tabstatus_tty (test override) ---
setup_test "osc_write_default_path"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
TAB_STATUS_TTY="$TEST_CAPTURE"
TAB_STATUS_TEST=1
export CLAUDE_PLUGIN_DATA TAB_STATUS_TTY TAB_STATUS_TEST
_tabstatus_osc_write "via tty resolver"
assert_eq "$(capture_read)" "via tty resolver" "no path arg → _tabstatus_tty target"
unset CLAUDE_PLUGIN_DATA TAB_STATUS_TTY TAB_STATUS_TEST
teardown_test

# --- Case 3: dead target — invalidates only the generation observed at start ---
setup_test "osc_write_dead_target"
printf '/dev/null\n%s %s 200.1\n' "$PPID" "$$" > "$TEST_DATA/.tty.dead"
printf '/dev/pts/1' > "$TEST_DATA/.tty.other"
mkfifo "$TEST_TMP/dead-pty"
rc="$(write_to_dead_target 300 "$TEST_TMP/dead-pty" "$TEST_DATA" dead)"
assert_eq "$rc" "0" "write to a reader-less target returns promptly (124 = it blocked)"
assert_file_exists "$TEST_DATA/.bad-tty.100.1" "only the failed generation is invalidated"
assert_file_exists "$TEST_DATA/.tty.dead" "a replacement generation for the same session survives"
assert_no_file_matching "$TEST_DATA/.bad-tty.200.1" "replacement generation is not invalidated"
assert_file_exists "$TEST_DATA/.tty.other" "other session's cache untouched"
# Killing the writer must stay silent. bash otherwise reports the killed job
# ("line N: 1234 Killed ..."), and that lands in the hook's output.
assert_eq "$(cat "$TEST_DATA/stdout")" "" "a killed writer produces no hook stdout"
assert_eq "$(cat "$TEST_DATA/stderr")" "" "a killed writer produces no hook stderr"
teardown_test

# --- Case 4: budgets that must not be honoured fall back to the default ---
# The budget reaches bash arithmetic, so a malformed value would abort a
# `set -e` caller; a leading zero would be read as octal; a huge value would
# wrap; and 0 would report every healthy write as a timeout. One pattern
# rejects all four, and the default applies instead.
setup_test "osc_write_rejected_budgets"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "budget"}'
export TAB_STATUS_HOOK_INPUT
for bad in "1.5" "300ms" "-200" "" "abc" "0" "08" "9223372036854775808"; do
  printf '/dev/null' > "$TEST_DATA/.tty.budget"
  : > "$TEST_CAPTURE"
  out="$(
    set -e
    TAB_STATUS_WRITE_TIMEOUT_MS="$bad" _tabstatus_osc_write "budget $bad" "$TEST_CAPTURE" 2>&1
    echo OK
  )"
  assert_eq "$out" "OK" "budget '$bad' neither aborts a set -e caller nor errors"
  assert_eq "$(capture_read)" "budget $bad" "budget '$bad' still writes the title"
  assert_file_exists "$TEST_DATA/.tty.budget" "budget '$bad' does not fake a timeout and drop the cache"
done
unset TAB_STATUS_HOOK_INPUT CLAUDE_PLUGIN_DATA
teardown_test

setup_test "osc_prompt_failure"
export CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_SESSION_ID="prompt"
_tabstatus_cache_write "/dev/null/unavailable" "$$"
IFS=' ' read -r _ _ generation < <(tail -n 1 "$TEST_DATA/.tty.prompt")
if _tabstatus_osc_try_write "unreachable" "/dev/null/unavailable"; then
  echo "FAIL: a failed open reported success"
  exit 1
fi
assert_file_exists "$TEST_DATA/.bad-tty.$generation" "failed open invalidates its generation"
unset CLAUDE_PLUGIN_DATA TAB_STATUS_SESSION_ID
teardown_test

setup_test "osc_interrupted_hook"
mkfifo "$TEST_TMP/dead-pty"
env CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_WRITE_TIMEOUT_MS=400 \
  bash -c '
    source "$1"
    fifo="$2"
    ready="$3"
    release="$4"
    _tabstatus_cache_record() {
      cached_path="$fifo"
      cached_generation=100.2
    }
    sleep() {
      : > "$ready"
      for ((step_wait=0; step_wait<250; step_wait++)); do
        [[ -f "$release" ]] && break
        command sleep 0.02
      done
      command sleep "$@"
    }
    _tabstatus_osc_write "never lands" "$fifo"
  ' _ "$LIB" "$TEST_TMP/dead-pty" "$TEST_TMP/ready" "$TEST_TMP/release" >"$TEST_TMP/stdout" 2>"$TEST_TMP/stderr" &
hook_pid=$!
wait_for_file "$TEST_TMP/ready"
kill -TERM "$hook_pid"
wait "$hook_pid" 2>/dev/null || true
: > "$TEST_TMP/release"
wait_for_file "$TEST_DATA/.bad-tty.100.2"
assert_file_exists "$TEST_DATA/.bad-tty.100.2" "supervisor cleans up after an interrupted hook"
teardown_test

setup_test "osc_sleep_unavailable"
mkfifo "$TEST_TMP/dead-pty"
timeout 10 bash -e -c '
  source "$1"
  sleep() { return 127; }
  _tabstatus_osc_write "never lands" "$2"
' _ "$LIB" "$TEST_TMP/dead-pty"
teardown_test

setup_test "flasher_replaced_device"
if command -v perl >/dev/null 2>&1; then
  assert_eq "$(_tabstatus_darwin_tty_identity </dev/null)" \
    "$(_tabstatus_darwin_tty_identity /dev/null)" "Darwin helper identifies the actual descriptor"
  if _tabstatus_darwin_tty_identity <"$TEST_CAPTURE"; then
    echo "FAIL: Darwin helper accepted a regular file as a terminal device"
    exit 1
  fi
fi
if [[ -c /dev/zero && -w /dev/zero ]]; then
  old_device="$(_tabstatus_tty_identity /dev/null)"
  if _tabstatus_osc_try_write "old permission" /dev/zero "$old_device"; then
    echo "FAIL: a flash reached a device with a different identity"
    exit 1
  fi
fi
teardown_test

setup_test "ready_waits_for_in_flight_flash"
use_fixture single-repo
(
  export CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_TEST=1
  _tabstatus_osc_supervise() {
    : > "$TEST_TMP/frame-started"
    for ((attempt=0; attempt<100; attempt++)); do
      if [[ -f "$TEST_TMP/finish-frame" ]]; then
        printf '\033]0;old permission\007' > "$TEST_CAPTURE"
        : > "$TEST_TMP/frame-finished"
        return
      fi
      sleep 0.02
    done
    return 1
  }
  _tabstatus_flasher_start "$TEST_CAPTURE" "permission"
)
wait_for_file "$TEST_TMP/frame-started"
token="$(flasher_token)"
feed_event tab-ready.sh '{}' >/dev/null &
ready_pid=$!
for ((attempt=0; attempt<100; attempt++)); do
  [[ ! -e "$token" ]] && break
  sleep 0.02
done
assert_no_file_matching "$token" "Stop revoked permission while the frame was in flight"
: > "$TEST_TMP/finish-frame"
wait "$ready_pid"
wait_for_file "$TEST_TMP/frame-finished"
assert_contains "$(capture_read)" "✅" "the ready title is written after the in-flight frame"
teardown_test

mkdir "$TEST_ROOT/path with spaces"
assert_no_file_matching "$TEST_ROOT/path with spaces"'/missing*' "unmatched glob with spaces"
touch "$TEST_ROOT/path with spaces/present"
if assert_no_file_matching "$TEST_ROOT/path with spaces"'/pre*' >/dev/null; then
  echo "FAIL: a matching glob in a path with spaces was missed"
  exit 1
fi
ln -s missing "$TEST_ROOT/path with spaces/dangling"
if assert_no_file_matching "$TEST_ROOT/path with spaces/dangling" >/dev/null; then
  echo "FAIL: a dangling symlink still occupies its literal path"
  exit 1
fi
rm -rf "$TEST_ROOT/path with spaces"

echo "test_osc_write: OK"
