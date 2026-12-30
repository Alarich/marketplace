from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

READERS = Path(__file__).resolve().parents[2] / "aiusage" / "readers"


def run_reader(name, *args, since="20260420", until="20260420", check=True):
    path = READERS / f"{name}-reader.py"
    # By its path, so that coverage and devtools/mutate see which lines run. The
    # stand-in stays streamed, because coverage.toml lists it as unmeasured.
    streamed = name == "fixture"
    return subprocess.run(
        [sys.executable, "-I", "-" if streamed else str(path)]
        + ["--since", since, "--until", until, *args],
        input=path.read_text() if streamed else None,
        text=True,
        capture_output=True,
        check=check,
        env={**os.environ, "TZ": "UTC"},
        timeout=60,  # opening a pipe would block for ever
    )


@pytest.mark.parametrize("name", ["claude", "copilot", "opencode"])
def test_readers_reject_short_dates_and_report_argument_errors(name):
    result = run_reader(name, since="2026420", check=False)
    assert result.returncode == 2
    assert "expected YYYYMMDD" in json.loads(result.stdout)["error"]

    result = run_reader(name, "--unknown", check=False)
    assert result.returncode == 2
    assert "--unknown" in json.loads(result.stdout)["error"]


@pytest.mark.parametrize("name", ["claude", "copilot"])
def test_jsonl_readers_keep_healthy_records_around_corruption(tmp_path, name, raw_name):
    root = tmp_path / (raw_name(b"store-\xff") or "store")
    (root / "session").mkdir(parents=True)
    (root / "fifo").mkdir()
    timestamp = "2026-04-20T12:00:00Z"
    if name == "claude":
        log_name = "session.jsonl"
        usage = {
            "input_tokens": 7,
            "output_tokens": float("inf"),
            "cache_read_input_tokens": -2,
        }
        record = {
            "type": "assistant",
            "timestamp": timestamp,
            "message": {"model": "claude-test", "usage": usage},
        }
    else:
        log_name = "events.jsonl"
        usage = {
            "model": "claude-test",
            "inputTokens": 7,
            "outputTokens": float("inf"),
            "cacheReadTokens": -2,
        }
        record = {
            "type": "session.usage_record",
            "timestamp": timestamp,
            "data": {"usage": usage},
        }
    os.mkfifo(root / "fifo" / log_name)
    (root / "session" / log_name).write_bytes(
        b'{"type": []}\n{"type": "\xff"}\n' + json.dumps(record).encode() + b"\n"
    )

    options = {"since": "00010101"} if name == "copilot" else {}
    report = json.loads(run_reader(name, "--root", str(root), **options).stdout)

    row = report["daily"][0]
    assert (row["input_tokens"], row["output_tokens"], row["cache_read_tokens"]) == (
        7,
        0,
        0,
    )
    assert len(report["source_anchors"]) == 1
    assert "incomplete scan: invalid UTF-8 lines=1" in report["warnings"]
    assert "incomplete scan: invalid token counts=2" in report["warnings"]
    assert "incomplete scan: non-regular session files=1" in report["warnings"]


def test_opencode_skips_bad_row_bytes_and_preserves_bounds_and_anchors(
    tmp_path, raw_name
):
    path = tmp_path / (raw_name(b"store-\xff?#.db") or "store?#.db")
    ts = 1776686400000
    record = {"role": "assistant", "modelID": "test", "tokens": {"input": 7}}
    bad_counts = {**record, "tokens": {"input": -7}}
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE message (time_created INTEGER, data TEXT)")
        conn.execute("INSERT INTO message VALUES (?, CAST(? AS TEXT))", (ts, b"\xff"))
        conn.executemany(
            "INSERT INTO message VALUES (?, ?)",
            [(ts, json.dumps(record)), (ts, json.dumps(bad_counts))],
        )

    report = json.loads(
        run_reader(
            "opencode", "--db", str(path), since="00010101", until="99991231"
        ).stdout
    )
    assert report["daily"][0]["input_tokens"] == 7
    assert report["skipped_rows"] == 2
    assert len(report["source_anchors"]) == 1
    assert "incomplete scan: skipped message rows=2" in report["warnings"]


def write_records(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))


