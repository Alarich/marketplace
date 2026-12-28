"""Every number a reader reports for a small log, worked out by hand.

The logs are read with a clock two hours ahead of UTC, so a local day starts at
22:00 UTC. The window is 20 and 21 April, and each log has usage just before,
at both sides of the midnight between, and just after it. `--requests` prints
the same usage one request at a time, so it has to add up to the same numbers.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pytest

READERS = Path(__file__).resolve().parents[2] / "aiusage" / "readers"
WINDOW = ("--since", "20260420", "--until", "20260421")

BEFORE = "2026-04-19T21:59:59Z"
FIRST = "2026-04-19T22:00:00Z"  # the first second of 20 April
LAST = "2026-04-20T21:59:59Z"  # the last second of 20 April
NEXT = "2026-04-20T22:00:00Z"  # the first second of 21 April
AFTER = "2026-04-21T22:00:00Z"

DAMAGED = b'{"type":"attachment","cut'
COUNTS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_tokens",
    "cache_creation_1h_tokens",
    "cache_read_tokens",
)


def write(path, *records):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [r if isinstance(r, bytes) else json.dumps(r).encode() for r in records]
    path.write_bytes(b"\n".join(lines) + b"\n")
    return path


def read(name, *args, window=WINDOW):
    result = subprocess.run(
        [sys.executable, "-I", str(READERS / f"{name}-reader.py"), *window]
        + [str(arg) for arg in args],
        env={**os.environ, "TZ": "TST-2"},
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def report(name, *args, **options):
    return json.loads(read(name, *args, **options))


def requests(name, *args, **options):
    """The requests that --requests prints, and its closing line."""
    *items, end = map(
        json.loads, read(name, "--requests", *args, **options).split("\n")[:-1]
    )
    return items, end


def daily(out):
    """(date, provider, model) -> input, output, writes, 1-hour writes, reads, messages."""
    return {
        (row["date"][-2:], row["provider"], row["model"]): (
            *(row.get(field, 0) for field in COUNTS),
            row["messages"],
        )
        for row in out["daily"]
    }


def shape(out):
    """(date, model) -> the counters that are not 0."""
    counters = {}
    for row in out["shape"]:
        assert set(row["supported_counters"]) <= set(row)
        counters[row["date"][-2:], row["model"]] = {
            key: row[key] for key in row["supported_counters"] if row[key]
        }
    return counters


def summed(items):
    """Requests added up like `daily`, without the number of messages."""
    totals = {}
    for _key, _alias, date, _session, parts, _shape in items:
        for provider, model, *counts in parts:
            old = totals.get((date[-2:], provider, model), (0,) * 5)
            totals[date[-2:], provider, model] = tuple(
                a + b for a, b in zip(old, counts, strict=False)
            )
    return totals


def without_messages(rows):
    return {key: counts[:5] for key, counts in rows.items()}


def shapes(items):
    """Requests' counters added up under their first model."""
    totals = {}
    for _key, _alias, date, _session, parts, counters in items:
        totals.setdefault((date[-2:], parts[0][1]), Counter()).update(counters)
    return {key: {k: v for k, v in c.items() if v} for key, c in totals.items()}


@pytest.mark.parametrize(
    "name", ["claude", "codex", "copilot", "opencode", "pi", "pi-codex"]
)
def test_readers_refuse_a_reversed_window_and_a_missing_store(tmp_path, name):
    place = "--db" if name == "opencode" else "--root"
    for since, store, code, message in (
        ("20260422", tmp_path, 2, "since is after until"),
        ("20260421", tmp_path / "missing", 3, "not found"),
    ):
        result = subprocess.run(
            [sys.executable, "-I", str(READERS / f"{name}-reader.py")]
            + ["--since", since, "--until", "20260421", place, str(store)],
            text=True,
            capture_output=True,
        )
        assert result.returncode == code
        assert message in json.loads(result.stdout)["error"]


# --- Claude -------------------------------------------------------------------


def claude(request, timestamp, usage, *tools, model="claude-m"):
    return {
        "type": "assistant",
        "requestId": request,
        "timestamp": timestamp,
        "message": {
            "id": f"msg-{request}",
            "model": model,
            "usage": usage,
            "content": [
                {"type": "tool_use", "id": tool, "name": name} for tool, name in tools
            ],
        },
    }


