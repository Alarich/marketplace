#!/usr/bin/env python3
"""Walk Claude Code's project JSONL files and emit daily per-model token totals as JSON.

Self-contained so it can be streamed over SSH stdin:

    cat claude-reader.py | ssh HOST python3 -I - --since 20260401 --until 20260421

Emits JSON to stdout:
    {"daily": [
        {"date": "2026-04-21", "provider": "anthropic", "model": "claude-opus-4-7",
         "input_tokens": ..., "output_tokens": ...,
         "cache_creation_tokens": ..., "cache_creation_1h_tokens": ...,
         "cache_read_tokens": ..., "messages": ...}
     ],
     "shape": [...],
     "source_anchors": ["..."],
     "warnings": [...],
     "notices": [...]
    }

`cache_creation_1h_tokens` is the 1-hour-TTL share of `cache_creation_tokens`.
Advisor iterations nested in `usage.iterations` are emitted under their own model.
Any warning marks the scan incomplete; notices only inform.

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
from datetime import date, datetime

DEFAULT_ROOT = os.path.expanduser("~/.claude/projects")
PROVIDER = "anthropic"
WARN_THRESHOLD = 0.05  # emit warnings when unparseable/unknown share exceeds 5%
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
    "read": "read_calls",
    "grep": "read_calls",
    "glob": "read_calls",
    "ls": "read_calls",
    "edit": "edit_calls",
    "multiedit": "edit_calls",
    "write": "write_calls",
    "bash": "bash_calls",
    "shell": "bash_calls",
    "task": "agent_calls",
    "agent": "agent_calls",
    "subagent": "agent_calls",
    "websearch": "search_calls",
    "web_search": "search_calls",
    "search": "search_calls",
}
USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_tokens",
    "cache_creation_1h_tokens",
    "cache_read_tokens",
)


def _shape_bucket():
    return {counter: 0 for counter in SHAPE_COUNTERS}


def _merge_shape_counts(target: dict, source: dict) -> None:
    for counter in SHAPE_COUNTERS:
        target[counter] += int(source.get(counter, 0) or 0)


def _bucket_tool_name(name) -> str:
    if not isinstance(name, str):
        return "other_tool_calls"
    return TOOL_BUCKETS.get(name.replace("-", "_").lower(), "other_tool_calls")


def _iter_content_items(content):
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                yield item
    elif isinstance(content, dict):
        yield content


def _parse_yyyymmdd_local(s: str) -> date:
    # Window bounds are interpreted in the local timezone — matches ccusage's
    # default bucketing (Intl.DateTimeFormat with the system timezone).
    if len(s) != 8 or not s.isascii() or not s.isdecimal():
        raise ValueError(f"expected YYYYMMDD, got {s!r}")
    return datetime.strptime(s, "%Y%m%d").date()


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
            if value >= 0 and (not isinstance(v, float) or v == value):
                return value
    issues["invalid token counts"] += 1
    return 0


def _one_hour_writes(part: dict, issues: Counter) -> int:
    cache_creation = part.get("cache_creation")
    if not isinstance(cache_creation, dict):
        return 0
    return _coerce_int(cache_creation.get("ephemeral_1h_input_tokens"), issues)


def _iterations(usage: dict) -> list[dict]:
    raw = usage.get("iterations")
    if not isinstance(raw, list):
        return []
    return [it for it in raw if isinstance(it, dict)]


def _usage_tokens(part: dict, issues: Counter, one_hour: int | None = None) -> dict:
    cache_create = _coerce_int(part.get("cache_creation_input_tokens"), issues)
    if one_hour is None:
        one_hour = _one_hour_writes(part, issues)
    return {
        "input_tokens": _coerce_int(part.get("input_tokens"), issues),
        "output_tokens": _coerce_int(part.get("output_tokens"), issues),
        "cache_creation_tokens": cache_create,
        "cache_creation_1h_tokens": min(one_hour, cache_create),
        "cache_read_tokens": _coerce_int(part.get("cache_read_input_tokens"), issues),
    }


def request_usage_by_model(
    model: str, usage: dict, issues: Counter | None = None
) -> list[tuple[str, dict]]:
    """Split one request's usage into (model, tokens) parts.

    The top-level counts cover only the executor's `message` iterations, so they
    stay with the executor; every other iteration (advisor calls) is billed
    under its own model. When another model took over the request, they repeat
    its `fallback_message` iteration instead. The top-level `cache_creation` split can describe only
    the first iteration, so the 1-hour share is summed from the iterations.
    """
    if issues is None:
        issues = Counter()
    iterations = _iterations(usage)
    executor_parts = [it for it in iterations if it.get("type") == "fallback_message"]
    if not executor_parts:
        executor_parts = [it for it in iterations if it.get("type") == "message"]
    # The top-level and iteration summaries can overlap or be partial.
    one_hour = max(
        _one_hour_writes(usage, issues),
        sum(_one_hour_writes(it, issues) for it in executor_parts),
    )
    parts = [(model, _usage_tokens(usage, issues, one_hour))]
    for it in iterations:
        if it.get("type") in ("message", "fallback_message"):
            continue
        it_model = it.get("model")
        if not isinstance(it_model, str) or not it_model:
            it_model = f"{model}-{it.get('type') or 'iteration'}"
        parts.append((it_model, _usage_tokens(it, issues)))
    return parts


def usage_rank(usage: dict) -> tuple[int, int]:
    """Order copies of one response's usage: the larger is the more complete.

    Claude Code can log a placeholder count with the first content blocks and
    the final one with a later block. A copied transcript can stop in between,
    so the last line is not always the final count.
    """
    parts = [tokens for _, tokens in request_usage_by_model("", usage)]
    return (
        sum(
            tokens[field]
            for tokens in parts
            for field in USAGE_FIELDS
            if field != "cache_creation_1h_tokens"  # part of cache_creation_tokens
        ),
        sum(tokens["cache_creation_1h_tokens"] for tokens in parts),
    )


# Types found inside a response, which do not identify the record around them.
RESPONSE_PART_TYPES = {
    b"message",
    b"text",
    b"thinking",
    b"redacted_thinking",
    b"tool_use",
}


# Usage may be lost here, but nothing shows that it is.
NOTICE_ONLY = {"unidentifiable damaged lines", "unfinished last lines"}


def _damaged_line_kind(line: bytes) -> str | None:
    """Tell from an unparseable line's bytes whether it can hide usage."""
    if b'"assistant"' in line or b'"usage"' in line:
        return "damaged response lines"
    types = set(re.findall(rb'"type"\s*:\s*"([\w-]+)"', line))
    if types - RESPONSE_PART_TYPES:
        return None
    return "unidentifiable damaged lines"


