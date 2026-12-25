#!/usr/bin/env python3
"""Read the opencode SQLite DB and emit daily per-model token totals as JSON.

Self-contained so it can be streamed over SSH stdin:

    cat opencode-reader.py | ssh HOST python3 -I - --since 20260401 --until 20260421

Emits JSON to stdout:
    {"daily": [
        {"date":"2026-04-21","provider":"openai","model":"gpt-5.4",
         "input_tokens":..., "output_tokens":...,
         "cache_creation_tokens":..., "cache_read_tokens":..., "messages":...}
    ]}

`reasoning_tokens` is folded into `output_tokens` before emit, matching the
uniform reader envelope consumed by aiusage's central pricing path.

A missing or unreadable database produces a JSON error and a nonzero exit.
Malformed messages are skipped and counted in the warnings. Messages copied
by a session fork are counted once.

With `--requests` it prints every message instead, also from the gzipped
snapshots that `--files` lists.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import zlib
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import quote_from_bytes


def _default_db_path() -> str:
    home = os.environ.get("XDG_DATA_HOME", "")
    if not os.path.isabs(home):
        home = os.path.expanduser("~/.local/share")
    return os.path.join(home, "opencode", "opencode.db")


SHAPE_COUNTERS = ["assistant_turns"]


def _coerce_int(value: object, *, nonnegative: bool = False) -> int:
    if value in (None, ""):
        return 0
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("invalid integer value")
    try:
        count = int(value)
    except (OverflowError, ValueError):
        raise ValueError("invalid integer value") from None
    if isinstance(value, float) and value != count:
        raise ValueError("invalid integer value")
    if nonnegative and count < 0:
        raise ValueError("negative token count")
    return count


def _parse_yyyymmdd(s: str) -> datetime:
    if len(s) != 8 or not s.isascii() or not s.isdecimal():
        raise ValueError(f"expected YYYYMMDD, got {s!r}")
    return datetime.strptime(s, "%Y%m%d").replace(tzinfo=timezone.utc)


def _epoch_ms_to_date(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()


class ReaderArgumentError(ValueError):
    pass


class ReaderArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ReaderArgumentError(message)


def source_anchors(root: str, suffix: str = ".jsonl", count: int = 5) -> list[str]:
    """Fingerprint the session store by its real path and first session files."""
    real_root = os.path.realpath(root)
    anchors: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in sorted(n for n in filenames if n.endswith(suffix)):
            path = os.path.join(dirpath, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            rel = os.path.relpath(path, root)
            digest = hashlib.sha256(
                f"{real_root}\n{rel}".encode("utf-8", errors="surrogateescape")
            )
            anchors.append(digest.hexdigest()[:24])
            if len(anchors) == count:
                return anchors
    return anchors


def _request_key(*parts) -> str:
    """Identify one message in every copy of its database."""
    text = "\0".join(map(str, parts)).encode("utf-8", errors="backslashreplace")
    return hashlib.sha256(text).hexdigest()[:24]


def _message_query(conn: sqlite3.Connection) -> str:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(message)")}
    key = "id" if "id" in columns else "rowid"
    return f"SELECT time_created, CAST(data AS BLOB), {key} FROM message"


def _print_snapshots(list_path: str, since: str, until: str) -> int:
    """Print the messages of gzipped snapshots, each unpacked in turn."""
    with open(list_path, encoding="utf-8", errors="surrogateescape") as handle:
        snapshots = json.load(handle)
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    damaged = 0
    for snapshot in snapshots:
        with tempfile.NamedTemporaryFile(suffix=".db") as copy:
            try:
                fd = os.open(snapshot, flags)
                with open(fd, "rb") as raw, gzip.GzipFile(fileobj=raw) as source:
                    shutil.copyfileobj(source, copy, 1024 * 1024)
                copy.flush()
            except (OSError, EOFError, zlib.error):
                damaged += 1
                continue
            window = ["--since", since, "--until", until]
            damaged += main([*window, "--requests", "--db", copy.name]) != 0
    print(
        json.dumps({"issues": {"damaged archived files": damaged} if damaged else {}})
    )
    return 0


def main(argv: list | None = None) -> int:
    p = ReaderArgumentParser(description="Dump daily token totals from opencode.db")
    p.add_argument("--since", required=True, help="inclusive start date YYYYMMDD (UTC)")
    p.add_argument("--until", required=True, help="inclusive end date YYYYMMDD (UTC)")
    p.add_argument("--db", default=_default_db_path(), help="path to opencode.db")
    p.add_argument(
        "--requests",
        action="store_true",
        help="print every message instead of daily totals",
    )
    p.add_argument(
        "--files", help="with --requests, a JSON list of gzipped databases to read"
    )
    try:
        args = p.parse_args(argv)
    except ReaderArgumentError as e:
        print(json.dumps({"error": str(e)}))
        return 2

    try:
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        since_ms = (_parse_yyyymmdd(args.since) - epoch).days * 86_400_000
        until_ms = ((_parse_yyyymmdd(args.until) - epoch).days + 1) * 86_400_000 - 1
    except ValueError as e:
        print(json.dumps({"error": f"bad date: {e}"}))
        return 2

    if since_ms > until_ms:
        print(json.dumps({"error": "since is after until"}))
        return 2

    if args.files:
        return _print_snapshots(args.files, args.since, args.until)

    db_path = os.path.expanduser(args.db)
    if not os.path.isfile(db_path):
        print(json.dumps({"error": f"db not found or not a regular file: {db_path}"}))
        return 3

    try:
        db_uri = quote_from_bytes(os.fsencode(os.path.abspath(db_path)))
        conn = sqlite3.connect(f"file:{db_uri}?mode=ro", uri=True)
        # A damaged TEXT timestamp must not abort iteration of healthy rows.
        conn.text_factory = lambda raw: raw.decode("utf-8", errors="surrogateescape")
    except sqlite3.Error as e:
        print(json.dumps({"error": f"open failed: {e}"}))
        return 4

    buckets: dict[tuple, dict] = defaultdict(
        lambda: {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_creation_tokens": 0,
            "cache_read_tokens": 0,
            "messages": 0,
        }
    )
    shape_buckets: dict[tuple, dict] = defaultdict(lambda: {"assistant_turns": 0})

    skipped = 0
    copied = 0
    seen: set[tuple] = set()
    try:
        real_db = os.path.realpath(db_path)
        source_anchors = [
            hashlib.sha256(
                f"{real_db}\n{created}".encode("utf-8", errors="surrogateescape")
            ).hexdigest()[:24]
            for (created,) in conn.execute(
                "SELECT DISTINCT time_created FROM message "
                "ORDER BY time_created LIMIT 5"
            )
        ]
        for time_created, data_json, message_id in conn.execute(_message_query(conn)):
            try:
                row_ms = (
                    _coerce_int(time_created)
                    if time_created not in (None, "")
                    else None
                )
            except ValueError:
                row_ms = None
            row_in_window = row_ms is not None and since_ms <= row_ms <= until_ms
            try:
                msg = (
                    json.loads(data_json.decode("utf-8"))
                    if data_json is not None
                    else None
                )
            except (ValueError, RecursionError):
                skipped += row_in_window
                continue
            if not isinstance(msg, dict):
                skipped += row_in_window
                continue
            role = msg.get("role")
            tokens_raw = msg.get("tokens")
            if role != "assistant":
                if isinstance(role, str) and role:
                    continue
                if tokens_raw is None:
                    continue
            t_raw = msg.get("time")
            if tokens_raw is None:
                tokens = {}
            elif isinstance(tokens_raw, dict):
                tokens = tokens_raw
            else:
                tokens = None
            # Date the message by its row when the payload time is unusable.
            created = t_raw.get("created") if isinstance(t_raw, dict) else None
            if isinstance(created, str) and not created.strip():
                created = None
            try:
                ms = _coerce_int(created) if created is not None else row_ms
            except ValueError:
                ms = row_ms
            if ms is None or not since_ms <= ms <= until_ms:
                continue
            if role != "assistant" or tokens is None:
                skipped += 1
                continue
            cache_raw = tokens.get("cache")
            if cache_raw is None:
                cache = {}
            elif isinstance(cache_raw, dict):
                cache = cache_raw
            else:
                skipped += 1
                continue
            provider_raw = msg.get("providerID")
            model_raw = msg.get("modelID")
            if provider_raw in (None, ""):
                provider = "unknown"
            elif isinstance(provider_raw, str):
                provider = provider_raw
            else:
                skipped += 1
                continue
            if model_raw in (None, ""):
                model = "unknown"
            elif isinstance(model_raw, str):
                model = model_raw
            else:
                skipped += 1
                continue

            try:
                input_tokens = _coerce_int(tokens.get("input"), nonnegative=True)
                output_tokens = _coerce_int(tokens.get("output"), nonnegative=True)
                reasoning_tokens = _coerce_int(
                    tokens.get("reasoning"), nonnegative=True
                )
                cache_write = _coerce_int(cache.get("write"), nonnegative=True)
                cache_read = _coerce_int(cache.get("read"), nonnegative=True)
            except ValueError:
                skipped += 1
                continue
            try:
                date = _epoch_ms_to_date(ms)
            except (OSError, OverflowError, ValueError):
                skipped += 1
                continue

            # A session fork copies messages under new ids and keeps their times
            # and tokens. Two requests never share both millisecond times.
            completed = t_raw.get("completed") if isinstance(t_raw, dict) else None
            alias = None
            if type(created) is int and type(completed) is int:
                copy_key = (
                    created,
                    completed,
                    provider,
                    model,
                    input_tokens,
                    output_tokens,
                    reasoning_tokens,
                    cache_write,
                    cache_read,
                )
                if copy_key in seen:
                    copied += 1
                    continue
                seen.add(copy_key)
                alias = _request_key("copy", *copy_key)

            if args.requests:
                output = output_tokens + reasoning_tokens
                counts = [input_tokens, output, cache_write, 0, cache_read]
                part = [provider, model, *counts]
                shape = {"assistant_turns": 1}
                key = _request_key("message", message_id)
                print(json.dumps([key, alias, date, None, [part], shape]))
                continue

            key = (date, provider, model)
            b = buckets[key]
            b["input_tokens"] += input_tokens
            # Fold reasoning into output so the central aiusage pricing path
            # treats every reader's row uniformly (OpenAI bills reasoning at
            # the output rate).
            b["output_tokens"] += output_tokens + reasoning_tokens
            b["cache_creation_tokens"] += cache_write
            b["cache_read_tokens"] += cache_read
            b["messages"] += 1
            shape_buckets[(date, provider, model)]["assistant_turns"] += 1
    except sqlite3.Error as e:
        print(json.dumps({"error": f"query failed: {e}"}))
        return 5
    finally:
        conn.close()

    if args.requests:
        issues = {"skipped message rows": skipped} if skipped else {}
        print(json.dumps({"issues": issues, "shape_counters": SHAPE_COUNTERS}))
        return 0

    daily = []
    for (date, provider, model), b in sorted(buckets.items()):
        daily.append(
            {
                "date": date,
                "provider": provider,
                "model": model,
                **b,
            }
        )

    shape = []
    for (date, provider, model), b in sorted(shape_buckets.items()):
        shape.append(
            {
                "date": date,
                "provider": provider,
                "model": model,
                **b,
                "supported_counters": SHAPE_COUNTERS,
            }
        )

    out = {
        "daily": daily,
        "shape": shape,
        "source_anchors": source_anchors,
        "warnings": [f"incomplete scan: skipped message rows={skipped}"]
        if skipped
        else [],
        "skipped_rows": skipped,
        "copied_messages": copied,
        "db_path": db_path,
    }
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
