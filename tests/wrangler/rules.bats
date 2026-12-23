#!/usr/bin/env bats
# Tests for wrangler/scripts/claude-wrangler.sh
# Stock bats-core only — no bats-assert/bats-support.
#
# `setup` (in test_helper.bash) points CLAUDE_PROJECT_DIR at a clean
# per-test tempdir and unsets WRANGLER_ENFORCE_IN_AUTO.

load 'test_helper'

# ============================================================
# Smoke
# ============================================================

@test "wrangler allows git status" {
  wcmd 'git status'
  assert_allow
}

@test "wrangler allows jq with file path" {
  wcmd 'jq . package.json'
  assert_allow
}

# ============================================================
# BASE_CMD edge cases
# ============================================================

@test "denies bash -c via absolute path" {
  wcmd '/usr/bin/bash -c "echo hi"'
  assert_deny_reason 'shells'
}

@test "denies env-prefixed bash -c (BASE_CMD skips NAME=value)" {
  wcmd 'FOO=bar bash -c "echo hi"'
  assert_deny_reason 'shells with -c'
}

@test "denies leading-whitespace bash -c (BASE_CMD skips blanks)" {
  wcmd '  bash -c "echo hi"'
  assert_deny_reason 'shells with -c'
}

@test "denies env-prefixed eval after FOO=1" {
  wcmd 'FOO=1 eval ls'
  assert_deny_reason 'eval'
}

@test "auto mode denies env-prefixed eval (rule 3b always-on)" {
  wcmd 'FOO=1 eval ls' 'auto'
  assert_deny_reason 'eval'
}

@test "denies eval behind quoted assignment and env wrapper" {
  wcmd "/usr/bin/env A='x y' B=\"z\" eval ls"
  assert_deny_reason 'eval'
}

@test "denies eval after leading blank" {
  wcmd ' eval ls'
  assert_deny_reason 'eval'
}

@test "allows env-prefixed plain command" {
  wcmd 'FOO=1 ls -la'
  assert_allow
}

# env options must not become BASE_CMD (`env -i eval` resolved to `-i`).
@test "denies eval behind env -i" {
  wcmd 'env -i eval ls'
  assert_deny_reason 'eval'
}

@test "denies bash -c behind env -u NAME" {
  wcmd "env -u TOKEN bash -c 'ls'"
  assert_deny_reason 'shells with -c'
}

@test "denies eval behind env -i and an assignment" {
  wcmd 'env -i FOO=1 eval ls'
  assert_deny_reason 'eval'
}

@test "denies eval behind env --unset=NAME" {
  wcmd 'env --unset=X eval ls'
  assert_deny_reason 'eval'
}

@test "denies eval behind env -C DIR" {
  wcmd 'env -C /tmp eval ls'
  assert_deny_reason 'eval'
}

@test "denies eval inside env -S string" {
  wcmd "env -S 'eval ls'"
  assert_deny_reason 'eval'
}

@test "allows env -i with a plain command" {
  wcmd 'env -i ls'
  assert_allow
}

@test "allows bare env" {
  wcmd 'env'
  assert_allow
}

@test "allows absolute path to non-banned binary" {
  wcmd '/usr/bin/git status'
  assert_allow
}

# ============================================================
# Pipe / chain / semicolon ban (rule 1)
# ============================================================

@test "denies bare pipe" { wcmd 'jq . a.json | jq . b.json'; assert_deny_reason 'pipes'; }
@test "denies && chain" { wcmd 'true && true'; assert_deny_reason 'pipes'; }
@test "denies || chain" { wcmd 'true || true'; assert_deny_reason 'pipes'; }
@test "denies ; semicolon" { wcmd 'true; true'; assert_deny_reason 'pipes'; }

@test "allows pipe inside double quotes" {
  wcmd 'git commit -m "foo | bar"'
  assert_allow
}

@test "allows && inside single quotes" {
  wcmd "jq '.foo && .bar' file.json"
  assert_allow
}

@test "allows trailing | head" {
  wcmd 'jq . file.json | head'
  assert_allow
}

@test "allows trailing | head with args" {
  wcmd 'jq . file.json | head -n 5'
  assert_allow
}

@test "allows trailing | tail" {
  wcmd 'jq . file.json | tail'
  assert_allow
}

@test "denies | head | grep (second pipe is not whitelisted)" {
  wcmd 'jq . file.json | head | grep foo'
  assert_deny_reason 'pipes'
}

@test "denies | head; rm (semicolon stops the whitelist regex)" {
  wcmd 'jq . file.json | head; rm -rf /tmp/x'
  assert_deny_reason 'pipes'
}

@test "denies | head | tail (two pipes, neither pure-trailing)" {
  wcmd 'jq . file.json | head | tail'
  assert_deny_reason 'pipes'
}

@test "allows escaped quote inside double-quotes" {
  wcmd 'jq . file.json "foo \" | bar"'
  assert_allow
}

@test "denies unspaced pipe" {
  wcmd 'ls|grep x'
  assert_deny_reason 'pipes'
}

@test "denies unspaced && chain" {
  wcmd 'git status&&git push'
  assert_deny_reason 'pipes'
}

@test "denies unspaced || chain" {
  wcmd 'make||echo fail'
  assert_deny_reason 'pipes'
}

@test "denies unspaced semicolon" {
  wcmd 'cd /tmp;rm -rf x'
  assert_deny_reason 'pipes'
}

@test "denies newline-separated commands" {
  wcmd $'ls\nrm -rf x'
  assert_deny_reason 'pipes'
}

@test "denies newline-separated commands before a heredoc" {
  wcmd $'ls\ncat > f <<EOF\nbody\nEOF'
  assert_deny_reason 'pipes'
}

@test "denies pipe after single-quoted double quote (left-to-right quote scan)" {
  wcmd "echo 'a\"b' | grep \"c\""
  assert_deny_reason 'pipes'
}

@test "allows unspaced trailing |tail" {
  wcmd 'jq . f.json|tail -n 3'
  assert_allow
}

@test "allows multi-line quoted commit message containing a pipe" {
  wcmd $'git commit -m "Subject\n\nBody with a | pipe"'
  assert_allow
}

@test "allows unspaced operators inside quotes" {
  wcmd 'git log --format="%h|%s;%an&&x" -5'
  assert_allow
}

@test "allows escaped semicolon in find -exec" {
  wcmd 'find . -name x -exec rm {} \;'
  assert_allow
}

@test "allows backslash-newline continuation" {
  wcmd $'ls \\\n  -la'
  assert_allow
}

@test "allows 2>&1 redirect" {
  wcmd 'make build 2>&1'
  assert_allow
}

@test "denies commands separated by a single &" {
  local c
  for c in 'sleep 1 & touch x' 'sleep 1&touch x' 'make >out 2>&1 & touch x' 'a & b &' 'a & >f b'; do
    wcmd "$c"
    assert_deny_reason 'pipes' || { echo "case: $c" >&2; return 1; }
  done
}

