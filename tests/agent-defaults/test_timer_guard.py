"""What the timer guard blocks, and the payload and answer of each harness."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "agent-defaults"
sys.path.insert(0, str(PLUGIN / "scripts"))
from timers import waits_on_clock  # noqa: E402

BLOCKED = [
    "while [ $i -lt 5 ]; do sleep 10; curl -f url || continue; i=$((i+1)); done",
    "while [ $i -lt 5 ]; do i=$((i+1)); flock .lock make || break; done",
    "for i in 1 2 3; do flock .lock make || break; done",
    'cat < "$(flock .lock cat latest)"',
    "make > $(sleep 60; echo log)",
    "i=0; while [ $i -lt 100 ]; do gh pr checks 5 && break; i=$((i+1)); sleep 30; done",
    "i=0; while [ $i -lt 30 ]; do tail -1 log; i=$((i + 1)); sleep 10; done",
    "while [ $i -lt 3 ]; do curl -sf url; sleep 2; done",
    "while [ $n -lt 3 ]; do curl -sf url; i=$((i+1)); sleep 2; done",
    "if [ -f x ]; then sleep 60 & fi; wait",
    "if [ -f x ]; then echo; elif sleep 8; then sleep 3; fi | tail -1",
    "for i in $(seq 100); do echo try $i; gh pr checks 5 && break; sleep 30; done",
    "for i in $(seq 100); do if gh pr checks 5; then break; fi; sleep 30; done",
    "for x in $(until gh api x; do sleep 30; done); do echo $x; done",
    "for x in $(sleep 60; ls); do echo $x; done | cat",
    "if [ -f x ]; then make; else sleep 30; fi",
    "until curl -sf localhost:80; do sleep 1; done",
    "until gh run view 5 | grep -q completed; do sleep 30; done",
    "while true; do gh pr checks 5 && break; sleep 30; done",
    "while true; do out=$(gh pr checks 5); echo $out | grep -q pending || break; sleep 30; done",
    "n=0; until gh pr checks 5; do n=$((n+1)); sleep 20; done",
    "for i in $(seq 30); do curl -sf url && break; sleep 10; done",
    "while true; do if grep -q done log; then exit; fi; sleep 10; done",
    "sleep 9; while true; do curl -sf url && break; sleep 2; done",
    "if true; then flock .lock make; fi",
    "if [ -f x ]; then echo; elif [ -f y ]; then echo; else sleep 60; fi",
    "if ls; then sleep 5; else sleep 8; fi; sleep 3",
    "out=$(flock .lock make)",
    'echo "$(sleep 60)"',
    "timeout 5 echo $(sleep 60)",
    "echo `tail -f log`",
    "echo $(sleep 60) | cat",
    "timeout 30 tail -f build.log",
    "timeout 30 bash -c 'while true; do sleep 5; done'",
    "while true; do bash -c 'sleep 5; tail -1 build.log'; done",
    "while true; do python3 -c 'import time; time.sleep(2)'; done",
    "while true; do read -t 5; done",
    'until [ "`date +%H`" = 17 ]; do sleep 2; done',
    'while [ -z "$(<out)" ]; do sleep 2; done',
    "for i in $(seq 25); do [ -f done ] || sleep 10; done",
    "for i in $(seq 25); do grep -q ok log || { echo no; sleep 10; }; done",
    "for i in $(seq 100); do test -f x && break; sleep 30; done",
    "until grep -q '^exit ' log; do sleep 2; done",
    'timeout 240 bash -c \'until grep -q "^exit " "$1"; do sleep 2; done\' _ "$log"; tail log',
    "until [ -s out ]; do sleep 15; done",
    "while true; do grep -q done log && break; sleep 10; done",
    "while kill -0 $pid 2>/dev/null; do sleep 10; done",
    "while pgrep -x cargo >/dev/null; do sleep 10; done",
    "tail --pid=12 -f log",
    "while ps -p 12 > /dev/null; do sleep 5; done",
    "while tasklist.exe | grep -q App.exe; do sleep 5; done",
    "tail --pid 12 -f log",
    "flock .lock true",
    "flock -w 43200 .lock true",
    "flock -xw60 9",
    "flock --timeout=60 .lock echo -n",
    "flock --timeout 120 .lock true",
    "flock -w $WAIT 9",
    "make; flock 9",
    "tail --pid=$pid -f /dev/null",
    "tail -f --pid=$(cat pid) /dev/null | cat",
    "while test ! -f done; do sleep 15; done",
    'while [[ ! -s result ]]; do sleep "$delay"; done',
    "until grep -q done log; do sleep .5; done",
    "while ! grep -q ready log; do sleep 15; done",
    'until [ "$(date +%H)" = 17 ]; do sleep 2; done',
    "make; while kill -0 $pid; do sleep 1; done",
    "timeout 61 sh -c 'while ps -p 12; do sleep 5; done'",
    "while ps -p 12; do sleep 5; done | cat",
    "while test -f lock; do sleep 2; done & wait",
    "sleep 118",
    "sleep 2m",
    "sleep infinity",
    "cd /x && sleep 118; cat log",
    "sleep 60 2>/dev/null; cat log",
    "sleep 60 | cat",
    "(sleep 60; cat log)",
    "{ sleep 60; }",
    "sleep 6; sleep 6",
    "timeout 200 sleep 178",
    "timeout -k 5 200 sleep 178",
    "sudo -u user nice -n 5 sleep 60",
    "wait_for=5 sleep 60",
    "python -c 'import time; time.sleep(60)'",
    "python3 -c 'from time import sleep; sleep(60); print(1)'",
    "node -e 'setTimeout(()=>{},60000)'",
    "perl -e 'sleep 60'",
    "ruby -e 'sleep(60)'",
    "wsl sleep 60",
    "wsl.exe -d Ubuntu -- bash -lc 'sleep 60; ls'",
    "powershell.exe -Command 'Start-Sleep 60'",
    "pwsh -NoProfile -c 'Start-Sleep -Seconds 60; Get-Date'",
    "for i in 1 2 3; do sleep 60; done",
    "for i in {1..5}; do sleep 5; done",
    "for ((i=0;i<20;i++)); do sleep 10; done",
    "while true; do sleep 30; date; done",
    "while :; do date; sleep 5; done",
    "while sleep 30; do tail -1 log; done",
    "until false; do sleep 10; done",
    "for i in $(seq 20); do sleep 10; tail -1 log; done",
    "for i in $(seq 1 20)\ndo\n  sleep 10\n  tail -1 log | cut -c1-80\ndone",
    "for i in $(seq 20); do tail -1 log || true; sleep 10; done",
    "[ -f x ] || sleep 60",
    "bash -c 'sleep 60; cat x'",
    "tail -f x.md",
    "tail -f /dev/null",
    "tail -n 0 -f /tmp/a.output",
    "tail -20f app.log",
    "timeout 590 tail -n 0 -F /tmp/a.output",
    "ls; sleep 118",
    "tail -3 log; sleep 45; tail -3 log",
    "git commit -m x; sleep 90; tail log",
    "./build > log 2>&1 & sleep 170; tail -2 log",
    "read -t 120",
    "read -rt 60 line",
    "sleep 60 & wait",
    "sleep 60 & wait $!",
    "sleep 118; if grep -q x log; then echo ok; fi",
]
ALLOWED = [
    "while [ $i -lt 5 ]; do i=$((i+1)); curl -X POST url || continue; sleep 2; done",
    "for i in 1 2 3; do flock -n .lock make || break; done",
    'i=0; while test "$i" -lt 3; do curl -X POST "$url"; i=$((i+1)); sleep 2; done',
    "i=0; until [ ${i} -ge 3 ]; do curl -X POST url; sleep 2; i=$(( $i + 1 )); done",
    "if test -f x; then sleep 60 & else wait; fi",
    "if test -f x; then sleep 8; echo; elif sleep 3; then echo; fi | tail -1",
    "grep -m1 ready < <(tail -f log)",
    "cat < $(ls -t | head -1)",
    "for n in $(sleep 6; seq 3); do echo $n; done | sort",
    "for do gh x && break; sleep 9; done",
    "for n in $(seq 100); do gh pr comment $n -b hi || exit 1; sleep 5; done",
    "for n in $(seq 100); do out=$(gh pr view ${n}) || break; sleep 5; done",
    "for x in $(gh pr list); do echo $x; done",
    "if ls; then make; else sleep 5; fi; sleep 20",
    "git commit -m \"$(cat <<'EOF'\nStop `sleep 60` and `flock x y`\nEOF\n)\"",
    "echo '`sleep 60`' $(date) \\`sleep 60\\`",
    "x=$((1 + 2)); while read -r l; do echo $((x)); done < f",
    "timeout 60 bash -c 'until curl -sf localhost:80; do sleep 1; done'",
    "for i in $(seq 20); do curl -sf url && break; sleep 10; done",
    "for pr in $(seq 100); do gh pr comment $pr -b hi; sleep 5; done",
    "while read -r pr; do gh pr merge $pr; sleep 2; done < prs",
    "while true; do if ./next; then sleep 5; fi; done",
    "if ls; then sleep 8; else sleep 8; fi",
    "if ! pgrep app; then ./app & sleep 15; fi; curl url",
    "if ls; then",
    "x=$(sleep 6)",
    "x=$(flock -n .lock make)",
    "x=$(if)",
    "case x in x) sleep 60 ;; esac",
    "timeout 30 bash -c 'for lock in a b; do flock \"$lock\" true; done'",
    "timeout 60 bash -c 'until [ -f a ]; do sleep 1; done; until [ -f b ]; do sleep 1; done' | tee log",
    'while [ "$(./process-next)" = more ]; do sleep 1; done',
    'while [ "`./process-next`" = more ]; do sleep 1; done',
    "timeout 60 bash -c 'for i in $(seq 100); do [ -f x ] && break; sleep 3; done'",
    "make; timeout 60 bash -c 'for i in $(seq 100); do [ -f x ] && break; sleep 3; done'",
    'while read -r -t 5 line; do echo "$line"; done < log',
    "flock -n .lock true",
    "flock -xn 9",
    "flock --nonblock .lock true",
    "flock -u 9",
    "flock --help",
    "flock -w 59.9 .lock true",
    "flock -w0 9",
    "flock --timeout=5 .lock true",
    "flock -w",
    "flock .lock true &",
    "tail --pid=12 -f /dev/null &",
    "tail --pid=12 log",
    "while kill -0 12; do sleep 30; done &",
    "timeout 1m bash -c 'until grep -q ready log; do sleep 15; done'",
    "timeout 60 flock .lock true",
    "timeout 60 tail --pid=12 -f /dev/null",
    "ls -la",
    "sleep 5; cat log",
    "timeout 5 sleep 60",
    "timeout 5 tail -f log",
    "sleep 60 &",
    "(sleep 60; notify) &",
    "bash -c 'sleep 60' &",
    "./job & wait",
    "sleep 60 & ./job & wait",
    "timeout 300 bash -c 'until ! (exec 3<>/dev/tcp/127.0.0.1/80); do sleep 20; done'",
    "for i in $(seq 24); do [ -f done ] || sleep 10; done",
    "for i in $(seq 24); do grep -q ok log || { echo no; sleep 10; }; done",
    "for f in a b; do ./send $f; sleep 20; done",
    "for i in $(seq 30); do free -m; sleep 1; done",
    "tail -f log | grep -m1 done",
    "tail -n 50 log",
    "./server & sleep 15; curl localhost",
    "docker compose up -d && sleep 20 && curl localhost",
    "./recorder & sleep 90; kill %1",
    "while read -t 60 line; do echo $line; done < fifo",
    "read -t 60 line < fifo",
    "echo 'sleep 60'",
    'git commit -m "remove sleep 60; done"',
    "grep -rn 'sleep 60' src",
    "echo ';' sleep 60",
    "cat > run.sh <<'EOF'\nsleep 60\nEOF",
    "cat <<-EOF\n\tsleep 60\n\tEOF\nls",
    "# sleep 60\nls",
    "sleep $DELAY",
    "sleep 60 '",
    "",
]
# The limits: 10 seconds, 60 after work, and how often a loop runs.
BLOCKED += [
    "sleep 10; cat log",
    "make; sleep 60; tail log",
    "make; sleep 1m; tail log",
    "ls || sleep 60",
    "perl -e 'sleep 10'",
    "node -e 'setTimeout(()=>{},10000)'",
    "pwsh -c 'Start-Sleep 10'",
    "pwsh -c 'Start-Sleep -Milliseconds 10000'",
    "python3 -c 'import time; time.sleep(10)'",
    "for i in 1 2 3; do sleep 4; done",
    "for i in $(seq 4); do sleep 3; done",
    "for i in $(seq 2 5); do sleep 3; done",
    "for i in {2..5}; do sleep 3; done",
    "for i in {5..2}; do sleep 3; done",
    "for i; do sleep 60; done",
    "for f in *.log; do sleep 12; done",
    "while true; do tail -f log; done",
]
ALLOWED += [
    "sleep 9; cat log",
    "sleep 9s; cat log",
    "make; sleep 59; tail log",
    "perl -e 'sleep 9'",
    "node -e 'setTimeout(()=>{},9000)'",
    "pwsh -c 'Start-Sleep -Milliseconds 9000'",
    "python3 -c 'import time; time.sleep(9)'",
    "for i in 1 2; do sleep 4; done",
    "for i in $(seq 3); do sleep 3; done",
    "for i in {2..4}; do sleep 3; done",
    # How many files match is unknown, so the loop may run once.
    "for f in *.log; do sleep 6; done",
    "for f in $files; do sleep 6; done",
]
# Quotes, escapes and line breaks. The wait is outside the text here ...
BLOCKED += [
    'echo "a b"; sleep 60',
    'echo "";sleep 60',
    "echo 'a';sleep 60",
    "echo ''; sleep 60",
    'echo \\" ; sleep 60',
    "\\sleep 60",
    "sleep \\\n60",
    "sleep 60 # until it is done",
    "true &&\nsleep 60",
    "sleep 60 |\ncat",
    "cat > x <<'EOF'\nhi\nEOF\nsleep 60",
    "cat << EOF\nhi\nEOF\nsleep 60",
    "cat <<A <<-B\nx\nA\n\ty\n\tB\nsleep 60",
    'bash -c "sleep \\"60\\""',
    'python3 -c "import time; time.sleep(60)"',
    '"C:\\tools\\bash.exe" -c "sleep 60"',
]
# ... and inside it here.
ALLOWED += [
    'echo "now; sleep 60"',
    'echo "say \\"; sleep 60"',
    "echo \\; sleep 60",
    "C:\\tools\\sleep 60",
    "ls # ; sleep 60",
    # An open quote or parenthesis is no command yet.
    'sleep "60',
    'sleep 60; echo "$(cat log"',
    "sleep 60; echo $(echo ' )",
    "sleep 60; echo $(cat log",
]
# What stands in $( ) is one word, and it may do work. The wait is after it.
BLOCKED += [
    f"echo {word};sleep 60"
    for word in (
        "$(pwd)",
        "$(date)",
        "$((1+2))",
        "$(echo $(date))",
        "$(echo ')')",
        "$(echo '')",
        '$(echo ")")',
        '$(echo "")',
        '$(echo "\\")")',
        '$(echo "\\"")',
        "$(echo \\))",
        "<(ls a)",
        '"<("',
    )
]
ALLOWED += ["echo $(./deploy); sleep 15", "echo `./deploy`; sleep 15"]
# Assignments, options and redirects around the wait.
BLOCKED += [
    "x=1; sleep 60",
    "! sleep 60",
    "{ sleep 60; } > log",
    "(sleep 60) 2>/dev/null; cat log",
    "bash -x -c 'sleep 60'",
    "powershell.exe -ExecutionPolicy Bypass -Command 'Start-Sleep 60'",
    "python3 -u -c 'import time; time.sleep(60)'",
    "while timeout 5 true; do sleep 30; done",
]
ALLOWED += [
    "x=$(./deploy); sleep 15; curl localhost",
    "bash -l run.sh -c 'sleep 60'",
    "bash -c",
    "sleep_for() { sleep 60; }",
    "./recorder & sleep 90; sudo kill %1",
    "./recorder & sleep 90; until kill %1; do sleep 1; done",
]
# A short wait stays short, whatever stands beside it.
ALLOWED += [
    f"sleep 9; {command}"
    for command in (
        "x=1; ls",
        "echo hi; ls",
        "ls; sleep 9",
        "wait",
        "tail -5 log",
        "ls $(./build)",
        "sleep $DELAY",
        "pwsh -c Start-Sleep",
        "read line",
        "tail -f log | grep -m1 done",
        "python3 -c 'print(1)'",
        "./server & ls",
        "./a | ./b",
        "for i in 1 2; do date; done",
        "while true; do ./try && break; sleep 2; done",
        "if grep -q x log; then echo ok; fi",
    )
] + ["sleep 9 | cat"]
CALL = {"session_id": "s", "cwd": "/x", "hook_event_name": "PreToolUse"}


BLOCKED += [
    "while true; do sleep 5; tail -1 log; done",
    "until false; do free -m; sleep 1; done",
    "bash -euo pipefail -c 'sleep 60'",
    "bash +o history -c 'sleep 60'",
    "timeout --signal KILL 200 sleep 60",
    "timeout --kill-after 5 200 sleep 60",
    "python3.12 -c 'import time; time.sleep(60)'",
    "> log; sleep 118",
]
ALLOWED += [
    # Something else ends these endless loops, or they do work.
    "timeout 60 bash -c 'while true; do free -m; sleep 1; done'",
    "while true; do ./step; sleep 5; done",
    "while true; do free -m; done",
    "bash -euo pipefail script.sh -c 'sleep 60'",
    "> log; ./work; sleep 15",
]


@pytest.mark.parametrize("command", BLOCKED)
def test_blocked(command):
    assert waits_on_clock(command)


@pytest.mark.parametrize("command", ALLOWED)
def test_allowed(command):
    assert not waits_on_clock(command)


def run_hook(payload, **env):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [str(PLUGIN / "hooks" / "timer-guard")],
        input=text,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **env},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "tool_input",
    [
        # Claude Code, Copilot CLI and Codex, as recorded from each client.
        {"command": "sleep 60", "description": "x", "run_in_background": False},
        {"command": "sleep 60", "description": "x", "mode": "sync"},
        {"command": "sleep 60"},
    ],
    ids=["claude", "copilot", "codex"],
)
def test_hook_denies(tool_input):
    result = run_hook({**CALL, "tool_name": "Bash", "tool_input": tool_input})
    assert result.returncode == 0
    answer = json.loads(result.stdout)
    # Codex rejects an answer with fields it does not know.
    assert set(answer) == {"hookSpecificOutput"}
    decision = answer["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    reason = decision["permissionDecisionReason"]
    assert len(reason) < 600
    assert "background" in reason and "End the turn" in reason
    assert "timeout 240" not in reason and "while ps" not in reason


@pytest.mark.parametrize(
    "payload",
    [
        {
            "tool_name": "Bash",
            "tool_input": {"command": "sleep 60", "run_in_background": True},
        },
        {"tool_name": "Bash", "tool_input": {"command": "sleep 60", "mode": "async"}},
        {
            "tool_name": "Monitor",
            "tool_input": {"command": "while true; do sleep 30; date; done"},
        },
        {"tool_name": "Bash", "tool_input": {"command": "sleep 3; ls"}},
        {"tool_name": "Bash", "tool_input": "sleep 60"},
        {"tool_name": "Bash", "tool_input": {"command": ["sleep", "60"]}},
        "not json: sleep 60",
        "",
    ],
)
def test_hook_allows_silently(payload):
    result = run_hook(payload)
    assert (result.returncode, result.stdout) == (0, "")


@pytest.mark.parametrize(
    "command, starts",
    [
        ("tail -f log", True),
        ("tail.exe -f log", True),
        ("'tail' -f log", True),
        ("tail\t-f log", True),
        ("cat details.json tailwind.config.js", False),
    ],
)
def test_hook_starts_python_only_for_a_tail_command(command, starts, tmp_path):
    (tmp_path / "cat").symlink_to(shutil.which("cat"))
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    assert bool(run_hook(payload).stdout) is starts
    # Without Python the hook complains exactly when it wanted to start it.
    assert bool(run_hook(payload, PATH=str(tmp_path)).stderr) is starts


def test_hook_reads_the_whole_command():
    """Quotes and line breaks arrive as JSON escapes and must still count."""
    for command, denied in (('echo "a"\nsleep 60', True), ('echo "\nsleep 60"', False)):
        result = run_hook({"tool_name": "Bash", "tool_input": {"command": command}})
        assert (result.returncode, bool(result.stdout)) == (0, denied)


def test_hook_allows_without_python(tmp_path):
    (tmp_path / "cat").symlink_to(shutil.which("cat"))
    result = run_hook(
        {"tool_name": "Bash", "tool_input": {"command": "sleep 60"}}, PATH=str(tmp_path)
    )
    assert (result.returncode, result.stdout) == (0, "")
    assert "timer-guard:" in result.stderr


def test_pi_extension(tmp_path):
    if not shutil.which("node"):
        pytest.skip("node not installed")
    script = """
