#!/usr/bin/env bash
# Tests for the ccc plugin: the install-check hook and the launcher's flag handling.
# Each check's condition is a single-quoted string that check() evals later.
# shellcheck disable=SC2016,SC2034
set -euo pipefail

plugin="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../ccc" && pwd)"
if ! command -v timeout >/dev/null 2>&1; then
  export PATH="$plugin/../devtools/lib/portable:$PATH"
fi
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

fail=0
check() {
  if eval "$2"; then
    echo "ok   $1"
  else
    echo "FAIL $1"
    fail=1
  fi
}

hook() {
  HOME="$work/home" "$plugin/hooks/install-check" </dev/null
}

# The hook's output: exactly a SessionStart hookSpecificOutput with the note. Codex rejects
# more. Copilot CLI also needs the note at the top level.
shape_ok() {
  python3 - "$@" <<'EOF'
import json, sys
d = json.loads(sys.argv[1])
note = d["hookSpecificOutput"]["additionalContext"]
assert isinstance(note, str) and note
top = {"additionalContext": note} if len(sys.argv) > 2 else {}
assert d == {**top, "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": note}}
EOF
}

# The note text, decoded from the JSON.
note_of() {
  python3 -c 'import json,sys; print(json.loads(sys.argv[1])["hookSpecificOutput"]["additionalContext"])' "$1"
}

src="$plugin/bin/ccc"
tgt="$work/home/.local/bin/ccc"
install_cmd="install -m 755 '$src' '$tgt'"
ask_first="Do not install it without their consent."

mkdir -p "$work/home"
out="$(hook)"
note="$(note_of "$out")"
check "note when ccc is not installed" '[[ $note == *"is not installed at $tgt"* ]]'
check "not installed: hook output shape" 'shape_ok "$out"'
copilot_out="$(CLAUDE_PLUGIN_ROOT=/p COPILOT_PLUGIN_ROOT=/p hook)"
check "Copilot CLI: hook output shape" 'shape_ok "$copilot_out" copilot'
check "not installed: asks first" '[[ $note == *"$ask_first"* && $note == *"Ask the user once, at the start of this session, whether to install it"* ]]'
check "not installed: mkdir command" '[[ $note == *"mkdir -p '"'"'$work/home/.local/bin'"'"'"* ]]'
check "not installed: install command" '[[ $note == *"$install_cmd"* ]]'
check "not installed: no backup" '[[ $note != *"cp -p"* ]]'
check "note recommends disabling on decline" '[[ $note == *"/plugin disable ccc@ai-dev-tools"* ]]'

mkdir -p "$work/home/.local/bin"
printf '#!/bin/sh\necho old\n' >"$tgt"
out="$(hook)"
note="$(note_of "$out")"
check "note when the installed copy differs" '[[ $note == *"differs from the one this plugin ships"* ]]'
check "differs: hook output shape" 'shape_ok "$out"'
check "differs: asks first" '[[ $note == *"$ask_first"* ]]'
check "differs: reserve the backup at install time" '[[ $note == *"mktemp '\''$tgt.bak-XXXXXXXX'\''"* ]]'
check "differs: preserve the old copy before install" '[[ $note == *"cp -p '\''$tgt'\''"* && $note == *"Only after the backup succeeds"* ]]'
check "differs: install command" '[[ $note == *"$install_cmd"* ]]'
check "differs: no mkdir" '[[ $note != *"mkdir -p"* ]]'

mv "$tgt" "$work/home/old-ccc"
ln -s "$work/home/old-ccc" "$tgt"
out="$(hook)"
note="$(note_of "$out")"
check "a symlinked launcher is not replaced" '[[ $note == *"is a symlink"* && $note == *"Do not replace the link"* ]]'
check "symlink: hook output shape" 'shape_ok "$out"'
check "symlink: asks first" '[[ $note == *"$ask_first"* ]]'
check "symlink: no install or backup command" '[[ $note != *"install -m 755"* && $note != *"cp -p"* && $note != *"mkdir -p"* ]]'
rm "$tgt"
ln -s "$work/home/moved-away" "$tgt"
note="$(note_of "$(hook)")"
check "a broken symlink is reported as broken" '[[ $note == *"is a broken symlink"* && $note != *"content differs"* && $note == *"ask whether to restore"*"rm '"'"'$tgt'"'"'"*"$install_cmd"*"Do only what they choose"* && $note == *"$ask_first"* ]]'
rm "$tgt"

