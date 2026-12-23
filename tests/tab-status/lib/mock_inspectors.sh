# shellcheck shell=bash
# Mock inspectors for discovery unit tests.
#
# Builds a fake `ps`, a fake `stat`, and a fake `/proc/<pid>/stat` layout
# in a per-test temp dir. Tests set TAB_STATUS_PS_CMD / TAB_STATUS_STAT_CMD /
# TAB_STATUS_PROC_DIR to point identity.sh's discovery code at the fakes.
#
# Usage in a test:
#   source "$TESTS_DIR/lib/mock_inspectors.sh"
#   mock_root="$(mock_setup)"
#   mock_ps_add 12345 pts/3   54321 bash
#   mock_ps_add 54321 pts/3   1     login
#   mock_proc_stat 12345 "(bash) S 54321 12345 12345 34819 ..."
#   # then run:
#   TAB_STATUS_PS_CMD="$mock_root/ps" \
#   TAB_STATUS_STAT_CMD="$mock_root/stat" \
#   TAB_STATUS_PROC_DIR="$mock_root/proc" \
#     <command-under-test>
#
# mock_setup creates a fresh root each call. teardown is handled by the
# test's outer teardown_test (mock_root lives under TEST_TMP).

# mock_setup
# Creates a mock root directory and emits its path on stdout.
mock_setup() {
  local root="${TEST_TMP:-$(mktemp -d)}/mock"
  mkdir -p "$root/proc"
  # Initialise empty ps/stat scripts. Tests append lines via mock_ps_add etc.
  : > "$root/ps_db"
  : > "$root/stat_db"

  # Fake ps: reads ps_db for canned "pid tty next_ppid comm" rows.
  cat > "$root/ps" <<'PS'
#!/usr/bin/env bash
# Mock ps. Require separate format arguments and tab-delimited columns.
[[ "$#" == 8 && "$1 $2 $3 $4 $5 $6 $7" == '-o tty= -o ppid= -o comm= -p' ]] || exit 1
db="$(dirname "$0")/ps_db"
target=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -p) target="$2"; shift 2 ;;
    *)  shift ;;
  esac
done
[[ -z "$target" || ! -f "$db" ]] && exit 0
awk -v pid="$target" '$1 == pid {
  printf "  %s\t%s\t", $2, $3
  for (i=4; i<=NF; i++) printf "%s%s", $i, (i==NF ? "\n" : " ")
}' "$db"
PS
  chmod +x "$root/ps"

  # Fake stat: reads stat_db for canned `%t %T` per path.
  cat > "$root/stat" <<'STAT'
#!/usr/bin/env bash
# Mock stat. Supports `stat -L -c '%t %T' <path>` and owner inspection.
db="$(dirname "$0")/stat_db"
fmt=""
path=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -c|-f) fmt="$2"; shift 2 ;;
    --) shift; continue ;;
    -*) shift ;;
    *)  path="$1"; shift ;;
  esac
done
[[ -z "$path" || ! -f "$db" ]] && exit 1
case "$fmt" in
  '%t %T') awk -v p="$path" '$1 == p { print $2, $3; exit }' "$db" ;;
  '%u') awk -v p="$path" '$1 == p { print ($4 ? $4 : 0); exit }' "$db" ;;
  *)    exit 1 ;;
esac
STAT
  chmod +x "$root/stat"

  printf '%s' "$root"
}

# mock_ps_add <pid> <tty> <next_ppid> <comm...>
# Appends a row to the mock ps_db. comm may contain spaces (joined verbatim).
mock_ps_add() {
  local pid="$1" tty="$2" next_ppid="$3"
  shift 3
  local comm="$*"
  printf '%s %s %s %s\n' "$pid" "$tty" "$next_ppid" "$comm" >> "$mock_root/ps_db"
}

# mock_stat_add <path> <major-hex> <minor-hex>
# Appends a stat_db row. Major/minor are hex strings (like real stat -c '%t').
mock_stat_add() {
  local path="$1" major_hex="$2" minor_hex="$3"
  printf '%s %s %s\n' "$path" "$major_hex" "$minor_hex" >> "$mock_root/stat_db"
}

# mock_proc_stat <pid> <stat-content>
# Writes a fake /proc/<pid>/stat file with the given content (no newline added).
mock_proc_stat() {
  local pid="$1" content="$2"
  mkdir -p "$mock_root/proc/$pid"
  printf '%s' "$content" > "$mock_root/proc/$pid/stat"
}