@pytest.fixture
def claude_logs(tmp_path):
    placeholder = {"input_tokens": 10, "output_tokens": 1}
    final = {
        "input_tokens": 10,
        "output_tokens": 120,
        "cache_creation_input_tokens": 300,
        "cache_creation": {"ephemeral_1h_input_tokens": 200},
        "cache_read_input_tokens": 5000,
    }
    fast = {"input_tokens": 7, "output_tokens": 8, "speed": "fast"}
    advised = {
        "input_tokens": 3,
        "output_tokens": 4,
        "cache_read_input_tokens": 100,
        "iterations": [
            {"type": "message", "input_tokens": 3, "output_tokens": 4},
            {
                "type": "advisor_message",
                "model": "claude-advisor",
                "input_tokens": 50,
                "output_tokens": 60,
            },
        ],
    }
    started = claude("r1", FIRST, placeholder, ("t1", "Read"))
    main = write(
        tmp_path / "project/main.jsonl",
        claude("r0", BEFORE, {"input_tokens": 1000}, ("t0", "Read")),
        {
            "type": "user",
            "uuid": "u1",
            "timestamp": FIRST,
            "message": {"content": "please add a test"},
        },
        started,
        claude("r1", FIRST, final, ("t2", "Bash")),
        {
            "type": "user",
            "timestamp": FIRST,
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1"},
                    {"type": "tool_result", "tool_use_id": "t2", "is_error": True},
                ]
            },
        },
        claude("r2", LAST, fast),
        claude("r3", NEXT, advised),
        DAMAGED,
        claude("r4", AFTER, {"input_tokens": 1000}, ("t4", "Read")),
    )
    # A fork repeats the history up to where it was made.
    fork = write(
        tmp_path / "project/fork.jsonl",
        started,
        claude("r2", LAST, fast),
        claude("r5", NEXT, {"input_tokens": 20, "output_tokens": 30}),
    )
    return tmp_path, main, fork


CLAUDE_DAILY = {
    ("20", "anthropic", "claude-m"): (10, 120, 300, 200, 5000, 1),
    ("20", "anthropic", "claude-m-fast"): (7, 8, 0, 0, 0, 1),
    ("21", "anthropic", "claude-advisor"): (50, 60, 0, 0, 0, 1),
    ("21", "anthropic", "claude-m"): (23, 34, 0, 0, 100, 2),
}


def test_claude_totals(claude_logs):
    root, *_ = claude_logs
    out = report("claude", "--root", root)
    assert daily(out) == CLAUDE_DAILY
    assert shape(out) == {
        ("20", "claude-m"): {
            "sessions": 1,
            "assistant_turns": 1,
            "user_prompts": 1,
            "tool_uses": 2,
            "read_calls": 1,
            "bash_calls": 1,
            "tool_results": 2,
            "tool_errors": 1,
        },
        ("20", "claude-m-fast"): {"sessions": 1, "assistant_turns": 1},
        ("21", "claude-m"): {"sessions": 2, "assistant_turns": 2},
    }
    assert out["stats"] == {
        "total_lines": 12,
        "unparseable_lines": 1,
        "skipped_no_usage": 0,
        "skipped_synthetic": 0,
        "dedup_dropped": 3,
    }
    assert out["warnings"] == ["unparseable lines: 1/12"]
    assert len(out["source_anchors"]) == 2


def test_claude_requests_add_up_to_the_totals(claude_logs, tmp_path):
    root, main, fork = claude_logs
    items, end = requests("claude", "--root", root)
    assert summed(items) == without_messages(CLAUDE_DAILY)
    assert end["issues"] == {}
    assert sum(item[5]["assistant_turns"] for item in items) == 4

    # Of listed files, each is read by itself. A copied request keeps its key,
    # and the copy with the final count is told apart by its tokens.
    listing = tmp_path / "files.json"
    keys = []
    for path in (main, fork):
        listing.write_text(json.dumps([str(path)]))
        items, _ = requests("claude", "--files", listing)
        keys.append({item[0]: summed([item]) for item in items})
    first, second = keys
    assert (len(first), len(second), len({*first, *second})) == (3, 3, 4)
    listing.write_text(json.dumps([str(main), str(fork)]))
    both, _ = requests("claude", "--files", listing)
    assert len(both) == 6
    (own,) = {*second} - {*first}
    assert second[own] == {("21", "anthropic", "claude-m"): (20, 30, 0, 0, 0)}


