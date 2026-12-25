#!/usr/bin/env python3
"""Walk Pi CLI session JSONL files and emit Codex-routed daily token totals as JSON.

Keep in sync with `pi-reader.py` — the two readers share the same walk
logic; only the PROVIDER_FILTER constant differs. Readers are streamed over
SSH stdin to `python3 -I -`, so sibling-file imports are not possible at runtime.

    cat pi-codex-reader.py | ssh HOST python3 -I - --since 20260401 --until 20260421

Emits JSON to stdout:
    {"daily": [
        {"date": "2026-05-23", "provider": "openai", "model": "gpt-5.3-codex-spark",
         "input_tokens": ..., "output_tokens": ...,
         "cache_creation_tokens": ..., "cache_read_tokens": ..., "messages": ...}
     ],
     "warnings": [...],
     "notices": [...],
     "stats": {"total_lines": ..., "skipped_no_info": ...,
               "filtered_by_provider": ..., "unparseable_lines": ...}
    }

On fatal error (root missing, bad argument) prints a JSON error envelope and exits non-zero.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import stat
import sys
import zlib
from collections import Counter, defaultdict
from datetime import datetime, timezone

# Pi tags traffic by transport (`openai` vs `openai-codex`); LiteLLM prices
# both under the single `openai` provider key, so we emit `openai` regardless
# of which Pi slice was filtered.
DEFAULT_ROOT = os.path.expanduser("~/.pi/agent/sessions")
EMIT_PROVIDER = "openai"
PROVIDER_FILTER = "openai-codex"
SHAPE_COUNTERS = ["assistant_turns"]


class ReaderArguments(argparse.ArgumentParser):
    def error(self, message):
        print(json.dumps({"error": message}))
        self.exit(2)


def _parse_yyyymmdd_local(s: str) -> datetime:
    if len(s) != 8 or not s.isascii() or not s.isdecimal():
        raise ValueError(f"expected YYYYMMDD, got {s!r}")
    return datetime.strptime(s, "%Y%m%d")


def _parse_iso_timestamp(ts: object) -> datetime | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _message_timestamp(record: dict, msg: dict) -> datetime | None:
    timestamp = _parse_iso_timestamp(record.get("timestamp"))
    if timestamp is not None:
        return timestamp
    raw = msg.get("timestamp")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0:
        return None
    try:
        return datetime.fromtimestamp(raw / 1000, tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        return None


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


def _session_files(root: str, issues: Counter):
    def onerror(_error):
        issues["directory scan failures"] += 1

    for directory, dirs, names in os.walk(root, onerror=onerror):
        dirs.sort()
        for name in sorted(names):
            if not name.endswith(".jsonl"):
                continue
            path = os.path.join(directory, name)
            try:
                mode = os.lstat(path).st_mode
            except OSError:
                issues["file stat failures"] += 1
                continue
            if stat.S_ISREG(mode):
                yield path
            elif not stat.S_ISLNK(mode):
                issues["non-regular session files"] += 1


def _open_regular(path: str):
    def opener(name, flags):
        fd = os.open(name, flags | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("session is not a regular file")
        except OSError:
            os.close(fd)
            raise
        return fd

    return open(path, "rb", opener=opener)


def _records(stream, stats: Counter, issues: Counter):
    archived = isinstance(stream, gzip.GzipFile)
    try:
        for line in stream:
            stats["total_lines"] += 1
            if not line.strip():
                continue
            try:
                value = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError):
                stats["unparseable_lines"] += 1
                continue
            if isinstance(value, dict):
                yield value
    except (OSError, EOFError, zlib.error):
        issues["damaged archived files" if archived else "file read failures"] += 1


def _parent_entry_ids(
    root: str, path: str, parent, scan_issues: Counter
) -> set[str] | None:
    """Read copied entries' IDs from a regular parent log inside this store."""
    if not isinstance(parent, str) or not parent.endswith(".jsonl") or "\0" in parent:
        return None
    parent_path = os.path.join(os.path.dirname(path), parent)
    candidate = os.path.abspath(parent_path)
    if os.path.commonpath((root, candidate)) != root:
        return None
    stats, issues = Counter(), Counter()
    seen_header = False
    ids: set[str] = set()
    try:
        real = os.path.realpath(parent_path)
        if real != candidate or real == path:
            return None
        if not stat.S_ISREG(os.lstat(real).st_mode):
            return None
        with _open_regular(real) as stream:
            for record in _records(stream, stats, issues):
                if record.get("type") == "session":
                    seen_header = True
                    continue
                entry_id = record.get("id")
                if isinstance(entry_id, str) and entry_id:
                    ids.add(entry_id)
                elif record.get("type") == "message":
                    scan_issues["fork parent logs without message IDs"] += 1
                    return None
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        scan_issues["unreadable fork parent logs"] += 1
        return None
    if not seen_header or issues or stats["unparseable_lines"]:
        scan_issues["damaged fork parent logs"] += 1
        return None
    return ids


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


