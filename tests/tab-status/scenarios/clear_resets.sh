#!/usr/bin/env bash
# /clear wipes tally + cache; next title shows project's own branch only.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

DOT=$' \xc2\xb7 '

setup_test "clear_resets"
use_fixture wrapper
proj_parent="$(basename "$(dirname "$TEST_PROJECT")")"
proj_base="$(basename "$TEST_PROJECT")"
seed_tally "services/api:feat/oauth" "services/web:main"
assert_file_exists "$TEST_DATA/.tally" "tally seeded"
printf "legacy cache\n" > "$TEST_DATA/.subrepo-cache"
printf 'touched\tservices/api\tmain\n' > "$TEST_DATA/.tally-pending.11111111"

# Fire SessionStart{clear} via tab-clear.sh
feed_event tab-clear.sh '{"hook_event_name":"SessionStart","matcher":"clear"}' >/dev/null

assert_no_file_matching "$TEST_DATA/.tally" "tally removed"
assert_no_file_matching "$TEST_DATA/.tally-pending.*" "deferred visits removed"
assert_no_file_matching "$TEST_DATA/.subrepo-cache" "cache removed (was absent or removed)"

# Next ready title shows wrapper's own branch (main) with no sub-repo, no (+N)
feed_event tab-ready.sh '{}' >/dev/null
title="$(capture_read)"
expected="✅ ${proj_parent}/${proj_base}${DOT}main"
assert_equals_exact "$title" "$expected" "post-clear ready title"

teardown_test
echo "clear_resets: OK"
