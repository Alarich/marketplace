#!/usr/bin/env bash
# /clear stops the flasher and removes .flash-pid.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test "clear_kills_flasher"
use_fixture single-repo

feed_event tab-red.sh '{}' >/dev/null
TOKEN="$(flasher_token)"
assert_file_exists "$TOKEN" "permission token registered"
feed_event tab-clear.sh '{}' >/dev/null
assert_no_file_matching "$TOKEN" "/clear revokes permission token"
teardown_test
echo "clear_kills_flasher: OK"
