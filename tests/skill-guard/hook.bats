#!/usr/bin/env bats
# Event logs + Stop inputs -> exact hook output for scripts/hook.sh stop,
# session-start pruning, and hook.cjs status.

load test_helper

setup() {
  command -v node >/dev/null 2>&1 || skip "node not found"
  sg_setup
  sg_project
}

teardown() {
  sg_teardown
}

TAIL='\nThis is a mandatory rule based on skill usage expectations. Call the missing steps before ending.'
PREPARE_FOO='Guard \"prepare\" (foo): required after this skill is used, not called yet:'
CHECK_FOO="{\"hookSpecificOutput\":{\"hookEventName\":\"Stop\",\"additionalContext\":\"$PREPARE_FOO\\n- skill check-output$TAIL\"}}"
VALIDATE_FOO="{\"hookSpecificOutput\":{\"hookEventName\":\"Stop\",\"additionalContext\":\"$PREPARE_FOO\\n- bash \`devtools/validate\`$TAIL\"}}"
BOTH_FOO="{\"hookSpecificOutput\":{\"hookEventName\":\"Stop\",\"additionalContext\":\"$PREPARE_FOO\\n- bash \`devtools/validate\`\\n- skill check-output$TAIL\"}}"

# project_config <json>
# Writes the project-tier rules file (user_config is in test_helper).
project_config() {
  printf '%s\n' "$1" >"$SG_PROJ/.claude/skill-guards.json"
}

# prepare_rule [<extra jq assignments>]
# Prints the fixture prepare rule as JSON, with optional jq edits applied.
prepare_rule() {
  jq -c ".guards.prepare ${1:+| $1}" "$SG_FIXTURE_RULES"
}

# prepare_calls
# Logs the `fixture-tool inspect` and `fixture-tool stage` calls the
# fixture prepare guard requires, for change foo.
prepare_calls() {
  ev '{"kind":"bash","command":"fixture-tool inspect --item foo --json","agent":null}'
  ev '{"kind":"bash","command":"fixture-tool stage --item foo --json","agent":null}'
}

@test "prepare without output check: additionalContext envelope names prepare, foo, check-output" {
  seed_log prepare-no-check
  stop
  assert_output "$CHECK_FOO"
}

@test "prepare complete: no output" {
  seed_log prepare-complete
  stop
  assert_silent
}

@test "goal loop: reminder on three Stops, quiet on the fourth and after other calls; the start again brings three more" {
  seed_log prepare-no-check
  for _ in 1 2 3; do
    stop
    assert_output "$CHECK_FOO"
  done
  stop
  assert_silent
  ev '{"kind":"bash","command":"ls","agent":null}'
  stop
  assert_silent
  ev '{"kind":"prompt","text":"/example-workflow:prepare foo"}'
  prepare_calls
  for _ in 1 2 3; do
    stop
    assert_output "$BOTH_FOO"
  done
  stop
  assert_silent
}

@test "a failed devtools/validate (PostToolUseFailure) satisfies the requirement" {
  append_input prompt-slash
  prepare_calls
  ev '{"kind":"skill","name":"example-workflow:check-output","args":"","agent":null}'
  stop
  assert_output "$VALIDATE_FOO"
  append_input bash-failure
  stop
  assert_silent
}

@test "CLAUDE_PROJECT_DIR is the project root when the Stop cwd is a subdirectory" {
  mkdir -p "$SG_PROJ/sub"
  seed_log prepare-no-check
  CLAUDE_PROJECT_DIR="$SG_PROJ" stop sess-1 false "$SG_PROJ/sub"
  assert_output "$CHECK_FOO"
}

@test "publish guard: fixture-tool inspect and mv after /example-workflow:publish foo close the phase without a transition" {
  ev '{"kind":"prompt","text":"/example-workflow:publish foo"}'
  ev '{"kind":"bash","command":"fixture-tool inspect --item foo --json","agent":null}'
  ev '{"kind":"bash","command":"mv draft/foo published/foo","agent":null}'
  stop
  assert_silent
  [ "$(jq -c '[.engine.phases[].guard]' "$(state_file)")" = '[]' ]
}

