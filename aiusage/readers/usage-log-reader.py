#!/usr/bin/env python3
"""Read a workflow runner's own usage log and emit its model calls as JSON.

Self-contained so it can be streamed over SSH stdin:

    cat usage-log-reader.py | ssh HOST python3 -I - --root '~/usage' --since 20260401 --until 20260421

The folder holds append-only `usage-YYYY-MM.jsonl` files with one line per model
call, in the file of the month in the line's `time`. The format is described in
docs/accounting.md.

Unlike the other readers, this one emits single calls instead of daily sums.
aiusage stores them by id, so a call counts once and stays when its file is gone:

    {"daily": [],
     "calls": [
        {"id": "...", "date": "2026-04-21", "workflow": "...",
         "provider": "openai", "model": "gpt-5.4",
         "input_tokens": ..., "output_tokens": ...,
         "cache_creation_tokens": ..., "cache_creation_1h_tokens": ...,
         "cache_read_tokens": ..., "requests": ..., "tool_calls": ...,
         "tokens_estimated": false, "cost_usd": ...}
     ],
     "warnings": [...], "notices": [...]}

A missing folder or bad argument prints a JSON error and exits non-zero.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import sys
from collections import Counter
from datetime import datetime, timedelta

FORMAT_VERSION = 1
FILE_NAME = re.compile(r"usage-(\d{4}-\d{2})\.jsonl")
FRACTION = re.compile(r"\.(\d+)")
MAX_COUNT = 2**63 - 1


class ReaderArgumentError(ValueError):
    pass


class ReaderArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ReaderArgumentError(message)


def _parse_yyyymmdd(s: str) -> datetime:
    if len(s) != 8 or not s.isascii() or not s.isdecimal():
        raise ValueError(f"expected YYYYMMDD, got {s!r}")
    return datetime.strptime(s, "%Y%m%d")


def _local_date(raw) -> str | None:
    """Local date of an ISO 8601 time, or None when it is unusable or has no zone."""
    if not isinstance(raw, str):
        return None
    # Python 3.8 accepts neither "Z" nor fractions of other than 3 or 6 digits.
    text = FRACTION.sub(lambda m: "." + m[1][:6].ljust(6, "0"), raw.strip(), count=1)
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
        return parsed.astimezone().date().isoformat() if parsed.tzinfo else None
    except (ValueError, OverflowError, OSError):
        return None


def _is_count(value) -> bool:
    return type(value) is int and 0 <= value <= MAX_COUNT


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _provider_and_model(record: dict) -> tuple[str, str]:
    provider, model = _text(record.get("provider")), _text(record.get("model"))
    if record.get("harness") == "pi" and "/" in model:
        prefix, rest = model.split("/", 1)
        if prefix and rest and provider.lower() in ("", prefix.lower()):
            return prefix, rest
    return provider, model


def parse_call(record: dict, date: str) -> dict | None:
    """One log line as a call, or None when its id or token counts are unusable."""
    counts = {}
    for key in ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h"):
        value = record.get(key)
        counts[key] = 0 if value is None else value
        if not _is_count(counts[key]):
            return None
    if record.get("cost_source") == "derived":
        # The provider wrote this input to its cache and charged for that, but
        # the tool did not report it.
        counts["cache_write_5m"] += counts["input"]
        counts["input"] = 0
    if not _text(record.get("id")):
        return None
    cost = record.get("cost_usd")
    if (
        isinstance(cost, bool)
        or not isinstance(cost, (int, float))
        or not math.isfinite(cost)
        or cost < 0
    ):
        cost = None
    provider, model = _provider_and_model(record)
    return {
        "id": record["id"],
        "date": date,
        "workflow": _text(record.get("workflow")),
        "provider": provider,
        "model": model,
        "input_tokens": counts["input"],
        "output_tokens": counts["output"],
        "cache_creation_tokens": counts["cache_write_5m"] + counts["cache_write_1h"],
        "cache_creation_1h_tokens": counts["cache_write_1h"],
        "cache_read_tokens": counts["cache_read"],
        **{
            key: record.get(key) if _is_count(record.get(key)) else None
            for key in ("requests", "tool_calls")
        },
        "tokens_estimated": record.get("tokens_estimated") is True,
        "cost_usd": cost,
    }


def _log_files(root: str, since: datetime, until: datetime, issues: Counter):
    """Log files that can hold calls of the window. A file's month follows the
    offset written in the line, which can be a day or two from the local date."""

    def month(day: datetime, days: int) -> str:
        try:
            day += timedelta(days=days)
        except OverflowError:
            pass
        return f"{day.year:04d}-{day.month:02d}"

    first, last = month(since, -2), month(until, 2)
    try:
        names = sorted(os.listdir(root))
    except OSError:
        issues["directory scan failures"] += 1
        return
    for name in names:
        match = FILE_NAME.fullmatch(name)
        if match and first <= match[1] <= last:
            yield os.path.join(root, name)


def _lines(path: str, issues: Counter):
    def open_regular(name, flags):
        fd = os.open(
            name, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("log is not a regular file")
        except OSError:
            os.close(fd)
            raise
        return fd

    try:
        with open(path, "rb", opener=open_regular) as stream:
            yield from stream
    except OSError:
        issues["file read failures"] += 1


def main(argv: list | None = None) -> int:
    p = ReaderArgumentParser(description="Dump the model calls of a usage log folder")
    p.add_argument("--since", required=True, help="inclusive local start date YYYYMMDD")
    p.add_argument("--until", required=True, help="inclusive local end date YYYYMMDD")
    p.add_argument("--root", required=True, help="folder with usage-YYYY-MM.jsonl")
    try:
        args = p.parse_args(argv)
    except ReaderArgumentError as e:
        print(json.dumps({"error": str(e)}))
        return 2
    try:
        since_dt, until_dt = _parse_yyyymmdd(args.since), _parse_yyyymmdd(args.until)
    except ValueError as e:
        print(json.dumps({"error": f"bad date: {e}"}))
        return 2
    if since_dt > until_dt:
        print(json.dumps({"error": "since is after until"}))
        return 2
    root = os.path.expanduser(args.root)
    if not os.path.isdir(root):
        print(json.dumps({"error": f"folder not found: {root}"}))
        return 3

    since, until = since_dt.date().isoformat(), until_dt.date().isoformat()
    calls: dict[str, dict] = {}
    session_logged: set[str] = set()
    issues: Counter = Counter()
    unfinished = 0

    for path in _log_files(root, since_dt, until_dt, issues):
        previous = ""  # date of the last line that had one
        undated: Counter = Counter()  # problem lines since then
        for raw in _lines(path, issues):
            if not raw.strip():
                continue
            try:
                record = json.loads(raw.decode("utf-8"))
            except (ValueError, RecursionError):
                if not raw.endswith(b"\n"):
                    # A write in progress, or one that was cut off.
                    unfinished += previous <= until
                    continue
                record = None
            if not isinstance(record, dict):
                undated["damaged lines"] += 1
                continue
            version = record.get("v")
            known = type(version) is int and version == FORMAT_VERSION
            date = _local_date(record.get("time"))
            if date is None:
                undated[
                    "lines without a usable time" if known else "unknown format lines"
                ] += 1
                continue
            # A line without a date lies between the dates around it.
            if previous <= until and date >= since:
                issues.update(undated)
            undated.clear()
            previous = date
            if not since <= date <= until:
                continue
            if not known:
                issues["unknown format lines"] += 1
                continue
            call = parse_call(record, date)
            if call is None:
                issues["lines with invalid values"] += 1
                continue
            # The last line with an id counts.
            calls.pop(call["id"], None)
            session_logged.discard(call["id"])
            if record.get("session_logged") is True:
                session_logged.add(call["id"])
            else:
                calls[call["id"]] = call
        if previous <= until:
            issues.update(undated)

    notices = []
    if session_logged:
        notices.append(
            f"left out {len(session_logged)} call(s) that the harness also saved "
            "as a session, which its own reader counts"
        )
    if unfinished:
        notices.append(f"unfinished last lines={unfinished}")
    print(
        json.dumps(
            {
                "daily": [],
                "calls": list(calls.values()),
                "session_logged": sorted(session_logged),
                "warnings": [
                    f"incomplete scan: {name}={count}"
                    for name, count in sorted(issues.items())
                ],
                "notices": notices,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
