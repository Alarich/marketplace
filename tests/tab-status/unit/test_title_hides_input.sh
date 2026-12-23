#!/usr/bin/env bash
# PreToolUse titles show state, not tool input: the title ends in the tool's
# label, and no command, prompt, description, pattern, query or file path
# from tool_input appears in it.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

DOT=$' \xc2\xb7 '

# check <name> <json> <expected-label> <secret>...
# The title must end in " · <expected-label>" and contain none of the secrets.
check() {
  local name="$1" json="$2" label="$3" title secret
  shift 3
  setup_test "hides_${name}"
  use_fixture single-repo
  feed_event tab-title.sh "$json" >/dev/null
  title="$(capture_read)"
  case "$title" in
    *"$DOT$label") : ;;
    *) echo "FAIL: $name: title should end in '$DOT$label'; got: $title"; exit 1 ;;
  esac
  for secret in "$@"; do
    if [[ "$title" == *"$secret"* ]]; then
      echo "FAIL: $name: title leaks '$secret': $title"
      exit 1
    fi
  done
  teardown_test
}

check bash_command \
  '{"session_id":"s","cwd":"/tmp","tool_name":"Bash","tool_input":{"command":"curl -H token-abc https://example.invalid","description":"fetch the thing"}}' \
  "Bash" "curl" "token-abc" "fetch the thing"
check bash_jq_path \
  '{"tool_name":"Bash","tool_input":{"description":"the desc","command":"rm -rf build"}}' \
  "Bash" "the desc" "rm -rf"
check read_path \
  '{"tool_name":"Read","tool_input":{"file_path":"/some/dir/secret-notes.md"}}' \
  "Read" "secret-notes" "/some/dir"
check glob_pattern \
  '{"tool_name":"Glob","tool_input":{"pattern":"**/*.secret","path":"/some/dir"}}' \
  "Glob" "*.secret" "/some/dir"
check grep_pattern \
  '{"tool_name":"Grep","tool_input":{"pattern":"password=","path":"/x"}}' \
  "Grep" "password="
check web_query \
  '{"tool_name":"WebSearch","tool_input":{"query":"private search terms"}}' \
  "WebSearch" "private search"
check agent_prompt \
  '{"tool_name":"Agent","tool_input":{"description":"look around","prompt":"read everything in the vault"}}' \
  "Agent" "look around" "vault"
check skill_name \
  '{"session_id":"s","cwd":"/tmp","tool_name":"Skill","tool_input":{"skill":"my-skill","args":"secret args"}}' \
  "Skill: my-skill" "secret args"
check skill_jq_path \
  '{"tool_name":"Skill","tool_input":{"args":"secret args","skill":"other-skill"}}' \
  "Skill: other-skill" "secret args"
check mcp_tool \
  '{"tool_name":"mcp__files__read_file","tool_input":{"path":"/srv/private.txt"}}' \
  "files: read_file" "private.txt"
check ask_user \
  '{"tool_name":"AskUserQuestion","tool_input":{"questions":[{"question":"Delete prod?"}]}}' \
  "Waiting for input" "Delete prod"

# A tool label is capped at 40 characters.
setup_test "hides_long_label"
use_fixture single-repo
feed_event tab-title.sh "{\"tool_name\":\"mcp__$(printf 's%.0s' {1..30})__$(printf 'm%.0s' {1..30})\"}" >/dev/null
title="$(capture_read)"
label="${title##*$DOT}"
# Count the ellipsis as one character even where the locale counts bytes.
counted="${label/…/.}"
if (( ${#counted} > 40 )); then
  echo "FAIL: label longer than 40 chars (${#counted}): $label"
  exit 1
fi
assert_contains "$label" "…" "a cut label ends in an ellipsis"
teardown_test

# Once the question is answered, the title leaves "Waiting for input".
setup_test "hides_answered_question"
use_fixture single-repo
ASK='{"session_id":"q","tool_name":"AskUserQuestion","tool_input":{"questions":[]}}'
feed_event tab-title.sh "$ASK" >/dev/null
assert_contains "$(capture_read)" "Waiting for input" "question shows the waiting state"
feed_event tab-green.sh "$ASK" >/dev/null
case "$(capture_read)" in
  "💭 "*) : ;;
  *) echo "FAIL: after the answer the title should be thinking; got: $(capture_read)"; exit 1 ;;
esac
: > "$TEST_CAPTURE"
feed_event tab-green.sh '{"session_id":"q","tool_name":"Bash","tool_input":{}}' >/dev/null
assert_eq "$(($(wc -c < "$TEST_CAPTURE")))" "0" "PostToolUse for other tools leaves the title alone"
teardown_test

# No tool_name: no title write.
setup_test "hides_empty_tool"
use_fixture single-repo
feed_event tab-title.sh '{}' >/dev/null
assert_eq "$(($(wc -c < "$TEST_CAPTURE")))" "0" "empty tool_name produces no output"
teardown_test

setup_test "relative_tool_source"
use_fixture wrapper
json="$(jq -nc --arg cwd "$TEST_PROJECT/services/api" '{tool_name:"Read", cwd:$cwd, tool_input:{file_path:"oauth.ts"}}')"
feed_event tab-title.sh "$json" >/dev/null
assert_contains "$(capture_read)" "services/api:feat/oauth" "relative tool source uses the payload working directory"
json="$(jq -nc --arg cwd "$TEST_PROJECT/services/web" '{tool_name:"Read", cwd:$cwd, tool_input:"legacy"}')"
feed_event tab-title.sh "$json" >/dev/null
assert_contains "$(capture_read)" "services/web:main" "non-object tool input still falls back to payload cwd"
teardown_test

echo "test_title_hides_input: OK"
