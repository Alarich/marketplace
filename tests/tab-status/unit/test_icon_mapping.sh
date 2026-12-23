#!/usr/bin/env bash
# Lock current icon mapping in tab-title.sh.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

check_icon() {
  local tool="$1" expected_icon="$2"
  setup_test "icon_${tool//[^A-Za-z0-9]/_}"
  use_fixture single-repo
  feed_event tab-title.sh "{\"tool_name\":\"$tool\"}" >/dev/null
  local title
  title="$(capture_read)"
  case "$title" in
    "$expected_icon "*) : ;;
    *)
      echo "FAIL: tool=$tool expected leading icon '$expected_icon', got: $title"
      teardown_test
      exit 1
      ;;
  esac
  teardown_test
}

# Read/Glob/Grep → 🔍
check_icon Read "🔍"
check_icon Glob "🔍"
check_icon Grep "🔍"

# Edit/Write/NotebookEdit → ✏️
check_icon Edit "✏️"
check_icon Write "✏️"
check_icon NotebookEdit "✏️"

# Bash → ⚡
check_icon Bash "⚡"

# Agent/Skill/TaskOutput/SendMessage → 🤖
check_icon Agent "🤖"
check_icon Skill "🤖"
check_icon TaskOutput "🤖"
check_icon SendMessage "🤖"

# AskUserQuestion/ExitPlanMode wait on the user → ❓
check_icon AskUserQuestion "❓"
check_icon ExitPlanMode "❓"

# WebFetch/WebSearch read → 🔍
check_icon WebFetch "🔍"
check_icon WebSearch "🔍"

# Every mcp__* tool → 🔌, whatever its method name
check_icon mcp__some_other__call "🔌"
check_icon mcp__files__read_file "🔌"
check_icon mcp__files__write_file "🔌"

# Default → ⚡
check_icon UnknownTool "⚡"

echo "test_icon_mapping: OK"
