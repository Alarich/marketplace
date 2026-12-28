"""Claude Code archive adapter for topic-time."""

from __future__ import annotations

import math

from dataclasses import replace
import re
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple, Union

from .model import (
    ASK_USER_QUESTION,
    NormalizedEvent,
    NormalizedSession,
    ParseCounters,
    SessionDescriptor,
    SessionPart,
    USER_DECISION_TOOLS,
    TextSurface,
    UsageBundle,
    coerce_int,
    emit_warnings,
    parse_ts,
    read_jsonl,
    stringify_values,
)
from .discovery import iter_legacy_claude_jsonl_files
from session_archive_layout import is_claude_subagent_path

HARNESS = "claude-code"
# Skills and custom commands are logged with their message first.
_CMD_NAME_RE = re.compile(
    r"(?:<command-message>[^<]*</command-message>\s*)?"
    r"<command-name>(/[^<]+)</command-name>"
)
_CMD_ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)


# Each request's largest usage so far: (token total, 1-hour cache writes), index
# of the event that carries it, and its parts from `_usage_by_model`.
_Billed = Dict[
    Tuple[str, Union[str, int]],
    Tuple[Tuple[int, int], int, List[Tuple[Optional[str], UsageBundle]]],
]


def discover(archive_root: Path, *, debug: bool = False) -> list[NormalizedSession]:
    sessions = [
        parse_descriptor(desc, debug=debug)
        for desc in discover_descriptors(archive_root)
    ]
    return [session for session in sessions if session is not None]


def discover_descriptors(archive_root: Path) -> list[SessionDescriptor]:
    grouped: dict[tuple[str, str], SessionDescriptor] = {}
    for host, slug, sid, path in iter_archive_files(archive_root):
        key = (host, sid)
        existing = grouped.get(key)
        if existing is None:
            grouped[key] = SessionDescriptor(
                harness=HARNESS,
                host=host,
                sid=sid,
                cwd_slug=slug,
                paths=(path,),
                cwd_authoritative=True,
            )
        else:
            grouped[key] = SessionDescriptor(
                harness=existing.harness,
                host=existing.host,
                sid=existing.sid,
                cwd_slug=existing.cwd_slug,
                paths=(*existing.paths, path),
                cwd=existing.cwd,
                header_ts=existing.header_ts,
                start_ts=existing.start_ts,
                start_ts_authoritative=existing.start_ts_authoritative,
                cwd_authoritative=existing.cwd_authoritative,
            )
    return sorted(grouped.values(), key=lambda s: (s.host, s.sid, str(s.paths[0])))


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


def join_parts(
    descriptor: SessionDescriptor, parts: list[SessionPart]
) -> NormalizedSession:
    session = NormalizedSession(
        harness=HARNESS,
        host=descriptor.host,
        sid=descriptor.sid,
        cwd_slug=descriptor.cwd_slug,
        paths=descriptor.paths,
        cwd=descriptor.cwd,
        header_ts=descriptor.header_ts,
    )
    decision_calls: dict[str, str] = {}
    decision_results: dict[tuple[Path, int], tuple] = {}
    billed: _Billed = {}
    for path, part in zip(descriptor.paths, parts, strict=False):
        if session.cwd is None:
            session.cwd = part.cwd
        offset = len(session.events)
        session.events.extend(part.events)
        session.warnings.extend(part.warnings)
        decision_calls.update(part.decision_calls)
        for line, answers in part.decision_results.items():
            decision_results[(path, line)] = answers
        for request, (rank, index, usage) in part.billed.items():
            if request not in billed or rank > billed[request][0]:
                billed[request] = rank, offset + index, usage
    for _, index, ((_, usage), *others) in billed.values():
        event = replace(session.events[index], usage=usage)
        session.events[index] = event
        session.events.extend(
            NormalizedEvent(
                ts=None,
                source_path=event.source_path,
                line=event.line,
                kind="metadata",
                provider=event.provider,
                model=model,
                usage=tokens,
                parent_scope=event.parent_scope,
            )
            for model, tokens in others
        )
    # Untimed advisor usage goes first, so the last model stays the session's own.
    session.events.sort(
        key=lambda e: (e.ts is not None, e.ts, str(e.source_path), e.line)
    )
    for index, event in enumerate(session.events):
        answers = decision_results.get((event.source_path, event.line))
        if answers is None:
            continue
        answered = _answered_decision(answers, decision_calls)
        if answered:
            session.events[index] = replace(
                event, human_input=True, tool_name=event.tool_name or answered
            )
    return session


