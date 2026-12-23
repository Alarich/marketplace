#!/bin/bash
# Flash the tab title when permission is needed — alternates every second.
# The background worker exits when its permission token is revoked.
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

TTY="$(_tabstatus_tty)"
[[ -n "$TTY" && "$TTY" != /dev/null ]] || exit 0
IDENTITY="$(identity_compose '')"
IDENTITY="${IDENTITY# }"
BODY="${IDENTITY:+$IDENTITY }Permission needed"
_tabstatus_flasher_start "$TTY" "$BODY"
