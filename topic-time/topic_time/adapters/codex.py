"""Codex CLI session archive adapter for topic-time.

Archived layout (produced by session-archive):
`hosts/<host>/harnesses/codex/sessions/YYYY/MM/DD/rollout-*.jsonl[.gz]`, one
file per thread. Every file opens with a `session_meta` record carrying the
thread id, start time, and authoritative cwd.

Subagent threads carry `session_id` (the root thread; guardian reviews carry
`parent_thread_id`) and are folded into the root session as extra paths, the way Claude Code subagent files are; their
events do not count towards the root's keyword density (`parent_scope`).

A forked thread (a subagent or a user fork) begins by replaying its parent's
history, restamped at fork time: tokens, replies, and tool output the parent
already logged. Replay ends at the first `task_started` whose `started_at` is
at or after the fork's `session_meta` time; everything before it is skipped.
A fork whose boundary never appears is skipped whole, with a
`skipped_fork_unknown_boundary` warning. Codex also re-emits an unchanged
`token_count` record; a record identical to the previous one in the file, which
for a fork's first live record is the last replayed one, is skipped. Threads without usable
`token_count` usage fall back to `token_usage_record`; Codex often writes
both for the same request. Codex `output_tokens` already include reasoning.

Text surfaces: typed prompts (`event_msg/user_message` in older logs,
`item_completed/UserMessage` in newer ones), assistant replies
(`response_item/message` or `response_item/agent_message`), tool calls, and tool output. User-role and
developer-role `response_item` messages are injected context (instructions,
environment) and are not searchable. A `request_user_input` call and its
output are tagged `AskUserQuestion`, so waiting for the user's answer is not
counted as tool time.
"""

from __future__ import annotations

import json
import re
import zlib
from datetime import datetime, timezone
from pathlib import Path

from .model import (
    ASK_USER_QUESTION,
    AdapterWarning,
    NormalizedEvent,
    NormalizedSession,
    ParseCounters,
    SessionDescriptor,
    SessionPart,
    UsageBundle,
    coerce_int,
    emit_warnings,
    open_jsonl_binary,
    parse_ts,
    read_jsonl,
    stringify_values,
    surfaces,
)

from .discovery import iter_harness_jsonl_files

HARNESS = "codex"
META_TYPE = "session_meta"
PROVIDER = "openai"
# `started_at` is whole seconds; the fork header has sub-second precision.
_TOOL_CALLS = {"function_call": "arguments", "custom_tool_call": "input"}
_TOOL_OUTPUTS = {"function_call_output", "custom_tool_call_output"}
# Blocks until the user answers; the async variant returns at once.
ASK_USER_TOOL = "request_user_input"
# Same fallback as aiusage's Codex reader, for logs that never name a model.
LEGACY_FALLBACK_MODEL = "gpt-5"
# Threads these clients start are driven by a program, not typed by a person.
MACHINE_ORIGINATORS = frozenset({"Claude Code", "codex_exec"})


def discover_descriptors(
    archive_root: Path,
    *,
    counters: ParseCounters | None = None,
    debug: bool = False,
) -> list[SessionDescriptor]:
    warnings: list[AdapterWarning] = []
    threads: dict[tuple[str, str], tuple[Path, dict, object]] = {}
    for host, _session_dir, _name, path in iter_harness_jsonl_files(
        archive_root, HARNESS
    ):
        meta = _read_meta(path, warnings, counters)
        if meta is None:
            continue
        payload, raw_ts = meta
        thread_id = payload.get("id")
        if not isinstance(thread_id, str) or not thread_id:
            warnings.append(
                AdapterWarning(
                    path, 1, "invalid_session_header", "Codex session_meta has no id"
                )
            )
            continue
        key = (host, thread_id)
        # The mirror writes .gz; prefer it if a plain copy sits beside it.
        if key in threads and threads[key][0].suffix == ".gz":
            continue
        threads[key] = (path, payload, raw_ts)

    children: dict[tuple[str, str], list[Path]] = {}
    roots: list[tuple[str, str]] = []
    for host, thread_id in threads:
        root_id = _root_thread(threads, host, thread_id)
        if root_id != thread_id:
            children.setdefault((host, root_id), []).append(
                threads[(host, thread_id)][0]
            )
        else:
            roots.append((host, thread_id))

    descriptors: list[SessionDescriptor] = []
    for host, thread_id in roots:
        path, payload, raw_ts = threads[(host, thread_id)]
        start_ts = parse_ts(payload.get("timestamp")) or parse_ts(raw_ts)
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
        descriptors.append(
            SessionDescriptor(
                harness=HARNESS,
                host=host,
                sid=thread_id,
                # Codex directories are dates, not projects.
                cwd_slug=thread_id,
                cwd=cwd,
                paths=(path, *sorted(children.get((host, thread_id), []))),
                header_ts=start_ts,
                start_ts=start_ts,
                start_ts_authoritative=start_ts is not None,
                cwd_authoritative=cwd is not None,
            )
        )
    emit_warnings(warnings, debug=debug)
    return sorted(descriptors, key=lambda s: (s.host, s.sid, str(s.paths[0])))