@test "allows & in redirections, quotes and at the end" {
  local c
  for c in 'make &>out' 'make &>>out' 'make >&2' 'make 2>&-' 'cat <&3' 'make >& out' 'server &' \
    'server >out 2>&1 &' $'server &\n' 'curl "http://example.com/?a=1&b=2"' 'echo a \& b' \
    'make 2>&1 | tail -5' 'grep "a & b" f'; do
    wcmd "$c"
    assert_allow || { echo "case: $c" >&2; return 1; }
  done
}

@test "allows trailing semicolon or newline" {
  wcmd $'ls;\n'
  assert_allow
}

@test "allows operators inside heredoc body" {
  wcmd $'cat > f <<\'EOF\'\na | b && c; d\nEOF'
  assert_allow
}

# ============================================================
# Mode-gating — rules 1, 2, 3a bypassed in auto / bypassPermissions
# ============================================================

@test "auto mode bypasses pipe ban" {
  wcmd 'git status | grep main' 'auto'
  assert_allow
}

@test "WRANGLER_ENFORCE_IN_AUTO=1 keeps pipe ban in auto mode" {
  export WRANGLER_ENFORCE_IN_AUTO=1
  wcmd 'git status | grep main' 'auto'
  assert_deny_reason 'pipes'
}

@test "WRANGLER_ENFORCE_IN_AUTO=1 leaves bypassPermissions bypassed" {
  export WRANGLER_ENFORCE_IN_AUTO=1
  wcmd 'git fetch && git status' 'bypassPermissions'
  assert_allow
}

@test "bypassPermissions bypasses chain ban" {
  wcmd 'git fetch && git status' 'bypassPermissions'
  assert_allow
}

@test "default mode still denies pipe" {
  wcmd 'git status | grep main' 'default'
  assert_deny_reason 'pipes'
}

@test "missing permission_mode field denies pipe (backward-compat)" {
  wcmd 'git status | grep main'
  assert_deny_reason 'pipes'
}

@test "dontAsk does not bypass" {
  wcmd 'a && b' 'dontAsk'
  assert_deny_reason 'pipes'
}

@test "plan mode does not bypass" {
  wcmd 'a && b' 'plan'
  assert_deny_reason 'pipes'
}

@test "acceptEdits does not bypass" {
  wcmd 'a && b' 'acceptEdits'
  assert_deny_reason 'pipes'
}

@test "unknown permission_mode value enforces (default-to-enforce)" {
  wcmd 'a | b' 'someFutureMode'
  assert_deny_reason 'pipes'
}

@test "explicit JSON null permission_mode enforces" {
  json=$(jq -nc --arg c 'a | b' '{tool_input:{command:$c}, permission_mode:null}')
  wrangler "$json"
  assert_deny_reason 'pipes'
}

@test "empty-string permission_mode enforces" {
  json=$(jq -nc --arg c 'a | b' '{tool_input:{command:$c}, permission_mode:""}')
  wrangler "$json"
  assert_deny_reason 'pipes'
}

@test "auto mode does NOT bypass commit-message blacklist" {
  wcmd 'git commit -m "address review"' 'auto'
  assert_deny_reason 'address review'
}

# Rule 4 is structurally always-on (no MODE_ENFORCE guard); pin the
# joint round-N entry under auto mode too.
@test "auto mode does NOT bypass the review-round entry" {
  wcmd 'git commit -m "Land round 2 feedback"' 'auto'
  assert_deny_reason 'review round N'
}

@test "auto mode does NOT bypass eval (rule 3b always-on)" {
  wcmd 'eval "echo hi"' 'auto'
  assert_deny_reason 'eval'
}

@test "bypassPermissions does NOT bypass eval (rule 3b always-on)" {
  wcmd 'eval "echo hi"' 'bypassPermissions'
  assert_deny_reason 'eval'
}

# Rule 2 ($() in git commit) — newly mode-gated

@test "auto mode bypasses \$() in git commit (rule 2 now mode-gated)" {
  wcmd 'git commit -m "snapshot at $(date)"' 'auto'
  assert_allow
}

@test "bypassPermissions bypasses \$() in git commit (rule 2 now mode-gated)" {
  wcmd 'git commit -m "snapshot at $(date)"' 'bypassPermissions'
  assert_allow
}

@test "default mode denies \$() in git commit (rule 2 baseline)" {
  wcmd 'git commit -m "snapshot at $(date)"' 'default'
  assert_deny_reason 'git commit'
}

# Rule 3a (bash -c) — newly mode-gated

@test "auto mode bypasses bash -c (rule 3a now mode-gated)" {
  wcmd 'bash -c "echo hi"' 'auto'
  assert_allow
}

@test "bypassPermissions bypasses bash -c (rule 3a now mode-gated)" {
  wcmd 'bash -c "echo hi"' 'bypassPermissions'
  assert_allow
}

@test "default mode still denies bash -c (rule 3a baseline)" {
  wcmd 'bash -c "echo hi"' 'default'
  assert_deny_reason 'shells'
}

# ============================================================
# Shell-by-name with -c, plus eval (rules 3a, 3b)
# ============================================================

@test "denies bash -c" { wcmd 'bash -c "echo hi"'; assert_deny_reason 'shells'; }
@test "denies sh -c" { wcmd 'sh -c "echo hi"'; assert_deny_reason 'shells'; }
@test "denies dash -c" { wcmd 'dash -c "echo hi"'; assert_deny_reason 'shells'; }
@test "denies ash -c" { wcmd 'ash -c "echo hi"'; assert_deny_reason 'shells'; }
@test "denies zsh -c" { wcmd 'zsh -c "echo hi"'; assert_deny_reason 'shells'; }
@test "denies ksh -c" { wcmd 'ksh -c "echo hi"'; assert_deny_reason 'shells'; }
@test "denies mksh -c" { wcmd 'mksh -c "echo hi"'; assert_deny_reason 'shells'; }
@test "denies yash -c" { wcmd 'yash -c "echo hi"'; assert_deny_reason 'shells'; }

@test "allows bash --version (no -c)" {
  wcmd 'bash --version'
  assert_allow
}

@test "accepts script arguments named -c and still detects interpreter -c" {
  wcmd 'bash build.sh -c'
  assert_allow
  wcmd 'bash -- build.sh -c'
  assert_allow
  wcmd 'bash --noprofile -c "echo hi"'
  assert_deny_reason 'shells'
}

@test "clobber redirection does not hide a genuine pipe" {
  wcmd 'printf x >| output.txt'
  assert_allow
  wcmd 'printf x >| output.txt | cat'
  assert_deny_reason 'pipes'
}

@test "reviewers are not mistaken for review-process wording" {
  wcmd 'git commit -m "Render per reviewer totals"'
  assert_allow
  wcmd 'git commit -m "Render totals per review."'
  assert_deny_reason 'per review'
}
@test "denies eval" {
  wcmd 'eval "echo hi"'
  assert_deny_reason 'eval'
}

# Rule 3b matches BASE_CMD exactly (`== "eval"`), so a binary whose name
# merely starts with `eval` must pass — the near-miss guard, paralleling
# `gh-foo` and `bash -current` elsewhere.
@test "allows 'evaluate' (eval near-miss — exact BASE_CMD match)" {
  wcmd 'evaluate --report foo'
  assert_allow
}

