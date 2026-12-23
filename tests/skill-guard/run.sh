#!/usr/bin/env bash
# Runs every skill-guard test: the node unit tests, then the bats suites for
# the hook scripts. Skips what needs a missing node or bats.
set -euo pipefail

dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v node >/dev/null 2>&1; then
  echo "SKIP: skill-guard tests (node not found)"
  exit 0
fi

status=0
for test in "$dir"/*.test.cjs; do
  [ -e "$test" ] || continue
  echo "# ${test##*/}"
  node "$test" || status=1
done

if command -v bats >/dev/null 2>&1; then
  bats "$dir" || status=1
else
  echo "SKIP: skill-guard hook suites (bats not found)"
fi
exit "$status"
