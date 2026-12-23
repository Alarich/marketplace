#!/bin/bash
# Kill the permission flasher when Claude resumes work.
# Wired to PostToolUse and PostToolUseFailure (all tools). Leaves the title
# alone (the last tool's label stays until the next PreToolUse), except when
# "Waiting for input" (AskUserQuestion / ExitPlanMode) or the session's last
# "Permission needed" alert would outlive the answer: then it goes back to
# thinking.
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

# Without a permission alert, only input requests change the title. Their
# names must appear literally in the JSON unless the payload uses escapes.
if ! _tabstatus_is_copilot; then
  case "$TAB_STATUS_HOOK_INPUT" in
    *\\*|*AskUserQuestion*|*ExitPlanMode*) ;;
    *) _tabstatus_flasher_any || exit 0 ;;
  esac
fi

_tabstatus_parse_hook || exit 0
export TAB_STATUS_SESSION_ID

case "$TS_TOOL" in
  AskUserQuestion|ExitPlanMode)
    flasher_kill tool
    _tabstatus_osc_write "$(identity_compose '💭')"
    exit 0
    ;;
esac

# Check for a permission token before touching session state.
if _tabstatus_flasher_any; then
  ALERT_CLEARED=""
  flasher_kill tool ALERT_CLEARED
  if [[ -n "$ALERT_CLEARED" ]]; then
    _tabstatus_osc_write "$(identity_compose '💭')"
  fi
fi
exit 0