def parse_descriptor(
    descriptor: SessionDescriptor,
    *,
    counters: ParseCounters | None = None,
    debug: bool = False,
) -> NormalizedSession:
    if counters is not None:
        counters.sessions_parsed += 1
    parts = [parse_part(descriptor, i, counters) for i in range(len(descriptor.paths))]
    session = join_parts(descriptor, parts)
    emit_warnings(session.warnings, debug=debug)
    return session


def parse_part(
    descriptor: SessionDescriptor, index: int, counters: ParseCounters | None = None
) -> SessionPart:
    part = SessionPart()
    root = _read_meta(descriptor.paths[0], [], None) if index else None
    part.events = parse_thread_file(
        descriptor.paths[index],
        part.warnings,
        parent_scope=index == 0,
        asks_person=root is not None and _interactive(root[0]),
        counters=counters,
    )
    return part


def join_parts(
    descriptor: SessionDescriptor, parts: list[SessionPart]
) -> NormalizedSession:
    session = NormalizedSession(
        harness=HARNESS,
        host=descriptor.host,
        sid=descriptor.sid,
        cwd_slug=descriptor.cwd_slug,
        cwd=descriptor.cwd,
        paths=descriptor.paths,
        header_ts=descriptor.header_ts,
    )
    for part in parts:
        session.events.extend(part.events)
        session.warnings.extend(part.warnings)
    session.events.sort(key=lambda e: (e.ts is None, e.ts, str(e.source_path), e.line))
    return session


def _parent_thread_id(threads: dict, host: str, payload: dict) -> str | None:
    """The root link if that thread is archived, else the direct parent."""
    for key in ("session_id", "parent_thread_id"):
        value = payload.get(key)
        if (
            isinstance(value, str)
            and value
            and value != payload.get("id")
            and (host, value) in threads
        ):
            return value
    return None


def _root_thread(threads: dict, host: str, thread_id: str) -> str:
    """Follow parent links to the outermost thread present in the archive."""
    visited: dict[str, int] = {}
    while True:
        visited[thread_id] = len(visited)
        parent = _parent_thread_id(threads, host, threads[(host, thread_id)][1])
        if parent is None:
            return thread_id
        if parent in visited:
            return min(list(visited)[visited[parent] :])
        thread_id = parent


