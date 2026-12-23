#!/bin/bash
# Reset per-session state on /clear.
# Wired to SessionStart with matcher `clear`.
#
# Claude Code starts a NEW session (new session_id) on /clear, so the
# pre-clear session's tally and sub-repo cache are already out of reach of
# the cleared session; they age out via _tabstatus_prune_state. This hook:
# - Stops any flasher (from any session) flashing this session's terminal
# - Removes this session's .tally / .subrepo-cache and their temp files
# - Removes this session's .tty cache entry
# - Preserves .env-warned (one-time warning persists across /clear)
# No-op on state when CLAUDE_PLUGIN_DATA is unset.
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
hook_vars="$(_tabstatus_hook_vars)" || exit 0
eval "$hook_vars"
export TAB_STATUS_SESSION_ID

flasher_kill
flasher_kill_tty "$(_tabstatus_tty)"
_tabstatus_cache_clear

[[ -n "${CLAUDE_PLUGIN_DATA:-}" ]] || exit 0

TALLY="$(_tabstatus_state_file .tally)"
SUBREPO_CACHE="$(_tabstatus_state_file .subrepo-cache)"
TALLY_PENDING="$(_tabstatus_state_file .tally-pending)"
rm -f "$TALLY" "$SUBREPO_CACHE" 2>/dev/null
# Stray temp files from interrupted writes
shopt -s nullglob
for tmp in "$TALLY".tmp.* "$SUBREPO_CACHE".tmp.* "$TALLY_PENDING".????????; do
  rm -f "$tmp" 2>/dev/null
done
shopt -u nullglob
exit 0
