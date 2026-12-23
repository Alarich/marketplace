#!/usr/bin/env bash
# Enforce bash hygiene rules on lib/identity.sh.
# Pure-bash + awk — no python or other interpreters required (works on
# minimal CI images where only bash/coreutils are available).
set -euo pipefail
TESTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../lib/assert.sh
source "$TESTS_DIR/lib/assert.sh"

LIB="${1:-$(cd "$TESTS_DIR/../../tab-status" && pwd)/scripts/lib/identity.sh}"
assert_file_exists "$LIB" "lib/identity.sh"

# (a) No `set -e` / `set -u` / `set -o pipefail` outside comments.
if grep -E '^[^#]*set[[:space:]]+(-e|-u|-o[[:space:]]+pipefail|-eu|-euo)' "$LIB" >/dev/null; then
  echo "FAIL: lib/identity.sh enables set -e/-u/-o pipefail outside comments"
  grep -nE '^[^#]*set[[:space:]]+(-e|-u|-o[[:space:]]+pipefail|-eu|-euo)' "$LIB"
  exit 1
fi

# (b) No statements at the top level outside a function definition.
# (c) Assignments within a function must follow a local declaration.
# Function delimiters start in column one. Indented compound commands and
# braces or parentheses in parameter expansions and regexes do not affect scope.
bash -n "$LIB"
awk '
  # Quoted whitespace belongs to the initializer and cannot begin a name.
  function declaration_words(text,    out, quote, i, c, sq) {
    sq = sprintf("%c", 39)
    for (i = 1; i <= length(text); i++) {
      c = substr(text, i, 1)
      if (c == "\\" && quote != sq) {
        out = out "_"
        i++
      } else if (quote != "") {
        if (c == quote) quote = ""
      } else if (c == sq || c == "\"") {
        quote = c
      } else {
        out = out c
      }
    }
    return out
  }
  {
    stripped = $0
    gsub(/^[ \t]+|[ \t]+$/, "", stripped)
    if (stripped == "" || stripped ~ /^#/) next

    if (opening && $0 ~ /^[{(][ \t]*(#.*)?$/) {
      closing = substr($0, 1, 1) == "{" ? "}" : ")"
      opening = 0
      next
    }

    if (!closing) {
      signature = $0
      if (!opening && (sub(/^[A-Za-z_][A-Za-z0-9_]*[ \t]*\(\)[ \t]*/, "", signature) || \
                       sub(/^function[ \t]+[A-Za-z_][A-Za-z0-9_]*[ \t]*(\(\)[ \t]*)?/, "", signature))) {
        if (signature ~ /^($|#)/) {
          opening = 1
          delete locals
          next
        }
        if (signature ~ /^[{(][ \t]*(#.*)?$/) {
          closing = substr(signature, 1, 1) == "{" ? "}" : ")"
          delete locals
          next
        }
      }
      printf("FAIL: line %d: top-level statement outside function: %s\n", NR, $0) > "/dev/stderr"
      bad = 1
      next
    }

    if (substr($0, 1, 1) == closing && substr($0, 2) ~ /^[ \t]*(2>\/dev\/null[ \t]*)?(#.*)?$/) {
      closing = ""
      next
    }

    if (stripped ~ /^local[ \t]/) {
      decl = stripped
      sub(/^local[ \t]+/, "", decl)
      n = split(declaration_words(decl), parts, /[ \t]+/)
      for (i = 1; i <= n; i++) {
        name = parts[i]
        sub(/=.*$/, "", name)
        if (name ~ /^[A-Za-z_][A-Za-z0-9_]*$/) locals[name] = 1
      }
    } else if (stripped ~ /^export[ \t]+/) {
      sub(/^export[ \t]+/, "", stripped)
      n = split(declaration_words(stripped), parts, /[ \t]+/)
      for (i = 1; i <= n; i++) {
        if (match(parts[i], /^[A-Za-z_][A-Za-z0-9_]*[+]?=/)) {
          name = substr(parts[i], 1, RLENGTH - 1)
          sub(/\+$/, "", name)
          if (!(name in locals)) {
            printf("FAIL: line %d: export assigns non-local %s\n", NR, name) > "/dev/stderr"
            bad = 1
          }
        }
      }
    } else if (stripped ~ /^IFS=[ \t]+read[ \t]/) {
      # This assignment affects only the read builtin.
      next
    } else if (match(stripped, /^[A-Za-z_][A-Za-z0-9_]*[+]?=/)) {
      var_name = substr(stripped, 1, RLENGTH - 1)
      sub(/\+$/, "", var_name)
      if (!(var_name in locals)) {
        printf("FAIL: line %d: non-local assignment to %s in function: %s\n", NR, var_name, $0) > "/dev/stderr"
        bad = 1
      }
    }
  }
  END {
    if (opening || closing) {
      print "FAIL: function delimiters must start in column one" > "/dev/stderr"
      bad = 1
    }
    exit (bad ? 1 : 0)
  }
' "$LIB" || exit 1

if [[ $# == 0 ]]; then
  probe="$(mktemp)"
  trap 'rm -f "$probe"' EXIT
  cat > "$probe" <<'EOF'
fixture() {
  local label="one shadow two"
  shadow=global
}
EOF
  if bash "$0" "$probe" >/dev/null 2>&1; then
    echo "FAIL: a quoted local value hid a global assignment"
    exit 1
  fi
  cat > "$probe" <<'EOF'
fixture() {
  local allowed
  export allowed="one two" shadow=global
}
EOF
  if bash "$0" "$probe" >/dev/null 2>&1; then
    echo "FAIL: an export hid a global assignment"
    exit 1
  fi
fi

echo "test_lib_hygiene: OK"
