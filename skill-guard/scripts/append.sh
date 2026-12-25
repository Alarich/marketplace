#!/bin/bash
umask 077
[ -n "${SKILL_GUARD_DEBUG:-}" ] || exec 2>/dev/null

# shellcheck source=paths.sh
. "${BASH_SOURCE[0]%/*}/paths.sh" 2>/dev/null || exit 0
# No user rules file: skill-guard is off, so read nothing and record nothing.
[ -n "$SG_RULES" ] && [ -f "$SG_RULES" ] || exit 0
copilot="${SG_COPILOT:-}"
root="${CLAUDE_PROJECT_DIR:-$PWD}"
[ "$copilot" != 1 ] || root="${COPILOT_PROJECT_DIR:-$root}"
# Codex names no project folder. One that another client set is not this session's.
[ "${SG_CODEX:-}" != 1 ] || root="$PWD"
project="$root/.claude/skill-guards.json"
[ -f "$project" ] || project=/dev/null

# A Bash command is recorded only when it contains the first word of a
# configured bash requirement or transition (case-insensitive). That is a
# superset of what the engine matches, so nothing it could count is lost.
out=$(exec jq -rs --arg copilot "$copilot" --arg codex "${SG_CODEX:-}" --arg mode "${1:-}" --rawfile user "$SG_RULES" --rawfile project "$project" '
  def req(f): select(f | type == "string");
  def words: [$user, $project]
    | map((try fromjson catch null) | .guards? | objects | .[] | objects
          | (.require_after_change?, .block_until_required?) | arrays | .[]
          | objects | .bash | strings | [scan("\\S+")][0] | strings | ascii_downcase);
  # Codex has no skill tool. It puts the text of a skill that the prompt names as $name
  # or $plugin:name into the session, and reads the file of one that it picks itself.
  def mentions($agent):
    (capture("\\A\\s*\\[?\\$(?<n>[A-Za-z0-9:_-]+)(?:\\]\\([^)\\n]*\\))?\\s+(?<args>\\S+)") // {}) as $first
    | [scan("(?:\\A|[\\s(\\[])\\$([A-Za-z][A-Za-z0-9_-]*(?::[A-Za-z0-9][A-Za-z0-9_-]*)?)")[0] | select(test("[a-z]"))]
    | reduce .[] as $n ([]; if index($n) then . else . + [$n] end)
    | .[] | {kind: "skill", name: ., args: (if . == $first.n then $first.args else "" end), agent: $agent};
  def skills_read($agent):
    [scan("(?:\\A|[;&|(\\n])[ \\t]*(?:cat|head|tail|less|more|bat|nl|sed[ \\t]+-n)[ \\t][^;&|\\n]*")
     | scan("[^\\s\"\u0027]+/SKILL\\.md(?![A-Za-z0-9._/-])")
     | (capture("/plugins/cache/[^/]+/(?<p>[^/]+)/[^/]+/(?:[^/]+/)*(?<n>[^/]+)/SKILL\\.md\\z") | "\(.p):\(.n)")
       // (capture("(?:\\A|/)\\.(?:agents|codex)/skills/(?:[^/]+/)*(?<n>[^/]+)/SKILL\\.md\\z") | .n)
       // empty]
    | unique | .[] | {kind: "skill", name: ., args: "", agent: $agent, read: true};
  select(length == 1) | .[0] | objects
  | if $copilot == "1" then
      .session_id = (.session_id // .sessionId)
      | .agent_id = (.agent_id // .agentId)
      | .hook_event_name = (.hook_event_name // .hookEventName //
          (if $mode == "prompt" then "UserPromptSubmit" elif $mode == "tool" then "PostToolUse" else null end))
      | .tool_name = (.tool_name // .toolName)
      | .tool_input = (.tool_input // .toolArgs)
      | if (.tool_input | type) == "string" then .tool_input = (try (.tool_input | fromjson) catch null) else . end
    else . end
  | req(.session_id) | select(.session_id | test("\\A[A-Za-z0-9_-]+\\z"))
  | .session_id as $sid
  | (.agent_id // null) as $agent
  | if (.hook_event_name == "UserPromptSubmit" or ($copilot == "1" and .hook_event_name == "userPromptSubmitted")) then
      req(.prompt) | .prompt
      | if startswith("/") then
          {kind: "prompt", text: (if $copilot == "1" then sub("^/(?<p>[A-Za-z0-9-]+)/(?<n>[A-Za-z0-9-]+)(?=\\s|$)"; "/\(.p):\(.n)") else . end)}
        elif startswith("Base directory for this skill: ") then
          . as $p
          | capture("\\ABase directory for this skill: (?<d>[^\\n]*)").d
          | sub("/+\\z"; "")
          | {kind: "skill",
             name: ((capture("(?:\\A|/)plugins/cache/[^/]+/(?<p>[^/]+)/[^/]+(?:/[^/]+)*/(?<n>[^/]+)\\z") | "\(.p):\(.n)")
                    // (split("/") | last)),
             args: (($p | capture("\\A[\\s\\S]*\\nARGUMENTS:(?<a>[\\s\\S]*)\\z").a
                     | gsub("\\A\\s+|\\s+\\z"; "")) // ""),
             agent: $agent}
          | req(.name) | select(.name != "")
        elif $copilot == "1" then {kind: "plain_prompt"}
        elif $codex == "1" then mentions($agent)
        else empty end
    elif .hook_event_name == "PostToolUse" or .hook_event_name == "PostToolUseFailure"
      or ($copilot == "1" and (.hook_event_name == "postToolUse" or .hook_event_name == "postToolUseFailure")) then
      .tool_name as $t | .tool_input | objects
      | if $t == "Skill" or ($copilot == "1" and $t == "skill") then
          (if $copilot == "1" then .skill = (.skill // .name // .skillName) else . end)
          | req(.skill) | {kind: "skill", name: .skill, args: (.args // ""), agent: $agent}
        elif $t == "Bash" or ($copilot == "1" and $t == "bash") then req(.command) | words as $words
          | (if $codex == "1" and (.command | contains("/SKILL.md")) then .command | skills_read($agent) else empty end),
            (select(.command | ascii_downcase | . as $c | any($words[]; . as $w | $c | contains($w)))
             | {kind: "bash", command: .command, agent: $agent})
        else empty end
    else empty end
  | "\($sid)\t\(tojson)"
') || exit 0
export -n out
[ -n "$out" ] || exit 0

dir="$SG_DATA/sessions"
sid="${out%%$'\t'*}"
# Codex can report more than one event, each on a line that starts with the session's id.
event="${out#*$'\t'}"
event="${event//$'\n'"$sid"$'\t'/$'\n'}"
if [[ "$event" == '{"kind":"plain_prompt"}' && ! -f "$dir/$sid.state.json" ]]; then
  exit 0
fi
[ -d "$dir" ] || { mkdir -p "$dir" && chmod 700 "$dir"; } || exit 0
exec 9<"$dir" || exit 0
"${BASH_SOURCE[0]%/*}/session-lock.sh" <&9 || exit 0
if [[ "$copilot" == 1 && ( "${1:-}" == prompt || "$event" == '{"kind":"prompt",'*
        || "$event" == '{"kind":"plain_prompt"}' ) && -f "$dir/$sid.state.json" ]]; then
  action=discard
  [[ "$event" != '{"kind":"plain_prompt"}' ]] || action=deliver
  node "${BASH_SOURCE[0]%/*}/hook.cjs" copilot-prompt "$sid" "$action" "$root"
fi
[[ "$event" != '{"kind":"plain_prompt"}' ]] || exit 0
log="$dir/$sid.events.jsonl"
# The directory lock excludes other hook writers while we check the file.
[[ ! -L "$log" && ( ! -e "$log" || -f "$log" ) ]] || exit 0
if [ -s "$log" ] && ! IFS= read -r _ < <(exec tail -c 1 "$log"); then
  # A killed appender may leave a torn line. Isolate it before adding a
  # complete record so replay can skip only that line.
  printf '\n' >>"$log" || exit 0
fi
printf '%s\n' "$event" >>"$log"
exit 0
