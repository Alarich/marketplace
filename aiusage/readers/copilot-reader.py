#!/usr/bin/env python3
"""Walk GitHub Copilot CLI session event logs and emit daily per-model token totals as JSON.

Self-contained so it can be streamed over SSH stdin:

    cat copilot-reader.py | ssh HOST python3 -I - --since 20261101 --until 20261130

Copilot CLI writes one `<root>/<session-id>/events.jsonl` per session. Usage
comes from two event kinds:

- `session.usage_record` — one per model request (main agent and subagents);
- `session.compaction_complete` — `compactionTokensUsed` for the summarizer
  request, which has no `session.usage_record` of its own.

Copilot's `inputTokens` includes cache reads and cache writes, so both are
subtracted to get uncached input. `outputTokens` already
includes reasoning tokens. Copilot's own `cost` field is not used: BYOK
requests always report 0; cost is priced from LiteLLM rates downstream.

Only `events.jsonl` files are read. Never point `--root` at `~/.copilot`
itself: its `config.json` holds auth tokens.

Emits JSON to stdout:
    {"daily": [
        {"date": "2026-11-21", "provider": "openai", "model": "gpt-6.2-sol",
         "input_tokens": ..., "output_tokens": ...,
         "cache_creation_tokens": ..., "cache_read_tokens": ..., "messages": ...}
     ],
     "shape": [...], "source_anchors": [...], "warnings": [...], "stats": {...}
    }

On fatal error (root missing, bad argument) prints a JSON error envelope and exits non-zero.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import stat
import sys
import zlib
from collections import Counter, defaultdict
from datetime import datetime, timezone

DEFAULT_ROOT = os.path.join(
    os.path.expanduser(os.environ.get("COPILOT_HOME") or "~/.copilot"), "session-state"
)
EVENTS_FILE = "events.jsonl"
WARN_THRESHOLD = 0.05
# Keep model normalisation in sync with topic-time/topic_time/adapters/copilot.py.
# Copilot appends the reasoning effort to BYOK model ids
# (`gemini-4-neon-xhigh`, `claude-opus-5-5-high`); price the base model.
# `max` is deliberately absent: real model ids end in `-max`, and an unknown
# effort suffix surfaces as an unpriced model rather than a silent mispricing.
EFFORT_SUFFIX = re.compile(r"-(?:minimal|low|medium|high|xhigh)$")
# Copilot labels every BYOK request with the transport (`openai`-compatible),
# not the model vendor, so the pricing provider is inferred from the model id.
PROVIDER_BY_PREFIX = (
    ("claude-", "anthropic"),
    ("gemini-", "gemini"),
)
DEFAULT_PROVIDER = "openai"
USAGE_FIELD = {
    "session.usage_record": "usage",
    "session.compaction_complete": "compactionTokensUsed",
}
HANDLED_TYPES = frozenset(
    {
        "session.start",
        "session.resume",
        "session.model_change",
        "user.message",
        "tool.execution_start",
        "tool.execution_complete",
        *USAGE_FIELD,
    }
)
SHAPE_COUNTERS = [
    "sessions",
    "assistant_turns",
    "user_prompts",
    "tool_uses",
    "tool_results",
    "tool_errors",
    "read_calls",
    "edit_calls",
    "write_calls",
    "bash_calls",
    "agent_calls",
    "search_calls",
    "other_tool_calls",
]
TOOL_BUCKETS = {
    "view": "read_calls",
    "rg": "read_calls",
    "grep": "read_calls",
    "glob": "read_calls",
    "apply_patch": "edit_calls",
    "edit": "edit_calls",
    "str_replace": "edit_calls",
    "create": "write_calls",
    "bash": "bash_calls",
    "read_bash": "bash_calls",
    "write_bash": "bash_calls",
    "task": "agent_calls",
    "web_search": "search_calls",
    "web_fetch": "search_calls",
    "fetch": "search_calls",
}


def _parse_yyyymmdd_local(s: str) -> datetime:
    if len(s) != 8 or not s.isascii() or not s.isdecimal():
        raise ValueError(f"expected YYYYMMDD, got {s!r}")
    return datetime.strptime(s, "%Y%m%d")


def _parse_iso_timestamp(ts) -> datetime | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    # Pin offset-less timestamps to UTC, as pi-reader does.
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _coerce_int(v, issues: Counter) -> int:
    if v is None:
        return 0
    if type(v) in (int, float, str):
        try:
            value = int(v)
        except (OverflowError, ValueError):
            pass
        else:
            if value >= 0 and (not isinstance(v, float) or v == value):
                return value
    issues["invalid token counts"] += 1
    return 0


def normalize_model(raw) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    model = EFFORT_SUFFIX.sub("", raw.strip().rsplit("/", 1)[-1])
    # Copilot names its own Claude models with dots (`claude-sonnet-5.5`);
    # Anthropic ids, and the pricing table, use dashes.
    if model.startswith("claude-"):
        model = model.replace(".", "-")
    return model or None


def provider_for_model(model: str) -> str:
    for prefix, provider in PROVIDER_BY_PREFIX:
        if model.startswith(prefix):
            return provider
    return DEFAULT_PROVIDER


def _bucket_tool_name(name) -> str:
    if not isinstance(name, str):
        return "other_tool_calls"
    return TOOL_BUCKETS.get(name.lower(), "other_tool_calls")


def _record_shape(row: dict, event_type: str, data: dict):
    if event_type == "user.message":
        row["user_prompts"] += 1
    elif event_type == "tool.execution_start":
        row["tool_uses"] += 1
        row[_bucket_tool_name(data.get("toolName"))] += 1
    else:
        row["tool_results"] += 1
        if data.get("success") is False:
            row["tool_errors"] += 1


def _flush_agent_shape(shape: dict, pending: dict, model: str, session_days: set):
    provider = provider_for_model(model)
    for date, counters in pending.items():
        key = (date, provider, model)
        row = shape[key]
        if counters["user_prompts"] and key not in session_days:
            session_days.add(key)
            row["sessions"] += 1
        for field, count in counters.items():
            row[field] += count


def _iter_event_files(root: str, issues: Counter):
    """Yield regular event logs for filtering by their record timestamps."""
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        issues["directory scan failures"] += 1
        return
    for name in entries:
        session_dir = os.path.join(root, name)
        try:
            if not stat.S_ISDIR(os.lstat(session_dir).st_mode):
                continue
        except FileNotFoundError:
            continue
        except OSError:
            issues["directory scan failures"] += 1
            continue
        path = os.path.join(session_dir, EVENTS_FILE)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError:
            issues["file stat failures"] += 1
            continue
        # Regular files only: no symlinks, and no FIFO that would block open().
        if stat.S_ISREG(st.st_mode):
            yield path
        elif not stat.S_ISLNK(st.st_mode):
            issues["non-regular session files"] += 1


def _session_lines(path: str, issues: Counter):
    def open_regular(name, flags):
        fd = os.open(
            name, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("session is not a regular file")
        except OSError:
            os.close(fd)
            raise
        return fd

    try:
        stream = open(path, "rb", opener=open_regular)
    except OSError:
        issues["file open failures"] += 1
        return
    archived = path.endswith(".gz")
    try:
        with stream:
            yield from _open_gzip(stream) if archived else stream
    except (OSError, EOFError, zlib.error):
        issues["damaged archived files" if archived else "file read failures"] += 1


def source_anchors(root: str, count: int = 5) -> list[str]:
    """Fingerprint the session store by its real path and first session logs."""
    real_root = os.path.realpath(root)
    anchors: list[str] = []
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return anchors
    for name in entries:
        # Same rule as _iter_event_files: no symlinks, regular files only.
        session_dir = os.path.join(root, name)
        try:
            st = os.lstat(os.path.join(session_dir, EVENTS_FILE))
        except OSError:
            continue
        if os.path.islink(session_dir) or not stat.S_ISREG(st.st_mode):
            continue
        rel = f"{name}/{EVENTS_FILE}"
        digest = hashlib.sha256(
            f"{real_root}\n{rel}".encode("utf-8", errors="surrogateescape")
        )
        anchors.append(digest.hexdigest()[:24])
        if len(anchors) == count:
            break
    return anchors


def _open_gzip(raw):
    """Stream an archived log; damage raises OSError, EOFError or zlib.error."""
    return gzip.GzipFile(fileobj=raw, mode="rb")


def _request_key(*parts) -> str:
    """Identify one request in every copy of its log."""
    text = "\0".join(map(str, parts)).encode("utf-8", errors="backslashreplace")
    return hashlib.sha256(text).hexdigest()[:24]


def _emit_request(key, date_iso, parts, *, alias=None, session=None, shape=None):
    """Print one request for `--requests`: see docs/accounting.md, Session archive.

    `parts` holds [provider, model, input, output, cache writes, 1-hour cache
    writes, cache reads]; `alias` is a second key that a copy can have.
    """
    print(json.dumps([key, alias, date_iso, session, parts, shape or {}]))


def _listed_files(list_path: str) -> list:
    with open(list_path, encoding="utf-8", errors="surrogateescape") as handle:
        return json.load(handle)


class ReaderArgumentError(ValueError):
    pass


class ReaderArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ReaderArgumentError(message)


def main(argv: list | None = None) -> int:
    p = ReaderArgumentParser(
        description="Dump daily token totals from Copilot CLI session event logs"
    )
    p.add_argument(
        "--since", required=True, help="inclusive start date YYYYMMDD (local timezone)"
    )
    p.add_argument(
        "--until", required=True, help="inclusive end date YYYYMMDD (local timezone)"
    )
    p.add_argument(
        "--root", default=DEFAULT_ROOT, help="Copilot CLI session-state directory"
    )
    p.add_argument(
        "--requests",
        action="store_true",
        help="print every request instead of daily totals",
    )
    p.add_argument(
        "--files", help="with --requests, a JSON list of session files to read"
    )
    try:
        args = p.parse_args(argv)
    except ReaderArgumentError as e:
        print(json.dumps({"error": str(e)}))
        return 2

    try:
        since_dt = _parse_yyyymmdd_local(args.since)
        until_dt = _parse_yyyymmdd_local(args.until)
    except ValueError as e:
        print(json.dumps({"error": f"bad date: {e}"}))
        return 2
    if since_dt > until_dt:
        print(json.dumps({"error": "since is after until"}))
        return 2

    root = os.path.expanduser(args.root)
    if not args.files and not os.path.isdir(root):
        print(json.dumps({"error": f"root not found: {root}"}))
        return 3

    since_iso = since_dt.date().isoformat()
    until_iso = until_dt.date().isoformat()

    buckets: dict[tuple, dict] = defaultdict(
        lambda: {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_creation_tokens": 0,
            "cache_read_tokens": 0,
            "messages": 0,
        }
    )
    shape: dict[tuple, dict] = defaultdict(lambda: dict.fromkeys(SHAPE_COUNTERS, 0))
    issues: Counter = Counter()
    total_lines = 0
    unparseable_lines = 0
    unknown_model = 0
    usage_events = 0
    compaction_events = 0

    # Nothing written before the first day can hold requests from it.
    oldest = since_dt.timestamp() if args.requests and not args.files else 0
    files = _listed_files(args.files) if args.files else _iter_event_files(root, issues)
    for path in files:
        if oldest:
            try:
                if os.stat(path).st_mtime < oldest:
                    continue
            except OSError:
                continue
        session_name = os.path.basename(os.path.dirname(path))
        session_id = _request_key(session_name)
        occurrences: Counter = Counter()
        waiting: dict[str, list] = defaultdict(list)

        def emit(event_key, date_iso, model, counts, shape_counts, session):
            _emit_request(
                event_key,
                date_iso,
                [[provider_for_model(model), model, *counts]],
                session=session_id if session else None,  # noqa: B023
                shape=shape_counts,
            )

        def emit_waiting(agent, model):
            for event_key, date_iso, shape_counts in waiting.pop(agent, ()):  # noqa: B023
                emit(
                    event_key,
                    date_iso,
                    model,
                    [0] * 5,
                    shape_counts,
                    "user_prompts" in shape_counts,
                )

        current_model: str | None = None
        agent_models: dict[str, str] = {}
        pending_agent_shape: dict[str, dict[str, Counter]] = defaultdict(dict)
        session_days: set[tuple] = set()
        for line in _session_lines(path, issues):
            total_lines += 1
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line.decode("utf-8"))
            except UnicodeDecodeError:
                issues["invalid UTF-8 lines"] += 1
                unparseable_lines += 1
                continue
            except (ValueError, RecursionError):
                issues["malformed JSON lines"] += 1
                unparseable_lines += 1
                continue
            if not isinstance(r, dict):
                continue
            rtype = r.get("type")
            data = r.get("data")
            if not isinstance(rtype, str) or rtype not in HANDLED_TYPES:
                continue
            if not isinstance(data, dict):
                if rtype not in USAGE_FIELD:
                    continue
                data = {}
            # A failed compaction can end before any tokens are used. If
            # Copilot supplies usage even on a failure, account for it below.
            if (
                rtype == "session.compaction_complete"
                and data.get("success") is False
                and USAGE_FIELD[rtype] not in data
            ):
                continue

            raw_agent_id = r.get("agentId")
            agent_id = (
                raw_agent_id if isinstance(raw_agent_id, str) and raw_agent_id else None
            )
            if rtype in ("session.start", "session.resume", "session.model_change"):
                field = (
                    "newModel" if rtype == "session.model_change" else "selectedModel"
                )
                model = normalize_model(data.get(field))
                if model is not None:
                    if agent_id is None:
                        current_model = model
                    else:
                        agent_models[agent_id] = model
                        _flush_agent_shape(
                            shape,
                            pending_agent_shape.pop(agent_id, {}),
                            model,
                            session_days,
                        )
                        emit_waiting(agent_id, model)
                continue

            usage = data.get(USAGE_FIELD[rtype]) if rtype in USAGE_FIELD else None
            model = normalize_model(
                usage.get("model") if isinstance(usage, dict) else data.get("model")
            )
            if agent_id is not None and model is not None:
                agent_models[agent_id] = model
                _flush_agent_shape(
                    shape, pending_agent_shape.pop(agent_id, {}), model, session_days
                )
                emit_waiting(agent_id, model)
            fallback_model = (
                current_model if agent_id is None else agent_models.get(agent_id)
            )

            ts = _parse_iso_timestamp(r.get("timestamp"))
            if ts is None:
                if rtype in USAGE_FIELD:
                    issues["usage records without usable timestamps"] += 1
                continue
            try:
                date_iso = ts.astimezone().date().isoformat()
            except (OverflowError, OSError, ValueError):
                issues["invalid event timestamps"] += 1
                continue
            if not since_iso <= date_iso <= until_iso:
                continue
            event_key = ""
            if args.requests:
                identity = r.get("id") or line
                occurrences[identity] += 1
                event_key = _request_key(session_name, identity, occurrences[identity])

            if rtype in USAGE_FIELD:
                if not isinstance(usage, dict):
                    issues["invalid usage payloads"] += 1
                    continue
                model = model or fallback_model
                if model is None:
                    unknown_model += 1
                    issues["usage records without a known model"] += 1
                    continue
                if rtype == "session.usage_record":
                    usage_events += 1
                else:
                    compaction_events += 1
                input_value = usage.get("inputTokens")
                invalid_counts = issues["invalid token counts"]
                raw_input = _coerce_int(input_value, issues)
                input_known = (
                    input_value is not None
                    and invalid_counts == issues["invalid token counts"]
                )
                cache_read = _coerce_int(usage.get("cacheReadTokens"), issues)
                key = (date_iso, provider_for_model(model), model)
                b = buckets[key]
                if input_known and cache_read > raw_input:
                    issues["cache reads exceeding input tokens"] += 1
                    cache_read = raw_input
                cache_write = _coerce_int(usage.get("cacheWriteTokens"), issues)
                if input_known and cache_write > raw_input - cache_read:
                    issues["cache writes exceeding uncached input tokens"] += 1
                    cache_write = raw_input - cache_read
                uncached = max(0, raw_input - cache_read - cache_write)
                output = _coerce_int(usage.get("outputTokens"), issues)
                if args.requests:
                    emit(
                        event_key,
                        date_iso,
                        model,
                        [uncached, output, cache_write, 0, cache_read],
                        {"assistant_turns": int(rtype == "session.usage_record")},
                        True,
                    )
                b["input_tokens"] += uncached
                b["output_tokens"] += output
                b["cache_creation_tokens"] += cache_write
                b["cache_read_tokens"] += cache_read
                b["messages"] += 1
                sb = shape[key]
                if rtype == "session.usage_record":
                    sb["assistant_turns"] += 1
                if key not in session_days:
                    session_days.add(key)
                    sb["sessions"] += 1
                continue

            # Prompts and tool calls go to the model that served them; with
            # no model known yet there is no row to attribute them to.
            model = model or fallback_model
            if args.requests:
                event_shape: Counter = Counter()
                _record_shape(event_shape, rtype, data)
                if model is not None:
                    emit(
                        event_key,
                        date_iso,
                        model,
                        [0] * 5,
                        event_shape,
                        rtype == "user.message",
                    )
                elif agent_id is not None:
                    waiting[agent_id].append((event_key, date_iso, event_shape))
            if model is not None:
                key = (date_iso, provider_for_model(model), model)
                row = shape[key]
                _record_shape(row, rtype, data)
                if rtype == "user.message" and key not in session_days:
                    session_days.add(key)
                    row["sessions"] += 1
            elif agent_id is not None:
                counters = pending_agent_shape[agent_id].setdefault(date_iso, Counter())
                _record_shape(counters, rtype, data)

        for days in pending_agent_shape.values():
            for counters in days.values():
                issues["subagent shape records without a known model"] += (
                    counters["user_prompts"]
                    + counters["tool_uses"]
                    + counters["tool_results"]
                )

    if args.requests:
        print(json.dumps({"issues": issues, "shape_counters": SHAPE_COUNTERS}))
        return 0

    warnings = [f"incomplete scan: {label}={n}" for label, n in sorted(issues.items())]
    bad_lines = unparseable_lines + unknown_model
    if total_lines > 0 and bad_lines / total_lines > WARN_THRESHOLD:
        warnings.append(
            f"problematic lines: {bad_lines}/{total_lines} "
            f"(unparseable={unparseable_lines}, unknown_model={unknown_model})"
        )

    daily = [
        {"date": date_iso, "provider": provider, "model": model, **b}
        for (date_iso, provider, model), b in sorted(buckets.items())
    ]
    shape_rows = [
        {
            "date": date_iso,
            "provider": provider,
            "model": model,
            **b,
            "supported_counters": SHAPE_COUNTERS,
        }
        for (date_iso, provider, model), b in sorted(shape.items())
    ]

    out = {
        "daily": daily,
        "shape": shape_rows,
        "source_anchors": source_anchors(root),
        "warnings": warnings,
        "stats": {
            "total_lines": total_lines,
            "unparseable_lines": unparseable_lines,
            "unknown_model": unknown_model,
            "usage_events": usage_events,
            "compaction_events": compaction_events,
        },
    }
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
