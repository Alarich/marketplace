from __future__ import annotations

import gzip
import json
import sys

import pytest

from test_topic_time_flow import (
    codex_root_rows,
    epoch,
    hermetic_tmp,
    jsonl_bytes,
    ms,
    parse_only_session,
    pi_rows,
    rec,
    run_topic_time,
    write_archive_config,
    write_codex_archive,
    write_copilot_archive,
    write_opencode_archive,
    write_pi_session,
)


def test_claude_subagent_classification_uses_archive_layout(tmp_path):
    archive = tmp_path / "subagents" / "archive"
    project = archive / "hosts/example-host/projects/subagents"
    parent = project / "s.jsonl"
    agent = project / "s/subagents/agent-worker.jsonl"
    agent.parent.mkdir(parents=True)
    row = {
        "type": "user",
        "timestamp": "2026-02-03T10:00:00Z",
        "message": {"role": "user", "content": "synthetic prompt"},
    }
    for path in (parent, agent):
        path.write_bytes(jsonl_bytes([row]))

    _, session = parse_only_session(archive, "claude-code")
    assert {
        event.source_path: (event.parent_scope, event.human_input)
        for event in session.events
    } == {parent: (True, True), agent: (False, False)}


def test_codex_continues_after_malformed_response_items(tmp_path):
    archive = tmp_path / "archive"
    day = write_codex_archive(archive)
    stamp = "2026-02-03T10:00:15Z"
    depth = sys.getrecursionlimit() + 10
    excessive_nesting = "[" * depth + "0" + "]" * depth
    malformed = [
        {"type": []},
        {"type": "function_call", "name": "Bash", "arguments": excessive_nesting},
        {"type": "function_call_output", "call_id": [], "output": "synthetic result"},
    ]
    rows = codex_root_rows()
    rows[1:1] = [rec(stamp, "response_item", payload) for payload in malformed]
    (day / "rollout-root.jsonl.gz").write_bytes(gzip.compress(jsonl_bytes(rows)))

    _, session = parse_only_session(archive, "codex")
    assert any(event.tool_name == "Bash" for event in session.events)
    assert any(
        surface.text == "Applying tier two"
        for event in session.events
        for surface in event.text_surfaces
    )


def test_copilot_uses_plain_copy_when_gzip_header_is_corrupt(tmp_path):
    archive = tmp_path / "archive"
    plain = write_copilot_archive(archive, gz=False)
    compressed = plain.with_suffix(".jsonl.gz")
    compressed.write_bytes(b"synthetic corrupt gzip header")

    descriptor, session = parse_only_session(archive, "copilot")
    assert descriptor.paths == (plain,)
    assert session.events

    compressed.write_bytes(gzip.compress(plain.read_bytes()))
    descriptor, session = parse_only_session(archive, "copilot")
    assert descriptor.paths == (compressed, plain)
    assert session.paths == (compressed,)
    assert session.events

    compressed.write_bytes(gzip.compress(plain.read_bytes())[:-8])
    descriptor, session = parse_only_session(archive, "copilot")
    assert descriptor.paths == (compressed, plain)
    assert session.paths == (plain,)
    assert session.events


def test_copilot_continues_after_malformed_metadata(tmp_path):
    archive = tmp_path / "archive"
    path = write_copilot_archive(archive, gz=False)
    header, _, tail = path.read_bytes().partition(b"\n")
    malformed = [
        {
            "type": "assistant.message",
            "data": {"content": "retained", "toolRequests": 1},
        },
        {"type": "tool.execution_complete", "data": {"toolCallId": []}},
        {"type": {}, "data": {}},
    ]
    path.write_bytes(header + b"\n" + jsonl_bytes(malformed) + tail)

    _, session = parse_only_session(archive, "copilot")
    assert any(warning.code == "unknown_entry" for warning in session.warnings)
    assert any(
        surface.text == "retained"
        for event in session.events
        for surface in event.text_surfaces
    )
    assert any(event.kind == "user_prompt" for event in session.events)


