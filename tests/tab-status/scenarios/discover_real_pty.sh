#!/usr/bin/env bash
# Verify discovery, validation and a guarded OSC write against a native PTY.
#
# Self-skips when pty support is unavailable (no python, or pty.openpty fails)
# — common on hermetic CI runners without /dev/ptmx exposure.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
if ! command -v timeout >/dev/null 2>&1; then
  export PATH="$TESTS_DIR/../../devtools/lib/portable:$PATH"
fi

# Skip if python3 or pty.openpty isn't usable.
if ! command -v python3 >/dev/null 2>&1; then
  [[ "${CI:-}" != true ]] || { echo "FAIL: python3 required for native PTY coverage"; exit 1; }
  echo "discover_real_pty: SKIP (python3 unavailable)"
  exit 0
fi
if ! python3 -c "import pty; pty.openpty()" >/dev/null 2>&1; then
  [[ "${CI:-}" != true ]] || { echo "FAIL: cannot allocate a native PTY"; exit 1; }
  echo "discover_real_pty: SKIP (pty.openpty failed — no pty support)"
  exit 0
fi

LIB="$(cd "$TESTS_DIR/../../tab-status" && pwd)/scripts/lib/identity.sh"
[[ -f "$LIB" ]] || { echo "FAIL: identity.sh not found at $LIB"; exit 1; }

# Run discovery inside a child shell whose stdin/stdout/stderr are wired to a
# real pty. Capture the child's output to a temp file (avoids pty.spawn
# callback short-read quirks) and then extract EXPECTED/ACTUAL markers.
OUT_FILE="$(mktemp)"
trap 'rm -f "$OUT_FILE"' EXIT

timeout 10 python3 - "$LIB" "$OUT_FILE" <<'PY'
import errno, os, pty, sys
lib, outfile = sys.argv[1], sys.argv[2]
script = '''
set -e
PTY_PATH=$(tty)
echo "EXPECTED=$PTY_PATH"
source "$1"
result="$(_tabstatus_discover_tty $$)"
echo "ACTUAL=${result%% *}"
_tabstatus_validate_tty "${result%% *}" "${result##* }"
device="$(_tabstatus_tty_identity "$PTY_PATH")"
_tabstatus_osc_try_write "native pty frame" "$PTY_PATH" "$device"
# On macOS a write changes the terminal's ctime; chmod does the same here.
if command -v perl >/dev/null 2>&1; then
  before="$(_tabstatus_darwin_tty_identity "$PTY_PATH")"
  chmod u+rw "$PTY_PATH"
  [[ "$(_tabstatus_darwin_tty_identity "$PTY_PATH")" == "$before" ]]
fi
'''
pid, fd = pty.fork()
if pid == 0:
    os.execvp('bash', ['bash', '-c', script, 'discover_real_pty', lib])
# Parent: drain fd into outfile until child exits.
with open(outfile, 'wb') as out:
    while True:
        try:
            data = os.read(fd, 4096)
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            break
        if not data:
            break
        out.write(data)
_, status = os.waitpid(pid, 0)
if not os.WIFEXITED(status) or os.WEXITSTATUS(status):
    with open(outfile, "rb") as out:
        sys.stderr.buffer.write(out.read())
    sys.exit("native PTY child failed")
PY

expected="$(awk -F= '/^EXPECTED=/{print $2}' "$OUT_FILE" | tr -d '\r\n')"
actual="$(awk -F= '/^ACTUAL=/{print $2}' "$OUT_FILE" | tr -d '\r\n')"

if [[ -z "$expected" || "$actual" != "$expected" ]]; then
  echo "FAIL: discovery did not match real pty"
  echo "  expected: $expected"
  echo "  actual:   $actual"
  exit 1
fi
assert_contains "$(cat "$OUT_FILE")" $'\033]0;native pty frame\007' "guarded writer reached the native PTY"

echo "discover_real_pty: OK ($actual)"
