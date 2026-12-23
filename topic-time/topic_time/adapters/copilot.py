"""GitHub Copilot CLI session archive adapter for topic-time.

Archived layout (produced by session-archive):
`hosts/<host>/harnesses/copilot/sessions/<session-id>/events.jsonl[.gz]`.

Every log opens with a `session.start` record carrying the session id, start
time, and authoritative cwd. Text surfaces come only from `user.message`,
`assistant.message`, and `tool.execution_complete`; hook, system, instruction,
and compaction-summary records repeat or inject text the user did not work on
and would distort keyword density.

Usage arrives as a separate `session.usage_record` just before the assistant
message it produced. Each record is held per agent and attached to that
agent's next assistant message, so the reply carries the model that was
billed. Usage with no following message, and compaction usage, are kept as
untimed events (outside the timeline) so tokens and cost still count.
"""

from __future__ import annotations

import json
import re
import zlib
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from .model import (
    AdapterWarning,
    NormalizedEvent,
    NormalizedSession,
    ParseCounters,
    SessionDescriptor,
    TextSurface,
    UsageBundle,
    coerce_int,
    emit_warnings,
    open_jsonl_binary,
    parse_ts,
    read_jsonl,
    stringify_values,
)
from .discovery import iter_harness_jsonl_files

HARNESS = "copilot"
START_TYPE = "session.start"
ASK_USER_TOOL = "ask_user"
# Keep model normalisation in sync with aiusage/readers/copilot-reader.py (the
# reader is streamed over SSH and cannot import this module).
# Copilot appends the reasoning effort to BYOK model ids; price the base model.
# `max` is absent on purpose: real model ids end in `-max`.
_EFFORT_SUFFIX = re.compile(r"-(?:minimal|low|medium|high|xhigh)$")
# Copilot labels BYOK traffic by transport, so infer the vendor from the id.
_PROVIDER_BY_PREFIX = (("claude-", "anthropic"), ("gemini-", "gemini"))
_IGNORED_TYPES = frozenset(
    {
        "assistant.turn_start",
        "assistant.turn_end",
        "tool.execution_start",
        "tool.user_requested",
        "hook.start",
        "hook.end",
        "system.message",
        "system.notification",
        "instruction.update",
        "session.compaction_start",
        "session.usage_checkpoint",
        "session.shutdown",
        "subagent.started",
        "subagent.configured",
        "subagent.completed",
        "subagent.selected",
        "subagent.failed",
        "permission.requested",
        "permission.completed",
        "skill.invoked",
        "skill.invoked_ref",
        "skill.context_delivered_ref",
        "session.info",
        "session.error",
        "session.warning",
        "session.mode_changed",
        "session.permissions_changed",
        "human_response.recorded",
        "abort",
    }
)