def test_opencode_attachments_failures_and_deep_json_keep_valid_events(
    tmp_path, monkeypatch
):
    hermetic_tmp(monkeypatch, tmp_path)
    archive = tmp_path / "archive"
    stamp = "2026-02-03T10:00:01Z"
    when = ms(stamp)
    depth = sys.getrecursionlimit() + 10
    deep = "[" * depth + "0" + "]" * depth

    def extra(conn, message, part):
        conn.execute(
            "INSERT INTO message VALUES (?, ?, ?, ?)",
            ("broken", "ses_root", when, deep),
        )
        message("attachment", "ses_root", stamp, {"role": "user"})
        part("attachment", "attachment", "ses_root", stamp, {"type": "file"})
        conn.execute(
            "INSERT INTO part VALUES (?, ?, ?, ?, ?)",
            ("broken", "attachment", "ses_root", when, deep),
        )
        message("failed-question", "ses_root", stamp, {"role": "assistant"})
        part(
            "failed-question",
            "failed-question",
            "ses_root",
            stamp,
            {
                "type": "tool",
                "tool": "question",
                "state": {
                    "status": "error",
                    "error": "validation rejected the question",
                    "time": {"start": when, "end": when + 1},
                },
            },
        )

    write_opencode_archive(archive, tmp_path, extra)
    _, session = parse_only_session(archive, "opencode")
    assert any(
        event.kind == "user_prompt"
        and event.ts is not None
        and event.ts.timestamp() == epoch(stamp)
        and not event.text_surfaces
        for event in session.events
    )
    result = next(
        event
        for event in session.events
        if any(
            s.text == "validation rejected the question" for s in event.text_surfaces
        )
    )
    assert result.kind == "tool_result"
    assert result.tool_name != "AskUserQuestion"
    assert any(event.tool_name == "AskUserQuestion" for event in session.events)


def test_pi_continues_after_malformed_entry_and_block_types(tmp_path):
    archive = tmp_path / "archive"
    rows = pi_rows("pricing")
    rows[1:1] = [
        {"type": []},
        {
            "type": "message",
            "message": {
                "role": "assistant",
                "content": [{"type": {}}, {"type": "text", "text": "retained"}],
            },
        },
    ]
    write_pi_session(archive, "example-host", "pi-dir", "pi-session", rows)

    _, session = parse_only_session(archive, "pi")
    assert any(warning.code == "unknown_entry" for warning in session.warnings)
    assert any(
        surface.text == "retained"
        for event in session.events
        for surface in event.text_surfaces
    )
    assert any(event.kind == "user_prompt" for event in session.events)


def test_claude_root_in_subagents_project_preserves_duration(tmp_path):
    import json

    from topic_time.adapters import claude

    root = tmp_path / "subagents" / "hosts" / "host" / "projects" / "subagents"
    worker = root / "session" / "subagents" / "worker.jsonl"
    worker.parent.mkdir(parents=True)
    path = root / "session.jsonl"
    event = {"timestamp": "2026-02-01T00:00:00Z", "type": "system", "durationMs": 500}
    for source in (path, worker):
        source.write_text(json.dumps(event) + "\n")
    descriptor = claude.SessionDescriptor(
        "claude-code", "host", "session", "subagents", (path, worker)
    )
    session = claude.parse_descriptor(descriptor)
    assert {event.source_path: event.duration_ms for event in session.events} == {
        path: 500,
        worker: 0,
    }


def test_codex_cache_count_cannot_exceed_input():
    from topic_time.adapters import codex

    usage = codex._usage_bundle({"input_tokens": 10, "cached_input_tokens": 20})
    assert usage.input == 0
    assert usage.cache_read == 10


