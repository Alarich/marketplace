#!/usr/bin/env bash
# identity_subrepo: lexical walk + project-bound check + worktree handling.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# shellcheck source=/dev/null
source "$PLUGIN_ROOT/scripts/lib/identity.sh"

# File in api → services/api:feat/oauth
setup_test "subrepo_api"
use_fixture wrapper
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "$TEST_PROJECT/services/api/oauth.ts")"
assert_eq "$out" "services/api:feat/oauth" "api → services/api:feat/oauth"
teardown_test

# File in web → services/web:main
setup_test "subrepo_web"
use_fixture wrapper
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "$TEST_PROJECT/services/web/index.ts")"
assert_eq "$out" "services/web:main" "web → services/web:main"
teardown_test

# File at wrapper root → empty (project's own .git, not a sub-repo)
setup_test "subrepo_root"
use_fixture wrapper
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "$TEST_PROJECT/README.md")"
assert_eq "$out" "" "wrapper root README → empty"
teardown_test

# File in worktree-subrepo → worktree-subrepo:wt-branch
setup_test "subrepo_worktree"
use_fixture wrapper
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "$TEST_PROJECT/worktree-subrepo/file.ts")"
assert_eq "$out" "worktree-subrepo:wt-branch" "worktree-subrepo branch resolved"
teardown_test

# Path outside project root → empty
setup_test "subrepo_outside_project"
use_fixture wrapper
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "/tmp/scratch/file.txt")"
assert_eq "$out" "" "outside project → empty"
teardown_test

# Relative path resolved correctly
setup_test "subrepo_relative_path"
use_fixture wrapper
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "services/api/oauth.ts")"
assert_eq "$out" "services/api:feat/oauth" "relative path resolved"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "README.md")"
assert_eq "$out" "" "slashless source resolves under the project root"
teardown_test

# Non-existent target file (Write tool case) — parent dir exists, sub-repo found
setup_test "subrepo_nonexistent_file"
use_fixture wrapper
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "$TEST_PROJECT/services/api/new-file.ts")"
assert_eq "$out" "services/api:feat/oauth" "non-existent file works (uses parent dir)"
teardown_test

# Deep path still finds the enclosing repository.
setup_test "subrepo_30_deep"
use_fixture wrapper
deep_path="$TEST_PROJECT/services/api"
for _ in $(seq 1 32); do deep_path="$deep_path/x"; done
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "$deep_path/file.ts")"
assert_eq "$out" "services/api:feat/oauth" "deep descendants resolve to the repo"
teardown_test

# Path with .. resolves lexically
setup_test "subrepo_dotdot"
use_fixture wrapper
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "$TEST_PROJECT/services/web/../api/oauth.ts")"
assert_eq "$out" "services/api:feat/oauth" "lexical .. resolves correctly"
teardown_test

setup_test "subrepo_symlink_aliases"
use_fixture wrapper
mkdir "$TEST_PROJECT/services/api/child"
ln -s "$TEST_PROJECT/services/api" "$TEST_PROJECT/alias"
ln -s "$TEST_PROJECT/services/api/child" "$TEST_PROJECT/child-alias"
ln -s "services/api/oauth.ts" "$TEST_PROJECT/file-alias"
ln -s "$TEST_PROJECT/file-alias" "$TEST_PROJECT/file-chain"
ln -s "$TEST_PROJECT" "$TEST_TMP/project-alias"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "alias/oauth.ts")"
assert_eq "$out" "services/api:feat/oauth" "directory alias shares repository identity"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "child-alias/new.ts")"
assert_eq "$out" "services/api:feat/oauth" "child alias resolves to its enclosing repository"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "file-chain")"
assert_eq "$out" "services/api:feat/oauth" "file symlink chains resolve to their target repository"
ln -s "cycle" "$TEST_PROJECT/cycle"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo "cycle")"
assert_eq "$out" "" "cyclic file symlinks stop without attribution"
CLAUDE_PROJECT_DIR="$TEST_TMP/project-alias" out="$(identity_subrepo "$TEST_PROJECT/services/api/oauth.ts")"
assert_eq "$out" "services/api:feat/oauth" "physical source is inside a symlinked project root"
teardown_test

setup_test "subrepo_path_names"
mkdir -p "$TEST_PROJECT/a" "$TEST_PROJECT/*/.git" "$TEST_PROJECT/"$'newline\n'/.git
printf 'ref: refs/heads/asterisk\n' > "$TEST_PROJECT/*/.git/HEAD"
printf 'ref: refs/heads/newline\n' > "$TEST_PROJECT/"$'newline\n'/.git/HEAD
out="$(cd "$TEST_PROJECT" && CLAUDE_PROJECT_DIR="$TEST_PROJECT" identity_subrepo '*/file')"
assert_eq "$out" "*:asterisk" "wildcards in repo names are literal"
CLAUDE_PROJECT_DIR=/ out="$(identity_subrepo "$TEST_PROJECT/*/file")"
assert_eq "$out" "${TEST_PROJECT#/}/*:asterisk" "root project contains descendants"
CLAUDE_PROJECT_DIR="$TEST_PROJECT" out="$(identity_subrepo $'newline\n/file')"
assert_eq "$out" $'newline\n:newline' "branch lookup preserves trailing newline in repo name"
teardown_test

echo "test_identity_subrepo: OK"
