#!/usr/bin/env bats

load test_helper

setup() {
  command -v node >/dev/null 2>&1 || skip "node not found"
  sg_setup
  sg_project
  SG_CLAUDE_DATA="$CLAUDE_PLUGIN_DATA"
  unset CLAUDE_PLUGIN_DATA
  export COPILOT_CLI=1
  export COPILOT_HOME="$SG_TMP/copilot"
  export COPILOT_PROJECT_DIR="$SG_PROJ"
  export COPILOT_PLUGIN_DATA="$SG_TMP/plugin-data/ai-dev-tools/skill-guard"
  mkdir -p "$COPILOT_PLUGIN_DATA"
  user_config '{"guards":{"example":{"start":["/example-workflow:prepare"],"enforce":true,"require_after_change":[{"bash":"fixture-tool inspect"}],"block_until_required":[]}}}'
}

teardown() {
  sg_teardown
}

copilot_prompt() {
  local event='{"sessionId":"copilot-1","prompt":"/example-workflow/prepare draft"}'
  run "$SG_SCRIPTS/append.sh" prompt <<<"$event"
}

copilot_stop() {
  local event
  event=$(jq -nc --arg cwd "$SG_PROJ" --argjson active "${1:-false}" '
    {hookEventName:"Stop",sessionId:"copilot-1",cwd:$cwd,stopHookActive:$active}
  ')
  run "$SG_SCRIPTS/hook.sh" stop <<<"$event"
}

@test "Copilot records prompts and attempted tools in its own session state" {
  copilot_prompt
  assert_silent
  local log="$COPILOT_PLUGIN_DATA/sessions/copilot-1.events.jsonl"
  [ -f "$log" ]
  [ ! -e "$SG_CLAUDE_DATA/sessions/copilot-1.events.jsonl" ]
  jq -e 'select(.kind == "prompt" and .text == "/example-workflow:prepare draft")' "$log"

  copilot_stop
  [ "$status" -eq 0 ]
  jq -e '.decision == "block" and (.reason | contains("fixture-tool inspect"))' <<<"$output"

  copilot_stop true
  assert_silent

  append_json '{"hookEventName":"PostToolUseFailure","sessionId":"copilot-1","toolName":"bash","toolArgs":"{\"command\":\"fixture-tool inspect draft\"}"}'
  assert_silent
  jq -e 'select(.kind == "bash" and .command == "fixture-tool inspect draft")' "$log"

  copilot_stop
  assert_silent
  [ ! -e "$SG_CLAUDE_DATA/sessions/copilot-1.state.json" ]
}

@test "Copilot refuses relative or unscoped data instead of falling back to Claude" {
  local valid="$COPILOT_PLUGIN_DATA"
  local bad="$SG_TMP/bad-data"
  mkdir -p "$bad"
  COPILOT_PLUGIN_DATA="$bad" copilot_prompt
  assert_silent
  [ ! -e "$bad/sessions" ]

  COPILOT_PLUGIN_DATA="plugin-data/ai-dev-tools/skill-guard" copilot_prompt
  assert_silent
  [ ! -e "$valid/sessions" ]

  COPILOT_PLUGIN_DATA="" copilot_prompt
  assert_silent
  [ ! -e "$SG_CLAUDE_DATA/sessions/copilot-1.events.jsonl" ]
}

@test "Copilot advisory guard stays silent at Stop and remains visible in status" {
  user_config '{"guards":{"example":{"start":["/example-workflow:prepare"],"require_after_change":[{"bash":"fixture-tool inspect"}],"block_until_required":[]}}}'
  copilot_prompt
  assert_silent
  copilot_stop
  assert_silent

  run node "$SG_SCRIPTS/hook.cjs" status --session copilot-1 --cwd "$SG_PROJ"
  [ "$status" -eq 0 ]
  [[ "$output" == *"fixture-tool inspect"* ]]

  local event='{"sessionId":"copilot-1","prompt":"Continue the draft"}'
  run "$SG_SCRIPTS/append.sh" prompt <<<"$event"
  [ "$status" -eq 0 ]
  jq -e 'keys == ["additionalContext"] and (.additionalContext | contains("fixture-tool inspect"))' <<<"$output"

  run "$SG_SCRIPTS/append.sh" prompt <<<"$event"
  assert_silent
}

@test "Copilot resolves a project skill and records lowercase skill tool calls" {
  mkdir -p "$SG_PROJ/.github/skills/verify-draft"
  printf '%s\n' '---' 'name: verify-draft' '---' >"$SG_PROJ/.github/skills/verify-draft/SKILL.md"
  user_config '{"guards":{"example":{"start":["/example-workflow:prepare"],"enforce":true,"require_after_change":[{"skill":"verify-draft"}],"block_until_required":[]}}}'

  copilot_prompt
  assert_silent
  copilot_stop
  [ "$status" -eq 0 ]
  jq -e '.decision == "block" and (.reason | contains("verify-draft"))' <<<"$output"

  local event='{"sessionId":"copilot-1","toolName":"skill","toolArgs":{"skill":"verify-draft"}}'
  run "$SG_SCRIPTS/append.sh" tool <<<"$event"
  assert_silent
  copilot_stop
  assert_silent
}

@test "nested Claude with its own data keeps Claude behavior in a Copilot shell" {
  export CLAUDE_PLUGIN_DATA="$SG_CLAUDE_DATA"
  append_json '{"hook_event_name":"UserPromptSubmit","session_id":"nested-claude","prompt":"/example-workflow:prepare draft"}'
  assert_silent
  [ -f "$(log_file nested-claude)" ]
  [ ! -e "$COPILOT_PLUGIN_DATA/sessions/nested-claude.events.jsonl" ]
}
