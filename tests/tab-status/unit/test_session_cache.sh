#!/usr/bin/env bash
# Tests session-id-keyed cache: hit, miss, stale rediscovery, PPID fallback,
# atomic write, 7-day prune.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"
# shellcheck source=../lib/mock_inspectors.sh
source "$TESTS_DIR/lib/mock_inspectors.sh"
# shellcheck source=../../../tab-status/scripts/lib/identity.sh
source "$SCRIPTS_DIR/lib/identity.sh"

# --- Case 1: session_id extracted from TAB_STATUS_HOOK_INPUT ---
setup_test "cache_session_id_present"
TAB_STATUS_HOOK_INPUT='{"session_id": "abc-123-def", "hook_event_name": "Stop"}'
export TAB_STATUS_HOOK_INPUT
assert_eq "$(_tabstatus_session_id)" "abc-123-def" "session_id extracted from JSON"
unset TAB_STATUS_HOOK_INPUT
teardown_test

# --- Case 2: session_id absent → empty ---
setup_test "cache_session_id_absent"
TAB_STATUS_HOOK_INPUT='{}'
export TAB_STATUS_HOOK_INPUT
assert_eq "$(_tabstatus_session_id)" "" "empty payload → empty session_id"
unset TAB_STATUS_HOOK_INPUT
teardown_test

# --- Case 3: malformed JSON → empty (jq fails gracefully) ---
setup_test "cache_session_id_malformed"
TAB_STATUS_HOOK_INPUT='not json'
export TAB_STATUS_HOOK_INPUT
assert_eq "$(_tabstatus_session_id)" "" "malformed JSON → empty"
unset TAB_STATUS_HOOK_INPUT
teardown_test

# --- Case 4: cache key uses session_id when present ---
setup_test "cache_key_session_id"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "xyz789"}'
export TAB_STATUS_HOOK_INPUT
assert_eq "$(_tabstatus_cache_key)" "xyz789" "cache key = sanitised session_id"
unset TAB_STATUS_HOOK_INPUT CLAUDE_PLUGIN_DATA
teardown_test

# --- Case 5: cache key falls back to $PPID when session_id is empty ---
setup_test "cache_key_ppid_fallback"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
unset TAB_STATUS_HOOK_INPUT
key="$(_tabstatus_cache_key)"
assert_eq "$key" "$PPID" "no session_id → PPID fallback"
unset CLAUDE_PLUGIN_DATA
teardown_test

# --- Case 6: cache_write creates the file atomically ---
setup_test "cache_write_basic"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "write-test"}'
export TAB_STATUS_HOOK_INPUT
_tabstatus_cache_write "/dev/null" "$$"
assert_file_exists "$TEST_DATA/.tty.write-test" "cache file written"
IFS= read -r contents < "$TEST_DATA/.tty.write-test"
assert_eq "$contents" "/dev/null" "cache contents are the path"
# No stray .tmp files
assert_no_file_matching "$TEST_DATA/.tty.write-test.tmp.*" "tmp file removed after atomic rename"
unset TAB_STATUS_HOOK_INPUT CLAUDE_PLUGIN_DATA
teardown_test

# --- Case 7: cache_read returns cached path when L0 still valid ---
setup_test "cache_read_hit"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "hit-test"}'
export TAB_STATUS_HOOK_INPUT
# Use a fake proc tree so the runner's controlling terminal is irrelevant.
mock_root="$(mock_setup)"
mock_stat_add /dev/null 1 3
export TAB_STATUS_PROC_DIR="$mock_root/proc" TAB_STATUS_STAT_CMD="$mock_root/stat"
_tabstatus_cache_write "/dev/null" "$$"
assert_eq "$(_tabstatus_cache_read)" "/dev/null" "a writable root-owned device passes re-validation"
printf '/dev/null\n%s %s 1.1\n' "$$" "$$" > "$TEST_DATA/.tty.hit-test"
assert_eq "$(_tabstatus_cache_read)" "" "same session under a different parent misses"
unset TAB_STATUS_PROC_DIR TAB_STATUS_STAT_CMD
unset TAB_STATUS_HOOK_INPUT CLAUDE_PLUGIN_DATA
teardown_test

# On systems without procfs the cached terminal must match fresh ps output.
setup_test "cache_read_native_ps"
(
  export CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_SESSION_ID="native"
  mock_root="$(mock_setup)"
  mock_stat_add /dev/null 1 3
  export TAB_STATUS_PROC_DIR="$TEST_TMP/unavailable" TAB_STATUS_STAT_CMD="$mock_root/stat"
  export TAB_STATUS_PS_CMD="$mock_root/ps"
  mock_ps_add "$PPID" /dev/null 1 bash
  _tabstatus_cache_write /dev/null "$$"
  assert_eq "$(_tabstatus_cache_read)" /dev/null "matching BSD ps route is accepted"
  : > "$mock_root/ps_db"
  mock_ps_add "$PPID" ttys002 1 bash
  assert_eq "$(_tabstatus_cache_read)" "" "changed BSD ps route invalidates the cache"
)
teardown_test

# --- Case 8: cache_read returns empty when path no longer exists ---
setup_test "cache_read_stale_missing"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "stale-test"}'
export TAB_STATUS_HOOK_INPUT
_tabstatus_cache_write "/dev/pts/99999" "$$"
result="$(_tabstatus_cache_read)"
assert_eq "$result" "" "stale path → empty"
# A stale reader cannot remove a concurrent replacement.
assert_file_exists "$TEST_DATA/.tty.stale-test" "cache miss leaves replacement to discovery"
unset TAB_STATUS_HOOK_INPUT CLAUDE_PLUGIN_DATA
teardown_test