def _is_prompt_text(text: str) -> bool:
    # Claude transcripts can include command output and injected reminders
    # without metadata flags. Ordinary markup remains valid prompt text.
    text = text.strip()
    return bool(text) and not text.startswith(
        (
            "<local-command-",
            "<command-name>",
            "<command-message>",
            "<system-reminder>",
            "<task-notification>",
            "<bash-input>",
            "<bash-stdout>",
            "<bash-stderr>",
            "[Request interrupted by user",
        )
    )


def _is_human_prompt(record: dict, content) -> bool:
    if record.get("isMeta") or record.get("isCompactSummary"):
        return False
    if isinstance(content, str):
        return _is_prompt_text(content)
    texts = []
    for item in _iter_content_items(content):
        if item.get("type") == "tool_result":
            return False
        if item.get("type") == "text" and isinstance(item.get("text"), str):
            texts.append(item["text"].strip())
    return any(_is_prompt_text(text) for text in texts)


SOURCE_ANCHOR_COUNT = 5


def source_anchors(root: str, relative_paths: list[str]) -> list[str]:
    """Fingerprint the transcript store by its real path and first session files.

    Hosts that mount one shared home directory report overlapping anchors, so
    the collector stores their rows once. An empty store has no anchors.
    """
    real_root = os.path.realpath(root)
    return [
        hashlib.sha256(
            f"{real_root}\n{rel}".encode("utf-8", errors="surrogateescape")
        ).hexdigest()[:24]
        for rel in sorted(relative_paths)[:SOURCE_ANCHOR_COUNT]
    ]


def _is_subagent_path(path: str) -> bool:
    """Whether a log is a subagent's, including those a workflow started."""
    folders = os.path.dirname(path).split(os.sep)
    return folders[-1] == "subagents" or folders[-3:-1] == ["subagents", "workflows"]


