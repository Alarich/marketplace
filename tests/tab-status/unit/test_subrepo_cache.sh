#!/usr/bin/env bash
# The hook resolves repository changes even if legacy cache records exist.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test "subrepo_refresh"
use_fixture wrapper
nested="$TEST_PROJECT/services/api/nested"
mkdir -p "$nested/.git"

# Legacy entries can be stale or truncated; neither affects the title.
printf '%s\tservices/web\n%s\tservices/' "$nested" "$nested" > "$TEST_DATA/.subrepo-cache"
payload="$(jq -cn --arg path "$nested/file" '{tool_name:"Read",tool_input:{file_path:$path}}')"
feed_event tab-title.sh "$payload" >/dev/null
assert_contains "$(capture_read)" "services/api:feat/oauth" "invalid nested marker is skipped"

printf 'ref: refs/heads/nested\n' > "$nested/.git/HEAD"
feed_event tab-title.sh "$payload" >/dev/null
assert_contains "$(capture_read)" "services/api/nested:nested" "new nearest repository is discovered"

rm -r "$nested/.git"
feed_event tab-title.sh "$payload" >/dev/null
assert_contains "$(capture_read)" "services/api:feat/oauth" "removed nearest repository resolves to its parent"

rm -r "$TEST_PROJECT/services/api/.git"
feed_event tab-title.sh "$payload" >/dev/null
title="$(capture_read)"
assert_contains "$title" " · main" "removed sub-repo falls back to the project branch"
[[ "$title" != *"services/api"* ]] || { echo "FAIL: stale sub-repo in title: $title"; exit 1; }

teardown_test
echo "test_subrepo_cache: OK"