def logged_cwd(
    descriptor: SessionDescriptor, counters: ParseCounters | None = None
) -> str | None:
    """The cwd a full parse would find, reading only up to its first record."""
    for path in descriptor.paths:
        for _, record in read_jsonl(path, [], counters=counters):
            cwd = _cwd(record)
            if cwd:
                return cwd
    return None


def iter_archive_files(archive_root: Path) -> Iterator[tuple[str, str, str, Path]]:
    yield from iter_legacy_claude_jsonl_files(archive_root)


def is_subagent_log(path: Path) -> bool:
    # A project slug may itself be "subagents", so rule out parent logs by
    # their place in the archive.
    is_archive_parent = (
        len(path.parts) >= 5
        and path.parts[-5] == "hosts"
        and path.parts[-3] == "projects"
    )
    return is_claude_subagent_path(path) and not is_archive_parent


def _session_dir(subagent_log: Path) -> str:
    folder = subagent_log.parent
    # A session or a run can itself be named like one of these folders.
    if folder.parts[-3:-1] == ("subagents", "workflows"):
        folder = folder.parent.parent
    return folder.parent.name


def parse_part(
    descriptor: SessionDescriptor, index: int, counters: ParseCounters | None = None
) -> SessionPart:
    path = descriptor.paths[index]
    part = SessionPart()
    billed: _Billed = part.billed
    # A descriptor can also name a worker's log as a session of its own.
    parent_scope = not (is_subagent_log(path) and _session_dir(path) == descriptor.sid)
    for line_no, record in read_jsonl(path, part.warnings, counters=counters):
        if part.cwd is None:
            part.cwd = _cwd(record)
        ts = parse_ts(record.get("timestamp"))
        kind = _classify_record(record)
        if kind == "assistant_tool":
            part.decision_calls.update(
                (call, name)
                for call, name in _decision_calls(record).items()
                # The main agent, not the person, approves a subagent's plan.
                if parent_scope or name == ASK_USER_QUESTION
            )
        if kind == "tool_result":
            part.decision_results[line_no] = _decision_answers(record)
        model = _model(record)
        usage = _usage_by_model(record, model)
        if usage:
            request = _request_key(record) or (str(path), line_no)
            rank = (
                sum(
                    part.input + part.output + part.cache_creation + part.cache_read
                    for _, part in usage
                ),
                sum(part.cache_creation_1h for _, part in usage),
            )
            if request not in billed or rank > billed[request][0]:
                billed[request] = rank, len(part.events), usage
        event = NormalizedEvent(
            ts=ts,
            source_path=path,
            line=line_no,
            kind=kind,
            duration_ms=_record_self_duration(record) if parent_scope else 0,
            tool_name=_extract_tool_name(record),
            text_surfaces=tuple(
                TextSurface(text=text, where=where)
                for text, where in _searchable_texts(record)
            ),
            provider=_provider(record),
            model=model,
            git_branch=record.get("gitBranch")
            if isinstance(record.get("gitBranch"), str)
            else None,
            parent_scope=parent_scope,
            human_input=parent_scope and _human_input(record),
            tool_calls=_tool_calls(record) if kind == "assistant_tool" else (),
            tool_results=_tool_results(record) if kind == "tool_result" else (),
        )
        part.events.append(event)
    return part


_LOCAL_COMMAND_PREFIX = "<local-command-"
_CONTINUATION_PREFIX = "This session is being continued from a previous conversation"
# A `!` shell command the person ran, and the records holding its output.
_USER_COMMAND_PREFIXES = ("<bash-input", "<bash-stdout", "<bash-stderr")
# Injected user records in logs that predate the origin/promptSource fields.
_MACHINE_PROMPT_PREFIXES = (
    "<task-notification",
    "<system-reminder",
    _LOCAL_COMMAND_PREFIX,
    "<bash-stdout",
    "<bash-stderr",
    "Stop hook feedback",
    _CONTINUATION_PREFIX,
    "Another Claude session",
    "Caveat: The messages below",
)