@test "bash -c deny payload is well-formed JSON (regression: special chars in reason)" {
  wcmd 'bash -c "echo hi"'
  [ "$status" -eq 0 ]
  [ -n "$output" ]
  echo "$output" | jq -e '.hookSpecificOutput.permissionDecision == "deny"' >/dev/null
  echo "$output" | jq -e '.hookSpecificOutput.permissionDecisionReason | type == "string"' >/dev/null
  echo "$output" | jq -e '.hookSpecificOutput.permissionDecisionReason | startswith("Do not invoke shells")' >/dev/null
}

# ============================================================
# git commit $() and backtick block (rule 2)
# ============================================================

@test "denies git commit -m with \$() substitution" {
  wcmd 'git commit -m "$(date)"'
  assert_deny_reason 'git commit'
}

@test "denies git commit -m with backtick substitution" {
  wcmd 'git commit -m "`whoami`"'
  assert_deny_reason 'git commit'
}

@test "allows git commit -m with literal text" {
  wcmd 'git commit -m "literal text"'
  assert_allow
}

@test "denies wrapped /usr/bin/git commit with \$()" {
  wcmd '/usr/bin/git commit -m "$(date)"'
  assert_deny_reason 'git commit'
}

@test "allows non-git-commit command containing backticks (rule correctly scoped)" {
  wcmd "python -c 'print(\`x\`)'"
  assert_allow
}

# ============================================================
# Commit-message blacklist (rule 4)
#
# Word-start-anchored regex entries, first match names the label:
#   address review, address comments, address <bot> (copilot / the bot),
#   per review, apply review, respond to review, cleanup after review,
#   then the joint "round N" + review/feedback → "review round N".
# ============================================================

# --- short -m flag ---

@test "linter denies -m with banned phrase" {
  wcmd 'git commit -m "address review feedback"'
  assert_deny_reason 'Commit message contains \"address review\"'
}

@test "linter allows -m with clean message" {
  wcmd 'git commit -m "fix the off-by-one in pagination"'
  assert_allow
}

@test "linter is case-insensitive and names first-in-declaration-order phrase" {
  wcmd 'git commit -m "Address Review Comments"'
  assert_deny_reason 'address review'
}

@test "linter scans repeated -m independently" {
  wcmd 'git commit -m "refactor parser" -m "cleanup after review"'
  assert_deny_reason 'cleanup after review'
}

@test "linter allows phrase split across two -m flags" {
  wcmd 'git commit -m address -m review'
  assert_allow
}

@test "linter denies -am combined flag" {
  wcmd 'git commit -am "address the bot suggestions"'
  assert_deny_reason 'address <bot>'
}

@test "linter denies attached -m\"...\"" {
  wcmd 'git commit -m"address review"'
  assert_deny_reason 'Commit message contains \"address review\"'
}

# --- long-form --message ---

@test "linter denies --message with banned phrase" {
  wcmd 'git commit --message "address review"'
  assert_deny_reason 'Commit message contains \"address review\"'
}

@test "linter denies --message= with banned phrase" {
  wcmd 'git commit --message="address review"'
  assert_deny_reason 'Commit message contains \"address review\"'
}

# --- git -c key=val commit ---

@test "linter handles git -c key=val commit" {
  wcmd 'git -c user.email=dev@example.com commit -m "address review"'
  assert_deny_reason 'Commit message contains \"address review\"'
}

# --- heredoc (-F-) ---

@test "linter denies heredoc body with banned phrase (<<EOF)" {
  wcmd $'git commit -F- <<EOF\naddress comments\nEOF\n'
  assert_deny_reason 'address comments'
}

@test "linter denies heredoc body with banned phrase (<<'EOF')" {
  wcmd $'git commit -F- <<\'EOF\'\nTighten parser per review\nEOF\n'
  assert_deny_reason 'per review'
}

@test "linter denies heredoc body with banned phrase (<<-EOF)" {
  wcmd $'git commit -F- <<-EOF\n\taddress review\n\tEOF\n'
  assert_deny_reason 'Commit message contains \"address review\"'
}

@test "linter allows clean heredoc body" {
  wcmd $'git commit -F- <<EOF\nfix the bug in parser\nEOF\n'
  assert_allow
}

@test "linter allows phrase straddling heredoc line break" {
  wcmd $'git commit -F- <<EOF\naddress\nreview\nEOF\n'
  assert_allow
}

# The joint round-N entry is a separate scan_blacklist branch; exercise it
# via the heredoc body path too.
@test "linter denies heredoc body with the joint round-N entry" {
  wcmd $'git commit -F- <<EOF\nLand round 4 review changes\nEOF\n'
  assert_deny_reason 'review round N'
}

@test "linter denies --file=- heredoc with banned phrase" {
  wcmd $'git commit --file=- <<EOF\naddress comments\nEOF\n'
  assert_deny_reason 'address comments'
}

# Only heredocs opened on a git…commit line are the message; a file
# written by an earlier heredoc in the same command is not.
@test "linter ignores a non-commit heredoc body before a clean commit" {
  wcmd $'cat > CHANGELOG.md <<\'EOF\'\n- address review nits\nEOF\ngit add CHANGELOG.md && git commit -q -m "Add CHANGELOG"' auto
  assert_allow
}

@test "linter denies git commit -F - heredoc body with banned phrase" {
  wcmd $'git commit -F - <<\'EOF\'\nAddress review from bot\nEOF'
  assert_deny_reason 'address review'
}

@test "linter denies a -m banned phrase after another heredoc" {
  wcmd $'cat > notes.txt <<EOF\nplain notes\nEOF\ngit commit -m "apply review nits"' auto
  assert_deny_reason 'apply review'
}

# --- -F <path> file read ---

@test "linter denies -F path containing banned phrase" {
  banned=$(materialize_fixture commit-msg-banned.txt)
  wcmd "git commit -F $banned"
  assert_deny_reason 'Commit message contains \"address review\"'
}

@test "linter allows -F path with clean message" {
  clean=$(materialize_fixture commit-msg-clean.txt)
  wcmd "git commit -F $clean"
  assert_allow
}

@test "linter allows -F path with spaces (denies on banned content)" {
  banned=$(materialize_fixture commit-msg-banned.txt)
  spaced="${WRANGLER_TEST_TMPDIR}/my msg.txt"
  cp "$banned" "$spaced"
  wcmd "git commit -F \"$spaced\""
  assert_deny_reason 'Commit message contains \"address review\"'
}

@test "linter fails-open on missing -F path" {
  wcmd "git commit -F $WRANGLER_TEST_TMPDIR/missing.txt"
  assert_allow
}

@test "linter fails-open on -F path that is a directory" {
  wcmd "git commit -F $WRANGLER_TEST_TMPDIR"
  assert_allow
}

@test "linter denies -F with .. in path (read verbatim)" {
  banned=$(materialize_fixture commit-msg-banned.txt)
  base=$(basename "$banned")
  wcmd "git commit -F $WRANGLER_TEST_TMPDIR/../$(basename "$WRANGLER_TEST_TMPDIR")/$base"
  assert_deny_reason 'Commit message contains \"address review\"'
}

