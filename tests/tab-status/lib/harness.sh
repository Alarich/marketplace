# shellcheck shell=bash
# Test harness for tab-status. Handles per-test isolation, fixture copy+rename,
# event feeding, and tally/cache pre-state.
#
# Required env: TESTS_DIR (set by run.sh) — points at the tab-status test suite.
# Optional env: TAB_STATUS_TEST_ROOT — root for per-test tmp dirs (default: $TESTS_DIR/.run/<pid>).

# --- Globals filled by setup_test ---
TEST_NAME=""
TEST_TMP=""
TEST_PROJECT=""
TEST_DATA=""
TEST_CAPTURE=""
TEST_FLASHER_ROOT=""

# --- Paths derived from TESTS_DIR ---
PLUGIN_ROOT="$(cd "$TESTS_DIR/../../tab-status" && pwd)"
SCRIPTS_DIR="$PLUGIN_ROOT/scripts"
FIXTURES_DIR="$TESTS_DIR/fixtures"
if ! command -v timeout >/dev/null 2>&1; then
  export PATH="$TESTS_DIR/../../devtools/lib/portable:$PATH"
fi

# Root under which all test tmp dirs live. Removing it revokes worker tokens.
# When invoked via run.sh, TAB_STATUS_TEST_ROOT is set to the runner's root so
# every per-test bash process shares the same tree. The runner's EXIT trap
# then cleans up everything (including dirs left by aborted tests) — without
# this share, each per-test bash got its own .run/<pid>/ dir that survived
# crashes and accumulated on disk.
TEST_ROOT="${TAB_STATUS_TEST_ROOT:-$TESTS_DIR/.run/$$}"
mkdir -p "$TEST_ROOT"

# Neutralize terminal-emulator env inherited from the developer's shell.
# _tabstatus_tty short-circuits when TERM_PROGRAM=vscode; letting that leak
# into the test env would cause every capture-based assertion to see an
# empty file. Tests that exercise the VSCode branch re-export it locally.
unset TERM_PROGRAM TERM_PROGRAM_VERSION

