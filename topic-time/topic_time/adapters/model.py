"""Normalized topic-time adapter data structures."""

from __future__ import annotations

import json
import math
import sys
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

TOOL_ROOT = Path(__file__).resolve().parents[2]
LIB_ROOT = TOOL_ROOT / "lib"
if str(LIB_ROOT) not in sys.path:
    sys.path.insert(0, str(LIB_ROOT))

from session_archive_layout import (  # noqa: E402
    ArchiveSafetyError,
    open_jsonl_binary as _shared_open_jsonl_binary,
)

__all__ = [
    "ASK_USER_QUESTION",
    "AdapterWarning",
    "ArchiveSafetyError",
    "MAX_COUNT",
    "NormalizedEvent",
    "NormalizedSession",
    "ParseCounters",
    "SearchedText",
    "SessionDescriptor",
    "SessionPart",
    "TextSurface",
    "USER_DECISION_TOOLS",
    "UsageBundle",
    "as_dict",
    "as_text",
    "coerce_float",
    "coerce_int",
    "emit_warnings",
    "fmt_iso",
    "open_jsonl_binary",
    "parse_ts",
    "read_jsonl",
    "stringify_values",
    "surfaces",
]

# Tool name report.py treats as a wait on the user, not tool work.
ASK_USER_QUESTION = "AskUserQuestion"
# Tools whose result is the person's answer: a question or a plan approval.
USER_DECISION_TOOLS = frozenset({ASK_USER_QUESTION, "ExitPlanMode"})

# Larger counts are damaged data and would overflow the cost arithmetic. Same
# limit as aiusage's readers.
MAX_COUNT = (1 << 63) - 1

_OFFSET_NO_COLON = __import__("re").compile(r"([+-]\d{2})(\d{2})$")


@dataclass(frozen=True)
class TextSurface:
    text: str
    where: str

    @property
    def words(self) -> int:
        return len(self.text.split())


@dataclass(frozen=True)
class SearchedText:
    """What a search keeps of a text surface, so the text can be dropped."""

    where: str
    words: int
    keywords: tuple[str, ...] = ()
    snippet: str = ""
    start: str = ""


@dataclass(frozen=True)
class UsageBundle:
    input: int = 0
    output: int = 0
    cache_creation: int = 0
    cache_read: int = 0
    cost_usd: float | None = None
    # The 1-hour share of cache_creation, billed at a higher rate.
    cache_creation_1h: int = 0


@dataclass(frozen=True)
class NormalizedEvent:
    ts: datetime | None
    source_path: Path
    line: int
    # user_command is a shell command the person ran; its log entry is written
    # when the command ends, so the gap before it is never tool work.
    kind: str
    text_surfaces: tuple[TextSurface | SearchedText, ...] = ()
    duration_ms: int = 0
    tool_name: str = ""
    provider: str | None = None
    model: str | None = None
    usage: UsageBundle | None = None
    git_branch: str | None = None
    parent_scope: bool = True
    # Input a person typed, queued or answered. None: infer from the event
    # (a parent-scope user_prompt, or a tool_result tagged as answering a
    # decision tool or, from a subagent, a question). Adapters that can tell injected or machine-driven
    # input apart set it explicitly.
    human_input: bool | None = None
    # (call id, tool name) of each tool dispatched here, and the call ids
    # answered here; a question tool is named AskUserQuestion.
    tool_calls: tuple[tuple[str, str], ...] = ()
    tool_results: tuple[str, ...] = ()
    # Words in text_surfaces that are model thinking, not part of the reply.
    thinking_words: int = 0


@dataclass
class AdapterWarning:
    path: Path
    line: int
    code: str
    message: str

    def render(self) -> str:
        loc = "<archive-entry>" if self.line == 0 else f"<archive-entry>:{self.line}"
        return f"{loc}: {self.code}: {self.message}"


@dataclass
class NormalizedSession:
    harness: str
    host: str
    sid: str
    cwd_slug: str
    paths: tuple[Path, ...]
    cwd: str | None = None
    name: str | None = None
    parent_session: str | None = None
    header_ts: datetime | None = None
    events: list[NormalizedEvent] = field(default_factory=list)
    warnings: list[AdapterWarning] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.host, self.harness, self.sid)