# Regex-layer entry through the -F file-read path (companion to the
# heredoc regex test) — the file branch lowercases and re-runs the same
# scan_blacklist, so pin a regex entry there too.
@test "linter denies -F path whose contents trigger the address <bot> entry" {
  regexmsg="$WRANGLER_TEST_TMPDIR/regex-msg.txt"
  printf 'address copilot\n' > "$regexmsg"
  wcmd "git commit -F $regexmsg"
  assert_deny_reason 'address <bot>'
}

# --- per / apply / respond entries ---

@test "linter denies 'per review'" {
  wcmd 'git commit -m "Tighten spec per review-and-repair"'
  assert_deny_reason 'per review'
}

@test "linter denies 'apply review'" {
  wcmd 'git commit -m "Apply review-and-repair findings"'
  assert_deny_reason 'apply review'
}

@test "linter denies 'respond to review'" {
  wcmd 'git commit -m "Respond to review on parser errors"'
  assert_deny_reason 'respond to review'
}

@test "linter denies 'responding to review'" {
  wcmd 'git commit -m "Responding to review on parser errors"'
  assert_deny_reason 'respond to review'
}

# --- address <bot> ---

@test "linter denies 'Address Copilot'" {
  wcmd 'git commit -m "Address Copilot: require an id"'
  assert_deny_reason 'address <bot>'
}

@test "linter denies 'addressing copilot'" {
  wcmd 'git commit -m "addressing copilot suggestion"'
  assert_deny_reason 'address <bot>'
}

@test "linter denies 'address the bot'" {
  wcmd "git commit -m \"address the bot's suggestion\""
  assert_deny_reason 'address <bot>'
}

@test "linter allows non-adjacent 'copilot'" {
  wcmd 'git commit -m "Refine section 2B.6 description after copilot import fix"'
  assert_allow
}

# --- ordinary messages that mention review or comments stay allowed ---

@test "linter allows ordinary messages about comments, review features and refs" {
  local c
  for c in 'Fix comments in parser' 'Add review feedback form' 'Fix review screen layout' \
           'Update paper review checklist' 'Ship review fixes page' 'Link PR #45 and MR !45 in docs' \
           'Implements behavior described in !41 review-free notes' 'Add bot feedback channel'; do
    wcmd "git commit -m \"$c\""
    assert_allow || { echo "case: $c" >&2; return 1; }
  done
}

# --- joint entry: round N alongside review/feedback ---

@test "linter denies 'round N ... feedback'" {
  wcmd 'git commit -m "Land round 4 changes from feedback"'
  assert_deny_reason 'review round N'
}

@test "an earlier entry wins over the joint round-N entry when both match" {
  # "Address review" hits the first entry; the reason names it.
  wcmd 'git commit -m "Address review round 3 and reconcile spec drift"'
  assert_deny_reason 'address review'
}

@test "linter allows round-N alone without review-family token (negative)" {
  wcmd 'git commit -m "Bump round-trip timeout to 3 seconds round 2"'
  assert_allow
}

@test "linter allows 'round 3 timeout' (false-positive guard)" {
  wcmd 'git commit -m "Increase API round 3 timeout to 10s"'
  assert_allow
}

# --- identity tokens are NOT banned ---

@test "linter allows identity tokens (claude/agent/codex)" {
  wcmd 'git commit -m "add Claude agent integration with Codex parity"'
  assert_allow
}

# --- non-commit subcommands not inspected ---

@test "linter does not inspect git revert -m (mainline parent number)" {
  wcmd 'git revert -m 1 abc123'
  assert_allow
}

@test "linter does not fire on git revert containing banned phrase (matcher scoping)" {
  wcmd 'git revert -m 1 abc123 # address review'
  assert_allow
}

@test "linter allows git commit --amend with no message sources" {
  wcmd 'git commit --amend'
  assert_allow
}

# --- accepted false-positive ---

@test "linter denies plural 'address reviews' (plural matches)" {
  wcmd 'git commit -m "address reviews from 2024 sprint"'
  assert_deny_reason 'Commit message contains \"address review\"'
}

# --- coverage gaps surfaced by review ---

@test "linter denies wrapped git invocation (env prefix + absolute path)" {
  wcmd 'GIT_AUTHOR_NAME=foo /usr/bin/git commit -m "address review"'
  assert_deny_reason 'Commit message contains \"address review\"'
}

@test "linter does not inspect git log (non-commit subcommand)" {
  wcmd 'git log --oneline review'
  assert_allow
}

@test "linter -f guard short-circuits blocking FIFO" {
  command -v jq >/dev/null 2>&1 || skip "jq required (apt install jq / brew install jq)"
  command -v timeout >/dev/null 2>&1 || skip "timeout (coreutils) required"
  fifo="$WRANGLER_TEST_TMPDIR/blocking-fifo"
  mkfifo "$fifo"
  json=$(jq -nc --arg c "git commit -F $fifo" '{tool_input:{command:$c}}')
  run timeout 3 bash -c '"$1" <<<"$2"' bash "$WRANGLER_SCRIPT" "$json"
  assert_allow
}

@test "linter fails-open on -F /dev/zero (character device skipped by -f guard)" {
  wcmd 'git commit -F /dev/zero'
  assert_allow
}

@test "linter denies -F<path> and --file=<path> attached forms" {
  banned=$(materialize_fixture commit-msg-banned.txt)
  wcmd "git commit -F$banned"
  assert_deny_reason 'Commit message contains \"address review\"'
  wcmd "git commit --file=$banned"
  assert_deny_reason 'Commit message contains \"address review\"'
}

@test "linter denies --file <path> long form (space-separated)" {
  banned=$(materialize_fixture commit-msg-banned.txt)
  wcmd "git commit --file $banned"
  assert_deny_reason 'Commit message contains \"address review\"'
}

@test "linter fails-open on -F dangling symlink" {
  ln -s "$WRANGLER_TEST_TMPDIR/nonexistent-target" "$WRANGLER_TEST_TMPDIR/dangling-symlink"
  wcmd "git commit -F $WRANGLER_TEST_TMPDIR/dangling-symlink"
  assert_allow
}

@test "linter scans only the --message option value" {
  wcmd 'git commit --message=address review'
  assert_allow
}

@test "linter ignores review wording in searches and commit pathspecs" {
  wcmd 'git log --grep="commit per review"'
  assert_allow
  wcmd 'git commit -m "Update fixture" -- "per review.txt"'
  assert_allow
}

@test "linter checks only the heredoc attached to git commit stdin" {
  wcmd $'cat <<OTHER; git commit -F- <<MSG\nper review\nOTHER\nUpdate fixture\nMSG' auto
  assert_allow
  wcmd $'cat <<OTHER; git commit -F- <<MSG\nUpdate fixture\nOTHER\nper review\nMSG' auto
  assert_deny_reason 'per review'
}

@test "linter skips a heredoc that a later stdin redirection replaces" {
  local opener
  for opener in '<<A <<B' '<<-A <<-B' '0<<A 0<<B' "<<'A' 2>/dev/null <<B" '<<A --no-edit <<B'; do
    wcmd "git commit -F- $opener"$'\nper review\nA\nUpdate fixture\nB' auto
    assert_allow
    wcmd "git commit -F- $opener"$'\nUpdate fixture\nA\nper review\nB' auto
    assert_deny_reason 'per review'
  done
  wcmd $'git commit -F- <<A <<<"Update fixture"\nper review\nA' auto
  assert_allow
}