@test "a guard with no available requirement opens no phase" {
  project_config '{"guards":{"ghost":{"start":["/ghost"],"require_after_change":[{"skill":"not-installed"}],"block_until_required":[]}}}'
  ev '{"kind":"prompt","text":"/ghost"}'
  stop
  assert_silent
  [ "$(jq -c '[.engine.phases[].guard]' "$(state_file)")" = '[]' ]
}

@test "project-tier enforce is ignored; user-tier enforce blocks" {
  project_config "{\"guards\":{\"prepare\":$(prepare_rule '.enforce = true')}}"
  seed_log prepare-no-check
  stop
  assert_output "$CHECK_FOO"
  rm "$SG_PROJ/.claude/skill-guards.json"
  user_config "{\"guards\":{\"prepare\":$(prepare_rule '.enforce = true')}}"
  ev '{"kind":"prompt","text":"/example-workflow:prepare foo"}'
  prepare_calls
  ev '{"kind":"bash","command":"devtools/validate","agent":null}'
  stop
  assert_output "{\"decision\":\"block\",\"reason\":\"$PREPARE_FOO\\n- skill check-output$TAIL\"}"
}

@test "phase dropped when its requirement list changes; next start uses the new rule" {
  seed_log prepare-no-check
  stop
  assert_output "$CHECK_FOO"
  project_config "{\"guards\":{\"prepare\":$(prepare_rule '.require_after_change = [{"bash":"devtools/validate"}]')}}"
  stop
  assert_silent
  [ "$(jq -c .drops "$(state_file)")" = '[{"guard":"prepare","change":"foo","reason":"rule-changed"}]' ]
  ev '{"kind":"prompt","text":"/example-workflow:prepare foo"}'
  stop
  assert_output "$VALIDATE_FOO"
}

@test "corrupt state file: normal output after reset" {
  seed_log prepare-no-check
  stop
  assert_output "$CHECK_FOO"
  printf '{not json' >"$(state_file)"
  stop
  assert_output "$CHECK_FOO"
}

@test "temporarily unavailable tools preserve the phase and its remaining requirements" {
  ev '{"kind":"prompt","text":"/example-workflow:prepare foo"}'
  prepare_calls
  stop
  assert_output "$BOTH_FOO"
  jq 'del(.engine.phases[0].configuredFingerprint)' "$(state_file)" >"$SG_TMP/legacy-state"
  mv "$SG_TMP/legacy-state" "$(state_file)"
  mv "$SG_PROJ/devtools/validate" "$SG_TMP/validate"
  stop
  assert_output "$CHECK_FOO"
  [ "$(jq -c .drops "$(state_file)")" = '[]' ]
  mv "$SG_TMP/validate" "$SG_PROJ/devtools/validate"
  stop
  assert_output "$BOTH_FOO"
}

@test "Stop rejects array, number and newline session IDs without touching state" {
  local id
  for id in '["sess-1"]' '1' '"sess-1\n"'; do
    run node "$SG_SCRIPTS/hook.cjs" stop <<<"{\"session_id\":$id}"
    assert_silent
    [ ! -e "$CLAUDE_PLUGIN_DATA/sessions" ]
  done
}

@test "Stop promptly skips FIFO logs and state" {
  local input dir
  input="$(jq -nc --arg c "$SG_PROJ" '{session_id: "sess-1", cwd: $c}')"
  dir="$CLAUDE_PLUGIN_DATA/sessions"
  mkdir -p "$dir"
  mkfifo "$(log_file)"
  run sg_bounded "$SG_SCRIPTS/hook.sh" stop <<<"$input"
  assert_silent
  [ -p "$(log_file)" ]
  [ ! -e "$(state_file)" ]
  rm "$(log_file)"
  seed_log prepare-no-check
  mkfifo "$(state_file)"
  run sg_bounded "$SG_SCRIPTS/hook.sh" stop <<<"$input"
  assert_silent
  [ -p "$(state_file)" ]
  cmp -s "$(log_file)" "$SG_LOGS/prepare-no-check.events.jsonl"
}

