#!/usr/bin/env bash
# drive-backup suite: every test in its own process, four at a time, because each one mostly
# waits for many short restic and rclone runs. One test alone, from this folder:
#   python3 -m unittest drive_backup_suite.TimerTests.test_NAME
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
export PYTHONDONTWRITEBYTECODE=1

names="$(python3 - <<'EOF'
import unittest

import drive_backup_suite

for group in unittest.defaultTestLoader.loadTestsFromModule(drive_backup_suite):
    for test in group:
        print(test.id())
EOF
)"
[[ -n "$names" ]] || { echo "no tests found" >&2; exit 1; }
# xargs exits non-zero if any test fails.
printf '%s\n' "$names" | xargs -n 1 -P 4 python3 -m unittest
