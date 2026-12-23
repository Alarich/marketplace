#!/usr/bin/env bash
# Tests _tabstatus_discover_tty — process-tree walk with mocked ps.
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

# Helper: run discovery starting from a given pid, using the mocked ps.
run_discover() {
  local start_pid="$1"
  TAB_STATUS_PS_CMD="$mock_root/ps" _tabstatus_discover_tty "$start_pid"
}

# --- Case 1: direct invocation — bash[pts/3] → claude → hook ---
setup_test "walk_direct"
mock_root="$(mock_setup)"
mock_ps_add 1000 "pts/3" 999 claude
mock_ps_add 999  "pts/3" 1   bash
result="$(run_discover 1000)"
assert_eq "$result" "/dev/pts/3 999" "walk picks bash ancestor at pts/3"
teardown_test

# --- Case 2: wrapper between shell and claude — bash → npx → claude → hook ---
setup_test "walk_wrapper"
mock_root="$(mock_setup)"
mock_ps_add 2000 "pts/3" 1999 claude
mock_ps_add 1999 "pts/3" 1998 npx
mock_ps_add 1998 "pts/3" 1    bash
result="$(run_discover 2000)"
assert_eq "$result" "/dev/pts/3 1998" "walk traverses npx to reach bash"
teardown_test

# --- Case 3: no shell, but ancestor has a tty — fall back to first non-? tty ---
setup_test "walk_no_shell_fallback"
mock_root="$(mock_setup)"
mock_ps_add 3000 "pts/7" 2999 claude
mock_ps_add 2999 "pts/7" 2998 supervisord
mock_ps_add 2998 "?"     1    init
result="$(run_discover 3000)"
assert_eq "$result" "/dev/pts/7 3000" "fallback to first non-? ancestor"
teardown_test

# --- Case 4: every ancestor has '?' → empty result ---
setup_test "walk_no_tty_anywhere"
mock_root="$(mock_setup)"
mock_ps_add 4000 "?" 3999 claude
mock_ps_add 3999 "?" 3998 systemd-userwise
mock_ps_add 3998 "?" 1    init
result="$(run_discover 4000)"
assert_eq "$result" "" "no tty in any ancestor → empty"
teardown_test

# --- Case 5: hop cap at 16 — never reaches the shell at depth 17 ---
# Place a real shell with a valid tty at depth 17 (one past the cap). The walk
# must NOT reach it: result is empty. Removing the `$hops -lt 16` clause from
# the loop would let this test see /dev/pts/9 and fail — which is the point.
setup_test "walk_hop_cap_shell_just_past_cap"
mock_root="$(mock_setup)"
# Chain: 5020 (hop 0) → 5019 → ... → 5004 (hop 16) → 100 (depth 17, shell)
# All intermediate hops have `?` so no fallback gets set either.
mock_ps_add 5020 "?" 5019 hook
for i in $(seq 19 -1 5); do
  mock_ps_add "50$(printf '%02d' "$i")" "?" "50$(printf '%02d' $((i-1)))" "wrapper-$i"
done
mock_ps_add 5004 "pts/9"  100  wrapper-4
mock_ps_add 100  "pts/9"  1    bash
result="$(run_discover 5020)"
assert_eq "$result" "" "shell at depth 17 unreachable; cap halts at 16"
teardown_test

# --- Case 6: shell preferred over earlier non-? ancestor ---
# Tree: hook → wrapper(pts/3) → bash(pts/3) — both candidates same path,
# but the shell PID is what L3 cross-checks against. We assert the SHELL pid wins.
setup_test "walk_shell_preferred"
mock_root="$(mock_setup)"
mock_ps_add 6000 "pts/3" 5999 claude
mock_ps_add 5999 "pts/3" 5998 wrapper
mock_ps_add 5998 "pts/3" 1    bash
result="$(run_discover 6000)"
assert_eq "$result" "/dev/pts/3 5998" "shell pid (5998) returned, not wrapper (5999)"
teardown_test

# --- Case 7: macOS-style ps output (ttys003) ---
setup_test "walk_macos_form"
mock_root="$(mock_setup)"
mock_ps_add 7000 "ttys003" 6999 claude
mock_ps_add 6999 "ttys003" 1    zsh
result="$(run_discover 7000)"
assert_eq "$result" "/dev/ttys003 6999" "macOS ttys003 normalised and shell matched"
teardown_test

# --- Case 8: legacy macOS short form s003 ---
setup_test "walk_macos_legacy"
mock_root="$(mock_setup)"
mock_ps_add 8000 "s003" 7999 claude
mock_ps_add 7999 "s003" 1    bash
result="$(run_discover 8000)"
assert_eq "$result" "/dev/ttys003 7999" "legacy s003 form normalised"
teardown_test

# --- Case 9: login shell with leading dash (-bash) matches as a shell ---
setup_test "walk_login_shell"
mock_root="$(mock_setup)"
mock_ps_add 9000 "pts/4" 8999 claude
mock_ps_add 8999 "pts/4" 1    -bash
result="$(run_discover 9000)"
assert_eq "$result" "/dev/pts/4 8999" "login -bash recognised as shell"
teardown_test

# --- Case 10b: full-path shell (`/bin/bash`) matches via basename ---
# Some `ps -o comm=` invocations on macOS / non-default flags emit the full
# executable path. Discovery basenames the comm before checking the shell
# allowlist so these still match.
setup_test "walk_full_path_shell"
mock_root="$(mock_setup)"
mock_ps_add 10500 "pts/8" 10499 claude
mock_ps_add 10499 "pts/8" 1     /bin/bash
result="$(run_discover 10500)"
assert_eq "$result" "/dev/pts/8 10499" "/bin/bash basename matches as shell"
teardown_test

# --- Case 10: multi-word comm trails the line, parsing must keep going past it ---
# Real ps -o comm= can include spaces on macOS (full executable paths). The
# discovery walk uses positional parsing: first token = tty, second = ppid,
# REST of line = comm. A multi-word comm at an intermediate hop must not be
# parsed as further fields. Halt is still on the bash ancestor.
setup_test "walk_multi_word_comm"
mock_root="$(mock_setup)"
mock_ps_add 10000 "pts/5" 9999  claude
mock_ps_add 9999  "pts/5" 9998  node /opt/wrappers/run-with-env.js --flag
mock_ps_add 9998  "pts/5" 1     bash
result="$(run_discover 10000)"
assert_eq "$result" "/dev/pts/5 9998" "multi-word comm at intermediate hop parses cleanly; walk reaches bash"
teardown_test

setup_test "walk_nearest_terminal"
mock_root="$(mock_setup)"
mock_ps_add 11000 "pts/7" 10999 claude
mock_ps_add 10999 "pts/3" 1 bash
assert_eq "$(run_discover 11000)" "/dev/pts/7 11000" "outer shell on a different terminal cannot override"
teardown_test

echo "test_discover_walk: OK"
