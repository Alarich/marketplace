#!/bin/bash
# Set tab title to ready state when Claude finishes its turn.
# Wired to Stop hook — fires when Claude is done and waiting for user input.
# Also kills the permission flasher if it's still running.
# shellcheck disable=SC2034  # read by lib/identity.sh
# EOF ends the JSON payload. A literal NUL is invalid JSON.
if IFS= read -r -d '' TAB_STATUS_HOOK_INPUT; then
  exit 0
fi
# Assigning to an inherited variable retains its export attribute.
export -n TAB_STATUS_HOOK_INPUT
# shellcheck source=lib/identity.sh
source "$(dirname "$0")/lib/identity.sh" 2>/dev/null || exit 0
hook_vars="$(_tabstatus_hook_vars)" || exit 0
eval "$hook_vars"
export TAB_STATUS_SESSION_ID

flasher_kill

TITLE="$(identity_compose '✅')"
_tabstatus_osc_write "$TITLE"