def test_codex_cache_writes_are_separate_from_input():
    from topic_time.adapters import codex

    def split(model="gpt-5.6", reports=False, **counts):
        last = {"input_tokens": 2000, "cached_input_tokens": 500, **counts}
        usage = codex._usage_bundle(last, model, reports)
        return usage.input, usage.cache_creation, usage.cache_read

    assert split(cache_write_input_tokens=600) == (900, 600, 500)
    assert split(cache_write_input_tokens=9000) == (0, 1500, 500)
    # A log that never reports writes gets an estimate for models that charge.
    assert split() == (0, 1500, 500)
    assert split(reports=True) == (1500, 0, 500)
    assert split(model="gpt-5.5") == (1500, 0, 500)
    assert split(input_tokens=1000) == (500, 0, 500)


def test_a_pi_cost_of_zero_is_not_a_price(tmp_path):
    from topic_time.adapters import pi
    from topic_time.adapters.model import NormalizedSession

    session = NormalizedSession("pi", "example", "s", "project", ())

    def cost(total):
        message = {"usage": {"input": 10, "output": 5, "cost": {"total": total}}}
        return pi._usage(message, tmp_path, 1, session).cost_usd

    assert cost(0) is None
    assert cost(0.02) == 0.02


def test_copilot_subagent_model_and_aborted_usage(tmp_path):
    import json

    from topic_time.adapters import copilot

    records = [
        {"type": "session.start", "data": {"selectedModel": "main-model"}},
        {
            "type": "session.model_change",
            "agentId": "worker",
            "data": {"newModel": "worker-model"},
        },
        {
            "type": "session.usage_record",
            "agentId": "worker",
            "data": {"usage": {"inputTokens": 12}},
        },
        {"type": "abort", "agentId": "worker"},
        {
            "type": "assistant.message",
            "agentId": "worker",
            "timestamp": "2026-02-01T00:00:01Z",
            "data": {"content": "fresh reply"},
        },
        {
            "type": "session.usage_record",
            "agentId": "worker",
            "data": {"usage": {"inputTokens": 13}},
        },
        {
            "type": "assistant.message",
            "agentId": "worker",
            "timestamp": "2026-02-01T00:00:02Z",
            "data": {"content": "next reply"},
        },
    ]
    path = tmp_path / "events.jsonl"
    path.write_text("\n".join(map(json.dumps, records)) + "\n")
    session = copilot.parse_session_file("host", "session", path)
    first, second, aborted = session.events
    assert first.usage is None
    assert second.usage.input == 13 and second.model == "worker-model"
    assert aborted.ts is None
    assert aborted.usage.input == 12 and aborted.model == "worker-model"


def test_opencode_discovery_refreshes_replaced_snapshot(tmp_path, monkeypatch):
    import sqlite3

    from topic_time.adapters import opencode

    monkeypatch.setattr(opencode, "_CONNECTIONS", {})
    monkeypatch.setattr(opencode, "_SWEPT", [])
    monkeypatch.setattr(opencode.tempfile, "gettempdir", lambda: str(tmp_path))
    archive = tmp_path / "archive"
    snapshot = (
        archive
        / "hosts"
        / "host"
        / "harnesses"
        / "opencode"
        / "latest"
        / "opencode.db.gz"
    )
    snapshot.parent.mkdir(parents=True)
    for sid in ("old", "new"):
        db = tmp_path / f"{sid}.db"
        conn = sqlite3.connect(db)
        with conn:
            conn.execute("CREATE TABLE session(id, parent_id, directory, time_created)")
            conn.execute("INSERT INTO session VALUES (?, NULL, NULL, NULL)", (sid,))
        conn.close()
        replacement = tmp_path / f"{sid}.gz"
        replacement.write_bytes(gzip.compress(db.read_bytes()))
        replacement.replace(snapshot)
        assert [d.sid for d in opencode.discover_descriptors(archive)] == [sid]
    for _, connection in opencode._CONNECTIONS.values():
        connection.close()


def test_opencode_stale_sweep_keeps_locked_copy(tmp_path, monkeypatch):
    import fcntl
    import os

    from topic_time.adapters import opencode

    copy = tmp_path / "topic-time-opencode-running"
    copy.mkdir()
    handle = os.open(copy, os.O_RDONLY)
    monkeypatch.setattr(opencode, "_SWEPT", [])
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        os.utime(copy, (1000000000, 1000000000))
        opencode._sweep_stale(str(tmp_path))
        assert copy.is_dir()
    finally:
        os.close(handle)
    opencode._SWEPT.clear()
    opencode._sweep_stale(str(tmp_path))
    assert not copy.exists()