def test_claude_counts_markup_prompt_and_late_usage_on_respective_days(tmp_path):
    write_records(
        tmp_path / "session.jsonl",
        [
            {
                "type": "user",
                "timestamp": "2026-04-20T23:59:59Z",
                "message": {"content": "<div> is overflowing; please fix it"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-04-21T00:00:00Z",
                "requestId": "request",
                "message": {"id": "message", "model": "claude-test"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-04-21T00:00:00Z",
                "requestId": "request",
                "message": {
                    "id": "message",
                    "model": "claude-test",
                    "usage": {"input_tokens": 7},
                },
            },
        ],
    )

    narrow = json.loads(run_reader("claude", "--root", str(tmp_path)).stdout)
    wide = json.loads(
        run_reader("claude", "--root", str(tmp_path), until="20260421").stdout
    )
    assert wide["daily"][0]["input_tokens"] == 7
    assert wide["daily"][0]["date"] == "2026-04-21"
    assert narrow["daily"] == []
    assert narrow["shape"] == [wide["shape"][0]]
    assert narrow["shape"][0]["user_prompts"] == 1


def test_copilot_keeps_subagent_tools_and_compaction_separate(tmp_path):
    def event(kind, data, **extra):
        return {
            "type": kind,
            "timestamp": "2026-04-20T12:00:00Z",
            "data": data,
            **extra,
        }

    write_records(
        tmp_path / "session" / "events.jsonl",
        [
            event("session.start", {"selectedModel": "gpt-5"}),
            event("tool.execution_start", {"toolName": "read"}, agentId="child"),
            event("tool.execution_complete", {"success": False}, agentId="child"),
            event(
                "session.usage_record",
                {"usage": {"model": "claude-test", "inputTokens": 1}},
                agentId="child",
            ),
            event(
                "session.compaction_complete",
                {"compactionTokensUsed": {"inputTokens": 3}},
            ),
            {"type": "session.usage_record", "data": {"usage": {"inputTokens": 9}}},
        ],
    )
    out = json.loads(run_reader("copilot", "--root", str(tmp_path)).stdout)
    shapes = {row["model"]: row for row in out["shape"]}
    assert shapes["claude-test"]["tool_uses"] == 1
    assert shapes["claude-test"]["tool_errors"] == 1
    assert shapes["gpt-5"]["tool_uses"] == 0
    assert shapes["gpt-5"]["assistant_turns"] == 0
    assert sum(row["input_tokens"] for row in out["daily"]) == 4
    assert (
        "incomplete scan: usage records without usable timestamps=1" in out["warnings"]
    )


def test_opencode_uses_xdg_path_and_payload_day_when_row_date_differs(
    tmp_path, monkeypatch
):
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg))
    database = xdg / "opencode" / "opencode.db"
    database.parent.mkdir(parents=True)
    payload_ms = 1776686400000
    record = {
        "role": "assistant",
        "modelID": "test",
        "time": {"created": payload_ms},
        "tokens": {"input": 7},
    }
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE message (time_created INTEGER, data TEXT)")
        conn.execute(
            "INSERT INTO message VALUES (?, ?)",
            (payload_ms + 86_400_000, json.dumps(record)),
        )
    out = json.loads(run_reader("opencode").stdout)
    assert out["daily"][0]["input_tokens"] == 7
    assert out["daily"][0]["date"] == "2026-04-20"
    new_day = json.loads(
        run_reader("opencode", since="20260421", until="20260421").stdout
    )
    assert new_day["daily"] == []
    assert new_day["warnings"] == []


def test_claude_preserves_cache_split_and_rejects_fractional_tokens(tmp_path):
    write_records(
        tmp_path / "session.jsonl",
        [
            {
                "type": "assistant",
                "timestamp": "2026-04-20T12:00:00Z",
                "message": {
                    "model": "claude-test",
                    "usage": {
                        "input_tokens": 1.9,
                        "cache_creation_input_tokens": 8,
                        "cache_creation": {"ephemeral_1h_input_tokens": 3},
                        "iterations": [{"type": "message"}],
                    },
                },
            }
        ],
    )
    report = json.loads(run_reader("claude", "--root", str(tmp_path)).stdout)
    assert report["daily"][0]["input_tokens"] == 0
    assert report["daily"][0]["cache_creation_1h_tokens"] == 3
    assert "hook_blocks" not in report["shape"][0]["supported_counters"]
    assert "incomplete scan: invalid token counts=1" in report["warnings"]


