# shellcheck shell=bash
# Test assertions. Each function prints FAIL on mismatch and returns 1; PASS on success.
# Tests are expected to use `set -e` so a failure aborts the test script.

# assert_eq <actual> <expected> [<message>]
# String equality, prints both values on failure.
assert_eq() {
  local actual="$1" expected="$2" msg="${3:-}"
  if [[ "$actual" != "$expected" ]]; then
    echo "FAIL: assert_eq ${msg}"
    echo "  expected: $(printf '%q' "$expected")"
    echo "  actual:   $(printf '%q' "$actual")"
    return 1
  fi
}

# assert_equals_exact <actual> <expected> [<message>]
# Identical to assert_eq; named separately for tests that want to emphasise
# byte-for-byte exactness in their failure output.
assert_equals_exact() {
  local actual="$1" expected="$2" msg="${3:-}"
  if [[ "$actual" != "$expected" ]]; then
    echo "FAIL: assert_equals_exact ${msg}"
    echo "  expected (${#expected} bytes): $(printf '%q' "$expected")"
    echo "  actual   (${#actual} bytes):   $(printf '%q' "$actual")"
    return 1
  fi
}

# assert_contains <haystack> <needle> [<message>]
assert_contains() {
  local haystack="$1" needle="$2" msg="${3:-}"
  if [[ "$haystack" != *"$needle"* ]]; then
    echo "FAIL: assert_contains ${msg}"
    echo "  needle:   $(printf '%q' "$needle")"
    echo "  haystack: $(printf '%q' "$haystack")"
    return 1
  fi
}

# assert_file_exists <path> [<message>]
assert_file_exists() {
  local path="$1" msg="${2:-}"
  if [[ ! -e "$path" ]]; then
    echo "FAIL: assert_file_exists ${msg}"
    echo "  missing: $path"
    return 1
  fi
}

# assert_no_file_matching <glob-or-path> [<message>]
# Fails if any file matching the pattern exists. Handles both bash globs
# (with *, ?, [) and literal paths.
assert_no_file_matching() {
  local pattern="$1" msg="${2:-}"
  if [[ "$pattern" == *[*?[]* ]]; then
    local matches
    if matches="$(compgen -G "$pattern")"; then
      echo "FAIL: assert_no_file_matching ${msg}"
      echo "  pattern: $pattern"
      echo "  matched: $matches"
      return 1
    fi
  else
    if [[ -e "$pattern" || -L "$pattern" ]]; then
      echo "FAIL: assert_no_file_matching ${msg}"
      echo "  path:  $pattern"
      echo "  state: still exists"
      return 1
    fi
  fi
}

# assert_no_process <pid> [<message>]
# Fails if the given PID is still alive. Empty PID = pass (nothing to check).
assert_no_process() {
  local pid="$1" msg="${2:-}"
  [[ -z "$pid" ]] && return 0
  if kill -0 "$pid" 2>/dev/null; then
    echo "FAIL: assert_no_process ${msg}"
    echo "  pid still alive: $pid"
    return 1
  fi
}