def test_claude_requests_carry_their_own_counters(claude_logs):
    root, main, _fork = claude_logs
    main.with_name("fork.jsonl").unlink()
    items, _ = requests("claude", "--root", root)
    assert shapes(items) == {
        ("20", "claude-m"): {
            "assistant_turns": 1,
            "user_prompts": 1,
            "tool_uses": 2,
            "read_calls": 1,
            "bash_calls": 1,
            "tool_results": 2,
            "tool_errors": 1,
        },
        ("20", "claude-m-fast"): {"assistant_turns": 1},
        ("21", "claude-m"): {"assistant_turns": 1},
    }


def test_claude_ignores_lines_that_are_no_billed_response(tmp_path):
    usage = {"input_tokens": 5, "output_tokens": 6}
    error = {**claude("e", FIRST, usage), "isApiErrorMessage": True}
    write(
        tmp_path / "s.jsonl",
        claude("a", FIRST, usage),
        error,
        claude("b", FIRST, usage, model="<synthetic>"),
        claude("c", FIRST, usage, model=None),
        claude("d", FIRST, None, ("t", "Edit")),
        {"type": "summary", "timestamp": FIRST, "message": {"usage": usage}},
        # Without any id, two equal lines are two requests.
        *[
            {
                "type": "assistant",
                "timestamp": FIRST,
                "message": {"model": "claude-m", "usage": usage},
            }
        ]
        * 2,
    )
    out = report("claude", "--root", tmp_path)
    assert daily(out) == {("20", "anthropic", "claude-m"): (15, 18, 0, 0, 0, 3)}
    assert shape(out) == {
        ("20", "claude-m"): {
            "sessions": 1,
            "assistant_turns": 3,
            "tool_uses": 1,
            "edit_calls": 1,
            "tool_errors": 1,
        }
    }
    assert out["stats"]["skipped_synthetic"] == 2
    assert out["stats"]["skipped_no_usage"] == 1
    assert out["warnings"] == []
    items, _ = requests("claude", "--root", tmp_path)
    assert len({item[0] for item in items}) == 3


# --- Codex --------------------------------------------------------------------


def codex(timestamp, total, *, cached=0, write=0, output=0, reasoning=0, running=None):
    """One request; `running` is the session's total so far, which identifies it."""
    usage = {
        "input_tokens": total,
        "cached_input_tokens": cached,
        "cache_write_input_tokens": write,
        "output_tokens": output,
        "reasoning_output_tokens": reasoning,
    }
    info = {"last_token_usage": usage}
    if running is not None:
        info["total_token_usage"] = {"input_tokens": running}
    return {
        "type": "event_msg",
        "timestamp": timestamp,
        "payload": {"type": "token_count", "info": info},
    }


def turn(model):
    return {"type": "turn_context", "payload": {"model": model}}


def started(at, timestamp=None):
    payload = {"type": "task_started", "started_at": at}
    return {"type": "event_msg", "timestamp": timestamp, "payload": payload}


def forked(timestamp):
    payload = {"forked_from_id": "parent", "timestamp": timestamp}
    return {"type": "session_meta", "payload": payload}


FORKED_AT = int(datetime(2026, 4, 20, 10, tzinfo=timezone.utc).timestamp())


@pytest.fixture
def codex_logs(tmp_path):
    shared = codex(FIRST, 900, cached=300, output=40, reasoning=10, running=1900)
    empty = codex(LAST, 0)
    empty["payload"]["info"] = None
    write(
        tmp_path / "2026/04/19/rollout-a.jsonl",
        turn("gpt-5"),
        codex(BEFORE, 1000, cached=400, output=50, running=1000),
        shared,
        {**shared, "timestamp": "2026-04-19T22:00:01Z"},  # the same request again
        codex(LAST, 500, write=100, output=7, running=2400),
        turn("gpt-5.5"),
        codex(NEXT, 2000, cached=1500, output=30, running=4400),
        DAMAGED,
        empty,
        codex(AFTER, 1000, output=1, running=5400),
    )
    now = "2026-04-20T10:00:00.500Z"
    write(
        tmp_path / "2026/04/20/rollout-b.jsonl",
        forked(now),
        {"type": "session_meta", "payload": {"model": "gpt-parent"}},
        turn("gpt-5"),
        {**shared, "timestamp": now},
        started(FORKED_AT, now),
        codex(now, 60, cached=10, output=5, running=1960),
    )
    return tmp_path


