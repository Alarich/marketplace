#!/usr/bin/env bash
# Hot-path cost guard. A jq start costs tens of ms and a `ps` sweep reads the
# whole process table, so: Claude Code's usual payload shapes parse without
# jq, unusual ones fork jq at most once, the per-tool hooks never run `ps`
# when no flasher exists, the bash fast path agrees with jq, and a healthy
# title write returns without waiting out a polling sleep.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test "hook_cost"
use_fixture wrapper
SHIM="$TEST_TMP/shim"; LOG="$TEST_TMP/fork.log"
export TAB_STATUS_COST_LOG="$LOG"
mkdir -p "$SHIM"
for cmd in jq ps; do
  printf '#!/usr/bin/env bash\nprintf "%%s\\n" %q >> "$TAB_STATUS_COST_LOG"\nexec %q "$@"\n' \
    "$cmd" "$(command -v "$cmd")" > "$SHIM/$cmd"
  chmod +x "$SHIM/$cmd"
done

# forks <cmd> <script> <json> — number of <cmd> runs during one hook run
forks() {
  : > "$LOG"
  PATH="$SHIM:$PATH" feed_event "$2" "$3" >/dev/null || return
  grep -c "^$1\$" "$LOG" || true
}
mkdir "$TEST_TMP/broken-hooks"
printf '#!/bin/sh\nexit 1\n' > "$TEST_TMP/broken-hooks/fail"
chmod +x "$TEST_TMP/broken-hooks/fail"
if SCRIPTS_DIR="$TEST_TMP/broken-hooks" forks jq fail '{}'; then
  echo "FAIL: a failed hook reported a fork count"
  exit 1
fi

# Field order as Claude Code sends it: top-level strings, then tool_input.
HEAD_="\"session_id\":\"cost\",\"transcript_path\":\"/t.jsonl\",\"hook_event_name\":\"PreToolUse\""
READ="{$HEAD_,\"tool_name\":\"Read\",\"tool_input\":{\"file_path\":\"README.md\"}}"
EDIT="{$HEAD_,\"tool_name\":\"Edit\",\"tool_input\":{\"file_path\":\"services/api/oauth.ts\",\"old_string\":\"a {\",\"new_string\":\"b\"}}"
BASH_="{$HEAD_,\"tool_name\":\"Bash\",\"tool_input\":{\"command\":\"ls\",\"description\":\"list\"}}"
GLOB="{$HEAD_,\"tool_name\":\"Glob\",\"tool_input\":{\"pattern\":\"*.ts\",\"path\":\"services/web\"}}"
STOP="{\"session_id\":\"cost\",\"transcript_path\":\"/t.jsonl\",\"hook_event_name\":\"Stop\",\"stop_hook_active\":false}"

assert_eq "$(forks jq tab-title.sh "$READ")" "0" "PreToolUse Read: no jq"
assert_eq "$(forks jq tab-title.sh "$EDIT")" "0" "PreToolUse Edit in a sub-repo (cache miss, tally write): no jq"
assert_eq "$(forks jq tab-title.sh "$EDIT")" "0" "PreToolUse Edit in a sub-repo (cache hit): no jq"
assert_eq "$(forks jq tab-title.sh "$BASH_")" "0" "PreToolUse Bash: no jq"
assert_eq "$(forks jq tab-title.sh "$GLOB")" "0" "PreToolUse Glob (path beats pattern): no jq"
assert_eq "$(forks jq tab-title.sh '{"tool_name":"mcp__test__tool","tool_input":{"path":"a"}}')" "0" "flat MCP call: no jq"
assert_eq "$(forks jq tab-title.sh '{"tool_name":"Read","cwd":"/a\u0020b","tool_input":"legacy"}')" "1" "escaped cwd and non-object input use jq once"
assert_eq "$(forks jq tab-ready.sh "$STOP")" "0" "Stop: no jq"
assert_eq "$(forks jq tab-thinking.sh "$STOP")" "0" "UserPromptSubmit: no jq"
assert_eq "$(forks jq tab-green.sh "$READ")" "0" "PostToolUse without a flasher: no jq"
POST='{"session_id":"cost","tool_name":"Bash","tool_response":{"stdout":"","stderr":"","interrupted":false}}'
assert_eq "$(forks jq tab-green.sh "$POST")" "0" "ordinary PostToolUse skips parsing even with a nested response"

: > "$TEST_CAPTURE"
assert_eq "$(forks jq tab-green.sh '{"session_id":"cost","tool_name":"AskUser\u0051uestion"}')" "1" \
  "escaped input request goes through the full parser"
assert_contains "$(capture_read)" "💭" "escaped input request clears the waiting title"

assert_eq "$(forks ps tab-title.sh "$READ")" "0" "PreToolUse without a flasher: no ps"
assert_eq "$(forks ps tab-title.sh "$GLOB")" "0" "PreToolUse Glob without a flasher: no ps"
assert_eq "$(forks ps tab-green.sh "$READ")" "0" "PostToolUse without a flasher: no ps"
assert_eq "$(forks ps tab-thinking.sh "$STOP")" "0" "UserPromptSubmit without a flasher: no ps"
assert_eq "$(forks ps tab-ready.sh "$STOP")" "0" "Stop never sweeps the process table"

# A crashed session's PID file with a dead PID does not force the slow path,
# and the gate removes it.
( true ) & DEAD_PID=$!
wait "$DEAD_PID" 2>/dev/null || true
printf '%s\n/dev/pts/9\n' "$DEAD_PID" > "$TEST_DATA/.flash-pid.crashed"
assert_eq "$(forks jq tab-green.sh "$READ")" "0" "PostToolUse with a dead PID file: no jq"
assert_file_exists "$TEST_DATA/.flash-pid.crashed" "PostToolUse ignores legacy PID records"

