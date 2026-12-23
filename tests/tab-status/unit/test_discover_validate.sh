#!/usr/bin/env bash
# Tests _tabstatus_validate_tty — L0 structural + L3 tty_nr cross-check.
# The function echoes a reason marker on stdout; returns 0 on "ok", 1 otherwise.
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

# --- L0: nonexistent path rejected ---
setup_test "validate_not_exist"
mock_root="$(mock_setup)"
reason="$(_tabstatus_validate_tty "$TEST_TMP/nope" 2>/dev/null || true)"
assert_eq "$reason" "not_exist" "nonexistent → not_exist"
teardown_test

# --- L0: regular file rejected ---
setup_test "validate_not_chardev"
mock_root="$(mock_setup)"
touch "$TEST_TMP/regular_file"
reason="$(_tabstatus_validate_tty "$TEST_TMP/regular_file" 2>/dev/null || true)"
assert_eq "$reason" "not_chardev" "regular file → not_chardev"
teardown_test

# --- L3: matching tty_nr passes (or bad_owner kicks in first for non-root) ---
setup_test "validate_l3_match"
mock_root="$(mock_setup)"
mock_proc_stat 100 "100 (bash) S 1 100 100 34819 100 0 0 0 0 0 0 0 0 0 20 0 1 0"
mock_stat_add "/dev/null" "88" "3"
reason="$(TAB_STATUS_STAT_CMD="$mock_root/stat" \
          TAB_STATUS_PROC_DIR="$mock_root/proc" \
          _tabstatus_validate_tty "/dev/null" 100 2>/dev/null || true)"
case "$reason" in
  ok|bad_owner) : ;;
  *) echo "FAIL: unexpected reason on /dev/null match: $reason"; exit 1 ;;
esac
teardown_test

# --- L3: mismatching tty_nr rejects ---
setup_test "validate_l3_mismatch"
mock_root="$(mock_setup)"
mock_proc_stat 200 "200 (bash) S 1 200 200 34819 200 0 0 0 0 0 0 0 0 0 20 0 1 0"
mock_stat_add "/dev/null" "89" "7"
reason="$(TAB_STATUS_STAT_CMD="$mock_root/stat" \
          TAB_STATUS_PROC_DIR="$mock_root/proc" \
          _tabstatus_validate_tty "/dev/null" 200 2>/dev/null || true)"
# Either tty_nr_mismatch (L3 fired before owner check passed) or bad_owner (owner check came first).
# bad_owner is checked BEFORE L3 in the function, so on non-root we'd see bad_owner.
case "$reason" in
  tty_nr_mismatch|bad_owner) : ;;
  *) echo "FAIL: expected mismatch or bad_owner; got: $reason"; exit 1 ;;
esac
teardown_test

# --- L3 decode: high-bit minor (minor > 255) ---
setup_test "validate_l3_high_minor"
mock_root="$(mock_setup)"
# tty_nr 1083392 → major=136, minor=256. We provide matching stat.
mock_proc_stat 300 "300 (bash) S 1 300 300 1083392 300 0 0 0 0 0 0 0 0 0 20 0 1 0"
mock_stat_add "/dev/null" "88" "100"
reason="$(TAB_STATUS_STAT_CMD="$mock_root/stat" \
          TAB_STATUS_PROC_DIR="$mock_root/proc" \
          _tabstatus_validate_tty "/dev/null" 300 2>/dev/null || true)"
case "$reason" in
  ok|bad_owner) : ;;
  tty_nr_mismatch) echo "FAIL: high-minor decode broken — values disagreed"; exit 1 ;;
  *) echo "FAIL: unexpected: $reason"; exit 1 ;;
esac
teardown_test

# --- L3 absent proc/stat is tolerated (only L0 runs) ---
setup_test "validate_l3_no_proc_stat"
mock_root="$(mock_setup)"
# No proc/<pid>/stat written for pid 999
reason="$(TAB_STATUS_STAT_CMD="$mock_root/stat" \
          TAB_STATUS_PROC_DIR="$mock_root/proc" \
          _tabstatus_validate_tty "/dev/null" 999 2>/dev/null || true)"
case "$reason" in
  ok|bad_owner) : ;;
  *) echo "FAIL: missing proc/<pid>/stat should skip L3; got: $reason"; exit 1 ;;
esac
teardown_test

# --- Direct decode-formula check (independent of validate fn) ---
# proc(5) encoding:
#   major = (tty_nr >> 8) & 0xff
#   minor = (tty_nr & 0xff) | ((tty_nr >> 12) & 0xfff00)
decode_major() { echo $(( ($1 >> 8) & 0xfff )); }
decode_minor() { echo $(( ($1 & 0xff) | (($1 >> 12) & 0xfff00) )); }
assert_eq "$(decode_major 34819)" "136" "decode major from 34819 (pts/3)"
assert_eq "$(decode_minor 34819)" "3"   "decode minor from 34819 (pts/3)"
assert_eq "$(decode_major 1083392)" "136" "decode major from 1083392 (pts/256)"
assert_eq "$(decode_minor 1083392)" "256" "decode minor from 1083392 (pts/256)"

