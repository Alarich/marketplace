#!/usr/bin/env bash
# claude-wrangler.sh — PreToolUse hook that keeps Claude on the rails.
#
# Rules (mode-gated = bypassed when permission_mode is auto/bypassPermissions):
#   1   pipes/chains/semicolons                          mode-gated
#   2   $()/backticks in `git commit`                    mode-gated
#   3a  shell-by-name with -c (bash -c, sh -c, …)        mode-gated
#   3b  eval                                             always-on
#   4   review-process wording in commit messages        always-on
#
# Heredoc bodies are literal data and skipped, EXCEPT rule 4 reads, from
# raw $COMMAND, the body of a heredoc opened on a `git commit` line (the
# `-F-` body IS the message). Only
# the body lines are dropped (unquoted `<<`, not `<<<`, through the
# terminator); the rest of the `<<` line and lines after the terminator
# are checked. Quote-aware checks ignore operators inside "…"/'…' and
# backslash-escaped characters (lexical approximation, not a shell
# parser). The heredoc and segment lexers also honour `$'…'` and treat
# an unquoted `#` starting a word as a comment;
# rule 1 does not, so `ls # a | b` still denies. Rule 1 treats an
# unquoted newline as a separator.
#
# Rule 3 checks the command word of EVERY simple command: the line is
# split on unquoted `;` `|` `&` `(` `)` and newline, and each segment's
# word is the de-quoted first word after leading blanks, NAME=value
# assignments, redirections, reserved words (`!`, `{`, `then`, `do`, …) and
# wrappers with their options (`env`, `command`, `builtin`, `time`, `exec`,
# `nohup`, `nice`, `timeout`, `sudo`), so `FOO=1 eval …`, `true && eval …`,
# `( eval … )`, `env -i X=1 eval …`, `command eval …` and `"eval" …` hit it.
#
# Known gaps (lexical, not a shell): other wrappers are not skipped
# (`stdbuf`, `setsid`, `xargs`); backtick substitution is not split into
# commands, and `$(eval …)` in an argument is seen only when the line
# already takes the slow path; `bash -c 'eval x'` passes in auto mode (3a
# is mode-gated and the quoted string is data); a heredoc fed to an
# interpreter (`bash <<EOF`) runs its body unchecked; anything
# resolved at run time (`$X`, `$'\x65…'` escapes, aliases, functions) is
# not seen.
#
# Without jq the hook fails open and logs why to stderr.
set -euo pipefail

if ! command -v jq >/dev/null 2>&1; then
  echo "wrangler: jq not found on PATH; all rules disabled (fail-open)" >&2
  exit 0
fi