def test_copilot_keeps_prompt_only_session_and_bounds_cache_reads(tmp_path):
    write_records(
        tmp_path / "session" / "events.jsonl",
        [
            {"type": "session.start", "data": {"selectedModel": "gpt-5"}},
            {"type": "user.message", "timestamp": "2026-04-20T23:59:59Z", "data": {}},
            {
                "type": "session.usage_record",
                "timestamp": "2026-04-21T00:00:00Z",
                "data": {"usage": {"inputTokens": 7, "cacheReadTokens": 12}},
            },
        ],
    )
    report = json.loads(
        run_reader("copilot", "--root", str(tmp_path), until="20260421").stdout
    )
    prompt_day = next(row for row in report["shape"] if row["date"] == "2026-04-20")
    assert (prompt_day["user_prompts"], prompt_day["sessions"]) == (1, 1)
    assert report["daily"][0]["cache_read_tokens"] == 7
    assert "incomplete scan: cache reads exceeding input tokens=1" in report["warnings"]


def test_copilot_input_excludes_cache_writes(tmp_path):
    def usage(**tokens):
        return {
            "type": "session.usage_record",
            "timestamp": "2026-04-20T12:00:00Z",
            "data": {"usage": {"model": "claude-opus-5-5", **tokens}},
        }

    write_records(
        tmp_path / "session" / "events.jsonl",
        [
            usage(inputTokens=100, cacheReadTokens=60, cacheWriteTokens=30),
            # More writes than the input holds are cut to what is left.
            usage(inputTokens=50, cacheReadTokens=40, cacheWriteTokens=15),
        ],
    )
    report = json.loads(run_reader("copilot", "--root", str(tmp_path)).stdout)
    row = report["daily"][0]
    assert (
        row["input_tokens"],
        row["cache_creation_tokens"],
        row["cache_read_tokens"],
    ) == (10, 40, 100)
    assert report["warnings"] == [
        "incomplete scan: cache writes exceeding uncached input tokens=1"
    ]


def test_copilot_reports_unsearchable_session_root(tmp_path, monkeypatch):
    import runpy
    from collections import Counter

    reader = runpy.run_path(str(READERS / "copilot-reader.py"))
    child = tmp_path / "session"
    child.mkdir()
    original_lstat = os.lstat

    def inaccessible(path, *args, **kwargs):
        if Path(path) == child:
            raise PermissionError("test directory lacks search permission")
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", inaccessible)
    issues = Counter()
    assert list(reader["_iter_event_files"](str(tmp_path), issues)) == []
    assert issues == {"directory scan failures": 1}


def test_opencode_uses_row_timestamp_when_payload_null_and_rejects_fractional_tokens(
    tmp_path,
):
    path = tmp_path / "store.db"
    message = {"role": "assistant", "modelID": "test", "time": {"created": None}}
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE message (time_created INTEGER, data TEXT)")
        conn.executemany(
            "INSERT INTO message VALUES (?, ?)",
            [
                (1776686400000, json.dumps({**message, "tokens": {"input": value}}))
                for value in (7, 1.9)
            ],
        )
    report = json.loads(run_reader("opencode", "--db", str(path)).stdout)
    assert report["daily"][0]["input_tokens"] == 7
    assert "incomplete scan: skipped message rows=1" in report["warnings"]


def test_claude_deduplication_is_independent_of_daily_window(tmp_path):
    assistant = {
        "type": "assistant",
        "requestId": "request",
        "message": {
            "id": "message",
            "model": "claude-test",
            "usage": {"input_tokens": 7},
        },
    }
    write_records(
        tmp_path / "session.jsonl",
        [
            {**assistant, "timestamp": "2026-04-20T23:59:59Z"},
            {**assistant, "timestamp": "2026-04-21T00:00:00Z"},
        ],
    )
    wide = json.loads(
        run_reader("claude", "--root", str(tmp_path), until="20260421").stdout
    )
    first = json.loads(run_reader("claude", "--root", str(tmp_path)).stdout)
    second = json.loads(
        run_reader(
            "claude", "--root", str(tmp_path), since="20260421", until="20260421"
        ).stdout
    )
    assert first["daily"] + second["daily"] == wide["daily"]
    assert first["daily"][0]["messages"] == 1
    assert second["daily"] == []


