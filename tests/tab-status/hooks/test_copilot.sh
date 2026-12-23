#!/usr/bin/env bash
# Copilot hook environment and payload aliases.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test "copilot_hooks"
trap teardown_test EXIT
use_fixture wrapper
foreign_data="$TEST_DATA"
copilot_data="$TEST_TMP/plugin-data/ai-dev-tools/tab-status"
mkdir -p "$copilot_data"

copilot_hook() (
  local script="$1" payload="$2" data="${3:-$copilot_data}"
  cd "$TEST_TMP"
  COPILOT_CLI=1 COPILOT_PROJECT_DIR="$TEST_PROJECT" COPILOT_PLUGIN_DATA="$data" \
    CLAUDE_PROJECT_DIR="$TEST_PROJECT" CLAUDE_PLUGIN_DATA="$data" \
    CLAUDE_CODE_DISABLE_TERMINAL_TITLE="" TAB_STATUS_TTY="$TEST_CAPTURE" \
    TAB_STATUS_TEST=1 TAB_STATUS_NO_DISCOVERY=0 "$SCRIPTS_DIR/$script.sh" <<<"$payload"
)

printf '/dev/null\n' > "$copilot_data/.tty.copilot-session"
notice="$(copilot_hook tab-session-start '{"hook_event_name":"SessionStart","session_id":"copilot-session"}')"
assert_eq "$notice" "" "Copilot SessionStart emits no Claude title warning"
assert_no_file_matching "$copilot_data/.env-warned" "Copilot does not record a Claude warning"
assert_no_file_matching "$copilot_data/.tty.copilot-session" "Copilot SessionStart clears the session TTY cache"

payload='{"hook_event_name":"PreToolUse","session_id":"copilot-session","tool_name":"Bash","tool_input":{"file_path":"services/api/oauth.ts","command":"synthetic-do-not-echo"}}'
copilot_hook tab-title "$payload"
title="$(capture_read)"
assert_contains "$title" "Bash" "Copilot PreToolUse paints the tool name"
if [[ "$title" == *synthetic-do-not-echo* ]]; then
  echo "FAIL: Copilot command leaked into the title"
  exit 1
fi

payload='{"hook_event_name":"PreToolUse","session_id":"copilot-session","tool_name":"Read","cwd":"services/api","tool_input":{"file_path":"services/api/oauth.ts"}}'
copilot_hook tab-title "$payload"
assert_contains "$(capture_read)" "services/api:feat/oauth" "Copilot uses its own project root"
assert_file_exists "$copilot_data/.tally.copilot-session" "Copilot tally uses the scoped state directory"
assert_no_file_matching "$foreign_data/.tally*" "Copilot keeps Claude state untouched"

wrong_data="$TEST_TMP/tab-status-wrong"
mkdir -p "$wrong_data"
rejected_payload="${payload/copilot-session/rejected-session}"
copilot_hook tab-title "$rejected_payload" "$wrong_data"
copilot_hook tab-title "$rejected_payload" "plugin-data/ai-dev-tools/tab-status"
assert_no_file_matching "$wrong_data/.tally*" "Copilot rejects a wrong state-directory suffix"
assert_no_file_matching "$foreign_data/.tally*" "Invalid Copilot data does not fall back to Claude state"
assert_no_file_matching "$copilot_data/.tally.rejected-session" "a relative path cannot open Copilot state"

: > "$TEST_CAPTURE"
copilot_hook tab-red '{"hookEventName":"PermissionRequest","sessionId":"copilot-session","toolName":"Bash","toolCallId":"pending-call","toolArgs":{"command":"synthetic-do-not-echo"}}'
TEST_DATA="$copilot_data"
token="$(flasher_token copilot-session)"
assert_file_exists "$token" "camelCase permission payload registers a scoped token"
for ((attempt=0; attempt<100; attempt++)); do
  [[ -s "$TEST_CAPTURE" ]] && break
  sleep 0.05
done
title="$(capture_read)"
assert_contains "$title" "Permission needed" "Copilot permission writes a frame"
if [[ "$title" == *synthetic-do-not-echo* ]]; then
  echo "FAIL: permission frame leaked the command"
  exit 1
fi
copilot_hook tab-green '{"hook_event_name":"PostToolUse","session_id":"copilot-session","tool_name":"Bash","tool_use_id":"other-call"}'
assert_file_exists "$token" "an unrelated invocation leaves the permission active"
copilot_hook tab-green '{"hook_event_name":"PostToolUse","session_id":"copilot-session","tool_name":"Bash","tool_use_id":"pending-call"}'
assert_no_file_matching "$token" "snake_case completion matches the camelCase permission invocation"

# Captured CLI shape: no invocation ID on the permission event.
copilot_hook tab-red '{"hookName":"permissionRequest","sessionId":"copilot-session","toolName":"bash","toolInput":{"command":"synthetic-do-not-echo"}}'
token="$(flasher_token copilot-session)"
assert_file_exists "$token" "native permission with no ID registers an alert"
copilot_hook tab-green '{"hook_event_name":"PostToolUse","session_id":"copilot-session","tool_name":"Bash","tool_use_id":"later-id"}'
assert_no_file_matching "$token" "native permission matches completion by canonical tool name"

echo "test_copilot: OK"
