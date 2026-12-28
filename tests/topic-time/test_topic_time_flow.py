from __future__ import annotations

import gzip
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOPIC_TIME = ROOT / "topic-time" / "bin" / "topic-time"
ARCHIVE = ROOT / "tests" / "fixtures" / "topic-time-rich"


def write_config(tmp_path: Path) -> Path:
    config = tmp_path / "topic-time.json"
    config.write_text(
        json.dumps(
            {
                "archive_root": str(ARCHIVE),
                "session_analyzer_data": str(tmp_path / "no-session-analyzer-db"),
            }
        ),
        encoding="utf-8",
    )
    return config


def run_topic_time(
    config: Path,
    *args: str,
    temp: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
):
    full_env = None
    if temp is not None or env:
        full_env = {**os.environ, **(env or {})}
        if temp is not None:
            full_env["TMPDIR"] = str(temp)
    return subprocess.run(
        [str(TOPIC_TIME), *args, "--config", str(config)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=check,
        env=full_env,
        timeout=30,
    )


def no_jira_env(tmp_path: Path) -> dict[str, str]:
    """An environment where Jira is unreachable: no `jira` CLI, no credentials."""
    tools = tmp_path / "no-jira-bin"
    tools.mkdir()
    (tools / "python3").symlink_to(sys.executable)
    return {
        "PATH": str(tools),
        "HOME": str(tmp_path / "home"),
        "JIRA_BASE_URL": "",
        "JIRA_EMAIL": "",
        "JIRA_API_TOKEN": "",
    }


def pricing_env(tmp_path: Path, models: dict[str, dict]) -> dict[str, str]:
    """A data home whose aiusage cache holds a synthetic LiteLLM price list."""
    data_home = tmp_path / "priced-share"
    cache = data_home / "aiusage" / "cache" / "litellm_pricing.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        json.dumps({"_fetched_at": "2026-02-01T00:00:00Z", "models": models}),
        encoding="utf-8",
    )
    return {"AI_DEV_TOOLS_DATA_HOME": str(data_home)}


def debug_counts(stderr: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in stderr.splitlines():
        match = re.search(r"topic-time debug: ([a-z_]+)=(\d+)", line)
        if match:
            out[match.group(1)] = int(match.group(2))
    return out


def import_adapters():
    sys.path.insert(0, str(ROOT / "topic-time"))
    from topic_time.adapters import discover_session_descriptors
    from topic_time.adapters.model import ArchiveSafetyError

    return discover_session_descriptors, ArchiveSafetyError


def import_report_module():
    sys.path.insert(0, str(ROOT / "topic-time"))
    import report as topic_report

    return topic_report


def hermetic_tmp(monkeypatch, tmp_path: Path) -> Path:
    """Point temp files (the OpenCode adapter's snapshot copies) at tmp_path."""
    import tempfile

    temp = tmp_path / "tmp"
    temp.mkdir(exist_ok=True)
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    return temp


def opencode_snapshot_path(archive: Path, host: str = "example-host") -> Path:
    return (
        archive
        / "hosts"
        / host
        / "harnesses"
        / "opencode"
        / "latest"
        / "opencode.db.gz"
    )


def write_archive_config(
    tmp_path: Path, archive_root: Path, harnesses: dict[str, Any] | None = None
) -> Path:
    config = tmp_path / "topic-time.json"
    body: dict[str, Any] = {
        "archive_root": str(archive_root),
        "session_analyzer_data": str(tmp_path / "no-session-analyzer-db"),
    }
    if harnesses is not None:
        body["harnesses"] = harnesses
    config.write_text(json.dumps(body), encoding="utf-8")
    return config


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def pi_rows(
    sid: str,
    keyword: str = "pricing",
    *,
    cwd: str = "/synthetic/pi",
    parent_session: str | None = None,
) -> list[dict[str, Any]]:
    header: dict[str, Any] = {
        "type": "session",
        "version": 3,
        "id": sid,
        "timestamp": "2026-02-03T10:00:00Z",
        "cwd": cwd,
    }
    if parent_session:
        header["parentSession"] = parent_session
    return [
        header,
        {
            "type": "session_info",
            "id": "info001",
            "parentId": None,
            "timestamp": "2026-02-03T10:00:05Z",
            "name": f"{keyword} session focus",
        },
        {
            "type": "message",
            "id": "user001",
            "parentId": None,
            "timestamp": "2026-02-03T10:00:10Z",
            "message": {"role": "user", "content": f"{keyword} migration plan"},
        },
        {
            "type": "message",
            "id": "assist1",
            "parentId": "user001",
            "timestamp": "2026-02-03T10:02:10Z",
            "message": {
                "role": "assistant",
                "provider": "openai",
                "model": "gpt-5",
                "content": [{"type": "text", "text": f"{keyword} migration analysis"}],
                "usage": {
                    "input": 100,
                    "output": 50,
                    "cacheRead": 0,
                    "cacheWrite": 0,
                    "totalTokens": 150,
                    "cost": {"total": 0.01},
                },
            },
        },
        {
            "type": "message",
            "id": "assist2",
            "parentId": "assist1",
            "timestamp": "2026-02-03T10:03:10Z",
            "message": {
                "role": "assistant",
                "provider": "openai-codex",
                "model": "gpt-5.5-fast",
                "content": [
                    {
                        "type": "toolCall",
                        "name": "Bash",
                        "arguments": {"command": f"echo {keyword}"},
                    }
                ],
                "usage": {
                    "input": 200,
                    "output": 50,
                    "cacheRead": 10,
                    "cacheWrite": 0,
                    "totalTokens": 260,
                },
            },
        },
        {
            "type": "message",
            "id": "tool001",
            "parentId": "assist2",
            "timestamp": "2026-02-03T10:06:10Z",
            "message": {
                "role": "toolResult",
                "toolName": "Bash",
                "content": [{"type": "text", "text": f"{keyword} result ok"}],
                "isError": False,
            },
        },
    ]


def write_pi_session(
    archive_root: Path,
    host: str,
    session_dir: str,
    sid: str,
    rows: list[dict[str, Any]],
) -> None:
    write_jsonl(
        archive_root
        / "hosts"
        / host
        / "harnesses"
        / "pi"
        / "sessions"
        / session_dir
        / f"{sid}.jsonl",
        rows,
    )


def write_claude_session(
    archive_root: Path, host: str, slug: str, sid: str, keyword: str
) -> None:
    write_jsonl(
        archive_root / "hosts" / host / "projects" / slug / f"{sid}.jsonl",
        [
            {
                "type": "user",
                "timestamp": "2026-02-03T09:00:00Z",
                "message": {"content": f"{keyword} claude prompt"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-02-03T09:02:00Z",
                "message": {
                    "content": [{"type": "text", "text": f"{keyword} claude response"}],
                    "model": "gpt-5",
                    "usage": {"input_tokens": 10, "output_tokens": 10},
                },
            },
        ],
    )


def test_descriptor_discovery_identity_authority_and_containment(tmp_path, monkeypatch):
    hermetic_tmp(monkeypatch, tmp_path)
    discover_session_descriptors, archive_safety_error = import_adapters()
    archive = tmp_path / "archive"
    write_claude_session(
        archive, "example-host", "-synthetic-claude", "claude-sid", "needle"
    )
    write_pi_session(
        archive,
        "example-host",
        "opaque-pi-dir",
        "pi-sid",
        pi_rows("pi-sid", "needle", cwd="/synthetic/pi"),
    )
    # An unreadable OpenCode snapshot yields no sessions, not an error.
    unreadable = opencode_snapshot_path(archive)
    unreadable.parent.mkdir(parents=True, exist_ok=True)
    unreadable.write_bytes(b"synthetic placeholder")

    descriptors = discover_session_descriptors(archive, debug=True)

    identities = [(d.host, d.harness, d.sid) for d in descriptors]
    assert identities == [
        ("example-host", "claude-code", "claude-sid"),
        ("example-host", "pi", "pi-sid"),
    ]
    claude_desc = next(d for d in descriptors if d.harness == "claude-code")
    assert claude_desc.cwd_authoritative is True
    assert claude_desc.start_ts_authoritative is False
    pi_desc = next(d for d in descriptors if d.harness == "pi")
    assert pi_desc.cwd_slug == "opaque-pi-dir"
    assert pi_desc.cwd == "/synthetic/pi"
    assert pi_desc.cwd_authoritative is True
    assert pi_desc.start_ts_authoritative is True
    assert pi_desc.start_ts is not None

    outside = tmp_path / "outside.jsonl"
    write_jsonl(outside, [{"type": "user"}])
    unsafe = archive / "hosts" / "example-host" / "projects" / "unsafe" / "bad.jsonl"
    unsafe.parent.mkdir(parents=True, exist_ok=True)
    unsafe.symlink_to(outside)

    try:
        discover_session_descriptors(archive)
    except archive_safety_error as exc:
        assert "unsafe symlinked" in str(exc)
        assert str(outside) not in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected symlinked archive file to fail containment")


def test_sid_scoped_commands_parse_only_matching_descriptors(tmp_path):
    archive = tmp_path / "archive"
    for index in range(30):
        write_claude_session(
            archive,
            "example-host-a",
            "synthetic-project",
            f"noise-{index:02d}",
            "noise",
        )
    write_claude_session(
        archive, "example-host-a", "synthetic-project", "target", "needle"
    )
    write_claude_session(
        archive, "example-host-b", "synthetic-project", "target", "needle"
    )
    config = write_archive_config(tmp_path, archive)

    shown = run_topic_time(
        config, "show", "target", "--host", "example-host-a", "--debug"
    )
    show_json = json.loads(shown.stdout)
    show_counts = debug_counts(shown.stderr)
    assert show_json["sid"] == "target"
    assert show_json["host"] == "example-host-a"
    assert show_counts["descriptors_discovered"] == 32
    assert show_counts["sessions_parsed"] == 1
    assert show_counts["files_opened"] == 1

    timed = run_topic_time(config, "time", "target", "--debug")
    time_json = json.loads(timed.stdout)
    time_counts = debug_counts(timed.stderr)
    assert {row["host"] for row in time_json["per_session"]} == {
        "example-host-a",
        "example-host-b",
    }
    assert time_counts["descriptors_discovered"] == 32
    assert time_counts["sessions_parsed"] == 2
    assert time_counts["files_opened"] == 2


def test_streaming_candidates_and_report_skip_authoritative_descriptors(tmp_path):
    archive = tmp_path / "archive"
    old_rows = [
        {
            "type": "session",
            "id": "old-template",
            "timestamp": "2026-01-01T00:00:00Z",
            "cwd": "/synthetic/pi",
        },
        {
            "type": "message",
            "timestamp": "2026-01-01T00:00:01Z",
            "message": {"role": "user", "content": "needle should be skipped"},
        },
    ]
    for index in range(25):
        rows = [dict(row) for row in old_rows]
        rows[0]["id"] = f"old-{index:02d}"
        write_pi_session(
            archive, "example-host", f"old-dir-{index:02d}", f"old-{index:02d}", rows
        )
    write_pi_session(
        archive,
        "example-host",
        "new-dir",
        "new-topic",
        pi_rows("new-topic", "needle", cwd="/synthetic/pi"),
    )
    write_pi_session(
        archive,
        "example-host",
        "no-cwd-dir",
        "no-cwd-topic",
        [
            {
                "type": "session",
                "id": "no-cwd-topic",
                "timestamp": "2026-02-03T10:00:00Z",
            },
            {
                "type": "message",
                "timestamp": "2026-02-03T10:00:01Z",
                "message": {"role": "user", "content": "needle no cwd"},
            },
        ],
    )
    config = write_archive_config(tmp_path, archive)

    candidates = run_topic_time(
        config,
        "candidates",
        "--keywords",
        "needle",
        "--since",
        "2026-02-01",
        "--cwd-match",
        "/synthetic/*",
        "--debug",
    )
    rows = json.loads(candidates.stdout)
    counts = debug_counts(candidates.stderr)
    assert [row["sid"] for row in rows] == ["new-topic"]
    assert counts["descriptors_discovered"] == 27
    assert counts["sessions_skipped_descriptor"] == 25
    assert counts["sessions_parsed"] == 2
    assert counts["files_opened"] == 29

    wildcard = run_topic_time(
        config,
        "candidates",
        "--keywords",
        "needle",
        "--since",
        "2026-02-01",
        "--cwd-match",
        "*",
        "--debug",
    )
    wildcard_rows = json.loads(wildcard.stdout)
    assert {row["sid"] for row in wildcard_rows} == {"new-topic", "no-cwd-topic"}

    report_result = run_topic_time(
        config,
        "report",
        "--keywords",
        "needle",
        "--since",
        "2026-02-01",
        "--cwd-match",
        "/synthetic/*",
        "--json",
        "--debug",
    )
    report = json.loads(report_result.stdout)
    report_counts = debug_counts(report_result.stderr)
    assert report["kept"] == 1
    assert report["per_session"][0]["sid"] == "new-topic"
    assert report_counts["sessions_parsed"] == 2
    assert report_counts["files_opened"] == 29


def test_candidates_use_archive_only_and_keep_host_session_identity(tmp_path):
    config = write_config(tmp_path)

    result = run_topic_time(config, "candidates", "--keywords", "pricing,migration")
    rows = json.loads(result.stdout)

    same_session_rows = [row for row in rows if row["sid"] == "same-session"]
    assert {row["host"] for row in same_session_rows} == {
        "example-host-a",
        "example-host-b",
    }
    assert {row["sid"] for row in rows} >= {"same-session", "unique-topic"}


def test_report_uses_sessions_db_and_keeps_same_sid_hosts_distinct(tmp_path):
    data_dir = tmp_path / "session-analyzer-data"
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
    conn.executemany(
        "INSERT INTO sessions(session_id, host, cwd, project, started_at, ended_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "same-session",
                "example-host-a",
                "/db/host-a",
                "synthetic",
                "2026-02-01T10:00:00Z",
                "2026-02-01T10:01:00Z",
                "2026-02-01T10:01:00Z",
            ),
            (
                "same-session",
                "example-host-b",
                "/db/host-b",
                "synthetic",
                "2026-02-02T12:00:00Z",
                "2026-02-02T12:01:00Z",
                "2026-02-02T12:01:00Z",
            ),
        ],
    )
    conn.commit()
    conn.close()
    config = tmp_path / "topic-time.json"
    config.write_text(
        json.dumps(
            {"archive_root": str(ARCHIVE), "session_analyzer_data": str(data_dir)}
        ),
        encoding="utf-8",
    )

    result = run_topic_time(config, "report", "--keywords", "pricing", "--json")
    report = json.loads(result.stdout)

    rows = {
        row["host"]: row
        for row in report["per_session"]
        if row["sid"] == "same-session"
    }
    assert rows["example-host-a"]["cwd"] == "/db/host-a"
    assert rows["example-host-b"]["cwd"] == "/db/host-b"

    shown = json.loads(
        run_topic_time(
            config, "show", "same-session", "--host", "example-host-a"
        ).stdout
    )
    assert shown["cwd"] == "/db/host-a"
    assert shown["started_at"] == "2026-02-01T10:00:00Z"


def test_harness_aware_sessions_db_keeps_same_sid_harnesses_distinct(tmp_path):
    data_dir = tmp_path / "session-analyzer-data"
    data_dir.mkdir()
    conn = sqlite3.connect(data_dir / "sessions.db")
    conn.execute(
        """
        CREATE TABLE sessions (
          session_id TEXT NOT NULL,
          host TEXT NOT NULL,
          harness TEXT NOT NULL,
          cwd TEXT,
          project TEXT NOT NULL,
          started_at TEXT,
          ended_at TEXT,
          event_count INTEGER DEFAULT 0,
          text_event_count INTEGER DEFAULT 0,
          updated_at TEXT,
          PRIMARY KEY (host, harness, session_id)
        )
        """
    )
    conn.executemany(
        "INSERT INTO sessions(session_id, host, harness, cwd, project, started_at, ended_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "same-session",
                "example-host-a",
                "claude-code",
                "/db/claude",
                "synthetic",
                "2026-02-01T10:00:00Z",
                "2026-02-01T10:01:00Z",
                "2026-02-01T10:01:00Z",
            ),
            (
                "same-session",
                "example-host-a",
                "pi",
                "/db/pi-should-not-overwrite",
                "synthetic",
                "2026-02-01T11:00:00Z",
                "2026-02-01T11:01:00Z",
                "2026-02-01T11:01:00Z",
            ),
        ],
    )
    conn.commit()
    conn.close()
    config = tmp_path / "topic-time.json"
    config.write_text(
        json.dumps(
            {"archive_root": str(ARCHIVE), "session_analyzer_data": str(data_dir)}
        ),
        encoding="utf-8",
    )

    result = run_topic_time(config, "report", "--keywords", "pricing", "--json")
    report = json.loads(result.stdout)

    row = next(
        row
        for row in report["per_session"]
        if row["sid"] == "same-session" and row["host"] == "example-host-a"
    )
    assert row["cwd"] == "/db/claude"