# A person rejecting a question or plan; other error results on a decision
# call come from the harness (validation errors, hook denials, auto-deny).
_USER_REJECTION_PREFIX = "The user doesn't want to proceed"


def _tool_calls(record: dict) -> tuple[tuple[str, str], ...]:
    return tuple(
        (block["id"], block["name"])
        for block in record["message"]["content"]
        if isinstance(block, dict)
        and block.get("type") == "tool_use"
        and isinstance(block.get("name"), str)
        and isinstance(block.get("id"), str)
    )


def _tool_results(record: dict) -> tuple[str, ...]:
    return tuple(
        block["tool_use_id"]
        for block in record["message"]["content"]
        if isinstance(block, dict)
        and block.get("type") == "tool_result"
        and isinstance(block.get("tool_use_id"), str)
    )


def _decision_calls(record: dict) -> dict[str, str]:
    return {
        call_id: name
        for call_id, name in _tool_calls(record)
        if name in USER_DECISION_TOOLS
    }


def _decision_answers(record: dict) -> tuple[tuple[str, bool], ...]:
    """Each result's call id, and whether it could be a person's answer."""
    return tuple(
        (
            block["tool_use_id"],
            not block.get("is_error")
            or _content_text(block.get("content")).startswith(_USER_REJECTION_PREFIX),
        )
        for block in record["message"]["content"]
        if isinstance(block, dict)
        and block.get("type") == "tool_result"
        and isinstance(block.get("tool_use_id"), str)
    )


def _answered_decision(
    answers: tuple[tuple[str, bool], ...], decision_calls: dict[str, str]
) -> str:
    """Name the decision identified by a person's tool result."""
    answered = ""
    for call_id, by_person in answers:
        name = decision_calls.pop(call_id, "")
        if name and by_person:
            answered = name
    return answered


def _content_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
    return ""


def _human_input(record: dict) -> bool:
    """Whether a record is input the person typed, queued or interrupted with."""
    if record.get("type") != "user":
        return False
    if record.get("isMeta") or record.get("isSidechain"):
        return False
    entrypoint = record.get("entrypoint")
    if isinstance(entrypoint, str) and entrypoint.startswith("sdk"):
        return False
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        if any(
            isinstance(block, dict) and block.get("type") == "tool_result"
            for block in content
        ):
            return False
    elif not isinstance(content, str):
        return False
    origin = record.get("origin")
    if isinstance(origin, dict) and isinstance(origin.get("kind"), str):
        return origin["kind"] == "human"
    source = record.get("promptSource")
    if isinstance(source, str):
        return source in ("typed", "queued")
    text = _content_text(content)
    return not text.lstrip().startswith(_MACHINE_PROMPT_PREFIXES)


def _injected(record: dict, text: str) -> bool:
    """Whether Claude Code added this user text, so it is not topic evidence.

    Unlike `_human_input`, subagent and SDK prompts are not injected: they
    describe the work, so they stay searchable.
    """
    if record.get("isMeta"):
        return True
    origin = record.get("origin")
    if isinstance(origin, dict) and isinstance(origin.get("kind"), str):
        return origin["kind"] != "human"
    source = record.get("promptSource")
    if source in ("typed", "queued", "system"):
        return source == "system"
    return text.lstrip().startswith(_MACHINE_PROMPT_PREFIXES)


def _classify_record(rec: dict) -> str:
    etype = rec.get("type")
    msg = rec.get("message") if isinstance(rec.get("message"), dict) else None
    if etype == "user":
        if not msg:
            return "other"
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    return "tool_result"
            if _human_input(rec):
                return "user_prompt"
            return "other"
        if isinstance(content, str):
            stripped = content.lstrip()
            if stripped.startswith(_LOCAL_COMMAND_PREFIX):
                return "other"
            if stripped.startswith(_CONTINUATION_PREFIX):
                return "other"
            if stripped.startswith(_USER_COMMAND_PREFIXES):
                return "user_command"
            return "user_prompt"
        return "other"
    if etype == "assistant":
        if not msg:
            return "other"
        content = msg.get("content")
        if isinstance(content, list):
            has_tool_use = any(
                isinstance(block, dict) and block.get("type") == "tool_use"
                for block in content
            )
            return "assistant_tool" if has_tool_use else "assistant_text"
        if isinstance(content, str):
            return "assistant_text"
    return "other"


