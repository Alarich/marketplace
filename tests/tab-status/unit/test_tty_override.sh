#!/usr/bin/env bash
# Tests _tabstatus_tty resolution: override gating + discovery opt-out.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# --- Case A: production default with discovery disabled — write goes to /dev/null ---
# Discovery is disabled here (via feed_event_production's TAB_STATUS_NO_DISCOVERY=1)
# to keep the test from walking up to the developer's real terminal. The
# capture file should remain empty because writes were redirected to /dev/null.
setup_test "tty_production_default_no_discovery"
use_fixture single-repo
out="$(feed_event_production tab-thinking.sh '{}')"
assert_file_exists "$TEST_CAPTURE" "capture file exists"
size="$(wc -c < "$TEST_CAPTURE")"
assert_eq "$((size))" "0" "production default with discovery off: capture stays empty (writes go to /dev/null)"
teardown_test

# --- Case B: opt-in flag alone has no effect (TAB_STATUS_TEST=1, no TAB_STATUS_TTY) ---
# Use a synthetic process inspector so discovery can run without depending on
# the developer's terminal.
setup_test "tty_flag_alone_no_effect"
use_fixture single-repo
cat > "$TEST_TMP/ps" <<'EOF'
#!/bin/sh
: > "$TAB_STATUS_TEST_PS_MARKER"
printf '?? 1 init\n'
EOF
chmod +x "$TEST_TMP/ps"
(
  unset TAB_STATUS_TTY
  CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
    TAB_STATUS_TEST=1 TAB_STATUS_NO_DISCOVERY=0 TAB_STATUS_PS_CMD="$TEST_TMP/ps" \
    TAB_STATUS_TEST_PS_MARKER="$TEST_TMP/discovered" "$SCRIPTS_DIR/tab-thinking.sh" <<<'{}'
)
assert_file_exists "$TEST_TMP/discovered" "the flag alone does not bypass normal discovery"
size="$(wc -c < "$TEST_CAPTURE")"
assert_eq "$((size))" "0" "TAB_STATUS_TEST alone should not redirect to capture"
teardown_test

# --- Case C: both flags activate the override (TAB_STATUS_TEST=1 + TAB_STATUS_TTY) ---
setup_test "tty_both_flags_active"
use_fixture single-repo
feed_event tab-thinking.sh '{}' >/dev/null
size="$(wc -c < "$TEST_CAPTURE")"
[[ "$size" -gt 0 ]] || { echo "FAIL: capture should be non-empty when both vars set"; exit 1; }
title="$(capture_read)"
case "$title" in
  "💭 "*) : ;;
  *) echo "FAIL: captured title should start with '💭 '; got: $title"; exit 1 ;;
esac
teardown_test

# --- Case D: TAB_STATUS_NO_DISCOVERY=1 short-circuits to /dev/null ---
# Both override variables are set, so removing the opt-out would write.
setup_test "tty_no_discovery_skips_walk"
use_fixture single-repo
CLAUDE_PROJECT_DIR="$TEST_PROJECT" \
CLAUDE_PLUGIN_DATA="$TEST_DATA" \
TAB_STATUS_TTY="$TEST_CAPTURE" \
TAB_STATUS_TEST=1 \
TAB_STATUS_NO_DISCOVERY=1 \
  "$SCRIPTS_DIR/tab-thinking.sh" <<<'{}'
size="$(wc -c < "$TEST_CAPTURE")"
assert_eq "$((size))" "0" "TAB_STATUS_NO_DISCOVERY=1 → writes go to /dev/null"
teardown_test

# --- Case E: TERM_PROGRAM=vscode wins over the test-capture override ---
# VSCode's integrated terminal is skipped because writing OSC 0 into the
# discovered pty host has produced tab hangups. Case E sets the full
# TAB_STATUS_TTY + TAB_STATUS_TEST=1 override pair — without the vscode
# short-circuit the write would land in the capture file — and asserts
# that the capture stays empty because the vscode check runs first.
setup_test "tty_vscode_beats_override"
use_fixture single-repo
CLAUDE_PROJECT_DIR="$TEST_PROJECT" \
CLAUDE_PLUGIN_DATA="$TEST_DATA" \
TAB_STATUS_TTY="$TEST_CAPTURE" \
TAB_STATUS_TEST=1 \
TERM_PROGRAM=vscode \
  "$SCRIPTS_DIR/tab-thinking.sh" <<<'{}'
size="$(wc -c < "$TEST_CAPTURE")"
assert_eq "$((size))" "0" "TERM_PROGRAM=vscode → writes go to /dev/null (beats override)"
teardown_test

echo "test_tty_override: OK"