def test_opencode_missing_tmpdir_warns_and_skips(monkeypatch, tmp_path):
    from topic_time.adapters import opencode

    def no_temp_dir():
        raise FileNotFoundError("unavailable")

    monkeypatch.setattr(opencode.tempfile, "gettempdir", no_temp_dir)
    warnings = []
    assert opencode._open_snapshot_copy(tmp_path / "snapshot.db.gz", warnings) is None
    assert [warning.code for warning in warnings] == ["read_failed"]


def test_copilot_compaction_warns_on_malformed_usage_and_bills_failed_usage(tmp_path):
    import json

    from topic_time.adapters import copilot

    path = tmp_path / "events.jsonl"
    rows = [{"type": "session.start", "data": {"selectedModel": "model"}}]
    rows.extend(
        {"type": "session.compaction_complete", "data": data}
        for data in (
            {"success": False},
            {"success": False, "compactionTokensUsed": {"inputTokens": 12}},
            {"success": False, "compactionTokensUsed": None},
            {"success": True},
            "malformed",
            {"success": True, "compactionTokensUsed": {"inputTokens": 16}},
        )
    )
    path.write_text("\n".join(map(json.dumps, rows)) + "\n")
    session = copilot.parse_session_file("host", "session", path)
    assert [(event.model, event.usage.input) for event in session.events] == [
        ("model", 12),
        ("model", 16),
    ]
    assert [(warning.line, warning.code) for warning in session.warnings] == [
        (4, "malformed_usage"),
        (5, "malformed_usage"),
        (6, "malformed_usage"),
    ]