cp "$src" "$tgt"
out="$(hook)"
check "silent when the installed copy matches" '[[ -z $out ]]'
chmod u-x "$tgt"
note="$(note_of "$(hook)")"
check "matching nonexecutable launcher offers a consent-gated chmod" '[[ $note == *"not executable"* && $note == *"chmod u+x"* && $note == *"$ask_first"* && ! -x "$tgt" ]]'
rm "$tgt"
mkfifo "$tgt"
check "a FIFO launcher never blocks the hook" 'out="$(HOME="$work/home" timeout 2 "$plugin/hooks/install-check")" && [[ -z $out ]]'
rm "$tgt"
mkdir "$tgt"
check "a directory launcher never produces an install command" '[[ -z $(hook) ]]'
rmdir "$tgt"

out="$(env -i PATH="$PATH" "$plugin/hooks/install-check" </dev/null)"
check "silent without HOME" '[[ -z $out ]]'

for bad in "q'uote" 'd"quote' 'back\slash' $'t\tab'; do
  mkdir -p "$work/$bad"
  out="$(HOME="$work/$bad" "$plugin/hooks/install-check" </dev/null)"
  check "silent for a HOME needing escapes (${bad//$'\t'/<tab>})" '[[ -z $out ]]'
done

# Launcher: stub harnesses on PATH print their arguments.
mkdir -p "$work/stub" "$work/empty" "$work/proj" "$work/repo"
for h in claude copilot codex pi; do
  printf '#!/bin/sh\necho %s "$@"\n' "$h" >"$work/stub/$h"
  chmod +x "$work/stub/$h"
done
# Keep the isolated launcher PATH while using the fixture's Python and Git.
# On macOS, /usr/bin/python3 can be a developer-tools shim.
ln -s "$(command -v python3)" "$work/stub/python3"
ln -s "$(command -v git)" "$work/stub/git"
git -C "$work/repo" init -q
# GIT_CEILING_DIRECTORIES keeps $work/proj outside any repo that encloses the temp dir.
run_in() {
  local dir="$1" path="$2"
  shift 2
  (cd "$dir" && HOME="${CCC_TEST_HOME:-$work/home}" GIT_CEILING_DIRECTORIES="$work" \
    timeout 5 env -u AI_DEV_TOOLS_CONFIG_HOME -u XDG_CONFIG_HOME PATH="$path" COPILOT_HOME="${CCC_TEST_COPILOT_HOME:-}" CODEX_HOME="${CCC_TEST_CODEX_HOME:-}" "$plugin/bin/ccc" "$@" 2>&1)
}
run() { run_in "$work/proj" "$work/stub:/usr/bin:/bin" "$@"; }

# Exit status and output of a run that should be refused.
refused() {
  local rc=0 msg
  msg="$(run "$@")" || rc=$?
  [[ $rc == 2 && $msg == *"only starts interactive sessions"* ]]
}

check "bash syntax" 'bash -n "$plugin/bin/ccc"'
check "claude resumes in auto mode" '[[ $(run) == "claude --permission-mode auto -c" ]]'
check "-n starts a new claude session" '[[ $(run -n) == "claude --permission-mode auto" ]]'
check "pi resumes with -c" '[[ $(run --pi) == "pi -c" ]]'
check "harness subcommands pass through" '[[ $(run --codex login) == "codex login" ]]'
check "a quoted prompt is not a harness subcommand" '[[ $(run "mcp plugin") == "claude --permission-mode auto -c mcp plugin" ]]'
printf '#!/bin/sh\nprintf "%%s\\n" "$NODE_OPTIONS"\n' >"$work/stub/node-env"
chmod +x "$work/stub/node-env"
mv "$work/stub/pi" "$work/stub/pi-args"
mv "$work/stub/node-env" "$work/stub/pi"
check "existing Node options are preserved" '[[ $(NODE_OPTIONS=--use-system-ca run --pi) == "--max-old-space-size=4096 --use-system-ca" ]]'
mv "$work/stub/pi-args" "$work/stub/pi"

