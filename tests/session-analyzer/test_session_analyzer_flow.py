from __future__ import annotations

import gzip
import importlib.machinery
import importlib.util
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SESSION_ANALYZER = ROOT / "session-analyzer" / "bin" / "session-analyzer"
OPEN_MS = 1770120000000  # 2026-02-03T12:00:00Z


def load_analyzer():
    loader = importlib.machinery.SourceFileLoader(
        "session_analyzer_mod", str(SESSION_ANALYZER)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def write_jsonl(
    path: Path, rows: list[dict[str, Any]], *, malformed: bool = False
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(json.dumps(row) for row in rows) + "\n"
    if malformed:
        body += "{not-json\n"
    path.write_text(body, encoding="utf-8")


def write_gzip_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def write_opencode(
    snapshot: Path, sessions: list[dict[str, Any]], *, parts_table: bool = True
) -> None:
    """Write a snapshot; each session has `messages` of (data, parts)."""
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        db = Path(folder) / "opencode.db"
        conn = sqlite3.connect(db)
        conn.execute(
            "CREATE TABLE session (id TEXT, parent_id TEXT, directory TEXT, time_created INTEGER)"
        )
        conn.execute(
            "CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, data TEXT)"
        )
        if parts_table:
            conn.execute(
                "CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INTEGER, data TEXT)"
            )
        for session in sessions:
            sid = session["id"]
            conn.execute(
                "INSERT INTO session VALUES (?, ?, ?, ?)",
                (
                    sid,
                    session.get("parent"),
                    session.get("directory", "/private/open"),
                    session["created"],
                ),
            )
            for index, (data, parts) in enumerate(session.get("messages", [])):
                message_id = f"{sid}-{index}"
                created = data["time"]["created"] if isinstance(data, dict) else 0
                conn.execute(
                    "INSERT INTO message VALUES (?, ?, ?, ?)",
                    (
                        message_id,
                        sid,
                        created,
                        json.dumps(data) if isinstance(data, dict) else data,
                    ),
                )
                for number, part in enumerate(parts if parts_table else []):
                    conn.execute(
                        "INSERT INTO part VALUES (?, ?, ?, ?, ?)",
                        (
                            f"{message_id}-{number}",
                            message_id,
                            sid,
                            created,
                            json.dumps(part),
                        ),
                    )
        conn.commit()
        conn.close()
        with gzip.open(snapshot, "wb") as handle:
            handle.write(db.read_bytes())


def config_for(
    tmp_path: Path,
    archive_root: Path,
    data_dir: Path,
    harnesses: dict[str, Any] | None = None,
) -> Path:
    config = tmp_path / "session-analyzer.json"
    body: dict[str, Any] = {
        "archive_root": str(archive_root),
        "data_dir": str(data_dir),
    }
    if harnesses is not None:
        body["harnesses"] = harnesses
    config.write_text(json.dumps(body), encoding="utf-8")
    return config


def run_analyzer(config: Path, *args: str, check: bool = True):
    return subprocess.run(
        [str(SESSION_ANALYZER), *args, "--config", str(config)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=check,
        timeout=60,
    )


def test_session_analyzer_rejects_public_scope_output_path(tmp_path, monkeypatch):
    analyzer = load_analyzer()
    monkeypatch.setattr(analyzer, "CHECKOUT_ROOT", tmp_path)
    public_output = tmp_path / "existing.txt"
    public_output.write_text("untouched")

    try:
        analyzer._resolve_output_path(str(public_output), tmp_path / "data")
    except ValueError as exc:
        assert "--output inside this repo" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("public output path was accepted")

    assert public_output.read_text() == "untouched"


def make_mixed_archive(archive: Path) -> None:
    write_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "projects"
        / "example-project"
        / "shared-sid.jsonl",
        [
            {
                "type": "user",
                "sessionId": "shared-sid",
                "timestamp": "2026-02-03T09:00:00Z",
                "message": {"content": "PRIVATE_PROMPT_SECRET pricing migration"},
            },
            {
                "type": "assistant",
                "sessionId": "shared-sid",
                "timestamp": "2026-02-03T09:01:00Z",
                "message": {
                    "model": "gpt-5",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tool-1",
                            "name": "Bash",
                            "input": {"command": "cat /private/customer/path"},
                        }
                    ],
                    "usage": {"input_tokens": 11, "output_tokens": 7},
                },
                "gitBranch": "PRIVATE-BRANCH-NAME",
            },
            {
                "type": "user",
                "sessionId": "shared-sid",
                "timestamp": "2026-02-03T09:02:00Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tool-1",
                            "is_error": True,
                            "content": "PRIVATE_TOOL_OUTPUT /private/customer/path failed",
                        }
                    ]
                },
            },
        ],
    )
    pi_rows = [
        {
            "type": "session",
            "id": "shared-sid",
            "timestamp": "2026-02-03T10:00:00Z",
            "cwd": "/private/pi/project",
            "parentSession": {"id": "PRIVATE_PARENT"},
        },
        {
            "type": "message",
            "timestamp": "2026-02-03T09:59:00Z",
            "message": {"role": "user", "content": "copied history ignored"},
        },
        {
            "type": "session_info",
            "timestamp": "2026-02-03T10:00:01Z",
            "name": "PRIVATE_SESSION_NAME",
        },
        {
            "type": "message",
            "timestamp": "2026-02-03T10:00:10Z",
            "message": {"role": "user", "content": "pricing pi prompt"},
        },
        {
            "type": "message",
            "timestamp": "2026-02-03T10:01:10Z",
            "message": {
                "role": "assistant",
                "provider": "openai",
                "model": "gpt-5.5",
                "content": [
                    {
                        "type": "toolCall",
                        "name": "Bash",
                        "arguments": {"command": "echo PRIVATE_TOOL_OUTPUT"},
                    }
                ],
                "usage": {"input": 100, "output": 50, "cacheRead": 2},
            },
        },
        {
            "type": "message",
            "timestamp": "2026-02-03T10:02:10Z",
            "message": {
                "role": "toolResult",
                "toolName": "Bash",
                "isError": True,
                "content": [{"type": "text", "text": "PRIVATE_TOOL_OUTPUT"}],
            },
        },
        {
            "type": "message",
            "timestamp": "2026-02-03T10:02:20Z",
            "message": {
                "role": "assistant",
                "provider": "openai",
                "model": "gpt-5.5",
                "content": [{"type": "text", "text": "usage shape drift"}],
                "usage": "bad-usage-shape",
            },
        },
        {
            "type": "message",
            "timestamp": "2026-02-03T10:02:30Z",
            "message": {
                "role": "bashExecution",
                "command": "echo PRIVATE_TOOL_OUTPUT",
                "output": "PRIVATE_TOOL_OUTPUT",
            },
        },
        {"type": "unknown_pi_shape", "timestamp": "2026-02-03T10:03:10Z"},
    ]
    write_gzip_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "pi"
        / "sessions"
        / "opaque-pi-dir"
        / "shared-sid.jsonl.gz",
        pi_rows,
    )
    write_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "pi"
        / "sessions"
        / "opaque-not-cwd"
        / "pi-no-cwd.jsonl",
        [
            {"type": "session", "id": "pi-no-cwd", "timestamp": "2026-02-03T10:05:00Z"},
            {
                "type": "message",
                "timestamp": "2026-02-03T10:05:01Z",
                "message": {"role": "user", "content": "no cwd session"},
            },
        ],
    )
    write_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "pi"
        / "sessions"
        / "bad-header"
        / "bad-header.jsonl",
        [
            {
                "type": "message",
                "timestamp": "2026-02-03T10:00:00Z",
                "message": {"role": "user", "content": "not a header"},
            }
        ],
    )
    corrupt_pi = (
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "pi"
        / "sessions"
        / "bad-gzip"
        / "bad-gzip.jsonl.gz"
    )
    corrupt_pi.parent.mkdir(parents=True, exist_ok=True)
    corrupt_pi.write_bytes(b"not gzip")
    write_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "codex"
        / "sessions"
        / "2026"
        / "02"
        / "codex-sid.jsonl",
        [
            {
                "type": "session_meta",
                "timestamp": "2026-02-03T11:00:00Z",
                "payload": {
                    "model": "gpt-5-codex",
                    "cwd": "/private/codex",
                    "branch": "PRIVATE_CODEX_BRANCH",
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-02-03T11:00:10Z",
                "payload": {"type": "user_message", "content": "pricing codex prompt"},
            },
            {
                "type": "event_msg",
                "timestamp": "2026-02-03T11:01:10Z",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "model": "gpt-5-codex",
                        "last_token_usage": {
                            "input_tokens": 50,
                            "cached_input_tokens": 5,
                            "output_tokens": 20,
                            "reasoning_output_tokens": 3,
                        },
                    },
                },
            },
            {
                "type": "response_item",
                "timestamp": "2026-02-03T11:02:10Z",
                "payload": {
                    "type": "function_call",
                    "name": "exec_command",
                    "call_id": "shell",
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-02-03T11:03:10Z",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "shell",
                    "is_error": True,
                    "content": "PRIVATE_TOOL_OUTPUT codex",
                },
            },
        ],
        malformed=True,
    )
    corrupt = (
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "codex"
        / "sessions"
        / "2026"
        / "02"
        / "corrupt.jsonl.gz"
    )
    corrupt.parent.mkdir(parents=True, exist_ok=True)
    corrupt.write_bytes(b"not gzip")
    opencode = (
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "opencode"
        / "latest"
        / "opencode.db.gz"
    )
    write_opencode(opencode, [{"id": "open-sid", "created": OPEN_MS}])


def test_legacy_schema_migration_adds_harness_identity(tmp_path):
    analyzer = load_analyzer()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    conn = sqlite3.connect(data_dir / "sessions.db")
    conn.execute(
        """
        CREATE TABLE sessions (
          session_id TEXT NOT NULL,
          host TEXT NOT NULL,
          cwd TEXT,
          project TEXT NOT NULL,
          started_at TEXT,
          ended_at TEXT,
          event_count INTEGER DEFAULT 0,
          text_event_count INTEGER DEFAULT 0,
          updated_at TEXT,
          PRIMARY KEY (host, session_id)
        )
        """
    )
    conn.execute(
        "INSERT INTO sessions(session_id, host, cwd, project, updated_at) VALUES ('same-sid', 'example-host', 'example/project', 'synthetic', '2026-02-03T00:00:00Z')"
    )
    conn.execute(
        """
        CREATE TABLE daily_metrics (
          date TEXT NOT NULL, project TEXT NOT NULL, host TEXT NOT NULL,
          profile_hash TEXT NOT NULL, tool_calls INTEGER DEFAULT 0,
          reads INTEGER DEFAULT 0, edits INTEGER DEFAULT 0,
          writes INTEGER DEFAULT 0, bash_calls INTEGER DEFAULT 0,
          agents INTEGER DEFAULT 0, edits_blind INTEGER DEFAULT 0,
          user_prompts INTEGER DEFAULT 0, frustrated INTEGER DEFAULT 0,
          positive_words INTEGER DEFAULT 0, negative_words INTEGER DEFAULT 0,
          sig_len_p50 INTEGER DEFAULT 0, thinking_blocks INTEGER DEFAULT 0,
          redacted_blocks INTEGER DEFAULT 0, tool_errors INTEGER DEFAULT 0,
          hook_blocks INTEGER DEFAULT 0,
          PRIMARY KEY (date, project, host, profile_hash)
        )
        """
    )
    conn.execute(
        "INSERT INTO daily_metrics(date, project, host, profile_hash, tool_calls) VALUES ('2026-02-03', 'synthetic', 'example-host', 'legacy', 1)"
    )
    conn.execute(
        """
        CREATE TABLE daily_skill_metrics (
          date TEXT NOT NULL, project TEXT NOT NULL, host TEXT NOT NULL,
          profile_hash TEXT NOT NULL, skill TEXT NOT NULL,
          calls INTEGER DEFAULT 0, sessions INTEGER DEFAULT 0,
          PRIMARY KEY (date, project, host, profile_hash, skill)
        )
        """
    )
    conn.execute(
        "INSERT INTO daily_skill_metrics(date, project, host, profile_hash, skill, calls, sessions) VALUES ('2026-02-03', 'synthetic', 'example-host', 'legacy', 'Skill:example', 1, 1)"
    )
    conn.execute(
        """
        CREATE TABLE error_signatures (
          date TEXT NOT NULL, host TEXT NOT NULL, project TEXT NOT NULL,
          tool TEXT NOT NULL, error_kind TEXT NOT NULL, signature TEXT NOT NULL,
          count INTEGER DEFAULT 0,
          PRIMARY KEY (date, host, project, tool, error_kind, signature)
        )
        """
    )
    conn.execute(
        "INSERT INTO error_signatures(date, host, project, tool, error_kind, signature, count) VALUES ('2026-02-03', 'example-host', 'synthetic', 'Bash', 'tool', 'error:sha256:abc', 1)"
    )
    conn.commit()
    conn.close()

    migrated = analyzer.open_db(data_dir)
    try:
        assert (
            migrated.execute(
                "SELECT harness FROM sessions WHERE session_id='same-sid'"
            ).fetchone()[0]
            == "claude-code"
        )
        migrated.execute(
            """
            INSERT INTO sessions(session_id, host, harness, project, updated_at)
            VALUES ('same-sid', 'example-host', 'pi', 'synthetic', '2026-02-03T00:00:00Z')
            """
        )
        assert (
            migrated.execute(
                "SELECT COUNT(*) FROM sessions WHERE session_id='same-sid'"
            ).fetchone()[0]
            == 2
        )
        assert migrated.execute(
            "SELECT DISTINCT harness FROM daily_metrics"
        ).fetchall() == [("claude-code",)]
        migrated.execute(
            """
            INSERT INTO daily_metrics(date, project, host, harness, profile_hash, tool_calls)
            VALUES ('2026-02-03', 'synthetic', 'example-host', 'pi', 'legacy', 2)
            """
        )
        assert migrated.execute("SELECT COUNT(*) FROM daily_metrics").fetchone()[0] == 2
        assert migrated.execute(
            "SELECT DISTINCT harness FROM daily_skill_metrics"
        ).fetchall() == [("claude-code",)]
        assert migrated.execute(
            "SELECT DISTINCT harness FROM error_signatures"
        ).fetchall() == [("claude-code",)]
    finally:
        migrated.close()


