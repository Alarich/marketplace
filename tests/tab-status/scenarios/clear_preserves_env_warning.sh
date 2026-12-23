#!/usr/bin/env bash
# /clear does NOT wipe .env-warned (one-time warning persists).
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test "clear_preserves_env_warning"
use_fixture single-repo
mkdir -p "$TEST_DATA"
touch "$TEST_DATA/.env-warned"

feed_event tab-clear.sh '{"hook_event_name":"SessionStart","matcher":"clear"}' >/dev/null

assert_file_exists "$TEST_DATA/.env-warned" ".env-warned preserved across /clear"
teardown_test
echo "clear_preserves_env_warning: OK"
