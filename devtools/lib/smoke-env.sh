#!/usr/bin/env bash
# Shared by the smoke items in devtools/validate.d/: cd to the repo root and
# point every tool at throwaway config and data homes, so a smoke run never
# touches the user's real config or data. Source it; do not run it.
# Sets ROOT, homes (the isolated homes) and workdir (scratch); both are removed
# on exit.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT" || exit 1

homes="$(mktemp -d)"
workdir=""
smoke_cleanup() {
  [[ -z "$workdir" ]] || rm -rf "$workdir"
  rm -rf "$homes"
}
trap smoke_cleanup EXIT

# expect COMMAND...: end the smoke run, naming the command, when it fails. Use it
# with test instead of a bare [[ ]]: Bash 3.2 (macOS) does not apply set -e to one.
expect() {
  "$@" && return
  echo "smoke check failed: $*" >&2
  exit 1
}

workdir="$(mktemp -d)" || exit 1
# Tools print resolved paths, and the macOS temp folder is behind a symlink.
workdir="$(cd "$workdir" && pwd -P)" || exit 1
export AI_DEV_TOOLS_CONFIG_HOME="$homes/config"
export AI_DEV_TOOLS_DATA_HOME="$homes/share"
unset XDG_CONFIG_HOME XDG_DATA_HOME MISSION_KEEPER_CONFIG CLAUDE_PLUGIN_DATA