@dataclass
class SessionPart:
    """One log file of a session, parsed on its own."""

    events: list[NormalizedEvent] = field(default_factory=list)
    warnings: list[AdapterWarning] = field(default_factory=list)
    cwd: str | None = None
    # Claude Code only: what `claude.join_parts` settles across files.
    decision_calls: dict[str, str] = field(default_factory=dict)
    decision_results: dict[int, tuple] = field(default_factory=dict)
    billed: dict = field(default_factory=dict)


@dataclass(frozen=True)
class SessionDescriptor:
    harness: str
    host: str
    sid: str
    cwd_slug: str
    paths: tuple[Path, ...]
    cwd: str | None = None
    header_ts: datetime | None = None
    start_ts: datetime | None = None
    start_ts_authoritative: bool = False
    cwd_authoritative: bool = False

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.host, self.harness, self.sid)


@dataclass
class ParseCounters:
    descriptors_discovered: int = 0
    sessions_parsed: int = 0
    sessions_skipped_descriptor: int = 0
    sessions_skipped_search: int = 0
    files_opened: int = 0

    def reset(self) -> None:
        self.descriptors_discovered = 0
        self.sessions_parsed = 0
        self.sessions_skipped_descriptor = 0
        self.sessions_skipped_search = 0
        self.files_opened = 0

    def lines(self) -> list[str]:
        return [
            f"descriptors_discovered={self.descriptors_discovered}",
            f"sessions_parsed={self.sessions_parsed}",
            f"sessions_skipped_descriptor={self.sessions_skipped_descriptor}",
            f"sessions_skipped_search={self.sessions_skipped_search}",
            f"files_opened={self.files_opened}",
        ]


def parse_ts(ts_raw: object) -> datetime | None:
    if not isinstance(ts_raw, str) or not ts_raw:
        return None
    if ts_raw.endswith("Z"):
        ts_raw = ts_raw[:-1] + "+00:00"
    else:
        ts_raw = _OFFSET_NO_COLON.sub(r"\1:\2", ts_raw)
    try:
        ts = datetime.fromisoformat(ts_raw)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def fmt_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (
        dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )


def as_dict(value: object) -> dict:
    """The value if it is an object, else an empty one."""
    return value if isinstance(value, dict) else {}


def as_text(value: object) -> str:
    """The value if it is a string, else an empty one."""
    return value if isinstance(value, str) else ""


def coerce_int(value: object) -> int:
    """A count, or 0 for anything that is not a plausible one."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0
    try:
        # json accepts NaN and Infinity; neither is a count.
        count = int(value)
    except (OverflowError, ValueError):
        return 0
    return count if 0 <= count <= MAX_COUNT else 0


def coerce_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def open_jsonl_binary(path: Path, counters: ParseCounters | None = None):
    if counters is not None:
        counters.files_opened += 1
    return _shared_open_jsonl_binary(path)


def read_jsonl(
    path: Path,
    warnings: list[AdapterWarning],
    counters: ParseCounters | None = None,
) -> Iterator[tuple[int, dict]]:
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
                            path,
                            line_no,
                            "malformed_json",
                            "line is not valid UTF-8 JSON",
                        )
                    )
                    continue
                if isinstance(record, dict):
                    yield line_no, record
                else:
                    warnings.append(
                        AdapterWarning(
                            path, line_no, "malformed_json", "record is not an object"
                        )
                    )
    except (OSError, EOFError, UnicodeError, zlib.error) as exc:
        warnings.append(AdapterWarning(path, 0, "read_failed", exc.__class__.__name__))


def emit_warnings(warnings: list[AdapterWarning], *, debug: bool) -> None:
    for warning in warnings:
        if debug or warning.code in {
            "ambiguous_fork_entry",
            "read_failed",
            "skipped_fork_unknown_boundary",
            "skipped_fork_entry_unknown_boundary",
        }:
            print(f"topic-time: {warning.render()}", file=sys.stderr)


def stringify_values(value: object) -> list[str]:
    """Flatten tool-call arguments into searchable strings."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (int, float, bool)):
        return [str(value)]
    if isinstance(value, dict):
        out: list[str] = []
        for item in value.values():
            out.extend(stringify_values(item))
        if not out:
            try:
                return [json.dumps(value, sort_keys=True)]
            except TypeError:
                return []
        return out
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            out.extend(stringify_values(item))
        return out
    return []


def surfaces(text: str, where: str) -> tuple[TextSurface, ...]:
    """One stripped text surface, or none for blank text."""
    text = text.strip() if text else ""
    return (TextSurface(text, where),) if text else ()
