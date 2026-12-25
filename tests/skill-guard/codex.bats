#!/usr/bin/env bats
# Codex has no skill tool and no project variable, and continues only on decision "block".
# tests/harness/run.py checks the same with the real client.

load test_helper

setup() {
  command -v node >/dev/null 2>&1 || skip "node not found"
  sg_setup
  sg_project
  export CLAUDE_PLUGIN_ROOT=/plugin PLUGIN_ROOT=/plugin
  export PLUGIN_DATA="$CLAUDE_PLUGIN_DATA"
  # Left over from a Claude Code hook that started Codex.
  export CLAUDE_PROJECT_DIR=/elsewhere
  cd "$SG_PROJ" || return 1
  user_config '{"guards":{"example":{"start":["/example-workflow:prepare"],"require_after_change":[{"bash":"fixture-tool inspect"}],"block_until_required":[]}}}'
}

teardown() {
  sg_teardown
}

codex_prompt() {
  append_json "$(jq -nc --arg p "$1" '{session_id: "sess-1", hook_event_name: "UserPromptSubmit", prompt: $p}')"
}

codex_shell() {
  append_json "$(jq -nc --arg c "$1" '{session_id: "sess-1", hook_event_name: "PostToolUse", tool_name: "Bash", tool_input: {command: $c}}')"
}

@test "Codex records the skills that a prompt names, and only the first argument" {
  # shellcheck disable=SC2016
  codex_prompt '$example-workflow:prepare draft for $review, not $HOME or $5'
  assert_log '{"kind":"skill","name":"example-workflow:prepare","args":"draft","agent":null}' \
    '{"kind":"skill","name":"review","args":"","agent":null}'
}

@test "Codex records a skill that is named with a link" {
  # shellcheck disable=SC2016
  codex_prompt '[$example-workflow:prepare](/skills/prepare/SKILL.md) draft'
  assert_log '{"kind":"skill","name":"example-workflow:prepare","args":"draft","agent":null}'
}

@test "Codex records nothing for a prompt without a skill" {
  codex_prompt 'a private question'
  assert_no_log
}

@test "Codex records installed skills whose file it reads, next to the command" {
  codex_shell 'sed -n 1,200p /h/.codex/plugins/cache/m/example-workflow/0.1.0/skills/prepare/SKILL.md; cat ~/.agents/skills/mine/SKILL.md && fixture-tool inspect'
  assert_log '{"kind":"skill","name":"example-workflow:prepare","args":"","agent":null,"read":true}' \
    '{"kind":"skill","name":"mine","args":"","agent":null,"read":true}' \
    '{"kind":"bash","command":"sed -n 1,200p /h/.codex/plugins/cache/m/example-workflow/0.1.0/skills/prepare/SKILL.md; cat ~/.agents/skills/mine/SKILL.md && fixture-tool inspect","agent":null}'
}

@test "Codex ignores searches, edits and a skill's source" {
  codex_shell 'rg draft /h/.agents/skills/mine/SKILL.md'
  codex_shell 'sed -i s/a/b/ /h/.agents/skills/mine/SKILL.md'
  codex_shell 'cat skills/mine/SKILL.md'
  assert_no_log
}

@test "Codex continues the turn for a reminder too, until the step ran" {
  # shellcheck disable=SC2016
  codex_prompt '$example-workflow:prepare draft'
  stop
  jq -e 'keys == ["decision", "reason"] and .decision == "block" and (.reason | contains("fixture-tool inspect"))' <<<"$output"
  codex_shell 'fixture-tool inspect'
  stop
  assert_silent
}

@test "the status skill's command for Codex finds the session" {
  # shellcheck disable=SC2016
  codex_prompt '$example-workflow:prepare draft'
  stop
  export CODEX_HOME="$SG_TMP/codex" CODEX_THREAD_ID=sess-1
  mkdir -p "$CODEX_HOME/plugins/data"
  cp -R "$CLAUDE_PLUGIN_DATA" "$CODEX_HOME/plugins/data/skill-guard-ai-dev-tools"
  local command
  command="$(grep CODEX_THREAD_ID "$SG_SCRIPTS/../skills/guard-status/SKILL.md")"
  command="${command//<plugin-root>/$SG_SCRIPTS/..}"
  command="${command//<project>/$SG_PROJ}"
  run env -u CLAUDE_PLUGIN_DATA -u CLAUDE_PLUGIN_ROOT -u PLUGIN_DATA -u PLUGIN_ROOT bash -c "$command"
  [ "$status" -eq 0 ]
  [[ "$output" == *"bash:fixture-tool inspect: missing"* ]]
}

@test "reading the skill's file again does not start over" {
  local read_skill='cat /h/.codex/plugins/cache/m/example-workflow/0.1.0/skills/prepare/SKILL.md'
  user_config '{"guards":{"example":{"start":["/example-workflow:prepare"],"require_after_change":[{"bash":"fixture-tool inspect"}],"block_until_required":["/publish"]}}}'
  codex_shell "$read_skill"
  codex_shell 'fixture-tool inspect'
  stop
  assert_silent
  codex_shell "$read_skill"
  stop
  assert_silent
}
