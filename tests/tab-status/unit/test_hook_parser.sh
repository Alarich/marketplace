#!/usr/bin/env bash
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"
# shellcheck source=../../../tab-status/scripts/lib/identity.sh
source "$SCRIPTS_DIR/lib/identity.sh"

setup_test "hook_parser"
trap teardown_test EXIT

parsed() {
  local TAB_STATUS_HOOK_INPUT="$1" TAB_STATUS_SESSION_ID TS_TOOL TS_SOURCE TS_SKILL vars
  vars="$(_tabstatus_hook_vars tool)" || return 1
  eval "$vars"
  printf '%s|%s|%s|%s' "$TAB_STATUS_SESSION_ID" "$TS_TOOL" "$TS_SOURCE" "$TS_SKILL"
}

assert_eq "$(parsed '{"session_id":"old","tool_input":{"path":"/preferred"},"session_id":"new","cwd":"/cwd","tool_name":"Bash"}')" \
  "new|Bash|/preferred|" "last session_id wins across nested input"
assert_eq "$(parsed '{"some\"session_id":"spoof","sess\u0069on_id":"real","tool_name":"Read","tool_input":{"file_path":"/source"}}')" \
  "real|Read|/source|" "escaped key is decoded and a key suffix is ignored"
assert_eq "$(parsed '{"tool_name":"Bash","cwd":"/cwd","tool_input":{"pattern":"/pattern","path":"/preferred"}}')" \
  "|Bash|/preferred|" "tool_input path beats cwd even for Bash"
assert_eq "$(parsed '{"tool_name":"Bash","cwd":"/cwd","tool_input":{"file_path":"","path":"/preferred"}}')" \
  "|Bash||" "explicit empty file_path beats path and cwd"
# The escaped description sends the same payload through jq.
for extra in '' ',"description":"a\tb"'; do
  assert_eq "$(parsed '{"tool_name":"NotebookEdit","cwd":"/cwd","tool_input":{"notebook_path":"/sub/a.ipynb"'"$extra"'}}')" \
    "|NotebookEdit|/sub/a.ipynb|" "notebook_path is the source path"
  assert_eq "$(parsed '{"tool_name":"Grep","cwd":"/cwd","tool_input":{"pattern":"/api/users"'"$extra"'}}')" \
    "|Grep|/cwd|" "a Grep regex is not a source path"
  assert_eq "$(parsed '{"tool_name":"Grep","cwd":"/cwd","tool_input":{"pattern":"x","path":"/sub"'"$extra"'}}')" \
    "|Grep|/sub|" "a Grep path is the source path"
  assert_eq "$(parsed '{"tool_name":"Glob","cwd":"/cwd","tool_input":{"pattern":"/sub/*.ts"'"$extra"'}}')" \
    "|Glob|/sub/*.ts|" "a Glob pattern is the source path"
done

touch "$TEST_DATA/.tally" "$TEST_DATA/.tally.scoped"
for input in '{"session_id":"scoped"' '{"session_id":"scoped"} {' '{"session_id":"scoped"} {}'; do
  if parsed "$input"; then
    echo "FAIL: an invalid or multiple JSON payload was accepted" >&2
    exit 1
  fi
  feed_event tab-clear.sh "$input" >/dev/null
  assert_file_exists "$TEST_DATA/.tally.scoped" "invalid input preserves scoped state"
  assert_file_exists "$TEST_DATA/.tally" "invalid input preserves unscoped state"
done

printf '{"session_id":"scoped"}\000' |
  CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_TEST=1 TAB_STATUS_TTY="$TEST_CAPTURE" \
    "$SCRIPTS_DIR/tab-clear.sh"
assert_file_exists "$TEST_DATA/.tally.scoped" "literal NUL does not truncate payload into valid JSON"

feed_event tab-green.sh '{"tool_response":{"content":[]},"session_id":"scoped","tool_name":"AskUserQuestion"}' >/dev/null
assert_contains "$(capture_read)" "💭" "nested response before tool still resets waiting title"
: > "$TEST_CAPTURE"
feed_event tab-green.sh '{"tool_response":"result [text]","tool_name":"ExitPlanMode"}' >/dev/null
assert_contains "$(capture_read)" "💭" "bracketed response before tool still resets waiting title"

: > "$TEST_CAPTURE"
printf -v padding '%140000s' ''
input='{"session_id":"scoped","prompt":"'${padding}'"}'
errors="$(TAB_STATUS_HOOK_INPUT=inherited feed_event tab-thinking.sh "$input" 2>&1 >/dev/null)"
assert_eq "$errors" "" "oversized payload with inherited export emits no errors"
assert_contains "$(capture_read)" "💭" "oversized payload with inherited export writes title"

mkdir -p "$TEST_TMP/damaged"
cp "$SCRIPTS_DIR/tab-ready.sh" "$TEST_TMP/damaged/tab-ready.sh"
errors="$(bash "$TEST_TMP/damaged/tab-ready.sh" 2>&1 <<< '{"session_id":"scoped"}')"
assert_eq "$errors" "" "Stop exits cleanly without identity library"
echo "test_hook_parser: OK"
