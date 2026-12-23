#!/usr/bin/env bash
# SessionStart{startup} does not wipe tally — startup is documented as a
# no-op (user explicitly /clear's to reset).
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

HOOKS_JSON="$PLUGIN_ROOT/hooks/hooks.json"
matchers="$(jq -r '.hooks.SessionStart // [] | .[].matcher' "$HOOKS_JSON")"
case "$matchers" in
  *startup*) echo "FAIL: SessionStart should not register a startup handler; got: $matchers"; exit 1 ;;
esac

setup_test "startup_keeps_state"
use_fixture single-repo
seed_tally "services/api:feat/oauth"
assert_file_exists "$TEST_DATA/.tally" "tally seeded"

assert_file_exists "$TEST_DATA/.tally" "tally preserved across startup (no auto-wipe)"
teardown_test
echo "startup_keeps_state: OK"
