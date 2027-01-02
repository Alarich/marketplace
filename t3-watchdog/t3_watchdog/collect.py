"""Read-only T3 Code telemetry, optional SSH peer, capacity, and quota collector."""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

REQUIRED_TABLES: dict[str, set[str]] = {
    "projection_projects": {
        "project_id",
        "title",
        "workspace_root",
        "archived_at",
        "deleted_at",
    },
    "orchestration_v2_projection_threads": {
        "thread_id",
        "project_id",
        "title",
        "created_at",
        "updated_at",
        "archived_at",
        "deleted_at",
        "payload_json",
    },
    "orchestration_v2_projection_runs": {
        "run_id",
        "thread_id",
        "ordinal",
        "status",
        "requested_at",
        "completed_at",
        "payload_json",
    },
    "orchestration_v2_projection_thread_item_counts": {"thread_id", "item_count"},
    "orchestration_v2_projection_messages": {
        "thread_id",
        "role",
        "created_at",
        "payload_json",
    },
    "orchestration_v2_projection_runtime_requests": {
        "thread_id",
        "status",
        "resolved_at",
    },
    "projection_thread_pull_requests": {
        "thread_id",
        "repository",
        "number",
        "url",
        "snapshot_json",
    },
}

REMOTE_SNAPSHOT_SCRIPT = r"""
import base64, json, os, re, sqlite3, subprocess, sys
from contextlib import closing
from pathlib import Path

ORIGIN_URL_RE = re.compile(r"(?:git@[^:]+:|ssh://[^/]+/|https?://[^/]+/)([^/\s]+/[^/\s]+?)(?:\.git)?/?$")

def git_origin_slug(workspace_root):
    if not workspace_root:
        return ""
    try:
        git_entry = Path(workspace_root) / ".git"
        cfg_file = None
        if git_entry.is_dir():
            cand = git_entry / "config"
            cfg_file = cand if cand.is_file() else None
        elif git_entry.is_file():
            text = git_entry.read_text(encoding="utf-8")
            if not text.startswith("gitdir:"):
                return ""
            gitdir = Path(text.split(":", 1)[1].strip())
            if not gitdir.is_absolute():
                gitdir = (git_entry.parent / gitdir).resolve()
            common_file = gitdir / "commondir"
            if common_file.is_file():
                common = Path(common_file.read_text(encoding="utf-8").strip())
                if not common.is_absolute():
                    common = (gitdir / common).resolve()
                cand = common / "config"
                if cand.is_file():
                    cfg_file = cand
            if cfg_file is None:
                cand = gitdir / "config"
                cfg_file = cand if cand.is_file() else None
        if cfg_file is None:
            return ""
        lines = cfg_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    in_origin = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_origin = stripped.lower() == '[remote "origin"]'
            continue
        if in_origin and stripped.lower().startswith("url"):
            _, sep, val = stripped.partition("=")
            if sep:
                m = ORIGIN_URL_RE.match(val.strip())
                if m:
                    return m.group(1).lower()
    return ""

def read_git_head(path):
    try:
        if not path or not os.path.isdir(path):
            return None, None
        proc = subprocess.run(
            ["git", "-C", path, "log", "-1", "--format=%H%n%cI"],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, None
    if proc.returncode != 0:
        return None, None
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    return (lines[0], lines[1] if len(lines) > 1 else None) if lines else (None, None)

t3_home = Path(os.path.expanduser(sys.argv[1]))
userdata = t3_home / "userdata"
db_path = userdata / "statev2.sqlite"
if not db_path.is_file():
    print(json.dumps({"ok": False, "error": "missing_db"}))
    sys.exit(0)
env_id_file = userdata / "environment-id"
env_id = env_id_file.read_text(encoding="utf-8").strip() if env_id_file.is_file() else ""
uri = db_path.resolve().as_uri() + "?mode=ro"
required = json.loads(base64.b64decode(sys.argv[2]).decode("utf-8"))
open_filter = "SELECT thread_id FROM orchestration_v2_projection_threads WHERE archived_at IS NULL AND deleted_at IS NULL"
try:
    with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, cols in required.items():
            if table not in tables:
                print(json.dumps({"ok": False, "error": "missing_table:" + table}))
                sys.exit(0)
            present = {r[1] for r in conn.execute("PRAGMA table_info(" + table + ")")}
            missing = set(cols) - present
            if missing:
                print(json.dumps({"ok": False, "error": "missing_columns:" + table + ":" + str(sorted(missing))}))
                sys.exit(0)
        projects = [dict(r) for r in conn.execute(
            "SELECT project_id, title, workspace_root, archived_at, deleted_at FROM projection_projects"
        )]
        proj_roots = {p["project_id"]: p.get("workspace_root") or "" for p in projects}
        origin_slugs = {}
        for p in projects:
            slug = git_origin_slug(p.get("workspace_root") or "")
            if slug:
                origin_slugs[p["project_id"]] = slug
        threads = [dict(r) for r in conn.execute(
            "SELECT thread_id, project_id, title, created_at, updated_at, archived_at, deleted_at, payload_json "
            "FROM orchestration_v2_projection_threads WHERE archived_at IS NULL AND deleted_at IS NULL"
        )]
        counts = {r["thread_id"]: r["item_count"] for r in conn.execute(
            "SELECT thread_id, item_count FROM orchestration_v2_projection_thread_item_counts "
            "WHERE thread_id IN (" + open_filter + ")"
        )}
        runs_by_thread = {}
        for r in conn.execute(
            "SELECT run_id, thread_id, ordinal, status, requested_at, completed_at, payload_json "
            "FROM orchestration_v2_projection_runs "
            "WHERE thread_id IN (" + open_filter + ") ORDER BY thread_id, ordinal ASC"
        ):
            tid = r["thread_id"]
            bucket = runs_by_thread.setdefault(tid, [])
            bucket.append(dict(r))
            if len(bucket) > 40:
                del bucket[:-40]
        prs_by_thread = {}
        for r in conn.execute(
            "SELECT thread_id, repository, number, url, snapshot_json FROM projection_thread_pull_requests "
            "WHERE thread_id IN (" + open_filter + ")"
        ):
            prs_by_thread.setdefault(r["thread_id"], []).append(dict(r))
        pending_reqs = {}
        for r in conn.execute(
            "SELECT thread_id, COUNT(*) AS cnt FROM orchestration_v2_projection_runtime_requests "
            "WHERE resolved_at IS NULL AND status IN ('pending','open','waiting') "
            "AND thread_id IN (" + open_filter + ") GROUP BY thread_id"
        ):
            pending_reqs[r["thread_id"]] = r["cnt"]
        msgs_by_thread = {}
        git_heads = {}
        head_cache = {}
        for t in threads:
            tid = t["thread_id"]
            first_user = [dict(r) for r in conn.execute(
                "SELECT role, created_at, payload_json FROM orchestration_v2_projection_messages "
                "WHERE thread_id = ? AND role = 'user' ORDER BY created_at ASC LIMIT 3",
                (tid,),
            )]
            recent = [dict(r) for r in conn.execute(
                "SELECT role, created_at, payload_json FROM orchestration_v2_projection_messages "
                "WHERE thread_id = ? ORDER BY created_at DESC LIMIT 6",
                (tid,),
            )]
            msgs_by_thread[tid] = {"first_user": first_user, "recent": list(reversed(recent))}
            try:
                pl = json.loads(t.get("payload_json") or "{}")
            except ValueError:
                pl = {}
            wt = pl.get("worktreePath") if isinstance(pl, dict) else ""
            if isinstance(wt, str) and wt.strip():
                try:
                    target = wt if os.path.isdir(wt) else ""
                except OSError:
                    target = ""
            else:
                target = proj_roots.get(t.get("project_id"), "")
            if target:
                if target not in head_cache:
                    head_cache[target] = read_git_head(target)
                sha, ctime = head_cache[target]
                if sha:
                    git_heads[tid] = {"sha": sha, "at": ctime}
    print(json.dumps({
        "ok": True,
        "environment_id": env_id,
        "projects": projects,
        "threads": threads,
        "item_counts": counts,
        "runs": runs_by_thread,
        "pull_requests": prs_by_thread,
        "pending_requests": pending_reqs,
        "messages": msgs_by_thread,
        "git_heads": git_heads,
        "origin_slugs": origin_slugs,
    }))
except (OSError, sqlite3.Error, ValueError) as exc:
    print(json.dumps({"ok": False, "error": "sqlite_error:" + type(exc).__name__}))
"""