check "claude -p is refused" 'refused -p hi'
check "copilot -p is refused" 'refused --copilot -p x'
check "copilot --prompt= is refused" 'refused --copilot --prompt=x'
check "pi -p is refused" 'refused --pi -p x'
check "codex exec is refused" 'refused --codex exec x'
check "codex -p (profile) is not refused" '[[ $(run --codex -n -p work) == "codex --approve-for-me -p work" ]]'

check "-w outside a git repo is dropped and still resumes" '[[ $(run -w) == "claude --permission-mode auto -c" ]]'
check "-w inside a git repo starts a new worktree session" \
  '[[ $(run_in "$work/repo" "$work/stub:/usr/bin:/bin" -w) == "claude -w --permission-mode auto" ]]'
check "codex -w follows -C from outside the repository" \
  '[[ $(run --codex -w -C "$work/repo") == "codex --approve-for-me --worktree -C $work/repo" ]]'
check "codex -w skips a nonrepository -C even from inside Git" \
  '[[ $(run_in "$work/repo" "$work/stub:/usr/bin:/bin" --codex -n -w --cd="$work/proj") == "codex --approve-for-me --cd=$work/proj" ]]'
check "copilot -w does not name the worktree after a prompt" \
  '[[ $(run_in "$work/repo" "$work/stub:/usr/bin:/bin" --copilot -w "fix it") == "copilot fix it --worktree" ]]'
check "copilot -w stays ahead of --" \
  '[[ $(run_in "$work/repo" "$work/stub:/usr/bin:/bin" --copilot -w --model m -- x) == "copilot --model m --worktree -- x" ]]'
check "copilot -w keeps other options and works without any" \
  '[[ $(run_in "$work/repo" "$work/stub:/usr/bin:/bin" --copilot -w -i "fix it") == "copilot -i fix it --worktree" &&
      $(run_in "$work/repo" "$work/stub:/usr/bin:/bin" --copilot -w) == "copilot --worktree" ]]'
check "pi ignores -w" '[[ $(run_in "$work/repo" "$work/stub:/usr/bin:/bin" --pi -w) == "pi -c" ]]'

# Default harness: saved in config.json, and an explicit flag still wins.
conf="$work/home/.config/ai-dev-tools/ccc/config.json"
check "the default harness is claude" '[[ $(run --default-harness) == claude ]]'
check "saving a default harness reports where" '[[ $(run --default-harness copilot) == *"opens copilot by default"*"$conf"* ]]'
check "the saved file is JSON" '[[ $(python3 -c "import json,sys; print(json.load(open(sys.argv[1])))" "$conf") == "{'"'"'default_harness'"'"': '"'"'copilot'"'"'}" ]]'
check "plain ccc opens the saved harness" '[[ $(run) == copilot && $(run --default-harness) == copilot ]]'
check "a harness flag beats the saved default" '[[ $(run --pi) == "pi -c" && $(run --claude -n) == "claude --permission-mode auto" ]]'
check "the saved harness decides which options are refused" 'refused -p hi && run --default-harness=codex >/dev/null && [[ $(run -n -p work) == "codex --approve-for-me -p work" ]]'
check "an unknown harness is refused and changes nothing" \
  'rc=0; msg="$(run --default-harness vim)" || rc=$?; [[ $rc == 2 && $msg == *"unknown harness"* && $(run --default-harness) == codex ]]'
check "--default-harness takes nothing else" 'rc=0; run --default-harness pi -n >/dev/null || rc=$?; [[ $rc == 2 && $(run --default-harness) == codex ]]'
printf '{"default_harness": "vim"}\n' >"$conf"
check "a bad saved value opens claude and says so" '[[ $(run -n) == *"unknown harness '"'"'vim'"'"'"*"claude --permission-mode auto" ]]'
rm "$conf"

check "-- passes -n through and still resumes" '[[ $(run -- -n) == "claude --permission-mode auto -c -- -n" ]]'
check "-- -p is not refused" '[[ $(run -- -p) == "claude --permission-mode auto -c -- -p" ]]'

check "a missing harness exits 127" \
  'rc=0; msg="$(run_in "$work/proj" "$work/empty")" || rc=$?; [[ $rc == 127 && $msg == *"is not installed or not on PATH"* ]]'