def _read_meta(
    path: Path,
    warnings: list[AdapterWarning],
    counters: ParseCounters | None,
) -> tuple[dict, object] | None:
    try:
        with open_jsonl_binary(path, counters) as fh:
            for line_no, line in enumerate(fh, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    record = json.loads(stripped.decode("utf-8"))
                except (ValueError, RecursionError):
                    record = None
                payload = record.get("payload") if isinstance(record, dict) else None
                if not isinstance(payload, dict) or record.get("type") != META_TYPE:
                    warnings.append(
                        AdapterWarning(
                            path,
                            line_no,
                            "invalid_session_header",
                            "missing Codex session_meta record",
                        )
                    )
                    return None
                return payload, record.get("timestamp")
    except (OSError, EOFError, UnicodeError, zlib.error) as exc:
        warnings.append(AdapterWarning(path, 0, "read_failed", exc.__class__.__name__))
        return None
    return None


def _usage_fingerprint(info: dict, model: str) -> tuple[str, str]:
    """Identify a usage record, as in aiusage's reader.

    An unchanged running total means no new request, whatever model the turn
    names now. Without one, equal usage under another model is a new request.
    """
    has_total = isinstance(info.get("total_token_usage"), dict)
    return "" if has_total else model, json.dumps(info, sort_keys=True)


def parse_thread_file(
    path: Path,
    warnings: list[AdapterWarning],
    *,
    parent_scope: bool = True,
    asks_person: bool = False,
    counters: ParseCounters | None = None,
) -> list[NormalizedEvent]:
    """Events of one thread. `asks_person` says whether a person drives the
    session of a subagent thread, so they answer its questions too."""
    events: list[NormalizedEvent] = []
    fallback_usage: list[NormalizedEvent] = []
    modern_replies: list[NormalizedEvent] = []
    meta: dict | None = None
    in_replay = False
    fork_ts = None
    model: str | None = None
    previous_usage: tuple[str, str] | None = None
    reports_writes = False
    has_legacy_usage = False
    ask_call_ids: set[str] = set()
    human_thread = False

    for line_no, record in read_jsonl(path, warnings, counters):
        rtype = record.get("type")
        payload = record.get("payload")
        if not isinstance(payload, dict):
            if rtype != "token_usage_record":
                continue
            payload = record
        if meta is None:
            if rtype != META_TYPE:
                return []
            meta = payload
            human_thread = _interactive(payload) if parent_scope else asks_person
            model = _model_name(payload.get("model"))
            if payload.get("forked_from_id"):
                in_replay = True
                fork_ts = parse_ts(payload.get("timestamp")) or parse_ts(
                    record.get("timestamp")
                )
            continue
        ptype = payload.get("type")

        if rtype == "turn_context":
            model = _model_name(payload.get("model")) or model
            continue
        if in_replay:
            if rtype == "event_msg" and ptype == "task_started":
                started = _epoch_ts(payload.get("started_at"))
                if started is not None and fork_ts is not None:
                    if (
                        started == fork_ts.replace(microsecond=0)
                        and fork_ts.microsecond
                    ):
                        started = parse_ts(record.get("timestamp"))
                    if started is not None and started >= fork_ts:
                        in_replay = False
            elif rtype == "event_msg" and ptype == "token_count":
                info = payload.get("info")
                if isinstance(info, dict) and isinstance(
                    info.get("total_token_usage"), dict
                ):
                    previous_usage = _usage_fingerprint(info, "")
            continue

        if rtype == "token_usage_record":
            if not has_legacy_usage:
                usage = _usage_bundle(
                    payload.get("usage"),
                    _model_name(payload.get("model")) or model or "",
                    reports_writes,
                )
                if usage is not None:
                    fallback_usage.append(
                        NormalizedEvent(
                            ts=None,
                            source_path=path,
                            line=line_no,
                            kind="metadata",
                            provider=PROVIDER,
                            model=_model_name(payload.get("model"))
                            or model
                            or LEGACY_FALLBACK_MODEL,
                            usage=usage,
                            parent_scope=parent_scope,
                        )
                    )
            continue

        ts = parse_ts(record.get("timestamp"))
        if rtype == "event_msg" and ptype == "token_count":
            info = payload.get("info")
            if not isinstance(info, dict):
                continue
            # A model named on the usage record sticks, as in aiusage's reader.
            model = (
                _model_name(info.get("model"))
                or _model_name(info.get("model_name"))
                or _model_name(payload.get("model"))
                or model
            )
            fingerprint = _usage_fingerprint(info, model or LEGACY_FALLBACK_MODEL)
            if fingerprint == previous_usage:
                continue
            previous_usage = fingerprint
            last = info.get("last_token_usage")
            if isinstance(last, dict) and coerce_int(
                last.get("cache_write_input_tokens")
            ):
                reports_writes = True
            usage = _usage_bundle(last, model or LEGACY_FALLBACK_MODEL, reports_writes)
            if usage is not None:
                has_legacy_usage = True
                fallback_usage.clear()
                events.append(
                    NormalizedEvent(
                        ts=None,
                        source_path=path,
                        line=line_no,
                        kind="metadata",
                        provider=PROVIDER,
                        model=model or LEGACY_FALLBACK_MODEL,
                        usage=usage,
                        parent_scope=parent_scope,
                    )
                )
            continue

        event = _text_event(
            rtype,
            ptype,
            payload,
            ts,
            path,
            line_no,
            parent_scope,
            ask_call_ids,
            human_thread,
        )
        if event is not None:
            if rtype == "response_item" and ptype == "agent_message":
                modern_replies.append(event)
            else:
                events.append(event)
    if in_replay:
        warnings.append(
            AdapterWarning(
                path,
                0,
                "skipped_fork_unknown_boundary",
                "forked thread never reached its own task; skipped",
            )
        )
    if modern_replies:
        legacy_replies = {
            (event.ts, event.text_surfaces)
            for event in events
            if event.kind == "assistant_text"
        }
        events.extend(
            event
            for event in modern_replies
            if (event.ts, event.text_surfaces) not in legacy_replies
        )
    events.extend(fallback_usage)
    return events


def _interactive(meta: dict) -> bool:
    """A thread a person drives, not one run by exec or another agent.

    Subagent threads carry a dict source; logs without a source predate the
    field and count as interactive unless their originator is a program.
    """
    source = meta.get("source")
    if source is not None and (not isinstance(source, str) or source == "exec"):
        return False
    originator = meta.get("originator")
    return not isinstance(originator, str) or originator not in MACHINE_ORIGINATORS


def _model_name(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _epoch_ts(value: object):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        seconds = value / 1000 if value > 1e11 else value
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


# OpenAI charges for cache writes since GPT-5.6, on prompts of at least 1,024
# tokens. As in aiusage's Codex reader, a file that never reports them gets the
# uncached input of such requests counted as writes.
CACHE_WRITE_MIN_VERSION = (5, 6)
CACHE_WRITE_MIN_PROMPT = 1024
GPT_VERSION = re.compile(r"(?:openai/)?gpt-(\d{1,3})(?:\.(\d{1,3}))?(?![\d.])", re.I)


def _charges_cache_writes(model: str) -> bool:
    match = GPT_VERSION.match(model)
    return bool(match) and (
        (int(match[1]), int(match[2] or 0)) >= CACHE_WRITE_MIN_VERSION
    )


def _usage_bundle(
    last: object, model: str = "", reports_writes: bool = False
) -> UsageBundle | None:
    if not isinstance(last, dict):
        return None
    raw_input = coerce_int(last.get("input_tokens"))
    cached = min(raw_input, coerce_int(last.get("cached_input_tokens")))
    output = coerce_int(last.get("output_tokens"))
    if not raw_input and not output:
        # An empty record must not displace the thread's fallback usage.
        return None
    uncached = raw_input - cached
    written = min(uncached, coerce_int(last.get("cache_write_input_tokens")))
    if (
        not written
        and not reports_writes
        and raw_input >= CACHE_WRITE_MIN_PROMPT
        and _charges_cache_writes(model)
    ):
        written = uncached
    return UsageBundle(
        # Input includes cached and written input; output already includes reasoning.
        input=uncached - written,
        output=output,
        cache_creation=written,
        cache_read=cached,
    )


def _text_event(
    rtype,
    ptype,
    payload: dict,
    ts,
    path: Path,
    line_no: int,
    parent_scope: bool,
    ask_call_ids: set[str],
    human_thread: bool,
) -> NormalizedEvent | None:
    def event(kind: str, found, tool_name: str = "", **links) -> NormalizedEvent:
        return NormalizedEvent(
            ts=ts,
            source_path=path,
            line=line_no,
            kind=kind,
            text_surfaces=found,
            tool_name=tool_name,
            parent_scope=parent_scope,
            # Unset lets the report count prompts and tagged answers.
            human_input=None if human_thread else False,
            **links,
        )

    if rtype == "event_msg" and ptype == "user_message":
        text = payload.get("message") if isinstance(payload.get("message"), str) else ""
        return event("user_prompt", surfaces(text, "prompt"))
    if rtype == "event_msg" and ptype == "item_completed":
        item = payload.get("item")
        if isinstance(item, dict) and item.get("type") == "UserMessage":
            return event(
                "user_prompt", surfaces(_join_text(item.get("content")), "prompt")
            )
        return None
    if rtype != "response_item" or not isinstance(ptype, str):
        return None
    if ptype == "agent_message" or (
        ptype == "message" and payload.get("role") == "assistant"
    ):
        return event(
            "assistant_text", surfaces(_join_text(payload.get("content")), "assistant")
        )
    call_id = payload.get("call_id")
    if not isinstance(call_id, str):
        call_id = None
    if ptype in _TOOL_CALLS:
        name = payload.get("name") if isinstance(payload.get("name"), str) else ""
        parts = [name] if name else []
        parts.extend(_tool_input_values(payload.get(_TOOL_CALLS[ptype])))
        if name == ASK_USER_TOOL:
            if call_id is not None:
                ask_call_ids.add(call_id)
            name = ASK_USER_QUESTION
        return event(
            "assistant_tool",
            surfaces("\n".join(parts), "tool_use"),
            name,
            tool_calls=() if call_id is None else ((call_id, name),),
        )
    if ptype in _TOOL_OUTPUTS:
        output = payload.get("output")
        text = output if isinstance(output, str) else _join_text(output)
        return event(
            "tool_result",
            surfaces(text, "tool_result"),
            ASK_USER_QUESTION if call_id in ask_call_ids else "",
            tool_results=() if call_id is None else (call_id,),
        )
    return None


def _tool_input_values(raw: object) -> list[str]:
    # function_call arguments are a JSON object encoded as a string.
    if isinstance(raw, str):
        try:
            return stringify_values(json.loads(raw))
        except (ValueError, RecursionError):
            return [raw] if raw else []
    return stringify_values(raw)


def _join_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, dict) and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(parts)
