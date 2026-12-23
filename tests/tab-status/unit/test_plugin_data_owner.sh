#!/usr/bin/env bash
set -euo pipefail

# shellcheck source=../../../tab-status/scripts/lib/identity.sh
source "$(cd "$(dirname "$0")/../../../tab-status" && pwd)/scripts/lib/identity.sh"

CLAUDE_PLUGIN_DATA="/plugins/codex-openai-codex"
_tabstatus_use_owned_plugin_data
[[ -z "${CLAUDE_PLUGIN_DATA:-}" ]] || {
  echo "FAIL: inherited CLAUDE_PLUGIN_DATA was trusted"
  exit 1
}

CLAUDE_PLUGIN_DATA="/plugins/tab-status-inline"
_tabstatus_use_owned_plugin_data
[[ "$CLAUDE_PLUGIN_DATA" == "/plugins/tab-status-inline" ]] || {
  echo "FAIL: owned tab-status CLAUDE_PLUGIN_DATA was rejected"
  exit 1
}

CLAUDE_PLUGIN_DATA="-plugins/tab-status-inline/"
_tabstatus_use_owned_plugin_data
[[ "$CLAUDE_PLUGIN_DATA" == "./-plugins/tab-status-inline" ]] || {
  echo "FAIL: dash-leading relative path was not normalized"
  exit 1
}

echo "test_plugin_data_owner: OK"