def test_redacted_session_db_cwd_falls_back_to_archive_slug(tmp_path):
    archive = tmp_path / "archive"
    write_jsonl(
        archive
        / "hosts"
        / "example-host"
        / "projects"
        / "redacted-keyword"
        / "sid-1.jsonl",
        [
            {
                "type": "user",
                "timestamp": "2026-02-03T09:00:00Z",
                "message": {"content": "ordinary prompt"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-02-03T09:02:00Z",
                "message": {"content": [{"type": "text", "text": "ordinary response"}]},
            },
        ],
    )
    data_dir = tmp_path / "session-analyzer-data"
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
          updated_at TEXT,
          PRIMARY KEY (host, session_id)
        )
        """
    )
    conn.execute(
        "INSERT INTO sessions(session_id, host, cwd, project, started_at, ended_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "sid-1",
            "example-host",
            "cwd:sha256:abc123",
            "synthetic",
            "2026-02-03T09:00:00Z",
            "2026-02-03T09:02:00Z",
            "2026-02-03T09:02:00Z",
        ),
    )
    conn.commit()
    conn.close()
    config = tmp_path / "topic-time.json"
    config.write_text(
        json.dumps(
            {"archive_root": str(archive), "session_analyzer_data": str(data_dir)}
        ),
        encoding="utf-8",
    )

    rows = json.loads(
        run_topic_time(config, "candidates", "--keywords", "keyword").stdout
    )

    assert len(rows) == 1
    assert rows[0]["cwd"] == "redacted/keyword"
    assert rows[0]["hits"][0]["where"] == "cwd"


def test_report_totals_per_day_and_incidental_exclusion_from_archive_only(tmp_path):
    config = write_config(tmp_path)

    result = run_topic_time(
        config,
        "report",
        "--keywords",
        "pricing,migration",
        "--density-threshold",
        "0.5",
        "--json",
    )
    report = json.loads(result.stdout)

    assert report["kept"] == 3
    assert report["incidental_excluded"] == 1
    incidental = next(
        row for row in report["per_session"] if row["confidence"] == "incidental"
    )
    candidates = json.loads(
        run_topic_time(config, "candidates", "--keywords", "pricing,migration").stdout
    )
    candidate = next(
        row
        for row in candidates
        if (row["host"], row["sid"]) == (incidental["host"], incidental["sid"])
    )
    assert incidental["session_totals"]["active_min"] == candidate["active_min"] > 0
    assert report["total_active_min"] == 4
    assert report["per_day_active"] == {"2026-02-01": 1, "2026-02-02": 3}
    same_session_hosts = {
        row["host"] for row in report["per_session"] if row["sid"] == "same-session"
    }
    assert same_session_hosts == {"example-host-a", "example-host-b"}


def test_ticket_report_emits_parent_unique_rollup_with_jira_metadata(
    tmp_path, monkeypatch
):
    archive = tmp_path / "archive"
    parent = "DEMO-1"
    child_a = "DEMO-2"
    child_b = "DEMO-3"
    write_claude_session(
        archive,
        "example-host",
        "synthetic-project",
        "parent-rollup",
        f"{child_a} {child_b}",
    )
    topic_report = import_report_module()
    topic_report.set_archive_root(archive)
    topic_report.set_session_data_dir(tmp_path / "no-session-analyzer-db")
    topic_report.configure_harnesses({})
    monkeypatch.setattr(
        topic_report,
        "_read_jira_config",
        lambda: ("https://jira.example.invalid", "person@example.invalid"),
    )
    monkeypatch.setattr(topic_report, "_read_jira_token", lambda: "token")
    monkeypatch.setattr(topic_report, "_jira_basic_auth_header", lambda *_args: "auth")
    monkeypatch.setattr(
        topic_report, "expand_jira_parents", lambda keys, _parents: list(keys)
    )
    monkeypatch.setattr(
        topic_report,
        "fetch_jira_metadata",
        lambda *_args: {
            parent: {"summary": "Synthetic parent", "worklog_truncated": False},
            child_a: {"parent": parent, "worklog_truncated": False},
            child_b: {"parent": parent, "worklog_truncated": False},
        },
    )

    report = topic_report.run_report([parent, child_a, child_b], None, None, jira=True)

    assert report["kept"] == 1
    assert report["per_keyword_unique"][0]["keyword"] == parent
    assert report["per_keyword_unique"][0]["active_min"] == 0
    assert report["per_parent_unique"] == [
        {
            "parent_key": parent,
            "claude_reported_min": sum(
                row["claude_reported_min"] for row in report["per_keyword_unique"]
            ),
            "active_min": sum(
                row["active_min"] for row in report["per_keyword_unique"]
            ),
            "api_min": sum(row["api_min"] for row in report["per_keyword_unique"]),
            "wall_min": sum(row["wall_min"] for row in report["per_keyword_unique"]),
            "cost_usd": round(
                sum(row["cost_usd"] for row in report["per_keyword_unique"]), 4
            ),
            "cost_unpriced": any(
                row["cost_unpriced"] for row in report["per_keyword_unique"]
            ),
        }
    ]


def test_jira_is_off_by_default_so_ticket_shaped_words_stay_free_text(
    tmp_path, monkeypatch
):
    archive = tmp_path / "archive"
    write_claude_session(
        archive, "example-host", "synthetic-project", "gpt-words", "GPT-5 notes"
    )
    topic_report = import_report_module()
    topic_report.set_archive_root(archive)
    topic_report.set_session_data_dir(tmp_path / "no-session-analyzer-db")
    topic_report.configure_harnesses({})

    def no_jira(*_args, **_kwargs):
        raise AssertionError("Jira must not be called without --jira")

    for name in ("expand_jira_parents", "fetch_jira_metadata", "_read_jira_config"):
        monkeypatch.setattr(topic_report, name, no_jira)

    report = topic_report.run_report(["gpt-5"], None, None)

    assert report["kept"] == 1
    assert report["jira_metadata"] == {}
    assert "per_keyword_unique" not in report


def test_jira_config_key_opts_in_and_flag_overrides(tmp_path):
    archive = tmp_path / "archive"
    write_claude_session(
        archive, "example-host", "synthetic-project", "demo-ticket", "DEMO-1 work"
    )
    config = tmp_path / "topic-time.json"
    config.write_text(
        json.dumps(
            {
                "archive_root": str(archive),
                "session_analyzer_data": str(tmp_path / "no-db"),
                "jira": {"expand": True},
            }
        ),
        encoding="utf-8",
    )
    # No jira CLI and no credentials: Jira on only adds stderr notes.
    env = no_jira_env(tmp_path)
    on = run_topic_time(config, "report", "--keywords", "DEMO-1", "--json", env=env)
    assert "per_keyword_unique" in json.loads(on.stdout)
    assert "Jira" in on.stderr

    off = run_topic_time(
        config, "report", "--keywords", "DEMO-1", "--json", "--no-jira", env=env
    )
    assert "per_keyword_unique" not in json.loads(off.stdout)
    assert "Jira" not in off.stderr

    config.write_text(json.dumps({"jira": {"expand": "yes"}}), encoding="utf-8")
    bad = run_topic_time(config, "report", "--keywords", "DEMO-1", check=False)
    assert bad.returncode == 2
    assert "'jira.expand' must be a boolean" in bad.stderr


def test_report_defaults_to_markdown_when_captured(tmp_path):
    config = write_config(tmp_path)

    result = run_topic_time(config, "report", "--keywords", "pricing")

    assert "Window:" in result.stdout
    assert "Total (in-window)" in result.stdout
    assert "Assistant(A)" in result.stdout
    assert "First prompt" not in result.stdout


def test_time_reports_missing_and_keeps_same_sid_hosts_distinct(tmp_path):
    config = write_config(tmp_path)

    result = run_topic_time(config, "time", "same-session", "missing-one")
    report = json.loads(result.stdout)

    assert report["missing"] == ["missing-one"]
    assert {row["host"] for row in report["per_session"]} == {
        "example-host-a",
        "example-host-b",
    }
    assert report["total_active_min"] == 2
    assert "not found in archive" in result.stderr


def test_show_samples_public_safe_prompt_and_reports_ambiguous_sid(tmp_path):
    config = write_config(tmp_path)

    unique = json.loads(run_topic_time(config, "show", "unique-topic").stdout)
    assert unique.get("missing") is not True
    assert unique["host"] == "example-host-a"
    assert unique["samples"] == [
        {"ts": "2026-02-02T11:00:00Z", "text": "pricing migration final validation"}
    ]

    ambiguous = json.loads(run_topic_time(config, "show", "same-session").stdout)
    assert ambiguous["ambiguous"] is True
    assert ambiguous["matches"] == ["example-host-a", "example-host-b"]


def test_pi_sessions_are_included_by_default_with_usage_and_tools(tmp_path):
    archive = tmp_path / "archive"
    write_pi_session(
        archive, "example-host", "pi-session-dir", "pi-topic", pi_rows("pi-topic")
    )
    config = write_archive_config(tmp_path, archive)

    result = run_topic_time(
        config,
        "report",
        "--keywords",
        "pricing",
        "--json",
        env={"AI_DEV_TOOLS_DATA_HOME": str(tmp_path / "empty-data")},
    )
    report = json.loads(result.stdout)

    assert report["kept"] == 1
    row = report["per_session"][0]
    assert row["harness"] == "pi"
    assert row["cwd"] == "/synthetic/pi"
    assert row["tokens"] == {
        "input": 300,
        "output": 100,
        "cache_creation": 0,
        "cache_read": 10,
    }
    assert row["providers"] == ["openai", "openai-codex"]
    assert row["models"] == ["gpt-5", "gpt-5.5-fast"]
    # No price list: Pi's own cost for the first reply is known, the
    # gpt-5.5-fast reply is not, so the session is a lower bound.
    assert row["cost_usd"] == 0.01
    assert row["cost_unpriced"] is True
    assert report["total_cost_unpriced"] is True
    assert "no LiteLLM price list" in report["pricing_notice"]
    assert {hit["where"] for hit in row["hits"]} >= {
        "prompt",
        "assistant",
        "tool_use",
        "tool_result",
        "session_name",
    }


def test_pi_adapter_reads_gzipped_archive_files(tmp_path):
    archive = tmp_path / "archive"
    path = (
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "pi"
        / "sessions"
        / "pi-session-dir"
        / "pi-topic.jsonl.gz"
    )
    path.parent.mkdir(parents=True)
    payload = "".join(json.dumps(row) + "\n" for row in pi_rows("pi-topic"))
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write(payload)
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "pricing", "--json").stdout
    )

    assert report["kept"] == 1
    assert report["per_session"][0]["harness"] == "pi"


def test_pi_parallel_ask_user_question_wait_is_not_active_time(tmp_path):
    archive = tmp_path / "archive"
    rows = [
        {
            "type": "session",
            "version": 3,
            "id": "pi-ask-user",
            "timestamp": "2026-02-03T10:00:00Z",
            "cwd": "/synthetic/pi",
        },
        {
            "type": "message",
            "id": "user001",
            "parentId": None,
            "timestamp": "2026-02-03T10:00:00Z",
            "message": {"role": "user", "content": "askwait start"},
        },
        {
            "type": "message",
            "id": "assist1",
            "parentId": "user001",
            "timestamp": "2026-02-03T10:01:00Z",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "toolCall", "name": "Bash", "arguments": {"cmd": "true"}},
                    {"type": "toolCall", "name": "AskUserQuestion", "arguments": {}},
                ],
            },
        },
        {
            "type": "message",
            "id": "tool001",
            "parentId": "assist1",
            "timestamp": "2026-02-03T10:30:00Z",
            "message": {
                "role": "toolResult",
                "toolName": "AskUserQuestion",
                "content": [{"type": "text", "text": "askwait answer"}],
            },
        },
    ]
    write_pi_session(archive, "example-host", "pi-session-dir", "pi-ask-user", rows)
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "askwait", "--json").stdout
    )

    assert report["kept"] == 1
    assert report["per_session"][0]["active_min"] == 1


def test_pi_bash_execution_and_small_token_costs_are_counted(tmp_path):
    archive = tmp_path / "archive"
    rows: list[dict[str, Any]] = [
        {
            "type": "session",
            "version": 3,
            "id": "pi-bash",
            "timestamp": "2026-02-03T10:00:00Z",
            "cwd": "/synthetic/pi",
        },
        {
            "type": "message",
            "id": "bash001",
            "parentId": None,
            "timestamp": "2026-02-03T10:01:00Z",
            "message": {
                "role": "bashExecution",
                "command": "printf bashneedle",
                "output": "bashneedle first output",
                "exitCode": 0,
                "cancelled": False,
                "truncated": False,
            },
        },
    ]
    parent = "bash001"
    for index in range(10):
        rows.append(
            {
                "type": "message",
                "id": f"tiny{index:02d}",
                "parentId": parent,
                "timestamp": f"2026-02-03T10:{index + 2:02d}:00Z",
                "message": {
                    "role": "assistant",
                    "provider": "openai",
                    "model": "gpt-5",
                    "content": [{"type": "text", "text": "bashneedle tiny cost"}],
                    "usage": {"input": 1, "output": 1, "cacheRead": 0, "cacheWrite": 0},
                },
            }
        )
        parent = f"tiny{index:02d}"
    write_pi_session(archive, "example-host", "pi-session-dir", "pi-bash", rows)
    config = write_archive_config(tmp_path, archive)
    env = pricing_env(
        tmp_path,
        {"gpt-5": {"input_cost_per_token": 1e-5, "output_cost_per_token": 1e-5}},
    )

    report = json.loads(
        run_topic_time(
            config, "report", "--keywords", "bashneedle", "--json", env=env
        ).stdout
    )

    assert report["kept"] == 1
    assert any(
        hit["where"] == "tool_result" for hit in report["per_session"][0]["hits"]
    )
    assert report["per_session"][0]["cost_usd"] > 0
    assert report["per_session"][0]["cost_unpriced"] is False
    assert report["pricing_notice"] is None


def test_pi_adapter_can_be_disabled_privately(tmp_path):
    archive = tmp_path / "archive"
    write_pi_session(
        archive, "example-host", "pi-session-dir", "pi-topic", pi_rows("pi-topic")
    )
    config = write_archive_config(tmp_path, archive, {"pi": {"enabled": False}})

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "pricing", "--json").stdout
    )

    assert report["kept"] == 0
    assert report["per_session"] == []

    all_disabled = write_archive_config(
        tmp_path,
        archive,
        {"claude-code": {"enabled": False}, "pi": {"enabled": False}},
    )
    report = json.loads(
        run_topic_time(all_disabled, "report", "--keywords", "pricing", "--json").stdout
    )
    assert report["kept"] == 0
    assert report["per_session"] == []


def test_topic_time_rejects_unknown_harness_config(tmp_path):
    archive = tmp_path / "archive"
    write_pi_session(
        archive, "example-host", "pi-session-dir", "pi-topic", pi_rows("pi-topic")
    )
    config = write_archive_config(tmp_path, archive, {"pie": {"enabled": False}})

    result = subprocess.run(
        [
            str(TOPIC_TIME),
            "report",
            "--keywords",
            "pricing",
            "--json",
            "--config",
            str(config),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 2
    assert "unsupported harness" in result.stderr


def test_pi_opaque_session_dir_does_not_become_cwd_match(tmp_path):
    archive = tmp_path / "archive"
    rows = pi_rows("pi-no-cwd")
    rows[0].pop("cwd")
    for row in rows[1:]:
        message = row.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            message["content"] = "ordinary text"
    write_pi_session(archive, "example-host", "opaque-keyword-dir", "pi-no-cwd", rows)
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(
            config, "report", "--keywords", "opaque-keyword", "--json"
        ).stdout
    )

    assert report["kept"] == 0
    assert report["per_session"] == []


def test_pi_session_name_only_match_remains_incidental(tmp_path):
    archive = tmp_path / "archive"
    rows = [
        {
            "type": "session",
            "version": 3,
            "id": "pi-name-only",
            "timestamp": "2026-02-03T10:00:00Z",
            "cwd": "/synthetic/pi",
        },
        {
            "type": "session_info",
            "id": "info001",
            "parentId": None,
            "timestamp": "2026-02-03T10:00:05Z",
            "name": "nameonlytopic planning",
        },
    ]
    for index in range(40):
        rows.append(
            {
                "type": "message",
                "id": f"ordinary{index:02d}",
                "parentId": "info001",
                "timestamp": f"2026-02-03T10:{index + 1:02d}:00Z",
                "message": {"role": "user", "content": f"ordinary follow up {index}"},
            }
        )
    write_pi_session(archive, "example-host", "pi-session-dir", "pi-name-only", rows)
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "nameonlytopic", "--json").stdout
    )

    assert report["kept"] == 0
    assert report["incidental_excluded"] == 1
    assert report["per_session"][0]["confidence"] == "incidental"


def test_pi_session_name_only_high_density_stays_incidental(tmp_path):
    archive = tmp_path / "archive"
    rows = [
        {
            "type": "session",
            "version": 3,
            "id": "pi-name-high-density",
            "timestamp": "2026-02-03T10:00:00Z",
            "cwd": "/synthetic/pi",
        },
        {
            "type": "session_info",
            "id": "info001",
            "parentId": None,
            "timestamp": "2026-02-03T10:00:05Z",
            "name": "titleonlytopic planning",
        },
        {
            "type": "message",
            "id": "ordinary01",
            "parentId": "info001",
            "timestamp": "2026-02-03T10:01:00Z",
            "message": {"role": "assistant", "content": "unrelated follow up"},
        },
    ]
    write_pi_session(
        archive, "example-host", "pi-session-dir", "pi-name-high-density", rows
    )
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(
            config, "report", "--keywords", "titleonlytopic", "--json"
        ).stdout
    )

    assert report["kept"] == 0
    assert report["incidental_excluded"] == 1
    assert report["per_session"][0]["active_min"] == 0
    assert report["per_session"][0]["confidence"] == "incidental"


def test_pi_fork_skips_copied_and_undated_history(tmp_path):
    archive = tmp_path / "archive"
    rows = [
        {
            "type": "session",
            "version": 3,
            "id": "pi-fork",
            "timestamp": "2026-02-03T11:00:00Z",
            "cwd": "/synthetic/pi",
            "parentSession": {"id": "parent-session"},
        },
        {
            "type": "message",
            "id": "old001",
            "parentId": None,
            "timestamp": "2026-02-03T10:59:59Z",
            "message": {"role": "user", "content": "copiedhistory old work"},
        },
        {
            "type": "message",
            "id": "oldast",
            "parentId": "old001",
            "timestamp": "2026-02-03T10:59:59Z",
            "message": {
                "role": "assistant",
                "provider": "openai",
                "model": "gpt-5",
                "content": [{"type": "text", "text": "copiedhistory costly copy"}],
                "usage": {"input": 999, "output": 999, "cacheRead": 0, "cacheWrite": 0},
            },
        },
        {
            "type": "message",
            "id": "equal01",
            "parentId": "old001",
            "timestamp": "2026-02-03T11:00:00Z",
            "message": {"role": "user", "content": "copiedhistory equal work"},
        },
        {
            "type": "message",
            "id": "undated",
            "parentId": "equal01",
            "message": {"role": "user", "content": "forklive undated copied work"},
        },
        {
            "type": "message",
            "id": "new001",
            "parentId": "undated",
            "timestamp": "2026-02-03T11:01:00Z",
            "message": {"role": "user", "content": "forklive new work"},
        },
        {
            "type": "message",
            "id": "new002",
            "parentId": "new001",
            "timestamp": "2026-02-03T11:03:00Z",
            "message": {
                "role": "assistant",
                "provider": "openai",
                "model": "gpt-5",
                "content": [{"type": "text", "text": "forklive assistant work"}],
                "usage": {"input": 10, "output": 10, "cacheRead": 0, "cacheWrite": 0},
            },
        },
    ]
    write_pi_session(archive, "example-host", "pi-session-dir", "pi-fork", rows)
    config = write_archive_config(tmp_path, archive)

    copied = json.loads(
        run_topic_time(config, "report", "--keywords", "copiedhistory", "--json").stdout
    )
    new_work = json.loads(
        run_topic_time(config, "report", "--keywords", "forklive", "--json").stdout
    )

    assert copied["kept"] == 0
    assert copied["per_session"] == []
    assert new_work["kept"] == 1
    assert new_work["per_session"][0]["active_min"] == 2
    assert new_work["per_session"][0]["tokens"]["input"] == 10
    assert new_work["per_session"][0]["tokens"]["output"] == 10


def test_pi_invalid_fork_header_timestamp_fails_closed(tmp_path):
    archive = tmp_path / "archive"
    rows = [
        {
            "type": "session",
            "version": 3,
            "id": "pi-bad-fork",
            "timestamp": "not-a-time",
            "cwd": "/synthetic/pi",
            "parentSession": "/synthetic/parent.jsonl",
        },
        {
            "type": "message",
            "id": "copy001",
            "parentId": None,
            "timestamp": "2026-02-03T11:01:00Z",
            "message": {"role": "user", "content": "copiedbad should stay hidden"},
        },
    ]
    write_pi_session(archive, "example-host", "pi-session-dir", "pi-bad-fork", rows)
    config = write_archive_config(tmp_path, archive)

    result = run_topic_time(
        config, "report", "--keywords", "copiedbad", "--json", "--debug"
    )
    report = json.loads(result.stdout)

    assert report["kept"] == 0
    assert report["per_session"] == []
    assert "skipped_fork_entry_unknown_boundary" in result.stderr


def test_pi_in_place_branch_entries_remain_eligible(tmp_path):
    archive = tmp_path / "archive"
    rows = [
        {
            "type": "session",
            "version": 3,
            "id": "pi-branch",
            "timestamp": "2026-02-03T10:00:00Z",
            "cwd": "/synthetic/pi",
        },
        {
            "type": "message",
            "id": "root001",
            "parentId": None,
            "timestamp": "2026-02-03T10:01:00Z",
            "message": {"role": "user", "content": "branchlive first path"},
        },
        {
            "type": "message",
            "id": "alt0001",
            "parentId": "root001",
            "timestamp": "2026-02-03T10:03:00Z",
            "message": {
                "role": "assistant",
                "provider": "openai",
                "model": "gpt-5",
                "content": [{"type": "text", "text": "branchlive alternate path"}],
                "usage": {"input": 10, "output": 10, "cacheRead": 0, "cacheWrite": 0},
            },
        },
    ]
    write_pi_session(archive, "example-host", "pi-session-dir", "pi-branch", rows)
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "branchlive", "--json").stdout
    )

    assert report["kept"] == 1
    assert report["per_session"][0]["active_min"] == 2


def test_mixed_harness_identity_and_markdown_source_visibility(tmp_path):
    archive = tmp_path / "archive"
    write_claude_session(
        archive, "example-host", "project-alpha", "same-session", "pricing"
    )
    write_pi_session(
        archive,
        "example-host",
        "pi-session-dir",
        "same-session",
        pi_rows("same-session"),
    )
    (archive / "hosts" / "example-host" / "harnesses" / "future-harness").mkdir(
        parents=True
    )
    config = write_archive_config(tmp_path, archive)

    result = run_topic_time(config, "report", "--keywords", "pricing", "--json")
    report = json.loads(result.stdout)
    same_sid_rows = [
        row for row in report["per_session"] if row["sid"] == "same-session"
    ]
    assert {row["harness"] for row in same_sid_rows} == {"claude-code", "pi"}

    ambiguous = json.loads(
        run_topic_time(config, "show", "same-session", "--host", "example-host").stdout
    )
    assert ambiguous["ambiguous"] is True
    assert ambiguous["matches"] == ["example-host/claude-code", "example-host/pi"]
    shown = json.loads(
        run_topic_time(
            config, "show", "same-session", "--host", "example-host", "--harness", "pi"
        ).stdout
    )
    assert shown["harness"] == "pi"

    markdown = run_topic_time(config, "report", "--keywords", "pricing").stdout
    assert "Harness" in markdown
    assert "Sources: claude-code:1, pi:1" in markdown

    debug = run_topic_time(config, "candidates", "--keywords", "pricing", "--debug")
    assert "skipping unsupported harness namespace 'future-harness'" in debug.stderr


def test_single_harness_markdown_omits_harness_column(tmp_path):
    archive = tmp_path / "archive"
    write_pi_session(
        archive, "example-host", "pi-session-dir", "pi-topic", pi_rows("pi-topic")
    )
    config = write_archive_config(tmp_path, archive)

    markdown = run_topic_time(config, "report", "--keywords", "pricing").stdout

    assert "Harness" not in markdown


def test_mixed_harness_aggregate_report_shows_sources(tmp_path):
    archive = tmp_path / "archive"
    keyword = "DEMO" + "-123"
    write_claude_session(
        archive, "example-host", "project-alpha", "claude-topic", keyword
    )
    write_pi_session(
        archive,
        "example-host",
        "pi-session-dir",
        "pi-topic",
        pi_rows("pi-topic", keyword=keyword),
    )
    config = write_archive_config(tmp_path, archive)

    markdown = run_topic_time(
        config, "report", "--keywords", keyword, "--jira", env=no_jira_env(tmp_path)
    ).stdout

    assert "Subtask" in markdown
    assert "Sources: claude-code:1, pi:1" in markdown


def test_pi_malformed_records_warn_and_continue(tmp_path):
    archive = tmp_path / "archive"
    write_pi_session(
        archive, "example-host", "pi-session-dir", "pi-topic", pi_rows("pi-topic")
    )
    bad_path = (
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "pi"
        / "sessions"
        / "bad-dir"
        / "bad.jsonl"
    )
    bad_path.parent.mkdir(parents=True)
    invalid_header = bad_path.parent / "invalid-header.jsonl"
    invalid_header.write_text(
        json.dumps(
            {
                "type": "message",
                "id": "noheader",
                "parentId": None,
                "timestamp": "2026-02-03T10:00:00Z",
                "message": {"role": "user", "content": "pricing without header"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    corrupt_gzip = bad_path.parent / "corrupt.jsonl.gz"
    corrupt_gzip.write_bytes(b"not gzip")
    bad_path.write_text(
        "not-json\n"
        + json.dumps(
            {
                "type": "session",
                "version": 3,
                "id": "bad-session",
                "timestamp": "2026-02-03T10:00:00Z",
                "cwd": "/synthetic/pi",
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "message",
                "id": "badrole",
                "parentId": None,
                "timestamp": "2026-02-03T10:01:00Z",
                "message": {"role": "mystery", "content": "pricing"},
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "message",
                "id": "badts",
                "parentId": None,
                "message": {"timestamp": 999999999999999999999999},
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "message",
                "id": "badusage",
                "parentId": "badrole",
                "timestamp": "2026-02-03T10:02:00Z",
                "message": {
                    "role": "assistant",
                    "provider": "openai",
                    "model": "gpt-5",
                    "content": [{"type": "text", "text": "pricing survives"}],
                    "usage": {
                        "input": "bad",
                        "output": 1,
                        "cacheRead": 0,
                        "cacheWrite": 0,
                    },
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    config = write_archive_config(tmp_path, archive)

    result = run_topic_time(
        config, "report", "--keywords", "pricing", "--json", "--debug"
    )
    report = json.loads(result.stdout)

    assert report["kept"] >= 1
    assert "malformed_json" in result.stderr
    assert "unknown_role" in result.stderr
    assert "malformed_usage" in result.stderr
    assert "invalid_session_header" in result.stderr
    assert "read_failed" in result.stderr


def test_archive_freshness_rejects_broken_sync_metadata_symlink(tmp_path):
    archive = tmp_path / "archive"
    meta = archive / "hosts" / "example-host" / ".meta" / "last-sync.json"
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.symlink_to(tmp_path / "missing-last-sync.json")
    config = write_archive_config(tmp_path, archive)

    doctor = subprocess.run(
        [str(TOPIC_TIME), "doctor", "--config", str(config)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert doctor.returncode == 1
    assert "unsafe symlinked sync metadata" in doctor.stderr
    assert "last-sync.json" not in doctor.stderr


def test_archive_freshness_rejects_symlinked_host_dir(tmp_path):
    archive = tmp_path / "archive"
    outside = tmp_path / "outside"
    outside.mkdir()
    hosts = archive / "hosts"
    hosts.mkdir(parents=True)
    (hosts / "example-host").symlink_to(outside, target_is_directory=True)
    config = write_archive_config(tmp_path, archive)

    doctor = subprocess.run(
        [str(TOPIC_TIME), "doctor", "--config", str(config)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert doctor.returncode == 1
    assert "unsafe symlinked host directory" in doctor.stderr
    assert "example-host" not in doctor.stderr

    result = subprocess.run(
        [
            str(TOPIC_TIME),
            "report",
            "--keywords",
            "pricing",
            "--config",
            str(config),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 1
    assert "unsafe symlinked host directory" in result.stderr


COPILOT_FIXTURE_LOG = (
    ROOT
    / "tests"
    / "fixtures"
    / "copilot"
    / "session-state"
    / "copilot-session-001"
    / "events.jsonl"
)


def write_copilot_archive(
    archive_root: Path, *, gz: bool = True, dir_name: str = "copilot-session-001"
) -> Path:
    session_dir = (
        archive_root
        / "hosts"
        / "example-host"
        / "harnesses"
        / "copilot"
        / "sessions"
        / dir_name
    )
    session_dir.mkdir(parents=True, exist_ok=True)
    payload = COPILOT_FIXTURE_LOG.read_text(encoding="utf-8")
    if gz:
        path = session_dir / "events.jsonl.gz"
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            handle.write(payload)
    else:
        path = session_dir / "events.jsonl"
        path.write_text(payload, encoding="utf-8")
    return path


def test_copilot_descriptor_uses_session_start_identity(tmp_path):
    discover_session_descriptors, _ = import_adapters()
    archive = tmp_path / "archive"
    # The session id comes from session.start, not the archive directory name.
    write_copilot_archive(archive, dir_name="opaque-dir")

    descriptors = discover_session_descriptors(archive)

    assert [(d.host, d.harness, d.sid) for d in descriptors] == [
        ("example-host", "copilot", "copilot-session-001")
    ]
    desc = descriptors[0]
    assert desc.cwd == "/synthetic/copilot-project"
    assert desc.cwd_authoritative is True
    assert desc.start_ts_authoritative is True


def test_copilot_report_counts_conversation_not_injected_text(tmp_path):
    archive = tmp_path / "archive"
    write_copilot_archive(archive)
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(
            config,
            "report",
            "--keywords",
            "pricing",
            "--cwd-match",
            "*/copilot-project",
            "--json",
        ).stdout
    )

    assert report["kept"] == 1
    row = report["per_session"][0]
    assert row["harness"] == "copilot"
    # Six conversation mentions; hook, system and compaction text would add 7.
    assert row["match_count"] == 6
    assert sorted(hit["where"] for hit in row["hits"]) == [
        "assistant",
        "assistant",
        "prompt",
        "tool_result",
        "tool_use",
    ]
    assert row["providers"] == ["gemini", "openai"]
    tokens = report["total_tokens"]
    assert tokens["input"] == (1000 - 400) + 200 + (500 - 100) + (300 - 7)
    assert tokens["output"] == 100 + 20 + 50 + 30
    assert tokens["cache_read"] == 500
    assert tokens["cache_creation"] == 7
    # Prompt to first reply (115s) plus tool result to next reply (90s).
    assert report["total_api_min"] == 3


@pytest.mark.parametrize(
    "checker_cwd",
    [
        "/synthetic-home/.local/share/ai-dev-tools/mission-keeper/runs/s1/r1",
        "/synthetic/clone/mission-keeper/data/evals/case-1",
    ],
)
def test_mission_keeper_checker_sessions_are_not_topic_work(tmp_path, checker_cwd):
    archive = tmp_path / "archive"
    write_copilot_archive(archive)
    # A mission-keeper check: a headless session in its data folder whose
    # prompt quotes the watched transcript, so it matches the same keywords.
    checker = write_copilot_archive(archive, gz=False, dir_name="checker-run")
    checker.write_text(
        COPILOT_FIXTURE_LOG.read_text(encoding="utf-8")
        .replace("/synthetic/copilot-project", checker_cwd)
        .replace("copilot-session-001", "checker-session"),
        encoding="utf-8",
    )
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "pricing", "--json").stdout
    )

    assert [row["sid"] for row in report["per_session"]] == ["copilot-session-001"]


def test_automation_cwd_does_not_swallow_a_clone_named_like_the_marketplace():
    topic_report = import_report_module()
    assert not topic_report._is_automation_cwd("/work/ai-dev-tools/mission-keeper")
    assert not topic_report._is_automation_cwd("/work/ai-dev-tools/mission-keeper/bin")
    assert topic_report._is_automation_cwd(topic_report.MISSION_KEEPER_DATA + "runs/x")


def test_copilot_harness_can_be_disabled(tmp_path):
    archive = tmp_path / "archive"
    write_copilot_archive(archive, gz=False)
    config = write_archive_config(tmp_path, archive, {"copilot": {"enabled": False}})

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "pricing", "--json").stdout
    )

    assert report["kept"] == 0
    assert report["per_session"] == []


def test_copilot_usage_is_priced_per_request_model(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    write_copilot_archive(archive)
    topic_report = import_report_module()
    topic_report.set_archive_root(archive)
    topic_report.set_session_data_dir(tmp_path / "no-session-analyzer-db")
    topic_report.configure_harnesses({})
    monkeypatch.setattr(
        topic_report,
        "_PRICING_CACHE",
        {
            "gpt-5.5": {
                "input_cost_per_token": 1e-3,
                "output_cost_per_token": 2e-3,
                "cache_read_input_token_cost": 1e-4,
                "cache_creation_input_token_cost": 3e-3,
            },
            "gemini/gemini-3-pro": {
                "input_cost_per_token": 10e-3,
                "output_cost_per_token": 20e-3,
                "cache_read_input_token_cost": 0.0,
                "cache_creation_input_token_cost": 0.0,
            },
        },
    )

    report = topic_report.run_report(["pricing"], None, None)

    # Main-agent requests and the compaction at gpt-5.5 rates, the subagent
    # request at gemini rates. Pricing every token at one model would differ.
    # Rates are scaled up so every component, cache included, moves the
    # rounded total.
    gpt = 1293 * 1e-3 + 180 * 2e-3 + 500 * 1e-4 + 7 * 3e-3
    gemini = 200 * 10e-3 + 20 * 20e-3
    assert report["per_session"][0]["cost_usd"] == round(gpt + gemini, 4)


def test_copilot_ask_user_wait_is_not_active_time(tmp_path):
    archive = tmp_path / "archive"
    session_dir = (
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "copilot"
        / "sessions"
        / "ask-session"
    )
    session_dir.mkdir(parents=True)
    rows = [
        {
            "type": "session.start",
            "data": {
                "sessionId": "ask-session",
                "startTime": "2026-02-03T10:00:00Z",
                "selectedModel": "gpt-5.5",
                "context": {"cwd": "/synthetic/copilot-project"},
            },
            "timestamp": "2026-02-03T10:00:00Z",
        },
        {
            "type": "user.message",
            "data": {"content": "Plan the pricing change"},
            "timestamp": "2026-02-03T10:00:10Z",
        },
        {
            "type": "assistant.message",
            "data": {
                "content": "Which pricing tier?",
                "toolRequests": [
                    {
                        "name": "view",
                        "toolCallId": "call-view",
                        "arguments": {"path": "/synthetic/a.md"},
                    },
                    {
                        "name": "ask_user",
                        "toolCallId": "call-ask",
                        "arguments": {"question": "pricing tier?"},
                    },
                ],
            },
            "timestamp": "2026-02-03T10:01:00Z",
        },
        # What real logs record while the question is open; none of it is a
        # timeline event that could re-count the wait.
        {
            "type": "tool.execution_start",
            "data": {"toolName": "ask_user"},
            "timestamp": "2026-02-03T10:01:01Z",
        },
        # The parallel view call completes first.
        {
            "type": "tool.execution_complete",
            "data": {"toolCallId": "call-view", "success": True, "result": {}},
            "timestamp": "2026-02-03T10:01:01Z",
        },
        {"type": "hook.start", "data": {}, "timestamp": "2026-02-03T10:01:02Z"},
        {"type": "hook.end", "data": {}, "timestamp": "2026-02-03T10:01:03Z"},
        {
            "type": "human_response.recorded",
            "data": {},
            "timestamp": "2026-02-03T11:00:59Z",
        },
        # The user answers an hour later; that wait is not agent work.
        {
            "type": "tool.execution_complete",
            "data": {
                "toolCallId": "call-ask",
                "success": True,
                "result": {"content": "pricing tier two"},
            },
            "timestamp": "2026-02-03T11:01:00Z",
        },
        {
            "type": "assistant.message",
            "data": {"content": "Applying pricing tier two", "toolRequests": []},
            "timestamp": "2026-02-03T11:02:00Z",
        },
    ]
    (session_dir / "events.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "pricing", "--json").stdout
    )

    assert report["kept"] == 1
    # 50s of model work before the question and 60s after the answer (110s,
    # shown as whole minutes); the hour-long wait would add 60.
    assert report["total_active_min"] == 1


def test_show_accepts_copilot_harness(tmp_path):
    archive = tmp_path / "archive"
    write_copilot_archive(archive)
    config = write_archive_config(tmp_path, archive)

    shown = json.loads(
        run_topic_time(
            config,
            "show",
            "copilot-session-001",
            "--host",
            "example-host",
            "--harness",
            "copilot",
        ).stdout
    )

    assert shown["harness"] == "copilot"


def test_copilot_unattached_usage_still_counts(tmp_path):
    archive = tmp_path / "archive"
    session_dir = (
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "copilot"
        / "sessions"
        / "orphan-session"
    )
    session_dir.mkdir(parents=True)

    def usage(ts: str, tokens: int) -> dict:
        body = {"inputTokens": tokens, "outputTokens": 1, "cacheReadTokens": 0}
        return {
            "type": "session.usage_record",
            "data": {"usage": body},
            "timestamp": ts,
        }

    rows = [
        {
            "type": "session.start",
            "data": {
                "sessionId": "orphan-session",
                "selectedModel": "gpt-5.5-high",
                "context": {"cwd": "/synthetic/copilot-project"},
            },
            "timestamp": "2026-02-03T10:00:00Z",
        },
        {
            "type": "user.message",
            "data": {"content": "pricing question"},
            "timestamp": "2026-02-03T10:00:10Z",
        },
        # Two records before one reply: the first must not be lost.
        usage("2026-02-03T10:00:20Z", 100),
        usage("2026-02-03T10:00:30Z", 200),
        {
            "type": "assistant.message",
            "data": {"content": "pricing answer", "toolRequests": []},
            "timestamp": "2026-02-03T10:00:31Z",
        },
        # An aborted turn: usage with no reply after it.
        usage("2026-02-03T10:01:00Z", 400),
    ]
    (session_dir / "events.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "pricing", "--json").stdout
    )

    assert report["total_tokens"]["input"] == 700
    # Usage without a model is attributed to the session's selected model.
    assert report["per_session"][0]["models"] == ["gpt-5.5"]


def test_provider_prefixed_label_prefers_exact_bare_price(monkeypatch):
    topic_report = import_report_module()
    exact = {"input_cost_per_token": 4e-6, "output_cost_per_token": 20e-6}
    monkeypatch.setattr(
        topic_report,
        "_PRICING_CACHE",
        {
            # A same-family key listed first must not win over the exact model.
            "reseller/claude-opus-synthetic-old": {
                "input_cost_per_token": 5e-6,
                "output_cost_per_token": 25e-6,
            },
            "claude-opus-synthetic": exact,
        },
    )

    price = topic_report._price_for_model("anthropic/claude-opus-synthetic")

    assert price["input_cost_per_token"] == exact["input_cost_per_token"]


def copilot_session_dir(archive: Path, name: str) -> Path:
    path = archive / "hosts/example-host/harnesses/copilot/sessions" / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def copilot_rows(input_tokens: int, *, sid: str | None = "copilot-sid") -> list:
    start = {"selectedModel": "gpt-5.5", "context": {"cwd": "/synthetic/p"}}
    if sid:
        start["sessionId"] = sid
    return [
        {"type": "session.start", "data": start, "timestamp": "2026-02-03T10:00:00Z"},
        {
            "type": "user.message",
            "data": {"content": "pricing"},
            "timestamp": "2026-02-03T10:00:10Z",
        },
        {
            "type": "session.usage_record",
            "data": {"usage": {"inputTokens": input_tokens, "outputTokens": 1}},
            "timestamp": "2026-02-03T10:00:20Z",
        },
        {
            "type": "assistant.message",
            "data": {"content": "pricing done"},
            "timestamp": "2026-02-03T10:00:21Z",
        },
    ]


def jsonl_bytes(rows: list) -> bytes:
    return "".join(json.dumps(row) + "\n" for row in rows).encode("utf-8")


def test_copilot_logs_other_than_events_are_not_sessions(tmp_path):
    archive = tmp_path / "archive"
    copilot_session_dir(archive, "empty-session").joinpath("events.jsonl").write_text(
        ""
    )
    copilot_session_dir(archive, "headerless").joinpath("events.jsonl").write_bytes(
        jsonl_bytes(copilot_rows(10)[1:])
    )
    # A valid-looking log under another name is not a Copilot session log.
    copilot_session_dir(archive, "other-only").joinpath("other.jsonl").write_bytes(
        jsonl_bytes(copilot_rows(10))
    )
    # A truncated gzip is skipped, not fatal.
    copilot_session_dir(archive, "broken").joinpath("events.jsonl.gz").write_bytes(
        gzip.compress(jsonl_bytes(copilot_rows(10)))[:20]
    )
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "pricing", "--json").stdout
    )

    assert report["per_session"] == []


def test_copilot_prefers_the_gzipped_mirror_of_a_duplicated_log(tmp_path):
    archive = tmp_path / "archive"
    session_dir = copilot_session_dir(archive, "twin")
    (session_dir / "events.jsonl").write_bytes(jsonl_bytes(copilot_rows(111)))
    (session_dir / "events.jsonl.gz").write_bytes(
        gzip.compress(jsonl_bytes(copilot_rows(222)))
    )
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "pricing", "--json").stdout
    )

    assert len(report["per_session"]) == 1
    assert report["total_tokens"]["input"] == 222


def test_copilot_adapter_tracks_session_model_and_survives_bad_counts(tmp_path):
    sys.path.insert(0, str(ROOT / "topic-time"))
    from topic_time.adapters import copilot

    def usage(ts, agent=None, **tokens):
        row = {
            "type": "session.usage_record",
            "data": {"usage": {"outputTokens": 1, **tokens}},
            "timestamp": ts,
        }
        if agent:
            row["agentId"] = agent
        return row

    def reply(ts, agent=None):
        row = {"type": "assistant.message", "data": {"content": "x"}, "timestamp": ts}
        if agent:
            row["agentId"] = agent
        return row

    rows = copilot_rows(0, sid=None)[:1] + [
        {
            "type": "session.model_change",
            "data": {"newModel": "model-b-high"},
            "timestamp": "2026-02-03T10:01:00Z",
        },
        # A subagent's model change must not move the session model.
        {
            "type": "session.model_change",
            "data": {"newModel": "model-c"},
            "agentId": "sub",
            "timestamp": "2026-02-03T10:01:01Z",
        },
        # Main and subagent requests interleave before their replies.
        usage("2026-02-03T10:01:02Z", inputTokens=100),
        usage("2026-02-03T10:01:03Z", agent="sub", model="model-s", inputTokens=5),
        reply("2026-02-03T10:01:04Z", agent="sub"),
        reply("2026-02-03T10:01:05Z"),
        {
            "type": "session.resume",
            "data": {"selectedModel": "model-d"},
            "timestamp": "2026-02-03T11:00:00Z",
        },
        # Non-finite counts are read as zero, and cache reads above the
        # input count never produce negative input.
        usage(
            "2026-02-03T11:00:01Z",
            inputTokens=float("nan"),
            cacheReadTokens=float("inf"),
        ),
        usage("2026-02-03T11:00:02Z", agent="sub2", inputTokens=3, cacheReadTokens=9),
        # Cache writes are part of the input count too.
        usage(
            "2026-02-03T11:00:03Z",
            agent="sub3",
            inputTokens=100,
            cacheReadTokens=60,
            cacheWriteTokens=30,
        ),
    ]
    log = tmp_path / "no-session-id" / "events.jsonl"
    log.parent.mkdir()
    log.write_bytes(jsonl_bytes(rows))

    session = copilot.parse_session_file("example-host", "no-session-id", log)

    # Without a sessionId the directory names the session.
    assert session.sid == "no-session-id"
    replies = [e for e in session.events if e.kind == "assistant_text"]
    assert [(e.model, e.usage.input) for e in replies] == [
        ("model-s", 5),
        ("model-b", 100),
    ]
    untimed = sorted(
        (e.model, e.usage.input, e.usage.cache_read, e.usage.cache_creation)
        for e in session.events
        if e.ts is None
    )
    assert untimed == [
        ("model-d", 0, 0, 0),
        ("model-d", 0, 9, 0),
        ("model-d", 10, 60, 30),
    ]


# ---------------------------------------------------------------------------
# Codex
# ---------------------------------------------------------------------------

CODEX_DAY = ("2026", "02", "03")


def epoch(ts: str) -> int:
    return int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())


def codex_usage(input_tokens, cached, output, reasoning, total_input=None):
    last = {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached,
        "output_tokens": output,
        # Already part of output_tokens; adding it would double-count.
        "reasoning_output_tokens": reasoning,
        "total_tokens": input_tokens + output,
    }
    return {
        "type": "token_count",
        "info": {
            "last_token_usage": last,
            "total_token_usage": {"input_tokens": total_input or input_tokens},
        },
    }


def rec(ts: str, rtype: str, payload: dict) -> dict:
    return {"timestamp": ts, "type": rtype, "payload": payload}


def codex_root_rows() -> list[dict]:
    return [
        rec(
            "2026-02-03T10:00:00.000Z",
            "session_meta",
            {
                "id": "root-thread",
                "timestamp": "2026-02-03T10:00:00.000Z",
                "cwd": "/synthetic/codex-project",
            },
        ),
        rec("2026-02-03T10:00:00.100Z", "turn_context", {"model": "gpt-5.5"}),
        rec(
            "2026-02-03T10:00:00.200Z",
            "event_msg",
            {"type": "task_started", "started_at": epoch("2026-02-03T10:00:00Z")},
        ),
        # Injected context, not typed by the user: never a prompt or a hit.
        rec(
            "2026-02-03T10:00:01Z",
            "response_item",
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "injected pricing"}],
            },
        ),
        rec(
            "2026-02-03T10:00:10Z",
            "event_msg",
            {"type": "user_message", "message": "Plan the pricing change"},
        ),
        rec(
            "2026-02-03T10:00:20Z",
            "response_item",
            {
                "type": "function_call",
                "name": "exec_command",
                "arguments": json.dumps({"cmd": "cat pricing.md"}),
                "call_id": "call-exec",
            },
        ),
        rec(
            "2026-02-03T10:00:30Z",
            "response_item",
            {"type": "function_call_output", "call_id": "call-exec", "output": "ok"},
        ),
        rec("2026-02-03T10:00:31Z", "event_msg", codex_usage(1000, 400, 100, 60)),
        # Codex re-emits an unchanged token_count; it is not new usage.
        rec("2026-02-03T10:00:32Z", "event_msg", codex_usage(1000, 400, 100, 60)),
        rec(
            "2026-02-03T10:00:40Z",
            "response_item",
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Pricing plan ready"}],
            },
        ),
        # The same reply again as an event: one surface only.
        rec(
            "2026-02-03T10:00:40Z",
            "event_msg",
            {"type": "agent_message", "message": "Pricing plan ready"},
        ),
        rec(
            "2026-02-03T10:01:00Z",
            "response_item",
            {
                "type": "function_call",
                "name": "request_user_input",
                "arguments": json.dumps({"question": "Which tier?"}),
                "call_id": "call-ask",
            },
        ),
        # The user answers an hour later; that wait is not agent work.
        rec(
            "2026-02-03T11:01:00Z",
            "response_item",
            {
                "type": "function_call_output",
                "call_id": "call-ask",
                "output": "tier two",
            },
        ),
        rec(
            "2026-02-03T11:01:30Z",
            "response_item",
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Applying tier two"}],
            },
        ),
    ]


def codex_child_rows() -> list[dict]:
    fork = "2026-02-03T11:05:00.500Z"
    return [
        rec(
            fork,
            "session_meta",
            {
                "id": "child-thread",
                "timestamp": fork,
                "cwd": "/synthetic/codex-project",
                "forked_from_id": "root-thread",
                "session_id": "root-thread",
                "parent_thread_id": "root-thread",
                "agent_path": "/root/worker",
            },
        ),
        # The parent's history, replayed and restamped at fork time.
        # The parent's own header; a fork link in it (the root was itself
        # forked once) must not move this file's fork boundary.
        rec(
            fork,
            "session_meta",
            {
                "id": "root-thread",
                "forked_from_id": "older-thread",
                "timestamp": "2026-02-03T09:00:00Z",
            },
        ),
        rec(fork, "turn_context", {"model": "gpt-5.5"}),
        rec(
            fork,
            "event_msg",
            {"type": "task_started", "started_at": epoch("2026-02-03T10:00:00Z")},
        ),
        rec(fork, "event_msg", {"type": "user_message", "message": "replayed prompt"}),
        rec(fork, "event_msg", codex_usage(1000, 400, 100, 60)),
        # The child's own work starts here.
        rec(
            "2026-02-03T11:05:01Z",
            "event_msg",
            {"type": "task_started", "started_at": epoch("2026-02-03T11:05:00Z")},
        ),
        rec(
            "2026-02-03T11:05:05Z",
            "event_msg",
            {"type": "user_message", "message": "Summarize the tiers"},
        ),
        rec("2026-02-03T11:05:20Z", "event_msg", codex_usage(200, 0, 20, 5)),
        rec(
            "2026-02-03T11:05:20Z",
            "response_item",
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "child pricing notes"}],
            },
        ),
    ]


def write_codex_archive(archive: Path) -> Path:
    day = (
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "codex"
        / "sessions"
        / Path(*CODEX_DAY)
    )
    day.mkdir(parents=True)
    (day / "rollout-root.jsonl.gz").write_bytes(
        gzip.compress(jsonl_bytes(codex_root_rows()))
    )
    (day / "rollout-child.jsonl").write_bytes(jsonl_bytes(codex_child_rows()))
    return day


def parse_only_session(archive: Path, harness: str):
    import_report_module()
    from topic_time import adapters

    descriptors = adapters.discover_session_descriptors(
        archive, enabled_harnesses=[harness]
    )
    assert len(descriptors) == 1
    return descriptors[0], adapters.parse_session_descriptor(descriptors[0])


def test_codex_folds_subagent_thread_into_its_root(tmp_path):
    archive = tmp_path / "archive"
    write_codex_archive(archive)

    descriptor, session = parse_only_session(archive, "codex")

    assert descriptor.sid == "root-thread"
    assert descriptor.cwd == "/synthetic/codex-project"
    assert descriptor.cwd_authoritative
    assert [p.name for p in descriptor.paths] == [
        "rollout-root.jsonl.gz",
        "rollout-child.jsonl",
    ]
    texts = [s.text for e in session.events for s in e.text_surfaces]
    assert "injected pricing" not in texts
    assert "replayed prompt" not in texts
    assert texts.count("Pricing plan ready") == 1
    prompts = [
        (e.parent_scope, e.text_surfaces[0].text)
        for e in session.events
        if e.kind == "user_prompt"
    ]
    assert prompts == [
        (True, "Plan the pricing change"),
        (False, "Summarize the tiers"),
    ]


def test_codex_usage_skips_replay_repeats_and_reasoning(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    write_codex_archive(archive)
    topic_report = import_report_module()
    topic_report.set_archive_root(archive)
    topic_report.set_session_data_dir(tmp_path / "no-session-analyzer-db")
    topic_report.configure_harnesses({})
    monkeypatch.setattr(
        topic_report,
        "_PRICING_CACHE",
        {
            "gpt-5.5": {
                "input_cost_per_token": 1e-3,
                "output_cost_per_token": 2e-3,
                "cache_read_input_token_cost": 1e-4,
                "cache_creation_input_token_cost": 0.0,
            }
        },
    )

    report = topic_report.run_report(["pricing"], None, None)

    row = report["per_session"][0]
    assert (row["harness"], row["sid"]) == ("codex", "root-thread")
    # Root request once (the repeat and the child's replay of it skipped) plus
    # the child's own request; input excludes cached, output already holds
    # reasoning.
    assert row["tokens"] == {
        "input": (1000 - 400) + 200,
        "output": 100 + 20,
        "cache_creation": 0,
        "cache_read": 400,
    }
    assert row["cost_usd"] == round(800 * 1e-3 + 120 * 2e-3 + 400 * 1e-4, 4)
    # The prompt that started the subagent is not the person's.
    assert row["user_prompt_count"] == 1


def test_codex_request_user_input_wait_is_not_active_time(tmp_path):
    archive = tmp_path / "archive"
    write_codex_archive(archive)
    topic_report = import_report_module()
    _descriptor, session = parse_only_session(archive, "codex")
    session.events = [e for e in session.events if e.parent_scope]

    asks = [e for e in session.events if e.tool_name == "AskUserQuestion"]
    assert [e.kind for e in asks] == ["assistant_tool", "tool_result"]
    events, flags, _words = topic_report._timeline(session)
    # The answer is the person's input; the question call is not.
    assert [
        f for e, f in zip(events, flags, strict=False) if e[5] == "AskUserQuestion"
    ] == [
        False,
        True,
    ]
    # 10s to the tool call, 10s of tool, 10s to the reply, 20s to the
    # question, then 30s after the answer; the hour-long wait would add 3600.
    assert topic_report.active_seconds(topic_report._event_tuples(session)) == 80


def test_codex_harness_can_be_disabled(tmp_path):
    archive = tmp_path / "archive"
    write_codex_archive(archive)
    config = write_archive_config(tmp_path, archive, {"codex": {"enabled": False}})

    report = json.loads(
        run_topic_time(config, "report", "--keywords", "pricing", "--json").stdout
    )

    assert report["per_session"] == []


def test_codex_session_is_found_by_time_and_show(tmp_path):
    archive = tmp_path / "archive"
    write_codex_archive(archive)
    config = write_archive_config(tmp_path, archive)

    timed = json.loads(run_topic_time(config, "time", "root-thread").stdout)
    shown = json.loads(
        run_topic_time(config, "show", "root-thread", "--harness", "codex").stdout
    )

    assert [(r["harness"], r["sid"]) for r in timed["per_session"]] == [
        ("codex", "root-thread")
    ]
    assert timed["missing"] == []
    assert shown["harness"] == "codex"
    # A subagent thread is part of its root, not a session of its own.
    assert json.loads(run_topic_time(config, "time", "child-thread").stdout)[
        "missing"
    ] == ["child-thread"]


# ---------------------------------------------------------------------------
# OpenCode
# ---------------------------------------------------------------------------

OPENCODE_SECRET = "synthetic-sentinel-token-value"


def ms(ts: str) -> int:
    return epoch(ts) * 1000


def write_opencode_archive(archive: Path, tmp_path: Path, extra=None) -> Path:
    db = tmp_path / "opencode-build.db"
    conn = sqlite3.connect(db)
    # Real snapshots are SQLite backups of a WAL-mode database.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(
        """
        CREATE TABLE session (id TEXT PRIMARY KEY, parent_id TEXT,
            directory TEXT, time_created INTEGER);
        CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT,
            time_created INTEGER, data TEXT);
        CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT,
            session_id TEXT, time_created INTEGER, data TEXT);
        CREATE TABLE credential (id TEXT, token TEXT);
        """
    )
    conn.execute("INSERT INTO credential VALUES ('c1', ?)", (OPENCODE_SECRET,))
    conn.executemany(
        "INSERT INTO session VALUES (?, ?, ?, ?)",
        [
            (
                "ses_root",
                None,
                "/synthetic/opencode-project",
                ms("2026-02-03T10:00:00Z"),
            ),
            (
                "ses_child",
                "ses_root",
                "/synthetic/opencode-project",
                ms("2026-02-03T11:00:45Z"),
            ),
        ],
    )

    def message(mid, sid, created, data):
        conn.execute(
            "INSERT INTO message VALUES (?, ?, ?, ?)",
            (mid, sid, ms(created), json.dumps(data)),
        )

    def part(pid, mid, sid, created, data):
        conn.execute(
            "INSERT INTO part VALUES (?, ?, ?, ?, ?)",
            (pid, mid, sid, ms(created), json.dumps(data)),
        )

    message(
        "m1",
        "ses_root",
        "2026-02-03T10:00:00Z",
        {"role": "user", "time": {"created": ms("2026-02-03T10:00:00Z")}},
    )
    part(
        "p1",
        "m1",
        "ses_root",
        "2026-02-03T10:00:00Z",
        {"type": "text", "text": "Plan the pricing change"},
    )
    part(
        "p2",
        "m1",
        "ses_root",
        "2026-02-03T10:00:00Z",
        {"type": "text", "text": "injected pricing", "synthetic": True},
    )
    message(
        "m2",
        "ses_root",
        "2026-02-03T10:00:05Z",
        {
            "role": "assistant",
            "providerID": "openai",
            "modelID": "gpt-5.5",
            "cost": 0,
            "time": {
                "created": ms("2026-02-03T10:00:05Z"),
                "completed": ms("2026-02-03T11:00:40Z"),
            },
            # input excludes cache; reasoning is reported apart from output.
            "tokens": {
                "input": 300,
                "output": 40,
                "reasoning": 10,
                "cache": {"read": 500, "write": 20},
            },
        },
    )
    part(
        "p3",
        "m2",
        "ses_root",
        "2026-02-03T10:00:10Z",
        {
            "type": "tool",
            "tool": "read",
            "state": {
                "status": "completed",
                "input": {"filePath": "/synthetic/a.md"},
                "output": "pricing table",
                "time": {
                    "start": ms("2026-02-03T10:00:10Z"),
                    "end": ms("2026-02-03T10:00:20Z"),
                },
            },
        },
    )
    part(
        "p4",
        "m2",
        "ses_root",
        "2026-02-03T10:00:25Z",
        {
            "type": "tool",
            "tool": "question",
            "state": {
                "status": "completed",
                "input": {"question": "Which tier?"},
                "output": "tier two",
                "time": {
                    "start": ms("2026-02-03T10:00:25Z"),
                    "end": ms("2026-02-03T11:00:25Z"),
                },
            },
        },
    )
    part(
        "p5",
        "m2",
        "ses_root",
        "2026-02-03T11:00:40Z",
        {
            "type": "text",
            "text": "Pricing plan ready",
            "time": {
                "start": ms("2026-02-03T11:00:30Z"),
                "end": ms("2026-02-03T11:00:40Z"),
            },
        },
    )
    message(
        "m3",
        "ses_child",
        "2026-02-03T11:00:45Z",
        {
            "role": "assistant",
            "providerID": "openai",
            "modelID": "gpt-5.5",
            "cost": 0.5,
            "time": {
                "created": ms("2026-02-03T11:00:45Z"),
                "completed": ms("2026-02-03T11:00:50Z"),
            },
            "tokens": {
                "input": 100,
                "output": 10,
                "reasoning": 0,
                "cache": {"read": 0, "write": 0},
            },
        },
    )
    part(
        "p6",
        "m3",
        "ses_child",
        "2026-02-03T11:00:50Z",
        {
            "type": "text",
            "text": "child pricing notes",
            "time": {"end": ms("2026-02-03T11:00:50Z")},
        },
    )
    if extra is not None:
        extra(conn, message, part)
    conn.commit()
    conn.close()
    snapshot = opencode_snapshot_path(archive)
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(gzip.compress(db.read_bytes()))
    db.unlink()
    return snapshot


def test_opencode_folds_child_sessions_and_reads_parts(tmp_path, monkeypatch):
    hermetic_tmp(monkeypatch, tmp_path)
    archive = tmp_path / "archive"
    write_opencode_archive(archive, tmp_path)
    topic_report = import_report_module()

    descriptor, session = parse_only_session(archive, "opencode")

    assert (descriptor.sid, descriptor.cwd) == (
        "ses_root",
        "/synthetic/opencode-project",
    )
    # report --since skips a descriptor on this without parsing it.
    assert descriptor.start_ts_authoritative
    assert descriptor.start_ts == datetime.fromisoformat("2026-02-03T10:00:00+00:00")
    texts = [(e.parent_scope, s.text) for e in session.events for s in e.text_surfaces]
    assert (True, "Plan the pricing change") in texts
    assert (False, "child pricing notes") in texts
    assert all("injected" not in text for _scope, text in texts)
    asks = [e.kind for e in session.events if e.tool_name == "AskUserQuestion"]
    assert asks == ["assistant_tool", "tool_result"]
    events, flags, _words = topic_report._timeline(session)
    assert [
        f for e, f in zip(events, flags, strict=False) if e[5] == "AskUserQuestion"
    ] == [
        False,
        True,
    ]
    # 10s to the read, 10s of read, 5s to the question, then 15s to the reply
    # after the answer and 10s of subagent work; the hour wait would add 3600.
    assert topic_report.active_seconds(topic_report._event_tuples(session)) == 50


def test_opencode_usage_is_priced_per_message(tmp_path, monkeypatch):
    hermetic_tmp(monkeypatch, tmp_path)
    archive = tmp_path / "archive"
    write_opencode_archive(archive, tmp_path)
    topic_report = import_report_module()
    topic_report.set_archive_root(archive)
    topic_report.set_session_data_dir(tmp_path / "no-session-analyzer-db")
    topic_report.configure_harnesses({})
    monkeypatch.setattr(
        topic_report,
        "_PRICING_CACHE",
        {
            "gpt-5.5": {
                "input_cost_per_token": 1e-3,
                "output_cost_per_token": 2e-3,
                "cache_read_input_token_cost": 1e-4,
                "cache_creation_input_token_cost": 3e-3,
            }
        },
    )

    report = topic_report.run_report(["pricing"], None, None)

    row = report["per_session"][0]
    assert row["tokens"] == {
        "input": 300 + 100,
        "output": 40 + 10 + 10,
        "cache_creation": 20,
        "cache_read": 500,
    }
    # The root message is priced; the child carries OpenCode's own cost.
    priced = 300 * 1e-3 + 50 * 2e-3 + 500 * 1e-4 + 20 * 3e-3
    assert row["cost_usd"] == round(priced + 0.5, 4)


def test_opencode_cli_leaves_no_plaintext_snapshot(tmp_path):
    archive = tmp_path / "archive"
    write_opencode_archive(archive, tmp_path)
    config = write_archive_config(tmp_path, archive)
    temp = tmp_path / "tmp"
    temp.mkdir()
    # A copy left by an earlier killed run is swept during the open.
    leftover = temp / "topic-time-opencode-killed"
    leftover.mkdir()
    (leftover / "opencode.db").write_bytes(b"x")
    os.utime(leftover, (1_000_000_000, 1_000_000_000))

    result = run_topic_time(
        config,
        "report",
        "--keywords",
        "pricing",
        "--json",
        temp=temp,
    )
    shown = run_topic_time(
        config, "show", "ses_root", "--harness", "opencode", temp=temp
    )

    assert json.loads(result.stdout)["per_session"][0]["sid"] == "ses_root"
    assert json.loads(shown.stdout)["harness"] == "opencode"
    for output in (result.stdout, result.stderr, shown.stdout, shown.stderr):
        assert OPENCODE_SECRET not in output
    assert list(temp.iterdir()) == []


def test_codex_adapter_and_aiusage_reader_agree_on_tokens(tmp_path):
    root = tmp_path / "codex-home" / Path(*CODEX_DAY)
    root.mkdir(parents=True)
    (root / "rollout-root.jsonl").write_bytes(jsonl_bytes(codex_root_rows()))
    (root / "rollout-child.jsonl").write_bytes(jsonl_bytes(codex_child_rows()))
    reader = subprocess.run(
        [
            str(ROOT / "aiusage" / "readers" / "codex-reader.py"),
            "--root",
            str(tmp_path / "codex-home"),
            "--since",
            "20260203",
            "--until",
            "20260203",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env={**os.environ, "TZ": "UTC"},
    )
    out = json.loads(reader.stdout)
    archive = tmp_path / "archive"
    write_codex_archive(archive)
    _descriptor, session = parse_only_session(archive, "codex")

    usage = [e.usage for e in session.events if e.usage is not None]
    assert [(row["model"], row["messages"]) for row in out["daily"]] == [
        ("gpt-5.5", len(usage))
    ]
    assert out["daily"][0]["input_tokens"] == sum(u.input for u in usage) == 800
    assert out["daily"][0]["output_tokens"] == sum(u.output for u in usage) == 120
    assert out["daily"][0]["cache_read_tokens"] == sum(u.cache_read for u in usage)
    assert out["stats"]["replayed_fork_usage"] == 1
    assert out["stats"]["repeated_usage"] == 1


# ---------------------------------------------------------------------------
# Codex edge cases
# ---------------------------------------------------------------------------


def codex_meta(thread_id: str, ts: str, **extra) -> dict:
    return rec(
        ts,
        "session_meta",
        {"id": thread_id, "timestamp": ts, "cwd": "/synthetic/codex-project", **extra},
    )


def codex_day(archive: Path) -> Path:
    day = (
        archive
        / "hosts"
        / "example-host"
        / "harnesses"
        / "codex"
        / "sessions"
        / Path(*CODEX_DAY)
    )
    day.mkdir(parents=True, exist_ok=True)
    return day


def codex_sessions(archive: Path) -> dict:
    import_report_module()
    from topic_time.adapters import codex

    found = {}
    for descriptor in codex.discover_descriptors(archive):
        found[descriptor.sid] = (descriptor, codex.parse_descriptor(descriptor))
    return found


def test_codex_newer_prompt_shape_and_custom_tools_are_searchable(tmp_path):
    archive = tmp_path / "archive"
    rows = [
        codex_meta("thread-new", "2026-02-03T10:00:00Z"),
        rec(
            "2026-02-03T10:00:05Z",
            "event_msg",
            {
                "type": "item_completed",
                "item": {
                    "type": "UserMessage",
                    "content": [{"type": "text", "text": "Rename the pricing module"}],
                },
            },
        ),
        rec(
            "2026-02-03T10:00:10Z",
            "response_item",
            {
                "type": "function_call",
                "name": "exec_command",
                "arguments": json.dumps({"cmd": "cat pricing.md"}),
                "call_id": "c1",
            },
        ),
        rec(
            "2026-02-03T10:00:11Z",
            "response_item",
            {"type": "function_call_output", "call_id": "c1", "output": "table ok"},
        ),
        rec(
            "2026-02-03T10:00:20Z",
            "response_item",
            {
                "type": "custom_tool_call",
                "name": "apply_patch",
                "input": "*** Update File: pricing.py",
                "call_id": "c2",
            },
        ),
        rec(
            "2026-02-03T10:00:21Z",
            "response_item",
            {
                "type": "custom_tool_call_output",
                "call_id": "c2",
                "output": [{"type": "input_text", "text": "patched pricing.py"}],
            },
        ),
    ]
    (codex_day(archive) / "rollout-new.jsonl").write_bytes(jsonl_bytes(rows))

    _descriptor, session = codex_sessions(archive)["thread-new"]

    found = [(s.where, s.text) for e in session.events for s in e.text_surfaces]
    assert found == [
        ("prompt", "Rename the pricing module"),
        ("tool_use", "exec_command\ncat pricing.md"),
        ("tool_result", "table ok"),
        ("tool_use", "apply_patch\n*** Update File: pricing.py"),
        ("tool_result", "patched pricing.py"),
    ]


def test_codex_distinct_requests_with_equal_last_usage_both_count(tmp_path):
    archive = tmp_path / "archive"
    rows = [
        codex_meta("thread-twice", "2026-02-03T10:00:00Z"),
        rec("2026-02-03T10:00:01Z", "turn_context", {"model": "gpt-5.5"}),
        # Same last_token_usage, but the running total moved: two requests.
        rec("2026-02-03T10:00:02Z", "event_msg", codex_usage(100, 0, 10, 0, 100)),
        rec("2026-02-03T10:00:03Z", "event_msg", codex_usage(100, 0, 10, 0, 200)),
    ]
    (codex_day(archive) / "rollout-twice.jsonl").write_bytes(jsonl_bytes(rows))
    reader = subprocess.run(
        [
            str(ROOT / "aiusage" / "readers" / "codex-reader.py"),
            "--root",
            str(
                archive / "hosts" / "example-host" / "harnesses" / "codex" / "sessions"
            ),
            "--since",
            "20260203",
            "--until",
            "20260203",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env={**os.environ, "TZ": "UTC"},
    )

    _descriptor, session = codex_sessions(archive)["thread-twice"]

    assert sum(e.usage.input for e in session.events if e.usage) == 200
    assert json.loads(reader.stdout)["daily"][0]["input_tokens"] == 200


def test_codex_thread_links_user_forks_orphans_and_nested_subagents(tmp_path):
    archive = tmp_path / "archive"
    day = codex_day(archive)
    boundary = {"type": "task_started", "started_at": epoch("2026-02-03T12:00:00Z")}

    def thread(name, thread_id, ts, prompt, **extra):
        rows = [
            codex_meta(thread_id, ts, **extra),
            rec(ts, "event_msg", {"type": "user_message", "message": "replayed"}),
            rec(ts, "event_msg", boundary),
            rec(ts, "event_msg", {"type": "user_message", "message": prompt}),
        ]
        (day / name).write_bytes(jsonl_bytes(rows))

    thread("root.jsonl", "root", "2026-02-03T12:00:00Z", "root prompt")
    # A subagent of a subagent, linked only by parent_thread_id.
    thread(
        "child.jsonl",
        "child",
        "2026-02-03T12:00:00Z",
        "child prompt",
        session_id="root",
        forked_from_id="root",
    )
    thread(
        "grandchild.jsonl",
        "grandchild",
        "2026-02-03T12:00:00Z",
        "grandchild prompt",
        parent_thread_id="child",
        forked_from_id="child",
    )
    # A user fork carries no root link: its own session, replay skipped.
    thread(
        "fork.jsonl",
        "user-fork",
        "2026-02-03T12:00:00Z",
        "fork prompt",
        forked_from_id="root",
    )
    # A subagent whose root is not in the archive stands alone.
    thread(
        "orphan.jsonl",
        "orphan",
        "2026-02-03T12:00:00Z",
        "orphan prompt",
        session_id="missing-root",
        forked_from_id="missing-root",
    )

    sessions = codex_sessions(archive)

    assert sorted(sessions) == ["orphan", "root", "user-fork"]
    assert [p.name for p in sessions["root"][0].paths] == [
        "root.jsonl",
        "child.jsonl",
        "grandchild.jsonl",
    ]

    def prompts(sid):
        return [
            (e.parent_scope, e.text_surfaces[0].text)
            for e in sessions[sid][1].events
            if e.kind == "user_prompt"
        ]

    # Every event shares one timestamp, so compare without order.
    assert set(prompts("root")) == {
        (True, "replayed"),
        (True, "root prompt"),
        (False, "child prompt"),
        (False, "grandchild prompt"),
    }
    assert prompts("user-fork") == [(True, "fork prompt")]
    assert prompts("orphan") == [(True, "orphan prompt")]


def test_codex_fork_without_boundary_is_skipped_with_warning(tmp_path):
    archive = tmp_path / "archive"
    rows = [
        codex_meta("bad-fork", "not-a-time", forked_from_id="parent"),
        rec(
            "2026-02-03T10:00:00Z",
            "event_msg",
            {"type": "task_started", "started_at": epoch("2026-02-03T10:00:00Z")},
        ),
        rec("2026-02-03T10:00:05Z", "event_msg", codex_usage(100, 0, 10, 0)),
    ]
    (codex_day(archive) / "rollout-bad.jsonl").write_bytes(jsonl_bytes(rows))

    _descriptor, session = codex_sessions(archive)["bad-fork"]

    assert session.events == []
    assert [w.code for w in session.warnings] == ["skipped_fork_unknown_boundary"]


def test_codex_prefers_gz_copy_and_warns_on_missing_id(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    day = codex_day(archive)
    rows = [codex_meta("dup", "2026-02-03T10:00:00Z")]
    (day / "rollout-dup.jsonl").write_bytes(jsonl_bytes(rows))
    (day / "rollout-dup.jsonl.gz").write_bytes(gzip.compress(jsonl_bytes(rows)))
    (day / "rollout-noid.jsonl").write_bytes(
        jsonl_bytes([rec("2026-02-03T10:00:00Z", "session_meta", {"cwd": "/x"})])
    )
    import_report_module()
    from topic_time.adapters import codex

    warnings = []
    monkeypatch.setattr(
        codex, "emit_warnings", lambda found, debug: warnings.extend(found)
    )
    descriptors = codex.discover_descriptors(archive)

    assert [(d.sid, [p.name for p in d.paths]) for d in descriptors] == [
        ("dup", ["rollout-dup.jsonl.gz"])
    ]
    assert [w.code for w in warnings] == ["invalid_session_header"]


def test_codex_usage_model_named_on_a_record_sticks(tmp_path):
    archive = tmp_path / "archive"
    named = codex_usage(100, 0, 10, 0, 100)
    named["info"]["model"] = " gpt-5.4 "
    rows = [
        codex_meta("models", "2026-02-03T10:00:00Z"),
        rec("2026-02-03T10:00:01Z", "turn_context", {"model": "gpt-5.5"}),
        rec("2026-02-03T10:00:02Z", "event_msg", named),
        rec("2026-02-03T10:00:03Z", "event_msg", codex_usage(50, 0, 5, 0, 150)),
    ]
    (codex_day(archive) / "rollout-models.jsonl").write_bytes(jsonl_bytes(rows))

    _descriptor, session = codex_sessions(archive)["models"]

    assert [e.model for e in session.events if e.usage] == ["gpt-5.4", "gpt-5.4"]


# ---------------------------------------------------------------------------
# OpenCode edge cases
# ---------------------------------------------------------------------------


def opencode_edge_rows(conn, message, part):
    conn.execute(
        "INSERT INTO session VALUES (?, ?, ?, ?)",
        ("ses_grandchild", "ses_child", "/synthetic/opencode-project", 0),
    )
    message(
        "m4",
        "ses_grandchild",
        "2026-02-03T11:00:52Z",
        {
            "role": "assistant",
            "providerID": "openai",
            "modelID": "gpt-5.5",
            "time": {"created": ms("2026-02-03T11:00:52Z")},
            "tokens": {"input": 7, "output": 1, "reasoning": 0, "cache": {}},
        },
    )
    part(
        "p7",
        "m4",
        "ses_grandchild",
        "2026-02-03T11:00:52Z",
        {
            "type": "tool",
            "tool": "bash",
            "state": {
                "status": "error",
                "input": {"command": "make pricing"},
                "error": "pricing build failed",
                "time": {
                    "start": ms("2026-02-03T11:00:52Z"),
                    "end": ms("2026-02-03T11:00:53Z"),
                },
            },
        },
    )
    # Still running: a call but no result.
    part(
        "p8",
        "m4",
        "ses_grandchild",
        "2026-02-03T11:00:54Z",
        {
            "type": "tool",
            "tool": "read",
            "state": {
                "status": "running",
                "input": {"filePath": "/synthetic/b.md"},
                "time": {"start": ms("2026-02-03T11:00:54Z")},
            },
        },
    )
    # A user message carrying only injected text is not a user turn.
    message(
        "m5",
        "ses_root",
        "2026-02-03T11:00:55Z",
        {"role": "user", "time": {"created": ms("2026-02-03T11:00:55Z")}},
    )
    part(
        "p9",
        "m5",
        "ses_root",
        "2026-02-03T11:00:55Z",
        {"type": "text", "text": "injected reminder", "synthetic": True},
    )


def test_opencode_nested_children_errors_and_injected_user_messages(
    tmp_path, monkeypatch
):
    hermetic_tmp(monkeypatch, tmp_path)
    archive = tmp_path / "archive"
    write_opencode_archive(archive, tmp_path, opencode_edge_rows)

    _descriptor, session = parse_only_session(archive, "opencode")

    assert sum(e.usage.input for e in session.events if e.usage) == 300 + 100 + 7
    grandchild = [
        (e.kind, e.text_surfaces[0].text if e.text_surfaces else "")
        for e in session.events
        if e.ts is not None
        and e.ts >= datetime.fromisoformat("2026-02-03T11:00:52+00:00")
    ]
    assert grandchild == [
        ("assistant_tool", "bash\nmake pricing"),
        ("tool_result", "pricing build failed"),
        ("assistant_tool", "read\n/synthetic/b.md"),
    ]
    assert [e.kind for e in session.events].count("user_prompt") == 1


def test_opencode_reads_only_session_message_and_part_tables(tmp_path, monkeypatch):
    hermetic_tmp(monkeypatch, tmp_path)
    archive = tmp_path / "archive"
    snapshot = write_opencode_archive(archive, tmp_path, opencode_edge_rows)
    import_report_module()
    from topic_time.adapters import opencode

    tables: set[str] = set()

    def authorizer(action, arg1, arg2, db_name, trigger):
        if action == sqlite3.SQLITE_READ:
            tables.add(arg1)
        return sqlite3.SQLITE_OK

    conn = opencode._connect(snapshot, [], None)
    conn.set_authorizer(authorizer)
    try:
        descriptors = opencode.discover_descriptors(archive)
        for descriptor in descriptors:
            opencode.parse_descriptor(descriptor)
    finally:
        # Python 3.8 has no set_authorizer(None) reset.
        conn.set_authorizer(lambda *args: sqlite3.SQLITE_OK)

    assert tables == {"session", "message", "part"}


def test_opencode_corrupt_snapshot_leaves_no_copy_and_other_harnesses_report(
    tmp_path,
):
    archive = tmp_path / "archive"
    write_codex_archive(archive)
    snapshot = opencode_snapshot_path(archive)
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(gzip.compress(b"not a sqlite database " * 64))
    config = write_archive_config(tmp_path, archive)
    temp = tmp_path / "tmp"
    temp.mkdir()

    result = run_topic_time(
        config,
        "report",
        "--keywords",
        "pricing",
        "--json",
        "--debug",
        temp=temp,
    )

    assert [r["harness"] for r in json.loads(result.stdout)["per_session"]] == ["codex"]
    assert "read_failed: DatabaseError" in result.stderr
    assert list(temp.iterdir()) == []


def test_opencode_sweeps_only_this_users_stale_snapshot_copies(tmp_path, monkeypatch):
    temp = hermetic_tmp(monkeypatch, tmp_path)
    import_report_module()
    from topic_time.adapters import opencode

    old = temp / "topic-time-opencode-killed"
    fresh = temp / "topic-time-opencode-running"
    other = temp / "unrelated-old"
    for path in (old, fresh, other):
        path.mkdir()
        (path / "opencode.db").write_bytes(b"x")
    stale = 1_000_000_000
    os.utime(old, (stale, stale))
    os.utime(other, (stale, stale))
    monkeypatch.setattr(opencode, "_SWEPT", [])

    opencode._sweep_stale(str(temp))

    assert sorted(p.name for p in temp.iterdir()) == [
        "topic-time-opencode-running",
        "unrelated-old",
    ]


def test_opencode_snapshot_with_several_roots_keeps_them_apart(tmp_path, monkeypatch):
    hermetic_tmp(monkeypatch, tmp_path)
    archive = tmp_path / "archive"

    def second_root(conn, message, part):
        conn.executemany(
            "INSERT INTO session VALUES (?, ?, ?, ?)",
            [
                ("ses_other", None, "/synthetic/other", ms("2026-02-04T09:00:00Z")),
                # Its parent row is gone from the snapshot: a root of its own.
                ("ses_orphan", "ses_gone", "/synthetic/other", 0),
            ],
        )
        for mid, sid, created, tokens in (
            ("o1", "ses_other", "2026-02-04T09:00:05Z", 11),
            ("o2", "ses_orphan", "2026-02-04T09:30:00Z", 13),
        ):
            message(
                mid,
                sid,
                created,
                {
                    "role": "assistant",
                    "modelID": "gpt-5.5",
                    "time": {"created": ms(created)},
                    "tokens": {"input": tokens, "output": 0, "cache": {}},
                },
            )

    write_opencode_archive(archive, tmp_path, second_root)
    import_report_module()
    from topic_time import adapters

    found = {
        d.sid: adapters.parse_session_descriptor(d)
        for d in adapters.discover_session_descriptors(
            archive, enabled_harnesses=["opencode"]
        )
    }

    def inputs(sid):
        return sum(e.usage.input for e in found[sid].events if e.usage)

    assert sorted(found) == ["ses_orphan", "ses_other", "ses_root"]
    assert (inputs("ses_root"), inputs("ses_other"), inputs("ses_orphan")) == (
        400,
        11,
        13,
    )


def test_codex_since_skips_sessions_started_before_the_cutoff(tmp_path):
    archive = tmp_path / "archive"
    day = codex_day(archive)
    for name, ts in (
        ("early", "2026-02-01T10:00:00Z"),
        ("late", "2026-02-05T10:00:00Z"),
    ):
        rows = [
            codex_meta(name, ts),
            rec(ts, "event_msg", {"type": "user_message", "message": "pricing work"}),
            rec(
                ts.replace(":00Z", ":30Z"),
                "response_item",
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "pricing done"}],
                },
            ),
        ]
        (day / f"rollout-{name}.jsonl").write_bytes(jsonl_bytes(rows))
    sessions = codex_sessions(archive)
    assert sessions["late"][0].start_ts_authoritative
    assert sessions["late"][0].start_ts == datetime.fromisoformat(
        "2026-02-05T10:00:00+00:00"
    )
    config = write_archive_config(tmp_path, archive)

    report = json.loads(
        run_topic_time(
            config,
            "report",
            "--keywords",
            "pricing",
            "--since",
            "2026-02-03",
            "--json",
        ).stdout
    )

    assert [r["sid"] for r in report["per_session"]] == ["late"]


def test_codex_gz_copy_wins_whichever_file_comes_first(tmp_path):
    archive = tmp_path / "archive"
    sessions_root = (
        archive / "hosts" / "example-host" / "harnesses" / "codex" / "sessions"
    )
    rows = [codex_meta("dup", "2026-02-02T10:00:00Z")]
    earlier = sessions_root / "2026" / "02" / "02"
    later = sessions_root / "2026" / "02" / "03"
    earlier.mkdir(parents=True)
    later.mkdir(parents=True)
    (earlier / "rollout-dup.jsonl.gz").write_bytes(gzip.compress(jsonl_bytes(rows)))
    (later / "rollout-dup.jsonl").write_bytes(jsonl_bytes(rows))

    descriptor, _session = codex_sessions(archive)["dup"]

    assert descriptor.paths == (earlier / "rollout-dup.jsonl.gz",)


def test_codex_model_falls_back_to_session_meta_then_legacy_default(tmp_path):
    archive = tmp_path / "archive"
    day = codex_day(archive)
    (day / "rollout-meta.jsonl").write_bytes(
        jsonl_bytes(
            [
                codex_meta("meta-model", "2026-02-03T10:00:00Z", model="gpt-5.4"),
                rec("2026-02-03T10:00:01Z", "event_msg", codex_usage(10, 0, 1, 0)),
            ]
        )
    )
    (day / "rollout-none.jsonl").write_bytes(
        jsonl_bytes(
            [
                codex_meta("no-model", "2026-02-03T10:00:00Z"),
                rec("2026-02-03T10:00:01Z", "event_msg", codex_usage(10, 0, 1, 0)),
            ]
        )
    )

    sessions = codex_sessions(archive)

    def models(sid):
        return [e.model for e in sessions[sid][1].events if e.usage]

    assert models("meta-model") == ["gpt-5.4"]
    # aiusage's reader uses the same default for logs that never name a model.
    assert models("no-model") == ["gpt-5"]


def test_codex_link_cycle_keeps_both_threads_in_one_session(tmp_path):
    archive = tmp_path / "archive"
    day = codex_day(archive)
    for name, parent in (("loop-a", "loop-b"), ("loop-b", "loop-a")):
        (day / f"rollout-{name}.jsonl").write_bytes(
            jsonl_bytes(
                [codex_meta(name, "2026-02-03T10:00:00Z", parent_thread_id=parent)]
            )
        )

    sessions = codex_sessions(archive)

    assert list(sessions) == ["loop-a"]
    assert len(sessions["loop-a"][0].paths) == 2


def test_codex_file_without_session_meta_warns_and_others_report(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    write_codex_archive(archive)
    (codex_day(archive) / "rollout-legacy.jsonl").write_bytes(
        jsonl_bytes([{"timestamp": "2026-02-03T10:00:00Z", "type": "message"}])
    )
    (codex_day(archive) / "rollout-broken.jsonl.gz").write_bytes(b"not gzip")
    import_report_module()
    from topic_time.adapters import codex

    warnings = []
    monkeypatch.setattr(
        codex, "emit_warnings", lambda found, debug: warnings.extend(found)
    )
    descriptors = codex.discover_descriptors(archive)

    assert [d.sid for d in descriptors] == ["root-thread"]
    assert sorted(w.code for w in warnings) == [
        "invalid_session_header",
        "read_failed",
    ]


def bad_fork_rows() -> list[dict]:
    return [
        codex_meta("bad-fork", "not-a-time", forked_from_id="parent"),
        rec(
            "2026-02-03T10:00:00Z",
            "event_msg",
            {"type": "task_started", "started_at": epoch("2026-02-03T10:00:00Z")},
        ),
        rec("2026-02-03T10:00:05Z", "event_msg", codex_usage(100, 0, 10, 0)),
    ]


def test_aiusage_reader_skips_a_fork_without_boundary(tmp_path):
    root = tmp_path / "codex-home" / Path(*CODEX_DAY)
    root.mkdir(parents=True)
    (root / "rollout-bad.jsonl").write_bytes(jsonl_bytes(bad_fork_rows()))

    out = json.loads(
        subprocess.run(
            [
                str(ROOT / "aiusage" / "readers" / "codex-reader.py"),
                "--root",
                str(tmp_path / "codex-home"),
                "--since",
                "20260203",
                "--until",
                "20260203",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
            env={**os.environ, "TZ": "UTC"},
        ).stdout
    )

    assert out["daily"] == []
    assert out["stats"]["replayed_fork_usage"] == 1


def opencode_forks(conn, message, part):
    """A fork of ses_root, then a fork of that fork with one reply of its own."""
    rows = conn.execute(
        "SELECT id, time_created, data FROM message WHERE session_id = 'ses_root'"
    ).fetchall()
    parts = conn.execute(
        "SELECT id, message_id, time_created, data FROM part "
        "WHERE session_id = 'ses_root'"
    ).fetchall()
    for fork, created in (("a", "2026-02-04T09:00:00Z"), ("b", "2026-02-05T09:00:00Z")):
        sid = f"ses_fork_{fork}"
        conn.execute(
            "INSERT INTO session VALUES (?, NULL, '/synthetic/opencode-project', ?)",
            (sid, ms(created)),
        )
        for mid, stamp, data in rows:
            conn.execute(
                "INSERT INTO message VALUES (?, ?, ?, ?)",
                (f"{mid}{fork}", sid, stamp, data),
            )
        for pid, mid, stamp, data in parts:
            conn.execute(
                "INSERT INTO part VALUES (?, ?, ?, ?, ?)",
                (f"{pid}{fork}", f"{mid}{fork}", sid, stamp, data),
            )
    start, end = "2026-02-05T09:00:10Z", "2026-02-05T09:00:20Z"
    for mid, role, stamp, text in (
        ("n1", "user", start, "More pricing work"),
        ("n2", "assistant", end, "pricing done"),
    ):
        data = {"role": role, "time": {"created": ms(stamp)}}
        if role == "assistant":
            data["time"]["completed"] = ms(stamp)
            data["tokens"] = {"input": 7, "output": 0, "cache": {}}
        message(mid, "ses_fork_b", stamp, data)
        part(f"{mid}-text", mid, "ses_fork_b", stamp, {"type": "text", "text": text})


@pytest.mark.parametrize("original_deleted", [False, True])
def test_opencode_fork_history_counts_once(tmp_path, monkeypatch, original_deleted):
    hermetic_tmp(monkeypatch, tmp_path)
    archive = tmp_path / "archive"

    def forks(conn, message, part):
        opencode_forks(conn, message, part)
        if original_deleted:
            for table, column in (
                ("part", "session_id"),
                ("message", "session_id"),
                ("session", "id"),
            ):
                conn.execute(
                    f"DELETE FROM {table} WHERE {column} IN ('ses_root', 'ses_child')"
                )

    write_opencode_archive(archive, tmp_path, forks)
    topic_report = import_report_module()
    topic_report.set_archive_root(archive)
    topic_report.set_session_data_dir(tmp_path / "no-session-analyzer-db")
    topic_report.configure_harnesses({})

    out = topic_report.run_report(["pricing"], None, None)

    history = "ses_fork_a" if original_deleted else "ses_root"
    rows = {row["sid"]: row for row in out["per_session"]}
    assert set(rows) == {history, "ses_fork_b"}
    assert rows["ses_fork_b"]["tokens"]["input"] == 7
    assert rows["ses_fork_b"]["user_prompt_count"] == 1
    assert rows["ses_fork_b"]["session_totals"]["active_min"] == 0
    # ses_root also holds its child's 100 tokens.
    history_input = 300 if original_deleted else 400
    assert out["total_tokens"]["input"] == history_input + 7


def test_opencode_prompts_sent_at_the_same_time_are_not_copies(tmp_path, monkeypatch):
    hermetic_tmp(monkeypatch, tmp_path)
    archive = tmp_path / "archive"
    stamp = "2026-02-06T10:00:00Z"

    def parallel(conn, message, part):
        for name in ("x", "y"):
            conn.execute(
                "INSERT INTO session VALUES (?, NULL, '/synthetic/p', ?)",
                (f"ses_{name}", ms(stamp)),
            )
            data = {"role": "user", "time": {"created": ms(stamp)}}
            message(f"m{name}", f"ses_{name}", stamp, data)

    snapshot = write_opencode_archive(archive, tmp_path, parallel)
    import_report_module()
    from topic_time.adapters import opencode

    conn = opencode._connect(snapshot, [], None)
    assert conn is not None
    assert opencode._copied_messages(conn, snapshot) == set()


def test_opencode_sweep_spares_symlinks_and_other_users(tmp_path, monkeypatch):
    temp = hermetic_tmp(monkeypatch, tmp_path)
    import_report_module()
    from topic_time.adapters import opencode

    target = tmp_path / "keep"
    target.mkdir()
    (target / "sentinel").write_bytes(b"x")
    link = temp / "topic-time-opencode-link"
    link.symlink_to(target)
    mine = temp / "topic-time-opencode-mine"
    mine.mkdir()
    stale = 1_000_000_000
    os.utime(mine, (stale, stale))
    os.utime(link, (stale, stale), follow_symlinks=False)
    monkeypatch.setattr(opencode, "_SWEPT", [])

    # A stale prefixed symlink is never followed or removed.
    opencode._sweep_stale(str(temp))

    assert link.is_symlink()
    assert (target / "sentinel").exists()
    assert not mine.exists()

    mine.mkdir()
    os.utime(mine, (stale, stale))
    real_uid = os.getuid()
    monkeypatch.setattr(opencode, "_SWEPT", [])
    # Seen as another user's directory: kept.
    monkeypatch.setattr(opencode.os, "getuid", lambda: real_uid + 1)

    opencode._sweep_stale(str(temp))

    assert mine.exists()


def test_opencode_sigterm_during_open_still_removes_the_copy(tmp_path, monkeypatch):
    import signal

    temp = hermetic_tmp(monkeypatch, tmp_path)
    archive = tmp_path / "archive"
    snapshot = write_opencode_archive(archive, tmp_path)
    import_report_module()
    from topic_time.adapters import opencode

    real_connect = opencode.sqlite3.connect

    def connect_then_terminate(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        os.kill(os.getpid(), signal.SIGTERM)
        return conn

    monkeypatch.setattr(opencode.sqlite3, "connect", connect_then_terminate)
    before = signal.getsignal(signal.SIGTERM)

    try:
        opencode._open_snapshot(snapshot, [])
    except SystemExit as exc:
        assert exc.code == 128 + signal.SIGTERM
    else:  # pragma: no cover - defensive
        raise AssertionError("SIGTERM should end the run")

    assert list(temp.iterdir()) == []
    assert signal.getsignal(signal.SIGTERM) is before


def test_opencode_open_keeps_ignoring_sighup_under_nohup(tmp_path, monkeypatch):
    import signal

    hermetic_tmp(monkeypatch, tmp_path)
    snapshot = write_opencode_archive(tmp_path / "archive", tmp_path)
    import_report_module()
    from topic_time.adapters import opencode

    real_connect = opencode.sqlite3.connect

    def connect_then_hang_up(*args, **kwargs):
        os.kill(os.getpid(), signal.SIGHUP)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(opencode.sqlite3, "connect", connect_then_hang_up)
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        conn = opencode._open_snapshot(snapshot, [])
        assert conn is not None
        conn.close()
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, before)


def test_opencode_parent_cycle_keeps_its_sessions(tmp_path, monkeypatch):
    hermetic_tmp(monkeypatch, tmp_path)
    archive = tmp_path / "archive"

    def cycle(conn, message, part):
        conn.executemany(
            "INSERT INTO session VALUES (?, ?, ?, ?)",
            [
                ("ses_loop_a", "ses_loop_b", "/synthetic/loop", 0),
                ("ses_loop_b", "ses_loop_a", "/synthetic/loop", 0),
            ],
        )

    write_opencode_archive(archive, tmp_path, cycle)
    import_report_module()
    from topic_time.adapters import opencode

    assert [d.sid for d in opencode.discover_descriptors(archive)] == [
        "ses_loop_a",
        "ses_root",
    ]


def test_show_with_harness_reads_only_that_harness(tmp_path):
    archive = tmp_path / "archive"
    write_codex_archive(archive)
    write_opencode_archive(archive, tmp_path)
    temp = tmp_path / "tmp"
    temp.mkdir()
    config = write_archive_config(tmp_path, archive)

    shown = run_topic_time(
        config, "show", "root-thread", "--harness", "codex", "--debug", temp=temp
    )
    disabled = write_archive_config(tmp_path, archive, {"codex": {"enabled": False}})
    missing = run_topic_time(
        disabled, "show", "root-thread", "--harness", "codex", temp=temp
    )

    assert json.loads(shown.stdout)["harness"] == "codex"
    # Two Codex thread files; the OpenCode snapshot is never opened.
    assert debug_counts(shown.stderr)["files_opened"] == 4
    assert "opencode" not in shown.stderr
    assert json.loads(missing.stdout).get("harness") is None


def test_codex_root_falls_back_to_the_archived_parent(tmp_path):
    archive = tmp_path / "archive"
    day = codex_day(archive)
    (day / "rollout-parent.jsonl").write_bytes(
        jsonl_bytes([codex_meta("parent", "2026-02-03T10:00:00Z")])
    )
    # Its session_id root was never archived, but its direct parent was.
    (day / "rollout-review.jsonl").write_bytes(
        jsonl_bytes(
            [
                codex_meta(
                    "review",
                    "2026-02-03T10:05:00Z",
                    session_id="unarchived-root",
                    parent_thread_id="parent",
                )
            ]
        )
    )

    sessions = codex_sessions(archive)

    assert list(sessions) == ["parent"]
    assert len(sessions["parent"][0].paths) == 2


def test_codex_repeat_behind_an_info_less_record_is_still_skipped(tmp_path):
    archive = tmp_path / "archive"
    usage = codex_usage(10, 0, 1, 0)
    rows = [
        codex_meta("t", "2026-02-03T10:00:00Z"),
        rec("2026-02-03T10:00:01Z", "turn_context", {"model": "gpt-5.5"}),
        rec("2026-02-03T10:00:02Z", "event_msg", usage),
        rec("2026-02-03T10:00:03Z", "event_msg", {"type": "token_count", "info": None}),
        rec("2026-02-03T10:00:04Z", "event_msg", usage),
    ]
    (codex_day(archive) / "rollout-t.jsonl").write_bytes(jsonl_bytes(rows))
    reader = subprocess.run(
        [
            str(ROOT / "aiusage" / "readers" / "codex-reader.py"),
            "--root",
            str(
                archive / "hosts" / "example-host" / "harnesses" / "codex" / "sessions"
            ),
            "--since",
            "20260203",
            "--until",
            "20260203",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env={**os.environ, "TZ": "UTC"},
    )

    _descriptor, session = codex_sessions(archive)["t"]

    assert sum(e.usage.input for e in session.events if e.usage) == 10
    assert json.loads(reader.stdout)["daily"][0]["input_tokens"] == 10


def test_cost_is_unknown_without_a_price_list(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    write_claude_session(
        archive, "example-host", "synthetic-project", "unpriced", "needle"
    )
    topic_report = import_report_module()
    topic_report.set_archive_root(archive)
    topic_report.set_session_data_dir(tmp_path / "no-session-analyzer-db")
    topic_report.configure_harnesses({})
    missing = tmp_path / "absent" / "litellm_pricing.json"
    monkeypatch.setattr(topic_report, "PRICING_PATH", missing)
    monkeypatch.setattr(topic_report, "_PRICING_CACHE", None)

    report = topic_report.run_report(["needle"], None, None)

    row = report["per_session"][0]
    assert (row["cost_usd"], row["cost_unpriced"]) == (0.0, True)
    assert report["total_cost_unpriced"] is True
    notice = report["pricing_notice"]
    assert str(missing) in notice
    assert "aiusage sync --refresh-pricing" in notice
    assert "no LiteLLM price list" in notice
    markdown = topic_report.render_markdown(report)
    assert notice in markdown
    total_line = next(ln for ln in markdown.splitlines() if "Total (in-window)" in ln)
    assert "?" in total_line
    assert "$" not in total_line


def test_partly_priced_total_is_a_lower_bound(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    write_claude_session(
        archive, "example-host", "synthetic-project", "priced", "needle"
    )
    write_jsonl(
        archive / "hosts" / "example-host" / "projects" / "other" / "odd.jsonl",
        [
            {
                "type": "user",
                "timestamp": "2026-02-03T10:00:00Z",
                "message": {"content": "needle prompt"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-02-03T10:02:00Z",
                "message": {
                    "content": [{"type": "text", "text": "needle response"}],
                    "model": "synthetic-unlisted-model",
                    "usage": {"input_tokens": 10, "output_tokens": 10},
                },
            },
        ],
    )
    topic_report = import_report_module()
    topic_report.set_archive_root(archive)
    topic_report.set_session_data_dir(tmp_path / "no-session-analyzer-db")
    topic_report.configure_harnesses({})
    monkeypatch.setattr(
        topic_report,
        "_PRICING_CACHE",
        {"gpt-5": {"input_cost_per_token": 0.1, "output_cost_per_token": 0.2}},
    )

    report = topic_report.run_report(["needle"], None, None)

    by_sid = {row["sid"]: row for row in report["per_session"]}
    assert (by_sid["priced"]["cost_usd"], by_sid["priced"]["cost_unpriced"]) == (
        3.0,
        False,
    )
    assert by_sid["odd"]["cost_unpriced"] is True
    assert (report["total_cost_usd"], report["total_cost_unpriced"]) == (3.0, True)
    assert "synthetic-unlisted-model" in report["pricing_notice"]
    markdown = topic_report.render_markdown(report)
    total_line = next(ln for ln in markdown.splitlines() if "Total (in-window)" in ln)
    assert "≥$3.00" in total_line


def test_price_lookup_mirrors_aiusage_and_never_guesses(monkeypatch):
    topic_report = import_report_module()
    monkeypatch.setattr(
        topic_report,
        "_PRICING_CACHE",
        {
            "gpt-5.5": {
                "input_cost_per_token": 1e-6,
                "input_cost_per_token_priority": 2e-6,
                "output_cost_per_token": 3e-6,
            },
            "claude-opus-other": {"input_cost_per_token": 5e-6},
            "zero-stub": {"input_cost_per_token": 0.0},
        },
    )

    # Tier override: gpt-5.5-fast is gpt-5.5 at the priority tier.
    assert topic_report._price_for_model("gpt-5.5-fast")["input_cost_per_token"] == 2e-6
    # Alias: codex-auto-review prices as gpt-5.5.
    assert (
        topic_report._price_for_model("codex-auto-review")["input_cost_per_token"]
        == 1e-6
    )
    # No family fallback, no built-in rate, zero-rate stubs skipped.
    assert topic_report._price_for_model("claude-opus-synthetic") is None
    assert topic_report._price_for_model("gpt-5") is None
    assert topic_report._price_for_model("zero-stub") is None


def test_topic_time_config_contract_worked_example_and_init_doctor(tmp_path):
    import re

    env = dict(
        os.environ,
        AI_DEV_TOOLS_CONFIG_HOME=str(tmp_path / "cfg"),
        AI_DEV_TOOLS_DATA_HOME=str(tmp_path / "data"),
    )
    (tmp_path / "data" / "session-archive").mkdir(parents=True)

    subprocess.run(
        [str(TOPIC_TIME), "init"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    cfg_path = tmp_path / "cfg" / "topic-time" / "config.json"
    data_dir = tmp_path / "data" / "topic-time"
    assert cfg_path.is_file()
    assert (data_dir.stat().st_mode & 0o777) == 0o700

    doctor_default = subprocess.run(
        [str(TOPIC_TIME), "doctor"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert f"ok config: {cfg_path}" in doctor_default.stdout
    assert "ok keys changed from defaults: none (all defaults)" in doctor_default.stdout
    assert doctor_default.stderr == ""

    empty_cfg = tmp_path / "empty.json"
    empty_cfg.write_text("{}\n", encoding="utf-8")
    empty_doc = subprocess.run(
        [str(TOPIC_TIME), "doctor", "--config", str(empty_cfg)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert empty_doc.stderr == ""

    unknown_cfg = tmp_path / "unknown.json"
    unknown_cfg.write_text(
        json.dumps({"bogus": 1, "jira": {"extra": True}, "logging": {"foo": 2}}),
        encoding="utf-8",
    )
    unknown_doc = subprocess.run(
        [str(TOPIC_TIME), "doctor", "--config", str(unknown_cfg)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert "unknown config key 'bogus'" in unknown_doc.stderr
    assert "unknown config key 'jira.extra'" in unknown_doc.stderr
    assert "unknown config key 'logging.foo'" in unknown_doc.stderr

    ref = (
        ROOT
        / "topic-time"
        / "skills"
        / "topic-time"
        / "references"
        / "configuration.md"
    ).read_text(encoding="utf-8")
    blocks = re.findall(r"^```json[ \t]*\n(.*?)^```[ \t]*$", ref, re.M | re.S)
    assert blocks
    worked = tmp_path / "worked.json"
    worked.write_text(blocks[0], encoding="utf-8")
    worked_doc = subprocess.run(
        [str(TOPIC_TIME), "doctor", "--config", str(worked)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert worked_doc.stderr == ""
    assert "jira.expand" in worked_doc.stdout


def test_pi_fork_uses_archived_entry_ids_with_invalid_or_late_header(tmp_path):
    archive = tmp_path / "archive"
    parent = pi_rows("parent", "copiedfork")
    write_pi_session(archive, "example-host", "prefix", "parent", parent)
    for sid, timestamp in [
        ("invalid-clock", "not-a-time"),
        ("clock-regressed", "2026-02-03T11:00:00Z"),
    ]:
        child = pi_rows(
            sid, "freshfork", parent_session="/synthetic/prefix/parent.jsonl"
        )
        child[0]["timestamp"] = timestamp
        for row in child[1:]:
            row["id"] += "-new"
        write_pi_session(
            archive, "example-host", "prefix", sid, [child[0], *parent[1:], *child[1:]]
        )

    config = write_archive_config(tmp_path, archive)
    result = run_topic_time(config, "report", "--keywords", "freshfork", "--json")
    assert {row["sid"] for row in json.loads(result.stdout)["per_session"]} == {
        "invalid-clock",
        "clock-regressed",
    }
    result = run_topic_time(config, "report", "--keywords", "copiedfork", "--json")
    assert {row["sid"] for row in json.loads(result.stdout)["per_session"]} == {
        "parent"
    }


def test_pi_malformed_numeric_fields_do_not_prevent_later_usage(tmp_path):
    archive = tmp_path / "archive"
    rows = pi_rows("pi-numeric", "numeric")
    bad = rows[3]["message"]
    bad["usage"].update(input=float("inf"), output=-20, cost={"total": "NaN"})
    bad["timestamp"] = True
    rows[3]["timestamp"] = "0001-01-01T00:00:00+01:00"
    write_pi_session(archive, "example-host", "pi-project", "pi-numeric", rows)
    import_report_module()
    from topic_time.adapters import pi

    [session] = pi.discover(archive)
    assert any(warning.code == "malformed_usage" for warning in session.warnings)
    event = next(event for event in session.events if event.usage and event.line == 4)
    assert event.ts is None
    assert (event.usage.input, event.usage.output, event.usage.cost_usd) == (0, 0, None)
    later = next(event for event in session.events if event.usage and event.line == 5)
    assert (later.usage.input, later.usage.output, later.usage.cache_read) == (
        200,
        50,
        10,
    )


def test_archive_read_warnings_and_invalid_records_preserve_healthy_sessions(tmp_path):
    archive = tmp_path / "archive"
    write_claude_session(archive, "example-host", "project", "healthy", "survives")
    project = archive / "hosts" / "example-host" / "projects" / "project"
    path = project / "healthy.jsonl"
    original = path.read_bytes()
    path.write_bytes(
        b"[]\n"
        b'{"type":"user","timestamp":"2026-02-03T08:00:00Z","message":{"content":"\xffbadbyte"}}\n'
        b'{"type":"system","timestamp":"2026-02-03T08:01:00Z","durationMs":Infinity}\n'
        + original
    )
    (project / "broken.jsonl.gz").write_bytes(b"not gzip")
    os.mkfifo(project / "nonregular.jsonl")
    config = write_archive_config(tmp_path, archive)
    result = run_topic_time(
        config, "report", "--keywords", "survives,badbyte", "--json"
    )
    assert {row["sid"] for row in json.loads(result.stdout)["per_session"]} == {
        "healthy"
    }
    assert "read_failed" in result.stderr
    debug = run_topic_time(
        config, "report", "--keywords", "badbyte", "--json", "--debug"
    )
    assert json.loads(debug.stdout)["per_session"] == []
    # The bad bytes keep the line out of the report, not out of the raw search.
    assert "malformed_json" in debug.stderr
    assert debug_counts(debug.stderr)["sessions_skipped_search"] == 0
    other = run_topic_time(
        config, "report", "--keywords", "absent", "--json", "--debug"
    )
    assert "malformed_json" not in other.stderr
    assert "read_failed" in other.stderr
    assert debug_counts(other.stderr)["sessions_skipped_search"] == 1


def test_codex_fork_uses_outer_timestamp_and_whole_second_start(tmp_path):
    archive = tmp_path / "archive"
    fork_ts = "2026-02-03T10:00:00.500Z"
    start_epoch = int(
        datetime.fromisoformat(fork_ts.replace("Z", "+00:00")).timestamp()
    )
    rows = [
        codex_meta("child", fork_ts, forked_from_id="parent", timestamp="invalid"),
        codex_meta("parent", "2026-02-03T09:00:00Z"),
        rec(
            "2026-02-03T10:00:00.250Z",
            "event_msg",
            {"type": "task_started", "started_at": start_epoch},
        ),
        rec(
            fork_ts,
            "event_msg",
            {"type": "user_message", "message": "inherited replay"},
        ),
        rec(fork_ts, "event_msg", {"type": "task_started", "started_at": start_epoch}),
        rec(fork_ts, "event_msg", {"type": "user_message", "message": "fresh prompt"}),
    ]
    write_jsonl(codex_day(archive) / "fork.jsonl", rows)
    descriptor, session = codex_sessions(archive)["child"]
    assert descriptor.start_ts is not None
    assert [
        surface.text for event in session.events for surface in event.text_surfaces
    ] == ["fresh prompt"]


def test_doctor_checks_jira_config_and_report_warns_once(tmp_path):
    config = write_config(tmp_path)
    data = json.loads(config.read_text())
    data["jira"] = {"expand": "false"}
    data["synthetic_unknown"] = True
    config.write_text(json.dumps(data))
    env = {"AI_DEV_TOOLS_DATA_HOME": str(tmp_path / "data")}
    doctor = run_topic_time(config, "doctor", env=env, check=False)
    assert doctor.returncode != 0
    assert "jira.expand" in doctor.stdout
    report = run_topic_time(
        config, "report", "--keywords", "pricing", env=env, check=False
    )
    assert report.returncode != 0
    assert report.stderr.count("synthetic_unknown") == 1


def test_branch_ticket_needs_full_ticket_key(tmp_path):
    archive = tmp_path / "archive"
    write_claude_session(archive, "example-host", "project", "neighbor", "unrelated")
    path = (
        archive / "hosts" / "example-host" / "projects" / "project" / "neighbor.jsonl"
    )
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows[0]["gitBranch"] = "feat/DEMO-123-change"
    write_jsonl(path, rows)
    config = write_archive_config(tmp_path, archive)
    for keyword, expected in [("DEMO-12", 0), ("DEMO-123", 1)]:
        result = run_topic_time(config, "report", "--keywords", keyword, "--json")
        assert json.loads(result.stdout)["kept"] == expected


def test_jira_unique_credit_splits_unrelated_top_level_keywords(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    write_claude_session(archive, "example-host", "project", "both", "DEMO-12 DEMO-34")
    report = import_report_module()
    report.set_archive_root(archive)
    report.set_session_data_dir(tmp_path / "empty")
    report.configure_harnesses({})
    monkeypatch.setattr(report, "expand_jira_parents", lambda keys, _parents: keys)
    monkeypatch.setattr(report, "_read_jira_config", lambda: (None, None))
    result = report.run_report(["DEMO-12", "DEMO-34"], None, None, jira=True)
    assert [row["sessions"] for row in result["per_keyword_unique"]] == [0.5, 0.5]


def test_empty_archive_window_respects_since_and_wide_cells_align():
    import_report_module()
    from topic_time import render

    report = {
        "since": "2026-02-04",
        "per_day_active": {},
        "jira_metadata": {
            "DEMO-1": {
                "worklogs": [
                    {"started": "2026-02-03", "timeSpentSeconds": 120},
                    {"started": "2026-02-04", "timeSpentSeconds": 60},
                ]
            }
        },
    }
    assert render._logged_seconds_for_key(report, "DEMO-1") == 60
    lines = render._ascii_table(
        ["Name", "Min"], [["日本語", "1"], ["ASCIIZ", "2"]]
    ).splitlines()
    assert "│ 日本語 │ 1" in lines[3]
    assert "│ ASCIIZ │ 2" in lines[4]
    report["total_active_min"] = 20
    assert "branches list" not in render._render_coverage_line(report)


def test_topic_time_first_run_uses_defaults_and_reports_archive_separately(tmp_path):
    env = dict(
        os.environ,
        AI_DEV_TOOLS_CONFIG_HOME=str(tmp_path / "cfg"),
        AI_DEV_TOOLS_DATA_HOME=str(tmp_path / "data"),
    )

    def run(*args):
        return subprocess.run(
            [str(TOPIC_TIME), *args],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=10,
        )

    missing = run("doctor")
    assert missing.returncode == 1
    assert "using built-in defaults" in missing.stdout
    assert "missing archive-root" in missing.stdout
    assert "session-archive sync" in missing.stdout

    report_args = ("report", "--keywords", "synthetic", "--no-jira", "--json")
    missing_report = run(*report_args)
    assert missing_report.returncode == 1
    assert "session-archive sync" in missing_report.stderr

    (tmp_path / "data" / "session-archive").mkdir()
    assert run("doctor").returncode == 0
    assert run("paths").returncode == 0
    result = run(*report_args)
    assert result.returncode == 0
    assert json.loads(result.stdout)["per_session"] == []
    candidates = run("candidates", "--keywords", "synthetic")
    assert candidates.returncode == 0
    assert json.loads(candidates.stdout) == []
    shown = run("show", "synthetic-session")
    assert shown.returncode == 0
    assert json.loads(shown.stdout)["missing"]
    timed = run("time", "synthetic-session")
    assert json.loads(timed.stdout)["missing"] == ["synthetic-session"]
    assert not (tmp_path / "cfg").exists()

    bad = tmp_path / "bad.json"
    link = tmp_path / "cfg" / "topic-time" / "config.json"
    link.parent.mkdir(parents=True)
    link.symlink_to(bad)
    assert "config file not found" in run("doctor").stdout
    assert run(*report_args).returncode == 2
    assert "config file not found" in run("doctor", "--config", str(bad)).stdout
    assert run(*report_args, "--config", str(bad)).returncode == 2
    bad.write_text("[")
    invalid = run("doctor", "--config", str(bad))
    assert invalid.returncode == 1
    assert "error config" in invalid.stdout
    assert run(*report_args, "--config", str(bad)).returncode == 2
