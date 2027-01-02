"""Shared fixtures and import paths for t3-watchdog tests."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "t3-watchdog"
for _p in (str(PLUGIN), str(PLUGIN / "lib")):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def create_synthetic_t3_db(
    db_path: Path,
    *,
    projects: list[tuple[str, str, str]] | None = None,
    threads: list[dict[str, object]] | None = None,
    runs: list[dict[str, object]] | None = None,
    item_counts: dict[str, int] | None = None,
    pull_requests: list[dict[str, object]] | None = None,
    messages: list[dict[str, object]] | None = None,
    runtime_requests: list[tuple[str, str, str | None]] | None = None,
) -> Path:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE projection_projects (
            project_id TEXT, title TEXT, workspace_root TEXT, archived_at TEXT, deleted_at TEXT
        );
        CREATE TABLE orchestration_v2_projection_threads (
            thread_id TEXT, project_id TEXT, title TEXT, created_at TEXT,
            updated_at TEXT, archived_at TEXT, deleted_at TEXT, payload_json TEXT
        );
        CREATE TABLE orchestration_v2_projection_runs (
            run_id TEXT, thread_id TEXT, ordinal INTEGER, status TEXT,
            requested_at TEXT, completed_at TEXT, payload_json TEXT
        );
        CREATE TABLE orchestration_v2_projection_thread_item_counts (
            thread_id TEXT, item_count INTEGER
        );
        CREATE TABLE orchestration_v2_projection_messages (
            thread_id TEXT, role TEXT, created_at TEXT, payload_json TEXT
        );
        CREATE TABLE orchestration_v2_projection_runtime_requests (
            thread_id TEXT, status TEXT, resolved_at TEXT
        );
        CREATE TABLE projection_thread_pull_requests (
            thread_id TEXT, repository TEXT, number INTEGER, url TEXT, snapshot_json TEXT
        );
        """
    )
    for pid, title, root in projects or []:
        conn.execute(
            "INSERT INTO projection_projects VALUES (?, ?, ?, NULL, NULL)",
            (pid, title, root),
        )
    for th in threads or []:
        conn.execute(
            "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                th["thread_id"],
                th["project_id"],
                th["title"],
                th.get("created_at", "2026-01-01T00:00:00Z"),
                th.get("updated_at", "2026-01-01T00:00:00Z"),
                th.get("archived_at"),
                th.get("deleted_at"),
                json.dumps(th.get("payload", {})),
            ),
        )
    for r in runs or []:
        conn.execute(
            "INSERT INTO orchestration_v2_projection_runs VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                r["run_id"],
                r["thread_id"],
                r.get("ordinal", 1),
                r["status"],
                r.get("requested_at", "2026-01-01T00:00:00Z"),
                r.get("completed_at"),
                json.dumps(r.get("payload", {})),
            ),
        )
    for tid, cnt in (item_counts or {}).items():
        conn.execute(
            "INSERT INTO orchestration_v2_projection_thread_item_counts VALUES (?, ?)",
            (tid, cnt),
        )
    for pr in pull_requests or []:
        conn.execute(
            "INSERT INTO projection_thread_pull_requests VALUES (?, ?, ?, ?, ?)",
            (
                pr["thread_id"],
                pr["repository"],
                pr.get("number", 1),
                pr.get("url", "https://github.com/example/service/pull/1"),
                json.dumps(pr.get("snapshot", {})),
            ),
        )
    for msg in messages or []:
        conn.execute(
            "INSERT INTO orchestration_v2_projection_messages VALUES (?, ?, ?, ?)",
            (
                msg["thread_id"],
                msg["role"],
                msg.get("created_at", "2026-01-01T00:00:00Z"),
                json.dumps({"text": msg.get("text", "")}),
            ),
        )
    for tid, status, resolved in runtime_requests or []:
        conn.execute(
            "INSERT INTO orchestration_v2_projection_runtime_requests VALUES (?, ?, ?)",
            (tid, status, resolved),
        )
    conn.commit()
    conn.close()
    return db_path