def test_mixed_harness_sync_public_safe_coverage_and_report(tmp_path):
    archive = tmp_path / "archive"
    data_dir = tmp_path / "data"
    make_mixed_archive(archive)
    config = config_for(tmp_path, archive, data_dir)

    result = run_analyzer(config, "sync", "--quiet")

    assert "malformed_json" in result.stderr
    assert "malformed_usage" in result.stderr
    assert "invalid_session_header" in result.stderr
    assert "read_failed" in result.stderr
    conn = sqlite3.connect(data_dir / "sessions.db")
    try:
        sessions = conn.execute(
            "SELECT host, harness, session_id, cwd, project, event_count, user_prompt_count, assistant_event_count, tool_call_count, tool_error_count, input_tokens, output_tokens, models, providers FROM sessions ORDER BY harness, session_id"
        ).fetchall()
        keys = {(row[0], row[1], row[2]) for row in sessions}
        assert ("example-host", "claude-code", "shared-sid") in keys
        assert ("example-host", "pi", "shared-sid") in keys
        assert ("example-host", "codex", "codex-sid") in keys
        assert ("example-host", "opencode", "open-sid") in keys
        pi = next(row for row in sessions if row[1] == "pi" and row[2] == "shared-sid")
        assert pi[3].startswith("cwd:sha256:")
        assert pi[5] == 8
        assert pi[10] == 100
        assert json.loads(pi[12]) == ["gpt-5.5"]
        assert json.loads(pi[13]) == ["openai"]
        pi_no_cwd = next(
            row for row in sessions if row[1] == "pi" and row[2] == "pi-no-cwd"
        )
        assert pi_no_cwd[3] is None
        codex = next(row for row in sessions if row[1] == "codex")
        assert codex[10] == 45
        # output_tokens already include reasoning_output_tokens.
        assert codex[11] == 20
        assert json.loads(codex[12]) == ["gpt-5-codex"]
        assert json.loads(codex[13]) == ["openai"]

        daily = {
            row[0]: row[1:]
            for row in conn.execute(
                "SELECT harness, SUM(tool_calls), SUM(bash_calls), SUM(tool_errors) FROM daily_metrics GROUP BY harness"
            )
        }
        assert daily["pi"] == (2, 2, 1)
        assert daily["codex"] == (1, 1, 1)

        source_paths = [
            row[0] for row in conn.execute("SELECT file_path FROM source_files")
        ]
        assert source_paths
        assert all(path.startswith("archive-path:sha256:") for path in source_paths)
        assert all(str(tmp_path) not in path for path in source_paths)

        coverage = dict(
            conn.execute(
                "SELECT harness, status FROM harness_coverage ORDER BY harness"
            )
        )
        assert coverage["claude-code"] == "ok"
        assert coverage["pi"] == "ok"
        assert coverage["codex"] == "ok"
        assert coverage["copilot"] == "absent"
        assert coverage["opencode"] == "ok"

        pi_counters = {
            row[0]
            for row in conn.execute(
                "SELECT counter FROM supported_counters WHERE harness='pi'"
            )
        }
        assert "input_tokens" in pi_counters
        assert "hook_blocks" in pi_counters
        assert "edits_blind" not in pi_counters
        codex_counters = {
            row[0]
            for row in conn.execute(
                "SELECT counter FROM supported_counters WHERE harness='codex'"
            )
        }
        assert "input_tokens" in codex_counters
        assert "hook_blocks" in codex_counters
        assert "reads" not in codex_counters
        dump = "\n".join(conn.iterdump())
        forbidden = [
            "PRIVATE_PROMPT_SECRET",
            "PRIVATE_TOOL_OUTPUT",
            "PRIVATE_SESSION_NAME",
            "PRIVATE-BRANCH-NAME",
            "PRIVATE_CODEX_BRANCH",
            "/private/pi/project",
            "/private/codex",
            str(tmp_path),
        ]
        for needle in forbidden:
            assert needle not in dump
    finally:
        conn.close()

    report = run_analyzer(config, "report", "--days", "1", "--end-date", "2026-02-03")
    assert "Harness coverage:" in report.stdout
    assert "pi:2" in report.stdout
    assert "codex:1" in report.stdout
    assert "opencode:1" in report.stdout
    assert "PRIVATE_" not in report.stdout


def test_disabled_harness_sync_deletes_stale_rows(tmp_path):
    archive = tmp_path / "archive"
    data_dir = tmp_path / "data"
    make_mixed_archive(archive)
    config = config_for(tmp_path, archive, data_dir)
    run_analyzer(config, "sync", "--quiet")

    disabled_config = config_for(
        tmp_path,
        archive,
        data_dir,
        harnesses={"pi": {"enabled": False}, "opencode": {"enabled": False}},
    )
    run_analyzer(disabled_config, "sync", "--quiet")

    conn = sqlite3.connect(data_dir / "sessions.db")
    try:
        assert (
            conn.execute("SELECT COUNT(*) FROM sessions WHERE harness='pi'").fetchone()[
                0
            ]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM daily_metrics WHERE harness='pi'"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM harness_coverage WHERE harness='pi'"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM harness_coverage WHERE harness='opencode'"
            ).fetchone()[0]
            == 0
        )
    finally:
        conn.close()


def test_invalid_harness_config_and_path_containment_are_hard_failures(tmp_path):
    archive = tmp_path / "archive"
    data_dir = tmp_path / "data"
    make_mixed_archive(archive)
    bad_config = config_for(
        tmp_path,
        archive,
        data_dir,
        harnesses={"unknown": {"enabled": True}},
    )

    bad = run_analyzer(bad_config, "doctor", check=False)

    assert bad.returncode == 2
    assert "unsupported harness" in bad.stderr

    outside = tmp_path / "outside.jsonl"
    write_jsonl(outside, [{"type": "user"}])
    unsafe = (
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "pi"
        / "sessions"
        / "symlink-dir"
        / "unsafe.jsonl"
    )
    unsafe.parent.mkdir(parents=True, exist_ok=True)
    unsafe.symlink_to(outside)
    bad_host = archive / "hosts" / "bad-host"
    bad_host.symlink_to(tmp_path / "outside-host", target_is_directory=True)
    config = config_for(tmp_path, archive, data_dir)

    doctor_failed = run_analyzer(config, "doctor", check=False)
    assert doctor_failed.returncode == 1
    assert "unsafe symlinked" in doctor_failed.stderr
    assert "bad-host" not in doctor_failed.stderr
    assert str(outside) not in doctor_failed.stderr

    failed = run_analyzer(config, "sync", "--quiet", check=False)

    assert failed.returncode == 1
    assert "unsafe symlinked" in failed.stderr
    assert str(outside) not in failed.stderr


def test_doctor_rejects_broken_sync_metadata_symlink(tmp_path):
    archive = tmp_path / "archive"
    data_dir = tmp_path / "data"
    meta = archive / "hosts" / "example-host" / ".meta" / "last-sync.json"
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.symlink_to(tmp_path / "missing-last-sync.json")
    config = config_for(tmp_path, archive, data_dir)

    doctor_failed = run_analyzer(config, "doctor", check=False)

    assert doctor_failed.returncode == 1
    assert "unsafe symlinked sync metadata" in doctor_failed.stderr
    assert "last-sync.json" not in doctor_failed.stderr


def test_claude_subagent_files_inherit_parent_session_identity(tmp_path):
    archive = tmp_path / "archive"
    data_dir = tmp_path / "data"
    write_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "projects"
        / "example-project"
        / "parent-sid"
        / "subagents"
        / "agent-child.jsonl",
        [
            {
                "type": "assistant",
                "sessionId": "child-sid",
                "timestamp": "2026-02-03T09:01:00Z",
                "message": {"content": [{"type": "text", "text": "subagent text"}]},
            }
        ],
    )
    config = config_for(tmp_path, archive, data_dir)

    run_analyzer(config, "sync", "--quiet")

    conn = sqlite3.connect(data_dir / "sessions.db")
    try:
        sessions = conn.execute(
            "SELECT session_id, harness, assistant_event_count FROM sessions"
        ).fetchall()
    finally:
        conn.close()
    assert sessions == [("parent-sid", "claude-code", 1)]


def test_claude_agent_prompts_are_not_user_prompts(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    project = archive / "hosts/example/projects/-example"

    def rows(prompt):
        return [
            {
                "type": "user",
                "sessionId": "other",
                "timestamp": "2026-02-03T12:00:00Z",
                "message": {"content": prompt},
            },
            {**claude_reply(), "sessionId": "other"},
        ]

    write_jsonl(
        project / "parent.jsonl",
        [{**row, "sessionId": "parent"} for row in rows("example")],
    )
    agents = project / "parent/subagents"
    write_jsonl(agents / "agent-a.jsonl", rows("this is wrong"))
    write_jsonl(agents / "workflows/run/agent-b.jsonl", rows("this is wrong"))
    write_jsonl(agents / "workflows/run/journal.jsonl", [{"type": "started"}])
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute(
            "SELECT session_id, user_prompt_count, input_tokens FROM sessions"
        ).fetchall() == [("parent", 1, 3)]
        assert conn.execute(
            "SELECT SUM(user_prompts), SUM(frustrated) FROM daily_metrics"
        ).fetchall() == [(1, 0)]
        assert conn.execute(
            "SELECT session_count, file_count FROM harness_coverage "
            "WHERE harness='claude-code'"
        ).fetchall() == [(1, 3)]


def test_claude_inserted_text_is_not_a_user_prompt(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"

    def prompt(content, **extra):
        return {
            "type": "user",
            "sessionId": "s",
            "timestamp": "2026-02-03T12:00:00Z",
            "message": {"content": content},
            **extra,
        }

    reminder = "<system-reminder>this is wrong</system-reminder>"
    write_jsonl(
        archive / "hosts/example/projects/-example/s.jsonl",
        [
            prompt("typed"),
            prompt([{"type": "text", "text": t} for t in (reminder, "also typed")]),
            prompt("this is wrong", isMeta=True),
            prompt("this is wrong", isCompactSummary=True),
            prompt(reminder),
            prompt([{"type": "text", "text": reminder}]),
            prompt("<task-notification>this is wrong</task-notification>"),
            prompt("<command-name>/example</command-name>"),
            prompt("<bash-stdout>this is wrong</bash-stdout>"),
            prompt([{"type": "text", "text": "[Request interrupted by user]"}]),
        ],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute("SELECT user_prompt_count FROM sessions").fetchall() == [
            (2,)
        ]


def test_pi_overflow_message_timestamp_does_not_crash_sync(tmp_path):
    archive = tmp_path / "archive"
    data_dir = tmp_path / "data"
    write_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "pi"
        / "sessions"
        / "pi-dir"
        / "pi-overflow.jsonl",
        [
            {
                "type": "session",
                "id": "pi-overflow",
                "timestamp": "2026-02-03T10:00:00Z",
                "cwd": "/synthetic/pi",
            },
            {
                "type": "message",
                "message": {
                    "timestamp": 999999999999999999999999,
                    "role": "user",
                    "content": "overflow timestamp still parses",
                },
            },
        ],
    )
    config = config_for(
        tmp_path, archive, data_dir, harnesses={"opencode": {"enabled": False}}
    )

    run_analyzer(config, "sync", "--quiet")

    conn = sqlite3.connect(data_dir / "sessions.db")
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE session_id='pi-overflow'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1


def test_claude_only_report_stays_compact(tmp_path):
    archive = tmp_path / "archive"
    data_dir = tmp_path / "data"
    write_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "projects"
        / "example-project"
        / "claude-only.jsonl",
        [
            {
                "type": "user",
                "sessionId": "claude-only",
                "timestamp": "2026-02-03T09:00:00Z",
                "message": {"content": "pricing"},
            },
            {
                "type": "assistant",
                "sessionId": "claude-only",
                "timestamp": "2026-02-03T09:01:00Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tool-1",
                            "name": "Bash",
                            "input": {},
                        }
                    ]
                },
            },
        ],
    )
    config = config_for(tmp_path, archive, data_dir)

    run_analyzer(config, "sync", "--quiet")
    report = run_analyzer(config, "report", "--days", "1", "--end-date", "2026-02-03")

    assert "Harness coverage:" not in report.stdout


def test_classify_project_never_persists_raw_fallback_when_default_empty():
    analyzer = load_analyzer()
    assert analyzer.classify_project(None, "PRIVATE-TICKET-123", [], "") == "other"


