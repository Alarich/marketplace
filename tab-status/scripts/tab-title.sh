#!/bin/bash
# Set the tab title to Claude's current state before each tool runs.
# Wired to PreToolUse (all tools). Composes identity (project + branch/subrepo
# + tally) with a short state label: the tool's name (an MCP tool shows
# `server: method`, a skill its name). Tool input text (commands, prompts,
# descriptions, file paths) never reaches the title. Updates the per-session
# tally when the tool's source path lands inside a sub-repo.
# shellcheck disable=SC2034  # read by lib/identity.sh
# EOF ends the JSON payload. A literal NUL is invalid JSON.
if IFS= read -r -d '' TAB_STATUS_HOOK_INPUT; then
  exit 0
fi
# Assigning to an inherited variable retains its export attribute.
export -n TAB_STATUS_HOOK_INPUT
script_dir="${BASH_SOURCE[0]%/*}"
[[ "$script_dir" != "${BASH_SOURCE[0]}" ]] || script_dir=.
# shellcheck source=lib/identity.sh
source "$script_dir/lib/identity.sh" 2>/dev/null || exit 0
# One parse of the whole payload (session_id + tool fields); jq only when
# the bash fast path cannot read it exactly.
_tabstatus_parse_hook || exit 0
export TAB_STATUS_SESSION_ID

# Kill the permission flasher if it's running — Claude has moved on
flasher_kill tool

TOOL="$TS_TOOL"
[[ -z "$TOOL" ]] && exit 0

# --- Sub-repo detection ---
# Source-path priority: tool_input.file_path → .notebook_path → .path → .pattern
# (not for Grep) → top-level cwd (extracted by _tabstatus_hook_vars as TS_SOURCE). Used only to locate the
# sub-repo; it is never shown.
SOURCE_PATH="$TS_SOURCE"

if [[ -n "$SOURCE_PATH" ]]; then
  if [[ "$SOURCE_PATH" != /* && "$TS_CWD" == /* ]]; then
    SOURCE_PATH="$TS_CWD/$SOURCE_PATH"
  fi
  # Resolve the closest repository and its current HEAD on each call.
  identity_subrepo_path "$SOURCE_PATH" SUB_PATH SUB_BRANCH
  if [[ -n "$SUB_PATH" ]]; then
    tally_update "$SUB_PATH" "$SUB_BRANCH"
  fi
fi

# --- Icon ---
case "$TOOL" in
  Read|Glob|Grep|LS|WebFetch|WebSearch)          ICON="🔍" ;;
  Edit|MultiEdit|Write|NotebookEdit)             ICON="✏️" ;;
  Bash)                                          ICON="⚡" ;;
  Agent|Task|Skill|TaskOutput|SendMessage)       ICON="🤖" ;;
  AskUserQuestion|ExitPlanMode)                  ICON="❓" ;;
  mcp__*)                                        ICON="🔌" ;;
  *)                                             ICON="⚡" ;;
esac

# --- Label ---
# Tool and skill names come from the payload, so _tabstatus_label keeps only
# a safe ASCII subset and caps the length.
case "$TOOL" in
  AskUserQuestion|ExitPlanMode)
    RAW="Waiting for input"
    ;;
  mcp__*__*)
    RAW="${TOOL#mcp__}"
    RAW="${RAW%%__*}: ${RAW#*__}"
    ;;
  Skill)
    RAW="Skill${TS_SKILL:+: $TS_SKILL}"
    ;;
  *)
    RAW="$TOOL"
    ;;
esac
_tabstatus_label ACTIVITY "$RAW"

TITLE="$(identity_compose "$ICON" "$ACTIVITY")"
_tabstatus_osc_write "$TITLE"