@test "Stop leaves symlinked state and log targets alone" {
  local input
  input="$(jq -nc --arg c "$SG_PROJ" '{session_id: "sess-1", cwd: $c}')"
  seed_log prepare-no-check
  printf 'unrelated' >"$SG_TMP/target"
  ln -s "$SG_TMP/target" "$(state_file)"
  run sg_bounded "$SG_SCRIPTS/hook.sh" stop <<<"$input"
  assert_silent
  cmp -s "$(log_file)" "$SG_LOGS/prepare-no-check.events.jsonl"
  [ -L "$(state_file)" ]
  rm "$(state_file)" "$(log_file)"
  ln -s "$SG_TMP/target" "$(log_file)"
  run sg_bounded "$SG_SCRIPTS/hook.sh" stop <<<"$input"
  assert_silent
  [ "$(cat "$SG_TMP/target")" = unrelated ]
}

@test "missing paths helper leaves both shell hooks silent without touching state" {
  local wrapper
  for wrapper in append.sh hook.sh; do
    cp "$SG_SCRIPTS/$wrapper" "$SG_TMP/$wrapper"
    run env SKILL_GUARD_DEBUG=1 "$SG_TMP/$wrapper" session-start <"$SG_INPUTS/bash.json"
    assert_silent
    [ ! -e "$CLAUDE_PLUGIN_DATA" ]
  done
}

@test "overlapping Stops consume one shared reminder budget" {
  seed_log prepare-no-check
  local input i
  input="$(jq -nc --arg c "$SG_PROJ" '{session_id: "sess-1", cwd: $c}')"
  for i in 1 2 3 4 5; do
    "$SG_SCRIPTS/hook.sh" stop <<<"$input" >"$SG_TMP/stop-$i" &
  done
  wait
  [ "$(grep -l 'additionalContext' "$SG_TMP"/stop-* | wc -l)" -eq 3 ]
  [ "$(jq -r '.engine.turn' "$(state_file)")" -eq 5 ]
}

@test "Stop recovers from a torn tail and replays after truncation" {
  seed_log prepare-no-check
  printf '{"kind":' >>"$(log_file)"
  stop
  assert_output "$CHECK_FOO"
  [ "$(jq -r '.engine.turn' "$(state_file)")" -eq 1 ]
  printf '%s\n' '{"kind":"prompt","text":"/example-workflow:prepare next"}' >"$(log_file)"
  stop
  [ "$status" -eq 0 ]
  [[ "$output" == *'(next)'* ]]
}

@test "Stop replays a replacement log that has regrown on the same inode" {
  seed_log prepare-no-check
  stop
  assert_output "$CHECK_FOO"
  local position
  position="$(jq -r '.position' "$(state_file)")"
  {
    printf '%s\n' '{"kind":"prompt","text":"/example-workflow:prepare next"}'
    printf '%0*d\n' "$position" 0
  } >"$(log_file)"
  stop
  [ "$status" -eq 0 ]
  [[ "$output" == *'(next)'* && "$output" != *'(foo)'* ]]
}

@test "adding a requirement invalidates a legacy phase fingerprint" {
  seed_log prepare-no-check
  stop
  assert_output "$CHECK_FOO"
  jq 'del(.engine.phases[].configuredFingerprint)' "$(state_file)" > "$SG_TMP/legacy-state"
  mv "$SG_TMP/legacy-state" "$(state_file)"
  jq '.guards.prepare.require_after_change += [{"bash":"devtools/validate newer"}]' "$SG_RULES" > "$SG_TMP/new-rules"
  mv "$SG_TMP/new-rules" "$SG_RULES"
  stop
  assert_silent
  [ "$(jq -r '.drops[0].reason' "$(state_file)")" = rule-changed ]
}

@test "blocking reminders retain the budget ahead of earlier advisory guards" {
  jq -nc '{guards: ([range(1; 8)] | map({key: ("g\(.)" + ("-" * 35)),
    value: {start:["/big"], enforce:(. == 7), require_after_change:[range(5) |
      {bash: ("devtools/validate " + ("x" * 100))}], block_until_required:[]}}) | from_entries)}' >"$SG_RULES"
  ev '{"kind":"prompt","text":"/big"}'
  stop
  [ "$status" -eq 0 ]
  [ "$(printf '%s' "$output" | jq -r '.decision')" = block ]
  [[ "$output" == *g7---* ]]
}

