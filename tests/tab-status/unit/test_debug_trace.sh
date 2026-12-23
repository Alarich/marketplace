#!/usr/bin/env bash
# Tests _tabstatus_debug_trace — TAB_STATUS_DEBUG gating, log line shape, and
# cwd-pollution guard when CLAUDE_PLUGIN_DATA is unset.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"
# shellcheck source=../../../tab-status/scripts/lib/identity.sh
source "$SCRIPTS_DIR/lib/identity.sh"

# --- Case 1: DEBUG unset → no log written ---
setup_test "debug_off_writes_nothing"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
unset TAB_STATUS_DEBUG
_tabstatus_debug_trace "tab-ready" "miss" "/dev/pts/3" "ok" "1234"
assert_no_file_matching "$TEST_DATA/.discovery.log" "no log when DEBUG unset"
unset CLAUDE_PLUGIN_DATA
teardown_test

# --- Case 2: DEBUG=0 → no log written ---
setup_test "debug_zero_writes_nothing"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_DEBUG=0
export TAB_STATUS_DEBUG
_tabstatus_debug_trace "tab-ready" "miss" "/dev/pts/3" "ok" "1234"
assert_no_file_matching "$TEST_DATA/.discovery.log" "no log when DEBUG=0"
unset CLAUDE_PLUGIN_DATA TAB_STATUS_DEBUG
teardown_test

# --- Case 3: DEBUG=1 → log line written with required fields ---
setup_test "debug_on_writes_line"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_DEBUG=1
export TAB_STATUS_DEBUG
TAB_STATUS_HOOK_INPUT='{"session_id": "trace-session"}'
export TAB_STATUS_HOOK_INPUT
_tabstatus_debug_trace "tab-thinking" "miss" "/dev/pts/3" "ok" "5678"
assert_file_exists "$TEST_DATA/.discovery.log" "log file created when DEBUG=1"
line="$(cat "$TEST_DATA/.discovery.log")"
# Each trace line needs: ISO-8601 timestamp, hook script name, $PPID, session_id
# (or "none"), cache hit/miss, candidate path, validation outcome.
assert_contains "$line" "hook=tab-thinking" "line includes hook name"
assert_contains "$line" "ppid=$PPID" "line includes PPID"
assert_contains "$line" "session=trace-session" "line includes session_id"
assert_contains "$line" "cache=miss" "line includes cache status"
assert_contains "$line" "picked=/dev/pts/3" "line includes picked path"
assert_contains "$line" "valid=ok" "line includes validation outcome"
assert_contains "$line" "shell_pid=5678" "line includes shell_pid"
# ISO-8601 timestamp in UTC at start
case "$line" in
  20[0-9][0-9]-[01][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z*) : ;;
  *) echo "FAIL: line missing ISO-8601 timestamp prefix; got: $line"; exit 1 ;;
esac
unset CLAUDE_PLUGIN_DATA TAB_STATUS_DEBUG TAB_STATUS_HOOK_INPUT
teardown_test

# --- Case 4: DEBUG=1 with no session_id → 'none' literal ---
setup_test "debug_no_session_id"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_DEBUG=1
export TAB_STATUS_DEBUG
unset TAB_STATUS_HOOK_INPUT
_tabstatus_debug_trace "tab-ready" "hit" "/dev/pts/9" "ok" ""
line="$(cat "$TEST_DATA/.discovery.log")"
assert_contains "$line" "session=none" "empty session_id renders as 'none'"
assert_contains "$line" "shell_pid=none" "empty shell_pid renders as 'none'"
unset CLAUDE_PLUGIN_DATA TAB_STATUS_DEBUG
teardown_test

# --- Case 5: DEBUG=1 captures rejection cause ---
setup_test "debug_captures_rejection"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_DEBUG=1
export TAB_STATUS_DEBUG
_tabstatus_debug_trace "tab-thinking" "miss" "/dev/null" "tty_nr_mismatch" "999"
line="$(cat "$TEST_DATA/.discovery.log")"
assert_contains "$line" "valid=tty_nr_mismatch" "rejection reason recorded"
assert_contains "$line" "picked=/dev/null" "fallback path recorded on rejection"
unset CLAUDE_PLUGIN_DATA TAB_STATUS_DEBUG
teardown_test

# --- Case 6: DEBUG=1 with CLAUDE_PLUGIN_DATA unset → no cwd pollution ---
# Guards against the regression where _tabstatus_debug_trace fell back to '.'
# and littered the user's cwd with .discovery.log files (cache helpers already
# no-op in this case; debug trace must match).
setup_test "debug_no_data_dir_noop"
unset CLAUDE_PLUGIN_DATA
TAB_STATUS_DEBUG=1
export TAB_STATUS_DEBUG
cd "$TEST_TMP"
_tabstatus_debug_trace "tab-ready" "miss" "/dev/pts/3" "ok" "1234"
assert_no_file_matching "$TEST_TMP/.discovery.log" "no log written when CLAUDE_PLUGIN_DATA unset"
cd "$TESTS_DIR"
unset TAB_STATUS_DEBUG
teardown_test