CODEX_DAILY = {
    # 600 + 400 + 50 input, 40 + 7 + 5 output, 300 + 0 + 10 cache reads
    ("20", "openai", "gpt-5"): (1050, 52, 100, 0, 310, 3),
    ("21", "openai", "gpt-5.5"): (500, 30, 0, 0, 1500, 1),
}


def test_codex_totals(codex_logs):
    out = report("codex", "--root", codex_logs)
    assert daily(out) == CODEX_DAILY
    assert shape(out) == {
        ("20", "gpt-5"): {"assistant_turns": 3},
        ("21", "gpt-5.5"): {"assistant_turns": 1},
    }
    assert out["stats"] == {
        "total_lines": 16,
        "unparseable_lines": 1,
        "unknown_model": 0,
        "skipped_no_info": 1,
        "replayed_fork_usage": 1,
        "repeated_usage": 1,
    }
    assert out["warnings"] == [
        "incomplete scan: malformed JSON lines=1",
        "problematic lines: 1/16 (unparseable=1, unknown_model=0)",
    ]
    assert len(out["source_anchors"]) == 2


def test_codex_requests_add_up_to_the_totals(codex_logs, tmp_path):
    items, end = requests("codex", "--root", codex_logs)
    assert summed(items) == without_messages(CODEX_DAILY)
    assert shapes(items) == {
        ("20", "gpt-5"): {"assistant_turns": 3},
        ("21", "gpt-5.5"): {"assistant_turns": 1},
    }
    assert len({item[0] for item in items}) == 4

    # A copy of the log elsewhere has the same keys.
    copy = write(tmp_path / "mirror/rollout-a.jsonl")
    copy.write_bytes((codex_logs / "2026/04/19/rollout-a.jsonl").read_bytes())
    listing = tmp_path / "files.json"
    listing.write_text(json.dumps([str(copy)]))
    copied, _ = requests("codex", "--files", listing)
    assert len(copied) == 3
    assert {item[0] for item in copied} < {item[0] for item in items}


def test_codex_requests_skip_logs_last_written_before_the_window(codex_logs):
    path = codex_logs / "2026/04/19/rollout-a.jsonl"
    midnight = datetime(2026, 4, 19, 22, tzinfo=timezone.utc).timestamp()
    os.utime(path, (midnight - 1, midnight - 1))
    assert len(requests("codex", "--root", codex_logs)[0]) == 1
    os.utime(path, (midnight, midnight))
    assert len(requests("codex", "--root", codex_logs)[0]) == 4


@pytest.mark.parametrize(
    ("started_at", "live"),
    [
        (FORKED_AT - 1, False),
        (FORKED_AT + 1, True),
        (FORKED_AT * 1000 + 499, False),
        (FORKED_AT * 1000 + 500, True),
        (FORKED_AT + 0.75, True),
        (True, False),
        (str(FORKED_AT + 1), False),
        (None, False),
        (float("nan"), False),
        (float("inf"), False),
    ],
)
def test_codex_fork_is_live_from_its_first_own_task(tmp_path, started_at, live):
    write(
        tmp_path / "2026/04/20/fork.jsonl",
        forked("2026-04-20T10:00:00.500Z"),
        turn("gpt-5"),
        codex(FIRST, 100),
        started(started_at, "2026-04-20T10:00:00.600Z"),
        codex(NEXT, 9),
    )
    out = report("codex", "--root", tmp_path)
    counts = {("21", "openai", "gpt-5"): (9, 0, 0, 0, 0, 1)}
    assert daily(out) == (counts if live else {})
    assert out["stats"]["replayed_fork_usage"] == (1 if live else 2)
    assert out["warnings"] == (
        [] if live else ["incomplete scan: forks without a recognized live start=1"]
    )


