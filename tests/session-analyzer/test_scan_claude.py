"""One Claude Code archive with exact totals that were worked out by hand."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from synthetic_archive import Archive

A, B, C = "session-a", "session-b", "session-c"
CODE = "/work/alpha/"


def record(kind: str, uid: str, stamp: str | None, content: Any, **extra: Any) -> dict:
    message = {"content": content, **extra.pop("message", {})}
    row = {"type": kind, "uuid": uid, "message": message, "cwd": "/work/alpha", **extra}
    return {**row, "timestamp": f"2026-02-{stamp}Z"} if stamp else row


def reply(
    uid: str, stamp: str | None, number: int, tokens: tuple, *blocks: dict, **extra: Any
) -> dict:
    names = ("input_tokens", "output_tokens", "cache_creation_input_tokens")
    usage = dict(zip((*names, "cache_read_input_tokens"), tokens, strict=False))
    message = {"id": f"m{number}", "model": "claude-example", "usage": usage}
    extra = {"requestId": f"r{number}", "message": message, **extra}
    return record("assistant", uid, stamp, list(blocks), **extra)


def use(key: str, name: str, **arguments: Any) -> dict:
    return {"type": "tool_use", "id": key, "name": name, "input": arguments}


def results(uid: str, stamp: str, *found: tuple, **extra: Any) -> dict:
    blocks = [
        {"type": "tool_result", "tool_use_id": key, "content": text, "is_error": bad}
        for key, text, bad in found
    ]
    return record("user", uid, stamp, blocks, **extra)


def text(value: str) -> dict:
    return {"type": "text", "text": value}


def thought(value: str, length: int) -> dict:
    return {"type": "thinking", "thinking": value, "signature": "s" * length}


HISTORY = (
    record("user", "a1", "03T10:00:00", "Great, thanks"),
    # Two records of one response. The first holds a partial count.
    reply("a3", "03T10:01:00", 1, (100, 5, 40, 60), thought("why", 10), thought("", 21), text("Reading")),
    reply("a4", "03T10:01:05", 1, (100, 50, 40, 60), use("t1", "Read", file_path=CODE + "a.py")),
    results("a5", "03T10:01:06", ("t1", "print()", False)),
)  # fmt: skip


def write_sessions(archive: Archive) -> None:
    archive.write(
        f"-work-alpha/{A}.jsonl",
        HISTORY[0],
        record("user", "a2", "03T10:00:10", [text("inserted")], isMeta=True),
        *HISTORY[1:],
        reply(
            "a6", "03T10:02:00", 2, (10, 20, 0, 200),
            use("t2", "Edit", file_path=CODE + "a.py"),
            use("t3", "Edit", file_path=CODE + "b.py"),
            use("t4", "Write", file_path=CODE + "c.py"),
            use("t5", "Bash", command="pytest -q"),
            use("t6", "Skill", skill="example-skill"),
            use("t7", "Task", subagent_type="helper"),
            use("t8", "Grep", pattern="x"),
        ),
        results(
            "a7", "03T10:02:30",
            ("t2", "done", False),
            ("t3", "String to replace not found in file.", True),
            ("t4", "done", False),
            ("t5", [text("Exit code 1\n3 failed")], True),
            ("t6", "done", False),
            ("t7", "done", False),
            ("t8", "Permission to use Grep has been denied.", True),
        ),
        # Starts before midnight and fails after it.
        reply("a8", "03T23:59:50", 3, (1, 1, 0, 0), use("t9", "Bash", command="make docs")),
        results("a9", "04T00:00:20", ("t9", "Exit code 2", True)),
        record("user", "a10", "04T08:00:00", [text("No, that is wrong!!")]),
        reply("a11", "04T08:01:00", 4, (3, 4, 0, 0), text("Fixed"), requestId=None),
        record(
            "system", "a12", "04T08:02:00", "", subtype="compact_boundary",
            compactMetadata={"preTokens": 150_000, "postTokens": 9000, "durationMs": 2500},
        ),
        record("assistant", "a13", None, [text("undated")], message={"model": "<synthetic>"}),
        "",
        "{not-json",
        "[1]",
    )  # fmt: skip
    sidechain = {"isSidechain": True, "sessionId": A}
    archive.write(
        f"-work-alpha/{A}/subagents/agent-x.jsonl",
        record("user", "s1", "03T10:02:05", "Look at it", **sidechain),
        reply("s2", "03T10:02:10", 9, (7, 8, 0, 0), use("q1", "Read", file_path=CODE + "z.py"), **sidechain),
        results("s3", "03T10:02:11", ("q1", "File does not exist.", True), **sidechain),
        # The read failed, so this edit is blind.
        reply("s4", "03T10:02:12", 10, (1, 1, 0, 0), use("q2", "Edit", file_path=CODE + "z.py"), **sidechain),
    )  # fmt: skip
    # A resumed session repeats records under its own id, here with the final
    # output count of the shared response.
    final = reply("a3", "03T10:01:00", 1, (100, 70, 40, 60), text("Reading"))
    own = {"sessionId": B, "cwd": "/work/beta"}
    archive.write(
        f"-work-beta/{B}.jsonl.gz",
        *({**row, **own} for row in (final, *HISTORY[2:])),
        record("user", "b1", "04T09:00:00", "Next step", **own),
        reply(
            "b2", "04T09:01:00", 5, (5, 5, 0, 0),
            use("e1", "Edit", file_path=CODE + "a.py"),
            use("e2", "Edit", file_path=CODE + "other.py"),
            **own,
        ),
    )  # fmt: skip
    # The same history on another computer counts there too.
    archive.write(f"-work-alpha/{C}.jsonl", *HISTORY, host="second")


def test_claude_archive_totals(tmp_path):
    archive = Archive(tmp_path, "claude-code")
    write_sessions(archive)
    done = archive.sync()

    assert done.out.startswith("indexed 3 session(s), ")
    assert done.out.endswith(" 2 skill row(s) from 4 file(s)\n")
    assert "claude-code: malformed_json: line is not JSON\n" in done.err
    assert "claude-code: malformed_json: record is not an object\n" in done.err
    assert "invalid_timestamp: assistant entry has no usable timestamp\n" in done.err
    assert archive.session(A) == {
        "project": "alpha",
        "started_at": "2026-02-03T10:00:00Z",
        "ended_at": "2026-02-04T08:02:00Z",
        "event_count": 17,
        "text_event_count": 7,
        "user_prompt_count": 2,
        "assistant_event_count": 8,
        "tool_call_count": 11,
        "tool_result_count": 10,
        "tool_error_count": 4,
        "input_tokens": 122,
        "output_tokens": 104,
        "cache_creation_tokens": 40,
        "cache_read_tokens": 260,
        "models": '["claude-example"]',
        "providers": "[]",
    }
    assert archive.session(B) == {
        "project": "misc",
        "started_at": "2026-02-03T10:01:00Z",
        "ended_at": "2026-02-04T09:01:00Z",
        "event_count": 5,
        "text_event_count": 1,
        "user_prompt_count": 1,
        "assistant_event_count": 1,
        "tool_call_count": 2,
        "input_tokens": 5,
        "output_tokens": 5,
        "models": '["claude-example"]',
        "providers": "[]",
    }
    assert archive.day("2026-02-03", "alpha") == {
        "tool_calls": 11,
        "reads": 2,
        "edits": 3,
        "writes": 1,
        "bash_calls": 2,
        "agents": 1,
        "edits_blind": 2,
        "user_prompts": 1,
        "positive_words": 2,
        "thinking_blocks": 2,
        "redacted_blocks": 1,
        "sig_len_p50": 16,
        "tool_errors": 4,
        "hook_blocks": 1,
        "assistant_turns": 6,
        "input_tokens": 119,
        "output_tokens": 100,
        "cache_creation_tokens": 40,
        "cache_read_tokens": 260,
    }
    assert archive.day("2026-02-04", "alpha") == {
        "user_prompts": 1,
        "frustrated": 1,
        "negative_words": 1,
        "assistant_turns": 1,
        "input_tokens": 3,
        "output_tokens": 4,
    }
    assert archive.day("2026-02-04", "misc") == {
        "tool_calls": 2,
        "edits": 2,
        "edits_blind": 1,
        "user_prompts": 1,
        "assistant_turns": 1,
        "input_tokens": 5,
        "output_tokens": 5,
    }
    other = archive.session(C, "second")
    assert (other["tool_call_count"], other["input_tokens"]) == (1, 100)
    assert (other["output_tokens"], other["event_count"]) == (50, 4)


def test_claude_archive_details(tmp_path):
    archive = Archive(tmp_path, "claude-code")
    write_sessions(archive)
    archive.sync()

    assert archive.errors() == [
        ("2026-02-03", "alpha", "Bash", "tool", 2, 2),
        ("2026-02-03", "alpha", "Edit", "tool", 1, 1),
        ("2026-02-03", "alpha", "Grep", "hook", 1, 1),
        ("2026-02-03", "alpha", "Read", "tool", 1, 1),
    ]
    assert archive.commands() == [
        ("2026-02-03", "make docs", "failed", "exit code 2", [30.0]),
        ("2026-02-03", "pytest", "failed", "tests or checks failed", [30.0]),
    ]
    assert archive.rows(
        "SELECT date, project, skill, calls, sessions FROM daily_skill_metrics ORDER BY skill"
    ) == [
        ("2026-02-03", "alpha", "Skill:example-skill", 1, 1),
        ("2026-02-03", "alpha", "Task:helper", 1, 1),
    ]
    assert archive.rows("SELECT * FROM compactions") == [
        ("2026-02-04", "example", "claude-code", "alpha", A, 150_000, 9000, 2.5)
    ]
    # Prompts of the subagent get no reply that a rule could check.
    assert archive.rows(
        "SELECT session, SUM(checked), SUM(broken) FROM rule_checks WHERE rule='flattery' GROUP BY host, session ORDER BY 1"
    ) == [(A, 2, 0), (C, 1, 0)]
    assert archive.rows(
        "SELECT host, harness, status, session_count, file_count, warning_count FROM harness_coverage ORDER BY host"
    ) == [
        ("example", "claude-code", "ok", 2, 3, 3),
        ("second", "claude-code", "ok", 1, 1, 0),
    ]
    assert archive.rows(
        "SELECT host, records FROM source_files ORDER BY host, records"
    ) == [("example", 4), ("example", 5), ("example", 13), ("second", 4)]


def test_claude_records_without_ids_or_with_odd_values(tmp_path):
    archive = Archive(tmp_path, "claude-code")
    prompt = record("user", "", "03T10:00:00", "Go")
    odd = reply("", "03T10:01:00", 1, ("7", 2.5, -1, True), use("t1", "Unknown tool"))
    odd["message"]["content"].append(5)
    odd["message"]["content"][0].pop("id")
    archive.write(
        "-work-alpha/log.jsonl",
        # Without a uuid nothing shows that a record is a copy.
        {**prompt, "uuid": None, "sessionId": 7},
        {**prompt, "uuid": None, "sessionId": ""},
        odd,
        record("assistant", "x", "03T10:02:00", "plain text", message={"usage": {"input_tokens": 9}}),
        record("user", "y", "03T10:03:00", None),
        {"type": "user", "uuid": "z", "timestamp": "nonsense", "message": "text"},
    )  # fmt: skip
    done = archive.sync()
    assert "claude-code: malformed_usage: invalid token count (x3)\n" in done.err
    found = archive.session("log")
    assert (found["event_count"], found["user_prompt_count"]) == (6, 2)
    assert (found["assistant_event_count"], found["tool_call_count"]) == (2, 1)
    assert found["text_event_count"] == 3
    assert found["input_tokens"] == 16
    assert "output_tokens" not in found


@pytest.mark.parametrize(
    ("content", "extra", "typed", "is_text"),
    [
        ("Go", {}, 1, 1),
        ("  <command-name>/clear</command-name>", {}, 0, 1),
        ("<system-reminder>x</system-reminder>", {}, 0, 1),
        ("[Request interrupted by user]", {}, 0, 1),
        ("<local-command-stdout>x", {}, 0, 0),
        ("This session is being continued from a previous conversation", {}, 0, 0),
        ([text("<local-command-stdout>x")], {}, 0, 0),
        ([text("<system-reminder>x"), text("Go")], {}, 1, 1),
        ([text(" ")], {}, 0, 1),
        ([{"type": "image"}, {"type": "text", "text": 5}], {}, 0, 0),
        ("Go", {"isMeta": True}, 0, 1),
        ("Go", {"isCompactSummary": True}, 0, 1),
        ("", {}, 0, 0),
    ],
)
def test_claude_prompts_that_a_person_typed(tmp_path, content, extra, typed, is_text):
    archive = Archive(tmp_path, "claude-code")
    archive.write("-work-alpha/a.jsonl", record("user", "a", "03T10:00:00", content, **extra))  # fmt: skip
    archive.sync()
    found = archive.session("a")
    counts = found.get("user_prompt_count", 0), found.get("text_event_count", 0)
    assert counts == (typed, is_text)


def test_claude_forked_subagent_and_failed_request(tmp_path):
    archive = Archive(tmp_path, "claude-code")
    task = use("t1", "Task", subagent_type="fork")
    archive.write(
        f"-work-alpha/{A}.jsonl",
        reply("a1", "03T10:00:00", 1, (10, 1, 0, 0), task),
        record(
            "assistant", "a2", "03T10:01:00", [text("API Error: Overloaded")],
            isApiErrorMessage=True, apiErrorStatus=529, message={"model": "<synthetic>"},
        ),
    )  # fmt: skip
    # The fork repeats the call that started it, with a new uuid but the same time.
    archive.write(
        f"-work-alpha/{A}/subagents/agent-f.jsonl",
        reply("f1", "03T10:00:00", 1, (10, 1, 0, 0), task),
        results("f2", "03T10:00:01", ("t1", "Exit code 1", True)),
        reply("f3", "03T10:00:02", 2, (5, 1, 0, 0), use("t2", "Read", file_path="x")),
    )
    archive.sync()
    found = archive.session(A)
    assert (found["tool_call_count"], found["tool_error_count"]) == (2, 1)
    assert (found["input_tokens"], found["models"]) == (15, '["claude-example"]')
    assert archive.rows("SELECT skill, calls FROM daily_skill_metrics") == [
        ("Task:fork", 1)
    ]
    assert archive.errors() == [("2026-02-03", "alpha", "Task", "tool", 1, 1)]
    assert archive.rows("SELECT reason, count FROM failed_requests") == [
        ("model overloaded", 1)
    ]


def test_a_copied_claude_response_adds_no_project(tmp_path):
    archive = Archive(tmp_path, "claude-code")
    archive.write("-work-alpha/a.jsonl", reply("u1", "03T10:00:01", 1, (5, 0, 0, 0)))
    copy = reply("u1", "03T10:00:01", 1, (5, 0, 0, 0), sessionId="b", cwd="/work/beta")
    archive.write("-work-beta/b.jsonl", copy)
    archive.sync()
    assert archive.rows(
        "SELECT project, assistant_turns, input_tokens FROM daily_metrics"
    ) == [("alpha", 1, 5)]