# Copilot: the sidebar index for this folder lists sessions; the one with the newest
# user.message wins, even when another session's file was written more recently.
check "copilot without an index starts plainly" '[[ $(run --copilot) == "copilot" ]]'
python3 - "$work/home" "$work/proj" <<'EOF'
import hashlib, json, os, sys
from datetime import datetime, timezone
home, proj = sys.argv[1], sys.argv[2]
cp = os.path.join(home, ".copilot")
os.makedirs(os.path.join(cp, "sidebar-sessions-state"), exist_ok=True)
def epoch(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()
def session(sid, events, mtime):
    d = os.path.join(cp, "session-state", sid)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "events.jsonl")
    with open(p, "w") as f:
        for typ, ts in events:
            f.write(json.dumps({"type": typ, "timestamp": ts + "Z"}, separators=(",", ":")) + "\n")
    os.utime(p, (epoch(mtime), epoch(mtime)))
# older-msg: latest file write, but its last user message is older.
session("older-msg", [("user.message", "2026-01-31T12:00:00"), ("assistant.message", "2026-03-01T00:00:00")],
        "2026-03-01T00:00:01")
session("newer-msg", [("user.message", "2026-01-15T00:00:00")], "2026-01-15T00:00:01")
p = os.path.join(cp, "session-state", "newer-msg", "events.jsonl")
with open(p, "ab") as f:
    f.write(b'{"type":"user.message","timestamp":"\xff"}\n')
    f.write(b'{"type": "user.message", "timestamp": "2026-02-01T00:00:00Z"}\n')
    f.write(b'{"type":"user.message","timestamp":"2026-01-31T00:00:00Z"}\n')
os.utime(p, (epoch("2026-01-15T00:00:01"),) * 2)
os.makedirs(os.path.join(cp, "session-state", "named-pipe"))
os.mkfifo(os.path.join(cp, "session-state", "named-pipe", "events.jsonl"))
for cwd in dict.fromkeys([proj, os.path.realpath(proj)]):
    idx = os.path.join(cp, "sidebar-sessions-state", hashlib.sha256(cwd.encode()).hexdigest() + ".json")
    with open(idx, "w") as f:
        json.dump({"sessionIds": ["older-msg", "newer-msg", "no-events", "named-pipe", None, {}, "../../other"]}, f)
EOF
check "copilot resumes the session with the newest user message" '[[ $(run --copilot) == "copilot --resume=newer-msg" ]]'
check "copilot -n skips the lookup" '[[ $(run --copilot -n) == "copilot" ]]'
mv "$work/home/.copilot" "$work/custom-copilot"
check "copilot honors a custom session store" '[[ $(CCC_TEST_COPILOT_HOME="$work/custom-copilot" run --copilot) == "copilot --resume=newer-msg" ]]'
check "copilot does not resume a thread from another store" '[[ $(run --copilot) == "copilot" ]]'
mv "$work/custom-copilot" "$work/home/.copilot"
for idx in "$work/home/.copilot/sidebar-sessions-state/"*.json; do
  rm "$idx"
  mkfifo "$idx"
done
check "copilot skips an index that is a FIFO" 'out="$(run --copilot)" && [[ $out == copilot ]]'
rm -rf "$work/home/.copilot"

# Codex: one thread row in a synthetic state_5.sqlite, varied per case.
codex_db() {
  python3 - "${CCC_TEST_CODEX_HOME:-$work/home/.codex}" "$(cd "${CCC_TEST_PROJECT:-$work/proj}" && pwd -P)" "$@" <<'EOF'
import os, sqlite3, sys
codex, proj, cwd_kind, archived, rollout_kind = sys.argv[1:6]
os.makedirs(codex, exist_ok=True)
db = os.path.join(codex, "state_5.sqlite")
if os.path.exists(db):
    os.remove(db)
rollout = os.path.join(codex, "rollout-t1.jsonl")
if rollout_kind == "present":
    open(rollout, "w").close()
elif os.path.exists(rollout):
    os.remove(rollout)
c = sqlite3.connect(db)
c.execute("create table threads (id text, rollout_path text, cwd text, source text, originator text, "
          "archived integer, first_user_message text, recency_at integer, updated_at integer)")
c.execute("insert into threads values (?, ?, ?, 'cli', 'codex-tui', ?, 'hello', 200, 100)",
          ("t1", rollout, proj if cwd_kind == "here" else "/elsewhere", int(archived)))
c.commit()
c.close()
EOF
}
codex_db here 0 present
check "codex resumes the matching thread" '[[ $(run --codex) == "codex resume --approve-for-me t1" ]]'
check "codex help stays top-level with a resumable thread" '[[ $(run --codex --help) == "codex --help" ]]'
python3 - "$work/home/.codex/state_5.sqlite" <<'EOF'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("alter table threads rename to newer_threads")
    db.execute("create table threads as select id, rollout_path, cwd, source, originator, "
               "archived, first_user_message, updated_at from newer_threads")