def test_codex_model_comes_from_the_most_specific_field(tmp_path):
    def named(number, **fields):
        record = codex(FIRST, number)
        for key, value in fields.items():
            place = record["payload"]
            (place if key == "payload_model" else place["info"])[
                "model" if key == "payload_model" else key
            ] = value
        return record

    write(
        tmp_path / "2026/04/20/a.jsonl",
        {"type": "session_meta", "payload": {"model": "of-session"}},
        named(1),
        turn("of-turn"),
        named(2),
        named(4, payload_model="of-payload"),
        named(8, payload_model="other", model_name="of-name"),
        named(16, payload_model="other", model_name="other", model=" of-info "),
        named(32),  # the last model that was named stays
    )
    write(tmp_path / "2026/04/20/b.jsonl", named(64))
    out = report("codex", "--root", tmp_path)
    inputs = {row["model"]: row["input_tokens"] for row in out["daily"]}
    assert inputs == {
        "of-session": 1,
        "of-turn": 2,
        "of-payload": 4,
        "of-name": 8,
        "of-info": 48,
        "gpt-5": 64,
    }
    assert out["stats"]["unknown_model"] == 1


def test_codex_estimated_writes_reach_the_requests(tmp_path):
    write(
        tmp_path / "2026/04/20/a.jsonl",
        turn("gpt-6.2-sol"),
        codex(FIRST, 5000, cached=3000, output=1),
        codex(LAST, 1000, cached=300, output=2),
    )
    ((counts, *_),) = [list(daily(report("codex", "--root", tmp_path)).values())]
    assert counts == (700, 3, 2000, 0, 3300, 2)
    items, _ = requests("codex", "--root", tmp_path)
    assert [item[5]["cache_creation_estimated_tokens"] for item in items] == [2000, 0]


# --- Copilot ------------------------------------------------------------------


def copilot(kind, timestamp, data, **extra):
    return {"type": kind, "timestamp": timestamp, "data": data, **extra}


def copilot_usage(timestamp, total, output, *, read=0, write=0, model=None, **extra):
    usage = {
        "inputTokens": total,
        "outputTokens": output,
        "cacheReadTokens": read,
        "cacheWriteTokens": write,
        "reasoningTokens": 3,
        "cost": 99,
        **({"model": model} if model else {}),
    }
    return copilot("session.usage_record", timestamp, {"usage": usage}, **extra)


@pytest.fixture
def copilot_logs(tmp_path):
    compacted = {"inputTokens": 300, "outputTokens": 30, "cacheReadTokens": 50}
    write(
        tmp_path / "session-1/events.jsonl",
        copilot("session.start", BEFORE, {"selectedModel": "gpt-5.5-high"}),
        copilot_usage(BEFORE, 1000, 1),
        copilot("user.message", FIRST, {}),
        copilot_usage(FIRST, 1000, 50, read=400, write=100),
        copilot("tool.execution_start", FIRST, {"toolName": "view"}),
        copilot("tool.execution_complete", FIRST, {"success": False}),
        copilot(
            "session.compaction_complete", LAST, {"compactionTokensUsed": compacted}
        ),
        DAMAGED,
        copilot("session.resume", NEXT, {"selectedModel": "claude-sonnet-5.5"}),
        copilot_usage(NEXT, 80, 8),
        # A subagent's tool runs before its model is known.
        copilot("tool.execution_start", NEXT, {"toolName": "bash"}, agentId="child"),
        copilot_usage(NEXT, 7, 1, model="gemini-3-pro", agentId="child"),
        copilot_usage(AFTER, 1000, 1),
    )
    return tmp_path


COPILOT_DAILY = {
    # 1000 - 400 - 100 and 300 - 50 input
    ("20", "openai", "gpt-5.5"): (750, 80, 100, 0, 450, 2),
    ("21", "anthropic", "claude-sonnet-5-5"): (80, 8, 0, 0, 0, 1),
    ("21", "gemini", "gemini-3-pro"): (7, 1, 0, 0, 0, 1),
}


def test_copilot_totals(copilot_logs):
    out = report("copilot", "--root", copilot_logs)
    assert daily(out) == COPILOT_DAILY
    assert shape(out) == {
        ("20", "gpt-5.5"): {
            "sessions": 1,
            "assistant_turns": 1,
            "user_prompts": 1,
            "tool_uses": 1,
            "read_calls": 1,
            "tool_results": 1,
            "tool_errors": 1,
        },
        ("21", "claude-sonnet-5-5"): {"sessions": 1, "assistant_turns": 1},
        ("21", "gemini-3-pro"): {
            "sessions": 1,
            "assistant_turns": 1,
            "tool_uses": 1,
            "bash_calls": 1,
        },
    }
    assert out["stats"] == {
        "total_lines": 13,
        "unparseable_lines": 1,
        "unknown_model": 0,
        "usage_events": 3,
        "compaction_events": 1,
    }
    assert out["warnings"] == [
        "incomplete scan: malformed JSON lines=1",
        "problematic lines: 1/13 (unparseable=1, unknown_model=0)",
    ]


def test_copilot_requests_add_up_to_the_totals(copilot_logs):
    items, _ = requests("copilot", "--root", copilot_logs)
    assert summed(items) == without_messages(COPILOT_DAILY)
    assert shapes(items) == {
        ("20", "gpt-5.5"): {
            "assistant_turns": 1,
            "user_prompts": 1,
            "tool_uses": 1,
            "read_calls": 1,
            "tool_results": 1,
            "tool_errors": 1,
        },
        ("21", "claude-sonnet-5-5"): {"assistant_turns": 1},
        ("21", "gemini-3-pro"): {
            "assistant_turns": 1,
            "tool_uses": 1,
            "bash_calls": 1,
        },
    }
    assert len({item[0] for item in items}) == len(items)
    # Usage and prompts make a session, a tool call alone does not.
    with_session = [item for item in items if item[3]]
    assert len({item[3] for item in with_session}) == 1
    assert len(with_session) == 5


def test_copilot_reports_a_subagent_whose_model_never_shows(tmp_path):
    child = {"agentId": "child"}
    write(
        tmp_path / "s/events.jsonl",
        copilot("user.message", FIRST, {}, **child),
        copilot("tool.execution_start", FIRST, {"toolName": "bash"}, **child),
        copilot("tool.execution_start", NEXT, {"toolName": "bash"}, **child),
        copilot("tool.execution_complete", NEXT, {}, **child),
    )
    out = report("copilot", "--root", tmp_path)
    assert out["daily"] == out["shape"] == []
    assert out["warnings"] == [
        "incomplete scan: subagent shape records without a known model=4"
    ]


def test_copilot_never_reads_more_from_the_cache_than_it_sent(tmp_path):
    write(
        tmp_path / "s/events.jsonl",
        copilot("session.start", FIRST, {"selectedModel": "gpt-5.5"}),
        copilot_usage(FIRST, 100, 1, read=60, write=50),
    )
    out = report("copilot", "--root", tmp_path)
    assert list(daily(out).values()) == [(0, 1, 40, 0, 60, 1)]
    assert out["warnings"] == [
        "incomplete scan: cache writes exceeding uncached input tokens=1"
    ]


# --- OpenCode -----------------------------------------------------------------


def opencode_ms(day, ms=0):
    start = datetime(2026, 4, day, tzinfo=timezone.utc)
    return int(start.timestamp() * 1000) + ms


def opencode(created, completed, *, model="gpt-5", provider="openai", **tokens):
    cache = {"read": tokens.pop("read", 0), "write": tokens.pop("write", 0)}
    return created, {
        "role": "assistant",
        "providerID": provider,
        "modelID": model,
        "time": {"created": created, "completed": completed},
        "tokens": {**tokens, "cache": cache},
    }


@pytest.fixture
def opencode_log(tmp_path):
    first, last = opencode_ms(20), opencode_ms(22, -1)
    request = dict(input=100, output=20, reasoning=5, write=7, read=300)
    rows = [
        opencode(first - 1, first, input=1000),
        opencode(first, first + 5, **request),
        opencode(first, first + 5, **request),  # a fork's copy
        opencode(first, first + 6, **request),  # another request
        opencode(first, first + 7, input=-1),
        (first, {"role": "user", "time": {"created": first}}),
        opencode(opencode_ms(21, -1), first, input=1, output=2),
        opencode(last, last, model="", provider=None, input=3, output=4),
        opencode(last + 1, last + 1, input=1000),
    ]
    path = tmp_path / "opencode.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE message (id TEXT, time_created INTEGER, data TEXT)")
        conn.executemany(
            "INSERT INTO message VALUES (?, ?, ?)",
            [(f"m{i}", at, json.dumps(data)) for i, (at, data) in enumerate(rows)],
        )
    conn.close()
    return path


OPENCODE_DAILY = {
    # Reasoning is part of the output, and days are UTC days.
    ("20", "openai", "gpt-5"): (201, 52, 14, 0, 600, 3),
    ("21", "unknown", "unknown"): (3, 4, 0, 0, 0, 1),
}


def test_opencode_totals(opencode_log):
    out = report("opencode", "--db", opencode_log)
    assert daily(out) == OPENCODE_DAILY
    assert shape(out) == {
        ("20", "gpt-5"): {"assistant_turns": 3},
        ("21", "unknown"): {"assistant_turns": 1},
    }
    assert (out["skipped_rows"], out["copied_messages"]) == (1, 1)
    assert out["warnings"] == ["incomplete scan: skipped message rows=1"]


def test_opencode_requests_add_up_to_the_totals(opencode_log):
    items, end = requests("opencode", "--db", opencode_log)
    assert summed(items) == without_messages(OPENCODE_DAILY)
    assert [item[5] for item in items] == [{"assistant_turns": 1}] * 4
    assert end["issues"] == {"skipped message rows": 1}
    # The second key finds the copy that another database has under another id.
    assert len({item[0] for item in items}) == len({item[1] for item in items}) == 4


# --- Pi -----------------------------------------------------------------------


@pytest.fixture(params=[("pi", "openai"), ("pi-codex", "openai-codex")])
def pi_logs(request, tmp_path):
    name, provider = request.param

    def message(entry_id, timestamp, *counts, model="gpt-5", provider=provider):
        fields = ("input", "output", "cacheRead", "cacheWrite", "totalTokens")
        return {
            "type": "message",
            "id": entry_id,
            "timestamp": timestamp,
            "message": {
                "role": "assistant",
                "provider": provider,
                "model": model,
                "usage": dict(zip(fields, (*counts, 9999), strict=False)),
            },
        }

    copied = message("m1", FIRST, 10, 20, 30, 40)
    write(
        tmp_path / "project/a.jsonl",
        {"type": "session", "timestamp": BEFORE},
        message("m0", BEFORE, 1000, 1000, 1000, 1000),
        copied,
        {
            "type": "message",
            "id": "u1",
            "timestamp": FIRST,
            "message": {"role": "user", "usage": {"input": 5}},
        },
        message("other", FIRST, 500, 500, 500, 500, provider="anthropic"),
        message("m2", LAST, 1, 2, 3, 4),
        message("m9", AFTER, 1000, 1000, 1000, 1000),
    )
    write(
        tmp_path / "project/b.jsonl",
        {"type": "session", "timestamp": LAST, "parentSession": "a.jsonl"},
        copied,
        message("f1", NEXT, 5, 6, 7, 8, model="gpt-5.5"),
    )
    write(tmp_path / "project/c.jsonl", DAMAGED)
    return name, tmp_path


PI_DAILY = {
    ("20", "openai", "gpt-5"): (11, 22, 44, 0, 33, 2),
    ("21", "openai", "gpt-5.5"): (5, 6, 8, 0, 7, 1),
}


def test_pi_totals(pi_logs):
    name, root = pi_logs
    out = report(name, "--root", root)
    assert daily(out) == PI_DAILY
    assert shape(out) == {
        ("20", "gpt-5"): {"assistant_turns": 2},
        ("21", "gpt-5.5"): {"assistant_turns": 1},
    }
    assert out["stats"] == {
        "total_lines": 11,
        "skipped_no_info": 0,
        "skipped_no_timestamp": 0,
        "filtered_by_provider": 1,
        "unparseable_lines": 1,
    }
    assert out["warnings"] == ["problematic lines: 1/11 (unparseable=1)"]
    assert out["notices"][0].startswith("1 responses from other Pi providers")
    assert len(out["source_anchors"]) == 3


def test_pi_requests_add_up_to_the_totals(pi_logs):
    name, root = pi_logs
    items, end = requests(name, "--root", root)
    # Every copy is printed, under the key of its original.
    assert len(items) == 4
    unique = {item[0]: item for item in items}
    assert summed(unique.values()) == without_messages(PI_DAILY)
    assert [item[5] for item in items] == [{"assistant_turns": 1}] * 4
    assert end["issues"] == {"malformed JSON lines": 1}
