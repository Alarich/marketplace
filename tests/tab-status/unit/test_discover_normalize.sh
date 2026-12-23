#!/usr/bin/env bash
# Tests _tabstatus_normalize_tty — pure string transform.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../../../tab-status/scripts/lib/identity.sh
source "$TESTS_DIR/../../tab-status/scripts/lib/identity.sh"

# Linux pts form
assert_eq "$(_tabstatus_normalize_tty 'pts/3')" "/dev/pts/3" "pts/3 → /dev/pts/3"
assert_eq "$(_tabstatus_normalize_tty 'pts/42')" "/dev/pts/42" "pts/42 → /dev/pts/42"
assert_eq "$(_tabstatus_normalize_tty 'ttyS0')" "/dev/ttyS0" "Linux serial terminal"
assert_eq "$(_tabstatus_normalize_tty 'hvc0')" "/dev/hvc0" "Linux virtual console"

# macOS modern form
assert_eq "$(_tabstatus_normalize_tty 'ttys003')" "/dev/ttys003" "ttys003 → /dev/ttys003"

# Linux console form
assert_eq "$(_tabstatus_normalize_tty 'tty1')" "/dev/tty1" "tty1 → /dev/tty1"

# macOS legacy short form
assert_eq "$(_tabstatus_normalize_tty 's003')" "/dev/ttys003" "s003 → /dev/ttys003"

# Already absolute path passes through unchanged
assert_eq "$(_tabstatus_normalize_tty '/dev/pts/5')" "/dev/pts/5" "/dev/pts/5 passthrough"

# Reject sentinels
assert_eq "$(_tabstatus_normalize_tty '?')" "" "? → empty"
assert_eq "$(_tabstatus_normalize_tty '??')" "" "?? → empty"
assert_eq "$(_tabstatus_normalize_tty '')" "" "empty → empty"

# Reject unknown forms
assert_eq "$(_tabstatus_normalize_tty 'garbage')" "" "garbage → empty"
assert_eq "$(_tabstatus_normalize_tty 'console')" "" "console → empty"

echo "test_discover_normalize: OK"