def _source_anchor(root: str, path: str) -> str:
    relative = os.path.relpath(path, root)
    return hashlib.sha256(os.fsencode(f"{root}\n{relative}")).hexdigest()[:24]


def print_requests(list_path, root, since_dt, until_iso, issues: Counter) -> None:
    """Print every request, including those a fork copied from its parent.

    A copy keeps its message id and time, so it gets its original's key.
    """
    since_iso = since_dt.date().isoformat()
    # Nothing written before the first day can hold requests from it.
    oldest = 0 if list_path else since_dt.timestamp()
    stats: Counter = Counter()
    for path in _listed_files(list_path) if list_path else _session_files(root, issues):
        try:
            if os.stat(path).st_mtime < oldest:
                continue
            raw = _open_regular(path)
        except OSError:
            issues["file open failures"] += 1
            continue
        with raw:
            stream = _open_gzip(raw) if path.endswith(".gz") else raw
            for record in _records(stream, stats, issues):
                msg = record.get("message")
                if (
                    record.get("type") != "message"
                    or not isinstance(msg, dict)
                    or msg.get("role") != "assistant"
                    or msg.get("provider") != PROVIDER_FILTER
                    or not isinstance(msg.get("usage"), dict)
                ):
                    continue
                timestamp = _message_timestamp(record, msg)
                try:
                    date_iso = (
                        timestamp.astimezone().date().isoformat() if timestamp else None
                    )
                except (OSError, OverflowError, ValueError):
                    date_iso = None
                if date_iso is None:
                    issues["usage records without usable timestamps"] += 1
                    continue
                if not since_iso <= date_iso <= until_iso:
                    continue
                usage = msg["usage"]
                model = msg.get("model")
                if not isinstance(model, str) or not model.strip():
                    model = "unknown"
                counts = [
                    _coerce_int(usage.get(field), issues)
                    for field in ("input", "output", "cacheWrite", "cacheRead")
                ]
                _emit_request(
                    _request_key(record.get("id"), timestamp, model, counts),
                    date_iso,
                    [[EMIT_PROVIDER, model, *counts[:3], 0, counts[3]]],
                    shape={"assistant_turns": 1},
                )
    if stats["unparseable_lines"]:
        issues["malformed JSON lines"] += stats["unparseable_lines"]
    print(json.dumps({"issues": issues, "shape_counters": SHAPE_COUNTERS}))


