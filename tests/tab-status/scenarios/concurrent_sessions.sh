#!/usr/bin/env bash
# Two Claude sessions (distinct session_ids, distinct terminals) share one
# CLAUDE_PLUGIN_DATA dir. Their state must not bleed:
#   - B's PreToolUse / PostToolUse never kill A's permission flasher
#   - sub-repo tallies are tracked per session
#   - /clear (which arrives with a NEW session_id) stops the flasher on its own
#     terminal and leaves the other session's flasher and tally alone
# Plus: with CLAUDE_PLUGIN_DATA unset, no hook writes anything into the cwd.
# OSC output goes to per-session capture files, never the real terminal.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

DOT=$' \xc2\xb7 '

# feed_session <session-id> <capture> <script> [<tool_name> <file_path>]
feed_session() {
  local sid="$1" cap="$2" script="$3" tool="${4:-}" file="${5:-}" json
  if [[ -n "$tool" ]]; then
    json="{\"session_id\":\"$sid\",\"tool_name\":\"$tool\",\"tool_input\":{\"file_path\":\"$file\"}}"
  else
    json="{\"session_id\":\"$sid\"}"
  fi
  CLAUDE_PROJECT_DIR="$TEST_PROJECT" \
  CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  TAB_STATUS_TTY="$cap" \
  TAB_STATUS_TEST=1 \
  CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1 \
    "$SCRIPTS_DIR/$script" <<<"$json" >/dev/null
}


setup_test "concurrent_sessions"
use_fixture wrapper
CAP_A="$TEST_TMP/tty-a"; CAP_B="$TEST_TMP/tty-b"
: > "$CAP_A"; : > "$CAP_B"
proj="$(basename "$(dirname "$TEST_PROJECT")")/$(basename "$TEST_PROJECT")"

# --- 1. A's flasher survives B's hooks ---
feed_session sess-A "$CAP_A" tab-red.sh
TOKEN_A="$(flasher_token sess-A)"

feed_session sess-B "$CAP_B" tab-title.sh Read "$TEST_PROJECT/services/web/index.ts"
feed_session sess-B "$CAP_B" tab-green.sh
feed_session sess-B "$CAP_B" tab-thinking.sh
feed_session sess-B "$CAP_B" tab-ready.sh
assert_file_exists "$TOKEN_A" "A's token untouched by B"
assert_eq "$(cat "$TOKEN_A")" "$CAP_A" "A's token records its terminal"

# A's own PostToolUse kills it
feed_session sess-A "$CAP_A" tab-green.sh
assert_no_file_matching "$TOKEN_A" "A's token removed"

# --- 2. Tallies are per session ---
feed_session sess-A "$CAP_A" tab-title.sh Edit "$TEST_PROJECT/services/api/oauth.ts"
feed_session sess-B "$CAP_B" tab-title.sh Edit "$TEST_PROJECT/infra/db/schema.sql"
feed_session sess-A "$CAP_A" tab-ready.sh
feed_session sess-B "$CAP_B" tab-ready.sh
title_a="$(capture_read "$CAP_A")"
title_b="$(capture_read "$CAP_B")"
assert_equals_exact "$title_a" "✅ ${proj}${DOT}services/api:feat/oauth" "A's title: only A's sub-repo, no (+N)"
assert_equals_exact "$title_b" "✅ ${proj}${DOT}infra/db:migr-3 (+1)" "B's title: B's two sub-repos"
assert_file_exists "$TEST_DATA/.tally.sess-A" "A has its own tally"
assert_file_exists "$TEST_DATA/.tally.sess-B" "B has its own tally"
assert_no_file_matching "$TEST_DATA/.tally" "no shared unkeyed tally"
echo "  ok: A=[$title_a]  B=[$title_b]"

# --- 3. /clear in B's terminal (new session_id) ---
feed_session sess-A "$CAP_A" tab-red.sh
feed_session sess-B "$CAP_B" tab-red.sh
TOKEN_A="$(flasher_token sess-A)"; TOKEN_B="$(flasher_token sess-B)"
feed_session sess-B-cleared "$CAP_B" tab-clear.sh
assert_no_file_matching "$TOKEN_B" "clear revokes the token on the same terminal"
assert_file_exists "$TOKEN_A" "clear leaves the token on the other terminal"
assert_file_exists "$TEST_DATA/.tally.sess-A" "B's /clear leaves A's tally"
feed_session sess-B-cleared "$CAP_B" tab-ready.sh
assert_equals_exact "$(capture_read "$CAP_B")" "✅ ${proj}${DOT}main" "cleared session starts with no tally"
feed_session sess-A "$CAP_A" tab-ready.sh
assert_equals_exact "$(capture_read "$CAP_A")" "✅ ${proj}${DOT}services/api:feat/oauth" "A's tally intact after B's /clear"
teardown_test

# --- 4. CLAUDE_PLUGIN_DATA unset: nothing lands in the cwd ---
setup_test "no_plugin_data"
use_fixture wrapper
CWD="$TEST_TMP/cwd"; mkdir -p "$CWD"
: > "$TEST_CAPTURE"
for script in tab-session-start.sh tab-title.sh tab-red.sh tab-green.sh tab-thinking.sh tab-ready.sh tab-clear.sh; do
  ( cd "$CWD" && env -u CLAUDE_PLUGIN_DATA \
      CLAUDE_PROJECT_DIR="$TEST_PROJECT" TAB_STATUS_TTY="$TEST_CAPTURE" TAB_STATUS_TEST=1 \
      CLAUDE_CODE_DISABLE_TERMINAL_TITLE="" \
      "$SCRIPTS_DIR/$script" \
      <<<"{\"session_id\":\"nodata\",\"tool_name\":\"Edit\",\"tool_input\":{\"file_path\":\"$TEST_PROJECT/services/api/oauth.ts\"}}" \
      >/dev/null )
done
sleep 0.3
left="$(cd "$CWD" && ls -A)"
assert_eq "$left" "" "no files written to cwd when CLAUDE_PLUGIN_DATA is unset"
if grep -q 'Permission needed' "$TEST_CAPTURE"; then
  echo "FAIL: tab-red started an untrackable flasher without CLAUDE_PLUGIN_DATA"; exit 1
fi
echo "  ok: cwd empty after all 7 hooks with CLAUDE_PLUGIN_DATA unset; no flasher started"
teardown_test

echo "concurrent_sessions: OK"
