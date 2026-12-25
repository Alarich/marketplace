# shellcheck shell=bash
# Shared by devtools/smoke.d items: run real plugin commands and report.
# Each item sources this, then calls step/skip. stdout of a step is hidden;
# on failure its stderr is shown.

# shellcheck disable=SC2034  # used by the items that source this
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SMOKE_TMP="$(mktemp -d)"
trap 'rm -rf "$SMOKE_TMP"' EXIT
echo "==> $(basename "$0")"

# step DESCRIPTION COMMAND...: run COMMAND, print ok or the failure.
step() {
  local what="$1"
  shift
  if "$@" >"$SMOKE_TMP/out" 2>"$SMOKE_TMP/err"; then
    echo "  ok: $what"
    # Provider messages can contain private paths, hostnames or config values.
    if grep -Eq '^WARNING: sync completed with [0-9]+ per-file/provider warning' "$SMOKE_TMP/err"; then
      echo "    warning: archive sync had provider or file warnings. Check host sync metadata for coverage." >&2
    elif grep -q '^warn not available here:' "$SMOKE_TMP/out"; then
      echo "    warning: some configured guard requirements are unavailable here. Run skill-guard doctor for details." >&2
    elif grep -Eiq '^(warn(ing)?[ :]|[^:]+:? warning:)' "$SMOKE_TMP/err" ||
      { [[ "$what" == doctor ]] && grep -Eiq '^warn(ing)?[ :]' "$SMOKE_TMP/out"; }; then
      echo "    warning: $what returned diagnostics. Run the plugin command directly for details." >&2
    fi
  else
    echo "  FAILED: $what (exit $?)"
    sed 's/^/    /' "$SMOKE_TMP/err" >&2
    return 1
  fi
}

# skip REASON: end the item as skipped. devtools/lib/allowed-skips.txt says which items may.
skip() {
  echo "  skipped: $1"
  exit 77
}

# need_config PLUGIN: skip when the plugin has no config and needs one.
need_config() {
  local config
  config="$(PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$REPO/lib" python3 -c \
    'import sys; from aidt_paths import default_config; print(default_config(sys.argv[1]))' "$1")" || return 1
  # skill-guard still loads its older guards.json when config.json is absent.
  [[ "$1" == skill-guard && -f "${config%/*}/guards.json" ]] && return 0
  [[ -f "$config" ]] || skip "$1 is not set up ($config missing)"
}