# A payload over the 128 KiB per-variable exec limit (a big Write) still
# titles: the payload is never exported, so `dirname`, `ps` and jq can start.
BIG_CONTENT="$(printf 'x%.0s' $(seq 1 140000))"
BIG="{$HEAD_,\"tool_name\":\"Write\",\"tool_input\":{\"file_path\":\"README.md\",\"content\":\"$BIG_CONTENT\"}}"
: > "$TEST_CAPTURE"
big_err="$(feed_event tab-title.sh "$BIG" 2>&1 >/dev/null)"
assert_eq "$big_err" "" "big payload: no stderr"
assert_contains "$(capture_read)" "Write" "big payload: title written"

# shellcheck source=../../../tab-status/scripts/lib/identity.sh
source "$PLUGIN_ROOT/scripts/lib/identity.sh"

# --- The fast path returns what jq returns, or declines ---
# parsed <mode> <json> — "sid|tool|source|skill" via _tabstatus_hook_vars
parsed() {
  local TAB_STATUS_SESSION_ID TS_TOOL TS_SOURCE TS_SKILL
  TAB_STATUS_HOOK_INPUT="$2"
  eval "$(_tabstatus_hook_vars "$1")"
  printf '%s|%s|%s|%s' "$TAB_STATUS_SESSION_ID" "$TS_TOOL" "$TS_SOURCE" "$TS_SKILL"
}
# by_jq <json> — the same fields straight from jq
by_jq() {
  jq -r '[(.session_id // ""), (.tool_name // ""),
          (.tool_input.file_path // .tool_input.path // .tool_input.pattern // .cwd // ""),
          (.tool_input.skill // "")] | join("|")' <<<"$1"
}
for json in "$READ" "$EDIT" "$BASH_" "$GLOB" \
  '{"session_id":"s","tool_name":"Skill","tool_input":{"skill":"x-y","args":"z"}}' \
  '{"session_id":"s","cwd":"/a b/c","tool_name":"Bash","tool_input":{"command":"x"}}' \
  '{"session_id":"s","cwd":"/a\"b","tool_name":"Bash","tool_input":{"command":"x"}}' \
  '{"session_id":"s","tool_name":"Read","tool_input":{"file_path":"/x\\ty"}}' \
  '{"session_id":"s","tool_name":"Read","tool_input":{"limit":1,"file_path":"/late"}}' \
  '{"tool_name":"mcp__a__b","tool_input":{"session_id":"nested"},"session_id":"top"}' \
  '{"tool_name":"Bash","tool_input":{"cwd":"/nested"},"cwd":"/top","session_id":"s"}' \
  '{"session_id":"s","tool_name":"Bash","tool_input":{"command":"\"session_id\":\"no\""}}' \
  '{"tool_input":{"file_path":"/in"},"tool_name":"Read","session_id":"s"}' \
  '{"tool_input":{"tool_name":"Read","file_path":"/fake"},"tool_name":"Bash","cwd":"/real"}' \
  '{"transcript_path":"\"session_id\":\"evil\"","session_id":"good","cwd":"\"cwd\":\"/evil\"","tool_name":"Bash","tool_input":{}}' \
  '{"cwd":"/a\\\"tool_name\":\"Read","session_id":"s","tool_name":"Bash","tool_input":{}}' \
  '{"session_id":"s","tool_name":"Read","tool_input":{"file_path":"/a\"b"}}' \
  '{"session_id":"s","tool_name":"Skill","tool_input":{"skill":"a\"b"}}'; do
  assert_eq "$(parsed tool "$json")" "$(by_jq "$json")" "fast path agrees with jq: $json"
done
assert_eq "$(parsed tool '{"tool_name":"mcp__a__b","tool_input":{"session_id":"nested"},"session_id":"top"}')" \
  "top|mcp__a__b||" "a nested tool_input.session_id never wins"
unset TAB_STATUS_HOOK_INPUT

# A healthy regular-file write should not pay the old unconditional 10 ms
# polling floor. Count each write's first requested delay while still
# letting the worker run. Extra polls depend on when the writer is scheduled.
(
  sleep_log="$TEST_TMP/sleep.log"
  : > "$sleep_log"
  sleep() {
    printf '%s %s\n' "$write" "$1" >> "$sleep_log"
    command sleep "$@"
  }
  start=$(date +%s%N 2>/dev/null || echo x)
  for ((write=1; write<=20; write++)); do
    title="poll-cost $write"
    CLAUDE_PLUGIN_DATA="$TEST_DATA" _tabstatus_osc_write "$title" "$TEST_CAPTURE"
    assert_eq "$(capture_read)" "$title" "healthy title write $write succeeds"
  done
  finish=$(date +%s%N 2>/dev/null || echo x)
  read -r first_ms requested_ms slow_write < <(
    LC_ALL=C awk '
      {
        delay = $2 * 1000
        total += delay
        if (!seen[$1]++) {
          first += delay
          if (delay >= 10 && !slow) slow = $1
        }
      }
      END { printf "%.0f %.0f %d\n", first, total, slow }
    ' "$sleep_log"
  )
  if [[ "$start" =~ ^[0-9]+$ && "$finish" =~ ^[0-9]+$ ]]; then
    echo "  20 healthy writes: $(( (finish - start) / 1000000 )) ms elapsed"
  fi
  echo "  20 healthy writes requested ${first_ms} ms in first polls, ${requested_ms} ms across all polls"
  if (( slow_write )); then
    echo "FAIL: healthy title write $slow_write requested at least 10 ms in its first poll"
    exit 1
  fi
)
teardown_test

echo "test_hook_cost: OK"
