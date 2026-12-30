"""Which subagents are asked to stay awake, and what every other agent and client gets."""

import io
import json
import os
import subprocess
import sys
import time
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
        ["bash", "-c", command], capture_output=True, text=True, timeout=60, check=True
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


@pytest.mark.parametrize(
    ("tool_input", "timeout"),
    [
        ({"command": "make", "timeout": 240000}, None),
        ({"command": "make", "timeout": 240001}, 240000),
        ({"command": "make", "timeout": 600000, "run_in_background": True}, None),
        ({"command": "make"}, None),
        # The command that the hook itself gives out may have no timeout, or a short one.
        ({"command": "grep 'exited with code' x"}, 240000),
        ({"command": "grep 'exited with code' x", "timeout": 1000}, 240000),
    ],
)
def test_the_longest_wait_in_one_command(tool_input, timeout):
    expected = None if timeout is None else {**tool_input, "timeout": timeout}
    assert keep_warm.cap(tool_input) == expected


class Clock:
    """Time that passes only while the hook sleeps."""

    def __init__(self, then=lambda now: None):
        self.now, self.then = 0.0, then

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        assert seconds > 0
        self.now += seconds
        self.then(self.now)


def test_the_stop_is_held_for_four_minutes(tmp_path, monkeypatch):
    waiting = Agent(tmp_path)
    waiting.start("b1")
    clock = Clock()
    monkeypatch.setattr(keep_warm, "time", clock)
    # Longer would lose the cache, which lives for 5 minutes. 10 questions make 40.
    assert "should end within 40 minutes" in waiting.stop()
    assert clock.now == 240


def test_a_command_that_ends_meanwhile_lets_go_at_once(tmp_path, monkeypatch):
    waiting = Agent(tmp_path)
    waiting.start("b1")
    output = waiting.start("b2")

    def then(now):
        if now >= 30:
            output.write_text("[exited with code 0]")

    clock = Clock(then)
    monkeypatch.setattr(keep_warm, "time", clock)
    assert waiting.stop() is None
    assert 30 <= clock.now <= 35


def test_ten_questions_and_no_more(agent):
    agent.start("b1")
    # Messages that only mention an output file are no questions.
    agent.lines += [text("user", "Output is being written to: a file")] * 20
    agent.lines += CHECK * 9
    assert agent.stop()
    agent.lines += CHECK
    assert agent.stop() is None


def test_a_report_has_more_than_fifty_words(agent):
    agent.start("b1")
    assert agent.stop(last_assistant_message="word " * 50)
    assert agent.stop(last_assistant_message="word " * 51) is None


def test_an_output_folder_with_other_letters(agent):
    agent.folder /= "b\u00fccher und mehr"
    agent.folder.mkdir()
    output = agent.start("b1")
    assert agent.stop()
    output.write_text("[exited with code 0]")
    assert agent.stop() is None


def test_a_missing_output_file_is_no_end(agent):
    agent.start("b1").unlink()
    assert agent.stop()


@pytest.mark.parametrize(
    "change",
    [{"agent_id": None}, {"hook_event_name": "Stop"}, {"hook_event_name": "Other"}],
)
def test_only_the_stop_of_a_subagent_is_held(agent, monkeypatch, capsys, change):
    agent.start("b1")
    agent.stop()
    payload = {
        **STOP,
        "agent_transcript_path": str(agent.folder / "agent.jsonl"),
        "background_tasks": [*agent.jobs, {"id": AGENT, "type": "subagent"}],
        **change,
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    keep_warm.main()
    assert capsys.readouterr().out == ""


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


def seconds_ago(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - seconds))


def command_after(folder, ages, tool_input, sub="subagents", position=1, wrote=1):
    """What the hook answers when the agent's replies were written so many seconds ago.

    Each reply has two commands. The hook runs for the one at `position` of the
    newest. No result is there: a hook can start before the last one is written.
    """
    path = folder / "session" / sub / f"agent-{AGENT}.jsonl"
    path.parent.mkdir(parents=True)
    lines = []
    for number, age in enumerate(ages):
        for block in (0, 1):
            line = tool_use('echo "assistant"')
            line["message"]["id"] = f"msg_{number}"
            line["message"]["content"][0]["id"] = f"toolu_{number}_{block}"
            lines.append({**line, "timestamp": seconds_ago(age + wrote * (1 - block))})
        lines.append({"type": "user", "message": {"content": '"assistant"'}})
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    payload = {
        "hook_event_name": "PreToolUse",
        "agent_id": AGENT,
        "transcript_path": f"{folder}/session.jsonl",
        "tool_use_id": f"toolu_{len(ages) - 1}_{position}",
        "tool_input": tool_input,
    }
    answer = keep_warm.on_command(payload)
    # The hook runs the same code with the Python of the system, which can be old.
    printed = run_hook(payload)
    output = json.loads(printed)["hookSpecificOutput"] if printed else {}
    assert output.keys() - {"hookEventName"} == (answer or {}).keys()
    return answer


WAIT = {"command": "./wait", "timeout": 230000}


@pytest.mark.parametrize("tool_input", [WAIT, {"command": "make"}])
@pytest.mark.parametrize("sub", ["subagents", "subagents/workflows/w1"])
def test_a_second_wait_in_one_reply_is_put_off(tmp_path, tool_input, sub):
    answer = command_after(tmp_path, [900, 231], tool_input, sub)
    assert answer["permissionDecision"] == "deny"
    assert "took 3 minutes" in answer["permissionDecisionReason"]
    assert "updatedInput" not in answer


@pytest.mark.parametrize(
    ("tool_input", "seconds"),
    [
        (WAIT, 100),
        ({"command": "make"}, 100),
        ({"command": "ls", "timeout": 9000}, None),
    ],
)
def test_later_commands_get_what_is_left(tmp_path, tool_input, seconds):
    answer = command_after(tmp_path, [900, 140], tool_input)
    if seconds is None:
        assert answer is None
        return
    assert "permissionDecision" not in answer
    assert seconds - 5 <= answer["updatedInput"]["timeout"] / 1000 <= seconds
    assert answer["updatedInput"]["command"] == tool_input["command"]


def test_a_reply_that_is_not_in_the_transcript_yet_is_new(tmp_path):
    assert command_after(tmp_path, [900, 231], WAIT, position=2) is None


def test_the_time_to_write_a_reply_does_not_count(tmp_path):
    assert command_after(tmp_path, [900, 2], {"command": "ls"}, wrote=280) is None


def test_a_command_that_took_long_to_write_is_run(tmp_path):
    assert command_after(tmp_path, [900, 280], {"command": "make"}, position=0) is None


def test_without_a_transcript_each_command_is_still_shortened(monkeypatch, capsys):
    payload = {
        "hook_event_name": "PreToolUse",
        "agent_id": AGENT,
        "transcript_path": "/nonexistent.jsonl",
        "tool_use_id": "toolu_1",
        "tool_input": LONG,
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    keep_warm.main()
    answer = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert answer["updatedInput"]["timeout"] == 240000


def test_a_new_reply_has_the_full_time(tmp_path):
    assert command_after(tmp_path, [900, 2], {"command": "make"}) is None


def test_a_background_command_may_start_at_any_time(tmp_path):
    job = {"command": "make", "run_in_background": True}
    assert command_after(tmp_path, [280], job) is None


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
