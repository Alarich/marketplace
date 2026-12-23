#!/usr/bin/env bash
# Lock label transformation: mcp__files__read_file → files: read_file.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

check_label() {
  local tool="$1" expected_label="$2"
  setup_test "label_${tool//[^A-Za-z0-9]/_}"
  use_fixture single-repo
  feed_event tab-title.sh "{\"tool_name\":\"$tool\"}" >/dev/null
  local title
  title="$(capture_read)"
  assert_contains "$title" "$expected_label" "tool=$tool"
  teardown_test
}

check_label mcp__files__read_file "files: read_file"
check_label mcp__files__write_file "files: write_file"
check_label mcp__some_server__some_method "some_server: some_method"

# Non-mcp tools keep their name verbatim
check_label Read "Read"
check_label Bash "Bash"

# shellcheck source=/dev/null
source "$PLUGIN_ROOT/scripts/lib/identity.sh"
_tabstatus_label label "Read" 0
assert_eq "$label" "" "zero cap produces an empty label"

echo "test_label_cleanup: OK"
