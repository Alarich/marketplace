#!/usr/bin/env bash
# identity_project: parent/basename derivation.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# shellcheck source=/dev/null
source "$PLUGIN_ROOT/scripts/lib/identity.sh"

# Regular project
CLAUDE_PROJECT_DIR="/home/user/code/acme/example-app" out="$(identity_project)"
assert_eq "$out" "acme/example-app" "regular project"

# Generic parent
CLAUDE_PROJECT_DIR="/home/user/code/my-app" out="$(identity_project)"
assert_eq "$out" "code/my-app" "generic parent"

# Project at filesystem root
CLAUDE_PROJECT_DIR="/foo" out="$(identity_project)"
assert_eq "$out" "foo" "at filesystem root"

# Deep-nested
CLAUDE_PROJECT_DIR="/a/b/c/d/e/f/g" out="$(identity_project)"
assert_eq "$out" "f/g" "deep-nested still parent/basename"

# Trailing slash tolerated
CLAUDE_PROJECT_DIR="/home/user/code/acme/example-app/" out="$(identity_project)"
assert_eq "$out" "acme/example-app" "trailing slash tolerated"

# Unset / empty
unset CLAUDE_PROJECT_DIR
out="$(identity_project)"
assert_eq "$out" "" "unset CLAUDE_PROJECT_DIR"

CLAUDE_PROJECT_DIR="/home/user/code///my-app" out="$(identity_project)"
assert_eq "$out" "code/my-app" "repeated slashes before basename preserve parent label"

echo "test_identity_project: OK"
