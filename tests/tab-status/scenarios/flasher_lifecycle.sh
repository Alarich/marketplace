#!/usr/bin/env bash
# Spawn flasher via tab-red.sh, observe alternation, kill via tab-green.sh,
# assert process gone and no orphans.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test "flasher_lifecycle"
use_fixture single-repo

# Spawn flasher
feed_event tab-red.sh '{"tool_name":"Bash","tool_use_id":"waiting"}' >/dev/null
TOKEN="$(flasher_token)"
assert_file_exists "$TOKEN" "permission token registered"

# The flasher writes with `>` (truncate), so the capture file always holds the
# CURRENT icon only. Poll across one full alternation cycle to observe both.
# Allow a delayed first update and sample frequently enough to see both frames.
saw_red=0
saw_white=0
for ((sample=0; sample<100; sample++)); do
  sleep 0.1
  cur="$(capture_read)"
  case "$cur" in
    🔴*) saw_red=1 ;;
    ⚪*) saw_white=1 ;;
  esac
  if (( saw_red && saw_white )); then
    break
  fi
done

(( saw_red ))   || { echo "FAIL: red icon never observed in capture"; exit 1; }
(( saw_white )) || { echo "FAIL: white icon never observed in capture"; exit 1; }

# PostToolUse revokes the token and the worker leaves the capture alone.
feed_event tab-green.sh '{"tool_name":"Read"}' >/dev/null
assert_file_exists "$TOKEN" "an unrelated tool cannot clear the alert"
feed_event tab-green.sh '{"tool_name":"Bash","tool_use_id":"parallel"}' >/dev/null
assert_file_exists "$TOKEN" "a different invocation of the same tool cannot clear the alert"
feed_event tab-green.sh '{"tool_name":"Bash","tool_use_id":"waiting"}' >/dev/null
assert_no_file_matching "$TOKEN" "permission token revoked"
assert_contains "$(capture_read)" 💭 "the finished tool's alert title gives way to thinking"
printf 'sentinel' > "$TEST_CAPTURE"
sleep 1.1
assert_eq "$(cat "$TEST_CAPTURE")" sentinel "revoked worker leaves the title alone"

feed_event tab-red.sh '{"tool_name":"Bash","tool_use_id":"first"}' >/dev/null
first_token="$(flasher_token)"
feed_event tab-red.sh '{"tool_name":"Bash","tool_use_id":"second"}' >/dev/null
second_token="$(flasher_token)"
if [[ "$first_token" == "$second_token" ]]; then
  echo "FAIL: parallel alerts share a token"
  exit 1
fi
feed_event tab-green.sh '{"tool_name":"Bash","tool_use_id":"second"}' >/dev/null
case "$(capture_read)" in
  💭*) echo "FAIL: thinking title shown while another alert is pending"; exit 1 ;;
esac
assert_no_file_matching "$second_token" "completion clears the second invocation"
assert_file_exists "$first_token" "the first invocation remains pending"
: > "$TEST_CAPTURE"
for ((sample=0; sample<50; sample++)); do
  [[ -s "$TEST_CAPTURE" ]] && break
  sleep 0.1
done
assert_contains "$(capture_read)" "Permission needed" "the remaining invocation still flashes"
feed_event tab-green.sh '{"tool_name":"Bash","tool_use_id":"first"}' >/dev/null
assert_no_file_matching "$first_token" "completion clears the remaining invocation"
assert_contains "$(capture_read)" 💭 "the last completed alert repaints the title"

teardown_test
echo "flasher_lifecycle: OK"