def normalize_model(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    model = _EFFORT_SUFFIX.sub("", raw.strip().rsplit("/", 1)[-1])
    # Copilot names its own Claude models with dots (`claude-sonnet-5.5`);
    # Anthropic ids, and the pricing table, use dashes.
    if model.startswith("claude-"):
        model = model.replace(".", "-")
    return model or None


def provider_for_model(model: str | None) -> str | None:
    if not model:
        return None
    for prefix, provider in _PROVIDER_BY_PREFIX:
        if model.startswith(prefix):
            return provider
    return "openai"


def _iter_event_logs(archive_root: Path):
    """Group `events` logs by session directory, with the gzip copy first."""
    logs: dict[tuple[str, str], list[Path]] = {}
    for host, session_dir, _, path in iter_harness_jsonl_files(
        archive_root, HARNESS, recursive=False
    ):
        if path.name not in ("events.jsonl", "events.jsonl.gz"):
            continue
        logs.setdefault((host, session_dir), []).append(path)
    for (host, session_dir), paths in logs.items():
        yield host, session_dir, sorted(paths, key=lambda path: path.suffix != ".gz")


def discover_descriptors(
    archive_root: Path,
    *,
    counters: ParseCounters | None = None,
    debug: bool = False,
) -> list[SessionDescriptor]:
    descriptors: list[SessionDescriptor] = []
    warnings: list[AdapterWarning] = []
    for host, session_dir, paths in _iter_event_logs(archive_root):
        for index, path in enumerate(paths):
            descriptor = _descriptor_from_file(
                host, session_dir, path, warnings, counters=counters
            )
            if descriptor is not None:
                alternates = tuple(paths[index:])
                if len(alternates) > 1:
                    descriptor = replace(
                        descriptor,
                        paths=alternates,
                        start_ts_authoritative=False,
                        cwd_authoritative=False,
                    )
                descriptors.append(descriptor)
                break
    emit_warnings(warnings, debug=debug)
    return sorted(descriptors, key=lambda s: (s.host, s.sid, str(s.paths[0])))


def parse_descriptor(
    descriptor: SessionDescriptor,
    *,
    counters: ParseCounters | None = None,
    debug: bool = False,
) -> NormalizedSession | None:
    if counters is not None:
        counters.sessions_parsed += 1
    warnings: list[AdapterWarning] = []
    fallback = None
    for path in descriptor.paths:
        copy_warnings: list[AdapterWarning] = []
        session = parse_session_file(
            descriptor.host,
            descriptor.cwd_slug,
            path,
            counters=counters,
            warnings=copy_warnings,
        )
        warnings.extend(copy_warnings)
        if session is None or session.sid != descriptor.sid:
            continue
        if not any(warning.code == "read_failed" for warning in copy_warnings):
            fallback = session
            break
        if fallback is None or len(session.events) > len(fallback.events):
            fallback = session
    emit_warnings(warnings, debug=debug)
    if fallback is not None:
        fallback.prefilter_safe = not any(w.code == "read_failed" for w in warnings)
    return fallback


def _start_fields(
    record: dict, session_dir: str
) -> tuple[str, str | None, datetime | None]:
    data = record.get("data") if isinstance(record.get("data"), dict) else {}
    sid = data.get("sessionId")
    if not isinstance(sid, str) or not sid.strip():
        sid = session_dir
    context = data.get("context") if isinstance(data.get("context"), dict) else {}
    cwd = context.get("cwd") if isinstance(context.get("cwd"), str) else None
    start_ts = parse_ts(data.get("startTime")) or parse_ts(record.get("timestamp"))
    return sid, cwd, start_ts


def _descriptor_from_file(
    host: str,
    session_dir: str,
    path: Path,
    warnings: list[AdapterWarning],
    *,
    counters: ParseCounters | None = None,
) -> SessionDescriptor | None:
    try:
        with open_jsonl_binary(path, counters) as fh:
            for line_no, line in enumerate(fh, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    record = json.loads(stripped.decode("utf-8"))
                except (ValueError, RecursionError):
                    warnings.append(
                        AdapterWarning(
                            path, line_no, "malformed_json", "line is not JSON"
                        )
                    )
                    continue
                if not isinstance(record, dict):
                    warnings.append(
                        AdapterWarning(
                            path, line_no, "malformed_json", "record is not an object"
                        )
                    )
                    continue
                if record.get("type") != START_TYPE:
                    warnings.append(
                        AdapterWarning(
                            path,
                            line_no,
                            "invalid_session_header",
                            "missing Copilot session.start record",
                        )
                    )
                    return None
                sid, cwd, start_ts = _start_fields(record, session_dir)
                return SessionDescriptor(
                    harness=HARNESS,
                    host=host,
                    sid=sid,
                    cwd_slug=session_dir,
                    cwd=cwd,
                    paths=(path,),
                    header_ts=start_ts,
                    start_ts=start_ts,
                    start_ts_authoritative=start_ts is not None,
                    cwd_authoritative=cwd is not None,
                )
    except (OSError, EOFError, UnicodeError, zlib.error) as exc:
        warnings.append(AdapterWarning(path, 0, "read_failed", exc.__class__.__name__))
        return None
    warnings.append(
        AdapterWarning(path, 0, "invalid_session_header", "empty Copilot event log")
    )
    return None


def parse_session_file(
    host: str,
    session_dir: str,
    path: Path,
    *,
    counters: ParseCounters | None = None,
    warnings: list[AdapterWarning] | None = None,
) -> NormalizedSession | None:
    if warnings is None:
        warnings = []
    session: NormalizedSession | None = None
    pending_usage: dict[str | None, NormalizedEvent] = {}
    # Calls to the ask tool, so its completion is known when other tools of
    # the same reply complete first.
    ask_call_ids: set[str] = set()
    models: dict[str | None, str] = {}

    for line_no, record in read_jsonl(path, warnings, counters):
        rtype = record.get("type")
        if session is None:
            if rtype != START_TYPE:
                return None
            sid, cwd, start_ts = _start_fields(record, session_dir)
            session = NormalizedSession(
                harness=HARNESS,
                host=host,
                sid=sid,
                cwd_slug=session_dir,
                cwd=cwd,
                paths=(path,),
                header_ts=start_ts,
                warnings=warnings,
            )
            # Fall through: the start record also sets the session's model.

        # An empty agentId is the main agent, as in the aiusage reader.
        agent_id = record.get("agentId")
        agent = agent_id if isinstance(agent_id, str) and agent_id else None
        if rtype == "abort" and agent is None:
            session.events.extend(pending_usage.values())
            pending_usage.clear()
        elif rtype in (
            "abort",
            "assistant.turn_start",
            "assistant.turn_end",
            "user.message",
            "session.resume",
        ):
            held = pending_usage.pop(agent, None)
            if held is not None:
                session.events.append(held)

        data = record.get("data")
        if not isinstance(data, dict):
            if rtype not in ("session.usage_record", "session.compaction_complete"):
                continue
            data = {}
        if rtype in ("session.model_change", START_TYPE, "session.resume"):
            key = "newModel" if rtype == "session.model_change" else "selectedModel"
            selected_model = normalize_model(data.get(key))
            if selected_model:
                models[agent] = selected_model
            continue
        current_model = models.get(agent) or models.get(None)
        if rtype == "session.usage_record":
            usage_event = _usage_event(
                data.get("usage"), path, line_no, current_model, warnings
            )
            if usage_event is not None:
                # A second record before any reply stays untimed.
                if agent in pending_usage:
                    session.events.append(pending_usage.pop(agent))
                pending_usage[agent] = usage_event
            continue
        if rtype == "session.compaction_complete":
            if data.get("success") is False and "compactionTokensUsed" not in data:
                continue
            usage_event = _usage_event(
                data.get("compactionTokensUsed"), path, line_no, current_model, warnings
            )
            if usage_event is not None:
                session.events.append(usage_event)
            continue
        if rtype == "user.message":
            text = data.get("content") if isinstance(data.get("content"), str) else ""
            session.events.append(
                NormalizedEvent(
                    ts=parse_ts(record.get("timestamp")),
                    source_path=path,
                    line=line_no,
                    kind="user_prompt",
                    text_surfaces=(
                        (TextSurface(text.strip(), "prompt"),) if text.strip() else ()
                    ),
                    parent_scope=agent is None,
                )
            )
            continue
        if rtype == "assistant.message":
            held = pending_usage.pop(agent, None)
            requests = data.get("toolRequests")
            for request in requests if isinstance(requests, list) else ():
                if (
                    isinstance(request, dict)
                    and request.get("name") == ASK_USER_TOOL
                    and isinstance(request.get("toolCallId"), str)
                ):
                    ask_call_ids.add(request["toolCallId"])
            session.events.append(
                _assistant_event(
                    data, parse_ts(record.get("timestamp")), path, line_no, agent, held
                )
            )
            continue
        if rtype == "tool.execution_complete":
            call_id = data.get("toolCallId")
            session.events.append(
                _tool_result_event(
                    data,
                    parse_ts(record.get("timestamp")),
                    path,
                    line_no,
                    agent,
                    answers_user_question=isinstance(call_id, str)
                    and call_id in ask_call_ids,
                )
            )
            continue
        if isinstance(rtype, str) and rtype in _IGNORED_TYPES:
            continue
        warnings.append(
            AdapterWarning(
                path,
                line_no,
                "unknown_entry",
                "unsupported Copilot event type",
            )
        )

    if session is None:
        return None
    session.events.extend(pending_usage.values())
    session.events.sort(key=lambda e: (e.ts is None, e.ts, str(e.source_path), e.line))
    return session


def _usage_event(
    usage: object,
    path: Path,
    line_no: int,
    fallback_model: str | None,
    warnings: list[AdapterWarning],
) -> NormalizedEvent | None:
    """Untimed carrier for one request's tokens; timed only once attached."""
    if not isinstance(usage, dict):
        warnings.append(
            AdapterWarning(path, line_no, "malformed_usage", "usage is not an object")
        )
        return None
    model = normalize_model(usage.get("model")) or fallback_model
    raw_input = coerce_int(usage.get("inputTokens"))
    cache_read = coerce_int(usage.get("cacheReadTokens"))
    return NormalizedEvent(
        ts=None,
        source_path=path,
        line=line_no,
        kind="metadata",
        provider=provider_for_model(model),
        model=model,
        usage=UsageBundle(
            # Copilot input includes cached input; outputTokens already
            # includes reasoning. Copilot's own `cost` is 0 for BYOK, so cost
            # is left to the shared pricing table.
            input=max(0, raw_input - cache_read),
            output=coerce_int(usage.get("outputTokens")),
            cache_creation=coerce_int(usage.get("cacheWriteTokens")),
            cache_read=cache_read,
        ),
    )


def _assistant_event(
    data: dict,
    ts,
    path: Path,
    line_no: int,
    agent: str | None,
    held: NormalizedEvent | None,
) -> NormalizedEvent:
    surfaces: list[TextSurface] = []
    content = data.get("content")
    if isinstance(content, str) and content.strip():
        surfaces.append(TextSurface(content, "assistant"))
    tool_names: list[str] = []
    tool_parts: list[str] = []
    tool_calls: list[tuple[str, str]] = []
    requests = data.get("toolRequests")
    if isinstance(requests, list):
        for req in requests:
            if not isinstance(req, dict):
                continue
            name = req.get("name")
            if isinstance(name, str) and name:
                tool_names.append(name)
                tool_parts.append(name)
                if isinstance(req.get("toolCallId"), str):
                    tool_calls.append((req["toolCallId"], _timing_tool_name([name])))
            tool_parts.extend(stringify_values(req.get("arguments")))
    if tool_parts:
        surfaces.append(TextSurface("\n".join(tool_parts), "tool_use"))
    # The usage record names the model that was billed; fall back to the reply.
    model = (held.model if held else None) or normalize_model(data.get("model"))
    return NormalizedEvent(
        ts=ts,
        source_path=path,
        line=line_no,
        kind="assistant_tool" if tool_names else "assistant_text",
        text_surfaces=tuple(surfaces),
        tool_name=_timing_tool_name(tool_names),
        provider=provider_for_model(model),
        model=model,
        usage=held.usage if held else None,
        parent_scope=agent is None,
        tool_calls=tuple(tool_calls),
    )


def _timing_tool_name(names: list[str]) -> str:
    # report.py treats a reply waiting on the user as idle only when the tool
    # is named `AskUserQuestion`; Copilot calls its ask tool `ask_user`.
    if ASK_USER_TOOL in names:
        return "AskUserQuestion"
    return names[0] if names else ""


def _tool_result_event(
    data: dict,
    ts,
    path: Path,
    line_no: int,
    agent: str | None,
    *,
    answers_user_question: bool = False,
) -> NormalizedEvent:
    surfaces: list[TextSurface] = []
    result = data.get("result")
    text = ""
    if isinstance(result, dict) and isinstance(result.get("content"), str):
        text = result["content"]
    elif isinstance(result, str):
        text = result
    if text.strip():
        surfaces.append(TextSurface(text, "tool_result"))
    call_id = data.get("toolCallId")
    return NormalizedEvent(
        ts=ts,
        source_path=path,
        line=line_no,
        kind="user_command" if data.get("isUserRequested") is True else "tool_result",
        text_surfaces=tuple(surfaces),
        # The wait before the user's answer is user think time.
        tool_name="AskUserQuestion" if answers_user_question else "",
        parent_scope=agent is None,
        tool_results=(call_id,) if isinstance(call_id, str) else (),
    )
