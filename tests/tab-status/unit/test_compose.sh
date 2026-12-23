#!/usr/bin/env bash
# identity_compose: every documented title shape with full equality.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# shellcheck source=/dev/null
source "$PLUGIN_ROOT/scripts/lib/identity.sh"

DOT=$' \xc2\xb7 '  # canonical separator: ASCII space + U+00B7 + ASCII space

# Idle in single-repo on main → "✅ <project>·main" (using parent/basename)
setup_test "compose_single_repo_idle"
use_fixture single-repo
proj_dir="$TEST_PROJECT"
proj_parent="$(basename "$(dirname "$proj_dir")")"
proj_base="$(basename "$proj_dir")"
expected="✅ ${proj_parent}/${proj_base}${DOT}main"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  out="$(identity_compose '✅')"
assert_equals_exact "$out" "$expected" "single-repo idle"
teardown_test

# Idle in single-repo-feat → "✅ <project>·feat-x"
setup_test "compose_feat_idle"
use_fixture single-repo-feat
proj_dir="$TEST_PROJECT"
proj_parent="$(basename "$(dirname "$proj_dir")")"
proj_base="$(basename "$proj_dir")"
expected="✅ ${proj_parent}/${proj_base}${DOT}feat-x"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  out="$(identity_compose '✅')"
assert_equals_exact "$out" "$expected" "feat-x idle"
teardown_test

# Wrapper with sub-repo activity (api touched)
setup_test "compose_wrapper_with_subrepo"
use_fixture wrapper
proj_dir="$TEST_PROJECT"
proj_parent="$(basename "$(dirname "$proj_dir")")"
proj_base="$(basename "$proj_dir")"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  tally_update "services/api" "feat/oauth"
expected="✅ ${proj_parent}/${proj_base}${DOT}services/api:feat/oauth"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  out="$(identity_compose '✅')"
assert_equals_exact "$out" "$expected" "wrapper with sub-repo only"
teardown_test

# Wrapper with two sub-repos → "(+1)"
setup_test "compose_wrapper_with_plus_one"
use_fixture wrapper
proj_dir="$TEST_PROJECT"
proj_parent="$(basename "$(dirname "$proj_dir")")"
proj_base="$(basename "$proj_dir")"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  tally_update "services/api" "feat/oauth"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  tally_update "services/web" "main"
expected="✅ ${proj_parent}/${proj_base}${DOT}services/web:main (+1)"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  out="$(identity_compose '✅')"
assert_equals_exact "$out" "$expected" "wrapper with (+1)"
teardown_test

# With activity slot
setup_test "compose_with_activity"
use_fixture single-repo
proj_dir="$TEST_PROJECT"
proj_parent="$(basename "$(dirname "$proj_dir")")"
proj_base="$(basename "$proj_dir")"
expected="🔍 ${proj_parent}/${proj_base}${DOT}main${DOT}Read: foo.ts"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  out="$(identity_compose '🔍' 'Read: foo.ts')"
assert_equals_exact "$out" "$expected" "with activity"
teardown_test

# No git, no sub-repo → just project + activity
setup_test "compose_no_git"
mkdir -p "$TEST_PROJECT"
proj_parent="$(basename "$(dirname "$TEST_PROJECT")")"
proj_base="$(basename "$TEST_PROJECT")"
expected="💭 ${proj_parent}/${proj_base}"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  out="$(identity_compose '💭')"
assert_equals_exact "$out" "$expected" "no git → no branch slot"
teardown_test

# Long activity emitted in full (no truncation)
setup_test "compose_long_activity"
use_fixture single-repo
proj_dir="$TEST_PROJECT"
proj_parent="$(basename "$(dirname "$proj_dir")")"
proj_base="$(basename "$proj_dir")"
LONG_ACTIVITY="Bash: $(printf 'x%.0s' $(seq 1 250))"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  out="$(identity_compose '⚡' "$LONG_ACTIVITY")"
assert_eq "$out" "⚡ $proj_parent/$proj_base$DOT"'main'"$DOT$LONG_ACTIVITY" "long activity emitted in full"
teardown_test

# The title takes its current path and suffix from one tally read.
setup_test "compose_one_snapshot"
use_fixture wrapper
out="$(
  export CLAUDE_PROJECT_DIR="$TEST_PROJECT"
  _tabstatus_tally_read() {
    if [[ -f "$TEST_DATA/snapshot-read" ]]; then
      printf '2\tservices/web'
    else
      touch "$TEST_DATA/snapshot-read"
      printf '1\tservices/api'
    fi
  }
  identity_compose '✅'
)"
assert_contains "$out" "services/api:feat/oauth (+1)" "current path and count use the same snapshot"
teardown_test

echo "test_compose: OK"
