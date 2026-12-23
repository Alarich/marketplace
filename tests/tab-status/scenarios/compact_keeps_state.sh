#!/usr/bin/env bash
# SessionStart{compact} does not wipe tally — same hook-config check as resume.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

HOOKS_JSON="$PLUGIN_ROOT/hooks/hooks.json"
matchers="$(jq -r '.hooks.SessionStart // [] | .[].matcher' "$HOOKS_JSON")"
case "$matchers" in
  *compact*) echo "FAIL: SessionStart should not register a compact handler; got: $matchers"; exit 1 ;;
esac

setup_test "compact_keeps_state"
use_fixture single-repo
seed_tally "services/api:feat/oauth"
assert_file_exists "$TEST_DATA/.tally" "tally seeded"

# No script invoked for compact — file remains.
assert_file_exists "$TEST_DATA/.tally" "tally preserved across compact"
teardown_test
echo "compact_keeps_state: OK"
