#!/usr/bin/env bash
# tab-thinking.sh emits the composed identity title with 💭 icon (no "Thinking..."
# word — the icon conveys the state, the slot is reused for identity).
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

DOT=$' \xc2\xb7 '

setup_test "thinking_single_repo"
use_fixture single-repo
proj_parent="$(basename "$(dirname "$TEST_PROJECT")")"
proj_base="$(basename "$TEST_PROJECT")"
expected="💭 ${proj_parent}/${proj_base}${DOT}main"
feed_event tab-thinking.sh '{}' >/dev/null
title="$(capture_read)"
assert_equals_exact "$title" "$expected" "thinking title (single-repo, main)"
teardown_test

# With sub-repo activity in tally
setup_test "thinking_with_subrepo"
use_fixture wrapper
proj_parent="$(basename "$(dirname "$TEST_PROJECT")")"
proj_base="$(basename "$TEST_PROJECT")"
seed_tally "services/api:feat/oauth"
expected="💭 ${proj_parent}/${proj_base}${DOT}services/api:feat/oauth"
feed_event tab-thinking.sh '{}' >/dev/null
title="$(capture_read)"
assert_equals_exact "$title" "$expected" "thinking title (wrapper + api)"
teardown_test

echo "test_thinking: OK"