# Read one complete JSON object directly from stdin. Emit only a known mode
# label and a one-line absolute working directory (or an empty line) above the
# decoded command, and append a sentinel to preserve the command's trailing
# newlines through Bash command substitution.
# Clear inherited export attributes before assigning the command or its copies.
unset joined COMMAND COMMAND_LINE segs seg rest FIRST_WORD dq word CMD_WORD CMD_REST SEG_WORDS
unset CHECK_LINE commit_text command_lower content content_lower
joined=$(exec jq -e -s --join-output '
  select(length == 1) | .[0] | objects
  | (.tool_input | objects | .command | strings | select(index("\u0000") == null)) as $command
  | (if .permission_mode == "auto" then "auto"
     elif .permission_mode == "bypassPermissions" then "bypassPermissions"
     else "default" end), "\n",
    (.cwd | if type == "string" and startswith("/") and index("\n") == null
       and index("\u0000") == null then . else "" end), "\n", $command, "."
' 2>/dev/null) || exit 0
PERMISSION_MODE="${joined%%$'\n'*}"
joined="${joined#*$'\n'}"
EVENT_CWD="${joined%%$'\n'*}"
COMMAND="${joined#*$'\n'}"
COMMAND="${COMMAND%.}"
unset joined
[[ -n "$COMMAND" ]] || exit 0

# Both lexers are awk programs run with LC_ALL=C: one fork, and byte-wise
# substr() keeps them linear. Bash slicing is O(n) per step under UTF-8,
# so a char loop in bash went quadratic (a 47 KB quoted line took ~12 s,
# past the hook timeout, which lets the call through). The single quote
# arrives as -v sq so the programs can live in single-quoted strings.

# Heredoc lexer: print the command with heredoc BODY lines removed. Only
# an unquoted `<<` that is not a `<<<` here-string opens a heredoc; the
# rest of its line stays, the body starts after the next unquoted newline
# and runs through the terminator line (delimiter de-quoted, `<<-` strips
# leading tabs, several heredocs on one line are consumed in order), and
# lines after the terminator stay too. Unterminated → body runs to the end.
# A `#` starting an unquoted word ends the scan of its line, `$'…'` honours
# `\'`, and a trailing `\` continues the line (the body starts after the
# continued logical line). `"$(` starts fresh shell text up to its `)`, so
# `"$(cat <<EOF` opens a heredoc, and so does `$(` inside `((` arithmetic
# (par counts parentheses, ar is the count where arithmetic opened, and the
# up arrays hold the enclosing state). `EOF)` also ends a body there. With
# -v bodies=1, output records pairing each body with its opening line,
# marking the redirection with byte 0x1D (0x1C first when it is inside a
# quoted `$(…)`).
# shellcheck disable=SC2016
HEREDOC_AWK='
function delim_word(   d, j, seg, c) {
  d = ""
  while (i <= n) {
    c = substr(line, i, 1)
    if (index(" \t;|&()<>", c)) break
    if (c == "$" && index(sq "\"", substr(line, i + 1, 1))) { i++; continue }
    if (c == sq) {
      j = i + 1
      while (j <= n && substr(line, j, 1) != sq) j++
      d = d substr(line, i + 1, j - i - 1); i = j + 1
    } else if (c == "\"") {
      j = i + 1
      while (j <= n && substr(line, j, 1) != "\"") { if (substr(line, j, 1) == "\\") j++; j++ }
      seg = substr(line, i + 1, j - i - 1); gsub(/\\/, "", seg)
      d = d seg; i = j + 1
    } else if (c == "\\") {
      d = d substr(line, i + 1, 1); i += 2
    } else {
      j = i
      while (j <= n && !index(" \t;|&()<>\\\"" sq, substr(line, j, 1))) j++
      d = d substr(line, i, j - i); i = j
    }
  }
  return d
}
function enter() { up[++lv] = par; upar[lv] = ar; upq[lv] = q; par = ar = st = 0; q = "" }
{
  line = $0
  if (body) {
    if (tabs[k]) sub(/^\t+/, "", line)
    if (bodies && !begun) {
      printf "%s%s\035%s\036", substr(ol, 1, at[k] - 1), (inq[k] ? "\034" : ""), substr(ol, at[k])
      begun = 1
    }
    closed = (par && term[k] != "" && index(line, term[k] ")") == 1)
    if (closed) { line = substr(line, length(term[k]) + 1); k = nt }
    if (closed || line == term[k]) {
      if (bodies) printf "\036"
      if (++k > nt) { body = 0; nt = 0 }
      begun = 0
    } else if (bodies) print $0
    if (!closed) next
    $0 = line
  }
  n = length(line); i = 1
  if (!cont && q == "") { st = 0; if (!lv) ol = "" }
  ol = ol line "\n"
  cont = 0
  while (i <= n) {
    c = substr(line, i, 1)
    if (q != "") {
      if (c == "\\" && q != sq) i++
      else if (q == "\"" && substr(line, i, 2) == "$(") enter()
      else if (c == q || (q == "ansi" && c == sq)) q = ""
      i++; continue
    }
    if (c == "\\") { if (i == n) cont = 1; else st = 1; i += 2; continue }
    if (c == "#" && !st) break
    if (c == "$" && substr(line, i + 1, 1) == sq) { q = "ansi"; st = 1; i += 2; continue }
    if (c == sq || c == "\"") { q = c; st = 1; i++; continue }
    if (substr(line, i, 3) == "<<<") { i += 3; st = 0; continue }
    if (ar && substr(line, i, 2) == "$(" && substr(line, i + 2, 1) != "(") { enter(); i++; continue }
    if (c == "(") {
      par++
      if (!ar && substr(line, i + 1, 1) == "(") ar = par
    } else if (c == ")" && par) {
      if (par == ar) ar = 0
      if (--par == 0 && lv) { par = up[lv]; ar = upar[lv]; q = upq[lv--]; st = 1; i++; continue }
    }
    if (!ar && substr(line, i, 2) == "<<") {
      opening = length(ol) - n - 1 + i
      i += 2; t = 0; st = 0
      if (substr(line, i, 1) == "-") { t = 1; i++ }
      while (i <= n && index(" \t", substr(line, i, 1))) i++
      word_start = i
      d = delim_word()
      if (i > word_start) { term[++nt] = d; tabs[nt] = t; at[nt] = opening; inq[nt] = lv }
      continue
    }
    st = !index(" \t;|&(<>", c)
    i++
  }
  if (!bodies) print
  if (q == "" && !cont && nt > 0) { body = 1; k = 1; begun = 0 }
}
END { if (bodies && begun) printf "\036" }'

# Only commands carrying `<<` pay for the heredoc lexer.
if [[ "$COMMAND" == *'<<'* ]]; then
  COMMAND_LINE=$(LC_ALL=C exec awk -v sq="'" "$HEREDOC_AWK" <<< "$COMMAND")
else
  COMMAND_LINE="$COMMAND"
fi
# Quote characters stripped from a word to read it as the shell would.
QUOTE_CHARS='[\\"'"'"']'  # \ " ' (in a variable for bash 3.2 pattern quirks)

# Segment lexer: print the command with every unquoted command separator
# (`;`, `|`, `&`, `(`, `)`, newline) replaced by \036, everything else raw
# (quotes kept for the resolver). Quotes and `$'…'` (honouring `\'`) are
# tracked, a `#` starting a word drops the rest of the line, and
# backslash-newline joins.
# `&`/`|` inside a redirection (`2>&1`, `&>f`, `>|f`) is not a separator.
# shellcheck disable=SC2016
SEG_AWK='
{
  line = $0; n = length(line); i = 1
  if (NR > 1) { if (cont) cont = 0; else if (q != "") out = out "\n"; else { out = out "\036"; st = 0 } }
  while (i <= n) {
    c = substr(line, i, 1)
    if (c == "\\" && q != sq) {
      if (i == n) { cont = 1; i++; continue }
      out = out substr(line, i, 2); st = 1; i += 2; continue
    }
    if (q != "") {
      if (c == q || (q == "ansi" && c == sq)) q = ""
      out = out c; i++; continue
    }
    if (c == "#" && !st) break
    if (c == "$" && substr(line, i + 1, 1) == sq) { q = "ansi"; st = 1; out = out c sq; i += 2; continue }
    if (c == sq || c == "\"") q = c
    p = substr(line, i - 1, 1)
    if (index(";|&()", c) && !(c == "&" && (index("<>", p) || substr(line, i + 1, 1) == ">")) && !(c == "|" && p == ">")) {
      if (c == "(" && p == "$") out = out c
      out = out "\036"; st = (c == ")"); i++; continue
    }
    st = !index(" \t", c); out = out c; i++
  }
}
END { printf "%s", out }'

# resolve_cmd <segment> — set CMD_WORD to the command word of one simple
# command and CMD_REST to the text after it. Skips leading blanks, NAME=value
# assignments (value may be "…"/'…' quoted or hold `\x` escapes), reserved
# words that precede a command (`!`, `{`, `}`, `if`, `then`, `do`, …),
# redirections (`2>/dev/null`, `> f`) and wrapper words with
# their options: `env`, `command`, `builtin`, `time`, `exec`, `nohup`,
# `nice`, `timeout`, `sudo`. After `env`, option words are skipped along with the operand of
# -u/-C/-P/-L/-U (attached, or the next word) and --unset/--chdir; for
# -S/--split-string the string itself is parsed as the command line (one
# leading quote dropped). Operand-taking wrapper options (clusters too,
# e.g. `exec -ca NAME`): `exec -a`, `nice -n`/`--adjustment`, `time -f/-o`/
# `--format`/`--output`, `timeout -s/-k`/`--signal`/`--kill-after` (then
# its DURATION operand), `sudo -u/-g/-C/-D/-h/-p/-r/-t/-U/-R/-T` and their long
# forms. `command -v/-V` is a lookup, not a run, so
# it resolves to `command`. `--` ends wrapper options. Each word is
# classified de-quoted (`"eval"`, `\eval`, `e''val` → eval). Regexes in
# variables for bash 3.2 literal-regex quirks.
assign_re='^[A-Za-z_][A-Za-z0-9_]*\+?=("([^"\\]|\\.)*"|'"'"'[^'"'"']*'"'"'|\\.|[^[:space:]"'"'"'\\]+)*([[:space:]]+|$)'
operand_re='^("([^"\\]|\\.)*"|'"'"'[^'"'"']*'"'"'|\\.|[^[:space:]"'"'"'\\]+)+'
redir_re='^[0-9]*(&?>>?|<|<>|>&|<&|>\|)'
resolve_cmd() {
  rest="$1"
  wrapper=""
  skip_operand=0
  while :; do
    rest="${rest#"${rest%%[![:space:]]*}"}"
    if (( skip_operand )); then
      skip_operand=0
      [[ "$rest" =~ $operand_re ]] && rest="${rest:${#BASH_REMATCH[0]}}"
      continue
    fi
    if [[ "$rest" =~ $assign_re ]]; then
      rest="${rest:${#BASH_REMATCH[0]}}"
      continue
    fi
    FIRST_WORD="${rest%%[[:space:]]*}"
    dq="${FIRST_WORD//\$[\"\']/}"
    dq="${dq//$QUOTE_CHARS/}"
    word="${dq##*/}"
    split_at=-1
    if [[ -n "$wrapper" && "$dq" == -* ]]; then
      # Options are matched de-quoted (`'-u'` is -u); offsets into $rest
      # use the raw FIRST_WORD. An -S split point is the char after the
      # first S in the raw word (only option letters precede it).
      case "$wrapper:$dq" in
        timeout:--) ;;
        *:--) wrapper="" ;;
        command:--*) ;;
        command:*[vV]*) word='command'; break ;;
        env:--unset|env:--chdir|nice:--adjustment|time:--format|time:--output|\
        timeout:--signal|timeout:--kill-after|sudo:--user|sudo:--group|\
        sudo:--close-from|sudo:--chdir|sudo:--host|sudo:--prompt|sudo:--role|\
        sudo:--type|sudo:--other-user|sudo:--chroot|\
        sudo:--command-timeout) skip_operand=1 ;;
        env:--split-string) split_at=${#FIRST_WORD} ;;
        env:--split-string=*)
          tail="${FIRST_WORD#*=}"; split_at=$(( ${#FIRST_WORD} - ${#tail} )) ;;
        *:--*) ;;
        *)
          # Short cluster: stop at the first operand-taking letter; the
          # operand is attached, or the next word when the letter is last.
          case "$wrapper" in
            env) op_letters='uCPLU' ;; exec) op_letters='a' ;;
            nice) op_letters='n' ;; time) op_letters='fo' ;;
            timeout) op_letters='sk' ;; sudo) op_letters='ugCDhprtURT' ;;
            *) op_letters='' ;;
          esac
          i=1
          while (( i < ${#dq} )); do
            c="${dq:i:1}"
            if [[ "$wrapper$c" == envS ]]; then
              tail="${FIRST_WORD#*S}"; split_at=$(( ${#FIRST_WORD} - ${#tail} )); break
            fi
            if [[ -n "$op_letters" && "$op_letters" == *"$c"* ]]; then
              (( i + 1 == ${#dq} )) && skip_operand=1
              break
            fi
            i=$((i + 1))
          done ;;
      esac
    elif [[ "$wrapper" == timeout ]]; then
      wrapper=""  # The DURATION operand; the command follows.
    elif [[ -z "$wrapper" && "$FIRST_WORD" =~ $redir_re ]]; then
      # `2>/dev/null` is one word; a bare `>` / `2>` takes the next as target.
      [[ "$FIRST_WORD" == "${BASH_REMATCH[0]}" ]] && skip_operand=1
    else
      # Reserved words are matched as data here, not used as syntax.
      # shellcheck disable=SC1010
      case "$word" in
        env|command|builtin|time|exec|nohup|nice|timeout|sudo) wrapper="$word" ;;
        '!'|'{'|'}'|if|then|do|else|elif|while|until)
          [[ -z "$wrapper" && "$FIRST_WORD" == "$word" ]] || break ;;
        *) break ;;
      esac
    fi
    if (( split_at >= 0 )); then
      rest="${rest:split_at}"
      rest="${rest#"${rest%%[![:space:]]*}"}"
      case "$rest" in \'*|\"*) rest="${rest:1}" ;; esac
    else
      rest="${rest:${#FIRST_WORD}}"
    fi
  done
  CMD_WORD="$word"
  CMD_REST="${rest#"$FIRST_WORD"}"
}

shell_uses_inline_command() {
  local options="$1" raw option letters redirection skip=0
  while :; do
    options="${options#"${options%%[![:space:]]*}"}"
    if [[ "$options" =~ $redir_re ]]; then
      redirection="${BASH_REMATCH[0]}"
      options="${options#"$redirection"}"
      options="${options#"${options%%[![:space:]]*}"}"
      [[ "$options" =~ $operand_re ]] || return 1
      options="${options#"${BASH_REMATCH[0]}"}"
      continue
    fi
    [[ "$options" =~ $operand_re ]] || return 1
    raw="${BASH_REMATCH[0]}"
    options="${options#"$raw"}"
    if (( skip )); then skip=$((skip - 1)); continue; fi
    option="${raw//\$[\"\']/}"
    option="${option//$QUOTE_CHARS/}"
    case "$option" in
      --|-|+) return 1 ;;
      --rcfile|--init-file) skip=1 ;;
      -c) return 0 ;;
      --*|-*|+*)
        case "$raw" in -c\'*|-c\"*) return 0 ;; esac
        [[ "$option" != --* ]] || continue
        # `c` may stand anywhere in a cluster. With `n` the shell only parses.
        [[ "$option" =~ ^-[aBefhiklmnprtuvxDoO]*c$ ||
           "$option" =~ ^-[aBefhiklmprstuvxDoO]*c[aBefhiklmprstuvxDoO]*$ ]] && return 0
        # Each o or O takes one of the following words.
        letters="${option//[!oO]/}"
        skip=${#letters} ;;
      *) return 1 ;;
    esac
  done
}

# Resolve every simple command. Only a line holding a separator byte pays
# for the segment lexer. SEG_WORDS collects the command words (space-
# padded) for rule 3b; SHELL_C is set when a
# shell-by-name segment carries -c (rule 3a).
if [[ "$COMMAND_LINE" == *[';|&()']* || "$COMMAND_LINE" == *$'\n'* ]]; then
  segs=$(LC_ALL=C exec awk -v sq="'" "$SEG_AWK" <<< "$COMMAND_LINE")
else
  segs="$COMMAND_LINE"
fi
SEG_WORDS=" "
SHELL_C=0
# Bash 3.2 repeatedly scans large segments when stripping a wildcard
# prefix through the separator. Read each delimited segment directly.
while IFS= read -r -d $'\036' seg; do
  resolve_cmd "$seg"
  if [[ -n "$CMD_WORD" ]]; then
    SEG_WORDS="$SEG_WORDS$CMD_WORD "
    case "$CMD_WORD" in
      bash|sh|dash|ash|zsh|ksh|mksh|yash)
        shell_uses_inline_command "$CMD_REST" && SHELL_C=1 ;;
    esac
  fi