def _walk_jsonl(root: str, issues: Counter):
    def onerror(_error):
        issues["directory scan failures"] += 1

    for dirpath, _dirnames, filenames in os.walk(root, onerror=onerror):
        for name in filenames:
            if not name.endswith(".jsonl"):
                continue
            path = os.path.join(dirpath, name)
            try:
                mode = os.lstat(path).st_mode
            except OSError:
                issues["file stat failures"] += 1
                continue
            if stat.S_ISREG(mode):
                yield path
            elif not stat.S_ISLNK(mode):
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
        # Large transcripts otherwise incur a read syscall every few KB.
        stream = open(path, "rb", buffering=1024 * 1024, opener=open_regular)
    except OSError:
        issues["file open failures"] += 1
        return
    try:
        with stream:
            if path.endswith(".gz"):
                yield from _open_gzip(stream)
            else:
                yield from stream
    except (OSError, EOFError, zlib.error):
        issues[
            "damaged archived files" if path.endswith(".gz") else "file read failures"
        ] += 1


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
        description="Dump daily token totals from Claude project JSONLs"
    )
    p.add_argument(
        "--since", required=True, help="inclusive start date YYYYMMDD (local timezone)"
    )
    p.add_argument(
        "--until", required=True, help="inclusive end date YYYYMMDD (local timezone)"
    )
    p.add_argument(
        "--root", default=DEFAULT_ROOT, help="root directory of Claude projects"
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
        since_d = _parse_yyyymmdd_local(args.since)
        until_d = _parse_yyyymmdd_local(args.until)
    except ValueError as e:
        print(json.dumps({"error": f"bad date: {e}"}))
        return 2
    if since_d > until_d:
        print(json.dumps({"error": "since is after until"}))
        return 2

    root = os.path.expanduser(args.root)
    if not args.files and not os.path.isdir(root):
        print(json.dumps({"error": f"root not found: {root}"}))
        return 3

    since_iso = since_d.isoformat()
    until_iso = until_d.isoformat()
    buckets: dict[tuple, dict] = defaultdict(
        lambda: {**dict.fromkeys(USAGE_FIELDS, 0), "messages": 0}
    )
    shape_buckets: dict[tuple, dict] = defaultdict(_shape_bucket)
    seen_tool_use_ids: set[str] = set()
    seen_tool_result_ids: set[str] = set()
    sessions_seen: set[tuple] = set()
    relative_paths: list[str] = []
    issues: Counter = Counter()
    notices: Counter = Counter()
    requests: list[dict] = []
    requests_by_key: dict[tuple, dict | None] = {}  # None outside the window
    seen_prompt_ids: set[str] = set()
    total_lines = 0
    unparseable_lines = 0
    skipped_no_usage = 0
    skipped_synthetic = 0
    dedup_dropped = 0

    def report_undated(undated: Counter, after: str | None, before: str) -> None:
        # The records around a gap date it, so old damage leaves the window.
        if (after is None or after <= until_iso) and since_iso <= before:
            for label, count in undated.items():
                target = notices if label in NOTICE_ONLY else issues
                target[label] += count
        undated.clear()

    oldest = 0.0
    if args.requests:
        # Nothing written before the first day can hold requests from it.
        oldest = datetime.combine(since_d, datetime.min.time()).timestamp()
    unkeyed: Counter = Counter()

    def emit_requests() -> None:
        for request in requests:
            parts = [
                [PROVIDER, model, *(tokens[field] for field in USAGE_FIELDS)]
                for model, tokens in request_usage_by_model(
                    request["model"], request["usage"], issues
                )
            ]
            _emit_request(
                request["key"],
                request["date"],
                parts,
                session=request["session"],
                shape={"assistant_turns": 1, **request["shape"]},
            )

    for path in _listed_files(args.files) if args.files else _walk_jsonl(root, issues):
        if args.files:
            # Every file by itself; the caller compares their requests.
            emit_requests()
            requests.clear()
            for seen in (
                requests_by_key,
                seen_tool_use_ids,
                seen_tool_result_ids,
                seen_prompt_ids,
                unkeyed,
            ):
                seen.clear()
        elif args.requests:
            try:
                if os.stat(path).st_mtime < oldest:
                    continue
            except OSError:
                continue
        relative_paths.append(os.path.relpath(path, root))
        session_id = _request_key(
            os.path.basename(path)[: -len(".jsonl.gz" if args.files else ".jsonl")]
        )
        # What to add to the next request, and the request each tool call is in.
        waiting: Counter = Counter()
        tool_requests: dict[str, dict] = {}
        last_request: dict | None = None
        is_subagent_file = _is_subagent_path(path)
        pending_user_shape: dict[str, dict] = defaultdict(_shape_bucket)
        pending_prompts: dict[str, list] = defaultdict(list)
        undated: Counter = Counter()
        last_date: str | None = None
        last_model_by_date: dict[str, str] = {}
        tool_models: dict[str, str] = {}
        for line in _session_lines(path, issues):
            total_lines += 1
            unfinished = not line.endswith(b"\n")
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError) as error:
                unparseable_lines += 1
                if unfinished:
                    # A live session may still be writing its last line.
                    undated["unfinished last lines"] += 1
                    continue
                if isinstance(error, UnicodeDecodeError):
                    undated["invalid UTF-8 lines"] += 1
                    continue
                kind = _damaged_line_kind(line)
                if kind:
                    undated[kind] += 1
                continue

            if not isinstance(r, dict):
                continue
            rtype = r.get("type")
            if rtype not in ("assistant", "user"):
                continue
            # Skip API error notifications (usage limit, transient errors) —
            # ccusage's schema flags these via isApiErrorMessage and they
            # don't reflect billable API calls.
            if r.get("isApiErrorMessage"):
                if rtype == "assistant":
                    # Count API-error friction if enough metadata exists to bucket it.
                    err_msg = (
                        r.get("message") if isinstance(r.get("message"), dict) else {}
                    )
                    err_model = (
                        err_msg.get("model") if isinstance(err_msg, dict) else None
                    )
                    err_ts = _parse_iso_timestamp(r.get("timestamp"))
                    if isinstance(err_model, str) and err_model and err_ts is not None:
                        try:
                            date_iso = err_ts.astimezone().date().isoformat()
                        except (OverflowError, OSError, ValueError):
                            issues["invalid event timestamps"] += 1
                            continue
                        if since_iso <= date_iso <= until_iso:
                            shape_buckets[(date_iso, err_model)]["tool_errors"] += 1
                            (last_request["shape"] if last_request else waiting)[
                                "tool_errors"
                            ] += 1
                continue
            msg = r.get("message")
            if not isinstance(msg, dict):
                continue
            model = msg.get("model")
            if rtype == "assistant" and (
                not isinstance(model, str)
                or not model
                or model.startswith("<synthetic")
            ):
                skipped_synthetic += 1
                continue
            usage = msg.get("usage")
            ts = _parse_iso_timestamp(r.get("timestamp"))
            # Bucket by local-timezone date to match ccusage's default
            # (Intl.DateTimeFormat with the system timezone).
            try:
                date_iso = ts.astimezone().date().isoformat() if ts else None
            except (OverflowError, OSError, ValueError):
                date_iso = None
            if date_iso is None:
                skipped_no_usage += 1
                if rtype == "assistant" and isinstance(usage, dict):
                    undated["usage records without usable timestamps"] += 1
                continue
            if undated:
                report_undated(undated, last_date, date_iso)
            last_date = date_iso
            in_window = since_iso <= date_iso <= until_iso
            if (
                rtype == "assistant"
                and isinstance(usage, dict)
                and usage.get("speed") == "fast"
            ):
                # ccusage emits message.usage.speed === 'fast' as a separate
                # `<model>-fast` bucket; mirror that.
                model = f"{model}-fast"

            line_tools: Counter = Counter()
            line_tool_ids = []
            if rtype == "assistant":
                # Claude Code writes one line per content block, so each
                # tool_use block usually sits on a line the dedup below drops.
                for item in _iter_content_items(msg.get("content")):
                    if item.get("type") != "tool_use":
                        continue
                    tool_use_id = item.get("id")
                    if isinstance(tool_use_id, str) and tool_use_id:
                        tool_models.setdefault(tool_use_id, model)
                        if tool_use_id in seen_tool_use_ids:
                            continue
                        seen_tool_use_ids.add(tool_use_id)
                        line_tool_ids.append(tool_use_id)
                    if not in_window:
                        continue
                    sb = shape_buckets[(date_iso, model)]
                    sb["tool_uses"] += 1
                    sb[_bucket_tool_name(item.get("name"))] += 1
                    line_tools["tool_uses"] += 1
                    line_tools[_bucket_tool_name(item.get("name"))] += 1

            if rtype == "assistant" and not isinstance(usage, dict):
                skipped_no_usage += 1
                waiting.update(line_tools)
                continue

            if rtype == "user":
                pending = _shape_bucket()
                if (
                    in_window
                    and not is_subagent_file
                    and _is_human_prompt(r, msg.get("content"))
                ):
                    pending_prompts[date_iso].append(r.get("uuid"))
                for item in _iter_content_items(msg.get("content")):
                    if item.get("type") != "tool_result":
                        continue
                    tool_id = item.get("tool_use_id")
                    # User records carry no request id, so a copied transcript
                    # repeats its results past the dedup above.
                    if isinstance(tool_id, str) and tool_id:
                        if tool_id in seen_tool_result_ids:
                            continue
                        seen_tool_result_ids.add(tool_id)
                    if not in_window:
                        continue
                    target_model = (
                        tool_models.get(tool_id) if isinstance(tool_id, str) else None
                    ) or last_model_by_date.get(date_iso)
                    counts = (
                        shape_buckets[(date_iso, target_model)]
                        if target_model
                        else pending
                    )
                    counts["tool_results"] += 1
                    request = (
                        tool_requests.get(tool_id) if isinstance(tool_id, str) else None
                    ) or last_request
                    request_shape = request["shape"] if request else waiting
                    request_shape["tool_results"] += 1
                    if item.get("is_error"):
                        counts["tool_errors"] += 1
                        request_shape["tool_errors"] += 1
                if any(pending.values()):
                    _merge_shape_counts(pending_user_shape[date_iso], pending)
                continue

            req_id = r.get("requestId")
            msg_id = msg.get("id")
            key = None
            if isinstance(msg_id, str) and msg_id:
                # Some gateways and cloud providers return no request id.
                key = (req_id if isinstance(req_id, str) else "", msg_id)
                if key in requests_by_key:
                    dedup_dropped += 1
                    # The first copy keeps its date, so a response never moves
                    # between days that are already stored.
                    request = requests_by_key[key]
                    if (
                        request is not None
                        and usage != request["usage"]
                        and usage_rank(usage) > usage_rank(request["usage"])
                    ):
                        request.update(model=model, usage=usage)
                    if request is not None:
                        request["shape"].update(line_tools)
                        for tool_use_id in line_tool_ids:
                            tool_requests[tool_use_id] = request
                    continue
                requests_by_key[key] = None

            # Keep each prompt on its own day when its response arrives later.
            for prompt_day in list(pending_prompts):
                if prompt_day <= date_iso:
                    for prompt_id in pending_prompts.pop(prompt_day):
                        # A copied transcript repeats its prompts under their ids.
                        if isinstance(prompt_id, str) and prompt_id:
                            if prompt_id in seen_prompt_ids:
                                continue
                            seen_prompt_ids.add(prompt_id)
                        shape_buckets[(prompt_day, model)]["user_prompts"] += 1
                        waiting["user_prompts"] += 1
            for prompt_day in list(pending_user_shape):
                if prompt_day <= date_iso:
                    _merge_shape_counts(
                        shape_buckets[(prompt_day, model)],
                        pending_user_shape.pop(prompt_day),
                    )
            if not in_window:
                continue

            if key is None:
                identity = _request_key("line", r.get("uuid") or line)
                unkeyed[identity] += 1
                request_key = _request_key(identity, unkeyed[identity])
            else:
                request_key = _request_key(*key)
            request: dict = {
                "key": request_key,
                "date": date_iso,
                "model": model,
                "usage": usage,
                "session": session_id,
                "shape": waiting + line_tools,
            }
            waiting.clear()
            last_request = request
            for tool_use_id in line_tool_ids:
                tool_requests[tool_use_id] = request
            requests.append(request)
            if key is not None:
                requests_by_key[key] = request

            sb = shape_buckets[(date_iso, model)]
            last_model_by_date[date_iso] = model
            sb["assistant_turns"] += 1
            session_key = (date_iso, model, path)
            if session_key not in sessions_seen:
                sessions_seen.add(session_key)
                sb["sessions"] += 1

        if undated:
            try:
                modified = datetime.fromtimestamp(os.stat(path).st_mtime)
                end = max(modified.date().isoformat(), last_date or "")
            except (OverflowError, OSError, ValueError):
                end = until_iso
            report_undated(undated, last_date, end)

    if args.requests:
        emit_requests()
        print(json.dumps({"issues": issues, "shape_counters": SHAPE_COUNTERS}))
        return 0

    for request in requests:
        for part_model, tokens in request_usage_by_model(
            request["model"], request["usage"], issues
        ):
            b = buckets[(request["date"], part_model)]
            for field in USAGE_FIELDS:
                b[field] += tokens[field]
            b["messages"] += 1

    warnings = [f"incomplete scan: {label}={n}" for label, n in sorted(issues.items())]
    if total_lines > 0 and unparseable_lines / total_lines > WARN_THRESHOLD:
        warnings.append(f"unparseable lines: {unparseable_lines}/{total_lines}")

    daily = []
    for (date_iso, model), b in sorted(buckets.items()):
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
        "source_anchors": source_anchors(root, relative_paths),
        "warnings": warnings,
        "notices": [
            f"{label}={n}, usage on them would be missing"
            for label, n in sorted(notices.items())
        ],
        "stats": {
            "total_lines": total_lines,
            "unparseable_lines": unparseable_lines,
            "skipped_no_usage": skipped_no_usage,
            "skipped_synthetic": skipped_synthetic,
            "dedup_dropped": dedup_dropped,
        },
    }
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