def test_claude_attributes_next_day_tool_result_to_calling_model(tmp_path):
    write_records(
        tmp_path / "session.jsonl",
        [
            {
                "type": "assistant",
                "timestamp": "2026-04-20T23:59:59Z",
                "message": {
                    "model": "claude-first",
                    "usage": {},
                    "content": [{"type": "tool_use", "name": "Bash", "id": "tool"}],
                },
            },
            {
                "type": "user",
                "timestamp": "2026-04-21T00:00:00Z",
                "message": {
                    "content": [
                        {"type": "tool_result", "tool_use_id": "tool", "is_error": True}
                    ]
                },
            },
            {
                "type": "assistant",
                "timestamp": "2026-04-21T00:00:01Z",
                "message": {"model": "claude-second", "usage": {}},
            },
        ],
    )
    report = json.loads(
        run_reader(
            "claude", "--root", str(tmp_path), since="20260421", until="20260421"
        ).stdout
    )
    by_model = {row["model"]: row for row in report["shape"]}
    assert (
        by_model["claude-first"]["tool_results"],
        by_model["claude-first"]["tool_errors"],
    ) == (1, 1)
    assert by_model["claude-second"]["tool_results"] == 0


def test_copilot_marks_sparse_corruption_and_invalid_usage_incomplete(tmp_path):
    timestamp = "2026-04-20T12:00:00Z"
    path = tmp_path / "session" / "events.jsonl"
    record = {"type": "session.usage_record", "timestamp": timestamp}
    write_records(
        path,
        [
            *([{}] * 100),
            {**record, "data": {"usage": None}},
            {**record, "data": {"usage": []}},
            {**record, "data": None},
            {
                **record,
                "data": {
                    "usage": {"model": "gpt-5", "inputTokens": 1.9, "outputTokens": 3}
                },
            },
        ],
    )
    with path.open("ab") as stream:
        stream.write(b'{"type": "session.usage_record"')
    report = json.loads(run_reader("copilot", "--root", str(tmp_path)).stdout)
    assert report["daily"][0]["input_tokens"] == 0
    assert report["daily"][0]["output_tokens"] == 3
    assert "incomplete scan: invalid token counts=1" in report["warnings"]
    assert "incomplete scan: invalid usage payloads=3" in report["warnings"]
    assert "incomplete scan: malformed JSON lines=1" in report["warnings"]


def test_opencode_keeps_blank_payload_timestamp_and_survives_bad_sqlite_text(tmp_path):
    db = tmp_path / "store.db"
    timestamp = 1776686400000
    record = {"role": "assistant", "tokens": {"input": 7}, "time": {"created": ""}}
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE message (time_created, data TEXT)")
        conn.execute("INSERT INTO message VALUES (CAST(? AS TEXT), '{}')", (b"\xff",))
        conn.executemany(
            "INSERT INTO message VALUES (?, ?)",
            [
                (timestamp, json.dumps(record)),
                (timestamp, json.dumps({**record, "role": None})),
                (timestamp, json.dumps({**record, "role": []})),
            ],
        )
    report = json.loads(run_reader("opencode", "--db", str(db)).stdout)
    assert report["daily"][0]["input_tokens"] == 7
    assert "incomplete scan: skipped message rows=2" in report["warnings"]


def test_builtin_fixture_emits_rows_in_requested_historical_window(monkeypatch):
    monkeypatch.delenv("AIUSAGE_FIXTURE_READER_JSON", raising=False)
    report = json.loads(
        run_reader("fixture", since="20010301", until="20010301").stdout
    )
    assert report["daily"][0]["date"] == "2001-03-01"
    assert report["shape"][0]["date"] == "2001-03-01"


def test_fixture_reader_reports_non_utf8_override(tmp_path, monkeypatch):
    fixture = tmp_path / "fixture.json"
    fixture.write_bytes(b"\xff")
    monkeypatch.setenv("AIUSAGE_FIXTURE_READER_JSON", str(fixture))
    result = run_reader("fixture", check=False)
    assert result.returncode == 2, result.stderr
    assert "fixture read failed" in json.loads(result.stdout)["error"]


