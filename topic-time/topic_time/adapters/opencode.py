"""OpenCode session archive adapter for topic-time.

Archived layout (produced by session-archive):
`hosts/<host>/harnesses/opencode/latest/opencode.db.gz`, a gzipped SQLite
snapshot holding every session on the host.

Each snapshot is decompressed once per run into a private (0700) temporary
directory and opened read-only; the file and directory are removed as soon as
the connection is open. SIGTERM and SIGHUP during that decompress-and-open
window still remove the copy; only SIGKILL or a crash can leave one behind; a later run using the same temporary directory removes
such leftovers once they are an hour old. Only the `session`, `message`, and `part` tables are
read; the snapshot also holds account and credential tables, which this
adapter never queries.

OpenCode's `question` tool waits for the user; its call and result are tagged
`AskUserQuestion` so the wait is not counted as tool time.

Child sessions (`session.parent_id`, OpenCode's subagents) are folded into
their root session with `parent_scope=False`, the way Claude Code subagent
files are. Usage comes from each assistant message's `tokens`: `input` excludes
cache reads and writes, and `reasoning` is separate from `output`. OpenCode's
own `cost` is used when it is non-zero; otherwise the shared pricing table
prices the tokens.

A session fork is a separate root session that starts with copies of the
original's messages under new ids, with their times and tokens. The copies are
skipped while the snapshot still holds the original, as for Codex and Pi forks.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import shutil
import signal
import sqlite3
import sys
import tempfile
import time
import zlib
from typing import Iterator
from datetime import datetime, timezone
from pathlib import Path

from .model import (
    ASK_USER_QUESTION,
    AdapterWarning,
    NormalizedEvent,
    NormalizedSession,
    ParseCounters,
    SessionDescriptor,
    UsageBundle,
    coerce_float,
    coerce_int,
    emit_warnings,
    stringify_values,
    surfaces,
)

from session_archive_layout import iter_opencode_snapshots, open_jsonl_binary  # noqa: E402  (model.py puts lib/ on sys.path)

HARNESS = "opencode"
ASK_USER_TOOL = "question"
_TEMP_PREFIX = "topic-time-opencode-"
# Reclaim old copies only when no process holds the directory lock.
_STALE_TEMP_SECONDS = 3600
# One read-only connection per snapshot for the run.
_CONNECTIONS: dict[str, tuple[tuple[int, ...], sqlite3.Connection]] = {}
_COPIED: dict[str, tuple[sqlite3.Connection, set[str]]] = {}
_SWEPT: list[str] = []


def discover_descriptors(
    archive_root: Path,
    *,
    counters: ParseCounters | None = None,
    debug: bool = False,
) -> list[SessionDescriptor]:
    warnings: list[AdapterWarning] = []
    descriptors: list[SessionDescriptor] = []
    for host, snapshot in iter_opencode_snapshots(archive_root):
        conn = _connect(snapshot, warnings, counters)
        if conn is None:
            continue
        try:
            rows = conn.execute(
                "SELECT id, parent_id, directory, time_created FROM session"
            ).fetchall()
        except sqlite3.Error as exc:
            warnings.append(
                AdapterWarning(snapshot, 0, "read_failed", exc.__class__.__name__)
            )
            continue
        for sid, _parent_id, directory, created in _root_rows(rows):
            start_ts = _ms_ts(created)
            cwd = directory if isinstance(directory, str) and directory else None
            descriptors.append(
                SessionDescriptor(
                    harness=HARNESS,
                    host=host,
                    sid=sid,
                    cwd_slug=sid,
                    cwd=cwd,
                    paths=(snapshot,),
                    header_ts=start_ts,
                    start_ts=start_ts,
                    start_ts_authoritative=start_ts is not None,
                    cwd_authoritative=cwd is not None,
                )
            )
    emit_warnings(warnings, debug=debug)
    return sorted(descriptors, key=lambda s: (s.host, s.sid))


def _root_rows(rows: list) -> list:
    """Sessions with no parent in the snapshot, plus one per parent cycle."""
    by_id = {row[0]: row for row in rows}
    children: dict[str, list[str]] = {}
    for sid, parent_id, *_rest in rows:
        if parent_id in by_id:
            children.setdefault(parent_id, []).append(sid)
    roots = [row for row in rows if row[1] not in by_id]
    reached: set[str] = set()

    def reach(sid: str) -> None:
        stack = [sid]
        while stack:
            current = stack.pop()
            if current not in reached:
                reached.add(current)
                stack.extend(children.get(current, []))

    for row in roots:
        reach(row[0])
    for sid in sorted(by_id):
        if sid not in reached:
            visited: dict[str, int] = {}
            while sid not in visited:
                visited[sid] = len(visited)
                sid = by_id[sid][1]
            cycle_root = min(list(visited)[visited[sid] :])
            roots.append(by_id[cycle_root])
            reach(cycle_root)
    return roots


def parse_descriptor(
    descriptor: SessionDescriptor,
    *,
    counters: ParseCounters | None = None,
    debug: bool = False,
) -> NormalizedSession | None:
    if counters is not None:
        counters.sessions_parsed += 1
    snapshot = descriptor.paths[0]
    session = NormalizedSession(
        harness=HARNESS,
        host=descriptor.host,
        sid=descriptor.sid,
        cwd_slug=descriptor.cwd_slug,
        cwd=descriptor.cwd,
        paths=descriptor.paths,
        header_ts=descriptor.header_ts,
    )
    conn = _connect(snapshot, session.warnings, counters)
    if conn is None:
        emit_warnings(session.warnings, debug=debug)
        return None
    try:
        session.events.extend(_session_events(conn, snapshot, descriptor.sid))
    except sqlite3.Error as exc:
        session.warnings.append(
            AdapterWarning(snapshot, 0, "read_failed", exc.__class__.__name__)
        )
    session.events.sort(key=lambda e: (e.ts is None, e.ts, str(e.source_path), e.line))
    emit_warnings(session.warnings, debug=debug)
    return session


def _session_tree(conn: sqlite3.Connection, root_id: str) -> list[str]:
    """The root plus every descendant session (subagents of subagents too)."""
    return [
        row[0]
        for row in conn.execute(
            "WITH RECURSIVE tree(id) AS (SELECT ? UNION "
            "SELECT s.id FROM session s JOIN tree t ON s.parent_id = t.id) "
            "SELECT id FROM tree",
            (root_id,),
        )
    ]


def raw_texts(descriptor: SessionDescriptor) -> Iterator[bytes]:
    """The JSON of every record `parse_descriptor` would read text from."""
    conn = _connect(descriptor.paths[0], [], None)
    if conn is None:
        raise OSError("unreadable OpenCode snapshot")
    for session_id in _session_tree(conn, descriptor.sid):
        for table in ("message", "part"):
            for (data,) in conn.execute(
                f"SELECT data FROM {table} WHERE session_id = ?", (session_id,)
            ):
                yield data if isinstance(data, bytes) else str(data).encode()


def _session_events(
    conn: sqlite3.Connection, snapshot: Path, root_id: str
) -> list[NormalizedEvent]:
    tree = _session_tree(conn, root_id)
    copied = _copied_messages(conn, snapshot)
    events: list[NormalizedEvent] = []
    line = 0
    for session_id in tree:
        parent_scope = session_id == root_id
        parts_by_message: dict[str, list[dict]] = {}
        for message_id, data in conn.execute(
            "SELECT message_id, data FROM part WHERE session_id = ? "
            "ORDER BY time_created, id",
            (session_id,),
        ):
            part = _json(data)
            if part is not None:
                parts_by_message.setdefault(message_id, []).append(part)
        for message_id, created, data in conn.execute(
            "SELECT id, time_created, data FROM message WHERE session_id = ? "
            "ORDER BY time_created, id",
            (session_id,),
        ):
            message = _json(data)
            if message is None or message_id in copied:
                continue
            line += 1
            events.extend(
                _message_events(
                    message,
                    parts_by_message.get(message_id, []),
                    created,
                    snapshot,
                    line,
                    parent_scope,
                )
            )
    return events


def _copied_messages(conn: sqlite3.Connection, snapshot: Path) -> set[str]:
    """Ids of messages that a session fork copied, found once per snapshot.

    The oldest session holding a message keeps it, so if the original session
    was deleted its first fork counts the history.
    """
    cached = _COPIED.get(str(snapshot))
    if cached is not None and cached[0] is conn:
        return cached[1]
    copied: set[str] = set()
    seen: set[str] = set()
    for message_id, session_created, data in conn.execute(
        "SELECT m.id, s.time_created, m.data FROM message m "
        "JOIN session s ON s.id = m.session_id ORDER BY s.time_created, s.id"
    ):
        message = _json(data)
        if message is None:
            continue
        times = message.get("time") if isinstance(message.get("time"), dict) else {}
        created, completed = times.get("created"), times.get("completed")
        if type(created) is not int:
            continue
        key = json.dumps(
            [message.get(name) for name in ("role", "providerID", "modelID", "tokens")]
            + [created, completed],
            sort_keys=True,
        )
        # Two requests never share both millisecond times. A message without a
        # completion time, like every prompt, must also predate its session.
        if key in seen and (
            type(completed) is int
            or (type(session_created) is int and created < session_created)
        ):
            copied.add(message_id)
        seen.add(key)
    _COPIED[str(snapshot)] = conn, copied
    return copied


def _message_events(
    message: dict,
    parts: list[dict],
    created_ms,
    snapshot: Path,
    line: int,
    parent_scope: bool,
) -> list[NormalizedEvent]:
    times = message.get("time") if isinstance(message.get("time"), dict) else {}
    created = _ms_ts(times.get("created", created_ms))
    role = message.get("role")

    def event(kind, ts, found=(), tool_name="", **extra) -> NormalizedEvent:
        return NormalizedEvent(
            ts=ts,
            source_path=snapshot,
            line=line,
            kind=kind,
            text_surfaces=found,
            tool_name=tool_name,
            parent_scope=parent_scope,
            **extra,
        )

    if role == "user":
        typed = [
            part["text"]
            for part in parts
            if part.get("type") == "text"
            and not part.get("synthetic")
            and isinstance(part.get("text"), str)
        ]
        has_attachment = any(
            part.get("type") == "file" and not part.get("synthetic") for part in parts
        )
        if not typed and not has_attachment:
            # Only injected context: not a user turn on the timeline.
            return []
        return [event("user_prompt", created, surfaces("\n".join(typed), "prompt"))]
    if role != "assistant":
        return []

    events: list[NormalizedEvent] = []
    completed = _ms_ts(times.get("completed")) or created
    provider = (
        message.get("providerID")
        if isinstance(message.get("providerID"), str)
        else None
    )
    model = message.get("modelID") if isinstance(message.get("modelID"), str) else None
    usage = _usage_bundle(message)
    if usage is not None:
        events.append(
            event("metadata", None, provider=provider, model=model, usage=usage)
        )
    for part in parts:
        ptype = part.get("type")
        part_times = part.get("time") if isinstance(part.get("time"), dict) else {}
        if ptype == "text" and not part.get("synthetic"):
            text = part.get("text") if isinstance(part.get("text"), str) else ""
            ts = _ms_ts(part_times.get("end")) or completed
            events.append(event("assistant_text", ts, surfaces(text, "assistant")))
        elif ptype == "tool":
            name = part.get("tool") if isinstance(part.get("tool"), str) else ""
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            status = state.get("status")
            asks_user = name == ASK_USER_TOOL and status != "error"
            timing_name = ASK_USER_QUESTION if asks_user else name
            state_times = (
                state.get("time") if isinstance(state.get("time"), dict) else {}
            )
            call_id = part.get("callID")
            if not isinstance(call_id, str):
                call_id = None
            call_text = "\n".join([name, *stringify_values(state.get("input"))])
            events.append(
                event(
                    "assistant_tool",
                    _ms_ts(state_times.get("start")) or created,
                    surfaces(call_text, "tool_use"),
                    timing_name,
                    tool_calls=() if call_id is None else ((call_id, timing_name),),
                )
            )
            output = state.get("output") if isinstance(state.get("output"), str) else ""
            if not output and isinstance(state.get("error"), str):
                output = state["error"]
            end = _ms_ts(state_times.get("end"))
            if end is not None:
                events.append(
                    event(
                        "tool_result",
                        end,
                        surfaces(output, "tool_result"),
                        ASK_USER_QUESTION
                        if asks_user and status == "completed"
                        else "",
                        tool_results=() if call_id is None else (call_id,),
                    )
                )
    return events


def _usage_bundle(message: dict) -> UsageBundle | None:
    tokens = message.get("tokens")
    if not isinstance(tokens, dict):
        return None
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    cost = coerce_float(message.get("cost"))
    return UsageBundle(
        input=coerce_int(tokens.get("input")),
        # Reasoning is reported apart from output; both bill at the output rate.
        output=coerce_int(tokens.get("output")) + coerce_int(tokens.get("reasoning")),
        cache_creation=coerce_int(cache.get("write")),
        cache_read=coerce_int(cache.get("read")),
        cost_usd=cost
        if cost is not None and math.isfinite(cost) and cost > 0
        else None,
    )


def _connect(
    snapshot: Path,
    warnings: list[AdapterWarning],
    counters: ParseCounters | None,
) -> sqlite3.Connection | None:
    key = str(snapshot)
    try:
        info = snapshot.stat()
    except OSError as exc:
        warnings.append(
            AdapterWarning(snapshot, 0, "read_failed", exc.__class__.__name__)
        )
        old = _CONNECTIONS.pop(key, None)
        if old is not None:
            old[1].close()
        return None
    fingerprint = (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )
    cached = _CONNECTIONS.get(key)
    if cached is not None:
        if cached[0] == fingerprint:
            return cached[1]
        _CONNECTIONS.pop(key)[1].close()
    if counters is not None:
        counters.files_opened += 1
    conn = _open_snapshot(snapshot, warnings)
    if conn is not None:
        _CONNECTIONS[key] = fingerprint, conn
    return conn


def _sweep_stale(base: str) -> None:
    """Remove this user's copies left by a killed run, once per process."""
    if _SWEPT:
        return
    _SWEPT.append(base)
    cutoff = time.time() - _STALE_TEMP_SECONDS
    try:
        entries = list(os.scandir(base))
    except OSError:
        return
    for entry in entries:
        try:
            if not entry.name.startswith(_TEMP_PREFIX) or not entry.is_dir(
                follow_symlinks=False
            ):
                continue
            info = entry.stat(follow_symlinks=False)
            if info.st_uid == os.getuid() and info.st_mtime < cutoff:
                lock = os.open(entry.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    current = os.fstat(lock)
                    if current.st_uid == os.getuid() and current.st_mtime < cutoff:
                        shutil.rmtree(entry.path, ignore_errors=True)
                        if os.path.lexists(entry.path):
                            _report_leftover(base)
                finally:
                    os.close(lock)
        except OSError:
            continue


class _Terminated(Exception):
    pass


def _raise_terminated(signum, frame) -> None:
    raise _Terminated(signum)


def _open_snapshot(
    snapshot: Path, warnings: list[AdapterWarning]
) -> sqlite3.Connection | None:
    """Open a snapshot copy; SIGTERM/SIGHUP still run the cleanup below."""
    previous: dict[int, object] = {}
    for signum in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(signum) == signal.SIG_IGN:
            continue  # e.g. started with nohup
        try:
            previous[signum] = signal.signal(signum, _raise_terminated)
        except (ValueError, OSError):
            # Not the main thread: signals cannot be redirected here.
            pass
    try:
        return _open_snapshot_copy(snapshot, warnings)
    except _Terminated as exc:
        raise SystemExit(128 + exc.args[0]) from None
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _open_snapshot_copy(
    snapshot: Path, warnings: list[AdapterWarning]
) -> sqlite3.Connection | None:
    temp_dir: Path | None = None
    conn: sqlite3.Connection | None = None
    lock: int | None = None
    try:
        base = tempfile.gettempdir()
        _sweep_stale(base)
        temp_dir = Path(tempfile.mkdtemp(prefix=_TEMP_PREFIX, dir=base))
        lock = os.open(temp_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = temp_dir / "opencode.db"
        with open_jsonl_binary(snapshot) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)
        # immutable: no lock or journal files, and a WAL-mode snapshot opens
        # read-only; the open descriptor keeps the data readable after the
        # unlink below.
        conn = sqlite3.connect(f"{target.as_uri()}?mode=ro&immutable=1", uri=True)
        # Sorts spill session text to temp files otherwise.
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("SELECT 1 FROM session LIMIT 1")
        return conn
    except (OSError, EOFError, zlib.error, sqlite3.Error) as exc:
        if conn is not None:
            conn.close()
        warnings.append(
            AdapterWarning(snapshot, 0, "read_failed", exc.__class__.__name__)
        )
        return None
    finally:
        try:
            if temp_dir is not None:
                shutil.rmtree(temp_dir, ignore_errors=True)
                if temp_dir.exists():
                    _report_leftover(base)
        finally:
            if lock is not None:
                os.close(lock)


def _report_leftover(base: str) -> None:
    # Not a parse warning: a plaintext copy is left on disk.
    print(
        "topic-time: could not remove a decompressed OpenCode snapshot copy "
        f"under {base}; delete {_TEMP_PREFIX}* there",
        file=sys.stderr,
    )


def _ms_ts(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _json(data: object) -> dict | None:
    try:
        value = json.loads(data)
    except (TypeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None
