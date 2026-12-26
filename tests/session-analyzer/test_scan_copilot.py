"""One Copilot CLI archive with exact totals that were worked out by hand."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from synthetic_archive import Archive


def event(uid: str, stamp: str, kind: str, data: Any, **extra: Any) -> dict:
    when = {"timestamp": f"2026-02-{stamp}Z"}
    return {"id": uid, "type": kind, "data": data, **when, **extra}


def start(key: str, stamp: str, tool: str, arguments: Any, **data: Any) -> dict:
    data = {"turnId": "1", **data, "toolCallId": key, "toolName": tool}
    return event(
        f"{key}-s", stamp, "tool.execution_start", {**data, "arguments": arguments}
    )


def end(key: str, stamp: str, success: bool = True, **data: Any) -> dict:
    data = {"toolCallId": key, "success": success, **data}
    return event(f"{key}-e", stamp, "tool.execution_complete", data)


def usage(uid: str, stamp: str, model: str, **counts: int) -> dict:
    return event(
        uid, stamp, "session.usage_record", {"usage": {"model": model, **counts}}
    )


FIRST = event(
    "start", "03T10:00:00", "session.start", {"context": {"cwd": "/work/alpha"}}
)
SHARED = (
    event("p1", "03T10:00:01", "user.message", {"content": "Thanks"}),
    start("c1", "03T10:01:00", "view", {"path": "/work/alpha/a.py"}),
    end("c1", "03T10:01:01", result={"content": "text"}),
    # Starts before midnight and fails after it.
    start("c5", "03T23:59:55", "bash", {"command": "make x"}, turnId=None, model="m"),
    end("c5", "04T00:00:05", shellExecution={"exitCode": 3}),
)


def write_sessions(archive: Archive) -> None:
    archive.write(
        "one/events.jsonl",
        FIRST,
        *SHARED[:3],
        event("p2", "03T10:01:02", "user.message", {"content": "x", "source": "skill"}),
        event("p3", "03T10:01:02", "user.message", {"content": "x", "isAutopilotContinuation": True}),
        event("p4", "03T10:01:02", "user.message", {"content": "x"}, agentId="helper"),
        usage("u1", "03T10:02:00", "github/claude-opus-5.5-high", inputTokens=100, cacheReadTokens=60, cacheWriteTokens=30, outputTokens=5),
        usage("u2", "03T10:02:01", "gemini-4-pro", inputTokens=5, cacheReadTokens=9),
        event("m1", "03T10:02:02", "assistant.message", {"content": "Hi"}),
        event("m2", "03T10:02:03", "assistant.message", {"content": ""}),
        start("c2", "03T10:03:00", "edit", {"path": "a.py"}),
        end("c2", "03T10:03:01"),
        start("c3", "03T10:03:02", "view", {"path": "/work/alpha/b.py"}),
        end("c3", "03T10:03:03", False, error={"message": "no such thing"}),
        # The read failed, so this edit is blind.
        start("c4", "03T10:03:04", "edit", {"path": "/work/alpha/b.py"}),
        end("c4", "03T10:03:05"),
        start("c6", "03T10:03:06", "bash", {"command": "rm x"}),
        end("c6", "03T10:03:07", False, error={"code": "denied", "message": "nope"}),
        start("c9", "03T10:03:08", "task", {"agent_type": "helper"}),
        # Copilot's own call, and a command that the user ran.
        start("c7", "03T10:03:09", "read_agent", {}, turnId=None),
        end("c7", "03T10:03:10", False),
        end("c8", "03T10:03:11", False),
        *SHARED[3:],
        event("x1", "04T01:00:00", "session.context_changed", {"cwd": "/work/beta"}),
        event("p5", "04T02:00:00", "user.message", {"content": "wrong"}),
        event("k1", "04T02:01:00", "session.compaction_complete", {
            "success": True, "preCompactionTokens": 120_000, "postCompactionTokens": 20_000,
            "attemptMetrics": {"durationMs": 4000},
            "compactionTokensUsed": {"model": "gpt-5.5", "inputTokens": 50, "cacheReadTokens": 10, "outputTokens": 6},
        }),
        event("k2", "04T02:02:00", "session.compaction_complete", {"success": False}),
        event("u3", "04T02:03:00", "session.usage_record", {"usage": "broken"}),
        event("r1", "04T02:04:00", "session.error", {"statusCode": 401, "message": "x"}),
        event("n1", "nonsense", "user.message", {"content": "undated"}),
    )  # fmt: skip


def test_copilot_archive_totals(tmp_path):
    archive = Archive(tmp_path, "copilot")
    write_sessions(archive)
    done = archive.sync()

    assert "copilot: malformed_usage: usage is not an object\n" in done.err
    assert "copilot: invalid_timestamp: event has no usable timestamp\n" in done.err
    assert archive.session("one") == {
        "project": "misc",
        "started_at": "2026-02-03T10:00:00Z",
        "ended_at": "2026-02-04T02:04:00Z",
        "event_count": 32,
        "text_event_count": 6,
        "user_prompt_count": 2,
        "assistant_event_count": 3,
        "tool_call_count": 7,
        "tool_result_count": 6,
        "tool_error_count": 2,
        "input_tokens": 10 + 0 + 40,
        "output_tokens": 11,
        "cache_creation_tokens": 30,
        "cache_read_tokens": 79,
        "models": '["claude-opus-5-5","gemini-4-pro","gpt-5.5"]',
        "providers": '["anthropic","gemini","openai"]',
    }
    assert archive.day("2026-02-03", "alpha") == {
        "tool_calls": 7,
        "reads": 2,
        "edits": 2,
        "edits_blind": 1,
        "bash_calls": 2,
        "agents": 1,
        "user_prompts": 1,
        "positive_words": 1,
        "tool_errors": 2,
        "hook_blocks": 1,
        "assistant_turns": 2,
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_creation_tokens": 30,
        "cache_read_tokens": 69,
    }
    assert archive.day("2026-02-04", "misc") == {
        "user_prompts": 1,
        "frustrated": 1,
        "negative_words": 1,
        "assistant_turns": 1,
        "input_tokens": 40,
        "output_tokens": 6,
        "cache_read_tokens": 10,
    }
    assert archive.errors() == [
        ("2026-02-03", "alpha", "Bash", "hook", 1, 1),
        ("2026-02-03", "alpha", "Bash", "tool", 1, 1),
        ("2026-02-03", "alpha", "Read", "tool", 1, 1),
    ]
    assert archive.commands() == [
        ("2026-02-03", "make x", "failed", "exit code 3", [10.0]),
        ("2026-02-03", "rm", "refused", "permission rule", []),
    ]
    assert archive.rows("SELECT date, skill, calls FROM daily_skill_metrics") == [
        ("2026-02-03", "Task:helper", 1)
    ]
    assert archive.rows("SELECT date, folder, reason, count FROM failed_requests") == [
        ("2026-02-04", "beta", "not signed in", 1)
    ]
    assert archive.rows("SELECT date, folder, tokens_before, tokens_after, seconds FROM compactions") == [
        ("2026-02-04", "beta", 120_000, 20_000, 4.0)
    ]  # fmt: skip


def test_copilot_fork_and_second_computer(tmp_path):
    archive = Archive(tmp_path, "copilot")
    write_sessions(archive)
    fork = (
        # A fork restamps only the first event and keeps all ids.
        {**FIRST, "timestamp": "2026-02-05T09:00:00Z"},
        *SHARED,
        event("f1", "05T09:01:00", "user.message", {"content": "Go on"}),
        start("d1", "05T09:02:00", "edit", {"path": "/work/alpha/a.py"}),
        start("d2", "05T09:02:01", "edit", {"path": "/work/alpha/c.py"}),
    )
    archive.write("a-fork/events.jsonl.gz", *fork)
    archive.write("a-fork/other.jsonl", usage("z", "05T09:00:00", "m", inputTokens=9))
    archive.write("alone/events.jsonl", *fork, host="second")
    archive.sync()

    assert archive.rows(
        "SELECT host, session_count, file_count, warning_count FROM harness_coverage ORDER BY host"
    ) == [("example", 2, 2, 2), ("second", 1, 1, 0)]
    found = archive.session("a-fork")
    assert (found["event_count"], found["user_prompt_count"]) == (4, 1)
    assert found["tool_call_count"] == 2
    assert "tool_result_count" not in found and "input_tokens" not in found
    assert (found["started_at"], found["ended_at"]) == (
        "2026-02-05T09:00:00Z",
        "2026-02-05T09:02:01Z",
    )
    # The read that the fork copied makes one of the edits no blind one.
    day = {"tool_calls": 2, "edits": 2, "edits_blind": 1, "user_prompts": 1}
    assert archive.day("2026-02-05", "alpha") == day
    # Another computer has not seen these events.
    alone = archive.session("alone", "second")
    assert (alone["event_count"], alone["user_prompt_count"]) == (9, 2)
    assert (alone["tool_call_count"], alone["tool_error_count"]) == (4, 1)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("claude-opus-5.5-high", ("anthropic", "claude-opus-5-5")),
        (" openai/gpt-5.6-xhigh ", ("openai", "gpt-5.6")),
        ("gemini-4-flash", ("gemini", "gemini-4-flash")),
        (" ", (None, None)),
        (None, (None, None)),
    ],
)
def test_copilot_model_names(tmp_path, raw, expected):
    assert Archive(tmp_path, "copilot").tool._copilot_model(raw) == expected


@pytest.mark.parametrize(
    ("kinds", "name", "files"),
    [
        (("Add",), "Write", []),
        (("Update",), "Edit", ["/work/alpha/Update.py"]),
        (("Add", "Update"), "Edit", ["/work/alpha/Update.py"]),
        ((), "Edit", []),
    ],
)
def test_patches_that_only_add_files_are_writes(tmp_path, kinds, name, files):
    tool = Archive(tmp_path, "copilot").tool
    patch = "\n".join(f"*** {kind} File: {kind}.py\n+x" for kind in kinds)
    for arguments in (patch, {"patchText": patch}):
        call = tool._agent_call("d", "p", "apply_patch", arguments, "/work/alpha")
        assert (call.name, call.files) == (name, files)