# --- Case 9: cache_read returns empty when no cache file exists ---
setup_test "cache_read_no_file"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "absent"}'
export TAB_STATUS_HOOK_INPUT
result="$(_tabstatus_cache_read)"
assert_eq "$result" "" "no cache file → empty"
unset TAB_STATUS_HOOK_INPUT CLAUDE_PLUGIN_DATA
teardown_test

# --- Case 10: 7-day prune removes old siblings on write ---
setup_test "cache_prune_old"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "current"}'
export TAB_STATUS_HOOK_INPUT
# Create a sibling file with mtime 8 days ago
old_file="$TEST_DATA/.tty.old-session"
printf '/dev/pts/0' > "$old_file"
# Create a recent sibling (1 day old) that should survive.
recent_file="$TEST_DATA/.tty.recent-session"
printf '/dev/pts/1' > "$recent_file"
python3 - "$old_file" "$recent_file" <<'PY'
import os
import sys
import time

now = time.time()
for path, days in zip(sys.argv[1:], (8, 1)):
    timestamp = now - days * 86400
    os.utime(path, (timestamp, timestamp))
PY
# Write the current cache, triggering the prune
_tabstatus_cache_write "/dev/null" "$$"
assert_no_file_matching "$old_file" "8-day-old sibling pruned"
assert_file_exists "$recent_file" "1-day-old sibling preserved"
assert_file_exists "$TEST_DATA/.tty.current" "current write present"
unset TAB_STATUS_HOOK_INPUT CLAUDE_PLUGIN_DATA
teardown_test

# --- Case 11: cache_clear removes current session's cache ---
setup_test "cache_clear_current"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "clear-target"}'
export TAB_STATUS_HOOK_INPUT
printf '/dev/null' > "$TEST_DATA/.tty.clear-target"
# Add another session's file that should survive
printf '/dev/null' > "$TEST_DATA/.tty.other-session"
_tabstatus_cache_clear
assert_no_file_matching "$TEST_DATA/.tty.clear-target" "current session cache cleared"
assert_file_exists "$TEST_DATA/.tty.other-session" "other session cache preserved"
unset TAB_STATUS_HOOK_INPUT CLAUDE_PLUGIN_DATA
teardown_test

# --- Case 12: session_id with filesystem-hostile chars is sanitised ---
setup_test "cache_key_sanitise"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "abc/../etc/passwd"}'
export TAB_STATUS_HOOK_INPUT
key="$(_tabstatus_cache_key)"
case "$key" in
  */*) echo "FAIL: cache key contains slash: $key"; exit 1 ;;
esac
assert_eq "$key" "abc_.._etc_passwd" "path separators replaced; dots/dashes/underscores preserved (still a safe filename)"
unset TAB_STATUS_HOOK_INPUT CLAUDE_PLUGIN_DATA
teardown_test

# --- Case 13: defensive no-op when CLAUDE_PLUGIN_DATA is unset ---
# Cache read/write/clear MUST NOT touch the cwd when CLAUDE_PLUGIN_DATA is
# missing. Guards against hooks fired in unusual contexts polluting the user's
# working tree with .tty.* files.
setup_test "cache_no_data_dir_noop"
unset CLAUDE_PLUGIN_DATA
TAB_STATUS_HOOK_INPUT='{"session_id": "no-data"}'
export TAB_STATUS_HOOK_INPUT
# Operate from a known-empty dir so any leak would be visible
cd "$TEST_TMP"
_tabstatus_cache_write "/dev/null" "$$"
_tabstatus_cache_clear
result="$(_tabstatus_cache_read)"
assert_eq "$result" "" "no CLAUDE_PLUGIN_DATA → read is empty"
assert_no_file_matching "$TEST_TMP/.tty.*" "no cache files leaked into cwd"
cd "$TESTS_DIR"
unset TAB_STATUS_HOOK_INPUT
teardown_test

setup_test "cache_open_failure_is_silent"
CLAUDE_PLUGIN_DATA="$TEST_TMP/tab-status-not-a-directory"
touch "$CLAUDE_PLUGIN_DATA"
assert_eq "$(_tabstatus_cache_write /dev/null "$$" 2>&1)" "" "failed cache opens stay silent"
unset CLAUDE_PLUGIN_DATA
teardown_test

# Failed routes back off while discovery keeps seeing the same device and PID.
setup_test "cache_failed_route_backoff"
(
  export CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_SESSION_ID="backoff"
  _tabstatus_validate_tty() { printf ok; }
  _tabstatus_discover_tty() { printf '%s %s' "$candidate" "$$"; }
  candidate=/dev/pts/20
  printf '%s\n%s %s 1.1\n' "$candidate" "$PPID" "$$" > "$TEST_DATA/.tty.backoff"
  touch "$TEST_DATA/.bad-tty.1.1"
  assert_eq "$(_tabstatus_tty)" /dev/null "recent failure suppresses the same route"
  # Stand in for BSD find, which rounds a 30 second age up to one minute.
  (
    OSTYPE=darwin24
    find() {
      [[ "$2 $3" == "-mmin -"* ]] || return 1
      (( 1 >= ${3#-} )) || printf '%s\n' "$1"
    }
    assert_eq "$(_tabstatus_tty)" /dev/null "the cooldown lasts a minute with BSD find"
  )
  candidate=/dev/pts/21
  assert_eq "$(_tabstatus_tty)" "$candidate" "a changed route is eligible immediately"
  printf '%s\n%s %s 1.1\n' "$candidate" "$PPID" "$$" > "$TEST_DATA/.tty.backoff"
  touch -t 200001010000 "$TEST_DATA/.bad-tty.1.1"
  assert_eq "$(_tabstatus_tty)" "$candidate" "a failed route is eligible after the cooldown"
)
teardown_test

echo "test_session_cache: OK"
