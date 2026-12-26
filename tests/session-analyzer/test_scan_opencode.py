"""One OpenCode snapshot with exact totals that were worked out by hand."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from synthetic_archive import Archive
from test_session_analyzer_flow import (
    OPEN_MS,
    open_prompt,
    open_reply,
    open_snapshot,
    open_text,
    write_opencode,
)

DAY = 24 * 3600 * 1000


def tool(
    key: str, name: str, at: int, took: int, status: str = "completed", **state: Any
) -> dict:
    times = {"start": OPEN_MS + at, "end": OPEN_MS + at + took}
    state = {"status": status, "time": times, **state}
    return {"type": "tool", "tool": name, "callID": key, "state": state}


def session(sid: str, at: int, *messages: Any, **extra: Any) -> dict:
    where = {"directory": "/work/alpha", "created": OPEN_MS + at}
    return {"id": sid, **where, "messages": list(messages), **extra}


ROOT = session(
    "root", 0,
    open_prompt(1, open_text("Good"), {"type": "file"}, open_text("bad", synthetic=True)),
    open_reply(
        1000,
        {"type": "reasoning", "text": "why"},
        {"type": "reasoning", "text": ""},
        open_text("Done"),
        open_text(""),
        tool("k1", "read", 1000, 5, input={"filePath": "/work/alpha/a.py"}, output="print()"),
        tool("k2", "edit", 1000, 5, input={"filePath": "a.py"}),
        tool("k3", "edit", 1000, 5, input={"filePath": "/work/alpha/b.py"}),
        tool("k4", "bash", 1000, 2500, input={"command": "make x"}, metadata={"exit": 4}),
        tool("k5", "webfetch", 1000, 5, "error", error="boom"),
        tool("k6", "skill", 1000, 5, input={"name": "example-skill"}),
        tool("k7", "bash", 1000, 5, "running", input={"command": "sleep 5"}),
        # A call counts on the day it started.
        tool("k8", "bash", DAY, 1000, input={"command": "make y"}, metadata={"exit": 0}),
        tokens={"input": 10, "output": 4, "reasoning": 2, "cache": {"read": 7, "write": 3}},
    ),
    open_reply(3000, error={"name": "APIError", "data": {"statusCode": 429}}, tokens="bad"),
    open_reply(4000, error={"name": "MessageAbortedError"}, tokens=None, providerID="other"),
    open_reply(
        5000, summary=True, time={"created": OPEN_MS + 5000, "completed": OPEN_MS + 8000},
        tokens={"input": 1000, "output": 50, "cache": {"read": 500, "write": 20}},
    ),
    ({"role": "system", "time": {"created": OPEN_MS + 9000}}, []),
)  # fmt: skip


def test_opencode_archive_totals(tmp_path):
    archive = Archive(tmp_path, "opencode")
    child = session(
        "mid", 6000, open_prompt(6001, open_text()), open_reply(6002), parent="root"
    )
    grandchild = session("leaf", 7000, open_reply(7001, open_text("x")), parent="mid")
    # Its parent is gone, so it stands for itself, and its prompt is an agent's.
    orphan = session("orphan", 0, open_prompt(DAY, open_text()), parent="gone")
    write_opencode(open_snapshot(archive.root), [grandchild, orphan, child, ROOT])
    done = archive.sync()

    assert "opencode: malformed_usage: tokens is not an object\n" in done.err
    assert archive.rows("SELECT session_id FROM sessions ORDER BY 1") == [("orphan",), ("root",)]  # fmt: skip
    assert archive.session("root") == {
        "project": "alpha",
        "started_at": "2026-02-03T12:00:00Z",
        "ended_at": "2026-02-03T12:00:09Z",
        # Three sessions with nine messages.
        "event_count": 12,
        # The prompt, two texts, the output of the read and the error.
        "text_event_count": 5,
        "user_prompt_count": 1,
        "assistant_event_count": 6,
        "tool_call_count": 8,
        "tool_result_count": 7,
        "tool_error_count": 2,
        "input_tokens": 10 + 1000 + 10 + 10,
        "output_tokens": 6 + 50 + 6 + 6,
        "cache_creation_tokens": 3 + 20,
        "cache_read_tokens": 7 + 500 + 7 + 7,
        "models": '["gpt-5.5"]',
        "providers": '["openai","other"]',
    }
    assert "user_prompt_count" not in archive.session("orphan")
    assert archive.day("2026-02-03", "alpha") == {
        "tool_calls": 7,
        "reads": 1,
        "edits": 2,
        "edits_blind": 1,
        "bash_calls": 2,
        "user_prompts": 1,
        "positive_words": 1,
        "thinking_blocks": 2,
        "redacted_blocks": 1,
        "tool_errors": 2,
        "assistant_turns": 6,
        "input_tokens": 1030,
        "output_tokens": 68,
        "cache_creation_tokens": 23,
        "cache_read_tokens": 521,
    }
    assert archive.day("2026-02-04", "alpha") == {"tool_calls": 1, "bash_calls": 1}
    assert archive.errors() == [
        ("2026-02-03", "alpha", "Bash", "tool", 1, 1),
        ("2026-02-03", "alpha", "WebFetch", "tool", 1, 1),
    ]
    assert archive.commands() == [
        ("2026-02-03", "make x", "failed", "exit code 4", [2.5]),
        ("2026-02-04", "make y", "ok", "", [1.0]),
    ]
    assert archive.rows("SELECT date, skill, calls FROM daily_skill_metrics") == [
        ("2026-02-03", "Skill:example-skill", 1)
    ]
    assert archive.rows("SELECT session, reason, count FROM failed_requests") == [("root", "rate limit", 1)]  # fmt: skip
    assert archive.rows("SELECT session, tokens_before, tokens_after, seconds FROM compactions") == [
        ("root", 1520, None, 3.0)
    ]  # fmt: skip
    assert archive.rows("SELECT records FROM source_files") == [(10,)]


def test_opencode_copies_are_recognised_by_time_and_content(tmp_path):
    archive = Archive(tmp_path, "opencode")
    original = session("first", 0, open_prompt(1, open_text()), open_reply(2), open_reply(3, modelID="m"))  # fmt: skip
    # Starts before the messages it copied, so only an exact repeat is a copy.
    repeat = session("second", 1, open_reply(2), open_reply(3, modelID="other"), open_reply(3, modelID="m", tokens={"input": 90}))  # fmt: skip
    write_opencode(open_snapshot(archive.root), [original, repeat])
    archive.sync()
    assert archive.session("first")["input_tokens"] == 20
    again = archive.session("second")
    assert (again["assistant_event_count"], again["input_tokens"]) == (2, 100)
    # The copied reply counts as no event of this session.
    assert again["event_count"] == 3


def test_opencode_parents_in_a_circle_end(tmp_path):
    archive = Archive(tmp_path, "opencode")
    write_opencode(
        open_snapshot(archive.root),
        [
            session("x", 0, open_reply(1), parent="y"),
            session("y", 0, open_reply(2), parent="x"),
        ],
    )
    archive.sync()
    assert archive.rows("SELECT SUM(assistant_event_count) FROM sessions") == [(2,)]


@pytest.mark.parametrize(
    ("value", "seconds"),
    [(0, 0.0), (1500, 1.5), (86_400_000, 86_400.0), (86_400_001, None), (-1, None), (True, None), ("5", None)],
)  # fmt: skip
def test_milliseconds(tmp_path, value, seconds):
    assert Archive(tmp_path, "opencode").tool._ms_seconds(value) == seconds
