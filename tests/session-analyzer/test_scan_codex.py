"""Codex archives with exact totals that were worked out by hand."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from synthetic_archive import Archive


def row(kind: str, stamp: str, **payload: Any) -> dict:
    return {"type": kind, "timestamp": f"2026-02-{stamp}Z", "payload": payload}


def item(stamp: str, kind: str, **payload: Any) -> dict:
    return row("response_item", stamp, type=kind, **payload)


def event(stamp: str, kind: str, **payload: Any) -> dict:
    return row("event_msg", stamp, type=kind, **payload)


def tokens(stamp: str, size: int, cached: int, output: int, **more: int) -> dict:
    """A request; `total_tokens` is what the context holds after it."""
    last = {
        "input_tokens": size,
        "cached_input_tokens": cached,
        "output_tokens": output,
    }
    last.update(reasoning_output_tokens=1, total_tokens=size + output, **more)
    info = {"last_token_usage": last, "total_token_usage": {"input_tokens": size}}
    return event(stamp, "token_count", info=info)


def call(stamp: str, key: str, name: str, arguments: Any) -> dict:
    return item(
        stamp, "function_call", name=name, call_id=key, arguments=json.dumps(arguments)
    )


def output(stamp: str, key: str, text: str, kind: str = "function_call_output") -> dict:
    return item(stamp, kind, call_id=key, output=text)


def test_codex_archive_totals(tmp_path):
    archive = Archive(tmp_path, "codex")
    usage = tokens("03T10:00:04", 2000, 500, 30)
    archive.write(
        "2026/02/03/thread.jsonl",
        row("session_meta", "03T10:00:00", id="thread", cwd="/work/alpha", model_provider="azure"),
        row("turn_context", "03T10:00:01", model="gpt-5.5"),
        event("03T10:00:02", "user_message", message="Nice, go on"),
        # The model's copy of the prompt, with what Codex adds.
        item("03T10:00:02", "message", role="user", content=[{"text": "Nice, go on"}]),
        item("03T10:00:03", "message", role="assistant", content=[{"text": "Good idea. Working"}]),
        usage,
        {**usage, "timestamp": "2026-02-03T10:00:05Z"},
        call("03T10:00:06", "c1", "exec_command", {"cmd": "pytest -q"}),
        output("03T10:00:20", "c1", "Chunk ID: ab\nWall time: 12.5 seconds\nProcess exited with code 1\nOutput:\n2 failed"),
        # Starts before midnight and fails after it.
        call("03T23:59:59", "c2", "shell", {"command": ["bash", "-lc", "git push"]}),
        output("04T00:00:01", "c2", '{"output":"x","metadata":{"exit_code":128}}'),
        item("04T00:00:02", "custom_tool_call", name="apply_patch", call_id="c3", input="*** Begin Patch"),
        output("04T00:00:03", "c3", "apply_patch verification failed: x", "custom_tool_call_output"),
        item("04T00:00:04", "web_search_call"),
        # From GPT-5.6 on, uncached input of a large request counts as written
        # until the log reports writes itself.
        row("turn_context", "04T00:01:00", model="gpt-5.6"),
        tokens("04T00:01:01", 2000, 800, 5),
        tokens("04T00:01:02", 1023, 0, 1),
        tokens("04T00:01:03", 3000, 1000, 2, cache_write_input_tokens=400),
        tokens("04T00:01:04", 1500, 0, 3),
        {**tokens("04T00:01:05", 9000, 0, 9), "timestamp": "nonsense"},
        event("04T00:02:00", "item_completed", item={"type": "UserMessage", "content": [{"text": "Stop, this is broken"}]}),
        row("compacted", "04T00:03:00"),
        tokens("04T00:03:01", 700, 0, 1),
        row("mystery", "04T00:03:02"),
        "{not-json",
    )  # fmt: skip
    done = archive.sync()

    assert "codex: invalid_timestamp: token entry has no usable timestamp\n" in done.err
    assert "codex: unknown_entry: unsupported Codex entry type\n" in done.err
    assert "codex: malformed_json: line is not JSON\n" in done.err
    assert archive.session("thread") == {
        "project": "alpha",
        "started_at": "2026-02-03T10:00:00Z",
        "ended_at": "2026-02-04T00:03:02Z",
        "event_count": 22,
        "text_event_count": 6,
        "user_prompt_count": 2,
        "assistant_event_count": 1,
        "tool_call_count": 4,
        "tool_result_count": 3,
        "tool_error_count": 3,
        "input_tokens": 1500 + 0 + 1023 + 1600 + 1500 + 700,
        "output_tokens": 42,
        "cache_creation_tokens": 1200 + 400,
        "cache_read_tokens": 500 + 800 + 1000,
        "models": '["gpt-5.5","gpt-5.6"]',
        "providers": '["azure"]',
    }
    assert archive.day("2026-02-03", "alpha") == {
        "tool_calls": 2,
        "bash_calls": 2,
        "tool_errors": 2,
        "user_prompts": 1,
        "positive_words": 1,
        "assistant_turns": 1,
        "input_tokens": 1500,
        "output_tokens": 30,
        "cache_read_tokens": 500,
    }
    assert archive.day("2026-02-04", "alpha") == {
        "tool_calls": 2,
        "tool_errors": 1,
        "user_prompts": 1,
        "frustrated": 1,
        "negative_words": 1,
        "input_tokens": 4823,
        "output_tokens": 12,
        "cache_creation_tokens": 1600,
        "cache_read_tokens": 1800,
    }
    assert archive.errors() == [
        ("2026-02-03", "alpha", "Bash", "tool", 2, 2),
        ("2026-02-04", "alpha", "(other)", "tool", 1, 1),
    ]
    push, tests = archive.commands()
    assert (*push[:3], push[4]) == ("2026-02-03", "git push", "failed", [2.0])
    assert tests == ("2026-02-03", "pytest", "failed", "tests or checks failed", [12.5])
    # The reply to the first prompt opened with flattery, the second got none.
    assert archive.rows(
        "SELECT date, checked, broken FROM rule_checks WHERE rule='flattery'"
    ) == [("2026-02-03", 1, 1)]
    # Before: the last request before it. After: the next one.
    assert archive.rows("SELECT date, session, tokens_before, tokens_after, seconds FROM compactions") == [
        ("2026-02-04", "thread", 1503, 701, None)
    ]  # fmt: skip


def test_codex_fork_counts_only_what_follows_the_fork(tmp_path):
    archive = Archive(tmp_path, "codex")
    start = int(datetime(2026, 2, 3, 12, tzinfo=timezone.utc).timestamp())
    shared = tokens("03T12:00:00.300", 100, 40, 6)
    header = {
        "id": "fork",
        "forked_from_id": "thread",
        "timestamp": "2026-02-03T12:00:00.500Z",
    }
    replay = (
        row("turn_context", "03T12:00:00.300", model="gpt-5.4"),
        event("03T12:00:00.300", "user_message", message="replayed"),
        call("03T12:00:00.300", "c1", "shell", {"command": "ls"}),
        shared,
        # A replayed start in the same second, but before the fork.
        event("03T12:00:00.400", "task_started", started_at=start),
    )
    live = (
        event("03T12:00:00.600", "task_started", started_at=start),
        {**shared, "timestamp": "2026-02-03T12:00:01Z"},
        event("03T12:00:02", "user_message", message="after"),
        tokens("03T12:00:03", 10, 0, 2),
    )
    archive.write(
        "fork.jsonl", row("session_meta", "03T12:00:01", **header), *replay, *live
    )
    # This one ends inside the replay.
    archive.write("lost.jsonl", row("session_meta", "03T12:00:01", **header), *replay)
    done = archive.sync()

    assert "codex: skipped_fork_unknown_boundary: forked Codex session never reached a usable task boundary\n" in done.err  # fmt: skip
    assert archive.rows("SELECT session_id FROM sessions ORDER BY 1") == [
        ("fork",),
        ("lost",),
    ]
    fork = archive.session("fork")
    assert fork["user_prompt_count"] == 1
    assert (fork["input_tokens"], fork["output_tokens"]) == (10, 2)
    assert "cache_read_tokens" not in fork and "tool_call_count" not in fork
    # The replay names the model that the live part goes on with.
    assert fork["models"] == '["gpt-5.4"]'
    assert archive.session("lost")["event_count"] == 1


FORK = datetime(2026, 2, 3, 12, tzinfo=timezone.utc)
SECONDS = FORK.timestamp()


@pytest.mark.parametrize(
    ("started", "expected"),
    [
        (SECONDS, True),
        (SECONDS - 1, False),
        (SECONDS + 1, True),
        (SECONDS * 1000, True),
        (SECONDS * 1000 - 1, False),
        (True, False),
        (None, False),
        (str(SECONDS), False),
        (float("nan"), False),
        (1e300, False),
    ],
)
def test_codex_fork_boundary(tmp_path, started, expected):
    boundary = Archive(tmp_path, "codex").tool._codex_fork_boundary
    assert boundary(started, "2026-02-03T12:00:00Z", FORK) is expected
    assert boundary(started, "2026-02-03T12:00:00Z", None) is False


@pytest.mark.parametrize(
    ("payload", "text", "expected"),
    [
        ({}, "fine", False),
        ({"is_error": True}, "fine", True),
        ({"isError": True}, "fine", True),
        ({}, "Script failed\nWall time 1 seconds", True),
        ({}, "Script failed to matter", False),
        ({}, "Exit code: 0\nWall time: 1 seconds\nOutput:\nExit code: 1", False),
        ({}, "Exit code: 2\nOutput:\nx", True),
        ({}, "Command: a\nb\nChunk ID: 1\nWall time: 1 seconds\nProcess exited with code -1", True),
        # Only the header counts, not what a command printed.
        ({}, "Wall time: 1 seconds\nOutput:\nProcess exited with code 1", False),
        ({}, '{"metadata":{"exit_code":1}}', True),
        ({}, '{"metadata":{"exit_code":0}}', False),
        ({}, '{"metadata":{"exit_code":"1"}}', False),
        ({}, '{"metadata":["exit_code"], "exit_code": 1}', False),
        ({}, '{"exit_code": broken', False),
    ],
)  # fmt: skip
def test_codex_failed_calls(tmp_path, payload, text, expected):
    failed = Archive(tmp_path, "codex").tool._codex_call_failed
    assert failed(payload, text) is expected


def test_codex_hook_blocks_and_printed_denials(tmp_path):
    archive = Archive(tmp_path, "codex")
    denial = "Command blocked by PreToolUse hook: example"
    archive.write(
        "2026/02/03/thread.jsonl",
        row("session_meta", "03T10:00:00", id="thread", cwd="/work/alpha"),
        call("03T10:00:01", "c1", "exec_command", {"cmd": "make"}),
        output("03T10:00:02", "c1", "Exit code: 2\nOutput:\n" + denial),
        call("03T10:00:03", "c2", "exec_command", {"cmd": "git push"}),
        output("03T10:00:04", "c2", denial),
        item("03T23:59:59", "custom_tool_call", name="exec", call_id="c3",
             input='text(await tools.exec_command({"cmd":"sleep 10"}))'),
        item("04T00:00:01", "custom_tool_call_output", call_id="c3", output=[
            {"type": "input_text", "text": "Script failed\nWall time 0.1 seconds\nOutput:\n"},
            {"type": "input_text", "text": "Script error:\n" + denial},
        ]),
    )  # fmt: skip
    archive.sync()
    day = archive.day("2026-02-03", "alpha")
    assert (day["hook_blocks"], day["tool_errors"]) == (2, 1)
    assert archive.session("thread")["tool_error_count"] == 1
    assert sum(row[4] for row in archive.errors() if row[3] == "hook") == 2
    assert [row[:4] for row in archive.commands()] == [
        ("2026-02-03", "git push", "refused", "hook"),
        ("2026-02-03", "make", "failed", "exit code 2"),
        ("2026-02-03", "sleep", "refused", "hook"),
    ]


@pytest.mark.parametrize("blocked", [True, False])
def test_codex_only_the_final_script_error_can_deny_a_call(tmp_path, blocked):
    archive = Archive(tmp_path, "codex")
    denial = "Script error:\nCommand blocked by PreToolUse hook: example"
    archive.write(
        "2026/02/03/thread.jsonl",
        row("session_meta", "03T10:00:00", id="thread", cwd="/work/alpha"),
        item("03T10:00:01", "custom_tool_call", name="exec", call_id="c1",
             input='text("log"); text(await tools.exec_command({"cmd":"make"}))'),
        item("03T10:00:02", "custom_tool_call_output", call_id="c1", output=[
            {"type": "input_text", "text": "Script failed\nWall time 0.1 seconds\nOutput:\n"},
            {"type": "input_text", "text": "log" * 300 if blocked else denial},
            {"type": "input_text", "text": denial if blocked else "Script error:\nError: failed"},
        ]),
    )  # fmt: skip
    archive.sync()
    day = archive.day("2026-02-03", "alpha")
    assert day.get("hook_blocks", 0) == int(blocked)
    assert day.get("tool_errors", 0) == int(not blocked)
    assert archive.session("thread").get("tool_error_count", 0) == int(not blocked)
    assert archive.errors()[0][3] == ("hook" if blocked else "tool")
    expected = ("refused", "hook") if blocked else ("failed", "error reported")
    assert archive.commands()[0][2:4] == expected


def test_undated_codex_errors_count_only_in_the_session(tmp_path):
    archive = Archive(tmp_path, "codex")
    archive.write(
        "2026/02/03/thread.jsonl",
        row("session_meta", "03T10:00:00", id="thread", cwd="/work/alpha"),
        output("bad", "a", "Exit code: 2"),
        output("bad", "b", "Command blocked by PreToolUse hook: example"),
    )
    archive.sync()
    assert archive.session("thread")["tool_error_count"] == 1
    assert archive.errors() == []


def test_codex_failed_calls_keep_their_exit_code(tmp_path):
    archive = Archive(tmp_path, "codex")
    rows = [row("session_meta", "03T10:00:00", id="thread", cwd="/work/alpha")]
    for number, (command, code) in enumerate(
        (("git push", 128), ("make slow", 124), ("rg x", 1))
    ):
        said = json.dumps({"output": "x", "metadata": {"exit_code": code}})
        rows.append(
            call(f"03T10:0{number}:00", f"c{number}", "shell", {"command": command})
        )
        rows.append(output(f"03T10:0{number}:02", f"c{number}", said))
    archive.write("2026/02/03/thread.jsonl", *rows)
    archive.sync()
    assert [found[1:4] for found in archive.commands()] == [
        ("git push", "failed", "exit code 128"),
        ("make slow", "timeout", "timed out or stopped"),
        ("rg", "ok", ""),
    ]


def test_a_codex_prompt_can_be_an_image_alone(tmp_path):
    archive = Archive(tmp_path, "codex")
    archive.write(
        "2026/02/03/thread.jsonl",
        row("session_meta", "03T10:00:00", id="thread", cwd="/work/alpha"),
        event("03T10:00:02", "user_message", message="", images=["data:x"]),
    )
    archive.sync()
    assert archive.session("thread")["user_prompt_count"] == 1
    assert archive.day("2026-02-03", "alpha")["user_prompts"] == 1


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gpt-5.6", True),
        ("openai/GPT-5.6-codex", True),
        ("gpt-5.5", False),
        ("gpt-5", False),
        ("gpt-6", True),
        ("gpt-5.6.1", False),
        ("other", False),
    ],
)
def test_codex_models_that_charge_for_cache_writes(tmp_path, model, expected):
    assert (
        Archive(tmp_path, "codex").tool._codex_charges_cache_writes(model) is expected
    )


def test_codex_older_record_shapes(tmp_path):
    """Records without a payload, and roles instead of types."""
    archive = Archive(tmp_path, "codex")
    at = {"timestamp": "2026-02-03T10:00:00Z", "cwd": "/work/alpha"}
    archive.write(
        "old.jsonl",
        {**at, "type": "message", "role": "user", "content": "Perfect"},
        {**at, "type": "message", "role": "assistant", "content": "", "text": "Sure", "model": "gpt-4", "provider": "other"},
        {**at, "type": "assistant_message", "message": "More"},
        {**at, "type": "tool_call", "name": "Read", "call_id": "a"},
        {**at, "type": "tool_result", "call_id": "a", "output": "x", "is_error": True},
        # A result whose call is not in the log counts on its own day.
        {**at, "type": "tool_result", "tool_name": "shell", "output": "", "is_error": True},
        {**at, "type": "note", "role": "tool", "output": "fine"},
        # Usage beside the type, without `info`.
        {**at, "type": "token_count", "input_tokens": 5, "cached_input_tokens": 9, "output_tokens": 1},
    )  # fmt: skip
    archive.sync()
    found = archive.session("old")
    assert (found["user_prompt_count"], found["assistant_event_count"]) == (1, 2)
    assert (found["tool_call_count"], found["tool_result_count"]) == (1, 3)
    assert (found["tool_error_count"], found["text_event_count"]) == (2, 5)
    # More cached than sent never gives a negative count.
    assert "input_tokens" not in found
    assert (found["cache_read_tokens"], found["output_tokens"]) == (9, 1)
    assert found["models"] == '["gpt-4"]'
    assert found["providers"] == '["openai","other"]'
    assert archive.errors() == [
        ("2026-02-03", "alpha", "Bash", "tool", 1, 1),
        ("2026-02-03", "alpha", "Read", "tool", 1, 1),
    ]
