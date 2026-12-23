#!/usr/bin/env bash
# SessionStart{resume} does not wipe tally — no hook is registered for resume,
# so the file should still be there.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# Verify hooks.json registers SessionStart only with the `clear` matcher.
HOOKS_JSON="$PLUGIN_ROOT/hooks/hooks.json"
matchers="$(jq -r '.hooks.SessionStart // [] | .[].matcher' "$HOOKS_JSON")"
[[ "$matchers" == "clear" ]] || { echo "FAIL: SessionStart matchers should be only 'clear'; got: $matchers"; exit 1; }

# Tally seeded; no script wired for resume; tally remains.
setup_test "resume_keeps_state"
use_fixture single-repo
seed_tally "services/api:feat/oauth"
assert_file_exists "$TEST_DATA/.tally" "tally seeded"

# (No script to invoke for resume — the absence of a hook means the file is
# untouched. We only assert hook config above.)

assert_file_exists "$TEST_DATA/.tally" "tally still present (no resume hook to wipe it)"
teardown_test
echo "resume_keeps_state: OK"