@pytest.mark.parametrize("until", ["20260420", "20260421"])
def test_claude_counts_copied_tool_results_once(tmp_path, until):
    def result(timestamp, tool_id):
        return {
            "type": "user",
            "timestamp": timestamp,
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": tool_id, "is_error": True}
                ]
            },
        }

    records = [
        {
            "type": "assistant",
            "timestamp": "2026-04-20T12:00:00Z",
            "requestId": "request",
            "message": {
                "id": "message",
                "model": "claude-test",
                "usage": {"input_tokens": 7},
                "content": [
                    {"type": "tool_use", "name": "Bash", "id": tool_id}
                    for tool_id in ("tool-1", "tool-2")
                ],
            },
        },
        result("2026-04-20T12:00:01Z", "tool-1"),
        result("2026-04-20T12:00:02Z", "tool-2"),
    ]
    write_records(tmp_path / "project-a" / "session.jsonl", records)
    write_records(tmp_path / "project-b" / "copy.jsonl", records)

    report = json.loads(
        run_reader("claude", "--root", str(tmp_path), until=until).stdout
    )
    (shape,) = report["shape"]
    assert (shape["tool_uses"], shape["tool_results"], shape["tool_errors"]) == (
        2,
        2,
        2,
    )


def test_claude_tool_result_deduplication_is_independent_of_daily_window(tmp_path):
    def records(timestamp):
        return [
            {
                "type": "assistant",
                "timestamp": "2026-04-20T23:59:58Z",
                "message": {
                    "model": "claude-test",
                    "usage": {},
                    "content": [{"type": "tool_use", "name": "Bash", "id": "tool"}],
                },
            },
            {
                "type": "user",
                "timestamp": timestamp,
                "message": {
                    "content": [{"type": "tool_result", "tool_use_id": "tool"}]
                },
            },
        ]

    write_records(
        tmp_path / "session.jsonl",
        records("2026-04-20T23:59:59Z") + records("2026-04-21T00:00:00Z"),
    )
    second = json.loads(
        run_reader(
            "claude", "--root", str(tmp_path), since="20260421", until="20260421"
        ).stdout
    )
    assert second["shape"] == []


def test_copilot_marks_sparse_usage_without_a_model_incomplete(tmp_path):
    record = {
        "type": "session.usage_record",
        "timestamp": "2026-04-20T12:00:00Z",
        "data": {"usage": {"inputTokens": 7}},
    }
    write_records(tmp_path / "session" / "events.jsonl", [*([{}] * 100), record])
    report = json.loads(run_reader("copilot", "--root", str(tmp_path)).stdout)
    assert report["daily"] == []
    assert report["warnings"] == [
        "incomplete scan: usage records without a known model=1"
    ]
    other_day = json.loads(
        run_reader(
            "copilot", "--root", str(tmp_path), since="20260421", until="20260421"
        ).stdout
    )
    assert other_day["warnings"] == []


@pytest.mark.parametrize("time", [{"created": "bad"}, {"created": []}, "bad"])
def test_opencode_uses_row_timestamp_when_payload_time_is_malformed(tmp_path, time):
    db = tmp_path / "store.db"
    record = {"role": "assistant", "tokens": {"input": 7}, "time": time}
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE message (time_created INTEGER, data TEXT)")
        conn.execute(
            "INSERT INTO message VALUES (?, ?)", (1776686400000, json.dumps(record))
        )
    report = json.loads(run_reader("opencode", "--db", str(db)).stdout)
    assert report["daily"][0]["input_tokens"] == 7
    assert report["daily"][0]["date"] == "2026-04-20"
    assert report["warnings"] == []


def test_copilot_failed_compaction_may_omit_usage(tmp_path):
    record = {
        "type": "session.compaction_complete",
        "timestamp": "2026-04-20T12:00:00Z",
    }
    write_records(
        tmp_path / "session" / "events.jsonl",
        [
            {**record, "data": {"success": False}},
            {
                **record,
                "data": {
                    "success": False,
                    "compactionTokensUsed": {"model": "gpt-5", "inputTokens": 7},
                },
            },
        ],
    )
    report = json.loads(run_reader("copilot", "--root", str(tmp_path)).stdout)
    assert report["warnings"] == []
    assert len(report["daily"]) == 1
    assert (report["daily"][0]["messages"], report["daily"][0]["input_tokens"]) == (
        1,
        7,
    )


@pytest.mark.parametrize(
    "data",
    [
        {"success": True},
        {"success": False, "compactionTokensUsed": None},
        {"success": False, "compactionTokensUsed": []},
        {},
    ],
)
def test_copilot_warns_about_malformed_compaction_usage(tmp_path, data):
    write_records(
        tmp_path / "session" / "events.jsonl",
        [
            {
                "type": "session.compaction_complete",
                "timestamp": "2026-04-20T12:00:00Z",
                "data": data,
            },
        ],
    )
    report = json.loads(run_reader("copilot", "--root", str(tmp_path)).stdout)
    assert report["warnings"] == ["incomplete scan: invalid usage payloads=1"]
    assert report["daily"] == []


