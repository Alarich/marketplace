#!/usr/bin/env bats
# Hook inputs -> exact event lines for scripts/append.sh.

load test_helper

setup() {
  command -v jq >/dev/null 2>&1 || skip "jq not found"
  sg_setup
}

teardown() {
  sg_teardown
}

# bash_input <command>
# Prints a PostToolUse Bash hook input for session sess-1.
bash_input() {
  jq -nc --arg c "$1" '{session_id: "sess-1", hook_event_name: "PostToolUse", tool_name: "Bash", tool_input: {command: $c}}'
}

# project_rules <json>
# Writes $SG_TMP/proj/.claude/skill-guards.json and points CLAUDE_PROJECT_DIR at it.
project_rules() {
  mkdir -p "$SG_TMP/proj/.claude"
  printf '%s\n' "$1" >"$SG_TMP/proj/.claude/skill-guards.json"
  export CLAUDE_PROJECT_DIR="$SG_TMP/proj"
}

@test "user-typed slash prompt records a prompt event" {
  append prompt-slash
  assert_log '{"kind":"prompt","text":"/example-workflow:prepare foo"}'
}

@test "expanded plugin skill with ARGUMENTS trailer is qualified, args trimmed" {
  append expanded-plugin-args
  assert_log '{"kind":"skill","name":"example-workflow:prepare","args":"foo","agent":null}'
}

@test "expanded plugin skills are qualified in additional skill directories" {
  append_json "$(jq -c '.prompt |= sub("/skills/"; "/extra/nested/")' "$SG_INPUTS/expanded-plugin-args.json")"
  assert_log '{"kind":"skill","name":"example-workflow:prepare","args":"foo","agent":null}'
}

@test "Skill with qualified name and args" {
  append skill-args
  assert_log '{"kind":"skill","name":"example-workflow:prepare","args":"foo","agent":null}'
}

@test "Bash records a command naming a configured bash word" {
  append bash
  assert_log '{"kind":"bash","command":"cd /repo && devtools/validate","agent":null}'
}

@test "a Bash command naming no configured bash word is not recorded" {
  append_json "$(bash_input 'curl -H token:abc example.test')"
  assert_no_log
}

@test "Agent calls are not recorded" {
  append agent
  assert_no_log
}

@test "bash words match case-insensitively, from the user and the project file" {
  project_rules '{"guards":{"p":{"start":["/p"],"require_after_change":[{"bash":"make check"}],"block_until_required":[]}}}'
  append_json "$(bash_input 'MAKE check')"
  append_json "$(bash_input './DEVTOOLS/validate')"
  assert_log '{"kind":"bash","command":"MAKE check","agent":null}' '{"kind":"bash","command":"./DEVTOOLS/validate","agent":null}'
}

@test "a transition-only Bash word is recorded alongside a skill event" {
  project_rules '{"guards":{"p":{"start":["/p"],"require_after_change":[],"block_until_required":[{"bash":"fixture-transition publish"}]}}}'
  append skill-args
  append_json "$(bash_input 'FIXTURE-TRANSITION publish')"
  assert_log '{"kind":"skill","name":"example-workflow:prepare","args":"foo","agent":null}' \
    '{"kind":"bash","command":"FIXTURE-TRANSITION publish","agent":null}'
}

@test "an unparsable user file still records prompts and project bash words" {
  project_rules '{"guards":{"p":{"start":["/p"],"require_after_change":[{"bash":"make"}],"block_until_required":[]}}}'
  user_config '{ not json'
  append prompt-slash
  append_json "$(bash_input make)"
  append bash
  assert_log '{"kind":"prompt","text":"/example-workflow:prepare foo"}' '{"kind":"bash","command":"make","agent":null}'
}

@test "no user rules file: records nothing, even with a project file" {
  rm "$SG_RULES"
  project_rules '{"guards":{}}'
  append prompt-slash
  assert_no_log
  [ ! -e "$CLAUDE_PLUGIN_DATA" ]
}

@test "PostToolUseFailure Bash records the same line as PostToolUse" {
  append bash-failure
  assert_log '{"kind":"bash","command":"devtools/validate","agent":null}'
}

@test "sessions dir is 0700 and log 0600 under umask 0000" {
  umask 0000
  append bash
  assert_mode 700 "$CLAUDE_PLUGIN_DATA/sessions"
  assert_mode 600 "$(log_file)"
}