@test "reminder keeps whole blocks within 2000 characters; only shown phases count as reminded" {
  local long
  long="$(printf 'x%.0s' $(seq 1 200))"
  jq -nc --arg r "devtools/validate $long" '{guards: ([range(1; 7)] | map({key: ("g\(.)" + ("-" * 38)),
    value: {start: ["/big"], require_after_change: [range(5) | {bash: $r}],
      block_until_required: []}}) | from_entries)}' \
    >"$SG_PROJ/.claude/skill-guards.json"
  ev '{"kind":"prompt","text":"/big"}'
  stop
  [ "$status" -eq 0 ]
  local text
  text="$(printf '%s' "$output" | jq -r '.hookSpecificOutput.additionalContext')"
  [ "${#text}" -le 2000 ]
  [ "$(printf '%s\n' "$text" | grep -c '^Guard ')" -eq 3 ]
  [ "$(jq -c '[.engine.phases[] | .requirements[0].reminded]' "$(state_file)")" = '[1,1,1,0,0,0]' ]
}

@test "steps omitted from one oversized reminder keep their attempts" {
  jq -nc '{guards: {big: {start:["/big"], require_after_change:[range(1; 35) |
    {bash: ("devtools/validate step-\(.) " + ("x" * 70))}], block_until_required: []}}}' >"$SG_PROJ/.claude/skill-guards.json"
  ev '{"kind":"prompt","text":"/big"}'
  for _ in 1 2 3; do
    stop
    [ "$status" -eq 0 ]
    [[ "$output" == *'step-1 '* && "$output" != *'step-34 '* ]]
  done
  [ "$(jq -r '.engine.phases[0].requirements[-1].reminded' "$(state_file)")" -eq 0 ]
  stop
  [ "$status" -eq 0 ]
  [[ "$output" == *'step-34 '* && "$output" != *'step-1 '* ]]
}

@test "session-start prunes 8-day-old logs, state and temp files, keeps 1-day-old ones" {
  local dir="$CLAUDE_PLUGIN_DATA/sessions"
  mkdir -p "$dir"
  age_days 8 "$dir/old.events.jsonl" "$dir/old.state.json" "$dir/old.state.json.1.tmp"
  age_days 1 "$dir/new.events.jsonl" "$dir/new.state.json" "$dir/new.state.json.2.tmp"
  run bash -c '"$1" session-start </dev/null' bash "$SG_SCRIPTS/hook.sh"
  assert_silent
  [ "$(file_names "$dir")" = "new.events.jsonl new.state.json new.state.json.2.tmp " ]
}

@test "session-start without node or jq names both" {
  local lock=flock
  command -v flock >/dev/null || lock=perl
  run env PATH="$(sg_path bash dirname find "$lock")" "$SG_SCRIPTS/hook.sh" session-start </dev/null
  assert_output 'skill-guard: node and jq not found, guards inactive'
}

@test "session-start keeps both files when only the log is recent" {
  local dir="$CLAUDE_PLUGIN_DATA/sessions"
  mkdir -p "$dir"
  age_days 8 "$dir/current.state.json" "$dir/inactive.events.jsonl"
  age_days 1 "$dir/current.events.jsonl"
  age_days 9 "$dir/inactive.state.json"
  run "$SG_SCRIPTS/hook.sh" session-start </dev/null
  assert_silent
  [ "$(file_names "$dir")" = "current.events.jsonl current.state.json " ]
}

@test "stop without node prints nothing and writes no state" {
  seed_log prepare-no-check
  local input
  input="$(jq -nc --arg c "$SG_PROJ" '{session_id: "sess-1", cwd: $c, hook_event_name: "Stop", stop_hook_active: false}')"
  run env PATH="$(sg_path bash dirname find jq)" "$SG_SCRIPTS/hook.sh" stop <<< "$input"
  assert_silent
  [ ! -e "$(state_file)" ]
}

