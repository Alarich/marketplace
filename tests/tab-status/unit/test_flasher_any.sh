#!/usr/bin/env bash
# PostToolUse checks for tokens and ignores old PID records.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# shellcheck source=/dev/null
source "$PLUGIN_ROOT/scripts/lib/identity.sh"

setup_test "flasher_any"
gate() { if CLAUDE_PLUGIN_DATA="$TEST_DATA" _tabstatus_flasher_any; then echo yes; else echo no; fi; }

assert_eq "$(gate)" no "empty data dir has no token"
: > "$TEST_DATA/.flash-pid.legacy"
assert_eq "$(gate)" no "legacy PID record does not count"
TOKEN="$TEST_DATA/.flash-token.001122334455.sess-A"
printf '/dev/pts/9\n' > "$TOKEN"
assert_eq "$(gate)" yes "published token counts"
CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_SESSION_ID=sess-A flasher_kill
assert_eq "$(gate)" no "revoked token no longer counts"
teardown_test
