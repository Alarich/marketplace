#!/usr/bin/env bash
# No path can emit a terminal control sequence from untrusted text: tool and
# skill names (JSON escapes decode to raw bytes), .git/HEAD content and the
# project directory name all reach the title, and every title frame on the
# wire must hold exactly one ESC and one BEL (its own OSC 0 framing).
# Counts raw bytes: capture_read splits on BEL and would hide an injected one.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"
# shellcheck source=../../../tab-status/scripts/lib/identity.sh
source "$PLUGIN_ROOT/scripts/lib/identity.sh"

# count_byte <octal> <file>
count_byte() { LC_ALL=C tr -cd "\\$1" < "$2" | wc -c | tr -d ' '; }

# assert_one_frame <label> — the capture holds exactly one ESC and one BEL.
assert_one_frame() {
  assert_eq "$(count_byte 033 "$TEST_CAPTURE")" "1" "$1: one ESC (the frame's own)"
  assert_eq "$(count_byte 007 "$TEST_CAPTURE")" "1" "$1: one BEL (the frame's own)"
}

# --- Tool name with ESC/BEL via JSON escapes (jq decodes them) ---
setup_test "sanitize_tool_name"
use_fixture single-repo
feed_event tab-title.sh '{"tool_name":"mcp__x\u001b]0;pwned\u0007__y\u009bz"}' >/dev/null
assert_one_frame "tool name"
if LC_ALL=C grep -q $'\xc2\x9b' "$TEST_CAPTURE"; then
  echo "FAIL: C1 CSI from tool name reached the terminal"; exit 1
fi
teardown_test

# --- Skill name with BEL ---
setup_test "sanitize_skill"
use_fixture single-repo
feed_event tab-title.sh '{"tool_name":"Skill","tool_input":{"skill":"a\u0007\u001b[2Jb"}}' >/dev/null
assert_one_frame "skill name"
teardown_test

# --- Escaped control bytes in a Bash command (never shown, never emitted) ---
setup_test "sanitize_command"
use_fixture single-repo
feed_event tab-title.sh '{"session_id":"s","tool_name":"Bash","tool_input":{"command":"printf \u001b]0;x\u0007"}}' >/dev/null
assert_one_frame "bash command"
teardown_test

# --- .git/HEAD carrying an escape sequence ---
setup_test "sanitize_head"
use_fixture single-repo
printf 'ref: refs/heads/ma\033]0;pwned\007in\n' > "$TEST_PROJECT/.git/HEAD"
feed_event tab-ready.sh '{"session_id":"h"}' >/dev/null
assert_one_frame "HEAD branch"
teardown_test

# --- The permission flasher ---
setup_test "sanitize_flasher"
use_fixture single-repo
printf 'ref: refs/heads/ma\033]0;pwned\007in\n' > "$TEST_PROJECT/.git/HEAD"
feed_event tab-red.sh '{"session_id":"f"}' >/dev/null
for ((sample=0; sample<100; sample++)); do
  [[ -s "$TEST_CAPTURE" ]] && break
  sleep 0.05
done
rm -f "$(flasher_token f)"
esc="$(count_byte 033 "$TEST_CAPTURE")"
bel="$(count_byte 007 "$TEST_CAPTURE")"
[[ "$esc" -gt 0 ]] || { echo "FAIL: flasher wrote no title frame"; exit 1; }
assert_eq "$esc" "$bel" "flasher: one ESC per BEL"
frames="$(capture_read_all | wc -l | tr -d ' ')"
assert_eq "$frames" "$esc" "flasher: one ESC per frame"
teardown_test

# --- Project directory name with control bytes; emoji and · survive ---
setup_test "sanitize_project_dir"
DIR="$TEST_TMP/par"$'\033'"ent/pro"$'\007'"ject"$'\xc2\x9b'
mkdir -p "$DIR"
CLAUDE_PROJECT_DIR="$DIR" CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  _tabstatus_osc_write "$(CLAUDE_PROJECT_DIR="$DIR" identity_compose '🔍' 'Read')" "$TEST_CAPTURE"
assert_one_frame "project dir"
assert_eq "$(capture_read)" "🔍 par ent/pro ject "$'\xc2\xb7'" Read" "controls become spaces; emoji and separator kept"
teardown_test

echo "test_title_sanitize: OK"