_ORIGIN_URL_RE = re.compile(
    r"(?:git@[^:]+:|ssh://[^/]+/|https?://[^/]+/)([^/\s]+/[^/\s]+?)(?:\.git)?/?$"
)


def _read_git_head(path: str) -> tuple[str | None, str | None]:
    try:
        if not path or not Path(path).is_dir():
            return None, None
        proc = subprocess.run(
            ["git", "-C", path, "log", "-1", "--format=%H%n%cI"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, None
    if proc.returncode != 0:
        return None, None
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        return None, None
    return lines[0], lines[1] if len(lines) > 1 else None


def _git_config_path(workspace_root: str) -> Path | None:
    if not workspace_root:
        return None
    try:
        git_entry = Path(workspace_root) / ".git"
        if git_entry.is_dir():
            cfg_file = git_entry / "config"
            return cfg_file if cfg_file.is_file() else None
        if git_entry.is_file():
            text = git_entry.read_text(encoding="utf-8")
            if not text.startswith("gitdir:"):
                return None
            raw_dir = text.split(":", 1)[1].strip()
            gitdir = Path(raw_dir)
            if not gitdir.is_absolute():
                gitdir = (git_entry.parent / gitdir).resolve()
            common_file = gitdir / "commondir"
            if common_file.is_file():
                common = Path(common_file.read_text(encoding="utf-8").strip())
                if not common.is_absolute():
                    common = (gitdir / common).resolve()
                cfg_file = common / "config"
                if cfg_file.is_file():
                    return cfg_file
            cfg_file = gitdir / "config"
            return cfg_file if cfg_file.is_file() else None
    except OSError:
        return None
    return None


def _git_origin_slug(workspace_root: str) -> str:
    cfg_file = _git_config_path(workspace_root)
    if cfg_file is None:
        return ""
    try:
        lines = cfg_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    in_origin = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_origin = stripped.lower() == '[remote "origin"]'
            continue
        if in_origin and stripped.lower().startswith("url"):
            _, sep, val = stripped.partition("=")
            if sep:
                match = _ORIGIN_URL_RE.match(val.strip())
                if match:
                    return match.group(1).lower()
    return ""


def find_t3_binary(configured: str | None = None) -> str | None:
    if configured:
        path = Path(configured).expanduser()
        return str(path.resolve()) if path.is_file() else None
    found = shutil.which("t3")
    if found:
        return found
    candidate = Path.home() / ".t3" / "wsl-runtime" / "current" / "t3"
    return str(candidate) if candidate.is_file() else None


def local_t3_home(configured: str | None = None) -> Path:
    env_home = os.environ.get("T3CODE_HOME")
    if env_home:
        return Path(env_home).expanduser()
    return Path(configured or "~/.t3").expanduser()


def _local_host_name() -> str:
    try:
        name = socket.gethostname().strip()
    except OSError:
        name = ""
    return name or "local"


def _safe_json(raw: Any, default: Any = None) -> Any:
    if not isinstance(raw, str):
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _verify_sqlite_schema(conn: sqlite3.Connection) -> str | None:
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    for table, cols in REQUIRED_TABLES.items():
        if table not in tables:
            return f"missing_table:{table}"
        present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        missing = sorted(cols - present)
        if missing:
            return f"missing_columns:{table}:{missing}"
    return None


def read_local_sqlite(t3_home: Path | None = None) -> dict[str, Any]:
    root = t3_home or local_t3_home()
    userdata = root / "userdata"
    db_path = userdata / "statev2.sqlite"
    if not db_path.is_file():
        return {"ok": False, "error": "missing_db"}
    env_file = userdata / "environment-id"
    env_id = env_file.read_text(encoding="utf-8").strip() if env_file.is_file() else ""
    uri = db_path.resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
            conn.row_factory = sqlite3.Row
            err = _verify_sqlite_schema(conn)
            if err:
                return {"ok": False, "error": err}
            projects = [
                dict(row)
                for row in conn.execute(
                    "SELECT project_id, title, workspace_root, archived_at, deleted_at "
                    "FROM projection_projects"
                )
            ]
            threads = [
                dict(row)
                for row in conn.execute(
                    "SELECT thread_id, project_id, title, created_at, updated_at, "
                    "archived_at, deleted_at, payload_json "
                    "FROM orchestration_v2_projection_threads "
                    "WHERE archived_at IS NULL AND deleted_at IS NULL"
                )
            ]
            open_sub = (
                "SELECT thread_id FROM orchestration_v2_projection_threads "
                "WHERE archived_at IS NULL AND deleted_at IS NULL"
            )
            proj_roots = {
                str(p["project_id"]): str(p.get("workspace_root") or "")
                for p in projects
            }
            counts = {
                row["thread_id"]: int(row["item_count"] or 0)
                for row in conn.execute(
                    "SELECT thread_id, item_count "
                    "FROM orchestration_v2_projection_thread_item_counts "
                    f"WHERE thread_id IN ({open_sub})"
                )
            }
            runs_by_thread: dict[str, list[dict[str, Any]]] = {}
            for row in conn.execute(
                "SELECT run_id, thread_id, ordinal, status, requested_at, "
                "completed_at, payload_json "
                "FROM orchestration_v2_projection_runs "
                f"WHERE thread_id IN ({open_sub}) ORDER BY thread_id, ordinal ASC"
            ):
                tid = row["thread_id"]
                bucket = runs_by_thread.setdefault(tid, [])
                bucket.append(dict(row))
                if len(bucket) > 40:
                    del bucket[:-40]
            prs_by_thread: dict[str, list[dict[str, Any]]] = {}
            for row in conn.execute(
                "SELECT thread_id, repository, number, url, snapshot_json "
                "FROM projection_thread_pull_requests "
                f"WHERE thread_id IN ({open_sub})"
            ):
                prs_by_thread.setdefault(row["thread_id"], []).append(dict(row))
            pending_reqs = {
                row["thread_id"]: int(row["cnt"] or 0)
                for row in conn.execute(
                    "SELECT thread_id, COUNT(*) AS cnt "
                    "FROM orchestration_v2_projection_runtime_requests "
                    "WHERE resolved_at IS NULL AND status IN ('pending','open','waiting') "
                    f"AND thread_id IN ({open_sub}) GROUP BY thread_id"
                )
            }
            msgs_by_thread: dict[str, dict[str, list[dict[str, Any]]]] = {}
            git_heads: dict[str, dict[str, str | None]] = {}
            head_cache: dict[str, tuple[str | None, str | None]] = {}
            origin_slugs: dict[str, str] = {}
            for p in projects:
                slug = _git_origin_slug(str(p.get("workspace_root") or ""))
                if slug:
                    origin_slugs[str(p["project_id"])] = slug
            for th in threads:
                tid = th["thread_id"]
                first_user = [
                    dict(row)
                    for row in conn.execute(
                        "SELECT role, created_at, payload_json "
                        "FROM orchestration_v2_projection_messages "
                        "WHERE thread_id = ? AND role = 'user' "
                        "ORDER BY created_at ASC LIMIT 3",
                        (tid,),
                    )
                ]
                recent = [
                    dict(row)
                    for row in conn.execute(
                        "SELECT role, created_at, payload_json "
                        "FROM orchestration_v2_projection_messages "
                        "WHERE thread_id = ? ORDER BY created_at DESC LIMIT 6",
                        (tid,),
                    )
                ]
                msgs_by_thread[tid] = {
                    "first_user": first_user,
                    "recent": list(reversed(recent)),
                }
                pl = _safe_json(th.get("payload_json"), {})
                wt = pl.get("worktreePath") if isinstance(pl, dict) else ""
                if isinstance(wt, str) and wt.strip():
                    target = wt if Path(wt).is_dir() else ""
                else:
                    target = proj_roots.get(str(th.get("project_id") or ""), "")
                if target:
                    if target not in head_cache:
                        head_cache[target] = _read_git_head(target)
                    sha, ctime = head_cache[target]
                    if sha:
                        git_heads[tid] = {"sha": sha, "at": ctime}
    except (OSError, sqlite3.Error, ValueError) as exc:
        return {"ok": False, "error": f"sqlite_error:{type(exc).__name__}"}
    return {
        "ok": True,
        "environment_id": env_id,
        "projects": projects,
        "threads": threads,
        "item_counts": counts,
        "runs": runs_by_thread,
        "pull_requests": prs_by_thread,
        "pending_requests": pending_reqs,
        "messages": msgs_by_thread,
        "git_heads": git_heads,
        "origin_slugs": origin_slugs,
    }


def read_local_cli_fallback(
    project_paths: list[str],
    environment_id: str,
    t3_bin: str | None = None,
    t3_home: str | Path | None = None,
) -> dict[str, Any]:
    binary = find_t3_binary(t3_bin)
    if not binary:
        return {"ok": False, "error": "t3_cli_missing"}
    env = (
        {**os.environ, "T3CODE_HOME": str(Path(t3_home).expanduser())}
        if t3_home is not None
        else None
    )
    projects: list[dict[str, Any]] = []
    threads: list[dict[str, Any]] = []
    for path in sorted(set(project_paths)):
        if not path or not Path(path).is_dir():
            continue
        try:
            proc = subprocess.run(
                [binary, "thread", "list", "--project", path, "--json"],
                capture_output=True,
                text=True,
                timeout=20,
                env=env,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode != 0:
            continue
        rows = _safe_json(proc.stdout, [])
        if not isinstance(rows, list):
            continue
        projects.append(
            {"project_id": path, "title": Path(path).name, "workspace_root": path}
        )
        for row in rows:
            if not isinstance(row, dict) or row.get("archived"):
                continue
            threads.append(
                {
                    "thread_id": row.get("threadId", ""),
                    "project_id": path,
                    "title": row.get("title", ""),
                    "created_at": row.get("createdAt", ""),
                    "updated_at": row.get("updatedAt", ""),
                    "archived_at": None,
                    "deleted_at": None,
                    "payload_json": json.dumps(
                        {
                            "settledAt": row.get("settledAt"),
                            "unsettledAt": None,
                            "settledOverride": (
                                "settled" if row.get("settled") else None
                            ),
                            "snoozedUntil": row.get("snoozedUntil"),
                            "worktreePath": row.get("worktreePath"),
                            "branch": row.get("branch"),
                            "pullRequests": row.get("pullRequests") or [],
                            "linkedPullRequest": row.get("linkedPullRequest"),
                            "lineage": {
                                "parentThreadId": row.get("parentThreadId"),
                                "relationshipToParent": row.get("relationshipToParent"),
                            },
                            "link": row.get("link"),
                        }
                    ),
                }
            )
    if not projects:
        return {"ok": False, "error": "no_accessible_projects"}
    return {
        "ok": True,
        "schema_degraded": True,
        "environment_id": environment_id,
        "projects": projects,
        "threads": threads,
        "item_counts": {},
        "runs": {},
        "pull_requests": {},
        "pending_requests": {},
        "messages": {},
    }


def read_peer_sqlite(peer: dict[str, Any], timeout_s: int = 15) -> dict[str, Any]:
    ssh_host = str(peer.get("ssh_host") or "")
    t3_home = str(peer.get("t3_home") or "~/.t3")
    if not ssh_host:
        return {"ok": False, "error": "missing_ssh_host"}
    encoded_required = base64.b64encode(
        json.dumps(
            {table: sorted(cols) for table, cols in REQUIRED_TABLES.items()},
            separators=(",", ":"),
        ).encode("utf-8")
    ).decode("ascii")
    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=5",
        ssh_host,
        f"python3 - {shlex.quote(t3_home)} {encoded_required}",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=REMOTE_SNAPSHOT_SCRIPT,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "ssh_timeout"}
    except OSError as exc:
        return {"ok": False, "error": f"ssh_os_error:{exc.errno}"}
    if proc.returncode != 0:
        return {"ok": False, "error": f"ssh_exit:{proc.returncode}"}
    parsed = _safe_json(proc.stdout)
    if not isinstance(parsed, dict) or not parsed.get("ok"):
        err = parsed.get("error") if isinstance(parsed, dict) else "invalid_json"
        return {"ok": False, "error": str(err)}
    return parsed


def _local_available_ram_gib() -> float | None:
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                if line.startswith("MemAvailable:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1]) / (1024.0 * 1024.0)
        except OSError:
            pass
    try:
        if hasattr(os, "sysconf"):
            pages = os.sysconf("SC_AVPHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if pages > 0 and page_size > 0:
                return (pages * page_size) / float(1024**3)
    except (OSError, ValueError):
        return None
    return None


def read_capacity(
    *,
    capacity_command: list[str] | None = None,
    local_host_name: str | None = None,
) -> dict[str, Any]:
    if capacity_command:
        try:
            proc = subprocess.run(
                list(capacity_command),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return {"ok": False, "nodes": []}
        if proc.returncode != 0:
            return {"ok": False, "nodes": []}
        parsed = _safe_json(proc.stdout)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("nodes"), list):
            return {"ok": False, "nodes": []}
        return {"ok": True, "nodes": parsed["nodes"], "best": parsed.get("best")}

    host = local_host_name or _local_host_name()
    avail = _local_available_ram_gib()
    if avail is None:
        return {"ok": False, "nodes": []}
    return {
        "ok": True,
        "nodes": [
            {
                "host": host,
                "online": True,
                "is_local": True,
                "available": round(avail, 2),
                "slots": None,
            }
        ],
    }


def read_quota_limits(
    t3_bin: str | None = None, t3_home: str | Path | None = None
) -> dict[str, Any]:
    binary = find_t3_binary(t3_bin)
    if not binary:
        return {"ok": False, "providers": {}}
    env = (
        {**os.environ, "T3CODE_HOME": str(Path(t3_home).expanduser())}
        if t3_home is not None
        else None
    )
    try:
        proc = subprocess.run(
            [binary, "usage", "limits"],
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"ok": False, "providers": {}}
    if proc.returncode != 0:
        return {"ok": False, "providers": {}}
    return parse_usage_limits(proc.stdout)


def parse_usage_limits(raw_stdout: str) -> dict[str, Any]:
    parsed = _safe_json(raw_stdout)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("accounts"), list):
        return {"ok": False, "providers": {}}
    providers: dict[str, dict[str, Any]] = {}
    for acct in parsed["accounts"]:
        if not isinstance(acct, dict):
            continue
        driver = str(acct.get("driver") or "")
        raw_limits = acct.get("limits")
        limits = raw_limits if isinstance(raw_limits, dict) else {}
        raw_windows = limits.get("windows")
        windows = raw_windows if isinstance(raw_windows, list) else []
        remaining_vals: list[float] = []
        resets: list[str] = []
        for win in windows:
            if not isinstance(win, dict):
                continue
            rem = win.get("remainingPercent")
            if isinstance(rem, (int, float)) and not isinstance(rem, bool):
                remaining_vals.append(float(rem))
            if isinstance(win.get("resetsAt"), str):
                resets.append(win["resetsAt"])
        if driver:
            providers[driver] = {
                "min_remaining_pct": (min(remaining_vals) if remaining_vals else None),
                "windows": len(remaining_vals),
                "next_reset_at": min(resets) if resets else None,
            }
    return {"ok": True, "providers": providers, "read_at": parsed.get("readAt")}


def _resolve_project_mapping(
    workspace_root: str,
    title: str,
    prs: list[dict[str, Any]],
    projects_by_slug: dict[str, str],
    fallback_path: str,
    precomputed_slug: str = "",
) -> tuple[str, str]:
    slug = ""
    for pr in prs:
        repo = str(pr.get("repository") or "").strip().lower()
        if "/" in repo:
            slug = repo
            break
    if not slug and precomputed_slug:
        slug = precomputed_slug.strip().lower()
    if not slug:
        slug = _git_origin_slug(workspace_root)
    if not slug:
        folder = Path(workspace_root).name.lower() if workspace_root else ""
        for key, local_path in projects_by_slug.items():
            if "/" in key and folder and key.endswith("/" + folder):
                return key, local_path
        if folder and folder in projects_by_slug:
            return folder, projects_by_slug[folder]
        slug = folder or title.lower() or "unknown"
    if slug in projects_by_slug:
        return slug, projects_by_slug[slug]
    short = slug.rsplit("/", 1)[-1]
    if short in projects_by_slug:
        return slug, projects_by_slug[short]
    if workspace_root and Path(workspace_root).is_dir():
        return slug, workspace_root
    return slug, fallback_path


def _extract_message_text(msg_row: dict[str, Any]) -> str:
    payload = _safe_json(msg_row.get("payload_json"), {})
    if isinstance(payload, dict) and isinstance(payload.get("text"), str):
        return payload["text"]
    return ""


def normalize_snapshot(
    snapshot: dict[str, Any],
    *,
    host_name: str,
    fallback_env_id: str,
    projects_by_slug: dict[str, str],
    fallback_project_path: str,
) -> list[dict[str, Any]]:
    env_id = str(snapshot.get("environment_id") or fallback_env_id or host_name)
    schema_degraded = bool(snapshot.get("schema_degraded"))
    proj_map = {
        str(p["project_id"]): p
        for p in snapshot.get("projects", [])
        if isinstance(p, dict) and p.get("project_id")
    }
    counts = snapshot.get("item_counts") or {}
    runs_map = snapshot.get("runs") or {}
    prs_map = snapshot.get("pull_requests") or {}
    reqs_map = snapshot.get("pending_requests") or {}
    msgs_map = snapshot.get("messages") or {}
    git_heads_map = snapshot.get("git_heads") or {}
    origin_slugs_map = snapshot.get("origin_slugs") or {}

    normalized: list[dict[str, Any]] = []
    for row in snapshot.get("threads", []):
        if not isinstance(row, dict):
            continue
        tid = str(row.get("thread_id") or "")
        if not tid:
            continue
        payload = _safe_json(row.get("payload_json"), {})
        if not isinstance(payload, dict):
            payload = {}
        proj = proj_map.get(str(row.get("project_id") or ""), {})
        workspace_root = str(proj.get("workspace_root") or "")
        proj_title = str(proj.get("title") or "")

        thread_prs: list[dict[str, Any]] = []
        for raw_pr in prs_map.get(tid, []):
            snap = _safe_json(raw_pr.get("snapshot_json"), {})
            thread_prs.append(
                {
                    "repository": raw_pr.get("repository") or "",
                    "number": raw_pr.get("number"),
                    "url": raw_pr.get("url") or "",
                    "snapshot": snap if isinstance(snap, dict) else {},
                }
            )
        if not thread_prs:
            raw_candidates: list[Any] = []
            if isinstance(payload.get("pullRequests"), list):
                raw_candidates.extend(payload["pullRequests"])
            for single_key in ("linkedPullRequest", "branchPullRequest"):
                if isinstance(payload.get(single_key), dict):
                    raw_candidates.append(payload[single_key])
            for raw_pr in raw_candidates:
                if isinstance(raw_pr, dict):
                    snap = (
                        raw_pr.get("snapshot")
                        if isinstance(raw_pr.get("snapshot"), dict)
                        else {}
                    )
                    thread_prs.append(
                        {
                            "repository": raw_pr.get("repository") or "",
                            "number": raw_pr.get("number"),
                            "url": raw_pr.get("url") or "",
                            "snapshot": snap,
                        }
                    )

        canonical_slug, local_path = _resolve_project_mapping(
            workspace_root,
            proj_title,
            thread_prs,
            projects_by_slug,
            fallback_project_path,
            precomputed_slug=str(
                origin_slugs_map.get(str(row.get("project_id") or "")) or ""
            ),
        )
        raw_lineage = payload.get("lineage")
        lineage = raw_lineage if isinstance(raw_lineage, dict) else {}
        parent_id = lineage.get("parentThreadId")
        relationship = lineage.get("relationshipToParent")
        runs: list[dict[str, Any]] = []
        for r in runs_map.get(tid, []):
            rp = _safe_json(r.get("payload_json"), {})
            runs.append(
                {
                    "run_id": str(r.get("run_id") or ""),
                    "ordinal": int(r.get("ordinal") or 0),
                    "status": str(r.get("status") or ""),
                    "requested_at": r.get("requested_at")
                    or (rp.get("requestedAt") if isinstance(rp, dict) else None),
                    "started_at": (
                        rp.get("startedAt") if isinstance(rp, dict) else None
                    ),
                    "completed_at": r.get("completed_at")
                    or (rp.get("completedAt") if isinstance(rp, dict) else None),
                    "error_text": (
                        str(rp.get("error") or "") if isinstance(rp, dict) else ""
                    ),
                }
            )

        msg_bucket = msgs_map.get(tid) or {}
        first_user_msgs = [
            _extract_message_text(m) for m in msg_bucket.get("first_user", [])
        ]
        recent_msgs = [
            {
                "role": str(m.get("role") or ""),
                "created_at": str(m.get("created_at") or ""),
                "text": _extract_message_text(m),
            }
            for m in msg_bucket.get("recent", [])
        ]

        link = str(
            payload.get("link") or f"https://app.t3.codes/threads/{env_id}/{tid}"
        )
        settled_at = payload.get("settledAt")
        unsettled_at = payload.get("unsettledAt")
        settled_override = payload.get("settledOverride")
        settled = settled_override == "settled" or (
            bool(settled_at)
            and (not unsettled_at or str(settled_at) > str(unsettled_at))
            and settled_override != "unsettled"
        )
        git_head = git_heads_map.get(tid) or {}
        normalized.append(
            {
                "thread_key": f"{env_id}:{tid}",
                "host": host_name,
                "environment_id": env_id,
                "thread_id": tid,
                "title": str(row.get("title") or ""),
                "project": canonical_slug,
                "project_path": local_path,
                "workspace_root": workspace_root,
                "branch": str(payload.get("branch") or ""),
                "worktree_path": str(payload.get("worktreePath") or ""),
                "head_commit_sha": (
                    str(git_head.get("sha")) if git_head.get("sha") else None
                ),
                "head_commit_at": (
                    str(git_head.get("at")) if git_head.get("at") else None
                ),
                "link": link,
                "created_at": str(row.get("created_at") or ""),
                "updated_at": str(row.get("updated_at") or ""),
                "archived": bool(row.get("archived_at")),
                "deleted": bool(row.get("deleted_at")),
                "settled": settled,
                "snoozed_until": payload.get("snoozedUntil"),
                "parent_thread_id": (
                    str(parent_id) if isinstance(parent_id, str) and parent_id else None
                ),
                "relationship_to_parent": (
                    str(relationship) if isinstance(relationship, str) else None
                ),
                "item_count": int(counts.get(tid, 0)),
                "runs": runs,
                "pull_requests": thread_prs,
                "pending_requests": int(reqs_map.get(tid, 0)),
                "goal_messages": [m for m in first_user_msgs if m.strip()],
                "recent_messages": recent_msgs,
                "schema_degraded": schema_degraded,
            }
        )
    return normalized


def collect_fleet(cfg: dict[str, Any]) -> dict[str, Any]:
    local_name = _local_host_name()
    projects_by_slug: dict[str, str] = dict(cfg.get("projects") or {})
    fallback_path = str(cfg.get("fallback_project") or "")
    t3_home = local_t3_home(cfg.get("t3_home"))
    env_file = t3_home / "userdata" / "environment-id"
    try:
        local_env_id = (
            env_file.read_text(encoding="utf-8").strip() if env_file.is_file() else ""
        )
    except OSError:
        local_env_id = ""
    local_env_id = local_env_id or local_name
    t3_bin = cfg.get("t3_bin")
    ssh_timeout_s = int(cfg.get("ssh_timeout_s", 15))

    host_status: dict[str, str] = {}
    degraded_hosts: list[str] = []
    threads: list[dict[str, Any]] = []

    local_snap = read_local_sqlite(t3_home)
    if local_snap.get("ok"):
        host_status[local_name] = "ok"
        threads.extend(
            normalize_snapshot(
                local_snap,
                host_name=local_name,
                fallback_env_id=local_env_id,
                projects_by_slug=projects_by_slug,
                fallback_project_path=fallback_path,
            )
        )
    else:
        fallback_paths = list(projects_by_slug.values())
        if fallback_path:
            fallback_paths.append(fallback_path)
        fallback_snap = read_local_cli_fallback(
            fallback_paths, local_env_id, t3_bin=t3_bin, t3_home=t3_home
        )
        if fallback_snap.get("ok"):
            host_status[local_name] = "degraded_schema_fallback"
            degraded_hosts.append(local_name)
            threads.extend(
                normalize_snapshot(
                    fallback_snap,
                    host_name=local_name,
                    fallback_env_id=local_env_id,
                    projects_by_slug=projects_by_slug,
                    fallback_project_path=fallback_path,
                )
            )
        else:
            host_status[local_name] = f"unavailable:{local_snap.get('error')}"
            degraded_hosts.append(local_name)

    for peer in cfg.get("peers") or []:
        name = str(peer.get("name") or "")
        if not name:
            continue
        peer_snap = read_peer_sqlite(peer, timeout_s=ssh_timeout_s)
        if peer_snap.get("ok"):
            host_status[name] = "ok"
            threads.extend(
                normalize_snapshot(
                    peer_snap,
                    host_name=name,
                    fallback_env_id=str(peer.get("environment_id") or name),
                    projects_by_slug=projects_by_slug,
                    fallback_project_path=fallback_path,
                )
            )
        else:
            host_status[name] = f"degraded:{peer_snap.get('error')}"
            degraded_hosts.append(name)

    capacity = read_capacity(
        capacity_command=cfg.get("capacity_command"),
        local_host_name=local_name,
    )
    quota = read_quota_limits(t3_bin=t3_bin, t3_home=t3_home)
    return {
        "local_host_name": local_name,
        "host_status": host_status,
        "degraded_hosts": degraded_hosts,
        "threads": threads,
        "capacity": capacity,
        "quota": quota,
    }