done <<< "$segs"$'\036'

# Cap bytes read from a `-F <path>` file (the `[[ -f ]]` guard is the
# primary defense; this is belt-and-suspenders).
COMMIT_MSG_MAX_BYTES=1048576

# Resolve <config home>/wrangler/config.json the same way as lib/aidt_paths.py.
wrangler_config_path() {
  local raw="" base="" home="${HOME:-}"
  [[ -n "$home" ]] || return 1
  raw="${AI_DEV_TOOLS_CONFIG_HOME:-}"
  case "$raw" in
    \~) raw="$home" ;;
    \~/*) raw="$home/${raw#??}" ;;
  esac
  case "$raw" in /*) printf -v "$1" '%s/wrangler/config.json' "$raw"; return 0 ;; esac
  base="${XDG_CONFIG_HOME:-}"
  case "$base" in
    \~) base="$home" ;;
    \~/*) base="$home/${base#??}" ;;
  esac
  case "$base" in
    /*) printf -v "$1" '%s/ai-dev-tools/wrangler/config.json' "$base" ;;
    *) printf -v "$1" '%s/.config/ai-dev-tools/wrangler/config.json' "$home" ;;
  esac
}

# Read enforce_in_auto from config.json when present; warn on unknown keys.
wrangler_config_enforce_in_auto() {
  local cfg="" parsed="" unknown="" key
  wrangler_config_path cfg || return 1
  [[ -f "$cfg" ]] || return 1
  # Match the raw value stream seen by Bash command substitution, including
  # strings, multiple JSON values, discarded NULs and trailing newlines.
  parsed=$(exec jq -rs '
    (map(if type == "object" then (.enforce_in_auto // false) else false end | tostring)
      | join("\n") | gsub("\u0000"; "") | sub("\n+\\z"; "") | . == "true"),
    (.[] | objects | (keys - ["enforce_in_auto"])[])
  ' "$cfg" 2>/dev/null) || return 1
  unknown=""
  [[ "$parsed" != *$'\n'* ]] || unknown="${parsed#*$'\n'}"
  if [[ -n "$unknown" ]]; then
    while IFS= read -r key; do
      [[ -n "$key" ]] && printf "wrangler: warning: unknown config key '%s' ignored\n" "$key" >&2
    done <<< "$unknown"
  fi
  [[ "${parsed%%$'\n'*}" == "true" ]]
}

# Mode-gate flag for rules 1, 2, 3a. Computed once to avoid drift.
# WRANGLER_ENFORCE_IN_AUTO overrides <config home>/wrangler/config.json.
MODE_ENFORCE=1
case "$PERMISSION_MODE" in
  bypassPermissions) MODE_ENFORCE=0 ;;
  auto)
    if [[ -n "${WRANGLER_ENFORCE_IN_AUTO:-}" ]]; then
      [[ "$WRANGLER_ENFORCE_IN_AUTO" == "1" ]] || MODE_ENFORCE=0
    elif ! wrangler_config_enforce_in_auto; then
      MODE_ENFORCE=0
    fi
    ;;
esac

# Mask quotes, escaped characters and clobber redirection (`>|`) with a
# left-to-right alternation. Fold newlines to \036 so quoted spans can cross
# lines. After masking, turn the remaining \036 bytes into semicolons.
QUOTE_RE='s/"([^"\\]|\\.)*"|\$'"'"'([^'"'"'\\]|\\.)*'"'"'|'"'"'[^'"'"']*'"'"'|\\.|>\|/x/g'

# Reasons are fixed messages and may contain quotes, backslashes and newlines.
deny_use_tool() {
  local reason="$1"
  reason="${reason//\\/\\\\}"
  reason="${reason//\"/\\\"}"
  reason="${reason//$'\n'/\\n}"
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}\n' "$reason"
  exit 0
}

# Rule 3a — shell-by-name with -c. Mode-gated. `bash --version` (no -c) is
# allowed.
if (( MODE_ENFORCE && SHELL_C )); then
  deny_use_tool "Do not invoke shells with -c (e.g. bash -c '...', sh -c '...'). The Bash tool already runs in a shell — put the command directly. For commands that legitimately need pipes/chains, extract them into a script."
fi

# Rule 3b — eval. Always-on, never mode-gated.
if [[ "$SEG_WORDS" == *" eval "* ]]; then
  deny_use_tool "Do not use eval. Put the command directly in the Bash tool call. If you need dynamic composition, extract it into a script."
fi

# Rule 1 — pipes/chains/semicolons. Mode-gated.
if (( MODE_ENFORCE )) && [[ "$COMMAND_LINE" == *['|&;']* || "$COMMAND_LINE" == *$'\n'* ]]; then
  # Strip quoted substrings (unquoted newlines become `;`), drop trailing
  # blanks/`;` (they separate nothing), then a single trailing `| head` /
  # `| tail` (allowed truncation), then the `&` of redirections and one that
  # ends the line (it runs a single command in the background). Any operator left, spaced or not, denies.
  # Keep the newline fold linear even for large multiline input on Bash 3.2.
  CHECK_LINE=$(printf '%s' "$COMMAND_LINE" | tr '\n' '\036' |
    sed -E -e "$QUOTE_RE" -e $'y/\036/;/' \
      -e 's/[[:space:];]+$//; s/[[:space:]]*\|[[:space:]]*(head|tail)([[:space:]][^|;&]*)?$//' \
      -e 's/[<>]&//g; s/&>//g; s/[[:space:]]*&$//')

  if [[ "$CHECK_LINE" == *'|'* || "$CHECK_LINE" == *'&'* || "$CHECK_LINE" == *';'* ]]; then
    deny_use_tool "Do not use pipes (|), chains (&&, ||, &), or semicolons (;). Each command gets its own Bash call. Use Grep/Glob/Read tools for searching and reading, and jq with a file path in the project directory for JSON processing.

Allowed pipes: a single trailing \`| head\` or \`| tail\` for output truncation."
  fi
fi

# Rule 4 — review-process wording in commit messages. Always-on. Each entry
# is a POSIX ERE matched against whole words in the lowercased message;
# the first match
# names the label. Only phrases that describe the review workflow rather
# than a change are listed, so "Fix comments in parser" or "Add review
# feedback form" pass. The labels array is index-aligned.
if [[ "$SEG_WORDS" == *" git "* ]]; then
  W='(^|[^[:alnum:]_])'
  E='([^[:alnum:]_]|$)'
  COMMIT_MSG_BLACKLIST_REGEX=(
    "${W}address(es|ed|ing)?[[:blank:]]+(the[[:blank:]]+)?reviews?${E}"
    "${W}address(es|ed|ing)?[[:blank:]]+(the[[:blank:]]+)?(review[[:blank:]]+)?comments${E}"
    "${W}address(es|ed|ing)?[[:blank:]]+(copilot|the[[:blank:]]+bot)${E}"
    "${W}per[[:blank:]]+reviews?${E}"
    "${W}appl(y|ies|ied|ying)[[:blank:]]+reviews?${E}"
    "${W}respond(s|ed|ing)?[[:blank:]]+to[[:blank:]]+reviews?${E}"
    "${W}clean[[:blank:]-]?up[[:blank:]]+after[[:blank:]]+reviews?${E}"
  )
  COMMIT_MSG_BLACKLIST_REGEX_LABELS=(
    'address review'
    'address comments'
    'address <bot>'
    'per review'
    'apply review'
    'respond to review'
    'cleanup after review'
  )

  # scan_blacklist <lowercased-text> — print the matched label (empty on
  # no match): the entries above, then "round N" alongside review/feedback.
  scan_blacklist() {
    local text="$1"
    local i=0
    while (( i < ${#COMMIT_MSG_BLACKLIST_REGEX[@]} )); do
      if [[ "$text" =~ ${COMMIT_MSG_BLACKLIST_REGEX[$i]} ]]; then
        printf '%s' "${COMMIT_MSG_BLACKLIST_REGEX_LABELS[$i]}"
        return
      fi
      i=$((i + 1))
    done
    if [[ "$text" =~ ${W}round[[:space:]]+[0-9]+${E} ]] && [[ "$text" =~ ${W}(reviews?|feedback)${E} ]]; then
      printf 'review round N'
      return
    fi
  }

  # Read shell words without evaluating substitutions. Redirects are
  # handled separately from words, even when adjacent to an argument.
  git_token_re='^("([^"\\]|\\.)*"|'"'"'[^'"'"']*'"'"'|\\.|[^[:space:]"'"'"'\\<>])+'
  git_part_re='^("([^"\\]|\\.)*"|'"'"'[^'"'"']*'"'"'|\\.|[^"'"'"'\\]+)'
  git_redirect_re='^[0-9]*(<<<|<<-?|>>|<>|>&|<&|>\||>|<)'
  short_message_re='^-[aioqsvnup]*([mF])(.*)$'

  next_git_arg() {
    git_args="${git_args#"${git_args%%[![:space:]]*}"}"
    [[ "$git_args" =~ $git_token_re ]] || return 1
    local raw="${BASH_REMATCH[0]}" part tilde=0
    [[ "$raw" != \~/* || -z "${HOME:-}" ]] || tilde=1
    git_args="${git_args#"$raw"}"
    git_arg=""
    while [[ "$raw" =~ $git_part_re ]]; do
      part="${BASH_REMATCH[0]}"
      raw="${raw#"$part"}"
      case "$part" in
        \'*\'|\"*\") part="${part:1:${#part}-2}" ;;
        \\*) part="${part:1}" ;;
      esac
      git_arg="$git_arg$part"
    done
    (( ! tilde )) || git_arg="$HOME${git_arg#\~}"
  }

  # tidy_path <var> <path> — make the path absolute from the event's directory
  # and drop `.` and empty parts. `..` stays, since a symlink can precede it.
  tidy_path() {
    local tidy="$2" slash=/
    [[ "$tidy" == /* ]] || tidy="$EVENT_CWD/$tidy"
    while [[ "$tidy" == */./* ]]; do tidy="${tidy//\/.\//$slash}"; done
    while [[ "$tidy" == *//* ]]; do tidy="${tidy//\/\//$slash}"; done
    printf -v "$1" '%s' "$tidy"
  }

  # rewritten_before <path> — succeed when an earlier segment of this command
  # truncates the file with `>`, so its contents now are not the message.
  # After a directory change a relative path is uncertain and never matches.
  rewritten_before() {
    local target="$1" earlier index=0 git_args git_arg redirection moved=0
    case "$SEG_WORDS" in *' cd '*|*' pushd '*|*' popd '*) moved=1 ;; esac
    [[ "$target" == /* ]] || (( ! moved )) || return 1
    tidy_path target "$target"
    while (( index < seg_index )) && IFS= read -r -d $'\036' earlier; do
      index=$((index + 1))
      git_args="$earlier"
      while :; do
        git_args="${git_args#"${git_args%%[![:space:]]*}"}"
        if [[ "$git_args" =~ $git_redirect_re ]]; then
          redirection="${BASH_REMATCH[0]}"
          git_args="${git_args#"$redirection"}"
          next_git_arg || break
          case "$redirection" in *'>>'|*'<'*|*'&') continue ;; esac
          [[ "$git_arg" == /* ]] || (( ! moved )) || continue
          tidy_path git_arg "$git_arg"
          [[ "$git_arg" != "$target" ]] || return 0
        else
          next_git_arg || break
        fi
      done
    done <<< "$segs"$'\036'
    return 1
  }

  # stdin_replaced <segment> — succeed when the heredoc marked with byte 0x1D
  # feeds stdin but a later redirection in the segment certainly replaces it,
  # so its body is not the message. Anything doubtful (another or a copied
  # descriptor, `{fd}<<`, expansions) fails, and the body is scanned.
  other_fd_re='(^|[[:space:]])0*[1-9][0-9]*$|\}$'
  stdin_replaced() {
    local git_args="${1#*$'\035'}" git_arg="" redirection
    [[ ! "${1%%$'\035'*}" =~ $other_fd_re ]] || return 1
    case "$git_args" in *[\$\`]*) return 1 ;; esac
    git_args="${git_args#<<}"
    git_args="${git_args#-}"
    next_git_arg || return 1
    while :; do
      git_args="${git_args#"${git_args%%[![:space:]]*}"}"
      if [[ "$git_args" =~ $git_redirect_re ]]; then
        redirection="${BASH_REMATCH[0]}"
        git_args="${git_args#"$redirection"}"
        next_git_arg || return 1
        case "$redirection" in
          *'&') return 1 ;;
          '<'*|'0<'*) return 0 ;;
        esac
      else
        next_git_arg || return 1
        [[ "$git_args" != [\<\>]* || "$git_arg" != \{*\} ]] || return 1
      fi
    done
  }

  active_substitution() {
    # shellcheck disable=SC2016
    LC_ALL=C awk -v sq="'" '
      {
        for (i = 1; i <= length($0); i++) {
          c = substr($0, i, 1); nextc = substr($0, i + 1, 1)
          if (c == "\\" && q != sq) { i++; continue }
          if (q == sq || q == "ansi") { if (c == sq) q = ""; continue }
          if (q == "" && c == "$" && nextc == sq) { q = "ansi"; i++; continue }
          if (c == "\"" || (q == "" && c == sq)) { q = (q == "" ? c : ""); continue }
          if (c == "`" || (c == "$" && nextc == "(")) { found = 1; exit }
        }
      }
      END { exit !found }
    ' <<< "$1"
  }

  inspect_commit() {
    local git_args="$1" body="${2:-}" git_arg="" type value read_stdin="${3:-0}"
    local git_dir="" project="${CLAUDE_PROJECT_DIR:-$PWD}"
    while next_git_arg; do
      case "$git_arg" in
        -C)
          next_git_arg || return 0
          case "$git_arg" in
            "") ;;
            /*) git_dir="$git_arg/" ;;
            *) git_dir="$git_dir$git_arg/" ;;
          esac ;;
        -c|--git-dir|--work-tree|--namespace|--config-env|--super-prefix)
          next_git_arg || return 0 ;;
        -*) ;;
        commit) break ;;
        *) return 0 ;;
      esac
    done
    [[ "$git_arg" == commit ]] || return 0
    if (( MODE_ENFORCE )) && [[ "$git_args" == *'$('* || "$git_args" == *'`'* ]] && active_substitution "$git_args"; then
      deny_use_tool "Do not use \$() or backticks with git commit. For multi-line commit messages, use heredoc to stdin:

  git commit -F- <<'EOF'
  Your commit message here
  EOF"
    fi
    while :; do
      git_args="${git_args#"${git_args%%[![:space:]]*}"}"
      if [[ "$git_args" =~ $git_redirect_re ]]; then
        git_args="${git_args#"${BASH_REMATCH[0]}"}"
        next_git_arg || break
        continue
      fi
      next_git_arg || break
      case "$git_arg" in
        --) break ;;
        -m|--message|-F|--file)
          type="$git_arg"
          next_git_arg || break
          value="$git_arg" ;;
        --message=*|--file=*)
          type="${git_arg%%=*}"
          value="${git_arg#*=}" ;;
        -C|-c|-t|--reuse-message|--reedit-message|--template|--author|--date|--fixup|--squash|--trailer|--pathspec-from-file)
          next_git_arg || break
          continue ;;
        *)
          [[ "$git_arg" =~ $short_message_re ]] || continue
          type="-${BASH_REMATCH[1]}"
          value="${BASH_REMATCH[2]}"
          if [[ -z "$value" ]]; then
            next_git_arg || break
            value="$git_arg"
          fi ;;
      esac
      case "$type" in
        -F|--file)
          case "$value" in
            -|/dev/stdin|/dev/fd/0|/proc/self/fd/0) read_stdin=1; continue ;;
          esac
          [[ -z "$body" && -n "$value" ]] || continue
          [[ "$value" == /* ]] || value="$git_dir$value"
          ! rewritten_before "$value" || continue
          if [[ "$value" != /* ]]; then
            # A `cd` in the same command is not followed, so a file missing
            # from the event's directory is looked up in the project.
            if [[ -n "$EVENT_CWD" && -f "$EVENT_CWD/$value" ]]; then
              value="$EVENT_CWD/$value"
            else
              value="$project/$value"
            fi
          fi
          [[ -f "$value" ]] || continue
          value=$(head -c "$COMMIT_MSG_MAX_BYTES" "$value" 2>/dev/null) || continue ;;
        *) [[ -z "$body" ]] || continue ;;
      esac
      matched_phrase=$(scan_blacklist "$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]')")
      [[ -z "$matched_phrase" ]] || return 0
    done
    if (( read_stdin )) && [[ -n "$body" ]]; then
      matched_phrase=$(scan_blacklist "$(printf '%s' "$body" | tr '[:upper:]' '[:lower:]')")
    fi
  }

  matched_phrase=""
  seg_index=-1
  while IFS= read -r -d $'\036' seg; do
    seg_index=$((seg_index + 1))
    resolve_cmd "$seg"
    [[ "$CMD_WORD" == git ]] || continue
    inspect_commit "$CMD_REST"
    [[ -z "$matched_phrase" ]] || break
  done <<< "$segs"$'\036'

  if [[ -z "$matched_phrase" && "$COMMAND" == *'<<'* ]]; then
    while IFS= read -r -d $'\036' header && IFS= read -r -d $'\036' body; do
      segments=$(LC_ALL=C exec awk -v sq="'" "$SEG_AWK" <<< "$header")
      while IFS= read -r -d $'\036' seg; do
        [[ "$seg" == *$'\035'* ]] || continue
        # In a quoted `$(…)` the body is part of an argument, not git's stdin.
        in_argument=0
        [[ "$seg" != *$'\034\035'* ]] || in_argument=1
        seg="${seg/$'\034'/}"
        resolve_cmd "${seg/$'\035'/}"
        [[ "$CMD_WORD" != git ]] || { (( ! in_argument )) && stdin_replaced "$seg"; } ||
          inspect_commit "$CMD_REST" "$body" "$in_argument"
        break
      done <<< "$segments"$'\036'
      [[ -z "$matched_phrase" ]] || break
    done < <(LC_ALL=C exec awk -v sq="'" -v bodies=1 "$HEREDOC_AWK" <<< "$COMMAND")
  fi

  if [[ -n "$matched_phrase" ]]; then
    deny_use_tool "Commit message contains \"$matched_phrase\". Commit messages outlive the review that prompted them, so wording about the process (addressing review, applying feedback, a review round) tells a later reader nothing about what changed. Describe the change itself in the imperative mood (\"Fix X\", \"Add Y\", \"Refactor Z\")."
  fi
fi

exit 0
