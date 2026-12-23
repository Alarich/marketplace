#!/usr/bin/env bash
# tab-ready.sh emits the composed identity title with ✅ icon (no "READY" word
# — the icon conveys the state, the slot is reused for identity).
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

DOT=$' \xc2\xb7 '

setup_test "ready_single_repo"
use_fixture single-repo
proj_parent="$(basename "$(dirname "$TEST_PROJECT")")"
proj_base="$(basename "$TEST_PROJECT")"
expected="✅ ${proj_parent}/${proj_base}${DOT}main"
feed_event tab-ready.sh '{}' >/dev/null
title="$(capture_read)"
assert_equals_exact "$title" "$expected" "ready title (single-repo, main)"
teardown_test

# With (+N) suffix
setup_test "ready_with_plus_n"
use_fixture wrapper
proj_parent="$(basename "$(dirname "$TEST_PROJECT")")"
proj_base="$(basename "$TEST_PROJECT")"
seed_tally "services/api:feat/oauth" "services/web:main"
expected="✅ ${proj_parent}/${proj_base}${DOT}services/web:main (+1)"
feed_event tab-ready.sh '{}' >/dev/null
title="$(capture_read)"
assert_equals_exact "$title" "$expected" "ready title (wrapper, current=web, +1)"
teardown_test

echo "test_ready: OK"