const { default: extension } = await import(process.argv[1]);
let handler;
extension({ on: (name, fn) => { if (name === "tool_call") handler = fn; } });
const call = (toolName, command, options) => handler({ toolName, input: { command, ...options } }) ?? null;
console.log(JSON.stringify([
  call("bash", "sleep 60"), call("bash", "flock .lock true"),
  call("bash", "tail --pid=12 -f /dev/null"), call("bash", "while ps -p 12; do sleep 5; done"),
  call("bash", "ls"), call("write", "sleep 60"), call("bash", "flock .lock true &"),
  call("bash", "flock .lock true", {mode: "async"}),
  call("bash", "flock .lock true", {run_in_background: true})]));
"""
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            script,
            str(PLUGIN / "pi/timer-guard.js"),
        ],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    results = json.loads(result.stdout)
    for blocked in results[:4]:
        assert blocked["block"] is True and "waits out a clock" in blocked["reason"]
    assert results[4:] == [None] * 5


@pytest.mark.parametrize(
    "value, denies", [(None, False), ("false", False), ("true", True)]
)
def test_permission_prompts_are_denied_only_when_asked(value, denies):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_PLUGIN_")}
    if value:
        env["CLAUDE_PLUGIN_OPTION_DENY_PERMISSION_PROMPTS"] = value
    result = subprocess.run(
        [str(PLUGIN / "hooks" / "deny-permission-prompts")],
        input="{}",
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert bool(result.stdout) is denies
    if denies:
        decision = json.loads(result.stdout)["hookSpecificOutput"]["decision"]
        assert decision["behavior"] == "deny"


def test_antigravity_native_hook():
    call = {"name": "run_command", "args": {"CommandLine": "sleep 10"}}
    denied = json.loads(run_hook({"toolCall": call}).stdout)
    assert denied["decision"] == "deny" and "Blocked" in denied["reason"]
    call["args"] = {"CommandLine": "echo hello"}
    assert not run_hook({"toolCall": call}).stdout
