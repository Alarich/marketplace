#!/bin/bash
# shellcheck source=paths.sh
. "${BASH_SOURCE[0]%/*}/paths.sh" 2>/dev/null || exit 0
[[ -n "$SG_DATA" ]] || exit 0

prune() (
  [ -d "$SG_DATA/sessions" ] || return 0
  exec 9<"$SG_DATA/sessions" || return 0
  "${BASH_SOURCE[0]%/*}/session-lock.sh" <&9 || return 0
  local file paired
  while IFS= read -r -d '' file; do
    [[ -f "$file" ]] || continue
    case "$file" in
      *.events.jsonl) paired="${file%.events.jsonl}.state.json" ;;
      *.state.json) paired="${file%.state.json}.events.jsonl" ;;
      *) rm -f -- "$file"; continue ;;
    esac
    # Keep both halves while either is recent. When both are old, the newer
    # half removes the pair during this locked pass.
    [[ "$paired" -nt "$file" ]] || rm -f -- "$file" "$paired"
  done < <(find "$SG_DATA/sessions" -maxdepth 1 -type f -mmin +10079 \
    \( -name '*.events.jsonl' -o -name '*.state.json' -o -name '*.tmp' \) -print0)
) 2>/dev/null

# No user rules file: skill-guard is off. Prune what an earlier setup left
# and stop before starting node.
if [ -z "$SG_RULES" ] || [ ! -f "$SG_RULES" ]; then
  if [ "${1:-}" = session-start ]; then
    prune
    if [[ "$SG_COPILOT" == 1 ]] && jq -e '.source == "new"' >/dev/null 2>&1; then
      "${BASH_SOURCE[0]%/*}/../hooks/setup-check" skill-guard
    fi
  fi
  exit 0
fi

missing=
command -v node >/dev/null 2>&1 || missing=node
command -v jq >/dev/null 2>&1 || missing="${missing:+$missing and }jq"

if ! command -v flock >/dev/null 2>&1 && ! command -v perl >/dev/null 2>&1; then
  missing="${missing:+$missing and }flock or Perl"
fi

if [ "${1:-}" = session-start ]; then
  prune
  if [ -n "$missing" ]; then
    if [[ "$SG_COPILOT" == 1 ]]; then
      printf '{"additionalContext":"skill-guard: %s not found, guards inactive"}\n' "$missing"
    else
      printf 'skill-guard: %s not found, guards inactive\n' "$missing"
    fi
  fi
  exit 0
fi
[ -z "$missing" ] || exit 0
exec node "${BASH_SOURCE[0]%/*}/hook.cjs" "$@"
