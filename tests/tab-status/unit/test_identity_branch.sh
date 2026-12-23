#!/usr/bin/env bash
# identity_branch: HEAD parsing across all fixtures.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# shellcheck source=/dev/null
source "$PLUGIN_ROOT/scripts/lib/identity.sh"

run_branch_case() {
  local fixture="$1" expected="$2"
  setup_test "branch_${fixture//[^A-Za-z0-9]/_}"
  use_fixture "$fixture"
  local out
  out="$(identity_branch "$TEST_PROJECT")"
  assert_eq "$out" "$expected" "fixture=$fixture"
  teardown_test
}

# Regular branch
run_branch_case single-repo "main"

# Feature branch
run_branch_case single-repo-feat "feat-x"

# Detached HEAD → @<7-char>
run_branch_case detached "@a3f2c1d"

# Malformed HEAD → empty
run_branch_case malformed-head ""

# Empty HEAD → empty
run_branch_case empty-head ""

# Trailing whitespace tolerated → main
run_branch_case head-trailing-whitespace "main"

# No .git → empty
setup_test "branch_no_git"
mkdir -p "$TEST_PROJECT"
out="$(identity_branch "$TEST_PROJECT")"
assert_eq "$out" "" "no .git → empty"
teardown_test

# Worktree pointer (use the wrapper's worktree-subrepo as the project)
setup_test "branch_worktree"
use_fixture wrapper
out="$(identity_branch "$TEST_PROJECT/worktree-subrepo")"
assert_eq "$out" "wt-branch" "worktree HEAD followed via gitdir:"
teardown_test

setup_test "branch_head_validation"
mkdir -p "$TEST_PROJECT/.git"
printf '1234567890abcdef%.0s' {1..4} > "$TEST_PROJECT/.git/HEAD"
assert_eq "$(identity_branch "$TEST_PROJECT")" "@1234567" "SHA-256 detached HEAD"
for ref in 'a b' 'a..b' 'a.lock/b' 'a/@{b' 'a//b' 'a\b' 'a[b' 'a*b' 'a~b' 'a^b' 'a?b' 'a:b'; do
  printf 'ref: refs/heads/%s\n' "$ref" > "$TEST_PROJECT/.git/HEAD"
  assert_eq "$(identity_branch "$TEST_PROJECT")" "" "invalid ref $ref"
done
teardown_test

setup_test "branch_pointer_path"
mkdir -p "$TEST_PROJECT/git dir "
printf 'ref: refs/heads/pointer\n' > "$TEST_PROJECT/git dir /HEAD"
printf 'ref: refs/heads/unrelated\n' > "$TEST_PROJECT/HEAD"
printf 'gitdir: git dir \n' > "$TEST_PROJECT/.git"
assert_eq "$(identity_branch "$TEST_PROJECT")" "pointer" "gitdir trailing space"
printf 'gitdir: \n' > "$TEST_PROJECT/.git"
assert_eq "$(identity_branch "$TEST_PROJECT")" "" "empty gitdir cannot read adjacent HEAD"
teardown_test

echo "test_identity_branch: OK"