@test "linter scans a heredoc that may still be git's stdin" {
  local opener
  # shellcheck disable=SC2016
  for opener in \
    '<<A 3<<B' '<<A 10<<B' '<<A {x}<<B' '3<<A <<B <&3' '{x}<<A <<B <&$x' \
    '<<A 3<&0 <<B <&3' '<<A >out' '<<A # <<B' '<<A --trailer "<<B"' \
    '<<A --trailer $'\''a\'\'' <<B'\' '<<A --trailer "$(echo " <<B")"'; do
    wcmd "git commit -F- $opener"$'\nper review\nA\nUpdate fixture\nB' auto
    assert_deny_reason 'per review'
  done
}

@test "an empty quoted heredoc delimiter keeps its body literal" {
  wcmd $'cat <<\'\'\nleft | right\n\n'
  assert_allow
}

@test "ANSI-C quoted escaped apostrophes keep pipes literal" {
  wcmd "printf '%s' \$'left\\' | right'"
  assert_allow
}

@test "git substitution rule ignores literal documentation and message text" {
  wcmd "printf '%s' 'git commit -m \$(date)'"
  assert_allow
  wcmd "git commit -m 'Document \$(date)'"
  assert_allow
  wcmd 'git commit -m $(date)'
  assert_deny_reason 'backticks'
}

@test "linter resolves relative message files after each git -C" {
  local root_message
  root_message="$(materialize_fixture commit-msg-banned.txt)"
  root_message="${root_message##*/}"
  mkdir -p "$WRANGLER_TEST_TMPDIR/sub/child"
  printf 'Improve fixture\n' > "$WRANGLER_TEST_TMPDIR/sub/child/$root_message"
  wcmd "git -C sub -C child commit -F $root_message"
  assert_allow
  wcmd "git -C sub -C child -C ../.. commit -F $root_message"
  assert_deny_reason 'address review'
}

# wcwd <cwd> <command-string>: like wcmd, with the event's working directory.
wcwd() {
  wrangler "$(jq -nc --arg d "$1" --arg c "$2" '{cwd:$d, tool_input:{command:$c}, permission_mode:"auto"}')"
}

@test "linter resolves relative message files from the event's cwd" {
  local root="$WRANGLER_TEST_TMPDIR" sub="$WRANGLER_TEST_TMPDIR/sub dir" cwd
  mkdir "$sub"
  printf 'address review\n' > "$root/msg"
  printf 'Improve fixture\n' > "$sub/msg"
  wcwd "$sub" 'git commit -F msg'
  assert_allow
  wcwd "$sub" 'git -C .. commit -F msg'
  assert_deny_reason 'address review'
  wcwd "$sub" "git -C '$root' commit -F msg"
  assert_deny_reason 'address review'

  printf 'Improve fixture\n' > "$root/msg"
  printf 'address review\n' > "$sub/msg"
  wcwd "$sub" 'git commit -F msg'
  assert_deny_reason 'address review'
  wcwd "$root" 'git commit -F msg'
  assert_allow

  # An unusable cwd falls back to the project directory.
  printf 'address review\n' > "$root/msg"
  for cwd in '' 'sub dir' $'/tmp\n/x'; do
    wcwd "$cwd" 'git commit -F msg'
    assert_deny_reason 'address review'
  done
}

@test "linter still checks the project's message file after a cd" {
  mkdir "$WRANGLER_TEST_TMPDIR/sub"
  printf 'address review\n' > "$WRANGLER_TEST_TMPDIR/msg"
  wcwd "$WRANGLER_TEST_TMPDIR/sub" 'cd .. && git commit -F msg'
  assert_deny_reason 'address review'
}

# --- envelope shape smoke ---

@test "deny payload is well-formed JSON with hookSpecificOutput envelope" {
  wcmd 'git commit -m "address review"'
  [ "$status" -eq 0 ]
  [ -n "$output" ]
  echo "$output" | jq -e '.hookSpecificOutput.permissionDecision == "deny"' >/dev/null
  echo "$output" | jq -e '.hookSpecificOutput.hookEventName == "PreToolUse"' >/dev/null
  echo "$output" | jq -e '.hookSpecificOutput.permissionDecisionReason | type == "string"' >/dev/null
}

# --- additional defensive coverage ---

@test "allows empty command (early-exit)" {
  wrangler '{"tool_input":{"command":""}}'
  assert_allow
}

@test "allows missing tool_input (early-exit)" {
  wrangler '{}'
  assert_allow
}

# ============================================================
# Rule 3a — no-space-attached -c form (regression guard)
# ============================================================

@test "denies bash -c'…' (no space — regression guard for rule 3a bypass)" {
  # Without the regex match, `[[ " $COMMAND_LINE " == *' -c '* ]]` requires
  # a space after -c, and the agent can slip pipes/chains past rule 1 by
  # writing `bash -c'cmd1 | cmd2'` instead of `bash -c "cmd1 | cmd2"`.
  wcmd "bash -c'echo hi'"
  assert_deny_reason 'shells'
}

@test "denies bash -c\"…\" (no space, double-quote — regression guard)" {
  wcmd 'bash -c"echo hi"'
  assert_deny_reason 'shells'
}

@test "allows bash -current (substring near-miss — regression guard)" {
  # The fix must accept -c followed by space/quote only — bare `-current`
  # is not a -c invocation and must still pass.
  wcmd 'bash -current --version'
  assert_allow
}

# ============================================================
# Hook payload parsing (regression guards)
# ============================================================

@test "payload uses tool_input.command instead of an unrelated command field" {
  wrangler '{"foo":{"command":"ls"},"tool_input":{"command":"eval boom"}}'
  assert_deny_reason 'eval'
}

@test "payload decodes escaped command quotes" {
  wrangler '{"tool_input":{"command":"bash -c \"echo hi\""}}'
  assert_deny_reason 'shells'
}

@test "payload with an empty command early-exits" {
  wrangler '{"tool_input":{"command":""}}'
  assert_allow
}

@test "payload decodes Unicode-escaped key and operator before applying rules" {
  wrangler '{"description":{"command":"ls"},"tool_input":{"comm\u0061nd":"echo hello \u007c cat"}}'
  assert_deny_reason 'pipes'
}

@test "payload keeps permission mode independent of the command" {
  wrangler '{"permission_mode":"default\necho hello","tool_input":{"command":"ls"}}'
  assert_allow
}

@test "payload with more than one top-level object fails open silently" {
  wrangler '{"tool_input":{"command":"eval true"}} {"tool_input":{"command":"ls"}}'
  assert_allow
}

@test "payload with a non-string command fails open silently" {
  wrangler '{"tool_input":{"command":["echo hello | cat"]}}'
  assert_allow
}

