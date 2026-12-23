from __future__ import annotations

import gzip
import sys

from test_topic_time_flow import (
    codex_root_rows,
    epoch,
    hermetic_tmp,
    jsonl_bytes,
    ms,
    parse_only_session,
    pi_rows,
    rec,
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
