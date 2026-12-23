# shellcheck shell=bash
# Helpers for the wrangler bats suite. Stock bats-core only — no
# bats-assert/bats-support load.

WRANGLER_SCRIPT="${BATS_TEST_DIRNAME}/../../wrangler/scripts/claude-wrangler.sh"

# macOS ships no `timeout`; use the repository's portable one.
if ! command -v timeout >/dev/null 2>&1; then
  export PATH="${BATS_TEST_DIRNAME}/../../devtools/lib/portable:$PATH"
fi

# wrangler <json>
# Pipes the given JSON payload to claude-wrangler.sh on stdin via bats's
# `run`. After return, $status holds the exit code and $output holds the
# combined stdout (bats's `run` joins stdout into $output by default).
wrangler() {
  local json="$1"
  run bash -c '"$1" <<<"$2"' bash "$WRANGLER_SCRIPT" "$json"
}

# wcmd <command-string> [<permission-mode>]
# Convenience: builds a `{"tool_input":{"command":"<cmd>"}}` payload with
# jq (which handles all JSON escaping) and pipes it to the wrangler.
# When the optional second argument is non-empty, it is injected as the
# top-level `permission_mode` field. When omitted (or empty), the field
# is not injected — matching the missing-field path the wrangler treats
# as default-to-enforce.
#
# To pin the explicit-empty-string or JSON-null injection paths, build
# the JSON manually with jq and call `wrangler` directly — wcmd cannot
# distinguish "no second arg" from "empty second arg" by design.
wcmd() {
  if ! command -v jq >/dev/null 2>&1; then
    skip "jq required (apt install jq / brew install jq)"
  fi
  local cmd="$1"
  local mode="${2:-}"
  local json
  if [ -n "$mode" ]; then
    json=$(jq -nc --arg c "$cmd" --arg m "$mode" '{tool_input:{command:$c}, permission_mode:$m}')
  else
    json=$(jq -nc --arg c "$cmd" '{tool_input:{command:$c}}')
  fi
  wrangler "$json"
}

# assert_allow
# Asserts the wrangler exited 0 with no stdout (passthrough/allow).
assert_allow() {
  if [ "$status" -ne 0 ]; then
    echo "expected exit 0, got $status; output: $output" >&2
    return 1
  fi
  if [ -n "$output" ]; then
    echo "expected empty output, got: $output" >&2
    return 1
  fi
}

# assert_deny_reason <substr>
# Asserts the wrangler emitted a deny payload AND the reason contains
# <substr> as a substring.
assert_deny_reason() {
  local substr="$1"
  if [ "$status" -ne 0 ]; then
    echo "expected exit 0, got $status" >&2
    return 1
  fi
  # Match the exact key:value pair in either compact (`"key":"value"` —
  # what `jq -nc` emits) or pretty-printed (`"key": "value"` — what
  # heredoc-based JSON emitted) form. Avoids a wildcard between the key
  # and value that would match unrelated occurrences of `"deny"` later
  # in the payload (e.g. inside the reason text).
  if [[ "$output" != *'"permissionDecision":"deny"'* && "$output" != *'"permissionDecision": "deny"'* ]]; then
    echo "expected deny payload, got: $output" >&2
    return 1
  fi
  if [[ "$output" != *"$substr"* ]]; then
    echo "expected reason to contain '$substr', got: $output" >&2
    return 1
  fi
}

# setup
# Creates a per-test tempdir for materialized fixtures, points
# CLAUDE_PROJECT_DIR at it (relative -F paths resolve there), and unsets
# WRANGLER_ENFORCE_IN_AUTO. Removed in teardown. Bats's setup_file does NOT
# propagate env vars to @test blocks (verified on bats 1.2.0), so
# per-test setup is the portable choice.
setup() {
  WRANGLER_TEST_TMPDIR="$(mktemp -d)"
  export CLAUDE_PROJECT_DIR="$WRANGLER_TEST_TMPDIR"
  export AI_DEV_TOOLS_CONFIG_HOME="$WRANGLER_TEST_TMPDIR/config"
  unset WRANGLER_ENFORCE_IN_AUTO XDG_CONFIG_HOME
}

teardown() {
  if [[ -n "${WRANGLER_TEST_TMPDIR:-}" && -d "$WRANGLER_TEST_TMPDIR" ]]; then
    rm -rf "$WRANGLER_TEST_TMPDIR"
  fi
  unset CLAUDE_PROJECT_DIR WRANGLER_ENFORCE_IN_AUTO AI_DEV_TOOLS_CONFIG_HOME
}

# materialize_fixture <name>
# Copies tests/wrangler/fixtures/<name> into the per-test tempdir and prints the
# absolute path. Tests pass the absolute path to commands so the wrangler's
# path-resolution logic is exercised on a real, controlled file.
materialize_fixture() {
  local name="$1"
  local src="${BATS_TEST_DIRNAME}/fixtures/${name}"
  local dst="${WRANGLER_TEST_TMPDIR}/${name}"
  cp "$src" "$dst"
  printf '%s' "$dst"
}
