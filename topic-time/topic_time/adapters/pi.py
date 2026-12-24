"""Pi session archive adapter for topic-time."""

from __future__ import annotations

import json
import zlib
from datetime import datetime, timezone
from pathlib import Path
from .model import (
    MAX_COUNT,
    AdapterWarning,
    NormalizedEvent,
    NormalizedSession,
    ParseCounters,
    SessionDescriptor,
    TextSurface,
    UsageBundle,
    coerce_float,
    emit_warnings,
    open_jsonl_binary,
    parse_ts,
    read_jsonl,
    stringify_values,
)
from .discovery import iter_harness_jsonl_files
from session_archive_layout import pi_parent_path  # noqa: E402

HARNESS = "pi"


def discover(archive_root: Path, *, debug: bool = False) -> list[NormalizedSession]:
    sessions = [
        parse_descriptor(desc, debug=debug)
        for desc in discover_descriptors(archive_root, debug=debug)
    ]
    return [session for session in sessions if session is not None]


def discover_descriptors(
    archive_root: Path,
    *,
    counters: ParseCounters | None = None,
    debug: bool = False,
) -> list[SessionDescriptor]:
    descriptors: list[SessionDescriptor] = []
    warnings: list[AdapterWarning] = []
    for host, session_dir, _sid_from_path, path in iter_harness_jsonl_files(
        archive_root, HARNESS, recursive=True
    ):
        descriptor = descriptor_from_session_file(
            host, session_dir, path, warnings, counters=counters
        )
        if descriptor is not None:
            descriptors.append(descriptor)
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
    session = parse_session_file(
        descriptor.host,
        descriptor.cwd_slug,
        descriptor.paths[0],
        counters=counters,
        warnings=warnings,
    )
    emit_warnings(warnings, debug=debug)
    return session