def main(argv=None) -> int:
    p = ReaderArguments(
        description="Dump daily token totals for Codex-routed Pi sessions"
    )
    p.add_argument(
        "--since", required=True, help="inclusive start date YYYYMMDD (local timezone)"
    )
    p.add_argument(
        "--until", required=True, help="inclusive end date YYYYMMDD (local timezone)"
    )
    p.add_argument("--root", default=DEFAULT_ROOT, help="root directory of Pi sessions")
    p.add_argument(
        "--requests",
        action="store_true",
        help="print every request instead of daily totals",
    )
    p.add_argument(
        "--files", help="with --requests, a JSON list of session files to read"
    )
    args = p.parse_args(argv)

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

    buckets: dict = defaultdict(
        lambda: {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_creation_tokens": 0,
            "cache_read_tokens": 0,
            "messages": 0,
        }
    )
    shape_buckets: dict = defaultdict(lambda: {"assistant_turns": 0})
    stats = Counter(
        total_lines=0,
        skipped_no_info=0,
        skipped_no_timestamp=0,
        filtered_by_provider=0,
        unparseable_lines=0,
    )
    issues: Counter = Counter()
    root = os.path.realpath(root)
    source_anchors: list[str] = []
    other_providers: Counter = Counter()

    if args.requests:
        print_requests(args.files, root, since_dt, until_iso, issues)
        return 0

    for path in _session_files(root, issues):
        try:
            stream = _open_regular(path)
        except OSError:
            issues["file open failures"] += 1
            continue
        if len(source_anchors) < 5:
            source_anchors.append(_source_anchor(root, path))
        header_ts = None
        has_parent_session = False
        parent_ids = None
        with stream:
            for record in _records(stream, stats, issues):
                if record.get("type") == "session":
                    header_ts = _parse_iso_timestamp(record.get("timestamp"))
                    parent = record.get("parentSession")
                    has_parent_session = parent is not None
                    parent_ids = _parent_entry_ids(root, path, parent, issues)
                    if has_parent_session and header_ts is None and parent_ids is None:
                        issues["forks without usable parent or timestamp"] += 1
                    continue
                if record.get("type") != "message":
                    continue
                msg = record.get("message")
                if not isinstance(msg, dict) or msg.get("role") != "assistant":
                    continue
                usage = msg.get("usage")
                if not isinstance(usage, dict):
                    stats["skipped_no_info"] += 1
                    continue
                provider = msg.get("provider")
                timestamp = _message_timestamp(record, msg)
                ambiguous_fork_record = False
                skip_fallback_record = False
                if has_parent_session:
                    entry_id = record.get("id")
                    if (
                        parent_ids is not None
                        and isinstance(entry_id, str)
                        and entry_id
                    ):
                        if entry_id in parent_ids:
                            continue
                        ambiguous_fork_record = bool(
                            header_ts and timestamp and timestamp <= header_ts
                        )
                    # Legacy or unavailable parent logs leave only the time cutoff.
                    elif timestamp is not None and (
                        header_ts is None or timestamp <= header_ts
                    ):
                        skip_fallback_record = True
                try:
                    date_iso = (
                        timestamp.astimezone().date().isoformat() if timestamp else None
                    )
                except (OSError, OverflowError, ValueError):
                    date_iso = None
                if date_iso is None:
                    if provider == PROVIDER_FILTER:
                        stats["skipped_no_timestamp"] += 1
                        issues["usage records without usable timestamps"] += 1
                    continue
                if not (since_iso <= date_iso <= until_iso):
                    continue
                if skip_fallback_record:
                    if header_ts is not None and provider == PROVIDER_FILTER:
                        issues[
                            "fork records excluded by ambiguous timestamp cutoff"
                        ] += 1
                    continue
                if provider != PROVIDER_FILTER:
                    stats["filtered_by_provider"] += 1
                    if provider in ("openai", "openai-codex"):
                        pass
                    elif isinstance(provider, str) and not provider.startswith(
                        ("openai", "codex")
                    ):
                        other_providers[provider] += 1
                    else:
                        issues["usage records with unrecognized provider keys"] += 1
                    continue

                if ambiguous_fork_record:
                    issues["fork records ambiguous between replay and clock skew"] += 1

                model = msg.get("model")
                if not isinstance(model, str) or not model.strip():
                    issues["usage records without model names"] += 1
                    model = "unknown"
                b = buckets[(date_iso, model)]
                b["input_tokens"] += _coerce_int(usage.get("input"), issues)
                b["output_tokens"] += _coerce_int(usage.get("output"), issues)
                b["cache_read_tokens"] += _coerce_int(usage.get("cacheRead"), issues)
                b["cache_creation_tokens"] += _coerce_int(
                    usage.get("cacheWrite"), issues
                )
                b["messages"] += 1
                shape_buckets[(date_iso, model)]["assistant_turns"] += 1

    warnings = [f"incomplete scan: {label}={n}" for label, n in sorted(issues.items())]
    bad_lines = stats["unparseable_lines"]
    if bad_lines:
        warnings.append(
            f"problematic lines: {bad_lines}/{stats['total_lines']} "
            f"(unparseable={bad_lines})"
        )
    # Pi readers cover OpenAI only. Other providers do not affect those rows.
    notices = []
    if other_providers:
        names = ", ".join(sorted(other_providers))
        notices.append(
            f"{sum(other_providers.values())} responses from other Pi providers "
            f"are not counted ({names})"
        )

    daily = []
    for (date_iso, model), b in sorted(buckets.items()):
        daily.append({"date": date_iso, "provider": EMIT_PROVIDER, "model": model, **b})

    shape = []
    for (date_iso, model), b in sorted(shape_buckets.items()):
        shape.append(
            {
                "date": date_iso,
                "provider": EMIT_PROVIDER,
                "model": model,
                **b,
                "supported_counters": SHAPE_COUNTERS,
            }
        )

    out = {
        "daily": daily,
        "shape": shape,
        "source_anchors": source_anchors,
        "warnings": warnings,
        "notices": notices,
        "stats": stats,
    }
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
