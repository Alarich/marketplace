#!/usr/bin/env bash
# tally_update / tally_format_suffix: counter, current rotation, atomicity.
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"
# shellcheck source=../lib/harness.sh
source "$TESTS_DIR/lib/harness.sh"

# shellcheck source=/dev/null
source "$PLUGIN_ROOT/scripts/lib/identity.sh"

# One sub-repo: no suffix
setup_test "tally_one"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api" "feat/oauth"
out="$(CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_format_suffix)"
assert_eq "$out" "" "single sub-repo: no suffix"
teardown_test

# Two sub-repos: +1
setup_test "tally_two"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api" "feat/oauth"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/web" "main"
out="$(CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_format_suffix)"
assert_eq "$out" " (+1)" "two sub-repos: +1 with leading space"
teardown_test

# Three sub-repos: +2; current rotates
setup_test "tally_three"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/web" "main"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "infra/db" "migr-3"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api" "feat/oauth"
out="$(CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_format_suffix)"
assert_eq "$out" " (+2)" "three sub-repos: +2"
cur="$(awk -F'\t' '$1=="current"{print $2}' "$TEST_DATA/.tally")"
assert_eq "$cur" "services/api" "current rotates to most recent"
teardown_test

# Repeat-touch doesn't increment
setup_test "tally_repeat"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api" "feat/oauth"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/web" "main"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api" "feat/oauth"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api" "feat/oauth"
n="$(grep -c "^touched$(printf '\t')" "$TEST_DATA/.tally")"
assert_eq "$n" "2" "repeat touches don't add new entries"
out="$(CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_format_suffix)"
assert_eq "$out" " (+1)" "still +1"
teardown_test

# Atomic-write: concurrent updates never leave a torn file — exactly one
# `current` line, and every line is a well-formed record
setup_test "tally_atomic"
pids=()
for i in $(seq 1 20); do
  CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api-$i" "feat/$i" &
  pids+=("$!")
done
for pid in "${pids[@]}"; do wait "$pid"; done
bad="$(awk -F'\t' '!(($1=="current" && NF==2) || ($1=="touched" && NF==3))' "$TEST_DATA/.tally")"
assert_eq "$bad" "" "no malformed tally lines after concurrent writes"
assert_eq "$(grep -c '^current' "$TEST_DATA/.tally")" "1" "exactly one current line"
if _tabstatus_flasher_can_lock; then
  # A writer that timed out on a busy machine queued its visit. Repeat one
  # visit without contention to merge the queue.
  CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api-20" "feat/20"
  assert_eq "$(grep -c '^touched' "$TEST_DATA/.tally")" "20" "all locked updates persisted"
fi
teardown_test

setup_test "tally_control_delimiters"
repo=$'repo\tname\n'
mkdir -p "$TEST_PROJECT/$repo/.git"
printf 'ref: refs/heads/main\n' > "$TEST_PROJECT/$repo/.git/HEAD"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "$repo" "main"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update '%0A' "main"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "$repo" "main"
title="$(CLAUDE_PLUGIN_DATA="$TEST_DATA" CLAUDE_PROJECT_DIR="$TEST_PROJECT" identity_compose '✅')"
assert_contains "$title" "$repo:main (+1)" "delimiters round-trip without colliding with literal escapes"
teardown_test

setup_test "tally_directory"
mkdir -p "$TEST_DATA/.tally"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api" "main"
assert_eq "$(find "$TEST_DATA/.tally" -mindepth 1 -print)" "" "never move a temp file inside a tally directory"
teardown_test

setup_test "tally_interrupted"
CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api" "main"
fake_bin="$TEST_DATA/fake-bin"
mkdir "$fake_bin"
cat > "$fake_bin/mv" <<'EOF'
#!/usr/bin/env bash
kill -TERM "$PPID"
exit 1
EOF
chmod +x "$fake_bin/mv"
PATH="$fake_bin:$PATH" CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/web" "main"
assert_eq "$(find "$TEST_DATA" -name '.tally.tmp.*' -print)" "" "TERM reclaims the temporary file"
assert_eq "$(grep '^current' "$TEST_DATA/.tally")" $'current\tservices/api' "TERM preserves the previous tally"
teardown_test

if command -v flock >/dev/null 2>&1 || command -v perl >/dev/null 2>&1; then
  setup_test "tally_prune_under_lock"
  (
    export CLAUDE_PLUGIN_DATA="$TEST_DATA"
    tally_update "services/api" "main"
    touch -t 200001010000 "$TEST_DATA/.tally"
    exec 8<"$TEST_DATA"
    _tabstatus_lock_fd 8 1
    _tabstatus_prune_state 8<&-
    assert_file_exists "$TEST_DATA/.tally" "pruning cannot remove a tally while a writer holds its lock"
    exec 8<&-
    _tabstatus_prune_state
    assert_no_file_matching "$TEST_DATA/.tally" "an unlocked expired tally is pruned"
  )
  teardown_test

  setup_test "tally_deferred_contention"
  (
    export CLAUDE_PLUGIN_DATA="$TEST_DATA" TAB_STATUS_SESSION_ID="busy"
    exec 8<"$TEST_DATA"
    _tabstatus_lock_fd 8 1
    # Two distinct visits and a duplicate arrive while the real lock is held.
    tally_update "services/api" "main" 8<&- &
    first=$!
    tally_update "services/api" "main" 8<&- &
    duplicate=$!
    tally_update $'services/tab\tname' "main" 8<&- &
    second=$!
    for pid in "$first" "$duplicate" "$second"; do wait "$pid"; done
    assert_no_file_matching "$TEST_DATA/.tally.busy" "contended visits leave the active tally alone"
    assert_eq "$(find "$TEST_DATA" -name '.tally-pending.busy.*' -print | awk 'END { print NR }')" "3" \
      "each timed-out visit is retained independently"
    exec 8<&-

    TAB_STATUS_SESSION_ID=other tally_update "services/db" "main"
    assert_eq "$(find "$TEST_DATA" -name '.tally-pending.busy.*' -print | awk 'END { print NR }')" "3" \
      "another session cannot consume deferred visits"
    mkdir "$TEST_DATA/.tally.busy"
    tally_update "services/web" "main"
    assert_eq "$(find "$TEST_DATA" -name '.tally-pending.busy.*' -print | awk 'END { print NR }')" "3" \
      "failed publication keeps deferred visits"
    rmdir "$TEST_DATA/.tally.busy"
    tally_update "services/web" "main"
    assert_eq "$(tally_format_suffix)" " (+2)" "queued visits merge once, including encoded names"
    assert_eq "$(grep '^current' "$TEST_DATA/.tally.busy")" $'current\tservices/web' \
      "the successful visit takes precedence over queued history"
    assert_no_file_matching "$TEST_DATA/.tally-pending.busy.*" "committed deltas are removed"
  )
  teardown_test

  setup_test "tally_serialized"
  CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/api" "main" &
  first=$!
  CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_update "services/web" "main" &
  second=$!
  wait "$first" "$second"
  out="$(CLAUDE_PLUGIN_DATA="$TEST_DATA" tally_format_suffix)"
  assert_eq "$out" " (+1)" "overlapping updates preserve both repositories with a lock"
  teardown_test
fi

echo "test_tally: OK"