@test "status: tiers, shadowed, skipped, ignored enforce, inactive guard, not available here, drops and phases" {
  seed_log prepare-no-check
  stop
  assert_output "$CHECK_FOO"
  project_config "{\"guards\":{
    \"prepare\":$(prepare_rule '.require_after_change = [{"bash":"devtools/validate"}]'),
    \"no-start\":{\"require_after_change\":[],\"block_until_required\":[]},
    \"strict\":{\"start\":[\"/s\"],\"require_after_change\":[{\"bash\":\"devtools/validate\"}],\"block_until_required\":[],\"enforce\":true},
    \"ghost\":{\"start\":[\"/gh\"],\"require_after_change\":[{\"bash\":\"devtools/nope\"}],\"block_until_required\":[]}}}"
  ev '{"kind":"prompt","text":"/example-workflow:prepare foo"}'
  stop
  assert_output "$VALIDATE_FOO"
  sg_status
  assert_output "skill-guard status, as of the last turn end

Tiers:
- user: $SG_RULES (loaded)
- project: $SG_PROJ/.claude/skill-guards.json (loaded)

Guards:
- prepare (project: $SG_PROJ/.claude/skill-guards.json), shadows user
- publish (user: $SG_RULES)
- strict (project: $SG_PROJ/.claude/skill-guards.json)
- ghost (project: $SG_PROJ/.claude/skill-guards.json), inactive: no requirement available here
- skipped no-start (project): start must be a non-empty array of /-prefixed commands
- ignored enforce on strict (project tier cannot enable blocking)

Not available here:
- ghost: bash devtools/nope

Dropped phases:
- prepare (foo): rule-changed

Phases:
- prepare (foo)
  started: turn 1
  bash:devtools/validate: missing"
}

@test "status: the skill's command finds the session without hook variables in its environment" {
  user_config "{\"guards\":{\"prepare\":$(prepare_rule)}}"
  ev '{"kind":"prompt","text":"/example-workflow:prepare foo"}'
  stop
  local command
  command="$(grep '^node "[$]{CLAUDE' "$SG_SCRIPTS/../skills/guard-status/SKILL.md")"
  # Claude Code fills in these values when it loads the skill.
  command="${command//'${CLAUDE_PLUGIN_ROOT}'/$SG_SCRIPTS/..}"
  command="${command//'${CLAUDE_PLUGIN_DATA}'/$CLAUDE_PLUGIN_DATA}"
  command="${command//'${CLAUDE_PROJECT_DIR}'/$SG_PROJ}"
  command="${command//'${CLAUDE_SESSION_ID}'/sess-1}"
  run env -u CLAUDE_PLUGIN_DATA -u CLAUDE_PLUGIN_ROOT bash -c "$command"
  [ "$status" -eq 0 ]
  [[ "$output" == *"bash:devtools/validate: missing"* ]]
}

@test "status: an unparsable user file is reported and the project tier still loads" {
  local err
  err="$(node -e 'try { JSON.parse("{ not json\n") } catch (e) { process.stdout.write(e.message) }')"
  user_config '{ not json'
  project_config '{"guards":{}}'
  sg_status
  assert_output "skill-guard status, as of the last turn end

Tiers:
- user: $SG_RULES (parse error: $err)
- project: $SG_PROJ/.claude/skill-guards.json (loaded)

Guards:
- none loaded

Phases:
No tracked phases yet."
}

@test "no user rules file: Stop is silent and writes nothing, status says off" {
  rm "$SG_RULES"
  project_config "{\"guards\":{\"prepare\":$(prepare_rule)}}"
  ev '{"kind":"prompt","text":"/example-workflow:prepare foo"}'
  stop
  assert_silent
  [ ! -e "$(state_file)" ]
  [ "$(cat "$(log_file)")" = '{"kind":"prompt","text":"/example-workflow:prepare foo"}' ]
  run node "$SG_SCRIPTS/hook.cjs" stop <<<'{"session_id":"sess-1"}'
  assert_silent
  [ ! -e "$(state_file)" ]
  sg_status
  assert_output "skill-guard status, as of the last turn end

Tiers:
- user: $SG_RULES (absent)
- project: $SG_PROJ/.claude/skill-guards.json (ignored: no user rules file)

skill-guard is off: no rules file at $SG_RULES. The skill-guard skill explains how to create one.

Guards:
- none loaded

Phases:
No tracked phases yet."
}

@test "no user rules file: session-start still prunes old logs" {
  rm "$SG_RULES"
  local dir="$CLAUDE_PLUGIN_DATA/sessions"
  mkdir -p "$dir"
  age_days 8 "$dir/old.events.jsonl"
  age_days 1 "$dir/new.events.jsonl"
  run bash -c '"$1" session-start </dev/null' bash "$SG_SCRIPTS/hook.sh"
  assert_silent
  [ "$(file_names "$dir")" = "new.events.jsonl " ]
}