def _extract_tool_name(rec: dict) -> str:
    if rec.get("type") != "assistant":
        return ""
    msg = rec.get("message")
    if not isinstance(msg, dict):
        return ""
    content = msg.get("content")
    if not isinstance(content, list):
        return ""
    first_name = ""
    for block in content:
        if not (isinstance(block, dict) and block.get("type") == "tool_use"):
            continue
        name = block.get("name")
        if not isinstance(name, str):
            continue
        if name in USER_DECISION_TOOLS:
            return name
        if not first_name:
            first_name = name
    return first_name


def _duration(value: object) -> float | None:
    """The value if it is a usable duration, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value if value >= 0 else None


def _record_self_duration(rec: dict) -> int:
    etype = rec.get("type")
    if etype == "user":
        tur = rec.get("toolUseResult")
        if isinstance(tur, dict):
            for key in ("totalDurationMs", "durationMs"):
                value = _duration(tur.get(key))
                if value is not None:
                    return int(value)
            secs = _duration(tur.get("durationSeconds"))
            value = None if secs is None else _duration(secs * 1000)
            if value is not None:
                return int(value)
    if etype == "system":
        value = _duration(rec.get("durationMs"))
        if value is not None:
            return int(value)
    compact = rec.get("compactMetadata")
    if isinstance(compact, dict):
        value = _duration(compact.get("durationMs"))
        if value is not None:
            return int(value)
    return 0


def _event_self_duration(rec: dict, path: Path) -> int:
    if is_subagent_log(path):
        return 0
    return _record_self_duration(rec)


def _extract_text(record: dict) -> tuple[str, str | None]:
    etype = record.get("type")
    if etype not in ("user", "assistant"):
        return "", None
    message = record.get("message")
    if not isinstance(message, dict):
        return "", None
    content = message.get("content")
    if etype == "user":
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text")
                    if isinstance(text, str):
                        parts.append(text)
            text = "\n".join(parts).strip()
        else:
            return "", None
        stripped = text.lstrip()
        if stripped.startswith(_LOCAL_COMMAND_PREFIX):
            return "", None
        if stripped.startswith(_CONTINUATION_PREFIX):
            return "", None
        match = _CMD_NAME_RE.match(text)
        if match:
            text = match.group(1).strip()
        return text, "prompt"
    if isinstance(content, str):
        return content, "assistant"
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts), "assistant"
    return "", None


def _command_text(text: str) -> str:
    name = _CMD_NAME_RE.match(text)
    if name is None:
        return text
    args = _CMD_ARGS_RE.search(text, name.end())
    return f"{name.group(1)} {args.group(1) if args else ''}".strip()


def _searchable_texts(record: dict) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    etype = record.get("type")
    if etype not in ("user", "assistant"):
        return out
    message = record.get("message")
    if not isinstance(message, dict):
        return out
    content = message.get("content")

    if etype == "user":
        if isinstance(content, str):
            text = content.strip()
            stripped = text.lstrip()
            if stripped.startswith(_LOCAL_COMMAND_PREFIX):
                return out
            if stripped.startswith(_CONTINUATION_PREFIX):
                return out
            if _injected(record, text):
                return out
            text = _command_text(text)
            if text:
                out.append((text, "prompt"))
        elif isinstance(content, list):
            prompt_parts: list[str] = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    text = block.get("text")
                    if isinstance(text, str) and not _injected(record, text):
                        prompt_parts.append(text)
                    continue
                if block.get("type") != "tool_result":
                    continue
                block_content = block.get("content")
                if isinstance(block_content, str) and block_content:
                    out.append((block_content, "tool_result"))
                elif isinstance(block_content, list):
                    parts: list[str] = []
                    for sub in block_content:
                        if isinstance(sub, dict) and sub.get("type") == "text":
                            text = sub.get("text")
                            if isinstance(text, str):
                                parts.append(text)
                    joined = "\n".join(parts)
                    if joined:
                        out.append((joined, "tool_result"))
            prompt = "\n".join(prompt_parts).strip()
            if prompt:
                stripped = prompt.lstrip()
                if not stripped.startswith(
                    _LOCAL_COMMAND_PREFIX
                ) and not stripped.startswith(_CONTINUATION_PREFIX):
                    out.append((_command_text(prompt), "prompt"))
        return out

    if isinstance(content, str):
        if content:
            out.append((content, "assistant"))
        return out
    if isinstance(content, list):
        text_parts: list[str] = []
        tool_use_parts: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text = block.get("text")
                if isinstance(text, str) and text:
                    text_parts.append(text)
            elif btype == "tool_use":
                inp = block.get("input")
                name = block.get("name")
                if isinstance(name, str) and name:
                    tool_use_parts.append(name)
                if isinstance(inp, dict):
                    tool_use_parts.extend(stringify_values(inp))
        if text_parts:
            out.append(("\n".join(text_parts), "assistant"))
        if tool_use_parts:
            out.append(("\n".join(tool_use_parts), "tool_use"))
    return out


def _provider(record: dict) -> str | None:
    message = record.get("message")
    if isinstance(message, dict) and isinstance(message.get("provider"), str):
        return message["provider"]
    return None


def _model(record: dict) -> str | None:
    message = record.get("message")
    if isinstance(message, dict) and isinstance(message.get("model"), str):
        model = message["model"]
        if not model or model == "<synthetic>":
            return None
        usage = message.get("usage")
        # aiusage's label for fast mode, which bills at its own rate.
        fast = isinstance(usage, dict) and usage.get("speed") == "fast"
        return f"{model}-fast" if fast else model
    return None


def _cwd(record: dict) -> str | None:
    cwd = record.get("cwd")
    return cwd if isinstance(cwd, str) and cwd else None


def _request_key(record: dict) -> tuple[str, str] | None:
    """Identify one API request, as aiusage does.

    Claude Code writes a record per content block and repeats the request's
    usage on each. Older logs can start with a partial count, so the largest
    one is billed.
    """
    message = record.get("message")
    request_id = record.get("requestId")
    message_id = message.get("id") if isinstance(message, dict) else None
    if isinstance(message_id, str) and message_id:
        # Some gateways and cloud providers return no request id.
        return request_id if isinstance(request_id, str) else "", message_id
    return None


def _one_hour_writes(part: dict) -> int:
    cache_creation = part.get("cache_creation")
    if not isinstance(cache_creation, dict):
        return 0
    return coerce_int(cache_creation.get("ephemeral_1h_input_tokens"))


def _usage_bundle(part: dict, one_hour: int) -> UsageBundle:
    cache_creation = coerce_int(part.get("cache_creation_input_tokens"))
    return UsageBundle(
        input=coerce_int(part.get("input_tokens")),
        output=coerce_int(part.get("output_tokens")),
        cache_creation=cache_creation,
        cache_read=coerce_int(part.get("cache_read_input_tokens")),
        cache_creation_1h=min(one_hour, cache_creation),
    )


def _usage_by_model(
    record: dict, model: str | None
) -> list[tuple[str | None, UsageBundle]]:
    """Split a request's usage by billed model, as aiusage does.

    The top-level counts cover only the `message` iterations, or repeat the
    `fallback_message` one when another model took over the request. Every other
    iteration (an advisor call) is billed under its own model.
    """
    message = record.get("message")
    usage = message.get("usage") if isinstance(message, dict) else None
    if not isinstance(usage, dict):
        return []
    raw = usage.get("iterations")
    iterations = (
        [item for item in raw if isinstance(item, dict)]
        if isinstance(raw, list)
        else []
    )
    counted = [it for it in iterations if it.get("type") == "fallback_message"]
    if not counted:
        counted = [it for it in iterations if it.get("type") == "message"]
    # The top-level 1-hour share can describe only the first iteration.
    one_hour = max(_one_hour_writes(usage), sum(_one_hour_writes(it) for it in counted))
    parts = [(model, _usage_bundle(usage, one_hour))]
    for item in iterations:
        if item.get("type") in ("message", "fallback_message"):
            continue
        item_model = item.get("model")
        if not isinstance(item_model, str) or not item_model:
            item_model = f"{model}-{item.get('type') or 'iteration'}"
        parts.append((item_model, _usage_bundle(item, _one_hour_writes(item))))
    return parts
