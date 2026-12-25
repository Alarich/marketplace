"""Which subagents are asked to stay awake, and what every other agent and client gets."""

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "agent-defaults"
sys.path.insert(0, str(PLUGIN / "scripts"))
import keep_warm  # noqa: E402
from timers import waits_on_clock  # noqa: E402

AGENT = "a1"


def tool_use(command="./build", name="Bash"):
    block = {"type": "tool_use", "name": name, "input": {"command": command}}
    return {"type": "assistant", "message": {"content": [block]}}


def text(kind, content):
    return {"type": kind, "isMeta": True, "message": {"content": content}}


CHECK = [
    text("user", "Stop hook feedback:\nCache check: still running."),
    {
        "type": "attachment",
        "attachment": {"blockingError": "Cache check: still running."},
    },
    text("api-request-blob", "Cache check: still running."),
    text("assistant", [{"type": "text", "text": "WAITING"}]),
]


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setattr(keep_warm, "HOLD", 0.05)
    monkeypatch.setattr(keep_warm, "POLL", 0.01)
    return Agent(tmp_path)


class Agent:
    def __init__(self, folder):
        self.folder, self.lines, self.jobs = folder, [], []
        self.background = True

    def start(self, job):
        output = self.folder / "tasks" / f"{job}.output"
        output.parent.mkdir(exist_ok=True)
        output.write_text("working\n")
        note = f"moved to the background (ID: {job}). Output is being written to: {output}. You"
        result = {"type": "tool_result", "content": note}
        self.lines += [tool_use(), {"type": "user", "message": {"content": [result]}}]
        self.jobs.append({"id": job, "type": "shell", "status": "running"})
        return output

    def stop(self, **extra):
        path = self.folder / "agent.jsonl"
        path.write_text("".join(json.dumps(line) + "\n" for line in self.lines))
        own = [{"id": AGENT, "type": "subagent", "status": "running"}]
        return keep_warm.on_stop(
            {
                "agent_id": AGENT,
                "agent_transcript_path": str(path),
                "background_tasks": self.jobs + own * self.background,
                "last_assistant_message": "Waiting for the build.",
                **extra,
            }
        )


def test_asks_a_waiting_agent(agent):
    agent.start("b1")
    question = agent.stop()
    assert question.startswith("Cache check: ") and "cache-timer off" in question


def test_lets_go_without_a_running_command(agent):
    assert agent.stop() is None
    agent.start("b1")
    agent.jobs[0]["status"] = "completed"
    assert agent.stop() is None


@pytest.mark.parametrize("last", ["[exited with code 0]\n", "[killed]"])
def test_lets_go_when_the_command_ends(agent, last):
    agent.start("b1").write_text("x\n" * 500 + last)
    assert agent.stop() is None


def test_output_that_mentions_an_exit_is_no_end(agent):
    agent.start("b1").write_text("[exited with code 0]\nnext step\n")
    assert agent.stop()


def test_stops_asking_at_the_limit_until_a_new_command_starts(agent):
    agent.start("b1")
    agent.lines += CHECK * (keep_warm.LIMIT - 1)
    assert agent.stop(stop_hook_active=True)
    agent.lines += CHECK
    assert agent.stop(stop_hook_active=True) is None
    agent.start("b2")
    assert agent.stop()


def test_off_switch_holds_until_a_new_command_starts(agent):
    agent.start("b1")
    agent.lines += [*CHECK, tool_use("echo cache-timer off")]
    assert agent.stop() is None
    agent.start("b2")
    assert agent.stop()


def test_a_finished_agent_is_not_held(agent):
    agent.start("b1")
    assert agent.stop(last_assistant_message="Waiting for /" + "x" * 400)
    assert agent.stop(last_assistant_message="word " * 51) is None
    agent.lines.append(tool_use(name="SubagentHandback"))
    assert agent.stop() is None


def test_lets_go_when_checks_cannot_be_counted(agent):
    agent.start("b1")
    assert agent.stop(stop_hook_active=True) is None


def test_foreground_agent_waits_inside_a_command(agent):
    agent.background = False
    output = agent.start("b1")
    question = agent.stop()
    assert str(output) in question
    command = question.partition("report then: ")[2]
    assert not waits_on_clock(command)
    output.write_text("result\n[exited with code 3]")
    run = subprocess.run(
        ["bash", "-c", command], capture_output=True, text=True, timeout=5, check=True
    )
    assert "[exited with code 3]" in run.stdout
    assert agent.stop() is None


def test_foreground_agent_has_a_limit_over_all_commands(agent):
    agent.background = False
    for job in range(keep_warm.LIMIT):
        agent.start(f"b{job}")
        assert agent.stop()
        agent.lines += CHECK
    assert agent.stop() is None


@pytest.mark.parametrize(
    "tool_input, timeout",
    [
        ({"command": "make", "timeout": 600000}, 240000),
        ({"command": "make", "timeout": 60000}, None),
        ({"command": "make"}, None),
        ({"command": "make", "timeout": 600000, "run_in_background": True}, None),
        ({"command": "grep -q 'exited with code' x"}, 240000),
    ],
)
def test_long_commands_of_a_subagent_are_shortened(tool_input, timeout):
    answer = run_hook(
        {
            "hook_event_name": "PreToolUse",
            "agent_id": AGENT,
            "tool_name": "Bash",
            "tool_input": tool_input,
        }
    )
    if timeout is None:
        assert answer == ""
        return
    answer = json.loads(answer)["hookSpecificOutput"]
    assert answer["updatedInput"] == {**tool_input, "timeout": timeout}
    assert "permissionDecision" not in answer


STOP = {"hook_event_name": "SubagentStop", "agent_id": AGENT}
LONG = {"command": "make", "timeout": 600000}


@pytest.mark.parametrize(
    "payload",
    [
        # The main agent, Codex and Copilot CLI.
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": LONG},
        {**STOP, "hook_event_name": "PreToolUse", "tool_input": {"command": "make"}},
        STOP,
        {**STOP, "background_tasks": []},
        # A transcript that cannot be read.
        {
            **STOP,
            "agent_transcript_path": "/nonexistent",
            "background_tasks": [{"id": "b1", "type": "shell", "status": "running"}],
        },
        "not json",
    ],
)
def test_hook_leaves_everyone_else_alone(payload):
    assert run_hook(payload) == ""


def test_hook_can_be_turned_off():
    payload = {
        "hook_event_name": "PreToolUse",
        "agent_id": AGENT,
        "tool_input": LONG,
    }
    assert run_hook(payload)
    assert run_hook(payload, CLAUDE_PLUGIN_OPTION_KEEP_WARM="false") == ""


def test_main_prints_the_block(agent, monkeypatch, capsys):
    agent.start("b1")
    agent.stop()
    payload = {
        **STOP,
        "agent_transcript_path": str(agent.folder / "agent.jsonl"),
        "background_tasks": [*agent.jobs, {"id": AGENT, "type": "subagent"}],
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    keep_warm.main()
    assert json.loads(capsys.readouterr().out)["decision"] == "block"


def run_hook(payload, **env):
    base = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_PLUGIN_")}
    result = subprocess.run(
        [str(PLUGIN / "hooks" / "keep-warm")],
        input=payload if isinstance(payload, str) else json.dumps(payload),
        env={**base, "PYTHONDONTWRITEBYTECODE": "1", **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout
