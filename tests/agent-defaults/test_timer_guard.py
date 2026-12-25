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
    "ls -la",
    "sleep 5; cat log",
    "timeout 5 sleep 60",
    "timeout 5 tail -f log",
    "sleep 60 &",
    "(sleep 60; notify) &",
    "bash -c 'sleep 60' &",
    "./job & wait",
    "sleep 60 & ./job & wait",
    "until grep -q '^exit ' log; do sleep 2; done",
    'timeout 540 bash -c \'until grep -q "^exit " "$1"; do sleep 2; done\' _ "$log"; tail log',
    "timeout 300 bash -c 'until ! (exec 3<>/dev/tcp/127.0.0.1/80); do sleep 20; done'",
    "until [ -s out ]; do sleep 15; done",
    "for i in $(seq 30); do curl -sf url && break; sleep 10; done",
    "while true; do grep -q done log && break; sleep 10; done",
    "while true; do if grep -q done log; then exit; fi; sleep 10; done",
    "for i in $(seq 20); do [ -f done ] || sleep 10; done",
    "for i in $(seq 20); do grep -q ok log || { echo no; sleep 10; }; done",
    "while kill -0 $pid 2>/dev/null; do sleep 10; done",
    "while pgrep -x cargo >/dev/null; do sleep 10; done",
    "for f in a b; do ./send $f; sleep 20; done",
    "for i in $(seq 30); do free -m; sleep 1; done",
    "tail --pid=12 -f log",
    "while ps -p 12 > /dev/null; do sleep 5; done",
    "while tasklist.exe | grep -q App.exe; do sleep 5; done",
    "tail --pid 12 -f log",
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
CALL = {"session_id": "s", "cwd": "/x", "hook_event_name": "PreToolUse"}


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
    assert len(decision["permissionDecisionReason"]) < 600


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


def test_hook_allows_without_python(tmp_path):
    (tmp_path / "cat").symlink_to(shutil.which("cat"))
    result = run_hook(
        {"tool_name": "Bash", "tool_input": {"command": "sleep 60"}}, PATH=str(tmp_path)
    )
    assert (result.returncode, result.stdout) == (0, "")


def test_pi_extension(tmp_path):
    if not shutil.which("node"):
        pytest.skip("node not installed")
    script = """
const { default: extension } = await import(process.argv[1]);
let handler;
extension({ on: (name, fn) => { if (name === "tool_call") handler = fn; } });
const call = (toolName, command) => handler({ toolName, input: { command } }) ?? null;
console.log(JSON.stringify([
  call("bash", "sleep 60"), call("bash", "ls"), call("write", "sleep 60")]));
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
    blocked, plain, other_tool = json.loads(result.stdout)
    assert blocked["block"] is True and "waits out a clock" in blocked["reason"]
    assert plain is None and other_tool is None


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