def descriptor_from_session_file(
    host: str,
    pi_session_dir: str,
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
                if record.get("type") != "session":
                    warnings.append(
                        AdapterWarning(
                            path,
                            line_no,
                            "invalid_session_header",
                            "missing or invalid Pi session header",
                        )
                    )
                    return None
                sid = record.get("id")
                if not isinstance(sid, str) or not sid.strip():
                    warnings.append(
                        AdapterWarning(
                            path,
                            line_no,
                            "invalid_session_header",
                            "session id missing",
                        )
                    )
                    return None
                cwd = record.get("cwd") if isinstance(record.get("cwd"), str) else None
                header_ts = parse_ts(record.get("timestamp"))
                if record.get("timestamp") is not None and header_ts is None:
                    warnings.append(
                        AdapterWarning(
                            path,
                            line_no,
                            "invalid_session_header",
                            "session timestamp invalid",
                        )
                    )
                return SessionDescriptor(
                    harness=HARNESS,
                    host=host,
                    sid=sid,
                    cwd_slug=pi_session_dir,
                    cwd=cwd,
                    paths=(path,),
                    header_ts=header_ts,
                    start_ts=header_ts,
                    start_ts_authoritative=header_ts is not None,
                    cwd_authoritative=cwd is not None,
                )
    except (OSError, EOFError, UnicodeError, zlib.error) as exc:
        warnings.append(AdapterWarning(path, 0, "read_failed", exc.__class__.__name__))
        return None
    warnings.append(
        AdapterWarning(path, 0, "invalid_session_header", "missing Pi session header")
    )
    return None


def parse_session_file(
    host: str,
    pi_session_dir: str,
    path: Path,
    *,
    counters: ParseCounters | None = None,
    warnings: list[AdapterWarning] | None = None,
) -> NormalizedSession | None:
    if warnings is None:
        warnings = []
    session: NormalizedSession | None = None
    header_ts: datetime | None = None
    parent_session: str | None = None
    parent_ids: set[str] | None = None
    warned_ambiguous_fork = False
    for line_no, record in read_jsonl(path, warnings, counters):
        if session is None:
            if record.get("type") != "session":
                return None
            session = _session_from_header(
                host, pi_session_dir, path, line_no, record, warnings
            )
            if session is None:
                return None
            header_ts = session.header_ts
            parent_session = session.parent_session
            if parent_session:
                parent_ids = _parent_entry_ids(
                    path, record.get("parentSession"), warnings, counters
                )
                if parent_ids is None and header_ts is None:
                    warnings.append(
                        AdapterWarning(
                            path,
                            line_no,
                            "skipped_fork_entry_unknown_boundary",
                            "fork entries without a usable parent or header timestamp are skipped",
                        )
                    )
            continue

        if parent_session:
            entry_id = record.get("id")
            if parent_ids is not None and isinstance(entry_id, str) and entry_id:
                if entry_id in parent_ids:
                    continue
                event_ts = _entry_ts(record)
                if (
                    not warned_ambiguous_fork
                    and header_ts
                    and event_ts
                    and event_ts <= header_ts
                ):
                    warned_ambiguous_fork = True
                    warnings.append(
                        AdapterWarning(
                            path,
                            line_no,
                            "ambiguous_fork_entry",
                            "unmatched fork entry may be copied history or clock skew",
                        )
                    )
            else:
                if header_ts is None:
                    continue
                event_ts = _entry_ts(record)
                if event_ts is None:
                    warnings.append(
                        AdapterWarning(
                            path,
                            line_no,
                            "skipped_undated_fork_entry",
                            "forked Pi entry has no parseable timestamp",
                        )
                    )
                    continue
                if event_ts <= header_ts:
                    continue
        event = _record_to_event(record, path, line_no, session)
        if event is not None:
            session.events.append(event)

    if session is None:
        return None
    session.events.sort(key=lambda e: (e.ts is None, e.ts, str(e.source_path), e.line))
    return session


def _parent_entry_ids(
    child: Path,
    parent: object,
    warnings: list[AdapterWarning],
    counters: ParseCounters | None,
) -> set[str] | None:
    parent_path = pi_parent_path(child, parent)
    if parent_path is None:
        return None
    read_warnings: list[AdapterWarning] = []
    entries = read_jsonl(parent_path, read_warnings, counters)
    header = next(entries, (0, {}))[1]
    ids = set()
    missing_id = False
    for _, entry in entries:
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not entry_id:
            missing_id = True
        else:
            ids.add(entry_id)
    warnings.extend(read_warnings)
    if missing_id or read_warnings or header.get("type") != "session":
        return None
    return ids


def _session_from_header(
    host: str,
    pi_session_dir: str,
    path: Path,
    header_line: int,
    header: dict,
    warnings: list[AdapterWarning],
) -> NormalizedSession | None:
    sid = header.get("id")
    if not isinstance(sid, str) or not sid.strip():
        warnings.append(
            AdapterWarning(
                path, header_line, "invalid_session_header", "session id missing"
            )
        )
        return None
    cwd = header.get("cwd") if isinstance(header.get("cwd"), str) else None
    header_ts = parse_ts(header.get("timestamp"))
    if header_ts is None:
        warnings.append(
            AdapterWarning(
                path, header_line, "invalid_session_header", "session timestamp invalid"
            )
        )
    parent_raw = header.get("parentSession")
    if isinstance(parent_raw, str):
        parent_session = parent_raw
    elif parent_raw is not None:
        try:
            parent_session = json.dumps(parent_raw, sort_keys=True)
        except TypeError:
            parent_session = "<parentSession>"
    else:
        parent_session = None
    return NormalizedSession(
        harness=HARNESS,
        host=host,
        sid=sid,
        cwd_slug=pi_session_dir,
        cwd=cwd,
        paths=(path,),
        parent_session=parent_session,
        header_ts=header_ts,
        warnings=warnings,
    )


def _entry_ts(record: dict) -> datetime | None:
    ts = parse_ts(record.get("timestamp"))
    if ts is not None:
        return ts
    message = record.get("message")
    if isinstance(message, dict):
        raw = message.get("timestamp")
        if not isinstance(raw, bool) and isinstance(raw, (int, float)) and raw > 0:
            try:
                return datetime.fromtimestamp(raw / 1000.0, tz=timezone.utc)
            except (OSError, OverflowError, ValueError):
                return None
    return None


def _record_to_event(
    record: dict, path: Path, line_no: int, session: NormalizedSession
) -> NormalizedEvent | None:
    ts = _entry_ts(record)
    rtype = record.get("type")
    if rtype == "session_info":
        name = record.get("name") if isinstance(record.get("name"), str) else ""
        name = name.strip()
        if name:
            session.name = name
            return NormalizedEvent(
                ts=ts,
                source_path=path,
                line=line_no,
                kind="metadata",
                text_surfaces=(TextSurface(name, "session_name"),),
            )
        return None
    if rtype != "message":
        return _non_message_event(record, path, line_no, session)
    message = record.get("message")
    if not isinstance(message, dict):
        session.warnings.append(
            AdapterWarning(
                path, line_no, "malformed_message", "message is not an object"
            )
        )
        return None
    role = message.get("role")
    if role == "user":
        text = _content_text(message.get("content"))
        return NormalizedEvent(
            ts=ts,
            source_path=path,
            line=line_no,
            kind="user_prompt",
            text_surfaces=(TextSurface(text, "prompt"),) if text else (),
        )
    if role == "assistant":
        return _assistant_event(record, path, line_no, session)
    if role == "toolResult":
        text = _content_text(message.get("content"))
        tool_name = (
            message.get("toolName") if isinstance(message.get("toolName"), str) else ""
        )
        surfaces = []
        if tool_name:
            surfaces.append(TextSurface(tool_name, "tool_result"))
        if text:
            surfaces.append(TextSurface(text, "tool_result"))
        return NormalizedEvent(
            ts=ts,
            source_path=path,
            line=line_no,
            kind="tool_result",
            text_surfaces=tuple(surfaces),
            tool_name=tool_name,
            tool_results=(message["toolCallId"],)
            if isinstance(message.get("toolCallId"), str)
            else (),
        )
    if role == "bashExecution":
        return _bash_execution_event(message, path, line_no, ts)
    session.warnings.append(
        AdapterWarning(path, line_no, "unknown_role", "unsupported Pi role")
    )
    return None


def _non_message_event(
    record: dict, path: Path, line_no: int, session: NormalizedSession
) -> NormalizedEvent | None:
    ts = _entry_ts(record)
    rtype = record.get("type")
    if rtype in ("branch_summary", "compaction"):
        text = record.get("summary") if isinstance(record.get("summary"), str) else ""
        if text:
            return NormalizedEvent(
                ts=ts,
                source_path=path,
                line=line_no,
                kind="metadata",
                text_surfaces=(TextSurface(text, "assistant"),),
            )
    if rtype in ("model_change", "thinking_level_change", "custom"):
        return None
    session.warnings.append(
        AdapterWarning(path, line_no, "unknown_entry", "unsupported Pi entry type")
    )
    return None


def _assistant_tool_name(names: list[str]) -> str:
    if "AskUserQuestion" in names:
        return "AskUserQuestion"
    return names[0] if names else ""


def _assistant_event(
    record: dict, path: Path, line_no: int, session: NormalizedSession
) -> NormalizedEvent:
    message = record.get("message") if isinstance(record.get("message"), dict) else {}
    surfaces: list[TextSurface] = []
    tool_names: list[str] = []
    tool_calls: list[tuple[str, str]] = []
    has_tool = False
    thinking_words = 0
    content = message.get("content")
    if isinstance(content, str) and content:
        surfaces.append(TextSurface(content, "assistant"))
    elif isinstance(content, list):
        text_parts: list[str] = []
        tool_parts: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype in ("text", "thinking"):
                key = "text" if btype == "text" else "thinking"
                text = block.get(key)
                if isinstance(text, str) and text:
                    text_parts.append(text)
                    if btype == "thinking":
                        thinking_words += len(text.split())
            elif btype in ("toolCall", "tool_use"):
                has_tool = True
                name = block.get("name")
                if isinstance(name, str) and name:
                    tool_names.append(name)
                    tool_parts.append(name)
                    if isinstance(block.get("id"), str):
                        tool_calls.append((block["id"], name))
                args = block.get("arguments", block.get("input"))
                tool_parts.extend(stringify_values(args))
        if text_parts:
            surfaces.append(TextSurface("\n".join(text_parts), "assistant"))
        if tool_parts:
            surfaces.append(TextSurface("\n".join(tool_parts), "tool_use"))
    usage = _usage(message, path, line_no, session)
    provider = (
        message.get("provider") if isinstance(message.get("provider"), str) else None
    )
    model = message.get("model") if isinstance(message.get("model"), str) else None
    return NormalizedEvent(
        ts=_entry_ts(record),
        source_path=path,
        line=line_no,
        kind="assistant_tool" if has_tool else "assistant_text",
        text_surfaces=tuple(surfaces),
        tool_name=_assistant_tool_name(tool_names),
        provider=provider,
        model=model,
        usage=usage,
        tool_calls=tuple(tool_calls),
        thinking_words=thinking_words,
    )


def _bash_execution_event(
    message: dict, path: Path, line_no: int, ts: datetime | None
) -> NormalizedEvent:
    parts: list[str] = []
    command = message.get("command")
    output = message.get("output")
    if isinstance(command, str) and command:
        parts.append(command)
    if isinstance(output, str) and output:
        parts.append(output)
    return NormalizedEvent(
        ts=ts,
        source_path=path,
        line=line_no,
        kind="user_command",
        text_surfaces=(TextSurface("\n".join(parts), "tool_result"),) if parts else (),
        tool_name="bash",
    )


def _content_text(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(parts).strip()


def _usage_int(
    usage: dict, key: str, path: Path, line_no: int, session: NormalizedSession
) -> int:
    value = usage.get(key)
    if value is None:
        return 0
    if not isinstance(value, bool):
        if isinstance(value, int) and 0 <= value <= MAX_COUNT:
            return value
        if isinstance(value, float) and 0 <= value <= MAX_COUNT:
            return int(value)
        if isinstance(value, str):
            try:
                parsed = int(value)
            except ValueError:
                pass
            else:
                if 0 <= parsed <= MAX_COUNT:
                    return parsed
    session.warnings.append(
        AdapterWarning(path, line_no, "malformed_usage", f"usage.{key} is invalid")
    )
    return 0


def _usage(
    message: dict, path: Path, line_no: int, session: NormalizedSession
) -> UsageBundle | None:
    usage = message.get("usage")
    if usage is None:
        return None
    if not isinstance(usage, dict):
        session.warnings.append(
            AdapterWarning(path, line_no, "malformed_usage", "usage is not an object")
        )
        return None
    cost = usage.get("cost")
    cost_total = None
    if isinstance(cost, dict):
        cost_total = coerce_float(cost.get("total"))
        if cost.get("total") is not None and cost_total is None:
            session.warnings.append(
                AdapterWarning(
                    path, line_no, "malformed_usage", "usage.cost.total is invalid"
                )
            )
    elif cost is not None:
        session.warnings.append(
            AdapterWarning(
                path, line_no, "malformed_usage", "usage.cost is not an object"
            )
        )
    return UsageBundle(
        input=_usage_int(usage, "input", path, line_no, session),
        output=_usage_int(usage, "output", path, line_no, session),
        cache_creation=_usage_int(usage, "cacheWrite", path, line_no, session),
        cache_read=_usage_int(usage, "cacheRead", path, line_no, session),
        # Pi writes 0 for a model it has no price for.
        cost_usd=cost_total or None,
    )