# --- Case 7b: size cap truncates log past 1 MiB ---
# Without a size cap, persistent TAB_STATUS_DEBUG=1 grows the log unbounded
# because every append refreshes mtime and the 7-day prune never fires.
# Pre-seed a >1 MiB log; one trace write should leave it ≤ ~256 KiB plus the
# new line.
setup_test "debug_size_cap"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_DEBUG=1
export TAB_STATUS_DEBUG
log="$TEST_DATA/.discovery.log"
# Seed: ~1.2 MiB of fake lines (numbered so we can verify the suffix survived).
python3 - "$log" <<'PY'
import sys
path = sys.argv[1]
with open(path, 'w') as f:
    line = 'seed-line-' + 'x' * 100 + '\n'
    # 1.2 MiB total
    target = 1300 * 1024
    written = 0
    i = 0
    while written < target:
        s = f'{i:08d} {line}'
        f.write(s)
        written += len(s)
        i += 1
PY
before="$(wc -c < "$log")"
[[ "$before" -gt 1048576 ]] || { echo "FAIL: seed must exceed 1 MiB; got $before"; exit 1; }
_tabstatus_debug_trace "tab-ready" "hit" "/dev/pts/3" "ok" "1234"
after="$(wc -c < "$log")"
# After truncation: last 256 KiB of seed + one new trace line. Allow generous
# upper bound (300 KiB) to absorb the tail boundary.
[[ "$after" -lt 307200 ]] || { echo "FAIL: size cap did not truncate; before=$before after=$after"; exit 1; }
[[ "$after" -gt 0 ]] || { echo "FAIL: cap truncated to empty"; exit 1; }
# Tail must contain the just-written trace line
assert_contains "$(cat "$log")" "seed-line-" "rotation retains existing history"
last="$(tail -n 1 "$log")"
case "$last" in
  *"hook=tab-ready"*"picked=/dev/pts/3"*) : ;;
  *) echo "FAIL: trace line missing after truncation; got: $last"; exit 1 ;;
esac
unset CLAUDE_PLUGIN_DATA TAB_STATUS_DEBUG
teardown_test

# --- Case 7: multiple writes append, do not overwrite ---
setup_test "debug_append_only"
CLAUDE_PLUGIN_DATA="$TEST_DATA"
export CLAUDE_PLUGIN_DATA
TAB_STATUS_DEBUG=1
export TAB_STATUS_DEBUG
_tabstatus_debug_trace "tab-ready" "miss" "/dev/pts/3" "ok" "1"
_tabstatus_debug_trace "tab-thinking" "hit" "/dev/pts/3" "ok" "2"
lines="$(wc -l < "$TEST_DATA/.discovery.log")"
assert_eq "$((lines))" "2" "two writes produced two lines"
unset CLAUDE_PLUGIN_DATA TAB_STATUS_DEBUG
teardown_test

setup_test "debug_expires_idle_log"
log="$TEST_DATA/.discovery.log"
printf 'stale trace\n' > "$log"
touch -t 200001010000 "$log"
CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_DEBUG=1 \
  _tabstatus_debug_trace "tab-ready" "hit" "/dev/pts/3" "ok" "1234"
assert_eq "$(($(wc -l < "$log")))" "1" "expired entries are removed before append"
assert_contains "$(cat "$log")" "hook=tab-ready" "new trace survives idle expiry"
teardown_test

setup_test "debug_concurrent_rotation_keeps_new_entries"
log="$TEST_DATA/.discovery.log"
dd if=/dev/zero of="$log" bs=1024 count=1050 2>/dev/null
printf '\n' >> "$log"
pids=()
for i in {1..12}; do
  CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_DEBUG=1 \
    _tabstatus_debug_trace "trace-$i" "hit" "/dev/pts/3" "ok" "$i" &
  pids+=("$!")
done
wait "${pids[@]}"
assert_eq "$(grep -ac 'hook=trace-' "$log")" "12" "rotation keeps all concurrent traces"
teardown_test

setup_test "debug_unavailable_log_is_silent"
mkdir "$TEST_DATA/.discovery.log"
out="$(CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_DEBUG=1 \
  _tabstatus_debug_trace "tab-ready" "hit" "/dev/pts/3" "ok" "1234" 2>&1)"
assert_eq "$out" "" "debug log open failure is silent"
teardown_test

echo "test_debug_trace: OK"
