#!/bin/bash
# Session bootstrap. Wired to SessionStart (every source).
# - Stops a flasher left on this terminal by an earlier session.
# - Prunes per-session state files older than 7 days (sessions that ended
#   without a /clear leave theirs behind).
# - One-time: if CLAUDE_CODE_DISABLE_TERMINAL_TITLE is not set, tells the
#   user via the hook JSON `systemMessage` field, which Claude Code shows in
#   the transcript. (Plain SessionStart stdout would only reach Claude's
#   context, never the user.) `.env-warned` is written only after the message
#   was emitted, so a failed write retries next session.
# shellcheck disable=SC2034  # read by lib/identity.sh
# EOF ends the JSON payload. A literal NUL is invalid JSON.
if IFS= read -r -d '' TAB_STATUS_HOOK_INPUT; then
  exit 0
fi
# Assigning to an inherited variable retains its export attribute.
export -n TAB_STATUS_HOOK_INPUT
# shellcheck source=lib/identity.sh
source "$(dirname "$0")/lib/identity.sh" 2>/dev/null || exit 0
_tabstatus_use_owned_plugin_data

# Without a data dir there is nowhere to record state: stay silent rather
# than repeat the warning every session or write into the cwd.
[[ -n "${CLAUDE_PLUGIN_DATA:-}" ]] || exit 0

# Revoke permission alerts on this terminal after a session ID change.
hook_vars="$(_tabstatus_hook_vars)" || exit 0
eval "$hook_vars"
export TAB_STATUS_SESSION_ID
_tabstatus_cache_clear
flasher_kill_tty "$(_tabstatus_tty)"

_tabstatus_prune_state

# Copilot has its own terminal title setting.
if _tabstatus_is_copilot; then exit 0; fi
WARNED_FILE="$CLAUDE_PLUGIN_DATA/.env-warned"
if [[ ! -f "$WARNED_FILE" && "${CLAUDE_CODE_DISABLE_TERMINAL_TITLE:-}" != "1" ]]; then
  (
    mkdir -p "$CLAUDE_PLUGIN_DATA" || exit 0
    exec 9>>"$WARNED_FILE.lock" || exit 0
    _tabstatus_lock_fd 9 || exit 0
    [[ ! -f "$WARNED_FILE" ]] || exit 0
    if printf '%s\n' '{"systemMessage":"tab-status: set CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1 so Claude Code stops overwriting the tab title. Add \"env\": { \"CLAUDE_CODE_DISABLE_TERMINAL_TITLE\": \"1\" } to .claude/settings.local.json (project) or ~/.claude/settings.json (global). Shown once."}'; then
      : > "$WARNED_FILE"
    fi
  ) 2>/dev/null || true
fi
exit 0