def test_report_migrates_legacy_index_before_reading_harness_column(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    conn = sqlite3.connect(data_dir / "sessions.db")
    conn.execute(
        """
        CREATE TABLE sessions (
          session_id TEXT NOT NULL,
          host TEXT NOT NULL,
          cwd TEXT,
          project TEXT NOT NULL,
          started_at TEXT,
          ended_at TEXT,
          event_count INTEGER DEFAULT 0,
          text_event_count INTEGER DEFAULT 0,
          updated_at TEXT,
          PRIMARY KEY (host, session_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE daily_metrics (
          date TEXT NOT NULL, project TEXT NOT NULL, host TEXT NOT NULL,
          profile_hash TEXT NOT NULL, tool_calls INTEGER DEFAULT 0,
          reads INTEGER DEFAULT 0, edits INTEGER DEFAULT 0,
          writes INTEGER DEFAULT 0, bash_calls INTEGER DEFAULT 0,
          agents INTEGER DEFAULT 0, edits_blind INTEGER DEFAULT 0,
          user_prompts INTEGER DEFAULT 0, frustrated INTEGER DEFAULT 0,
          positive_words INTEGER DEFAULT 0, negative_words INTEGER DEFAULT 0,
          sig_len_p50 INTEGER DEFAULT 0, thinking_blocks INTEGER DEFAULT 0,
          redacted_blocks INTEGER DEFAULT 0, tool_errors INTEGER DEFAULT 0,
          hook_blocks INTEGER DEFAULT 0,
          PRIMARY KEY (date, project, host, profile_hash)
        )
        """
    )
    conn.execute(
        "INSERT INTO daily_metrics(date, project, host, profile_hash, tool_calls) VALUES ('2026-02-03', 'synthetic', 'example-host', 'legacy', 1)"
    )
    conn.commit()
    conn.close()

    config = config_for(tmp_path, tmp_path / "archive", data_dir)
    result = run_analyzer(config, "report", "--days", "1", "--end-date", "2026-02-03")

    assert result.returncode == 0
    assert "no such column" not in result.stderr


def test_legacy_migration_redacts_raw_public_index_values(tmp_path):
    analyzer = load_analyzer()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    conn = sqlite3.connect(data_dir / "sessions.db")
    conn.execute(
        """
        CREATE TABLE sessions (
          session_id TEXT NOT NULL,
          host TEXT NOT NULL,
          cwd TEXT,
          project TEXT NOT NULL,
          updated_at TEXT,
          PRIMARY KEY (host, session_id)
        )
        """
    )
    conn.execute(
        "INSERT INTO sessions(session_id, host, cwd, project, updated_at) VALUES ('sid', 'example-host', '/private/customer/project', 'PRIVATE_PROJECT', '2026-02-03T00:00:00Z')"
    )
    conn.execute(
        "CREATE TABLE source_files (file_path TEXT PRIMARY KEY, mtime INTEGER NOT NULL, size INTEGER NOT NULL)"
    )
    conn.execute(
        "INSERT INTO source_files(file_path, mtime, size) VALUES ('/private/archive/session.jsonl', 1, 2)"
    )
    conn.execute(
        """
        CREATE TABLE daily_skill_metrics (
          date TEXT NOT NULL, project TEXT NOT NULL, host TEXT NOT NULL,
          profile_hash TEXT NOT NULL, skill TEXT NOT NULL,
          calls INTEGER DEFAULT 0, sessions INTEGER DEFAULT 0,
          PRIMARY KEY (date, project, host, profile_hash, skill)
        )
        """
    )
    conn.execute(
        "INSERT INTO daily_skill_metrics(date, project, host, profile_hash, skill, calls, sessions) VALUES ('2026-02-03', 'PRIVATE_PROJECT', 'example-host', 'legacy', 'Skill:PRIVATE_AGENT', 1, 1)"
    )
    conn.execute(
        """
        CREATE TABLE error_signatures (
          date TEXT NOT NULL, host TEXT NOT NULL, project TEXT NOT NULL,
          tool TEXT NOT NULL, error_kind TEXT NOT NULL, signature TEXT NOT NULL,
          count INTEGER DEFAULT 0,
          PRIMARY KEY (date, host, project, tool, error_kind, signature)
        )
        """
    )
    conn.execute(
        "INSERT INTO error_signatures(date, host, project, tool, error_kind, signature, count) VALUES ('2026-02-03', 'example-host', 'PRIVATE_PROJECT', 'PRIVATE_TOOL', 'tool', '/private/error', 1)"
    )
    conn.commit()
    conn.close()

    migrated = analyzer.open_db(data_dir)
    try:
        dump = "\n".join(migrated.iterdump())
    finally:
        migrated.close()

    for needle in [
        "/private/customer/project",
        "PRIVATE_PROJECT",
        "/private/archive/session.jsonl",
        "PRIVATE_AGENT",
        "PRIVATE_TOOL",
        "/private/error",
    ]:
        assert needle not in dump


def test_non_object_project_rules_are_clean_config_error(tmp_path):
    archive = tmp_path / "archive"
    data_dir = tmp_path / "data"
    projects = tmp_path / "projects.json"
    projects.write_text("[]", encoding="utf-8")
    config = tmp_path / "session-analyzer.json"
    config.write_text(
        json.dumps(
            {
                "archive_root": str(archive),
                "data_dir": str(data_dir),
                "projects": str(projects),
            }
        ),
        encoding="utf-8",
    )
    (archive / "hosts").mkdir(parents=True)

    result = run_analyzer(config, "sync", check=False)

    assert result.returncode == 2
    assert "project rules root must be an object" in result.stderr
    assert "Traceback" not in result.stderr


def test_codex_fork_replay_and_repeated_usage_are_not_counted(tmp_path):
    archive = tmp_path / "archive"
    data_dir = tmp_path / "data"
    fork = "2026-02-03T11:00:00.500Z"

    def usage(input_tokens):
        return {
            "type": "token_count",
            "info": {
                "last_token_usage": {"input_tokens": input_tokens, "output_tokens": 1}
            },
        }

    def rec(ts, rtype, payload):
        return {"timestamp": ts, "type": rtype, "payload": payload}

    write_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "codex"
        / "sessions"
        / "2026"
        / "02"
        / "03"
        / "fork-sid.jsonl",
        [
            rec(fork, "session_meta", {"id": "fork", "forked_from_id": "parent"}),
            # The parent's history, replayed at fork time.
            rec(fork, "session_meta", {"id": "parent"}),
            rec(fork, "event_msg", {"type": "user_message", "message": "old"}),
            rec(fork, "event_msg", usage(1000)),
            rec(
                "2026-02-03T11:00:01Z",
                "event_msg",
                {"type": "task_started", "started_at": 1770116400},
            ),
            rec("2026-02-03T11:00:02Z", "event_msg", usage(10)),
            # A re-emission of the same record.
            rec("2026-02-03T11:00:03Z", "event_msg", usage(10)),
        ],
    )
    config = config_for(tmp_path, archive, data_dir)

    run_analyzer(config, "sync", "--quiet")

    conn = sqlite3.connect(data_dir / "sessions.db")
    try:
        row = conn.execute(
            "SELECT input_tokens, user_prompt_count FROM sessions WHERE harness='codex'"
        ).fetchone()
    finally:
        conn.close()
    assert row == (10, 0)


def codex_analyzer_tokens(tmp_path: Path, rows: list[dict[str, Any]]) -> int:
    archive = tmp_path / "archive"
    data_dir = tmp_path / "data"
    write_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "codex"
        / "sessions"
        / "2026"
        / "02"
        / "03"
        / "rollout.jsonl",
        rows,
    )
    run_analyzer(config_for(tmp_path, archive, data_dir), "sync", "--quiet")
    conn = sqlite3.connect(data_dir / "sessions.db")
    try:
        return conn.execute(
            "SELECT input_tokens FROM sessions WHERE harness='codex'"
        ).fetchone()[0]
    finally:
        conn.close()


def test_codex_fork_skips_a_repeat_of_the_last_replayed_usage(tmp_path):
    fork = "2026-02-03T11:00:00.500Z"

    def usage(last, total):
        return {
            "type": "token_count",
            "info": {
                "last_token_usage": {"input_tokens": last, "output_tokens": 1},
                "total_token_usage": {"input_tokens": total, "output_tokens": 1},
            },
        }

    started = {"type": "task_started", "started_at": 1770116400}
    rows = [
        (fork, "session_meta", {"id": "fork", "forked_from_id": "parent"}),
        (fork, "event_msg", usage(1000, 5000)),
        ("2026-02-03T11:00:01Z", "event_msg", started),
        ("2026-02-03T11:00:02Z", "event_msg", usage(1000, 5000)),
        ("2026-02-03T11:00:03Z", "event_msg", usage(7, 5007)),
    ]
    rows = [{"timestamp": t, "type": k, "payload": p} for t, k, p in rows]

    assert codex_analyzer_tokens(tmp_path, rows) == 7


def test_codex_repeat_behind_an_info_less_record_is_still_skipped(tmp_path):
    usage = {
        "type": "token_count",
        "info": {"last_token_usage": {"input_tokens": 10, "output_tokens": 1}},
    }
    ts = "2026-02-03T11:00:00Z"
    rows = [
        {"timestamp": ts, "type": "session_meta", "payload": {"id": "t"}},
        {"timestamp": ts, "type": "event_msg", "payload": usage},
        {
            "timestamp": ts,
            "type": "event_msg",
            "payload": {"type": "token_count", "info": None},
        },
        {"timestamp": ts, "type": "event_msg", "payload": usage},
    ]

    # Same as aiusage's reader and topic-time: the info-less record is ignored.
    assert codex_analyzer_tokens(tmp_path, rows) == 10


def test_codex_fork_uses_outer_timestamp_when_payload_timestamp_is_invalid(tmp_path):
    ts = "2026-02-03T11:00:00Z"
    rows = [
        {
            "timestamp": ts,
            "type": "session_meta",
            "payload": {"id": "t", "timestamp": "not-a-time", "forked_from_id": "p"},
        },
        {
            "timestamp": ts,
            "type": "event_msg",
            "payload": {"type": "task_started", "started_at": 1770116400},
        },
        {
            "timestamp": ts,
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {"last_token_usage": {"input_tokens": 10, "output_tokens": 1}},
            },
        },
    ]

    assert codex_analyzer_tokens(tmp_path, rows) == 10


def test_codex_fork_without_boundary_counts_no_tokens(tmp_path):
    ts = "2026-02-03T11:00:00Z"
    rows = [
        {
            "timestamp": "invalid",
            "type": "session_meta",
            "payload": {"id": "t", "timestamp": "not-a-time", "forked_from_id": "p"},
        },
        {
            "timestamp": ts,
            "type": "event_msg",
            "payload": {"type": "task_started", "started_at": 1770116400},
        },
        {
            "timestamp": ts,
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {"last_token_usage": {"input_tokens": 10, "output_tokens": 1}},
            },
        },
    ]

    assert codex_analyzer_tokens(tmp_path, rows) == 0


def test_codex_fork_rejects_replayed_markers_before_its_exact_timestamp(tmp_path):
    def marker(ts, epoch):
        return {
            "type": "event_msg",
            "timestamp": ts,
            "payload": {"type": "task_started", "started_at": epoch},
        }

    def usage(count):
        return {
            "type": "event_msg",
            "timestamp": "2026-02-03T11:00:00.800Z",
            "payload": {
                "type": "token_count",
                "info": {"last_token_usage": {"input_tokens": count}},
            },
        }

    rows = [
        {
            "type": "session_meta",
            "timestamp": "2026-02-03T11:00:00.500Z",
            "payload": {"id": "child", "forked_from_id": "parent"},
        },
        marker("2026-02-03T11:00:00.600Z", 1770116399),
        usage(100),
        marker("2026-02-03T11:00:00.250Z", 1770116400),
        usage(200),
        marker("2026-02-03T11:00:00.700Z", 1770116400),
        usage(10),
    ]
    assert codex_analyzer_tokens(tmp_path, rows) == 10


def test_codex_equal_last_usage_with_moved_total_counts_twice(tmp_path):
    ts = "2026-02-03T11:00:00Z"

    def usage(total):
        return {
            "timestamp": ts,
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "last_token_usage": {"input_tokens": 100, "output_tokens": 1},
                    "total_token_usage": {"input_tokens": total},
                },
            },
        }

    rows = [
        {"timestamp": ts, "type": "session_meta", "payload": {"id": "t"}},
        usage(100),
        usage(200),
    ]

    # Two requests of the same size, not a re-emission.
    assert codex_analyzer_tokens(tmp_path, rows) == 200