def claude_turn(message_id, timestamp, usage, **message):
    return {
        "type": "assistant",
        "timestamp": timestamp,
        "requestId": f"request-{message_id}",
        "message": {"id": message_id, "model": "m", "usage": usage, **message},
    }


@pytest.mark.parametrize("final", [0, 1, 2])
def test_claude_bills_the_most_complete_copy_of_a_response(tmp_path, final):
    times = ["2026-04-20T23:59:58Z", "2026-04-20T23:59:59Z", "2026-04-21T00:00:00Z"]
    usages: list[dict] = [{"input_tokens": 5, "output_tokens": 1}] * 3
    usages[final] = {"input_tokens": 5, "output_tokens": 90, "speed": "standard"}
    records = [claude_turn("a", *pair) for pair in zip(times, usages, strict=False)]
    write_records(tmp_path / "session.jsonl", records)

    out = json.loads(
        run_reader("claude", "--root", str(tmp_path), until="20260421").stdout
    )
    (row,) = out["daily"]
    assert (row["date"], row["input_tokens"], row["output_tokens"]) == (
        "2026-04-20",
        5,
        90,
    )
    assert row["messages"] == out["shape"][0]["assistant_turns"] == 1


HOLE = b"\0" * 9
BAD_UTF8 = b'{"type":"assistant","text":"\xff"}'
TORN_RESPONSE = b'{"message":{"role":"assistant","content":[{"type":"te'
TORN_ATTACHMENT = b'{"type":"attachment","attachment":{"type":"te'
UNDATED = json.dumps(claude_turn("x", "bad", {"input_tokens": 9})).encode()


@pytest.mark.parametrize(
    "damage, days, warned, noticed",
    [
        (TORN_RESPONSE, (20, 20), True, False),
        (TORN_RESPONSE, (19, 21), True, False),
        (TORN_RESPONSE, (18, 19), False, False),
        (TORN_RESPONSE, (21, 22), False, False),
        (BAD_UTF8, (20, 20), True, False),
        (BAD_UTF8, (18, 19), False, False),
        (UNDATED, (20, 20), True, False),
        (UNDATED, (18, 19), False, False),
        (HOLE, (20, 20), False, True),
        (HOLE, (18, 19), False, False),
        (TORN_ATTACHMENT, (20, 20), False, False),
    ],
)
def test_claude_reports_lost_usage_only_near_the_window(
    tmp_path, damage, days, warned, noticed
):
    before, after = (
        json.dumps(
            claude_turn(str(i), f"2026-04-{day}T12:00:00Z", {"input_tokens": 1})
        ).encode()
        for i, day in enumerate(days)
    )
    # Enough healthy lines to stay below the share that always warns.
    lines = [before, damage, after, *[b"{}"] * 40]
    (tmp_path / "session.jsonl").write_bytes(b"\n".join(lines) + b"\n")
    out = json.loads(run_reader("claude", "--root", str(tmp_path)).stdout)
    assert bool(out["warnings"]) == warned
    assert bool(out["notices"]) == noticed


def test_claude_dates_trailing_damage_by_file_time(tmp_path):
    path = tmp_path / "session.jsonl"
    healthy = json.dumps(
        claude_turn("a", "2026-04-18T12:00:00Z", {"input_tokens": 1})
    ).encode()
    path.write_bytes(b"\n".join([healthy, *[b"{}"] * 40, TORN_RESPONSE, b""]))
    for day, warned in ((19, False), (20, True)):
        modified = 1776600000 + (day - 19) * 86400  # noon UTC on that day
        os.utime(path, (modified, modified))
        out = json.loads(run_reader("claude", "--root", str(tmp_path)).stdout)
        assert bool(out["warnings"]) == warned


def test_claude_only_notes_a_line_still_being_written(tmp_path):
    healthy = json.dumps(
        claude_turn("a", "2026-04-20T12:00:00Z", {"input_tokens": 1})
    ).encode()
    lines = [healthy, *[b"{}"] * 40, TORN_RESPONSE + b"\xc3"]
    (tmp_path / "session.jsonl").write_bytes(b"\n".join(lines))
    out = json.loads(
        run_reader("claude", "--root", str(tmp_path), until="99991231").stdout
    )
    assert out["warnings"] == []
    assert "unfinished last lines=1" in out["notices"][0]


