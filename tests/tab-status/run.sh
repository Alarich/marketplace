#!/usr/bin/env bash
# Test entrypoint for tab-status. Discovers and runs all tests in
# unit/, hooks/, scenarios/. Exits non-zero on any failure.
set -euo pipefail

TESTS_DIR="$(cd "$(dirname "$0")" && pwd)"
export TESTS_DIR
if ! command -v timeout >/dev/null 2>&1; then
  export PATH="$TESTS_DIR/../../devtools/lib/portable:$PATH"
fi

# Share the runner's TEST_ROOT with all per-test bash processes so leaks
# from aborted tests land where the runner's EXIT trap can clean them up.
test_parent="${TAB_STATUS_TEST_ROOT:-$TESTS_DIR/.run}"
mkdir -p -- "$test_parent"
TAB_STATUS_TEST_ROOT="$(mktemp -d "$test_parent/tab-status.XXXXXXXX")"
export TAB_STATUS_TEST_ROOT

# shellcheck source=lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

PASSED=0
FAILED=0
FAILED_TESTS=()

run_test_file() {
  local test_file="$1"
  local rel="${test_file#$TESTS_DIR/}"
  if ( bash "$test_file" ); then
    printf '  PASS %s\n' "$rel"
    PASSED=$((PASSED + 1))
  else
    printf '  FAIL %s\n' "$rel"
    FAILED=$((FAILED + 1))
    FAILED_TESTS+=("$rel")
  fi
}

cleanup() {
  rm -rf "$TEST_ROOT"
}
trap cleanup EXIT

echo "tab-status tests"
echo "  test root: $TEST_ROOT"
echo

for dir in unit hooks scenarios; do
  if [[ -d "$TESTS_DIR/$dir" ]]; then
    if ! find "$TESTS_DIR/$dir" -maxdepth 1 -type f -name '*.sh' | sort > "$TEST_ROOT/discovered"; then
      echo "FAIL: cannot discover tests in $dir" >&2
      exit 1
    fi
    while IFS= read -r f; do
      run_test_file "$f"
    done < "$TEST_ROOT/discovered"
  fi
done

echo
echo "passed: $PASSED  failed: $FAILED"
if (( FAILED > 0 )); then
  echo "failed tests:"
  for t in "${FAILED_TESTS[@]}"; do
    echo "  - $t"
  done
  exit 1
fi