def test_session_analyzer_config_contract_worked_example_and_init_doctor(
    tmp_path, capsys
):
    import os
    import re

    analyzer = load_analyzer()

    empty_cfg = tmp_path / "empty.json"
    empty_cfg.write_text("{}\n", encoding="utf-8")
    analyzer._paths(empty_cfg)
    assert capsys.readouterr().err == ""

    unknown_cfg = tmp_path / "unknown.json"
    unknown_cfg.write_text(
        json.dumps({"bogus": 1, "logging": {"extra": True}}), encoding="utf-8"
    )
    analyzer._paths(unknown_cfg)
    err = capsys.readouterr().err
    assert "unknown config key 'bogus'" in err
    assert "unknown config key 'logging.extra'" in err

    ref = (
        ROOT
        / "session-analyzer"
        / "skills"
        / "session-analyzer"
        / "references"
        / "configuration.md"
    ).read_text(encoding="utf-8")
    blocks = re.findall(r"^```json[ \t]*\n(.*?)^```[ \t]*$", ref, re.M | re.S)
    assert blocks
    worked = tmp_path / "worked.json"
    worked.write_text(blocks[0], encoding="utf-8")
    analyzer._paths(worked)
    assert capsys.readouterr().err == ""

    env = dict(
        os.environ,
        AI_DEV_TOOLS_CONFIG_HOME=str(tmp_path / "cfg"),
        AI_DEV_TOOLS_DATA_HOME=str(tmp_path / "data"),
    )
    bin_path = ROOT / "session-analyzer" / "bin" / "session-analyzer"
    subprocess.run(
        [str(bin_path), "init"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    cfg_path = tmp_path / "cfg" / "session-analyzer" / "config.json"
    data_dir = tmp_path / "data" / "session-analyzer"
    assert cfg_path.is_file()
    assert (data_dir.stat().st_mode & 0o777) == 0o700

    profile = cfg_path.parent / "profiles" / "default.json"
    assert profile.is_file()
    profile.unlink()
    config_bytes = cfg_path.read_bytes()
    subprocess.run(
        [str(bin_path), "init"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert profile.is_file()
    assert cfg_path.read_bytes() == config_bytes

    (tmp_path / "data" / "session-archive").mkdir(parents=True)
    doctor = subprocess.run(
        [str(bin_path), "doctor"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert f"ok config: {cfg_path}" in doctor.stdout
    assert "ok keys changed from defaults: none (all defaults)" in doctor.stdout


def test_codex_invalid_timestamp_cannot_suppress_valid_repeat(tmp_path):
    usage = {
        "type": "token_count",
        "info": {"last_token_usage": {"input_tokens": 10, "output_tokens": 1}},
    }
    ts = "2026-02-03T11:00:00Z"
    assert (
        codex_analyzer_tokens(
            tmp_path,
            [
                {"timestamp": ts, "type": "session_meta", "payload": {"id": "t"}},
                {"timestamp": "invalid", "type": "event_msg", "payload": usage},
                {"timestamp": ts, "type": "event_msg", "payload": usage},
            ],
        )
        == 10
    )


def test_pi_fork_reads_gzip_parent_ids_from_same_host_mirror(tmp_path):
    archive = tmp_path / "archive"
    root = archive / "hosts" / "example" / "harnesses" / "pi" / "sessions"
    parent = root / "example-parent-dir" / "parent.jsonl.gz"
    fork = root / "example-child-dir" / "child.jsonl"
    ts = "2026-02-03T11:00:00Z"

    def record(entry_id, timestamp, tokens):
        return {
            "type": "message",
            "id": entry_id,
            "timestamp": timestamp,
            "message": {"role": "assistant", "usage": {"input": tokens}},
        }

    copied = record("copied", ts, 20)
    write_gzip_jsonl(
        parent, [{"type": "session", "id": "parent", "timestamp": ts}, copied]
    )
    write_jsonl(
        fork,
        [
            {
                "type": "session",
                "id": "child",
                "timestamp": "invalid",
                "parentSession": "/example/original/example-parent-dir/parent.jsonl",
            },
            copied,
            record("same-time", ts, 2),
            record("before-cutoff", "2026-02-03T10:59:59Z", 3),
        ],
    )
    data_dir = tmp_path / "data"
    run_analyzer(config_for(tmp_path, archive, data_dir), "sync")
    with sqlite3.connect(data_dir / "sessions.db") as conn:
        assert conn.execute(
            "SELECT session_id, input_tokens FROM sessions WHERE harness='pi' ORDER BY session_id"
        ).fetchall() == [("child", 5), ("parent", 20)]


def test_sync_preserves_healthy_records_after_bad_utf8_and_bad_gzip(tmp_path):
    archive = tmp_path / "archive"
    project = archive / "hosts" / "example" / "projects" / "-example"
    project.mkdir(parents=True)
    (project / "broken.jsonl.gz").write_bytes(b"not gzip")
    os.mkfifo(project / "fifo.jsonl")
    ts = "2026-02-03T11:00:00Z"
    line = (
        json.dumps(
            {
                "type": "assistant",
                "timestamp": ts,
                "message": {"usage": {"input_tokens": 5}},
            }
        ).encode()
        + b"\n"
    )
    damaged = b'{"type":"assistant","message":{"content":"\xff"}}\n'
    gzip_path = project / "mixed.jsonl.gz"
    gzip_path.write_bytes(gzip.compress(line + damaged + line))
    data_dir = tmp_path / "data"
    result = run_analyzer(config_for(tmp_path, archive, data_dir), "sync")

    assert "read_failed" in result.stderr
    assert "invalid UTF-8 line" in result.stderr
    with sqlite3.connect(data_dir / "sessions.db") as conn:
        assert conn.execute(
            "SELECT session_id, input_tokens FROM sessions"
        ).fetchall() == [("mixed", 10)]

    gzip_path.write_bytes(gzip.compress(line * 3))
    run_analyzer(config_for(tmp_path, archive, data_dir), "sync")
    with sqlite3.connect(data_dir / "sessions.db") as conn:
        assert conn.execute("SELECT input_tokens FROM sessions").fetchone() == (15,)


def test_unencodable_archive_ids_do_not_drop_healthy_totals(tmp_path, raw_name):
    if raw_name(b"") is None:
        pytest.skip("this filesystem only allows UTF-8 names")
    archive = tmp_path / "archive"
    project = archive / "hosts" / os.fsdecode(b"example-\xff") / "projects" / "-example"
    data_dir = tmp_path / "data"
    for suffix in (b"\xfe", b"\xfd"):
        write_jsonl(
            project / os.fsdecode(b"session-" + suffix + b".jsonl"),
            [
                {
                    "type": "assistant",
                    "timestamp": "2026-02-03T11:00:00Z",
                    "message": {"usage": {"input_tokens": 5}},
                }
            ],
        )

    run_analyzer(config_for(tmp_path, archive, data_dir), "sync")
    with sqlite3.connect(data_dir / "sessions.db") as conn:
        assert conn.execute(
            "SELECT COUNT(*), SUM(input_tokens) FROM sessions"
        ).fetchone() == (2, 10)
        assert conn.execute("SELECT COUNT(*) FROM source_files").fetchone() == (2,)


def test_invalid_pi_timestamps_and_token_counts_do_not_abort_sync(tmp_path):
    archive = tmp_path / "archive"
    path = (
        archive
        / "hosts"
        / "example"
        / "harnesses"
        / "pi"
        / "sessions"
        / "pi-dir"
        / "pi.jsonl"
    )
    ts = "2026-02-03T11:00:00Z"
    write_jsonl(
        path,
        [
            {"type": "session", "id": "pi", "timestamp": ts},
            {
                "type": "message",
                "timestamp": "0001-01-01T00:00:00+01:00",
                "message": {
                    "timestamp": True,
                    "role": "assistant",
                    "usage": {"input": 50},
                },
            },
            {
                "type": "message",
                "timestamp": ts,
                "message": {
                    "role": "assistant",
                    "usage": {"input": float("inf"), "output": -10, "cacheRead": 2**65},
                },
            },
            {
                "type": "message",
                "timestamp": ts,
                "message": {"role": "assistant", "usage": {"input": 5}},
            },
        ],
    )
    data_dir = tmp_path / "data"
    result = run_analyzer(config_for(tmp_path, archive, data_dir), "sync")

    assert "invalid_timestamp" in result.stderr
    assert "malformed_usage" in result.stderr
    with sqlite3.connect(data_dir / "sessions.db") as conn:
        assert conn.execute(
            "SELECT date, input_tokens, output_tokens, cache_read_tokens FROM daily_metrics WHERE harness='pi'"
        ).fetchall() == [("2026-02-03", 5, 0, 0)]


def test_analyzer_report_rejects_bad_date_windows(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    config = config_for(tmp_path, archive, tmp_path / "data")
    run_analyzer(config, "sync")
    for args, expected in (
        (("--end-date", "20260203"), "--end-date must be YYYY-MM-DD"),
        (
            ("--days", "2", "--end-date", "0001-01-01"),
            "--days exceeds the supported date range",
        ),
    ):
        result = run_analyzer(config, "report", *args, check=False)
        assert result.returncode == 2
        assert expected in result.stderr


def test_json_decoder_recursion_only_skips_affected_line(tmp_path, monkeypatch):
    analyzer = load_analyzer()
    path = tmp_path / "nested.jsonl"
    write_jsonl(path, [{"nested": [[]]}, {"type": "assistant"}])
    loads = json.loads

    def decode(text):
        if text.startswith('{"nested"'):
            raise RecursionError("decoder nesting limit")
        return loads(text)

    monkeypatch.setattr(json, "loads", decode)
    result = analyzer.ScanResult()
    assert list(
        analyzer._iter_json_records(result, "example", "claude-code", path)
    ) == [(2, {"type": "assistant"})]
    assert [warning.code for warning in result.warnings] == ["malformed_json"]


def test_analyzer_migrates_metrics_without_profile_hash_atomically(
    tmp_path, monkeypatch
):
    analyzer = load_analyzer()
    db = tmp_path / "sessions.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE daily_metrics (date TEXT, project TEXT, host TEXT, tool_calls INTEGER);
            INSERT INTO daily_metrics VALUES ('2026-02-03', 'example', 'example-host', 7);
            CREATE TABLE daily_skill_metrics (date TEXT, project TEXT, host TEXT, skill TEXT);
            INSERT INTO daily_skill_metrics VALUES ('2026-02-03', 'example', 'example-host', 'Skill:legacy');
        """)

    original = analyzer._copy_table_rows

    def interrupt(*args, **kwargs):
        if args[2] == "daily_skill_metrics":
            raise RuntimeError("interrupted during migration")
        return original(*args, **kwargs)

    monkeypatch.setattr(analyzer, "_copy_table_rows", interrupt)
    try:
        analyzer.open_db(tmp_path)
    except RuntimeError as exc:
        assert str(exc) == "interrupted during migration"
    else:
        raise AssertionError("migration interruption was not reached")
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT tool_calls FROM daily_metrics").fetchone() == (7,)
        assert "profile_hash" not in analyzer._table_cols(conn, "daily_metrics")
        assert not analyzer._table_exists(conn, "daily_metrics_old_migration")

    monkeypatch.setattr(analyzer, "_copy_table_rows", original)
    with analyzer.open_db(tmp_path) as conn:
        assert conn.execute("SELECT tool_calls FROM daily_metrics").fetchone() == (7,)
        assert "profile_hash" in analyzer._table_cols(conn, "daily_metrics")
        assert "profile_hash" in analyzer._table_cols(conn, "daily_skill_metrics")


def test_report_keeps_blank_errors_and_counts_unique_skill_sessions(tmp_path):
    archive = tmp_path / "archive"
    path = archive / "hosts" / "example" / "projects" / "-example" / "thread.jsonl"
    rows = []
    for day in ("2026-02-02", "2026-02-03"):
        rows.append(
            {
                "type": "assistant",
                "timestamp": day + "T12:00:00Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Skill",
                            "input": {"skill": "example"},
                            "id": "skill",
                        },
                        {
                            "type": "tool_use",
                            "name": "Agent",
                            "input": {"subagent_type": "example"},
                            "id": "agent",
                        },
                    ]
                },
            }
        )
    rows.append(
        {
            "type": "user",
            "timestamp": "2026-02-03T12:01:00Z",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "agent",
                        "is_error": True,
                        "content": "   ",
                    },
                ]
            },
        }
    )
    write_jsonl(path, rows)
    data = tmp_path / "data"
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    report = run_analyzer(
        config, "report", "--days", "2", "--end-date", "2026-02-03", "--show-errors"
    )
    skill_lines = [
        line.split() for line in report.stdout.splitlines() if ":example" in line
    ]
    assert len(skill_lines) == 2
    assert {line[0].split(":")[0] for line in skill_lines} == {"Skill", "Agent"}
    assert all(line[1:] == ["2", "1"] for line in skill_lines)
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute("SELECT signature FROM error_signatures").fetchall() == [
            ("error:empty",)
        ]


def test_pi_builtin_tools_calibrate_with_supported_counters(tmp_path):
    from datetime import date, timedelta

    archive = tmp_path / "archive"
    data = tmp_path / "data"
    day = (date.today() - timedelta(days=1)).isoformat() + "T12:00:00Z"
    pi = (
        archive
        / "hosts"
        / "example"
        / "harnesses"
        / "pi"
        / "sessions"
        / "pi"
        / "thread.jsonl"
    )
    write_jsonl(
        pi,
        [
            {"type": "session", "id": "pi", "timestamp": day},
            {
                "type": "message",
                "timestamp": day,
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "toolCall", "name": name}
                        for name in ("read", "edit", "write", "bash")
                    ],
                },
            },
        ],
    )
    claude = archive / "hosts" / "example" / "projects" / "-example" / "thread.jsonl"
    write_jsonl(
        claude,
        [
            {
                "type": "assistant",
                "timestamp": day,
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Edit",
                            "input": {"file_path": "/example"},
                        },
                    ]
                },
            }
        ],
    )
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute(
            "SELECT reads, edits, writes, bash_calls FROM daily_metrics WHERE harness='pi'"
        ).fetchone() == (1, 1, 1, 1)
    profile = tmp_path / "profile.json"
    profile.write_text("{}")
    result = run_analyzer(
        config, "calibrate", "--profile", str(profile), "--days", "1", "--dry-run"
    )
    bands = json.loads(result.stdout)
    assert bands["edits_blind_pct"]["p50"] == 100
    assert bands["read_edit"]["p50"] == 0.5
    result = run_analyzer(
        config,
        "calibrate",
        "--profile",
        str(profile),
        "--days",
        "9999999999",
        "--dry-run",
        check=False,
    )
    assert result.returncode == 2
    assert "--days exceeds the supported date range" in result.stderr


def test_codex_counts_prompt_message_telemetry_and_tool_output_by_type(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    path = (
        archive
        / "hosts"
        / "example"
        / "harnesses"
        / "codex"
        / "sessions"
        / "thread.jsonl"
    )
    timestamp = "2026-02-03T12:00:00Z"
    write_jsonl(
        path,
        [
            {"type": kind, "timestamp": timestamp, "payload": payload}
            for kind, payload in [
                ("session_meta", {"id": "thread"}),
                (
                    "response_item",
                    {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "same prompt"}],
                    },
                ),
                ("event_msg", {"type": "user_message", "message": "same prompt"}),
                (
                    "response_item",
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "reply"}],
                    },
                ),
                (
                    "response_item",
                    {
                        "type": "agent_message",
                        "content": [{"type": "text", "text": "new reply"}],
                    },
                ),
                ("event_msg", {"type": "agent_message", "message": "reply"}),
                (
                    "event_msg",
                    {
                        "type": "token_count",
                        "info": {"last_token_usage": {"input_tokens": 10}},
                    },
                ),
                (
                    "response_item",
                    {"type": "function_call", "name": "Read", "call_id": "tool"},
                ),
                ("response_item", {"type": "web_search_call", "status": "completed"}),
                (
                    "response_item",
                    {
                        "type": "tool_search_call",
                        "call_id": "discover",
                        "status": "completed",
                    },
                ),
                (
                    "response_item",
                    {"type": "tool_search_output", "call_id": "discover", "tools": []},
                ),
                ("response_item", {"type": "reasoning"}),
                ("response_item", {"type": "compaction"}),
                ("response_item", {"type": "configuration_update"}),
                ("compacted", {}),
                ("token_usage_record", {"usage": {"input_tokens": 10}}),
                ("world_state", {"full": False, "state": {}}),
                ("inter_agent_communication_metadata", {"trigger_turn": True}),
                (
                    "response_item",
                    {
                        "type": "function_call_output",
                        "call_id": "tool",
                        "output": "example error",
                        "is_error": True,
                    },
                ),
            ]
        ],
    )
    config = config_for(tmp_path, archive, data)
    report = run_analyzer(config, "sync")
    assert "unsupported Codex entry" not in report.stderr
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute(
            "SELECT user_prompt_count, assistant_event_count, input_tokens, tool_call_count, tool_result_count FROM sessions"
        ).fetchone() == (1, 2, 10, 3, 2)
        assert conn.execute(
            "SELECT user_prompts, assistant_turns FROM daily_metrics"
        ).fetchone() == (1, 2)
        assert conn.execute("SELECT tool FROM error_signatures").fetchone() == ("Read",)


def test_codex_unusable_state_and_tool_search_records_still_warn(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    path = (
        archive
        / "hosts"
        / "example"
        / "harnesses"
        / "codex"
        / "sessions"
        / "thread.jsonl"
    )
    write_jsonl(
        path,
        [
            {"type": kind, "timestamp": "2026-02-03T12:00:00Z", "payload": payload}
            for kind, payload in (
                ("session_meta", {"id": "thread"}),
                ("world_state", {"full": True, "state": []}),
                ("inter_agent_communication_metadata", {"trigger_turn": "true"}),
                ("response_item", {"type": "tool_search_call"}),
                (
                    "response_item",
                    {"type": "tool_search_output", "call_id": "discover"},
                ),
            )
        ],
    )
    result = run_analyzer(config_for(tmp_path, archive, data), "sync")
    assert "unsupported Codex entry type (x2)" in result.stderr
    assert (
        "tool discovery record has no valid call id or result list (x2)"
        in result.stderr
    )
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute(
            "SELECT tool_call_count, tool_result_count FROM sessions"
        ).fetchone() == (0, 0)


def test_doctor_and_reports_tolerate_metadata_and_log_errors(tmp_path):
    archive = tmp_path / "archive"
    metadata = archive / "hosts" / "example" / ".meta" / "last-sync.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text("null")
    data = tmp_path / "data"
    data.mkdir()
    probe = data / ".doctor-write-test"
    probe.write_text("existing")
    log = tmp_path / "not-a-directory"
    log.touch()
    config = config_for(tmp_path, archive, data)
    body = json.loads(config.read_text())
    body["logging"] = {"enabled": True, "path": str(log)}
    config.write_text(json.dumps(body))
    doctor = run_analyzer(config, "doctor")
    assert probe.read_text() == "existing"
    assert "unreadable sync metadata" in doctor.stdout
    sync = run_analyzer(config, "sync")
    assert "cannot write optional log" in sync.stderr
    first = run_analyzer(config, "report", "--days", "1", "--end-date", "2026-02-02")
    second = run_analyzer(config, "report", "--days", "1", "--end-date", "2026-02-03")
    saved = [path.read_text() for path in (data / "report").glob("*.txt")]
    assert first.stdout != second.stdout
    assert set(saved) == {first.stdout, second.stdout}
    assert "unreadable sync metadata" in first.stdout
    assert "cannot write optional log" in first.stderr
    profile = tmp_path / "different.json"
    profile.write_text(json.dumps({"sentiment": {"positive_words": ["example"]}}))
    report = run_analyzer(config, "report", "--profile", str(profile), check=False)
    assert report.returncode == 2
    assert "selected profile is not indexed" in report.stderr


def test_sync_preserves_previous_index_when_source_becomes_unreadable(tmp_path):
    archive = tmp_path / "archive"
    path = archive / "hosts" / "example" / "projects" / "-example" / "thread.jsonl.gz"
    data = tmp_path / "data"
    config = config_for(tmp_path, archive, data)
    record = {
        "type": "assistant",
        "timestamp": "2026-02-03T12:00:00Z",
        "message": {"usage": {"input_tokens": 4}},
    }
    write_gzip_jsonl(path, [record])
    run_analyzer(config, "sync")
    path.write_bytes(b"bad gzip")
    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 1
    assert "keeping the previous index" in result.stderr
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute("SELECT input_tokens FROM sessions").fetchone() == (4,)
    write_gzip_jsonl(path, [record, record])
    run_analyzer(config, "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute("SELECT input_tokens FROM sessions").fetchone() == (8,)


def test_analyzer_validates_project_rules_and_counts_distinct_intensifiers(tmp_path):
    analyzer = load_analyzer()
    archive = tmp_path / "archive"
    archive.mkdir()
    config = config_for(tmp_path, archive, tmp_path / "data")
    projects = tmp_path / "projects.json"
    projects.write_text('{"rules": null}')
    body = json.loads(config.read_text())
    body["projects"] = str(projects)
    config.write_text(json.dumps(body))
    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 2
    assert "project rules must be a list" in result.stderr
    projects.write_text('{"rules": [{"pattern": "[", "label": "example"}]}')
    result = run_analyzer(config, "doctor", check=False)
    assert result.returncode == 1
    assert "invalid regex" in result.stderr
    assert "ok projects" not in result.stdout

    profile = {
        "frustration": {
            "base_words": ["example"],
            "intensifiers": ["!!", "really?"],
            "mode": "qualified",
            "minimum_intensifiers": 2,
        }
    }
    assert not analyzer.profile_lib.is_frustrated("example!!", profile)
    assert analyzer.profile_lib.is_frustrated("example!! really?", profile)


def test_invalid_profile_and_config_paths_are_rejected(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    config = config_for(tmp_path, archive, tmp_path / "data")
    profile = tmp_path / "profile.json"
    cases = (
        ({"frustration": {"base_words": [""]}}, "frustration.base_words"),
        ({"sentiment": None}, "sentiment must be an object"),
        ({"bands": None}, "bands must be an object"),
    )
    for body, message in cases:
        profile.write_text(json.dumps(body))
        result = run_analyzer(config, "sync", "--profile", str(profile), check=False)
        assert result.returncode == 2
        assert message in result.stderr

    body = json.loads(config.read_text())
    body["archive_root"] = 42
    config.write_text(json.dumps(body))
    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 2
    assert "'archive_root' must be a non-empty path string" in result.stderr


def test_claude_blind_edits_require_a_successful_prior_read(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    path = archive / "hosts" / "example" / "projects" / "-example" / "thread.jsonl"

    def record(role, *blocks):
        return {
            "type": role,
            "timestamp": "2026-02-03T11:00:00Z",
            "message": {"content": blocks},
        }

    def tool(name, call_id, filename):
        return {
            "type": "tool_use",
            "name": name,
            "id": call_id,
            "input": {"file_path": filename},
        }

    def result(call_id, error=False):
        return {"type": "tool_result", "tool_use_id": call_id, "is_error": error}

    write_jsonl(
        path,
        [
            record("assistant", tool("Read", "1", "/one"), tool("Read", "2", "/two")),
            record("user", result("1", error=True), result("2")),
            record("assistant", tool("Read", "3", "/two"), tool("Read", "4", "/three")),
            record("user", result("3", error=True)),
            record(
                "assistant",
                tool("Edit", "5", "/one"),
                tool("Edit", "6", "/two"),
                tool("Edit", "7", "/three"),
            ),
        ],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute(
            "SELECT reads, edits, edits_blind FROM daily_metrics"
        ).fetchone() == (4, 3, 2)


def test_empty_archive_preserves_populated_index_unless_requested(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    make_mixed_archive(archive)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    (archive / "hosts").rename(tmp_path / "unmounted")
    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 1
    assert "keeping the previous index" in result.stderr
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] > 0
    run_analyzer(config, "sync", "--allow-empty")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone() == (0,)


def make_usage_table(conn, rows):
    conn.execute(
        "CREATE TABLE daily_usage (date TEXT, cost_usd REAL, input_tokens INTEGER,"
        " output_tokens INTEGER DEFAULT 0, cache_create_tokens INTEGER DEFAULT 0,"
        " cache_read_tokens INTEGER DEFAULT 0)"
    )
    conn.executemany(
        "INSERT INTO daily_usage (date, cost_usd, input_tokens) VALUES (?, ?, ?)", rows
    )


def test_costs_read_reserved_characters_in_data_home(tmp_path, monkeypatch):
    analyzer = load_analyzer()
    db_dir = tmp_path / "data # example?"
    db_dir.mkdir()
    db = db_dir / "usage.db"
    with sqlite3.connect(db) as conn:
        make_usage_table(conn, [("2026-02-03", 1.25, 9)])
    monkeypatch.setattr(analyzer, "AIUSAGE_DB", db)
    assert analyzer._costs("2026-02-01", "2026-02-05") == {"2026-02-03": (1.25, False)}


def test_costs_mark_days_with_unpriced_usage(tmp_path, monkeypatch):
    analyzer = load_analyzer()
    db = tmp_path / "usage.db"
    with sqlite3.connect(db) as conn:
        make_usage_table(
            conn,
            [
                ("2026-02-01", 1.25, 9),
                ("2026-02-01", 0, 0),
                ("2026-02-02", 1.25, 9),
                ("2026-02-02", 0, 9),
                ("2026-02-03", None, 9),
            ],
        )
    monkeypatch.setattr(analyzer, "AIUSAGE_DB", db)
    costs = analyzer._costs("2026-02-01", "2026-02-05")
    shown = [analyzer.fmt_cost(costs.get(f"2026-02-0{day}")) for day in range(1, 5)]
    assert shown == ["$1.25", "≥$1.25", "?", "—"]


def test_mixed_harness_volume_threshold_applies_per_metric(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    make_mixed_archive(archive)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        conn.execute("UPDATE daily_metrics SET tool_calls=100 WHERE harness='codex'")
    result = run_analyzer(
        config,
        "report",
        "--days",
        "1",
        "--end-date",
        "2026-02-03",
        "--min-volume",
        "10",
        "--by-project",
    )
    day_lines = [
        line.split() for line in result.stdout.splitlines() if line.startswith("Feb 03")
    ]
    assert day_lines
    for line in day_lines:
        assert line[5:7] == ["—", "—"]
        assert line[8] == ("0.0%" if int(line[3]) >= 10 else "—")


def test_calibration_without_observations_preserves_profile(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    make_mixed_archive(archive)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    profile = tmp_path / "profile.json"
    original = '{"bands": {"read_edit": {"good": 42}}}'
    profile.write_text(original)
    result = run_analyzer(
        config,
        "calibrate",
        "--profile",
        str(profile),
        "--days",
        "1",
        "--min-volume",
        "100000",
        check=False,
    )
    assert result.returncode == 1
    assert "no qualifying observations" in result.stderr
    assert profile.read_text() == original
    assert not profile.with_suffix(".json.bak").exists()


def test_implicit_output_and_auto_save_refuse_checkout(tmp_path, monkeypatch, capsys):
    import pytest
    from argparse import Namespace

    analyzer = load_analyzer()
    checkout = tmp_path / "checkout"
    data = checkout / "data"
    monkeypatch.setattr(analyzer, "CHECKOUT_ROOT", checkout)

    with pytest.raises(ValueError, match="inside this repo"):
        analyzer._resolve_output_path(True, data)
    analyzer._auto_save_report(data, {}, Namespace(days=7), "example")
    assert "cannot auto-save report" in capsys.readouterr().err
    assert not checkout.exists()


def test_opencode_alone_does_not_replace_a_populated_index(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    make_mixed_archive(archive)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    snapshot = next(archive.rglob("opencode.db.gz"))
    snapshot_dir = snapshot.relative_to(archive).parent
    moved = tmp_path / "offline"
    archive.rename(moved)
    (archive / snapshot_dir).mkdir(parents=True)
    (moved / snapshot.relative_to(archive)).rename(
        archive / snapshot.relative_to(archive)
    )

    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 1
    assert "keeping the previous index" in result.stderr
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] > 1
    run_analyzer(config, "sync", "--allow-empty")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute("SELECT harness FROM sessions").fetchall() == [
            ("opencode",)
        ]


def test_fifo_replacement_leaves_healthy_index_unchanged(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    folder = archive / "hosts" / "example" / "projects" / "-example"
    record = {"type": "assistant", "timestamp": "2026-02-03T12:00:00Z"}
    first = folder / "first.jsonl"
    write_jsonl(first, [record])
    write_jsonl(folder / "second.jsonl", [record])
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    first.unlink()
    os.mkfifo(first)

    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 1
    assert "previously indexed session files are unreadable" in result.stderr
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone() == (2,)


def test_migration_preserves_each_source_and_matches_unreadable_transcript(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    folder = archive / "hosts" / "example" / "projects" / "-example"
    record = {"type": "assistant", "timestamp": "2026-02-03T12:00:00Z"}
    first = folder / "first.jsonl.gz"
    second = folder / "second.jsonl"
    write_gzip_jsonl(first, [record])
    write_jsonl(second, [record])
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        conn.execute("DROP TABLE source_files")
        conn.execute(
            "CREATE TABLE source_files (file_path TEXT PRIMARY KEY, mtime INTEGER, size INTEGER)"
        )
        conn.executemany(
            "INSERT INTO source_files VALUES (?, 1, 2)",
            [(str(first),), (second.relative_to(archive).as_posix(),)],
        )
    first.write_bytes(b"bad gzip")
    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 1
    assert "previously indexed session files are unreadable" in result.stderr
    with sqlite3.connect(data / "sessions.db") as conn:
        keys = conn.execute("SELECT file_path FROM source_files").fetchall()
        assert len(keys) == 2
        assert all(key.startswith("archive-path:sha256:") for (key,) in keys)
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone() == (2,)


def test_claude_split_reply_counts_usage_once_and_retains_tool_calls(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    record = {
        "type": "assistant",
        "timestamp": "2026-02-03T12:00:00Z",
        "requestId": "request",
        "message": {"id": "reply", "usage": {"input_tokens": 4, "output_tokens": 2}},
    }
    write_jsonl(
        archive / "hosts" / "example" / "projects" / "-example" / "thread.jsonl",
        [
            record,
            {
                **record,
                "message": {
                    **record["message"],
                    "content": [{"type": "tool_use", "name": "Bash"}],
                },
            },
            {**record, "message": {**record["message"], "id": "second-reply"}},
        ],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute(
            "SELECT input_tokens, output_tokens, tool_call_count FROM sessions"
        ).fetchone() == (8, 4, 1)
        assert conn.execute(
            "SELECT input_tokens, output_tokens, tool_calls FROM daily_metrics"
        ).fetchone() == (8, 4, 1)


def test_report_rejects_index_output_paths_and_aliases(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    make_mixed_archive(archive)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    db = data / "sessions.db"
    alias = tmp_path / "index-alias"
    os.link(db, alias)
    original = db.read_bytes()
    for path in (db, alias, data / "sessions.db-wal"):
        result = run_analyzer(config, "report", "--output", str(path), check=False)
        assert result.returncode == 1
        assert "--output would overwrite the session index" in result.stderr
    assert db.read_bytes() == original


def test_bad_band_values_and_directions_fail_profile_loading(tmp_path):
    import pytest

    analyzer = load_analyzer()
    profile_path = tmp_path / "profile.json"
    cases = (
        ({"good": 2, "mid": 6}, "out of order"),
        ({"good": 10**400}, "must be finite"),
        ({"direction": "higher-better"}, "direction must be"),
    )
    for band, message in cases:
        profile_path.write_text(json.dumps({"bands": {"read_edit": band}}))
        with pytest.raises(ValueError, match=message):
            analyzer.profile_lib.load_profile(str(profile_path))


def test_sync_rejects_invalid_project_encoding_and_unresolvable_config_path(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    config = config_for(tmp_path, archive, tmp_path / "data")
    projects = tmp_path / "projects.json"
    projects.write_bytes(b"\xff")
    body = json.loads(config.read_text())
    body["projects"] = str(projects)
    config.write_text(json.dumps(body))
    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 2
    assert "invalid project rules" in result.stderr
    assert "Traceback" not in result.stderr

    body["archive_root"] = "~example-nonexistent-analyzer-account/data"
    config.write_text(json.dumps(body))
    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 2
    assert "'archive_root' cannot resolve its path" in result.stderr
    assert "Traceback" not in result.stderr


def test_pi_shell_execution_counts_one_call_in_each_index_table(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    ts = "2026-02-03T12:00:00Z"
    write_jsonl(
        archive
        / "hosts"
        / "example"
        / "harnesses"
        / "pi"
        / "sessions"
        / "thread.jsonl",
        [
            {"type": "session", "id": "thread", "timestamp": ts},
            {"type": "message", "timestamp": ts, "message": {"role": "bashExecution"}},
        ],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute(
            "SELECT tool_call_count, tool_result_count FROM sessions"
        ).fetchone() == (1, 1)
        assert conn.execute(
            "SELECT tool_calls, bash_calls FROM daily_metrics"
        ).fetchone() == (1, 1)


def test_first_run_uses_defaults_and_preserves_index_if_mirror_disappears(tmp_path):
    env = dict(
        os.environ,
        AI_DEV_TOOLS_CONFIG_HOME=str(tmp_path / "cfg"),
        AI_DEV_TOOLS_DATA_HOME=str(tmp_path / "share"),
    )

    def run(*args):
        return subprocess.run(
            [str(SESSION_ANALYZER), *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )

    for command in ("doctor", "sync"):
        result = run(command)
        assert result.returncode == 1
        assert "session-archive sync" in result.stdout + result.stderr

    default_config = tmp_path / "cfg" / "session-analyzer" / "config.json"
    for command in ("paths", "doctor", "sync", "report", "forensics"):
        result = run(command, "--config", str(default_config))
        assert result.returncode == 2
        assert "config not found" in result.stderr

    mirror = tmp_path / "share" / "session-archive"
    write_jsonl(
        mirror / "hosts" / "example" / "projects" / "-example" / "thread.jsonl",
        [{"type": "assistant", "timestamp": "2026-02-03T12:00:00Z"}],
    )
    readiness = run("doctor")
    assert readiness.returncode == 0
    assert "built-in defaults" in readiness.stdout
    assert "ok profile: built-in default" in readiness.stdout
    assert run("sync").returncode == 0
    assert run("report", "--days", "1", "--end-date", "2026-02-03").returncode == 0
    assert not default_config.exists()
    assert (tmp_path / "share" / "session-analyzer").stat().st_mode & 0o777 == 0o700

    mirror.rename(tmp_path / "offline")
    assert run("sync").returncode == 1
    mirror.mkdir()
    result = run("sync")
    assert result.returncode == 1
    assert "keeping the previous index" in result.stderr
    with sqlite3.connect(
        tmp_path / "share" / "session-analyzer" / "sessions.db"
    ) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone() == (1,)

    default_config.parent.mkdir(parents=True)
    default_config.write_bytes(b"\xff")
    result = run("sync")
    assert result.returncode == 2
    assert "invalid config" in result.stderr


def test_explicit_missing_profiles_and_project_rules_fail(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    config = config_for(tmp_path, archive, tmp_path / "data")
    missing = tmp_path / "missing.json"
    body = json.loads(config.read_text())
    for key in ("profile", "projects"):
        config.write_text(json.dumps({**body, key: str(missing)}))
        for command in ("doctor", "sync"):
            result = run_analyzer(config, command, check=False)
            assert result.returncode == 2
            assert f"{key} not found" in result.stderr

    config.write_text(json.dumps(body))
    for command in ("sync", "report", "forensics", "calibrate"):
        result = run_analyzer(config, command, "--profile", str(missing), check=False)
        assert result.returncode == 2
        assert "profile not found" in result.stderr


def claude_reply(input_tokens: int = 1) -> dict[str, Any]:
    return {
        "type": "assistant",
        "timestamp": "2026-02-03T12:00:00Z",
        "message": {"usage": {"input_tokens": input_tokens}},
    }


def indexed_tokens(data: Path) -> dict[str, int]:
    with sqlite3.connect(data / "sessions.db") as conn:
        return dict(
            conn.execute("SELECT host, SUM(input_tokens) FROM sessions GROUP BY host")
        )


def test_compressing_an_archived_file_is_not_a_loss(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    path = archive / "hosts" / "example" / "projects" / "-example" / "thread.jsonl"
    write_jsonl(path, [claude_reply(1)])
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    path.unlink()
    compressed = path.with_name("thread.jsonl.gz")
    compressed.write_bytes(b"bad gzip")
    assert run_analyzer(config, "sync", check=False).returncode == 1
    assert indexed_tokens(data) == {"example": 1}
    write_gzip_jsonl(compressed, [claude_reply(2)])
    run_analyzer(config, "sync")
    assert indexed_tokens(data) == {"example": 2}


def test_missing_host_keeps_previous_index_unless_loss_is_accepted(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    for host in ("example-a", "example-b"):
        write_jsonl(
            archive / "hosts" / host / "projects" / "-example" / "thread.jsonl",
            [claude_reply()],
        )
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    (archive / "hosts" / "example-b").rename(tmp_path / "offline")

    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 1
    assert "1 previously indexed session file(s) are missing" in result.stderr
    assert "keeping the previous index" in result.stderr
    assert "example-b" not in result.stderr
    assert indexed_tokens(data) == {"example-a": 1, "example-b": 1}

    run_analyzer(config, "sync", "--allow-empty")
    assert indexed_tokens(data) == {"example-a": 1}
    run_analyzer(config, "sync")


def test_missing_subagent_file_keeps_previous_index(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    project = archive / "hosts" / "example" / "projects" / "-example"
    child = project / "thread" / "subagents" / "agent-child.jsonl"
    write_jsonl(project / "thread.jsonl", [claude_reply(1)])
    write_jsonl(child, [claude_reply(4)])
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    child.unlink()

    assert run_analyzer(config, "sync", check=False).returncode == 1
    assert indexed_tokens(data) == {"example": 5}


def test_damaged_transcript_keeps_previous_index_until_repaired(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    path = archive / "hosts" / "example" / "projects" / "-example" / "thread.jsonl"
    write_jsonl(path, [claude_reply()] * 3)
    write_jsonl(path.with_name("other.jsonl"), [claude_reply(10)])
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")

    write_jsonl(path, [claude_reply()], malformed=True)
    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 1
    assert "1 previously indexed session file(s) are damaged" in result.stderr
    assert indexed_tokens(data) == {"example": 13}

    path.write_text("")
    assert run_analyzer(config, "sync", check=False).returncode == 1
    assert indexed_tokens(data) == {"example": 13}

    # A growing transcript with a torn last line has lost nothing.
    write_jsonl(path, [claude_reply()] * 4, malformed=True)
    assert "malformed_json" in run_analyzer(config, "sync").stderr
    assert indexed_tokens(data) == {"example": 14}

    write_jsonl(path, [claude_reply()], malformed=True)
    run_analyzer(config, "sync", "--allow-empty")
    assert indexed_tokens(data) == {"example": 11}


def test_intact_shorter_transcript_is_indexed_with_a_warning(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    path = archive / "hosts" / "example" / "projects" / "-example" / "thread.jsonl"
    write_jsonl(path, [claude_reply()] * 3)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    write_jsonl(path, [claude_reply()] * 2)

    result = run_analyzer(config, "sync")
    assert "1 session file(s) have fewer records than before" in result.stderr
    assert indexed_tokens(data) == {"example": 2}
    assert "fewer records" not in run_analyzer(config, "sync").stderr


def test_damaged_pi_header_keeps_previous_index(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    sessions = archive / "hosts" / "example" / "harnesses" / "pi" / "sessions"
    ts = "2026-02-03T12:00:00Z"
    message = {
        "type": "message",
        "timestamp": ts,
        "message": {"role": "assistant", "usage": {"input": 5}},
    }
    for name in ("first", "second"):
        write_jsonl(
            sessions / f"{name}.jsonl",
            [{"type": "session", "id": name, "timestamp": ts}, message],
        )
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    (sessions / "first.jsonl").write_text('{"type": "sess\n' + json.dumps(message))

    assert run_analyzer(config, "sync", check=False).returncode == 1
    assert indexed_tokens(data) == {"example": 10}


def test_reports_and_calibration_read_a_read_only_index(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    make_mixed_archive(archive)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    profile = tmp_path / "profile.json"
    profile.write_text("{}")
    db = data / "sessions.db"
    db.chmod(0o400)
    data.chmod(0o500)
    try:
        report = run_analyzer(
            config, "report", "--days", "1", "--end-date", "2026-02-03", check=False
        )
        calibrate = run_analyzer(
            config, "calibrate", "--profile", str(profile), "--dry-run", check=False
        )
    finally:
        data.chmod(0o700)
        db.chmod(0o600)
    assert report.returncode == 0, report.stderr
    assert "codex:1" in report.stdout
    assert "no qualifying observations" in calibrate.stderr


def test_claude_empty_usage_does_not_suppress_later_counts(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"

    def reply(usage):
        record = claude_reply()
        record["requestId"] = "request"
        record["message"] = {"id": "reply", "usage": usage}
        return record

    write_jsonl(
        archive / "hosts" / "example" / "projects" / "-example" / "thread.jsonl",
        [reply({}), reply({"input_tokens": 0}), *[reply({"input_tokens": 7})] * 2],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    assert indexed_tokens(data) == {"example": 7}


def test_codex_provider_and_error_day_follow_the_header_and_the_call(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    sessions = archive / "hosts" / "example" / "harnesses" / "codex" / "sessions"
    write_jsonl(
        sessions / "thread.jsonl",
        [
            {"type": kind, "timestamp": timestamp, "payload": payload}
            for kind, timestamp, payload in (
                (
                    "session_meta",
                    "2026-02-03T23:59:00Z",
                    {"id": "thread", "model_provider": "example-provider"},
                ),
                (
                    "response_item",
                    "2026-02-03T23:59:59Z",
                    {"type": "function_call", "name": "Read", "call_id": "tool"},
                ),
                (
                    "response_item",
                    "2026-02-04T00:00:01Z",
                    {
                        "type": "function_call_output",
                        "call_id": "tool",
                        "output": "example error",
                        "is_error": True,
                    },
                ),
            )
        ],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        providers = conn.execute("SELECT providers FROM sessions").fetchall()
        days = conn.execute(
            "SELECT date, tool_calls, tool_errors FROM daily_metrics "
            "WHERE tool_calls OR tool_errors"
        ).fetchall()
        errors = conn.execute("SELECT date, tool FROM error_signatures").fetchall()
    assert providers == [('["example-provider"]',)]
    assert days == [("2026-02-03", 1, 1)]
    assert errors == [("2026-02-03", "Read")]


def test_pi_error_counts_on_the_day_and_project_of_its_call(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    sessions = archive / "hosts" / "example" / "harnesses" / "pi" / "sessions"

    def message(timestamp, body):
        return {"type": "message", "timestamp": timestamp, "message": body}

    def failure(call_id):
        return {
            "role": "toolResult",
            "toolCallId": call_id,
            "toolName": "read",
            "content": "example error",
            "isError": True,
        }

    call = {"type": "toolCall", "id": "tool", "name": "read", "arguments": {}}
    write_jsonl(
        sessions / "thread.jsonl",
        [
            {"type": "session", "id": "thread", "timestamp": "2026-02-03T23:59:00Z"},
            message("2026-02-03T23:59:59Z", {"role": "assistant", "content": [call]}),
            message("2026-02-04T00:00:01Z", failure("tool")),
            message("2026-02-05T00:00:00Z", failure("unknown")),
        ],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        days = conn.execute(
            "SELECT date, tool_calls, tool_errors FROM daily_metrics "
            "WHERE tool_calls OR tool_errors ORDER BY date"
        ).fetchall()
        errors = conn.execute(
            "SELECT date, tool FROM error_signatures ORDER BY date"
        ).fetchall()
    assert days == [("2026-02-03", 1, 1), ("2026-02-05", 0, 1)]
    assert errors == [("2026-02-03", "Read"), ("2026-02-05", "Read")]


def test_report_rolls_back_an_interrupted_sync(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    make_mixed_archive(archive)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    # Exit without closing, so the partly written index keeps its journal.
    crash = (
        "import os, sqlite3, sys\n"
        "conn = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "conn.execute('PRAGMA cache_size=1')\n"
        "conn.execute('BEGIN')\n"
        "conn.execute('DELETE FROM sessions')\n"
        "conn.execute('CREATE TABLE junk(value)')\n"
        "rows = [('x' * 4000,)] * 200\n"
        "conn.executemany('INSERT INTO junk VALUES (?)', rows)\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", crash, str(data / "sessions.db")], check=True)
    assert (data / "sessions.db-journal").exists()

    report = run_analyzer(config, "report", "--days", "1", "--end-date", "2026-02-03")
    assert "codex:1" in report.stdout
    assert not (data / "sessions.db-journal").exists()


@pytest.mark.parametrize(
    ("name", "command", "message"),
    [
        ("config.json", "sync", "config not found or is not a file"),
        ("config.json", "doctor", "config not found or is not a file"),
        ("projects.json", "sync", "project rules are not a file"),
        ("projects.json", "doctor", "project rules are not a file"),
        ("profiles/default.json", "report", "profile not found or is not a file"),
    ],
)
def test_fifo_at_default_config_paths_fails_instead_of_blocking(
    tmp_path, name, command, message
):
    fifo = tmp_path / "cfg" / "session-analyzer" / name
    fifo.parent.mkdir(parents=True)
    os.mkfifo(fifo)
    write_jsonl(
        tmp_path / "share/session-archive/hosts/example/projects/-example/thread.jsonl",
        [claude_reply()],
    )
    result = subprocess.run(
        [str(SESSION_ANALYZER), command],
        capture_output=True,
        text=True,
        env=dict(
            os.environ,
            AI_DEV_TOOLS_CONFIG_HOME=str(tmp_path / "cfg"),
            AI_DEV_TOOLS_DATA_HOME=str(tmp_path / "share"),
        ),
        timeout=60,  # opening a pipe would block for ever
    )
    assert result.returncode in (1, 2)
    assert message in result.stderr


def test_fractional_token_counts_warn_and_count_nothing():
    analyzer = load_analyzer()
    result = analyzer.ScanResult()
    counts = [
        analyzer._token_count(result, "example", "pi", value)
        for value in (2, 2.0, "2", 1.9, "1.9")
    ]
    assert counts == [2, 2, 2, 0, 0]
    assert [warning.code for warning in result.warnings] == ["malformed_usage"] * 2


def test_auto_save_ignores_a_symlink_at_the_fixed_report_name(
    tmp_path, monkeypatch, capsys
):
    from argparse import Namespace
    from datetime import date

    analyzer = load_analyzer()
    checkout = tmp_path / "checkout"
    reports = tmp_path / "data" / "report"
    checkout.mkdir()
    reports.mkdir(parents=True)
    fixed = reports / f"{date.today().isoformat()}_report.txt"
    fixed.symlink_to(checkout / "tracked.txt")
    monkeypatch.setattr(analyzer, "CHECKOUT_ROOT", checkout)

    analyzer._auto_save_report(tmp_path / "data", {}, Namespace(days=7), "example")
    assert capsys.readouterr().err == ""
    saved = [path for path in reports.iterdir() if path != fixed]
    assert [path.read_text() for path in saved] == ["example"]
    assert not list(checkout.iterdir())


def test_forked_claude_history_and_partial_usage_count_once(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    project = archive / "hosts" / "example" / "projects" / "-example"

    def record(sid, uuid, minute, kind, content, **extra):
        message = {"content": content, **extra.pop("message", {})}
        return {
            "type": kind,
            "sessionId": sid,
            "uuid": uuid,
            "timestamp": f"2026-02-03T12:{minute:02}:00Z",
            "message": message,
            **extra,
        }

    def reply(sid, uuid, minute, block, output, input_tokens=10):
        return record(
            sid,
            uuid,
            minute,
            "assistant",
            [block],
            requestId="request",
            message={
                "id": "reply",
                "usage": {"input_tokens": input_tokens, "output_tokens": output},
            },
        )

    def result(call, error=False):
        return [{"type": "tool_result", "tool_use_id": call, "is_error": error}]

    read, bash = (
        {"type": "tool_use", "id": name, "name": name, "input": {"file_path": "a"}}
        for name in ("Read", "Bash")
    )
    edit = {"type": "tool_use", "id": "e", "name": "Edit", "input": {"file_path": "a"}}

    def history(sid):
        return [
            record(sid, "u1", 0, "user", "example wrong"),
            reply(sid, "a1", 1, read, 1),
            reply(sid, "a2", 1, bash, 50, input_tokens=12),
            reply(sid, "a3", 1, {"type": "text", "text": "example"}, 30),
            record(sid, "u2", 2, "user", result("Read")),
            record(sid, "u3", 3, "user", result("Bash", error=True)),
        ]

    write_jsonl(project / "a-original.jsonl", history("a-original"))
    write_jsonl(
        project / "b-fork.jsonl",
        [
            *history("b-fork"),
            # A copy can hold the final count of a response cut short earlier.
            reply("b-fork", "a3", 1, {"type": "text", "text": "example"}, 60, 12),
            # A forked subagent repeats the last call under a new uuid.
            reply("b-fork", "a4", 1, bash, 50, input_tokens=12),
            record("b-fork", "u4", 4, "user", "example"),
            record("b-fork", "a5", 5, "assistant", [edit]),
        ],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        daily = conn.execute(
            "SELECT input_tokens, output_tokens, user_prompts, frustrated, "
            "tool_calls, tool_errors, edits, edits_blind FROM daily_metrics"
        ).fetchall()
        sessions = conn.execute(
            "SELECT session_id, started_at, output_tokens, user_prompt_count "
            "FROM sessions ORDER BY session_id"
        ).fetchall()
    assert daily == [(12, 60, 2, 1, 3, 1, 1, 0)]
    # The fork keeps its own row and start time, without the copied counts.
    start = "2026-02-03T12:00:00Z"
    assert sessions == [("a-original", start, 60, 1), ("b-fork", start, 0, 1)]


@pytest.mark.parametrize(
    ("output", "failed"),
    [
        ("Chunk ID: a\nWall time: 1 seconds\nProcess exited with code 2\nOutput:\n", 1),
        ("Chunk ID: a\nWall time: 1 seconds\nProcess exited with code 0\nOutput:\n", 0),
        ("Command: a\nb\nChunk ID: a\nProcess exited with code 2\nOutput:\n", 1),
        ("Exit code: 1\nWall time: 1 seconds\nOutput:\nexample", 1),
        ('{"output": "example", "metadata": {"exit_code": 1}}', 1),
        ('{"output": "example", "metadata": {"exit_code": 0}}', 0),
        ([{"type": "input_text", "text": "Script failed\nWall time 1 seconds\n"}], 1),
        ("Wall time: 1 seconds\nOutput:\nProcess exited with code 1", 0),
    ],
)
def test_codex_shell_calls_and_failures_are_read_from_output(tmp_path, output, failed):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    write_jsonl(
        archive / "hosts/example/harnesses/codex/sessions/thread.jsonl",
        [
            {
                "type": "response_item",
                "timestamp": "2026-02-03T12:00:00Z",
                "payload": {"call_id": "call", **payload},
            }
            for payload in (
                {"type": "function_call", "name": "shell_command"},
                {"type": "function_call_output", "output": output},
            )
        ],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute(
            "SELECT bash_calls, tool_errors FROM daily_metrics"
        ).fetchall() == [(1, failed)]


def test_metrics_use_the_local_day(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "XST8")
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    row = claude_reply()
    row["timestamp"] = "2026-02-04T02:00:00Z"
    write_jsonl(archive / "hosts/example/projects/-example/thread.jsonl", [row])
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        assert conn.execute("SELECT date FROM daily_metrics").fetchall() == [
            ("2026-02-03",)
        ]


def test_markers_match_whole_words_unless_custom_markers_predate_it(tmp_path):
    lib = load_analyzer().profile_lib
    profile = lib.DEFAULT_PROFILE
    for text in ("add a stopwatch", "list piano, guitar"):
        assert not lib.is_frustrated(text, profile)
    for text in ("Stop.", "no, that is wrong"):
        assert lib.is_frustrated(text, profile)
    assert lib.count_sentiment("a badge with a cooldown", profile) == (0, 0)
    assert lib.count_sentiment("cool, not bad", profile) == (1, 1)

    path = tmp_path / "profile.json"

    def load(body):
        path.write_text(json.dumps(body), encoding="utf-8")
        return lib.load_profile(str(path))

    stock = {key: profile[key] for key in ("frustration", "sentiment", "bands")}
    assert load(stock)["match"] == "word"
    stems = {"frustration": {"base_words": ["frustrat"]}}
    assert lib.is_frustrated("so frustrating", load(stems))
    assert not lib.is_frustrated("so frustrating", load({**stems, "match": "word"}))
    with pytest.raises(ValueError, match="profile match"):
        load({"match": "stem"})


def test_calibrate_reports_a_failing_index_query(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    write_jsonl(
        archive / "hosts/example/projects/-example/thread.jsonl", [claude_reply()]
    )
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        conn.execute("DROP TABLE daily_metrics")
    profile = tmp_path / "profile.json"
    profile.write_text("{}", encoding="utf-8")
    result = run_analyzer(config, "calibrate", "--profile", str(profile), check=False)
    assert result.returncode == 1
    assert "calibrate: cannot read index" in result.stderr
    assert "Traceback" not in result.stderr


def test_codex_cache_writes_are_separate_from_input():
    analyzer = load_analyzer()

    def split(model="gpt-5.6", reports=False, **counts):
        last = {"input_tokens": 2000, "cached_input_tokens": 500, **counts}
        payload = {"info": {"last_token_usage": last}}
        result = analyzer.ScanResult()
        return analyzer._codex_usage(result, "host", payload, model, reports)

    assert split(cache_write_input_tokens=600) == (900, 0, 600, 500, True)
    assert split(cache_write_input_tokens=9000) == (0, 0, 1500, 500, True)
    # A log that never reports writes gets an estimate for models that charge.
    assert split() == (0, 0, 1500, 500, False)
    assert split(reports=True) == (1500, 0, 0, 500, True)
    assert split(model="gpt-5.5") == (1500, 0, 0, 500, False)


def indexed(data: Path, sql: str) -> list[tuple[Any, ...]]:
    with sqlite3.connect(data / "sessions.db") as conn:
        return conn.execute(sql).fetchall()


def daily_totals(data: Path, *counters: str) -> tuple[int, ...]:
    sums = ", ".join(f"SUM({name})" for name in counters)
    return indexed(data, f"SELECT {sums} FROM daily_metrics")[0]


def copilot_log(archive: Path, sid: str) -> Path:
    sessions = archive / "hosts" / "example" / "harnesses" / "copilot" / "sessions"
    return sessions / sid / "events.jsonl.gz"


def copilot_event(
    number: int, rtype: str, data: dict[str, Any], **extra: Any
) -> dict[str, Any]:
    stamp = f"2026-02-03T12:{number // 60:02}:{number % 60:02}.000Z"
    return {
        "id": f"e{number}",
        "timestamp": stamp,
        "type": rtype,
        "data": data,
        **extra,
    }


def copilot_call(
    number: int, tool: str, args: Any, **outcome: Any
) -> list[dict[str, Any]]:
    call_id = f"c{number}"
    return [
        copilot_event(
            number,
            "tool.execution_start",
            {"toolCallId": call_id, "toolName": tool, "arguments": args, "model": "m"},
        ),
        copilot_event(
            number + 1,
            "tool.execution_complete",
            {"toolCallId": call_id, "success": True, **outcome},
        ),
    ]


def copilot_start(number: int = 0) -> dict[str, Any]:
    event = copilot_event(
        number, "session.start", {"context": {"cwd": "/private/repo"}}
    )
    return {**event, "id": "start"}


def copilot_usage(number: int, **tokens: Any) -> dict[str, Any]:
    usage = {"model": "claude-opus-5.5-high", **tokens}
    return copilot_event(number, "session.usage_record", {"usage": usage})


def test_copilot_counts_prompts_replies_tokens_and_tools(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    path = copilot_log(archive, "copilot-sid")
    prompt = {"content": "PRIVATE_PROMPT"}
    rows = [
        copilot_start(),
        copilot_event(1, "user.message", prompt),
        copilot_event(2, "user.message", {**prompt, "source": "skill-example"}),
        copilot_event(3, "user.message", prompt, agentId="agent"),
        copilot_usage(
            4, inputTokens=100, cacheReadTokens=60, cacheWriteTokens=30, outputTokens=5
        ),
        # One reply can span several messages.
        copilot_event(5, "assistant.message", {"content": "one", "chunkIndex": 0}),
        copilot_event(6, "assistant.message", {"content": "two", "chunkIndex": 1}),
        copilot_event(
            7,
            "session.compaction_complete",
            {
                "success": True,
                "compactionTokensUsed": {"inputTokens": 7, "outputTokens": 1},
            },
        ),
        *copilot_call(10, "view", {"path": "/private/repo/read.py"}),
        *copilot_call(12, "edit", {"path": "/private/repo/read.py"}),
        *copilot_call(14, "edit", {"path": "/private/repo/blind.py"}),
        *copilot_call(16, "apply_patch", "*** Update File: read.py\n+x"),
        *copilot_call(18, "apply_patch", "*** Add File: new.py\n+x"),
        *copilot_call(20, "bash", {}, shellExecution={"exitCode": 2}),
        *copilot_call(
            22,
            "bash",
            {},
            success=False,
            error={"code": "denied", "message": "PRIVATE_REASON"},
        ),
        *copilot_call(24, "task", {"agent_type": "helper"}),
        *copilot_call(26, "skill", {"skill": "example-skill"}),
        # Copilot itself fetches background results, without a model.
        copilot_event(
            28, "tool.execution_start", {"toolCallId": "x", "toolName": "read_agent"}
        ),
    ]
    write_gzip_jsonl(path, rows)
    write_jsonl(path.with_name("other.jsonl"), [copilot_usage(40, inputTokens=1000)])
    with gzip.open(path, "at", encoding="utf-8") as handle:
        handle.write("{not-json\n")
    config = config_for(tmp_path, archive, data)

    assert "copilot: malformed_json" in run_analyzer(config, "sync").stderr
    assert daily_totals(data, "user_prompts", "assistant_turns") == (1, 1)
    assert daily_totals(
        data,
        "input_tokens",
        "output_tokens",
        "cache_creation_tokens",
        "cache_read_tokens",
    ) == (17, 6, 30, 60)
    assert daily_totals(
        data, "tool_calls", "reads", "edits", "writes", "bash_calls", "agents"
    ) == (9, 1, 3, 1, 2, 1)
    assert daily_totals(data, "edits_blind", "tool_errors", "hook_blocks") == (1, 1, 1)
    assert indexed(
        data,
        "SELECT session_id, user_prompt_count, tool_call_count, tool_error_count, models, providers FROM sessions",
    ) == [("copilot-sid", 1, 9, 1, '["claude-opus-5-5"]', '["anthropic"]')]
    assert indexed(data, "SELECT SUM(calls) FROM daily_skill_metrics") == [(2,)]
    counters = {
        row[0]
        for row in indexed(
            data, "SELECT counter FROM supported_counters WHERE harness='copilot'"
        )
    }
    assert {"edits_blind", "hook_blocks", "input_tokens"} <= counters
    assert not counters & {
        "thinking_blocks",
        "redacted_blocks",
        "cache_creation_tokens",
    }
    with sqlite3.connect(data / "sessions.db") as conn:
        dump = "\n".join(conn.iterdump())
    assert "PRIVATE_" not in dump and "/private/" not in dump


def test_copilot_fork_leaves_shared_history_with_the_original(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    shared = [
        copilot_event(1, "user.message", {"content": "shared"}),
        copilot_usage(2, inputTokens=10),
        *copilot_call(3, "view", {"path": "/private/repo/read.py"}),
        *copilot_call(5, "bash", {}, success=False, error={"code": "failure"}),
    ]
    original = copilot_log(archive, "z-original")
    write_gzip_jsonl(
        original, [copilot_start(), *shared, copilot_usage(9, inputTokens=1)]
    )
    # A fork keeps every event and its id, and only restamps the first one.
    write_gzip_jsonl(
        copilot_log(archive, "a-fork"),
        [
            copilot_start(60),
            *shared,
            copilot_event(61, "user.message", {"content": "after"}),
            copilot_usage(62, inputTokens=5),
            *copilot_call(63, "edit", {"path": "/private/repo/read.py"}),
        ],
    )
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")

    rows = "SELECT session_id, user_prompt_count, input_tokens, tool_call_count, tool_error_count, event_count FROM sessions ORDER BY session_id"
    assert indexed(data, rows) == [
        ("a-fork", 1, 5, 1, 0, 5),
        ("z-original", 1, 11, 2, 1, 8),
    ]
    assert daily_totals(
        data, "user_prompts", "input_tokens", "tool_calls", "reads", "tool_errors"
    ) == (2, 16, 3, 1, 1)
    # The fork's edit follows a read that it copied.
    assert daily_totals(data, "edits", "edits_blind") == (1, 0)

    # A fork whose original is gone keeps the history.
    shutil.rmtree(original.parent)
    run_analyzer(config, "sync", "--allow-empty")
    assert daily_totals(data, "user_prompts", "input_tokens") == (2, 15)


def open_snapshot(archive: Path) -> Path:
    harness = archive / "hosts" / "example" / "harnesses" / "opencode"
    return harness / "latest" / "opencode.db.gz"


def open_reply(at: int, *parts: dict[str, Any], **extra: Any) -> tuple[Any, list[Any]]:
    data = {
        "role": "assistant",
        "providerID": "openai",
        "modelID": "gpt-5.5",
        "time": {"created": OPEN_MS + at, "completed": OPEN_MS + at + 1},
        "tokens": {
            "input": 10,
            "output": 4,
            "reasoning": 2,
            "cache": {"read": 7, "write": 0},
        },
        **extra,
    }
    return data, list(parts)


def open_prompt(at: int, *parts: dict[str, Any]) -> tuple[Any, list[Any]]:
    return {"role": "user", "time": {"created": OPEN_MS + at}}, list(parts)


def open_text(text: str = "PRIVATE_TEXT", **extra: Any) -> dict[str, Any]:
    return {"type": "text", "text": text, **extra}


def open_call(tool: str, status: str = "completed", **state: Any) -> dict[str, Any]:
    return {"type": "tool", "tool": tool, "state": {"status": status, **state}}


def test_opencode_counts_root_and_child_sessions(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    write_opencode(
        open_snapshot(archive),
        [
            {
                "id": "root",
                "created": OPEN_MS,
                "messages": [
                    open_prompt(1, open_text()),
                    open_prompt(2, open_text(synthetic=True)),
                    open_prompt(3, {"type": "compaction"}),
                    open_reply(
                        4,
                        {"type": "reasoning", "text": "PRIVATE_THOUGHT"},
                        {"type": "reasoning", "text": ""},
                        open_call("read", input={"filePath": "/private/open/a.py"}),
                        open_call(
                            "apply_patch", input={"patchText": "*** Update File: a.py"}
                        ),
                        open_call("edit", input={"filePath": "/private/open/b.py"}),
                        open_call("bash", metadata={"exit": 1}, output="PRIVATE_OUT"),
                        open_call("webfetch", "error", error="PRIVATE_ERROR"),
                        open_call("task", input={"subagent_type": "helper"}),
                        open_call("bash", "running"),
                    ),
                    ("{not-json", []),
                ],
            },
            {
                "id": "child",
                "parent": "root",
                "created": OPEN_MS + 5,
                "messages": [open_prompt(6, open_text()), open_reply(7)],
            },
        ],
    )
    config = config_for(tmp_path, archive, data)

    assert "opencode: malformed_json" in run_analyzer(config, "sync").stderr
    assert indexed(
        data,
        "SELECT session_id, user_prompt_count, assistant_event_count, tool_call_count, tool_result_count, input_tokens, output_tokens, cache_read_tokens, models FROM sessions",
    ) == [("root", 1, 2, 7, 6, 20, 12, 14, '["gpt-5.5"]')]
    assert daily_totals(
        data, "user_prompts", "assistant_turns", "thinking_blocks", "redacted_blocks"
    ) == (1, 2, 2, 1)
    assert daily_totals(
        data, "tool_calls", "reads", "edits", "edits_blind", "bash_calls", "tool_errors"
    ) == (7, 1, 2, 1, 2, 2)
    with sqlite3.connect(data / "sessions.db") as conn:
        dump = "\n".join(conn.iterdump())
    assert "PRIVATE_" not in dump and "/private/" not in dump

    # A blocked call looks like a failed one, so there is no hook rate.
    counters = {
        row[0]
        for row in indexed(
            data, "SELECT counter FROM supported_counters WHERE harness='opencode'"
        )
    }
    assert "thinking_blocks" in counters
    assert not counters & {"hook_blocks", "cache_creation_tokens"}
    report = run_analyzer(config, "report", "--days", "1", "--end-date", "2026-02-03")
    row = next(line for line in report.stdout.splitlines() if line.startswith("Feb 03"))
    assert row.split()[-2:] == ["—", "28.6%"]


def test_opencode_fork_counts_copied_messages_once(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    read = open_call("read", input={"filePath": "/private/open/a.py"})
    edit = open_call("edit", input={"filePath": "/private/open/a.py"})
    unfinished, _ = open_reply(3)
    unfinished = {**unfinished, "time": {"created": OPEN_MS + 3}, "tokens": None}
    write_opencode(
        open_snapshot(archive),
        [
            {
                "id": "a-fork",
                "created": OPEN_MS + 100,
                "messages": [
                    open_prompt(1, open_text()),
                    open_reply(2, read),
                    # Copied before the original had finished it.
                    (unfinished, []),
                    open_prompt(101, open_text()),
                    open_reply(102, edit),
                ],
            },
            {
                "id": "z-original",
                "created": OPEN_MS,
                "messages": [
                    open_prompt(1, open_text()),
                    open_reply(2, read),
                    open_reply(3),
                ],
            },
        ],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")

    assert indexed(
        data,
        "SELECT session_id, user_prompt_count, assistant_event_count, input_tokens, tool_call_count FROM sessions ORDER BY session_id",
    ) == [("a-fork", 1, 1, 10, 1), ("z-original", 1, 2, 20, 1)]
    assert daily_totals(data, "input_tokens", "reads", "edits", "edits_blind") == (
        30,
        1,
        1,
        0,
    )


@pytest.mark.parametrize("damage", ["not gzip", "truncated", "not a database", "gone"])
def test_damaged_opencode_snapshot_keeps_the_previous_index(
    tmp_path, monkeypatch, damage
):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    snapshot = open_snapshot(archive)
    write_gzip_jsonl(copilot_log(archive, "sid"), [copilot_usage(1, inputTokens=1)])
    write_opencode(
        snapshot, [{"id": "root", "created": OPEN_MS, "messages": [open_reply(1)]}]
    )
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    assert daily_totals(data, "input_tokens") == (11,)

    healthy = snapshot.read_bytes()
    if damage == "gone":
        snapshot.unlink()
    else:
        snapshot.write_bytes(
            {
                "not gzip": b"bad",
                "truncated": healthy[: len(healthy) // 2],
                "not a database": gzip.compress(b"bad" * 1000),
            }[damage]
        )
    result = run_analyzer(config, "sync", check=False)
    assert result.returncode == 1
    assert ("missing" if damage == "gone" else "are unreadable") in result.stderr
    assert "keeping the previous index" in result.stderr
    assert daily_totals(data, "input_tokens") == (11,)
    assert list(scratch.iterdir()) == []


def test_opencode_copy_is_private_and_removed_on_termination(tmp_path, monkeypatch):
    analyzer = load_analyzer()
    monkeypatch.setattr(analyzer.tempfile, "tempdir", str(tmp_path))
    snapshot = open_snapshot(tmp_path / "archive")
    write_opencode(snapshot, [])
    modes = []

    def terminate(_source, copy):
        modes.append(os.fstat(copy.fileno()).st_mode & 0o777)
        os.kill(os.getpid(), signal.SIGTERM)

    before = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(analyzer.shutil, "copyfileobj", terminate)
    with pytest.raises(SystemExit):
        analyzer._open_opencode_copy(snapshot)
    assert modes == [0o600]
    assert [path.name for path in tmp_path.iterdir()] == ["archive"]
    assert signal.getsignal(signal.SIGTERM) == before


def test_index_from_before_opencode_support_upgrades_on_sync(tmp_path):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    write_opencode(
        open_snapshot(archive),
        [{"id": "root", "created": OPEN_MS, "messages": [open_reply(1)]}],
        parts_table=False,
    )
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    with sqlite3.connect(data / "sessions.db") as conn:
        for table in ("sessions", "daily_metrics", "supported_counters"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("UPDATE source_files SET records = 0")
        conn.execute("UPDATE harness_coverage SET status = 'unsupported'")

    run_analyzer(config, "report")
    assert run_analyzer(config, "sync").stderr == ""
    assert daily_totals(data, "input_tokens", "assistant_turns") == (10, 1)
    assert ("opencode", "ok") in indexed(
        data, "SELECT harness, status FROM harness_coverage"
    )


@pytest.mark.parametrize("harness", ["copilot", "opencode"])
def test_disabling_copilot_or_opencode_deletes_its_rows(tmp_path, harness):
    archive = tmp_path / "archive"
    data = tmp_path / "data"
    write_gzip_jsonl(copilot_log(archive, "sid"), [copilot_usage(1, inputTokens=1)])
    write_opencode(
        open_snapshot(archive),
        [{"id": "root", "created": OPEN_MS, "messages": [open_reply(1)]}],
    )
    run_analyzer(config_for(tmp_path, archive, data), "sync")
    tables = ("sessions", "daily_metrics", "source_files", "supported_counters")
    for table in tables:
        rows = indexed(data, f"SELECT DISTINCT harness FROM {table}")
        assert (harness,) in rows
    disabled = config_for(tmp_path, archive, data, {harness: {"enabled": False}})
    run_analyzer(disabled, "sync")
    for table in tables:
        rows = indexed(data, f"SELECT DISTINCT harness FROM {table}")
        assert rows and (harness,) not in rows


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("The user doesn't want to proceed with this tool use.", "hook"),
        ("Permission to use Bash with command x has been denied.", "hook"),
        ("Permission for this action was denied by the classifier", "hook"),
        ("Auto-denied: the user does not accept permission prompts", "hook"),
        ("EACCES: permission denied, mkdir", "tool"),
    ],
)
def test_denied_calls_are_not_tool_errors(text, kind):
    assert load_analyzer().classify_error(text) == kind