def test_codex_modern_reply_and_usage_do_not_recount_legacy_records(tmp_path):
    import json

    from topic_time.adapters import codex

    ts = "2026-02-03T10:00:00Z"
    header = rec(ts, "session_meta", {"id": "session", "cwd": "/synthetic/project"})
    content = [{"text": "example-feature complete"}]
    modern_reply = rec(
        ts, "response_item", {"type": "agent_message", "content": content}
    )
    legacy_reply = rec(
        ts,
        "response_item",
        {"type": "message", "role": "assistant", "content": content},
    )
    counts = {"input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 3}
    modern_usage = {
        "type": "token_usage_record",
        "timestamp": ts,
        "usage": counts,
        "model": "demo-modern",
    }
    legacy_usage = rec(
        ts, "event_msg", {"type": "token_count", "info": {"last_token_usage": counts}}
    )
    path = tmp_path / "session.jsonl"
    for rows in (
        [header, modern_reply, modern_usage],
        [header, modern_reply, modern_usage, legacy_usage, legacy_reply, modern_usage],
    ):
        path.write_text("\n".join(map(json.dumps, rows)) + "\n")
        events = codex.parse_thread_file(path, [])
        assert [s.text for event in events for s in event.text_surfaces] == [
            "example-feature complete"
        ]
        usage_events = [event for event in events if event.usage is not None]
        assert len(usage_events) == 1
        assert usage_events[0].usage == codex.UsageBundle(
            input=8, cache_read=2, output=3
        )
        if legacy_usage not in rows:
            assert usage_events[0].model == "demo-modern"


def write_claude_session(archive, rows, slug="-synthetic-my-app"):
    path = archive / "hosts/example-host/projects" / slug / f"s{slug}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(jsonl_bytes(rows))


def test_claude_splits_usage_by_billed_model(tmp_path):
    def usage(tokens, one_hour, **extra):
        return {
            "input_tokens": tokens,
            "output_tokens": tokens,
            "cache_creation_input_tokens": tokens,
            "cache_read_input_tokens": tokens,
            "cache_creation": {"ephemeral_1h_input_tokens": one_hour},
            **extra,
        }

    row = {
        "type": "assistant",
        "timestamp": "2026-02-03T10:00:00Z",
        "requestId": "request",
        "message": {
            "id": "message",
            "model": "claude-main",
            "content": [{"type": "text", "text": "reply"}],
            "usage": usage(
                100,
                20,
                speed="fast",
                iterations=[
                    usage(40, 20, type="message"),
                    usage(7, 9, type="advisor_message", model="claude-advisor"),
                    usage(60, 30, type="message"),
                ],
            ),
        },
    }
    archive = tmp_path / "archive"
    # Claude Code repeats a request's usage on each of its records.
    write_claude_session(archive, [row, row])

    _, session = parse_only_session(archive, "claude-code")
    billed = [
        (event.model, event.usage.input, event.usage.cache_creation_1h)
        for event in session.events
        if event.usage is not None
    ]
    assert billed == [("claude-advisor", 7, 7), ("claude-main-fast", 100, 50)]


def test_claude_bills_a_fallback_request_once(tmp_path):
    def usage(tokens, one_hour, **extra):
        return {
            "output_tokens": tokens,
            "cache_creation_input_tokens": tokens,
            "cache_creation": {"ephemeral_1h_input_tokens": one_hour},
            **extra,
        }

    iterations = [
        usage(90, 90, type="message", model="claude-first"),
        usage(100, 20, type="fallback_message", model="claude-main"),
    ]
    row = {
        "type": "assistant",
        "timestamp": "2026-02-03T10:00:00Z",
        "requestId": "request",
        "message": {
            "id": "message",
            "model": "claude-main",
            "content": "reply",
            "usage": usage(100, 20, iterations=iterations),
        },
    }
    archive = tmp_path / "archive"
    write_claude_session(archive, [row])
    _, session = parse_only_session(archive, "claude-code")
    assert [
        (event.model, event.usage.output, event.usage.cache_creation_1h)
        for event in session.events
        if event.usage is not None
    ] == [("claude-main", 100, 20)]


def test_claude_bills_the_largest_usage_of_a_request(tmp_path):
    def row(output, advisor):
        iterations = [
            {"type": "advisor_message", "model": "advisor", "output_tokens": advisor}
        ]
        return {
            "type": "assistant",
            "timestamp": "2026-02-03T10:00:00Z",
            "requestId": "request",
            "message": {
                "id": "message",
                "model": "claude-main",
                "content": "reply",
                "usage": {"output_tokens": output, "iterations": iterations},
            },
        }

    archive = tmp_path / "archive"
    write_claude_session(archive, [row(1, 2), row(90, 5), row(40, 3)])
    _, session = parse_only_session(archive, "claude-code")
    assert [(e.model, e.usage.output) for e in session.events if e.usage] == [
        ("advisor", 5),
        ("claude-main", 90),
    ]


@pytest.mark.parametrize(
    ("sid", "folder"),
    [("workflows", "subagents"), ("s", "subagents/workflows/subagents")],
)
def test_claude_subagent_scope_survives_confusing_folder_names(tmp_path, sid, folder):
    archive = tmp_path / "archive"
    path = archive / "hosts/example-host/projects/-synthetic" / sid / folder
    path.mkdir(parents=True)
    row = {
        "type": "user",
        "timestamp": "2026-02-03T10:00:00Z",
        "message": {"role": "user", "content": "delegated"},
    }
    (path / "agent-one.jsonl").write_bytes(jsonl_bytes([row]))

    descriptor, session = parse_only_session(archive, "claude-code")
    assert descriptor.sid == sid
    assert [(e.parent_scope, e.human_input) for e in session.events] == [(False, False)]


def test_claude_workflow_agents_are_subagents(tmp_path):
    def row(kind, content, minute, **message):
        return {
            "type": kind,
            "timestamp": f"2026-02-03T10:{minute:02d}:00Z",
            "requestId": message.get("id"),
            "message": {"role": kind, "content": content, **message},
        }

    def reply(request, minute):
        usage = {"output_tokens": 10}
        return row("assistant", "text", minute, id=request, model="m", usage=usage)

    question = {"type": "tool_use", "id": "q", "name": "AskUserQuestion", "input": {}}
    answer = {"type": "tool_result", "tool_use_id": "q", "content": "yes"}
    archive = tmp_path / "archive"
    write_claude_session(archive, [row("user", "go", 0), reply("a", 1)])
    project = archive / "hosts/example-host/projects/-synthetic-my-app"
    run = project / "s-synthetic-my-app/subagents/workflows/run"
    run.mkdir(parents=True)
    (run / "agent-one.jsonl").write_bytes(
        jsonl_bytes(
            [
                row("user", "delegated", 2),
                # A request also logged by the main session is billed once.
                reply("a", 3),
                reply("b", 4),
                row("assistant", [question], 5),
                row("user", [answer], 6),
            ]
        )
    )

    _, session = parse_only_session(archive, "claude-code")
    assert sum(event.usage.output for event in session.events if event.usage) == 20
    assert [(event.parent_scope, event.human_input) for event in session.events] == [
        (True, True),
        (True, False),
        *[(False, False)] * 4,
        # Only the person's answer to a question counts from a subagent.
        (False, True),
    ]


def test_claude_cwd_filter_uses_the_logged_cwd(tmp_path):
    archive = tmp_path / "archive"
    checker = "/synthetic/.local/share/ai-dev-tools/mission-keeper/runs/x"
    for cwd in ("/synthetic/my-app", checker):
        write_claude_session(
            archive,
            [
                {"type": "summary", "summary": "no cwd here"},
                {
                    "type": "user",
                    "timestamp": "2026-02-03T10:00:00Z",
                    "cwd": cwd,
                    "message": {"role": "user", "content": "synthetic needle"},
                },
                {
                    "type": "assistant",
                    "timestamp": "2026-02-03T10:01:00Z",
                    "cwd": cwd,
                    "message": {"role": "assistant", "content": "needle reply"},
                },
            ],
            slug=cwd.replace("/", "-"),
        )
    config = write_archive_config(tmp_path, archive)

    def cwds(*args):
        result = run_topic_time(
            config, "report", "--keywords", "needle", "--json", *args
        )
        return [row["cwd"] for row in json.loads(result.stdout)["per_session"]]

    assert cwds("--cwd-match", "*/my-app") == ["/synthetic/my-app"]
    assert cwds("--cwd-match", "*/my/app") == []
    # Mission-keeper's own checker sessions are not topic work.
    assert cwds() == ["/synthetic/my-app"]


def test_commands_the_person_ran_are_not_tool_results(tmp_path):
    rows = pi_rows("pi-shell")[:1] + [
        {
            "type": "message",
            "id": "shell",
            "timestamp": "2026-02-04T10:00:00Z",
            "message": {"role": "bashExecution", "command": "ls", "output": "a"},
        }
    ]
    write_pi_session(tmp_path / "pi", "example-host", "dir", "pi-shell", rows)
    _, session = parse_only_session(tmp_path / "pi", "pi")
    assert [event.kind for event in session.events] == ["user_command"]

    log = write_copilot_archive(tmp_path / "copilot", gz=False)
    start = log.read_text(encoding="utf-8").splitlines()[0]
    done = {
        "type": "tool.execution_complete",
        "timestamp": "2026-02-04T10:00:00Z",
        "data": {"toolCallId": "t", "isUserRequested": True, "result": {}},
    }
    log.write_text(f"{start}\n{json.dumps(done)}\n", encoding="utf-8")
    _, session = parse_only_session(tmp_path / "copilot", "copilot")
    assert [event.kind for event in session.events] == ["user_command"]

    write_claude_session(
        tmp_path / "claude",
        [
            {
                "type": "user",
                "timestamp": "2026-02-04T10:00:00Z",
                "message": {"role": "user", "content": text},
            }
            for text in ("<bash-input>ls</bash-input>", "<bash-stdout>a</bash-stdout>")
        ],
    )
    _, session = parse_only_session(tmp_path / "claude", "claude-code")
    assert [event.kind for event in session.events] == ["user_command"] * 2