@test "without CLAUDE_PLUGIN_DATA the log goes to the data home" {
  unset CLAUDE_PLUGIN_DATA
  export AI_DEV_TOOLS_DATA_HOME="$SG_TMP/share"
  append bash
  [ "$status" -eq 0 ]
  [ -s "$SG_TMP/share/skill-guard/sessions/sess-1.events.jsonl" ]
}

@test "no jq on PATH: exits 0 silently and records nothing" {
  run bash -c 'PATH="$1" "$2" <"$3"' bash "$(sg_path bash mkdir chmod)" "$SG_SCRIPTS/append.sh" "$SG_INPUTS/bash.json"
  assert_no_log
}

@test "malformed payload exits 0 and records nothing" {
  append malformed
  assert_no_log
}

@test "extra JSON or malformed trailing input rejects the entire payload" {
  local valid
  valid="$(cat "$SG_INPUTS/bash.json")"
  append_json "$valid {}"
  assert_no_log
  append_json "$valid invalid"
  assert_no_log
}

@test "an event following a torn line is recorded independently" {
  mkdir -p "$CLAUDE_PLUGIN_DATA/sessions"
  printf '{"kind":' >"$(log_file)"
  append bash
  assert_log '{"kind":' '{"kind":"bash","command":"cd /repo && devtools/validate","agent":null}'
}

@test "appender promptly skips FIFO logs and leaves symlink targets alone" {
  mkdir -p "$CLAUDE_PLUGIN_DATA/sessions"
  mkfifo "$(log_file)"
  run sg_bounded "$SG_SCRIPTS/append.sh" <"$SG_INPUTS/bash.json"
  assert_silent
  [ -p "$(log_file)" ]
  rm "$(log_file)"
  printf 'unrelated' >"$SG_TMP/target"
  ln -s "$SG_TMP/target" "$(log_file)"
  run sg_bounded "$SG_SCRIPTS/append.sh" <"$SG_INPUTS/bash.json"
  assert_silent
  [ "$(cat "$SG_TMP/target")" = unrelated ]
}

@test "a large payload works when the output variable was inherited as exported" {
  jq -n '{session_id:"sess-1", hook_event_name:"UserPromptSubmit", prompt:("/" + ("x" * 140000))}' \
    >"$SG_TMP/large.json"
  run env out=exported "$SG_SCRIPTS/append.sh" <"$SG_TMP/large.json"
  [ "$status" -eq 0 ]
  [ "$(jq -r '.text | length' "$(log_file)")" -eq 140001 ]
}

@test "50 parallel appenders each write one whole line" {
  local fixtures=(prompt-slash skill-args bash-failure bash expanded-plugin-args)
  local i
  for i in $(seq 1 50); do
    "$SG_SCRIPTS/append.sh" <"$SG_INPUTS/${fixtures[i % ${#fixtures[@]}]}.json" &
  done
  wait
  [ "$(wc -l <"$(log_file)")" -eq 50 ]
  [ "$(jq -Rn '[inputs | fromjson] | length' "$(log_file)")" -eq 50 ]
}

@test "Perl lock survives helper exit, times out quietly, and releases when the owner dies" {
  command -v perl >/dev/null 2>&1 || skip "Perl not found"
  local lock_path
  lock_path="$(sg_path perl)"
  mkdir "$SG_TMP/sessions"
  mkfifo "$SG_TMP/hold"

  run bash -c '
    set -eu
    lock=$1 isolated_path=$2 work=$3
    (
      exec 9<"$work/sessions"
      PATH="$isolated_path" "$lock" <&9 || exit 1
      : > "$work/ready"
      read -r _ < "$work/hold"
    ) &
    owner=$!
    trap '\''kill -KILL "$owner" 2>/dev/null || true; wait "$owner" 2>/dev/null || true'\'' EXIT

    for ((attempt=0; attempt<100; attempt++)); do
      if [[ -f "$work/ready" ]]; then break; fi
      kill -0 "$owner"
      sleep 0.05
    done
    [[ -f "$work/ready" ]]

    acquire() (
      exec 9<"$work/sessions"
      PATH="$isolated_path" "$lock" <&9
    )
    rc=0
    acquire || rc=$?
    [[ "$rc" == 1 ]]
    kill -KILL "$owner"
    wait "$owner" 2>/dev/null || true
    trap - EXIT
    acquire
  ' bash "$SG_SCRIPTS/session-lock.sh" "$lock_path" "$SG_TMP"
  assert_silent
}
