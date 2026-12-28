"""Pi archives with exact totals that were worked out by hand."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from synthetic_archive import Archive

MORNING = 1770184800000  # 2026-02-04T06:00:00Z


def header(sid: str, stamp: str, **extra: Any) -> dict:
    return {
        "type": "session",
        "id": sid,
        "timestamp": f"2026-02-{stamp}Z",
        "cwd": "/work/alpha",
        **extra,
    }


def entry(uid: str, stamp: str, kind: str, **extra: Any) -> dict:
    return {"type": kind, "id": uid, "timestamp": f"2026-02-{stamp}Z", **extra}


def message(uid: str, stamp: str, role: str, content: Any = "", **extra: Any) -> dict:
    return entry(
        uid, stamp, "message", message={"role": role, "content": content, **extra}
    )


def call(key: str, name: str, **arguments: Any) -> dict:
    return {"type": "toolCall", "id": key, "name": name, "arguments": arguments}


def text(value: str) -> list[dict]:
    return [{"type": "text", "text": value}]


@pytest.mark.parametrize(
    "reason",
    [
        "Blocked: this command only waits out a clock. Try again.",
        'Guard "example" blocked transition:\n- check missing',
    ],
)
def test_pi_guard_blocks(tmp_path, reason):
    archive = Archive(tmp_path, "pi")
    archive.write(
        "--work-alpha--/log.jsonl",
        header("log", "03T10:00:00"),
        message("e1", "03T23:59:59", "assistant", [call("k1", "bash", command="sleep 10")]),
        message("e2", "04T00:00:01", "toolResult", text(reason), toolName="bash", toolCallId="k1", isError=True),
    )  # fmt: skip
    archive.sync()
    assert archive.day("2026-02-03", "alpha")["hook_blocks"] == 1
    assert "tool_error_count" not in archive.session("log")
    assert archive.errors() == [("2026-02-03", "alpha", "Bash", "hook", 1, 1)]
    assert archive.commands() == [("2026-02-03", "sleep", "refused", "hook", [])]


def test_pi_scores_only_the_users_part_of_skill_prompts(tmp_path):
    archive = Archive(tmp_path, "pi")
    skill = (
        '<skill name="demo" location="/demo/SKILL.md">\nStop, this is broken\n</skill>'
    )
    archive.write(
        "--work-alpha--/log.jsonl",
        header("log", "03T10:00:00"),
        message("e1", "03T10:00:01", "system", "Stop, this is broken"),
        message("e2", "03T10:00:02", "user", text(skill + "\n\nNice")),
        message("e3", "03T10:00:03", "user", text(skill)),
        message("e4", "03T10:00:04", "user", text("Quoted " + skill)),
        entry(
            "e5",
            "03T10:00:05",
            "custom_message",
            customType="skill-guard",
            content="Stop, this is broken",
        ),
    )
    assert not archive.sync().err
    assert archive.day("2026-02-03", "alpha") == {
        "user_prompts": 3,
        "positive_words": 1,
        "negative_words": 1,
        "frustrated": 1,
    }


def test_pi_archive_totals(tmp_path):
    archive = Archive(tmp_path, "pi")
    model = {"provider": "openai", "model": "gpt-5.5"}
    archive.write(
        "--work-alpha--/log.jsonl",
        header("log", "03T10:00:00"),
        message("e1", "03T10:00:05", "user", "Cool, do it"),
        message(
            "e2", "03T10:01:00", "assistant",
            [
                {"type": "thinking", "thinking": "why"},
                *text("ok"),
                call("k1", "read", path="a.py"),
                call("k2", "bash", command="make x"),
                call("k3", "edit", path="a.py"),
                {"type": "tool_use", "id": "k4", "name": "write", "input": {"file": "b.py"}},
                call("k5", "Task"),
                "odd",
            ],
            usage={"input": 10, "output": 5, "cacheWrite": 3, "cacheRead": 7}, **model,
        ),
        message("e3", "03T10:01:01", "toolResult", text("print()"), toolName="read", toolCallId="k1"),
        message("e4", "03T10:01:30", "toolResult", text("Process exited with code 2"), toolName="bash", toolCallId="k2", isError=True),
        entry("e5", "03T10:02:00", "compaction", tokensBefore=90_000),
        entry("e6", "03T10:02:01", "model_change"),
        message("e7", "03T10:03:00", "assistant", "", stopReason="error", errorMessage="529 overloaded", **model),
        message("e8", "03T10:04:00", "bashExecution", command="ls", output="x"),
        # Starts before midnight and fails after it.
        message("e9", "03T23:59:50", "assistant", [call("k6", "bash", command="make y")], **model),
        message("e10", "04T00:00:10", "toolResult", "", toolName="bash", toolCallId="k6", is_error=True),
        entry("e11", "04T00:01:00", "message", message="bad"),
        {**entry("e12", "04T00:01:00", ""), "type": 5},
        message("e13", "04T00:01:00", "robot"),
        entry("e14", "04T00:01:00", "future"),
        # Some records keep their time only in the message, in milliseconds.
        {"type": "message", "message": {"role": "assistant", "content": "plain", "timestamp": MORNING, "usage": {"input": 1}}},
        {"type": "message", "message": {"role": "assistant", "content": [], "timestamp": 0, "usage": {"input": 100}}},
        "{not-json",
    )  # fmt: skip
    done = archive.sync()

    for code in ("malformed_message", "unknown_role", "invalid_timestamp", "malformed_json"):  # fmt: skip
        assert done.err.count(f"/pi: {code}: ") == 1
    assert done.err.count("/pi: unknown_entry: ") == 2
    assert "invalid_session_header" not in done.err
    assert archive.session("log") == {
        "project": "alpha",
        "started_at": "2026-02-03T10:00:00Z",
        "ended_at": "2026-02-04T06:00:00Z",
        "event_count": 17,
        "text_event_count": 5,
        "user_prompt_count": 1,
        "assistant_event_count": 5,
        "tool_call_count": 7,
        "tool_result_count": 4,
        "tool_error_count": 2,
        "input_tokens": 11,
        "output_tokens": 5,
        "cache_creation_tokens": 3,
        "cache_read_tokens": 7,
        "models": '["gpt-5.5"]',
        "providers": '["openai"]',
    }
    assert archive.day("2026-02-03", "alpha") == {
        "tool_calls": 7,
        "reads": 1,
        "edits": 1,
        "writes": 1,
        "bash_calls": 3,
        "agents": 1,
        "user_prompts": 1,
        "positive_words": 1,
        "tool_errors": 2,
        "assistant_turns": 3,
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_creation_tokens": 3,
        "cache_read_tokens": 7,
    }
    later = {"assistant_turns": 1, "input_tokens": 1}
    assert archive.day("2026-02-04", "alpha") == later
    assert archive.errors() == [("2026-02-03", "alpha", "Bash", "tool", 2, 2)]
    assert archive.commands() == [
        ("2026-02-03", "make x", "failed", "exit code 2", [30.0]),
        ("2026-02-03", "make y", "failed", "failed without a reason", [20.0]),
    ]
    assert archive.rows("SELECT reason, count FROM failed_requests") == [("model overloaded", 1)]  # fmt: skip
    assert archive.rows("SELECT date, session, tokens_before, tokens_after, seconds FROM compactions") == [
        ("2026-02-03", "log", 90_000, None, None)
    ]  # fmt: skip


PARENT = (
    header("parent", "03T10:00:00"),
    message("e1", "03T10:01:00", "user", "shared"),
    message("e2", "03T10:02:00", "assistant", "reply", usage={"input": 10}),
)


def own(*, with_ids: bool) -> tuple[dict, ...]:
    """What the fork at 11:00 adds, and one entry from the moment of the fork."""
    rows = (
        message("n0", "03T11:00:00", "assistant", "same time", usage={"input": 1}),
        message("n1", "03T11:01:00", "user", "after"),
        message("n2", "03T11:02:00", "assistant", "reply", usage={"input": 5}),
    )
    if not with_ids:
        for row in rows:
            del row["id"]
    return rows


@pytest.mark.parametrize(
    ("parent", "ids", "tokens", "prompts"),
    [
        # With the parent in the archive its ids say what was copied.
        ("parent.jsonl", True, 6, 1),
        ("/home/user/.pi/agent/sessions/--work-alpha--/parent.jsonl", True, 6, 1),
        # An entry without an id, or a missing parent, leaves only the time.
        ("parent.jsonl", False, 5, 1),
        ("gone.jsonl", True, 5, 1),
    ],
)
def test_pi_fork_counts_only_its_own_entries(tmp_path, parent, ids, tokens, prompts):
    archive = Archive(tmp_path, "pi")
    archive.write("--work-alpha--/parent.jsonl", *PARENT)
    fork = header("fork", "03T11:00:00", parentSession=parent)
    archive.write("--work-alpha--/zfork.jsonl", fork, *PARENT[1:], *own(with_ids=ids))
    archive.sync()
    found = archive.session("fork")
    assert (found["input_tokens"], found["user_prompt_count"]) == (tokens, prompts)
    assert archive.session("parent")["input_tokens"] == 10


def test_pi_fork_without_any_boundary_counts_nothing(tmp_path):
    archive = Archive(tmp_path, "pi")
    undated = {**message("e3", "", "user", "x"), "timestamp": None}
    broken = header("broken", "nonsense", parentSession="gone.jsonl")
    archive.write("broken.jsonl", broken, *PARENT[1:])
    archive.write(
        "undated.jsonl",
        header("undated", "03T09:00:00", parentSession="gone.jsonl"),
        undated,
    )
    done = archive.sync()
    assert "invalid_session_header: session timestamp invalid\n" in done.err
    assert "skipped_fork_unknown_boundary: forked Pi session header timestamp is invalid\n" in done.err  # fmt: skip
    assert "skipped_undated_fork_entry: forked Pi entry has no parseable timestamp\n" in done.err  # fmt: skip
    for sid in ("broken", "undated"):
        assert archive.session(sid)["event_count"] == 1


def test_pi_header_damage(tmp_path):
    archive = Archive(tmp_path, "pi")
    archive.write("a/blank-id.jsonl", header(" ", "03T10:00:00"), *PARENT[1:])
    archive.write("a/empty.jsonl")
    archive.write("a/headless.jsonl", *PARENT[1:])
    done = archive.sync()
    assert "invalid_session_header: session id missing\n" in done.err
    assert "invalid_session_header: missing Pi session header (x2)\n" in done.err
    assert archive.rows("SELECT session_id, input_tokens FROM sessions") == [("blank-id", 10)]  # fmt: skip


def test_a_pi_prompt_can_be_an_image_alone(tmp_path):
    archive = Archive(tmp_path, "pi")
    image = [{"type": "image", "data": "x"}]
    archive.write(
        "--work-alpha--/log.jsonl",
        header("log", "03T10:00:00"),
        message("e1", "03T10:00:05", "user", image),
    )
    archive.sync()
    assert archive.session("log")["user_prompt_count"] == 1
    assert archive.day("2026-02-03", "alpha")["user_prompts"] == 1