# --- _tabstatus_check_tty_nr: matching tty_nr/stat → ok ---
# The integration cases above can short-circuit on bad_owner before L3 runs.
# This helper bypasses ownership, exercising the decode-and-compare path itself.
setup_test "check_tty_nr_match"
mock_root="$(mock_setup)"
mock_proc_stat 500 "500 (bash) S 1 500 500 34819 500 0 0 0 0 0 0 0 0 0 20 0 1 0"
mock_stat_add "/dev/null" "88" "3"
reason="$(TAB_STATUS_STAT_CMD="$mock_root/stat" \
          TAB_STATUS_PROC_DIR="$mock_root/proc" \
          _tabstatus_check_tty_nr "/dev/null" 500)"
assert_eq "$reason" "ok" "tty_nr 34819 decodes to 136:3 and matches stat → ok"
teardown_test

# --- _tabstatus_check_tty_nr: differing major/minor → tty_nr_mismatch ---
setup_test "check_tty_nr_mismatch"
mock_root="$(mock_setup)"
mock_proc_stat 600 "600 (bash) S 1 600 600 34819 600 0 0 0 0 0 0 0 0 0 20 0 1 0"
mock_stat_add "/dev/null" "89" "7"
reason="$(TAB_STATUS_STAT_CMD="$mock_root/stat" \
          TAB_STATUS_PROC_DIR="$mock_root/proc" \
          _tabstatus_check_tty_nr "/dev/null" 600)"
assert_eq "$reason" "tty_nr_mismatch" "kernel says 136:3, stat says 137:7 → tty_nr_mismatch"
teardown_test

# --- _tabstatus_check_tty_nr: high-minor path matches ---
setup_test "check_tty_nr_high_minor"
mock_root="$(mock_setup)"
mock_proc_stat 700 "700 (bash) S 1 700 700 1083392 700 0 0 0 0 0 0 0 0 0 20 0 1 0"
mock_stat_add "/dev/null" "88" "100"
reason="$(TAB_STATUS_STAT_CMD="$mock_root/stat" \
          TAB_STATUS_PROC_DIR="$mock_root/proc" \
          _tabstatus_check_tty_nr "/dev/null" 700)"
assert_eq "$reason" "ok" "high-minor decode 0x108300 → 136:256 matches stat 0x88:0x100"
teardown_test

# --- _tabstatus_check_tty_nr: empty shell_pid → skip (empty) ---
setup_test "check_tty_nr_no_pid"
mock_root="$(mock_setup)"
reason="$(TAB_STATUS_PROC_DIR="$mock_root/proc" _tabstatus_check_tty_nr "/dev/null" "")"
assert_eq "$reason" "" "empty shell_pid → L3 skipped"
teardown_test

# --- _tabstatus_check_tty_nr: missing proc_dir → skip ---
setup_test "check_tty_nr_no_proc"
reason="$(TAB_STATUS_PROC_DIR="/nonexistent.$$" _tabstatus_check_tty_nr "/dev/null" 999)"
assert_eq "$reason" "" "missing proc_dir → L3 skipped"
teardown_test

# --- _tabstatus_check_tty_nr: missing /proc/<pid>/stat → skip ---
setup_test "check_tty_nr_no_stat_file"
mock_root="$(mock_setup)"
# No mock_proc_stat call — /proc/999/stat does not exist
reason="$(TAB_STATUS_STAT_CMD="$mock_root/stat" \
          TAB_STATUS_PROC_DIR="$mock_root/proc" \
          _tabstatus_check_tty_nr "/dev/null" 999)"
assert_eq "$reason" "" "missing /proc/<pid>/stat → L3 skipped (no rejection)"
teardown_test

# --- _tabstatus_proc_tty_nr handles comm with spaces ---
setup_test "proc_tty_nr_comm_with_spaces"
mock_root="$(mock_setup)"
# Linux's /proc/<pid>/stat has comm wrapped in parens and may contain spaces.
mock_proc_stat 400 "400 (my weird comm) S 1 400 400 34819 400 0 0 0 0 0 0 0 0 0 20 0 1 0"
tty_nr="$(TAB_STATUS_PROC_DIR="$mock_root/proc" _tabstatus_proc_tty_nr 400)"
assert_eq "$tty_nr" "34819" "comm-with-spaces stat parses correctly"
teardown_test

setup_test "check_tty_nr_high_major"
mock_root="$(mock_setup)"
mock_proc_stat 800 "800 (bash) S 1 800 800 65795 800"
mock_stat_add /dev/null 101 3
reason="$(TAB_STATUS_STAT_CMD="$mock_root/stat" TAB_STATUS_PROC_DIR="$mock_root/proc" \
  _tabstatus_check_tty_nr /dev/null 800)"
assert_eq "$reason" "ok" "Linux major 257 is not truncated to 1"
if stat -Lc '%t %T' /dev/null >/dev/null 2>&1; then
  mock_proc_stat 800 "800 (bash) S 1 800 800 259 800"
  ln -s /dev/null "$TEST_TMP/device"
  reason="$(TAB_STATUS_PROC_DIR="$mock_root/proc" _tabstatus_check_tty_nr "$TEST_TMP/device" 800)"
  assert_eq "$reason" "ok" "stat follows the device symlink"
fi
teardown_test

echo "test_discover_validate: OK"
