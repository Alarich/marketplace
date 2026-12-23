#!/usr/bin/env bash
# Regression: with the resolved terminal device pointing at something whose
# write never returns, every hook that writes a title inline — tab-title.sh,
# tab-thinking.sh, tab-ready.sh — must still exit promptly. Before the bounded
# write, tab-title.sh hung until Claude Code's 600s hook timeout on every tool
# call once a session's cached pty lost its reader. (tab-red.sh writes from a
# detached background flasher, never inline, so it cannot hold up a hook.)
#
# The dead terminal is a FIFO with no reader, which blocks at open() the same
# way a reader-less pty blocks at write(). Each hook runs under `timeout`: a
# regression must FAIL here, and neither tests/run.sh nor devtools/validate imposes
# a deadline, so an unbounded hook would otherwise wedge the whole suite.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

setup_test "dead_tty_hook_returns"
use_fixture single-repo
mkfifo "$TEST_TMP/dead-pty"
trap teardown_test EXIT
mkdir "$TEST_TMP/bin"
cat > "$TEST_TMP/bin/sleep" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$1" >> "$TAB_STATUS_TEST_POLLS"
exec "$TAB_STATUS_TEST_REAL_SLEEP" "$@"
EOF
chmod +x "$TEST_TMP/bin/sleep"
real_sleep="$(command -v sleep)"

for script in tab-title.sh tab-thinking.sh tab-ready.sh; do
  payload='{"session_id":"dead-tty","tool_name":"Read","tool_input":{"file_path":"/x/y.go"}}'
  rc=0
  polls="$TEST_TMP/$script.polls"
  timeout 10 env \
    PATH="$TEST_TMP/bin:$PATH" TAB_STATUS_TEST_POLLS="$polls" TAB_STATUS_TEST_REAL_SLEEP="$real_sleep" \
    CLAUDE_PROJECT_DIR="$TEST_PROJECT" \
    CLAUDE_PLUGIN_DATA="$TEST_DATA" \
    TAB_STATUS_TTY="$TEST_TMP/dead-pty" \
    TAB_STATUS_TEST=1 TAB_STATUS_NO_DISCOVERY=0 \
    TAB_STATUS_WRITE_TIMEOUT_MS=300 \
    "$SCRIPTS_DIR/$script" <<<"$payload" || rc=$?
  assert_eq "$rc" "0" "$script returns on a dead terminal (124 = it blocked)"
  [[ -s "$polls" ]] || { echo "FAIL: $script never polled its blocked writer"; exit 1; }
done

teardown_test

echo "dead_tty_hook_returns: OK"