def test_claude_counts_copied_prompts_once(tmp_path):
    prompt = {
        "type": "user",
        "uuid": "prompt",
        "timestamp": "2026-04-20T10:00:00Z",
        "message": {"content": "please fix it"},
    }
    # The unanswered copy must not hide the prompt from the answered ones.
    write_records(tmp_path / "unanswered.jsonl", [prompt])
    for name in ("original", "fork"):
        write_records(
            tmp_path / f"{name}.jsonl",
            [prompt, claude_turn(name, "2026-04-20T10:01:00Z", {"input_tokens": 1})],
        )
    out = json.loads(run_reader("claude", "--root", str(tmp_path)).stdout)
    assert out["shape"][0]["user_prompts"] == 1
    assert out["shape"][0]["assistant_turns"] == 2


def test_copilot_reads_and_detects_a_relocated_home(tmp_path):
    from test_aiusage_accounting import load_aiusage

    detect = {tool["name"]: tool["detect"] for tool in load_aiusage().DEFAULT_TOOLS}
    env = {**os.environ, "HOME": str(tmp_path), "TZ": "UTC"}
    env["COPILOT_HOME"] = str(tmp_path / "moved home")
    probe = ["sh", "-c", detect["copilot"]]
    assert subprocess.run(probe, env=env).returncode == 1
    write_records(
        tmp_path / "moved home" / "session-state" / "s" / "events.jsonl",
        [
            {
                "type": "session.usage_record",
                "timestamp": "2026-04-20T12:00:00Z",
                "data": {"usage": {"model": "gpt-5", "inputTokens": 7}},
            }
        ],
    )
    assert subprocess.run(probe, env=env).returncode == 0
    result = subprocess.run(
        [sys.executable, "-I", str(READERS / "copilot-reader.py")]
        + ["--since", "20260420", "--until", "20260420"],
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert json.loads(result.stdout)["daily"][0]["input_tokens"] == 7


@pytest.mark.parametrize(
    "folder, prompts",
    [
        ("s/subagents", 0),
        ("s/subagents/workflows/wf_1", 0),
        ("workflows/subagents", 0),
        ("workflows/wf_1", 1),
        ("workflows", 1),
    ],
)
def test_claude_skips_prompts_written_for_subagents(tmp_path, folder, prompts):
    prompt = {
        "type": "user",
        "uuid": "brief",
        "timestamp": "2026-04-20T10:00:00Z",
        "message": {"content": "check one file"},
    }
    write_records(
        tmp_path / "project" / folder / "agent-a.jsonl",
        [prompt, claude_turn("a", "2026-04-20T10:01:00Z", {"input_tokens": 4})],
    )
    out = json.loads(run_reader("claude", "--root", str(tmp_path)).stdout)
    assert out["daily"][0]["input_tokens"] == 4
    assert out["shape"][0]["user_prompts"] == prompts


def test_opencode_counts_messages_copied_by_a_fork_once(tmp_path):
    path = tmp_path / "opencode.db"
    created = 1776686400000

    def message(completed, tokens=7):
        time = {"created": created}
        if completed is not None:
            time["completed"] = completed
        return {
            "role": "assistant",
            "modelID": "test",
            "time": time,
            "tokens": {"input": tokens},
        }

    rows = [
        ("original", message(created + 5)),
        ("fork", message(created + 5)),
        ("second-fork", message(created + 5)),
        # Parallel requests can start together. Only a full match is a copy.
        ("other", message(created + 6)),
        ("other", message(created + 5, tokens=8)),
        ("running", message(None)),
        ("running-too", message(None)),
    ]
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE message (session_id TEXT, time_created INTEGER, data TEXT)"
        )
        conn.executemany(
            "INSERT INTO message VALUES (?, ?, ?)",
            [(session, created, json.dumps(data)) for session, data in rows],
        )
    report = json.loads(run_reader("opencode", "--db", str(path)).stdout)
    (row,) = report["daily"]
    assert (row["input_tokens"], row["messages"]) == (36, 5)
    assert report["shape"][0]["assistant_turns"] == 5
    assert report["copied_messages"] == 2
    assert report["warnings"] == []