@test "payload with a large command stays out of inherited exported variables" {
  local payload="$WRANGLER_TEST_TMPDIR/payload.json" padding
  printf -v padding '%0135000d' 0
  printf '{"tool_input":{"command":"echo %s | cat"}}\n' "$padding" > "$payload"
  run timeout 10 env INPUT=stale joined=stale COMMAND=stale COMMAND_LINE=stale "$WRANGLER_SCRIPT" < "$payload"
  assert_deny_reason 'pipes'
}

@test "checks an operator after a long multiline quoted argument" {
  local block=$'sample; café\n' i payload="$WRANGLER_TEST_TMPDIR/payload.json"
  # Bash 3.2 can spend seconds folding thousands of lines with glob substitution.
  for ((i=0; i<13; i++)); do
    block="$block$block"
  done
  jq -nc --arg c "printf '%s' '$block' | sort" '{tool_input:{command:$c}}' > "$payload"
  run timeout 5 "$WRANGLER_SCRIPT" < "$payload"
  assert_deny_reason 'pipes'
}

# Malformed top-level payload: jq can't parse it. The hook must fail
# open silently (exit 0, no stdout, no stderr) like every other
# degenerate-input path — not abort with jq's parse error on stderr and
# a non-zero exit (which Claude Code would surface as a hook failure).
@test "malformed top-level JSON fails open silently (exit 0, no output)" {
  wrangler 'not json at all'
  assert_allow
}