# setup_test <test-name>
# Creates a per-test tmp dir, sets globals. Does NOT copy a fixture — call
# `use_fixture` for that.
setup_test() {
  TEST_NAME="$1"
  TEST_TMP="$(mktemp -d "$TEST_ROOT/${TEST_NAME//[^A-Za-z0-9_-]/_}.XXXXXX")"
  TEST_PROJECT="$TEST_TMP/project"
  TEST_DATA="$TEST_TMP/tab-status-test-data"
  TEST_CAPTURE="$TEST_TMP/capture"
  TEST_FLASHER_ROOT="$TEST_TMP"
  mkdir -p "$TEST_DATA"
  : > "$TEST_CAPTURE"
}

# teardown_test
# Removing the test directory revokes every worker token created in it.
teardown_test() {
  [[ -z "$TEST_TMP" ]] || rm -rf "$TEST_TMP"
  TEST_NAME=""
  TEST_TMP=""
  TEST_PROJECT=""
  TEST_DATA=""
  TEST_CAPTURE=""
}

# use_fixture <fixture-name>
# Copies a synthetic fixture into TEST_PROJECT and renames every dot-git → .git.
use_fixture() {
  local name="$1" src="$FIXTURES_DIR/$1"
  # Reuse the fixtures shipped with preview-titles.
  if [[ ! -d "$src" ]]; then
    src="$PLUGIN_ROOT/fixtures/$name"
  fi
  if [[ ! -d "$src" ]]; then
    echo "use_fixture: fixture '$name' does not exist at $src" >&2
    return 1
  fi
  cp -R "$src" "$TEST_PROJECT"
  # Rename dot-git → .git for every match (directories AND files for worktree pointers).
  # Process deepest first so renames don't shift parent paths.
  while IFS= read -r path; do
    local parent base
    parent="$(dirname "$path")"
    base="$(basename "$path")"
    if [[ "$base" == "dot-git" ]]; then
      mv "$path" "$parent/.git"
    fi
  done < <(find "$TEST_PROJECT" -name 'dot-git' -depth)
}

# feed_event <script-name> <json>
# Writes JSON to the named entry script's stdin with TAB_STATUS_TTY/TAB_STATUS_TEST set.
# Returns the path to the capture file (TEST_CAPTURE).
feed_event() {
  local script_name="$1" json="$2"
  local script="$SCRIPTS_DIR/$script_name"
  if [[ ! -x "$script" ]]; then
    echo "feed_event: script not executable: $script" >&2
    return 1
  fi
  CLAUDE_PROJECT_DIR="$TEST_PROJECT" \
  CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  TAB_STATUS_TTY="$TEST_CAPTURE" \
  TAB_STATUS_TEST=1 \
    "$script" <<<"$json" || return
  printf '%s' "$TEST_CAPTURE"
}

# feed_event_production <script-name> <json>
# Same as feed_event but DOES NOT set TAB_STATUS_TEST. Used to assert that the
# production default ignores TAB_STATUS_TTY (capture file should remain empty).
# Sets TAB_STATUS_NO_DISCOVERY=1 so the discovery code path returns /dev/null
# instead of walking up to the developer's real terminal during tests.
feed_event_production() {
  local script_name="$1" json="$2"
  local script="$SCRIPTS_DIR/$script_name"
  if [[ ! -x "$script" ]]; then
    echo "feed_event_production: script not executable: $script" >&2
    return 1
  fi
  CLAUDE_PROJECT_DIR="$TEST_PROJECT" \
  CLAUDE_PLUGIN_DATA="$TEST_DATA" \
  TAB_STATUS_TTY="$TEST_CAPTURE" \
  TAB_STATUS_NO_DISCOVERY=1 \
    "$script" <<<"$json" 2>/dev/null || true
  printf '%s' "$TEST_CAPTURE"
}

# capture_read [<capture-file>]
# Reads the capture file (default: TEST_CAPTURE) and strips the OSC frame
# (`\033]0;…\007`), returning just the title body. If multiple titles were
# written, returns the LAST one.
capture_read() {
  local file="${1:-$TEST_CAPTURE}"
  [[ -f "$file" ]] || { printf ''; return 0; }
  # Extract OSC payloads. Each title is `ESC ] 0 ; <title> BEL` (BEL = \007).
  # Use awk to split on BEL and grab the part after `ESC]0;`.
  awk -v RS=$'\007' '
    {
      # Strip everything up to and including ESC]0;
      sub(/.*\033\]0;/, "", $0)
      if (length($0)) last = $0
    }
    END { if (length(last)) printf "%s", last }
  ' "$file"
}

# capture_read_all [<capture-file>]
# Like capture_read but returns ALL titles, newline-separated.
capture_read_all() {
  local file="${1:-$TEST_CAPTURE}"
  [[ -f "$file" ]] || { printf ''; return 0; }
  awk -v RS=$'\007' '
    {
      sub(/.*\033\]0;/, "", $0)
      if (length($0)) print $0
    }
  ' "$file"
}

# seed_tally <subrepo>:<branch> [<subrepo>:<branch>...]
# Writes a `.tally` pre-state (the no-session_id file name, matching hooks fed
# a payload without session_id). Last arg becomes `current`.
seed_tally() {
  local entries=("$@")
  if (( ${#entries[@]} == 0 )); then
    return 0
  fi
  mkdir -p "$TEST_DATA"
  local entry current="" body=""
  for entry in "${entries[@]}"; do
    body="${body}touched"$'\t'"${entry%%:*}"$'\t'"${entry#*:}"$'\n'
    current="${entry%%:*}"
  done
  printf 'current\t%s\n%s' "$current" "$body" > "$TEST_DATA/.tally"
}

# seed_subrepo_cache <dir>=<subrepo> [<dir>=<subrepo>...]
# Writes a `.subrepo-cache` pre-state mapping directories to sub-repo paths.
seed_subrepo_cache() {
  local entry
  mkdir -p "$TEST_DATA"
  for entry in "$@"; do
    printf '%s\t%s\n' "${entry%%=*}" "${entry#*=}" >> "$TEST_DATA/.subrepo-cache"
  done
}

# Read the current generation's token path for a test session.
flasher_token() {
  local session="${1:-}" generation
  { IFS= read -r generation < "$TEST_DATA/.flash-current${session:+.$session}"; } 2>/dev/null || return 1
  [[ "$generation" == .flash-token.* ]] || return 1
  printf '%s/%s' "$TEST_DATA" "$generation"
}
