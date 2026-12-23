#!/usr/bin/env bash
# For each kill-on-event entry script (tab-title, tab-thinking, tab-ready, tab-green):
# spawn flasher, run script, assert flasher gone.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

check_killer() {
  local script="$1" stdin_payload="$2"
  setup_test "killed_by_${script}"
  use_fixture single-repo

  feed_event tab-red.sh '{}' >/dev/null
  local token
  token="$(flasher_token)"
  assert_file_exists "$token" "permission token registered"
  feed_event "$script" "$stdin_payload" >/dev/null
  assert_no_file_matching "$token" "$script revokes the permission token"
  teardown_test
}

check_killer tab-title.sh    '{"tool_name":"Read","tool_input":{}}'
check_killer tab-thinking.sh '{}'
check_killer tab-ready.sh    '{}'
check_killer tab-green.sh    '{}'

echo "flasher_killed_by_each_entry: OK"