@test "malformed JSON emits nothing on stderr" {
  run bash -c '"$1" <<<"$2" 2>&1 1>/dev/null' bash "$WRANGLER_SCRIPT" 'not json at all'
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "jq missing: fails open with a stderr notice" {
  local bindir="$WRANGLER_TEST_TMPDIR/bin" b
  mkdir -p "$bindir"
  for b in bash env cat sed tr grep head; do
    ln -s "$(command -v "$b")" "$bindir/$b"
  done
  run env PATH="$bindir" "$WRANGLER_SCRIPT" <<<'{"tool_input":{"command":"eval ls"}}'
  [ "$status" -eq 0 ]
  [[ "$output" != *'"deny"'* ]]
  [[ "$output" == *'jq not found'* ]]
}

# ============================================================
# Heredoc lexing — only the body is data (security review)
# ============================================================
# The heredoc cut is quote-aware, ignores `<<<` here-strings, keeps the
# rest of the heredoc-start line, and inspects lines after the terminator.

@test "rule 1: quoted << does not hide a chained command" {
  wcmd 'echo "<<" ; rm -rf x'
  assert_deny_reason 'pipes'
}

@test "rule 1: here-string <<< does not hide a chained command" {
  wcmd 'cat <<<x; rm -rf x'
  assert_deny_reason 'pipes'
}

@test "rule 1: chain after the heredoc operator on the same line denies" {
  wcmd $'cat <<EOF && rm -rf x\nbody\nEOF'
  assert_deny_reason 'pipes'
}

@test "rule 1: command after the heredoc terminator line denies" {
  wcmd $'cat > f <<EOF\nbody\nEOF\nrm -rf x'
  assert_deny_reason 'pipes'
}

@test "rule 1: command after a <<- tab-indented terminator denies" {
  wcmd $'cat > f <<-EOF\n\tbody\n\tEOF\nrm -rf x'
  assert_deny_reason 'pipes'
}

@test "rule 1: command after quoted terminators ('EOF' and \"EOF\") denies" {
  local c
  for c in $'cat > f <<\'EOF\'\nbody\nEOF\nrm -rf x' $'cat > f <<"EOF"\nbody\nEOF\nrm -rf x'; do
    wcmd "$c"
    assert_deny_reason 'pipes' || { echo "case: $c" >&2; return 1; }
  done
}

@test "rule 3b + auto: here-string does not hide eval" {
  wcmd 'cat <<<x; eval foo' 'auto'
  assert_deny_reason 'Do not use eval'
}

@test "rule 3b + auto: eval on the heredoc-start line denies" {
  wcmd $'cat <<EOF && eval foo\nbody\nEOF' 'auto'
  assert_deny_reason 'Do not use eval'
}

@test "rule 3b + auto: eval after the heredoc terminator denies" {
  wcmd $'cat > f <<EOF\nbody\nEOF\neval foo' 'auto'
  assert_deny_reason 'Do not use eval'
}

@test "allows a legitimate heredoc commit with operators and eval text in the body" {
  wcmd $'git commit -F- <<\'EOF\'\nFix eval docs; a | b && c\n\nEOF body line\nEOF\n'
  assert_allow
}

@test "allows two heredocs on one line" {
  wcmd $'cat <<A <<-B\na | b\nA\n\tc; d\n\tB'
  assert_allow
}

@test "allows << inside a quoted commit message" {
  wcmd 'git commit -m "Handle <<EOF parsing; a | b"'
  assert_allow
}

@test "allows an unterminated heredoc (body runs to end of input)" {
  wcmd $'cat > f <<EOF\na | b'
  assert_allow
}

# ============================================================
# Command-word resolver — wrappers and quoting (rule 3b)
# ============================================================

@test "rule 3b: eval behind wrappers or quoting denies (default and auto)" {
  local c m
  for m in default auto; do
    for c in 'command eval ls' 'builtin eval ls' 'time eval ls' 'time -p eval ls' 'exec eval ls' \
             'nohup eval ls' 'nice eval ls' 'nice -n 5 eval ls' 'nice -5 eval ls' 'command -p eval ls' \
             'exec -a x eval ls' '\eval ls' '"eval" ls' "e''val ls" "\$'eval' ls" 'env nice command eval ls'; do
      wcmd "$c" "$m"
      assert_deny_reason 'Do not use eval' || { echo "case [$m]: $c" >&2; return 1; }
    done
  done
}

@test "wrappers around plain commands stay allowed" {
  local c
  for c in 'command -v gh' 'command -V eval' 'time make' 'nice -n 5 make build' 'nohup ./run.sh'; do
    wcmd "$c"
    assert_allow || { echo "case: $c" >&2; return 1; }
  done
}

# ============================================================
# env option branches (rule 3b)
# ============================================================

@test "env option branches all resolve to eval" {
  local c
  for c in 'env -- eval ls' 'env --split-string="eval ls"' 'env --chdir /tmp eval ls' \
           'env -iu X eval ls' 'env -uX eval ls' '/usr/bin/env -i eval ls' 'env -P /bin eval ls'; do
    wcmd "$c"
    assert_deny_reason 'Do not use eval' || { echo "case: $c" >&2; return 1; }
  done
}

# ============================================================
# Review-round regressions (resolver and lexers)
# ============================================================

# expect_modes <reason-default|allow> <reason-auto|allow> <cmd>...
# Runs every command in default and auto mode; `allow` expects passthrough,
# anything else is a deny-reason substring.
expect_modes() {
  local rd="$1" ra="$2" c m exp
  shift 2
  for c in "$@"; do
    for m in default auto; do
      if [[ "$m" == default ]]; then exp="$rd"; else exp="$ra"; fi
      wcmd "$c" "$m"
      if [[ "$exp" == allow ]]; then
        assert_allow || { echo "case [$m]: $c" >&2; return 1; }
      else
        assert_deny_reason "$exp" || { echo "case [$m]: $c" >&2; return 1; }
      fi
    done
  done
}

@test "env: option with attached path operand is not the command word" {
  expect_modes 'Do not use eval' 'Do not use eval' \
    'env -C/tmp eval ls' 'env -P/usr/bin eval ls' 'env --chdir=/tmp eval ls'
  expect_modes 'shells with -c' allow "env -C/tmp bash -c 'ls'"
}

@test "env: quoted option words are classified de-quoted" {
  expect_modes 'Do not use eval' 'Do not use eval' "env '-u' X eval ls" 'env "--unset" X eval ls'
  expect_modes 'shells with -c' allow "env \"-C\" /tmp bash -c 'ls'"
}

# A `#` comment or `$'…'` string must not open a heredoc that hides the
# next line. eval (rule 3b) is the probe: it denies in both modes.
@test "comments: # at word start ends the line for the heredoc lexer" {
  expect_modes 'Do not use eval' 'Do not use eval' $'echo hi # <<EOF\neval foo' \
    $'echo hi # don\'t\neval foo' $'# it\'s fine\neval foo' 'eval a#b'
  expect_modes 'pipes' allow $'ls # <<x\nrm a; rm b'
  expect_modes allow allow 'echo a#b'
}

@test "ANSI-C \$'...' strings: delimiter and escaped quote" {
  expect_modes 'Do not use eval' 'Do not use eval' $'cat <<$\'EOF\'\nbody\nEOF\neval foo' \
    $'echo $\'\\\'<<X\\\'\'\neval foo' "echo \$'abc' ; eval foo" $'echo $\'a<<EOF\'\neval foo'
}

@test "comments: # right after a closing paren is not a comment" {
  expect_modes 'Do not use eval' 'Do not use eval' \
    'echo $(true)# ; eval foo' 'echo $((1+2))# ; eval foo' 'cat <(true)# ; eval foo'
}

@test "heredoc: body starts after a backslash-continued opener line" {
  expect_modes 'Do not use eval' 'Do not use eval' $'cat <<X \\\n; eval foo\nX'
}

@test "assignments with backslash-escaped characters are skipped" {
  expect_modes 'Do not use eval' 'Do not use eval' 'FOO=a\ b eval foo'
}

@test "quotes or backslashes in the command word preserve rule checks" {
  expect_modes 'Do not use eval' 'Do not use eval' 'e"va"l ls' 'e\val ls'
  expect_modes 'shells with -c' allow 'ba"sh" -c "rm x"'
}

@test "wrappers: long options and clusters with a separate operand" {
  expect_modes 'Do not use eval' 'Do not use eval' 'nice --adjustment 5 eval ls' 'exec -ca x eval ls'
}

@test "env -S forms parse the split string as the command" {
  expect_modes 'Do not use eval' 'Do not use eval' \
    'env --split-string "eval ls"' 'env -S"eval ls"' 'env -iS eval ls'
}

# ============================================================
# Every simple command is resolved, not just the first
# ============================================================

@test "rule 3b: eval in any command segment denies (default and auto)" {
  expect_modes 'Do not use eval' 'Do not use eval' \
    'true && eval foo' $'true\neval foo' 'ls; eval foo' 'ls | eval foo' \
    'false || eval foo' '( eval foo )' '(eval foo)' '{ eval foo; }' '! eval foo' \
    'ls 2>&1; eval foo' 'if true; then eval foo; fi' 'for f in a; do eval "$f"; done'
}

@test "rule 3b: eval behind a leading redirection denies" {
  expect_modes 'Do not use eval' 'Do not use eval' \
    '2>/dev/null eval ls' '> out eval ls' '2>&1 eval ls'
}

@test "rule 3a: shell -c in a later segment denies in default mode only" {
  expect_modes 'shells with -c' allow "ls && bash -c 'echo hi'" "true; sh -c 'ls'"
}

@test "wrappers: timeout and sudo are skipped with their options" {
  expect_modes 'Do not use eval' 'Do not use eval' \
    'timeout 5 eval ls' 'timeout -s KILL -k 1 5 eval ls' 'timeout --signal TERM 5s eval ls' \
    'timeout --preserve-status 5 eval ls' 'sudo eval ls' 'sudo -u root eval ls' 'sudo -E -uroot eval ls' \
    'sudo --user root eval ls' 'sudo FOO=1 eval ls' 'timeout 30 eval ls' 'sudo -u me eval ls'
  expect_modes allow allow 'timeout 5 make test' 'sudo -u www ls -la' 'timeout 10s npm test'
}

@test "segments: legitimate commands mentioning eval as an argument stay allowed" {
  expect_modes 'pipes' allow 'git status && git diff' 'echo "eval this" ; ls' 'ls | grep gh' \
    'ls 2>&1 | grep eval' 'echo gh; echo eval' $'# eval and gh here\nls -la\n# gh later\ngit status'
  expect_modes allow allow 'grep -n eval file' 'env FOO=1 npm test' "echo 'a; eval b | gh c'" \
    'echo eval' 'ls -la > out 2>&1'
  expect_modes allow allow $'git commit -F - <<\'EOF\'\nAdd eval support\neval foo\ngh pr create\nEOF'
}

@test "gh and glab are ordinary commands" {
  expect_modes allow allow 'gh pr list' 'glab mr merge 5' 'gh pr create --body "x"'
}

# ============================================================
# Optional config.json (enforce_in_auto)
# ============================================================

@test "config.json enforce_in_auto=true keeps pipe ban in auto mode" {
  mkdir -p "$AI_DEV_TOOLS_CONFIG_HOME/wrangler"
  printf '{"enforce_in_auto": true}\n' > "$AI_DEV_TOOLS_CONFIG_HOME/wrangler/config.json"
  wcmd "ls | grep foo" "auto"
  assert_deny_reason "pipes"
  wcmd "ls | grep foo" "bypassPermissions"
  assert_allow
}

@test "config.json enforce_in_auto=false or {} bypasses pipe ban in auto mode" {
  mkdir -p "$AI_DEV_TOOLS_CONFIG_HOME/wrangler"
  printf '{}\n' > "$AI_DEV_TOOLS_CONFIG_HOME/wrangler/config.json"
  wcmd "ls | grep foo" "auto"
  assert_allow
}

@test "auto mode reads the complete config value stream before enforcing" {
  mkdir -p "$AI_DEV_TOOLS_CONFIG_HOME/wrangler"
  local config="$AI_DEV_TOOLS_CONFIG_HOME/wrangler/config.json"
  printf '%s\n' '{"enforce_in_auto":"true\n"}' '{"enforce_in_auto":""}' > "$config"
  wcmd 'ls | grep foo' auto
  assert_deny_reason 'pipes'

  printf '%s\n' '{"enforce_in_auto":true}' 'broken' > "$config"
  wcmd 'ls | grep foo' auto
  assert_allow
}

@test "WRANGLER_ENFORCE_IN_AUTO env var overrides config.json" {
  mkdir -p "$AI_DEV_TOOLS_CONFIG_HOME/wrangler"
  printf '{"enforce_in_auto": true}\n' > "$AI_DEV_TOOLS_CONFIG_HOME/wrangler/config.json"
  WRANGLER_ENFORCE_IN_AUTO=0 wcmd "ls | grep foo" "auto"
  assert_allow

  printf '{"enforce_in_auto": false}\n' > "$AI_DEV_TOOLS_CONFIG_HOME/wrangler/config.json"
  WRANGLER_ENFORCE_IN_AUTO=1 wcmd "ls | grep foo" "auto"
  assert_deny_reason "pipes"
}

@test "config.json unknown key warns on stderr without failing" {
  mkdir -p "$AI_DEV_TOOLS_CONFIG_HOME/wrangler"
  printf '{"enforce_in_auto": false, "bogus": 1}\n' > "$AI_DEV_TOOLS_CONFIG_HOME/wrangler/config.json"
  local stderr_file="$WRANGLER_TEST_TMPDIR/err.txt"
  local payload
  payload="$(jq -nc --arg c "ls | grep foo" --arg m "auto" '{tool_input: {command: $c}, permission_mode: $m}')"
  run bash -c 'printf "%s" "$1" | "$2" 2>"$3"' bash "$payload" "$WRANGLER_SCRIPT" "$stderr_file"
  assert_allow
  grep -q "unknown config key 'bogus'" "$stderr_file"
}

@test "worked example in skills/wrangler/references/configuration.md loads without warnings" {
  local ref="${BATS_TEST_DIRNAME}/../../wrangler/skills/wrangler/references/configuration.md"
  mkdir -p "$AI_DEV_TOOLS_CONFIG_HOME/wrangler"
  awk '/^```json[ \t]*$/{f=1;next} /^```[ \t]*$/{if(f)exit} f' "$ref" > "$AI_DEV_TOOLS_CONFIG_HOME/wrangler/config.json"
  local stderr_file="$WRANGLER_TEST_TMPDIR/err.txt"
  local payload
  payload="$(jq -nc --arg c "ls | grep foo" --arg m "auto" '{tool_input: {command: $c}, permission_mode: $m}')"
  run bash -c 'printf "%s" "$1" | "$2" 2>"$3"' bash "$payload" "$WRANGLER_SCRIPT" "$stderr_file"
  assert_deny_reason "pipes"
  [[ ! -s "$stderr_file" ]]
}

@test "rule 3a: -c is found in any option cluster" {
  local command
  for command in "bash -euo pipefail -c 'a; b'" "bash -oO pipefail extglob -c 'a'" \
    "bash -ce 'a; b'" "sh -cx 'a'" "bash -co pipefail 'a'"; do
    wcmd "$command"
    assert_deny_reason 'shells'
  done
  for command in 'bash -euo pipefail build.sh -c x' 'bash -x build.sh -ce'; do
    wcmd "$command"
    assert_allow
  done
}

@test "rule 3b: += prefixes and sudo -R/-T operands do not hide the command word" {
  local command
  for command in 'PATH+=:/x eval "$cmd"' 'sudo -T 30 eval x' 'sudo --chroot /srv eval x' 'sudo -nR /srv eval x'; do
    wcmd "$command" auto
    assert_deny_reason 'Do not use eval'
  done
}

@test "a heredoc inside a quoted substitution is data, and still the commit message" {
  wcmd $'git commit -m "$(cat <<\'EOF\'\nReplace "x; eval y" usage\nEOF\n)"' auto
  assert_allow
  wcmd $'git commit -m "$(cat <<\'EOF\'\nSay "hi"\n\nAddress review\nEOF\n)"' auto
  assert_deny_reason 'address review'
  wcmd $'git commit -m "$(cat <<\'EOF\'\nFix "can\'t open"\nEOF\n)" && eval x' auto
  assert_deny_reason 'Do not use eval'
}

@test "an arithmetic shift does not open a heredoc" {
  local command
  for command in $'echo $((1 << 2))\neval x' $'echo "$((1 << 2))"\neval x' $'(( y = 1 << 2 ))\neval x'; do
    wcmd "$command" auto
    assert_deny_reason 'Do not use eval'
  done
}

@test "linter scans a heredoc read through /dev/stdin" {
  wcmd $'git commit -F /dev/stdin <<\'EOF\'\nAddress review\nEOF'
  assert_deny_reason 'address review'
}

@test "linter expands an unquoted ~ in -F" {
  materialize_fixture commit-msg-banned.txt
  HOME="$WRANGLER_TEST_TMPDIR" wcmd 'git commit -F ~/commit-msg-banned.txt'
  assert_deny_reason 'Commit message contains'
}

@test "linter skips an -F file that the same command overwrites first" {
  local path
  path=$(materialize_fixture commit-msg-banned.txt)
  wcmd "printf 'Fix X' > '$path' && git commit -F $path" auto
  assert_allow
  wcmd "printf 'Fix X' >> $path && git commit -F $path" auto
  assert_deny_reason 'Commit message contains'
  wcmd "git commit -F $path && : > $path" auto
  assert_deny_reason 'Commit message contains'
}

@test "a quoted substitution inside arithmetic does not end it" {
  wcmd $'(( y = "$(echo 1)" << 2 ))\neval x' auto
  assert_deny_reason 'Do not use eval'
}

@test "a heredoc in a substitution inside arithmetic is data" {
  wcmd $'echo $(( $(wc -l <<EOF\neval x\nEOF\n) + 1 ))' auto
  assert_allow
  wcmd $'echo $(( $(wc -l <<EOF\nx\nEOF\n) + 1 ))\neval x' auto
  assert_deny_reason 'Do not use eval'
}

@test "a heredoc closed by its delimiter and ) keeps later commands visible" {
  wcmd $'git commit -m "$(cat <<EOF\nmsg\nEOF)" && eval x' auto
  assert_deny_reason 'Do not use eval'
  wcmd $'git commit -m "$(cat <<EOF\nAddress review\nEOF)"' auto
  assert_deny_reason 'address review'
}

@test "the -F overwrite check accepts equal spellings and scans when the directory is uncertain" {
  materialize_fixture commit-msg-banned.txt
  local command
  overwrite() {
    wrangler "$(jq -nc --arg c "$1" --arg d "$WRANGLER_TEST_TMPDIR" '{tool_input:{command:$c}, permission_mode:"auto", cwd:$d}')"
  }
  for command in 'echo x > ./commit-msg-banned.txt && git commit -F commit-msg-banned.txt' \
    'echo x > commit-msg-banned.txt && git commit -F .//./commit-msg-banned.txt' \
    'echo x > commit-msg-banned.txt && git -C . commit -F commit-msg-banned.txt' \
    "cd . && echo x > $WRANGLER_TEST_TMPDIR/commit-msg-banned.txt && git commit -F $WRANGLER_TEST_TMPDIR/commit-msg-banned.txt"; do
    overwrite "$command"
    assert_allow
  done
  for command in '(cd /tmp && date > commit-msg-banned.txt); git commit -F commit-msg-banned.txt' \
    "cd /tmp && date > commit-msg-banned.txt; git commit -F $WRANGLER_TEST_TMPDIR/commit-msg-banned.txt" \
    'date > sub/../commit-msg-banned.txt; git commit -F commit-msg-banned.txt'; do
    overwrite "$command"
    assert_deny_reason 'Commit message contains'
  done
}
