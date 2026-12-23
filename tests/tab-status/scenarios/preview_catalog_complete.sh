#!/usr/bin/env bash
# preview-titles --catalog covers every canonical scenario and shows no
# tool input (commands) in any title.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

PREVIEW="$PLUGIN_ROOT/scripts/preview-titles"
assert_file_exists "$PREVIEW" "preview-titles script"

setup_test "preview_catalog"
odd_tmp="$TEST_TMP/"'quote"and\slash'
mkdir "$odd_tmp"
out="$(TMPDIR="$odd_tmp" "$PREVIEW" --catalog 2>&1)"

assert_contains "$out" "SCENARIO 1" "scenario 1 header"
assert_contains "$out" "SCENARIO 2" "scenario 2 header"
assert_contains "$out" "SCENARIO 3" "scenario 3 header"
assert_contains "$out" "SCENARIO 4" "scenario 4 header"
assert_contains "$out" "SCENARIO 5" "scenario 5 header"

# Titles show state, not tool input: none of the catalog's commands appear.
for cmd in "npm test" "rm -rf x" "prettier --write"; do
  if [[ "$out" == *"$cmd"* ]]; then
    echo "FAIL: catalog shows tool input '$cmd'"
    exit 1
  fi
done
assert_contains "$out" "long Bash command (not shown)" "long-command scenario"
assert_contains "$out" "services/api:feat/oauth" "file-based title renders under a quoted temp directory"
assert_contains "$out" "Permission needed" "permission steps contain visible frames"

cp -R "$PLUGIN_ROOT" "$TEST_TMP/broken-plugin"
printf '#!/bin/sh\nexit 0\n' > "$TEST_TMP/broken-plugin/scripts/tab-thinking.sh"
if "$TEST_TMP/broken-plugin/scripts/preview-titles" --catalog >/dev/null 2>&1; then
  echo "FAIL: an empty hook title reported a successful preview"
  exit 1
fi
teardown_test

echo "preview_catalog_complete: OK"
