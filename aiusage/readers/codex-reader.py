#!/usr/bin/env python3
"""Walk Codex CLI's session JSONL files, plain or zstd-compressed, and emit daily per-model token totals as JSON.

Self-contained so it can be streamed over SSH stdin:

    cat codex-reader.py | ssh HOST python3 -I - --since 20260401 --until 20260421

Emits JSON to stdout:
    {"daily": [
        {"date": "2026-04-21", "provider": "openai", "model": "gpt-5.4",
         "input_tokens": ..., "output_tokens": ...,
         "cache_creation_tokens": ..., "cache_read_tokens": ..., "messages": ...}
     ],
     "nul_only_lines": ...,
     "warnings": [...]
    }

A row also has `cache_creation_estimated_tokens` when part of its cache writes
is uncached input counted as written, because Codex reported no writes.

`nul_only_lines` counts nonempty lines consisting entirely of NUL bytes
after removing trailing CR/LF. These lines indicate an integrity gap with
unknown contents and date, reported separately from malformed JSON.

On fatal error (root missing, bad argument) prints a JSON error envelope and exits non-zero.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import re
import stat
import sys
import zlib
from collections import Counter, defaultdict
from datetime import date, datetime

try:
    import zstd_stream  # aiusage sends this helper along with the reader
except ImportError:
    zstd_stream = None

DEFAULT_ROOT = os.path.expanduser("~/.codex/sessions")
PROVIDER = "openai"
MAX_SQLITE_INT = (1 << 63) - 1
WARN_THRESHOLD = 0.05
COMPRESSED_LOG = ".jsonl.zst"
ARCHIVED_FOLDER = "archived_sessions"
# Token_count events that fire before the first turn_context get attributed
# to this model name with isFallback=true. Matches ccusage's behavior — see
# apps/codex/src/data-loader.ts LEGACY_FALLBACK_MODEL.
LEGACY_FALLBACK_MODEL = "gpt-5"
SHAPE_COUNTERS = ["assistant_turns"]
# The only records that --requests needs. Skipping the others is much faster.
USAGE_LINE = re.compile(
    rb'"(?:token_count|session_meta|turn_context|task_started)"', re.ASCII
)
# OpenAI charges for cache writes since GPT-5.6, on prompts of at least 1,024
# tokens.
CACHE_WRITE_MIN_VERSION = (5, 6)
CACHE_WRITE_MIN_PROMPT = 1024
_GPT_VERSION = re.compile(r"(?:openai/)?gpt-(\d{1,3})(?:\.(\d{1,3}))?(?![\d.])", re.I)


def _charges_cache_writes(model: str) -> bool:
    match = _GPT_VERSION.match(model)
    return bool(match) and (
        (int(match[1]), int(match[2] or 0)) >= CACHE_WRITE_MIN_VERSION
    )


def _parse_yyyymmdd_local(s: str) -> datetime:
    # Naive datetime — only the .date() is consumed downstream, and records
    # are bucketed by ts.astimezone().date() (local TZ at runtime).
    if len(s) != 8 or not s.isascii() or not s.isdecimal():
        raise ValueError(f"expected YYYYMMDD, got {s!r}")
    return datetime.strptime(s, "%Y%m%d")


def _parse_iso_timestamp(ts: str) -> datetime | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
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
            if 0 <= value <= MAX_SQLITE_INT and (
                not isinstance(v, float) or v == value
            ):
                return value
    issues["invalid token counts"] += 1
    return 0


def _usage_fingerprint(info: dict, model: str) -> tuple[str, str]:
    """Identify a usage record, so that an unchanged re-emission is skipped.

    An unchanged running total means no new request, whatever model the turn
    names now. Without one, equal usage under another model is a new request.
    """
    has_total = isinstance(info.get("total_token_usage"), dict)
    return "" if has_total else model, json.dumps(info, sort_keys=True)


def _starts_after(started_at, marker_timestamp, fork_ts: datetime | None) -> bool:
    """Use the precise event timestamp to disambiguate a rounded start time."""
    if fork_ts is None or isinstance(started_at, bool):
        return False
    if not isinstance(started_at, (int, float)):
        return False
    if isinstance(started_at, float) and not math.isfinite(started_at):
        return False
    try:
        seconds = started_at / 1000 if started_at > 1e11 else started_at
        fork_seconds = fork_ts.timestamp()
        if seconds == math.floor(fork_seconds) and fork_ts.microsecond:
            marker_ts = _parse_iso_timestamp(marker_timestamp)
            return marker_ts is not None and marker_ts.timestamp() >= fork_seconds
        return seconds >= fork_seconds
    except (OSError, OverflowError, ValueError):
        return False


def _session_files(root: str, until: date, issues: Counter):
    def onerror(_error):
        issues["directory scan failures"] += 1

    def logs(directory, names):
        listed = set(names)
        for name in sorted(names):
            # Codex compresses older logs in place. While both forms exist,
            # the plain one counts.
            if name.endswith(COMPRESSED_LOG):
                if name[: -len(".zst")] in listed:
                    continue
            elif not name.endswith(".jsonl"):
                continue
            path = os.path.join(directory, name)
            try:
                metadata = os.lstat(path)
            except OSError:
                issues["file stat failures"] += 1
                continue
            if not stat.S_ISREG(metadata.st_mode):
                if not stat.S_ISLNK(metadata.st_mode):
                    issues["non-regular session files"] += 1
                continue
            found.add(name.split(".jsonl")[0])
            yield path, metadata.st_ino

    def archive_error(error):
        if not isinstance(error, FileNotFoundError):  # most people have none
            onerror(error)

    found: set[str] = set()

    # Prune future directory branches before opening them. Older directories
    # can hold resumed sessions with records anywhere in the requested window.
    limit = date.fromordinal(min(until.toordinal() + 1, date.max.toordinal()))
    limit_parts = tuple(limit.isoformat().split("-"))
    for directory, dirs, names in os.walk(root, onerror=onerror):
        parts = (
            ()
            if directory == root
            else tuple(os.path.relpath(directory, root).split(os.sep))
        )
        depth = len(parts)
        if depth < 3:
            width = 4 if depth == 0 else 2
            dirs[:] = [
                name
                for name in sorted(dirs)
                if len(name) == width
                and name.isascii()
                and name.isdecimal()
                and (*parts, name) <= limit_parts[: depth + 1]
            ]
            continue
        dirs.clear()
        try:
            date(*map(int, parts))
        except ValueError:
            continue
        yield from logs(directory, names)

    # Archiving a thread moves its log here, without the date folders.
    archived = os.path.join(os.path.dirname(os.path.abspath(root)), ARCHIVED_FOLDER)
    if os.path.basename(os.path.abspath(root)) == "sessions":
        for directory, dirs, names in os.walk(archived, onerror=archive_error):
            dirs.clear()
            yield from logs(
                directory, [n for n in names if n.split(".jsonl")[0] not in found]
            )


def _session_lines(path: str, issues: Counter):
    def open_regular(name, flags):
        fd = os.open(name, flags | os.O_NONBLOCK | os.O_NOFOLLOW)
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
    if not path.endswith(COMPRESSED_LOG):
        archived = path.endswith(".gz")
        try:
            with stream:
                yield from _open_gzip(stream) if archived else stream
        except (OSError, EOFError, zlib.error):
            issues["damaged archived files" if archived else "file read failures"] += 1
        return
    with stream:
        if zstd_stream is None or zstd_stream.decoder() is None:
            issues["compressed sessions without a zstd decoder"] += 1
            return
        try:
            with zstd_stream.open_zstd(stream) as content:
                yield from content
        except (OSError, zstd_stream.ZstdError):
            issues["damaged compressed sessions"] += 1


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
        description="Dump daily token totals from Codex session JSONLs"
    )
    p.add_argument(
        "--since", required=True, help="inclusive start date YYYYMMDD (local timezone)"
    )
    p.add_argument(
        "--until", required=True, help="inclusive end date YYYYMMDD (local timezone)"
    )
    p.add_argument(
        "--root", default=DEFAULT_ROOT, help="root directory of Codex sessions"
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
    issues: Counter = Counter()

    buckets: dict[tuple, dict] = defaultdict(
        lambda: {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_creation_tokens": 0,
            "cache_creation_estimated_tokens": 0,
            "cache_read_tokens": 0,
            "messages": 0,
        }
    )
    shape_buckets: dict[tuple, dict] = defaultdict(lambda: {"assistant_turns": 0})
    total_lines = 0
    unparseable_lines = 0
    nul_only_lines = 0
    unknown_model = 0
    skipped_no_info = 0
    replayed = 0
    repeated = 0

    real_root = os.path.realpath(root)
    anchors: list[str] = []
    # Nothing written before the first day can hold requests from it.
    oldest = since_dt.timestamp() if args.requests and not args.files else 0
    occurrences: Counter = Counter()
    files = (
        ((path, 0) for path in _listed_files(args.files))
        if args.files
        else _session_files(root, until_dt.date(), issues)
    )
    for path, inode in files:
        if oldest:
            try:
                if os.stat(path).st_mtime < oldest:
                    continue
            except OSError:
                continue
        occurrences.clear()
        session_name = os.path.basename(path).split(".jsonl")[0]
        if len(anchors) < 5:
            rel = os.path.relpath(path, root)
            digest = hashlib.sha256(
                f"{real_root}\n{rel}\n{inode}".encode("utf-8", errors="surrogateescape")
            )
            anchors.append(digest.hexdigest()[:24])
        current_model: str | None = None
        session_model: str | None = None
        # A forked thread (subagent or user fork) first replays its parent's
        # history, restamped at fork time; replay ends at the first
        # task_started at or after the fork header. Codex also re-emits an
        # unchanged token_count; skip a record identical to the previous one,
        # which for a fork's first live record is the last replayed one.
        seen_meta = False
        in_replay = False
        fork_ts: datetime | None = None
        previous_info: tuple[str, str] | None = None
        skipped_fork_usage = 0
        reports_writes = False
        for line in _session_lines(path, issues):
            total_lines += 1
            if line.startswith(b"\0") and not line.rstrip(b"\r\n").strip(b"\0"):
                nul_only_lines += 1
                continue
            line = line.strip()
            if not line or args.requests and not USAGE_LINE.search(line):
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
            payload = r.get("payload")
            if not isinstance(payload, dict):
                continue

            if rtype == "session_meta":
                if seen_meta:
                    # The parent's header inside a fork's replay.
                    continue
                seen_meta = True
                m = payload.get("model")
                if isinstance(m, str) and m:
                    session_model = m
                if payload.get("forked_from_id"):
                    in_replay = True
                    fork_ts = _parse_iso_timestamp(
                        payload.get("timestamp")
                    ) or _parse_iso_timestamp(r.get("timestamp"))
                    if fork_ts is None:
                        issues["forks without a usable cutoff timestamp"] += 1
                continue
            if rtype == "turn_context":
                m = payload.get("model")
                if isinstance(m, str) and m:
                    current_model = m
                continue
            if rtype != "event_msg":
                continue
            if in_replay:
                if payload.get("type") == "task_started" and _starts_after(
                    payload.get("started_at"), r.get("timestamp"), fork_ts
                ):
                    in_replay = False
                else:
                    if payload.get("type") == "token_count":
                        skipped_fork_usage += 1
                        info = payload.get("info")
                        if isinstance(info, dict) and isinstance(
                            info.get("total_token_usage"), dict
                        ):
                            previous_info = _usage_fingerprint(info, "")
                    continue
            if payload.get("type") != "token_count":
                continue
            info = payload.get("info")
            ltu = info.get("last_token_usage") if isinstance(info, dict) else info
            if ltu is None:
                skipped_no_info += 1
                continue

            ts = _parse_iso_timestamp(r.get("timestamp"))
            if ts is None:
                skipped_no_info += 1
                issues["invalid token timestamps"] += 1
                continue
            try:
                # Match ccusage's local-timezone day buckets.
                date_iso = ts.astimezone().date().isoformat()
            except (OverflowError, OSError, ValueError):
                issues["invalid token timestamps"] += 1
                continue
            if not isinstance(info, dict) or not isinstance(ltu, dict):
                skipped_no_info += 1
                if since_iso <= date_iso <= until_iso:
                    issues["malformed usage records"] += 1
                continue

            # Match ccusage's extractModel order: info.model →
            # info.model_name → payload.model → currentModel → session_meta
            # → legacy fallback ('gpt-5').
            extracted = None
            for key in ("model", "model_name"):
                v = info.get(key)
                if isinstance(v, str) and v.strip():
                    extracted = v.strip()
                    break
            if extracted is None:
                v = payload.get("model")
                if isinstance(v, str) and v.strip():
                    extracted = v.strip()
            if extracted is not None:
                current_model = extracted
            resolved_model = current_model or session_model or LEGACY_FALLBACK_MODEL
            fingerprint = _usage_fingerprint(info, resolved_model)
            if fingerprint == previous_info:
                repeated += 1
                continue
            previous_info = fingerprint
            if not (since_iso <= date_iso <= until_iso):
                # A write before the window still ends the estimates in it.
                if _coerce_int(ltu.get("cache_write_input_tokens"), Counter()):
                    reports_writes = True
                continue
            if not (current_model or session_model):
                unknown_model += 1
            model = resolved_model

            input_value = ltu.get("input_tokens")
            invalid_counts = issues["invalid token counts"]
            raw_input = _coerce_int(input_value, issues)
            input_known = (
                input_value is not None
                and invalid_counts == issues["invalid token counts"]
            )
            cached_input = _coerce_int(ltu.get("cached_input_tokens"), issues)
            # output_tokens already include reasoning_output_tokens
            # (total_tokens == input_tokens + output_tokens).
            output_tokens = _coerce_int(ltu.get("output_tokens"), issues)

            if input_known and cached_input > raw_input:
                issues["cache reads exceeding input tokens"] += 1
                cached_input = raw_input
            input_tokens = max(0, raw_input - cached_input)
            cache_read = cached_input
            cache_write = _coerce_int(ltu.get("cache_write_input_tokens"), issues)
            estimated_write = 0
            if cache_write:
                reports_writes = True
                if input_known and cache_write > input_tokens:
                    issues["cache writes exceeding uncached input tokens"] += 1
                    cache_write = input_tokens
            elif (
                not reports_writes
                and raw_input >= CACHE_WRITE_MIN_PROMPT
                and _charges_cache_writes(model)
            ):
                cache_write = estimated_write = input_tokens
            input_tokens = max(0, input_tokens - cache_write)

            if args.requests:
                identity = (r.get("timestamp"), *fingerprint)
                occurrences[identity] += 1
                _emit_request(
                    _request_key(session_name, *identity, occurrences[identity]),
                    date_iso,
                    [
                        [
                            PROVIDER,
                            model,
                            input_tokens,
                            output_tokens,
                            cache_write,
                            0,
                            cache_read,
                        ]
                    ],
                    shape={
                        "assistant_turns": 1,
                        "cache_creation_estimated_tokens": estimated_write,
                    },
                )
                continue

            b = buckets[(date_iso, model)]
            for field, amount in (
                ("input_tokens", input_tokens),
                ("output_tokens", output_tokens),
                ("cache_creation_tokens", cache_write),
                ("cache_creation_estimated_tokens", estimated_write),
                ("cache_read_tokens", cache_read),
            ):
                if amount <= MAX_SQLITE_INT - b[field]:
                    b[field] += amount
                else:
                    issues["token totals outside SQLite integer range"] += 1
            b["messages"] += 1
            shape_buckets[(date_iso, model)]["assistant_turns"] += 1

        replayed += skipped_fork_usage
        if in_replay and fork_ts is not None and skipped_fork_usage:
            issues["forks without a recognized live start"] += 1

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

    daily = []
    for (date_iso, model), b in sorted(buckets.items()):
        if not b["cache_creation_estimated_tokens"]:
            del b["cache_creation_estimated_tokens"]
        daily.append(
            {
                "date": date_iso,
                "provider": PROVIDER,
                "model": model,
                **b,
            }
        )

    shape = []
    for (date_iso, model), b in sorted(shape_buckets.items()):
        shape.append(
            {
                "date": date_iso,
                "provider": PROVIDER,
                "model": model,
                **b,
                "supported_counters": SHAPE_COUNTERS,
            }
        )

    out = {
        "daily": daily,
        "shape": shape,
        "source_anchors": anchors,
        "nul_only_lines": nul_only_lines,
        "warnings": warnings,
        "stats": {
            "total_lines": total_lines,
            "unparseable_lines": unparseable_lines,
            "unknown_model": unknown_model,
            "skipped_no_info": skipped_no_info,
            "replayed_fork_usage": replayed,
            "repeated_usage": repeated,
        },
    }
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