EOF
check "codex resumes threads with updated_at in an older schema" '[[ $(run --codex) == "codex resume --approve-for-me t1" ]]'
python3 - "$work/home/.codex/state_5.sqlite" <<'EOF'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("update newer_threads set originator = null")
    db.execute("drop table threads")
    db.execute("alter table newer_threads rename to threads")
EOF
check "codex resumes a thread stored before the originator was recorded" '[[ $(run --codex) == "codex resume --approve-for-me t1" ]]'
python3 - "$work/home/.codex/state_5.sqlite" <<'EOF'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("alter table threads rename to newer_threads")
    db.execute("create table threads as select id, rollout_path, cwd, source, "
               "archived, first_user_message, updated_at from newer_threads")
EOF
check "codex resumes threads in a store without an originator column" '[[ $(run --codex) == "codex resume --approve-for-me t1" ]]'
python3 - "$work/home/.codex/state_5.sqlite" <<'EOF'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("update threads set source = 'vscode'")
EOF
check "codex skips another client's thread in a store without an originator column" '[[ $(run --codex) == "codex --approve-for-me" ]]'
codex_db here 0 present
check "codex global options before a subcommand pass through" '[[ $(run --codex --profile work login) == "codex --profile work login" ]]'
check "codex exec after a global option is still refused" 'refused --codex -p work exec x'
CCC_TEST_CODEX_HOME="$work/custom-codex" CCC_TEST_PROJECT="$work/repo" codex_db here 0 present
check "codex honors the chosen store and requested working directory" '[[ $(CCC_TEST_CODEX_HOME="$work/custom-codex" run --codex -C ../repo) == "codex resume --approve-for-me t1 -C ../repo" ]]'
check "codex --cd= uses the requested working directory" '[[ $(CCC_TEST_CODEX_HOME="$work/custom-codex" run --codex --cd="$work/repo") == "codex resume --approve-for-me t1 --cd=$work/repo" ]]'
check "codex never resumes a current-directory thread for a different directory" '[[ $(run --codex --cd "$work/repo") == "codex --approve-for-me --cd $work/repo" ]]'
special_home="$work/home #?%"
mv "$work/home" "$special_home"
# Rollout paths are absolute, so keep the old home accessible for the test fixture.
ln -s "$special_home" "$work/home"
check "codex opens a home path with SQLite URI punctuation" \
  '[[ $(CCC_TEST_HOME="$special_home" run --codex) == "codex resume --approve-for-me t1" ]]'
rm "$work/home"
mv "$special_home" "$work/home"
for module in json hashlib sqlite3 os; do
  printf 'open(%s, "w").close()\n' "'$work/project-code-ran'" >"$work/proj/$module.py"
done
check "session lookups never import the project's modules" \
  '[[ $(run --codex) == "codex resume --approve-for-me t1" && $(run --copilot) == copilot && ! -e "$work/project-code-ran" ]]'
rm "$work/proj/"*.py
codex_db here 1 present
check "codex skips an archived thread" '[[ $(run --codex) == "codex --approve-for-me" ]]'
codex_db other 0 present
check "codex skips a thread from another folder" '[[ $(run --codex) == "codex --approve-for-me" ]]'
codex_db here 0 missing
check "codex skips a thread whose rollout file is gone" '[[ $(run --codex) == "codex --approve-for-me" ]]'

exit "$fail"
