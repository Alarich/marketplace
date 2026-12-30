"""topic-time worker — archive walk, keyword search, active-time math.

Read-only against the public AI session archive mirror.
Python stdlib only.
"""

from __future__ import annotations

import fnmatch
import io
import json
import math
import re
import sqlite3
import sys
import urllib.error
from contextlib import redirect_stderr
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from typing import Any, Iterable, Iterator, Tuple

from topic_time import human
from topic_time.parallel import Workers
from topic_time.raw_search import MAX_MISSES, RawSearch, save_misses
from topic_time.adapters import (
    SUPPORTED_HARNESSES,
    discover_session_descriptors,
    opencode,
    parse_session_descriptor,
    split_adapter,
)
from topic_time.adapters.claude import (
    _classify_record,
    _event_self_duration,
    is_subagent_log,
    logged_cwd,
)
from topic_time.adapters.model import (
    ArchiveSafetyError,
    NormalizedEvent,
    NormalizedSession,
    ParseCounters,
    ASK_USER_QUESTION,
    USER_DECISION_TOOLS,
    SearchedText,
    SessionDescriptor,
    TextSurface,
    emit_warnings,
    fmt_iso,
    parse_ts as _parse_ts,
    read_jsonl,
)
import aidt_paths
from session_archive_layout import (
    host_syncs,
    iter_host_dirs,
    iter_legacy_claude_jsonl_files,
    open_jsonl_binary,
    require_safe_file,
    slug_to_cwd,
)

# Skills and custom commands are logged with their message first.
_CMD_NAME_RE = re.compile(
    r"(?:<command-message>[^<]*</command-message>\s*)?"
    r"<command-name>(/[^<]+)</command-name>"
)
# A ticket-shaped key. Branch attribution only
# trusts keywords matching this shape — common short keywords like "main",
# "app", "web", "test", "report" would otherwise substring-match everyday
# branches (`main`, `feat/reports-v2`, `chore/api-cleanup`) and force-credit
# unrelated sessions at full active time. Case-insensitive to match lowercased
# branch names.
_TICKET_KEY_RE = re.compile(r"^[a-z][a-z0-9_]+-\d+$")
INFLATED_WALL_MIN = 2880
INFLATED_ACTIVE_MIN = 360
__all__ = ["ArchiveSafetyError"]

from topic_time.jira import (  # noqa: E402
    JiraConfigError,
    _is_ticket_shaped,
    _jira_basic_auth_header,
    _read_jira_config,
    _read_jira_token,
    expand_jira_parents,
    fetch_full_worklogs,
    fetch_jira_metadata,
)


def compute_inflated_sessions(per_session: list[dict]) -> list[dict]:
    """Flag kept sessions that span ≥2 days AND have >6h active time.

    Returns the surfaced subset for the renderer's ⚠ block. Does not
    alter the time totals or per-keyword splits.
    """
    out: list[dict] = []
    for s in per_session:
        if s.get("confidence") == "incidental":
            continue
        active = s.get("active_min", 0) or 0
        wall = s.get("wall_min", 0) or 0
        if wall < INFLATED_WALL_MIN or active <= INFLATED_ACTIVE_MIN:
            continue
        out.append(
            {
                "session_id": s.get("session_id") or s.get("sid"),
                "host": s.get("host"),
                "active_min": active,
                "wall_min": wall,
                "git_branches": s.get("git_branches") or [],
                "dominant": s.get("confidence") == "dominant",
            }
        )
    return out


# Sibling plugins: session-archive owns the mirror, session-analyzer the index,
# aiusage the pricing cache.
ARCHIVE_ROOT = aidt_paths.data_dir("session-archive")
DATA_DIR = aidt_paths.data_dir("session-analyzer")
PRICING_PATH = aidt_paths.data_dir("aiusage") / "cache" / "litellm_pricing.json"
DEBUG = False
ENABLED_HARNESSES: set[str] | None = None
_PARSE_COUNTERS = ParseCounters()
# mission-keeper, a removed plugin, ran its checker sessions inside its data
# folder. Archives still hold them, and they quote the watched session, so a keyword search would count that work twice.
# The local data folder is matched exactly; the markers catch the default
# layout, and the older `mission-keeper/data/` one, in archives from other
# hosts and users.
MISSION_KEEPER_DATA = str(aidt_paths.data_dir("mission-keeper")).rstrip("/") + "/"
AUTOMATION_CWD_MARKERS = (
    "/.local/share/ai-dev-tools/mission-keeper/",
    "/mission-keeper/data/",
)


def _is_automation_cwd(cwd: str | None) -> bool:
    if not cwd:
        return False
    path = cwd.replace("\\", "/").rstrip("/") + "/"
    return path.startswith(MISSION_KEEPER_DATA) or any(
        marker in path for marker in AUTOMATION_CWD_MARKERS
    )


def set_archive_root(path: str | Path | None) -> None:
    global ARCHIVE_ROOT
    if path:
        ARCHIVE_ROOT = Path(path).expanduser()


def set_session_data_dir(path: str | Path | None) -> None:
    global DATA_DIR
    if path:
        DATA_DIR = Path(path).expanduser()


def set_debug(enabled: bool) -> None:
    global DEBUG
    DEBUG = bool(enabled)


def configure_harnesses(raw: object) -> None:
    """Apply optional private harness adapter config.

    Supported shape mirrors session-archive's private controls:
    {"harnesses": {"pi": {"enabled": false}}}. Missing config enables all
    built-in topic-time adapters. Root/path overrides intentionally do nothing
    here; topic-time consumes only the archive namespace.
    """
    global ENABLED_HARNESSES
    if raw in ({}, None):
        ENABLED_HARNESSES = None
        return
    if not isinstance(raw, dict):
        raise ValueError("config field 'harnesses' must be an object")
    enabled = set(SUPPORTED_HARNESSES)
    for harness_id, entry in raw.items():
        if harness_id not in SUPPORTED_HARNESSES:
            allowed = ", ".join(SUPPORTED_HARNESSES)
            raise ValueError(
                f"unsupported harness {harness_id!r}; expected one of: {allowed}"
            )
        if entry in ({}, None):
            continue
        if not isinstance(entry, dict):
            raise ValueError(f"harnesses.{harness_id} must be an object")
        flag = entry.get("enabled", True)
        if not isinstance(flag, bool):
            raise ValueError(f"harnesses.{harness_id}.enabled must be a boolean")
        if not flag:
            enabled.discard(harness_id)
    ENABLED_HARNESSES = enabled


IDLE_DROP_SEC = 75
# Gap window for legitimate model-thinking pauses: the model can take up to
# this many seconds between a (tool_result | user_prompt) and the next
# assistant event without being dropped as idle. Anything longer is treated
# as idle (model wasn't actively working — compaction stall, session left
# open, etc). Stays at 75s for all OTHER transitions.
#
# 300s is calibrated against observed assistant traces: typical model
# turns finish in <30s, but reasoning-heavy turns and post-tool synthesis
# (especially when the tool returned >100k tokens, triggering reload) can
# extend to 2–4 minutes. Pauses beyond 5 minutes are empirically dominated
# by session-left-open / compaction-stall patterns rather than active
# inference — that's the rationale for cutting off at 300s.
MODEL_THINK_MAX_SEC = 300
# Per-call cap for `api_seconds`: the gap from the predecessor event to an
# assistant event is the wall time of one assistant API request. Real requests
# finish within a few minutes even with extended thinking; longer gaps are
# session pauses or compaction stalls misattributed as one API call.
#
# MUST equal MODEL_THINK_MAX_SEC. `_gap_seconds` drops the same
# (tool_result|user_prompt → assistant_*) gap to 0 once it exceeds
# MODEL_THINK_MAX_SEC; `_api_gap_seconds` mirrors that drop for the
# "API ≤ active per-gap by construction" invariant to hold. If these caps
# ever diverge, the invariant breaks silently — keep them equal.
API_CALL_MAX_SEC = MODEL_THINK_MAX_SEC
STALE_AFTER_DAYS = 7
SNIPPET_WINDOW = 240
PROMPT_TRUNC = 500
MAX_BRANCH_HITS = 2  # spec cap; full unbounded list lives in git_branch_matches
MAX_HITS = 4 * 2 + 1 + MAX_BRANCH_HITS  # text-kinds × (first+last) + cwd + branch slots


def _canonical_keywords(keywords: list[str]) -> list[str]:
    """Uppercase Jira-shaped keys while preserving free-text keywords and order."""
    out: list[str] = []
    seen: set[str] = set()
    for keyword in keywords:
        item = keyword.upper() if _is_ticket_shaped(keyword.upper()) else keyword
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# Archive walking
# ---------------------------------------------------------------------------


def require_archive_or_exit() -> None:
    """Exit 1 with a clear message if the archive directory is missing."""
    if not ARCHIVE_ROOT.is_dir():
        print(
            f"Archive not found at {ARCHIVE_ROOT}. Run `session-archive sync` (session-archive plugin) first or pass --archive-root.",
            file=sys.stderr,
        )
        sys.exit(1)


def archive_freshness_warning() -> str | None:
    """Return a one-line stderr warning if the archive is older than 7 days, else None."""
    latest: datetime | None = None
    incomplete_count = 0
    for host_dir in iter_host_dirs(ARCHIVE_ROOT):
        meta_path = host_dir / ".meta" / "last-sync.json"
        if not require_safe_file(meta_path, ARCHIVE_ROOT, "sync metadata"):
            continue
        try:
            with open_jsonl_binary(meta_path) as source:
                data = json.load(source)
            if not isinstance(data, dict):
                continue
            ts_raw = data.get("completed")
            if not isinstance(ts_raw, str):
                if data.get("errors"):
                    incomplete_count += 1
                continue
            ts = _parse_ts(ts_raw)
            if ts is None:
                continue
            if latest is None or ts > latest:
                latest = ts
        except (OSError, ValueError, RecursionError):
            continue
    if latest is not None:
        age = datetime.now(timezone.utc) - latest
        if age > timedelta(days=STALE_AFTER_DAYS):
            return f"archive last synced {age.days} days ago"
    if incomplete_count:
        return f"archive has incomplete/failed sync metadata for {incomplete_count} host(s)"
    return None


def iter_archive_files() -> Iterator[tuple[str, str, str, Path]]:
    """Yield legacy Claude archive JSONL paths from the configured archive root."""
    yield from iter_legacy_claude_jsonl_files(ARCHIVE_ROOT)


def _metadata_cwd(meta: dict | None) -> str | None:
    cwd = (meta or {}).get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return None
    if cwd.startswith("cwd:sha256:"):
        return None
    return cwd


def _cwd_from_metadata(meta: dict | None, slug: str) -> str | None:
    return _metadata_cwd(meta) or slug_to_cwd(slug)


# ---------------------------------------------------------------------------
# Active-time math
# ---------------------------------------------------------------------------


def _extract_tool_name(rec: dict) -> str:
    """Return the tool_use.name for an assistant_tool record, else "".

    Used by the gap math to detect decision tools (AskUserQuestion,
    ExitPlanMode), whose tool_result wait is user-think time, not agent work.

    Multi-tool dispatch: an assistant turn can carry multiple `tool_use`
    blocks (parallel tool calls). If ANY block is a decision tool, return
    its name — the decision wait dominates the gap regardless of sibling
    tools. Otherwise return the first non-empty name found.
    """
    if rec.get("type") != "assistant":
        return ""
    msg = rec.get("message")
    if not isinstance(msg, dict):
        return ""
    content = msg.get("content")
    if not isinstance(content, list):
        return ""
    first_name = ""
    for b in content:
        if not (isinstance(b, dict) and b.get("type") == "tool_use"):
            continue
        name = b.get("name")
        if not isinstance(name, str):
            continue
        if name in USER_DECISION_TOOLS:
            return name
        if not first_name:
            first_name = name
    return first_name


Event = Tuple[
    datetime, Path, int, str, int, str, bool, bool, bool
]  # (ts, path, lineno, kind, duration_ms_self, tool_name, tools_running,
#    from_subagent, tool_awaited)
# tool_name is the dispatched tool's name on `assistant_tool` records, and
# decision tool's name ("AskUserQuestion", "ExitPlanMode") on a `tool_result`
# that answers a question or plan approval. A result known to come from any
# other tool carries that tool's name; an unidentified one carries "".
# Used to detect decision waits (which the gap math drops as user-think time).
# tools_running says whether tools the main agent dispatched, other than
# decision tools, are still running after the event. tool_awaited says whether
# one of them returns later, so the time up to the next event is tool time.


def iter_session_events(jsonl_paths: Iterable[Path]) -> list[Event]:
    """Collect (ts_dt, jsonl_path, lineno, kind) tuples for one sid.

    Order by (timestamp, path, lineno). Records without a parseable `timestamp`
    are dropped. `kind` is one of the values returned by `_classify_record`
    and drives the agent-active vs user-idle gap classification.
    """
    events: list[Event] = []
    for path in jsonl_paths:
        warnings = []
        for lineno, rec in read_jsonl(path, warnings):
            ts = _parse_ts(rec.get("timestamp"))
            if ts is None:
                continue
            events.append(
                (
                    ts,
                    path,
                    lineno,
                    _classify_record(rec),
                    _event_self_duration(rec, path),
                    _extract_tool_name(rec),
                    False,
                    is_subagent_log(path),
                    False,
                )
            )
        emit_warnings(warnings, debug=True)
    events.sort(key=lambda e: (e[0], str(e[1]), e[2]))
    return events


def _is_decision_wait(prev: Event, curr: Event) -> bool:
    if curr[3] != "tool_result":
        return False
    if curr[5]:
        # Another tool's result, dispatched beside the question, is agent work.
        return curr[5] in USER_DECISION_TOOLS
    return prev[3] == "assistant_tool" and prev[5] in USER_DECISION_TOOLS


def _gap_seconds(prev: Event, curr: Event) -> float:
    """Seconds to credit for the gap from prev → curr.

    Unrounded: callers round their totals, so rapid events still add up.
    """
    if _gap_dropped(prev, curr):
        return 0.0
    return max(0.0, (curr[0] - prev[0]).total_seconds())


def _gap_dropped(prev: Event, curr: Event) -> bool:
    """Whether the gap from prev → curr is not agent work.

    Drop rules:

    1. User reading + typing. `assistant_text → user_prompt` is the user
       consuming the answer and composing the next message — not agent work.
       Always dropped regardless of length. A shell command the user ran
       (`user_command`) counts the same on either side.

    2. AskUserQuestion / ExitPlanMode wait. `assistant_tool(decision) →
       tool_result` is the user thinking about and answering an agent
       question or plan approval — pure user-think time, not agent work.
       Always dropped regardless of length.

    Keep rules:

    0. A tool the main agent dispatched runs across the gap and returns later:
       counted in full, whatever the gap lies between (events of a subagent,
       a message sent mid-run). Comes before rule 1 but after rule 2. A call
       without a result proves nothing, since the session may have died there.

    3. Gap ≤ IDLE_DROP_SEC (75s): counted in full. Default for all other
       transitions — fast agent flow and brief model pauses.

    4. `curr` is `tool_result` AND gap is any length: counted in full. The
       agent was actively waiting on its own Bash / subagent / fetch.
       (Rule 2 above already dropped the AskUserQuestion case.)

    5. Legitimate model thinking up to MODEL_THINK_MAX_SEC (300s): when
       `prev` is `tool_result` or `user_prompt` AND `curr` is `assistant_text`
       or `assistant_tool`, the model is resuming work — inferring its next
       output. Pauses up to 5 min here are real inference time, not idle.
       Anything longer is treated as idle (compaction stall, session left
       open across a break, etc) — dropped.

    All other gaps > IDLE_DROP_SEC are dropped (system→user_prompt is a
    hook-then-typing pattern, system→system is repeat hook firings during
    idle, etc — none of these are agent work).
    """
    prev_kind = prev[3]
    curr_kind = curr[3]

    if _is_decision_wait(prev, curr):
        return True

    # Rule 0: a tool runs across the gap
    if any(prev[8:]):
        return False

    # Rule 1: user reading
    if prev_kind in ("assistant_text", "user_command") and curr_kind in (
        "user_prompt",
        "user_command",
    ):
        return True

    gap = (curr[0] - prev[0]).total_seconds()

    # Rule 3: small gap — count in full
    if gap <= IDLE_DROP_SEC:
        return False

    # Rule 4: agent waiting on its own tool — count in full
    if curr_kind == "tool_result":
        return False

    # Rule 5: legitimate model thinking — count up to MODEL_THINK_MAX_SEC
    if curr_kind in ("assistant_text", "assistant_tool") and prev_kind in (
        "tool_result",
        "user_prompt",
    ):
        return gap > MODEL_THINK_MAX_SEC

    # Everything else above IDLE_DROP_SEC: drop
    return True


def claude_reported_seconds(
    events: list[Event], bracket_start: datetime, bracket_end: datetime
) -> int:
    """Sum assistant self-timed tool/hook/compact durations within a bracket.

    `events` is the FULL session event list (not pre-filtered to the bracket).
    The idle-drop clamp looks at the predecessor in the FULL timeline
    — critical for the first event inside the bracket, whose true predecessor
    (an event just before `bracket_start`) would be lost if the caller passed
    only the bracketed subset.

    Two clamps:
    1. Bracket clamp: span `[ts − duration, ts]` is intersected with
       `[bracket_start, bracket_end]`; spans straddling first_match_ts credit
       only the in-bracket portion.
    2. Idle-drop clamp: drop the event when active math would idle-drop its
       preceding gap (gap from FULL-list predecessor > IDLE_DROP_SEC AND curr
       is not a `tool_result`). Prevents long system/compact spans at the
       bracket boundary from inflating claude_reported when the real
       predecessor was a long-idle event before the bracket.

    Note: this does NOT enforce `Reported ≤ Active` per-session. Same-
    timestamp records (assistant_text and tool_result written at the same
    instant, sort-ordered by lineno) cause active to see gap=0 and miss work
    that claude_reported correctly captures via `totalDurationMs`. Such
    per-session R>A cases are legitimate and reflect active's blind spot,
    not a bug in R.

    For session-scope sums, pass `(events[0].ts, events[-1].ts)`.
    """
    duration = sum(
        (
            end - start
            for start, end in _reported_spans(events, bracket_start, bracket_end)
        ),
        timedelta(),
    )
    return duration // timedelta(seconds=1)


def _reported_spans(events: list[Event], lo: datetime, hi: datetime):
    for i, event in enumerate(events):
        ts, kind = event[0], event[3]
        duration_ms = event[4] if len(event) > 4 else 0
        if ts <= lo or duration_ms <= 0:
            continue
        if (
            i
            and kind != "tool_result"
            and (ts - events[i - 1][0]).total_seconds() > IDLE_DROP_SEC
        ):
            continue
        available = ts - lo
        start = (
            lo
            if duration_ms >= available.total_seconds() * 1000
            else ts - timedelta(milliseconds=duration_ms)
        )
        end = min(ts, hi)
        if start < end:
            yield start, end


def wall_seconds(events: list[Event]) -> int:
    """Raw wall-clock between first and last event in the list. 0 if <2 events."""
    if len(events) < 2:
        return 0
    return int((events[-1][0] - events[0][0]).total_seconds())


def active_seconds(events: list[Event]) -> int:
    """Sum credited inter-event gaps. Returns 0 for ≤1 events."""
    if len(events) <= 1:
        return 0
    return round(
        math.fsum(_gap_seconds(events[i - 1], events[i]) for i in range(1, len(events)))
    )


def active_seconds_bracketed(
    events: list[Event], bracket_start: datetime, bracket_end: datetime
) -> int:
    """Sum active gaps landing inside a bracket using the full event timeline."""
    if len(events) <= 1:
        return 0
    total = 0.0
    for i in range(1, len(events)):
        prev = events[i - 1]
        curr = events[i]
        if curr[0] < bracket_start or curr[0] > bracket_end:
            continue
        sec = _gap_seconds(prev, curr)
        if sec <= 0:
            continue
        start = max(prev[0], bracket_start)
        end = min(curr[0], bracket_end)
        credited = (end - start).total_seconds()
        if credited > 0:
            total += min(sec, credited)
    return int(round(total))


def _api_gap_seconds(prev: Event, curr: Event) -> float:
    """Unrounded wall time of one assistant API call landing at `curr`, or 0 if not an API call.

    An assistant_text / assistant_tool event marks the moment the API response
    arrived. The predecessor's timestamp marks when the request was sent —
    so we credit ONLY when `prev` is a legitimate request boundary
    (user_prompt = new turn, tool_result = reply after a tool). Other prev
    kinds (consecutive assistant emissions, system/hook records) aren't the
    start of an API call — credit 0.

    Drops to 0 (not just caps) when gap > API_CALL_MAX_SEC: mirrors active's
    Rule 5 behaviour, which keeps `_api_gap_seconds ≤ _gap_seconds` per gap.
    The cap value MUST equal MODEL_THINK_MAX_SEC for that invariant to hold.
    """
    if curr[3] not in ("assistant_text", "assistant_tool"):
        return 0.0
    if prev[3] not in ("user_prompt", "tool_result"):
        return 0.0
    gap = (curr[0] - prev[0]).total_seconds()
    return gap if 0 < gap <= API_CALL_MAX_SEC else 0.0


def api_seconds(events: list[Event]) -> int:
    """Sum of per-call API wall times — `/usage`'s "Duration (API)" analog.

    Strict subset of agent work: only counts time between a request boundary
    (user_prompt | tool_result) and the next assistant event. Excludes tool
    runtime (those gaps end at `tool_result`, not at an assistant event).
    `api_seconds(events) ≤ active_seconds(events)` always — guaranteed by
    `_api_gap_seconds`'s structural correspondence with `_gap_seconds` Rule 5.

    Subagent events are merged into the parent timeline upstream (same as
    `active_seconds`); their assistant emissions count as API calls in this
    sum, so a subagent-heavy session's api_min reflects parent + subagent
    inference wall time. Returns 0 for ≤1 events.
    """
    if len(events) <= 1:
        return 0
    return round(
        math.fsum(
            _api_gap_seconds(events[i - 1], events[i]) for i in range(1, len(events))
        )
    )


def _bracketed_api_calls(events: list[Event], start: datetime, end: datetime):
    """Yield the request time and duration of calls inside the bracket."""
    for prev, curr in zip(events, events[1:], strict=False):
        if prev[0] >= start and curr[0] <= end:
            seconds = _api_gap_seconds(prev, curr)
            if seconds:
                yield prev[0], seconds


def api_seconds_bracketed(
    events: list[Event], bracket_start: datetime, bracket_end: datetime
) -> int:
    return round(
        math.fsum(
            seconds
            for _, seconds in _bracketed_api_calls(events, bracket_start, bracket_end)
        )
    )


def per_day_api(
    events: list[Event], bracket_start: datetime, bracket_end: datetime
) -> dict[str, int]:
    """Group API calls inside the bracket by the request's UTC day."""
    out: dict[str, float] = {}
    for started, seconds in _bracketed_api_calls(events, bracket_start, bracket_end):
        day = started.date().isoformat()
        out[day] = out.get(day, 0.0) + seconds
    return {day: round(sec) for day, sec in out.items()}


def extend_active_window(events: list[Event], anchor_ts: datetime) -> datetime:
    """Walk events forward from anchor_ts, returning the latest event timestamp
    reachable through an unbroken active chain — i.e., stopping at the first
    gap that `_gap_dropped` drops (idle, user reading/typing, or a decision
    wait).

    Used by `report`'s `dominant` rule to extend the right bracket past
    last_match_ts without crediting sprawl that sits behind an idle break.
    """
    if not events:
        return anchor_ts
    cur = -1
    for i, e in enumerate(events):
        if e[0] <= anchor_ts:
            cur = i
        else:
            break
    if cur < 0:
        return anchor_ts
    while cur + 1 < len(events):
        # Not `_gap_seconds`: it is also 0 for simultaneous events.
        if _gap_dropped(events[cur], events[cur + 1]):
            break
        cur += 1
    return events[cur][0]


def per_day_gaps(events: list[Event]) -> dict[str, int]:
    """Return {YYYY-MM-DD: seconds} attributing each credited gap to the start-side UTC date."""
    out: dict[str, float] = {}
    if len(events) <= 1:
        return {}
    for i in range(1, len(events)):
        sec = _gap_seconds(events[i - 1], events[i])
        if not sec:
            continue
        day = events[i - 1][0].date().isoformat()
        out[day] = out.get(day, 0.0) + sec
    return {day: round(sec) for day, sec in out.items()}


def per_day_gaps_bracketed(
    events: list[Event], bracket_start: datetime, bracket_end: datetime
) -> dict[str, int]:
    """Return active seconds inside a bracket using the full event timeline.

    Rounds each day's sum, not each gap, like `active_seconds_bracketed`.
    """
    if len(events) <= 1:
        return {}
    out: dict[str, float] = {}
    for i in range(1, len(events)):
        prev = events[i - 1]
        curr = events[i]
        if curr[0] < bracket_start or curr[0] > bracket_end:
            continue
        sec = _gap_seconds(prev, curr)
        if sec <= 0:
            continue
        start = max(prev[0], bracket_start)
        end = min(curr[0], bracket_end)
        credited = (end - start).total_seconds()
        if credited <= 0:
            continue
        day = start.date().isoformat()
        out[day] = out.get(day, 0.0) + min(sec, credited)
    return {day: int(round(sec)) for day, sec in out.items()}


def per_day_claude_reported(
    events: list[Event], bracket_start: datetime, bracket_end: datetime
) -> dict[str, float]:
    """Return {YYYY-MM-DD: seconds} of self-timed durations within a bracket.

    Same semantics as `claude_reported_seconds`: takes the FULL event list,
    filters by bracket internally, and uses full-list predecessor for the
    idle-drop clamp. Per-day attribution uses the start-side UTC date of
    the clamped span.
    """
    out: dict[str, timedelta] = {}
    for start, end in _reported_spans(events, bracket_start, bracket_end):
        day = start.date().isoformat()
        out[day] = out.get(day, timedelta()) + (end - start)
    return {day: duration.total_seconds() for day, duration in out.items()}


# ---------------------------------------------------------------------------
# Sessions-DB metadata index (read-only)
# ---------------------------------------------------------------------------


def load_sessions_db_index() -> dict[tuple[str, ...], dict]:
    """Map analyzer DB session metadata by legacy or harness-aware identity.

    Harness-aware analyzer DBs are keyed by `(host, harness, sid)`. Legacy
    Claude-only DBs are keyed by `(host, sid)` and mirrored to
    `(host, "claude-code", sid)` for callers that already know the harness.
    Files opened read-only via `file:...?mode=ro`. Missing/unreadable DBs are
    skipped silently — the tool MUST still function with only the archive.
    """
    out: dict[tuple[str, ...], dict] = {}
    if not DATA_DIR.is_dir():
        return out
    db_paths: list[Path] = []
    default_db = DATA_DIR / "sessions.db"
    if default_db.is_file():
        db_paths.append(default_db)
    db_paths.extend(p for p in sorted(DATA_DIR.glob("sessions-*.db")) if p.is_file())
    for db_path in db_paths:
        try:
            conn = sqlite3.connect(
                f"{db_path.absolute().as_uri()}?mode=ro",
                uri=True,
                check_same_thread=False,
            )
        except sqlite3.Error as e:
            print(f"topic-time: cannot open {db_path}: {e}", file=sys.stderr)
            continue
        try:
            cols = {
                row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()
            }
            if "harness" in cols:
                cur = conn.execute(
                    "SELECT session_id, host, harness, cwd, started_at, ended_at FROM sessions"
                )
                for sid, host, harness, cwd, started, ended in cur:
                    out[(host, harness, sid)] = {
                        "host": host,
                        "harness": harness,
                        "cwd": cwd,
                        "started_at": started,
                        "ended_at": ended,
                    }
            else:
                cur = conn.execute(
                    "SELECT session_id, host, cwd, started_at, ended_at FROM sessions"
                )
                for sid, host, cwd, started, ended in cur:
                    meta = {
                        "host": host,
                        "harness": "claude-code",
                        "cwd": cwd,
                        "started_at": started,
                        "ended_at": ended,
                    }
                    out[(host, sid)] = meta
                    out[(host, "claude-code", sid)] = meta
        except sqlite3.Error as e:
            print(f"topic-time: query failed on {db_path}: {e}", file=sys.stderr)
        finally:
            conn.close()
    return out


def _sessions_db_meta(
    db_index: dict[tuple[str, ...], dict], host: str, harness: str, sid: str
) -> dict | None:
    meta = db_index.get((host, harness, sid))
    if meta is not None:
        return meta
    if harness == "claude-code":
        return db_index.get((host, sid))
    return None


# ---------------------------------------------------------------------------
# Text extraction + keyword matching
# ---------------------------------------------------------------------------


def _extract_text(record: dict) -> tuple[str, str | None]:
    """Return (text, where) for a JSONL record — user prompt or assistant text only.

    Used for sampling user prompts (in `show`) and for first/last-prompt fields.
    For broader keyword matching (which also covers tool_use inputs and
    tool_result outputs), use `_searchable_texts`.
    """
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
                    t = block.get("text")
                    if isinstance(t, str):
                        parts.append(t)
            text = "\n".join(parts).strip()
        else:
            return "", None
        stripped = text.lstrip()
        if stripped.startswith("<local-command-"):
            return "", None
        if stripped.startswith(
            "This session is being continued from a previous conversation"
        ):
            return "", None
        m = _CMD_NAME_RE.match(text)
        if m:
            text = m.group(1).strip()
        return text, "prompt"
    if isinstance(content, str):
        return content, "assistant"
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                t = block.get("text")
                if isinstance(t, str):
                    parts.append(t)
        return "".join(parts), "assistant"
    return "", None


def _searchable_texts(record: dict) -> list[tuple[str, str]]:
    """Return list of (text, where) tuples for keyword matching.

    `where` is one of `"prompt" | "assistant" | "tool_use" | "tool_result"`.
    A single record can yield multiple entries — e.g. an assistant record with
    both text and a tool_use block produces ("..text..", "assistant") and
    ("..tool_use_input..", "tool_use"). This widens the recall surface so the
    actual *work* the agent did (file edits, bash commands, fetch URLs) counts
    toward keyword matching, not only the chat narration around it.
    """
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
            if stripped.startswith("<local-command-"):
                return out
            if stripped.startswith(
                "This session is being continued from a previous conversation"
            ):
                return out
            m = _CMD_NAME_RE.match(text)
            if m:
                text = m.group(1).strip()
            if text:
                out.append((text, "prompt"))
        elif isinstance(content, list):
            prompt_parts: list[str] = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    t = block.get("text")
                    if isinstance(t, str):
                        prompt_parts.append(t)
                    continue
                if block.get("type") != "tool_result":
                    continue
                bc = block.get("content")
                if isinstance(bc, str):
                    if bc:
                        out.append((bc, "tool_result"))
                elif isinstance(bc, list):
                    parts: list[str] = []
                    for sub in bc:
                        if isinstance(sub, dict) and sub.get("type") == "text":
                            t = sub.get("text")
                            if isinstance(t, str):
                                parts.append(t)
                    joined = "\n".join(parts)
                    if joined:
                        out.append((joined, "tool_result"))
            prompt = "\n".join(prompt_parts).strip()
            if prompt:
                stripped = prompt.lstrip()
                if not stripped.startswith(
                    "<local-command-"
                ) and not stripped.startswith(
                    "This session is being continued from a previous conversation"
                ):
                    m = _CMD_NAME_RE.match(prompt)
                    if m:
                        prompt = m.group(1).strip()
                    out.append((prompt, "prompt"))
        return out

    # assistant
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
                t = block.get("text")
                if isinstance(t, str) and t:
                    text_parts.append(t)
            elif btype == "tool_use":
                inp = block.get("input")
                if isinstance(inp, dict):
                    name = block.get("name")
                    if isinstance(name, str) and name:
                        tool_use_parts.append(name)
                    for v in inp.values():
                        if isinstance(v, str) and v:
                            tool_use_parts.append(v)
        if text_parts:
            out.append(("\n".join(text_parts), "assistant"))
        if tool_use_parts:
            out.append(("\n".join(tool_use_parts), "tool_use"))
    return out


def _collapse_ws(text: str) -> str:
    return " ".join(text.split())


def _keyword_index(text_lower: str, keyword: str) -> int:
    """Index of the keyword, or -1. A ticket key inside a longer one is no match."""
    index = text_lower.find(keyword)
    if index < 0 or not _TICKET_KEY_RE.match(keyword):
        return index
    # An escaped newline or tab in raw JSON text also ends the previous word.
    match = re.search(
        r"(?:(?<![a-z0-9])|(?<=\\[nrt]))" + re.escape(keyword) + r"(?!\d)",
        text_lower,
    )
    return match.start() if match else -1


def _build_snippet(text: str, kw_lower: str) -> str:
    """240-char window centered on the first match of kw_lower (case-insensitive)."""
    collapsed = _collapse_ws(text)
    if len(collapsed) <= SNIPPET_WINDOW:
        return collapsed
    lower = collapsed.lower()
    idx = _keyword_index(lower, kw_lower)
    if idx < 0:
        return collapsed[:SNIPPET_WINDOW]
    half = SNIPPET_WINDOW // 2
    start = max(0, idx - half)
    end = start + SNIPPET_WINDOW
    if end > len(collapsed):
        end = len(collapsed)
        start = max(0, end - SNIPPET_WINDOW)
    out = collapsed[start:end]
    if start > 0:
        out = "…" + out[1:]
    if end < len(collapsed):
        out = out[:-1] + "…"
    return out


def _first_match(text_lower: str, keywords_lower: list[str]) -> str | None:
    """Return the first keyword (lowercased) that occurs in text_lower, else None."""
    best_idx = -1
    best_kw: str | None = None
    for kw in keywords_lower:
        i = _keyword_index(text_lower, kw)
        if i < 0:
            continue
        if best_idx < 0 or i < best_idx:
            best_idx = i
            best_kw = kw
    return best_kw


def _fmt_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def find_session_files(
    sid: str, host_filter: str | None = None
) -> list[tuple[str, str, Path]]:
    """Return [(host, cwd_slug, path)] for every parent + subagent file with this sid."""
    out: list[tuple[str, str, Path]] = []
    # Reject anything that isn't a pure session-id shape: pathlib does NOT
    # normalize away `..` segments, so an attacker-controlled sid like
    # `../../../../tmp/x` would resolve outside the archive mirror. Defense in
    # depth even though the only caller is the user themselves.
    if not sid or "/" in sid or "\\" in sid or sid.startswith(".") or ".." in sid:
        return out
    for host, slug, discovered_sid, path in iter_legacy_claude_jsonl_files(
        ARCHIVE_ROOT
    ):
        if discovered_sid != sid:
            continue
        if host_filter is not None and host != host_filter:
            continue
        out.append((host, slug, path))
    return out


# ---------------------------------------------------------------------------
# Adapter normalization helpers
# ---------------------------------------------------------------------------


def reset_parse_counters() -> None:
    _PARSE_COUNTERS.reset()


def emit_parse_counters() -> None:
    if not DEBUG:
        return
    for line in _PARSE_COUNTERS.lines():
        print(f"topic-time debug: {line}", file=sys.stderr)


def _discover_descriptors(harness: str | None = None) -> list[SessionDescriptor]:
    """Descriptors of the enabled harnesses, or only `harness` when given."""
    enabled = ENABLED_HARNESSES
    if harness is not None:
        allowed = SUPPORTED_HARNESSES if enabled is None else enabled
        enabled = {harness} & set(allowed)
    return discover_session_descriptors(
        ARCHIVE_ROOT,
        enabled_harnesses=enabled,
        debug=DEBUG,
        counters=_PARSE_COUNTERS,
    )


def _parse_descriptor(descriptor: SessionDescriptor) -> NormalizedSession | None:
    return _usable_session(
        parse_session_descriptor(descriptor, counters=_PARSE_COUNTERS, debug=DEBUG)
    )


def _usable_session(session: NormalizedSession | None) -> NormalizedSession | None:
    if (
        session is not None
        and not session.events
        and any(
            warning.code in {"read_failed", "malformed_json"}
            for warning in session.warnings
        )
    ):
        return None
    return session


def _skip_descriptor() -> None:
    _PARSE_COUNTERS.sessions_skipped_descriptor += 1


def _event_tuple(event: NormalizedEvent) -> Event | None:
    if event.ts is None:
        return None
    return (
        event.ts,
        event.source_path,
        event.line,
        event.kind,
        event.duration_ms,
        event.tool_name,
        False,
        not event.parent_scope,
        False,
    )


def _event_tuples(session: NormalizedSession) -> list[Event]:
    return _timeline(session)[0]


def _timeline(
    session: NormalizedSession,
) -> tuple[list[Event], list[bool], list[int]]:
    """Sorted Event tuples and, aligned with them, which are human input and
    how many words of text each carries (for reading and typing time).

    A session whose only human inputs are answers has none: a machine-driven
    session answers its own questions.
    """
    pairs = [
        (item, event)
        for event in session.events
        if (item := _event_tuple(event)) is not None
    ]
    pairs.sort(key=lambda pair: (pair[0][0], str(pair[0][1]), pair[0][2]))
    events = _link_tool_results(pairs)
    flags = [_is_human_input(event) for _, event in pairs]
    if all(
        e[3] == "tool_result" for e, flag in zip(events, flags, strict=False) if flag
    ):
        flags = [False] * len(flags)
    words = [
        sum(surface.words for surface in event.text_surfaces) - event.thinking_words
        for _, event in pairs
    ]
    return events, flags, words


def _link_tool_results(pairs: list[tuple[Event, NormalizedEvent]]) -> list[Event]:
    """Name each result after its tool and mark events with tools running.

    A result of a decision tool that the adapter did not tag as an answer, or
    of an unknown call, stays unnamed, so the wait before it can still count
    as the person's.
    """
    names = {call: name for _, event in pairs for call, name in event.tool_calls}
    returned = {
        call for _, event in pairs if event.parent_scope for call in event.tool_results
    }
    running: set[str] = set()
    answered: set[str] = set()
    batch_returned = False
    out: list[Event] = []
    for item, event in pairs:
        tool_name = event.tool_name
        if event.kind == "tool_result" and not tool_name and event.tool_results:
            tools = [names.get(call, "") for call in event.tool_results]
            if all(tool and tool not in USER_DECISION_TOOLS for tool in tools):
                tool_name = tools[0]
        if event.parent_scope:
            if event.kind in ("assistant_text", "assistant_tool"):
                if batch_returned:
                    # The model replies once its tools are back, so a call
                    # still open here lost its result, unless that comes later:
                    # a quick tool can return before the next call of the same
                    # message is logged.
                    running.intersection_update(returned)
                    batch_returned = False
                running.update(
                    call
                    for call, name in event.tool_calls
                    if name not in USER_DECISION_TOOLS and call not in answered
                )
            elif event.kind in ("tool_result", "user_prompt"):
                answered.update(event.tool_results)
                running.difference_update(event.tool_results)
                batch_returned = True
        awaited = not running.isdisjoint(returned)
        out.append((*item[:5], tool_name, bool(running), item[7], awaited))
    return out


def _is_human_input(event: NormalizedEvent) -> bool:
    """Adapters that cannot tell typed from injected input (Pi, Copilot,
    OpenCode, and interactive Codex threads) leave ``human_input`` unset:
    every root prompt and tagged answer then counts. From a subagent only an
    answer to its question does: its prompts and plan approvals come from the
    main agent."""
    if event.human_input is not None:
        return event.human_input
    if event.kind == "tool_result":
        if event.parent_scope:
            return event.tool_name in USER_DECISION_TOOLS
        return event.tool_name == ASK_USER_QUESTION
    return event.parent_scope and event.kind == "user_prompt"


def _session_cache_key(row: dict) -> tuple[str, str, str]:
    return (row["host"], row.get("harness", "claude-code"), row["sid"])


def _candidate_events(
    row: dict, event_cache: dict[tuple[str, str, str], list[Event]] | None = None
) -> list[Event]:
    key = _session_cache_key(row)
    if event_cache is not None and key in event_cache:
        return event_cache[key]
    # Legacy Claude-only path: results are not tagged as decision answers.
    # run_report always fills the cache, so its human time never comes here.
    files = find_session_files(row["sid"], row.get("host"))
    return iter_session_events([p for _, _, p in files])


# ---------------------------------------------------------------------------
# `candidates` subcommand
# ---------------------------------------------------------------------------


def _parse_since(since_raw: str) -> datetime:
    """Parse YYYY-MM-DD into a UTC-midnight datetime, or raise ValueError."""
    dt = datetime.strptime(since_raw, "%Y-%m-%d")
    return dt.replace(tzinfo=timezone.utc)


def _ended_at(
    meta: dict | None, events: list[Event], fallback: datetime | None
) -> str | None:
    """The later end: a resumed session outruns the analyzer's last index."""
    indexed = (meta or {}).get("ended_at")
    indexed_ts = _parse_ts(indexed) if indexed else None
    if events and (indexed_ts is None or events[-1][0] > indexed_ts):
        return _fmt_iso(events[-1][0])
    return indexed or fmt_iso(fallback)


def _wall_min(started: str | None, ended: str | None) -> int | None:
    if not started or not ended:
        return None
    s = _parse_ts(started)
    e = _parse_ts(ended)
    if s is None or e is None:
        return None
    return int((e - s).total_seconds() // 60)


def _descriptor_cwd(descriptor: SessionDescriptor, meta: dict | None) -> str | None:
    if descriptor.harness == "claude-code":
        # The slug cannot tell `/` from `-`, so prefer the cwd in the log.
        return (
            descriptor.cwd
            or logged_cwd(descriptor, _PARSE_COUNTERS)
            or _cwd_from_metadata(meta, descriptor.cwd_slug)
        )
    return descriptor.cwd or _metadata_cwd(meta)


def _descriptor_start_dt(
    descriptor: SessionDescriptor, meta: dict | None
) -> tuple[datetime | None, bool]:
    db_started = meta.get("started_at") if meta else None
    if db_started:
        parsed = _parse_ts(db_started)
        if parsed is not None:
            return parsed, True
    if descriptor.start_ts_authoritative:
        return descriptor.start_ts, descriptor.start_ts is not None
    return None, False


def _descriptor_can_skip(
    descriptor: SessionDescriptor,
    meta: dict | None,
    since_dt: datetime | None,
    cwd_match: str | None,
    before_dt: datetime | None,
) -> bool:
    if descriptor.cwd_authoritative and _is_automation_cwd(descriptor.cwd):
        return True
    if cwd_match:
        if descriptor.cwd_authoritative or descriptor.harness == "claude-code" or meta:
            cwd = _descriptor_cwd(descriptor, meta)
            if cwd is None:
                return cwd_match != "*"
            if not fnmatch.fnmatchcase(cwd, cwd_match):
                return True
    if since_dt or before_dt:
        start_dt, authoritative = _descriptor_start_dt(descriptor, meta)
        if authoritative and start_dt is not None:
            return bool(
                (since_dt and start_dt < since_dt)
                or (before_dt and start_dt >= before_dt)
            )
    return False


# Files searched or parsed together in one job, to keep small ones cheap.
_JOB_BYTES = 8 << 20
_JOB_FILES = 200
# Starting processes costs more than reading this much in the current one.
_SERIAL_BYTES = 4 << 20


def _search_job(
    raw_search: RawSearch, logs: list[tuple[int, Path | SessionDescriptor]]
) -> tuple[set[int], set[bytes]]:
    """Return possible matches and the compressed logs ruled out."""
    found: set[int] = set()
    misses: set[bytes] = set()
    for number, log in logs:
        if number in found:
            continue
        if isinstance(log, SessionDescriptor):
            matched = _snapshot_may_match(raw_search, log)
        else:
            matched = raw_search.in_file(log, misses)
        if matched:
            found.add(number)
    return found, misses


def _snapshot_may_match(raw_search: RawSearch, descriptor: SessionDescriptor) -> bool:
    try:
        return any(map(raw_search.in_text, opencode.raw_texts(descriptor)))
    except (OSError, sqlite3.Error):
        return True


def _batches(files: Iterable[tuple[Any, Any, int]]) -> Iterator[list]:
    """Pairs of a number and an item, split by the weight that follows them."""
    batch: list = []
    size = 0
    for number, item, weight in files:
        batch.append((number, item))
        size += weight
        if size >= _JOB_BYTES or len(batch) >= _JOB_FILES:
            yield batch
            batch, size = [], 0
    if batch:
        yield batch


def _sessions_to_parse(
    found: list[tuple[SessionDescriptor, dict | None]],
    keywords_lower: list[str],
    sizes: dict[Path, int],
    workers: Workers,
    search_cache: Path | None = None,
) -> list[int]:
    """Indexes in `found` of the sessions whose raw text may hold a keyword."""
    raw_search = RawSearch(keywords_lower, search_cache)
    if not raw_search.usable:
        return list(range(len(found)))
    keep: set[int] = set()
    files: list[tuple[int, Path, int]] = []
    snapshots: dict[Path, list] = {}
    for number, (descriptor, meta) in enumerate(found):
        # These are matched too, but are not in the log as such.
        elsewhere = [descriptor.cwd, _metadata_cwd(meta)]
        if descriptor.harness == "claude-code":
            slug = descriptor.cwd_slug
            elsewhere += [slug, _cwd_from_metadata(None, slug)]
        if any(t and _first_match(t.lower(), keywords_lower) for t in elsewhere):
            keep.add(number)
        elif descriptor.harness == "opencode":
            snapshots.setdefault(descriptor.paths[0], []).append((number, descriptor))
        else:
            files.extend((number, path, sizes[path]) for path in descriptor.paths)
    # Large logs first, so none is left running alone at the end.
    files.sort(key=lambda item: -item[2])

    def jobs():
        # One process opens each OpenCode snapshot, for all its sessions.
        for sessions in snapshots.values():
            yield raw_search, sessions
        # Read `keep` as each job starts: one hit settles a session.
        for batch in _batches(item for item in files if item[0] not in keep):
            yield raw_search, batch

    misses: set[bytes] = set()
    for _, (matched, rejected) in workers.run(_search_job, jobs()):
        keep |= matched
        if search_cache is not None and len(misses) < MAX_MISSES:
            misses.update(rejected)
    if search_cache is not None:
        save_misses(search_cache, misses, raw_search.query)
    return sorted(keep)


def _parse_job(
    parts: list[tuple[tuple[int, int], SessionDescriptor]],
    keywords_lower: list[str],
    debug: bool,
) -> tuple[dict, ParseCounters]:
    """Parse session files, keeping only what a search needs of their text."""
    counters = ParseCounters()
    out = {}
    for (number, index), descriptor in parts:
        messages = io.StringIO()
        with redirect_stderr(messages):
            adapter = split_adapter(descriptor)
            if adapter is not None:
                parsed = adapter.parse_part(descriptor, index, counters)
            else:
                parsed = parse_session_descriptor(
                    descriptor, counters=counters, debug=debug
                )
        if parsed is not None:
            parsed.events = [_searched(e, keywords_lower) for e in parsed.events]
        out[number, index] = parsed, messages.getvalue()
    return out, counters


def _searched(event: NormalizedEvent, keywords_lower: list[str]) -> NormalizedEvent:
    if not event.text_surfaces:
        return event
    surfaces = []
    for surface in event.text_surfaces:
        if isinstance(surface, SearchedText):
            surfaces.append(surface)
            continue
        text = surface.text
        if not text:
            continue
        matched: tuple[str, ...] = ()
        snippet = ""
        # Text without a time cannot be placed on the timeline.
        if event.ts is not None:
            lowered = text.lower()
            matched = tuple(
                k for k in keywords_lower if _keyword_index(lowered, k) >= 0
            )
            first = _first_match(lowered, list(matched))
            if first is not None:
                snippet = _build_snippet(text, first)
        prompt = surface.where == "prompt" and event.parent_scope
        surfaces.append(
            SearchedText(
                surface.where,
                surface.words,
                matched,
                snippet,
                text[:PROMPT_TRUNC] if prompt else "",
            )
        )
    return replace(event, text_surfaces=tuple(surfaces))


def _parsed_sessions(
    found: list[tuple[SessionDescriptor, dict | None]],
    numbers: list[int],
    keywords_lower: list[str],
    sizes: dict[Path, int],
    workers: Workers,
) -> Iterator[tuple[int, NormalizedSession | None, str]]:
    """Yield (index in `found`, session, stderr text) as sessions complete."""
    parts: list[tuple[tuple[int, int], SessionDescriptor, int]] = []
    snapshots: list[int] = []
    remaining: dict[int, int] = {}
    for number in sorted(
        numbers, key=lambda n: -sum(sizes[path] for path in found[n][0].paths)
    ):
        descriptor = found[number][0]
        if descriptor.harness == "opencode":
            # This process already holds the snapshot open.
            snapshots.append(number)
            continue
        weights = [sizes[path] for path in descriptor.paths]
        if split_adapter(descriptor) is None:
            weights = [sum(weights)]
        remaining[number] = len(weights)
        parts.extend(
            ((number, index), descriptor, weight)
            for index, weight in enumerate(weights)
        )

    def finish(number: int, results: list[tuple]):
        descriptor = found[number][0]
        adapter = split_adapter(descriptor)
        messages = "".join(text for _, text in results)
        session = results[0][0]
        if adapter is not None:
            _PARSE_COUNTERS.sessions_parsed += 1
            session = adapter.join_parts(descriptor, [part for part, _ in results])
            output = io.StringIO()
            with redirect_stderr(output):
                emit_warnings(session.warnings, debug=DEBUG)
            messages += output.getvalue()
        return number, _usable_session(session), messages

    done: dict[int, dict[int, tuple]] = {}
    jobs = ((batch, keywords_lower, DEBUG) for batch in _batches(parts))
    for _, (results, counters) in workers.run(_parse_job, jobs):
        _PARSE_COUNTERS.sessions_parsed += counters.sessions_parsed
        _PARSE_COUNTERS.files_opened += counters.files_opened
        for (number, index), result in results.items():
            done.setdefault(number, {})[index] = result
            if len(done[number]) == remaining[number]:
                by_index = done.pop(number)
                yield finish(number, [by_index[i] for i in sorted(by_index)])
    for number in snapshots:
        results, counters = _parse_job(
            [((number, 0), found[number][0])], keywords_lower, DEBUG
        )
        _PARSE_COUNTERS.sessions_parsed += counters.sessions_parsed
        _PARSE_COUNTERS.files_opened += counters.files_opened
        yield finish(number, [results[number, 0]])


def _candidate_cwd(session: NormalizedSession, meta: dict | None) -> str | None:
    if session.harness == "claude-code":
        return session.cwd or _cwd_from_metadata(meta, session.cwd_slug)
    return session.cwd or _metadata_cwd(meta)


def _candidate_scope(
    cwd: str | None, meta: dict | None, since_dt: datetime | None, cwd_match: str | None
) -> bool:
    if _is_automation_cwd(cwd):
        return False
    if cwd_match:
        if cwd is None:
            if cwd_match != "*":
                return False
        elif not fnmatch.fnmatchcase(cwd, cwd_match):
            return False
    if since_dt and meta and meta["started_at"]:
        db_start_dt = _parse_ts(meta["started_at"])
        if db_start_dt and db_start_dt < since_dt:
            return False
    return True


def _event_cost_usd(event: NormalizedEvent, harness: str) -> float | None:
    usage = event.usage
    if usage is None:
        return 0.0
    if usage.cost_usd is not None:
        return usage.cost_usd
    return _compute_cost_usd_raw(
        {
            "input": usage.input,
            "output": usage.output,
            "cache_creation": usage.cache_creation,
            "cache_creation_1h": usage.cache_creation_1h,
            "cache_read": usage.cache_read,
        },
        [event.model or ""],
        event.provider,
        harness=harness,
    )


def run_candidates(
    keywords: list[str],
    since_dt: datetime | None,
    cwd_match: str | None,
    event_cache: dict[tuple[str, str, str], list[Event]] | None = None,
    human_cache: dict[tuple[str, str, str], tuple[list[bool], list[int]]] | None = None,
    before_raw: str | None = None,
    workers: int = 1,
    search_cache: Path | None = None,
) -> list[dict]:
    """Return JSON-serializable list of matching session objects."""
    before_dt = _parse_since(before_raw) if before_raw else None
    keywords_lower = [k.lower() for k in keywords]
    db_index = load_sessions_db_index()
    found: list[tuple[SessionDescriptor, dict | None]] = []
    for descriptor in _discover_descriptors():
        meta = _sessions_db_meta(db_index, *descriptor.key)
        if _descriptor_can_skip(descriptor, meta, since_dt, cwd_match, before_dt):
            _skip_descriptor()
        else:
            found.append((descriptor, meta))
    sizes = {
        path: _file_size(path) for descriptor, _ in found for path in descriptor.paths
    }
    if sum(sizes.values()) <= _SERIAL_BYTES:
        workers = 1

    results: list[dict] = []
    messages: dict[int, str] = {}
    with Workers(workers) as pool:
        numbers = _sessions_to_parse(found, keywords_lower, sizes, pool, search_cache)
        _PARSE_COUNTERS.sessions_skipped_search += len(found) - len(numbers)
        for number, session, text in _parsed_sessions(
            found, numbers, keywords_lower, sizes, pool
        ):
            messages[number] = text
            if session is None:
                continue
            descriptor, meta = found[number]
            cwd = _candidate_cwd(session, meta)
            if not _candidate_scope(cwd, meta, since_dt, cwd_match):
                continue
            candidate = _candidate_row(
                session, descriptor.sid, meta, cwd, since_dt, before_dt, keywords_lower
            )
            if candidate is None:
                continue
            row, events, flags, words = candidate
            cache_key = _session_cache_key(row)
            if event_cache is not None:
                event_cache[cache_key] = events
            if human_cache is not None:
                human_cache[cache_key] = (flags, words)
            results.append(row)
    for number in sorted(messages):
        print(messages[number], end="", file=sys.stderr)
    results.sort(
        key=lambda r: (r["started_at"] or "", r["host"], r["harness"], r["sid"])
    )
    return results


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _candidate_row(session, sid, meta, cwd, since_dt, before_dt, keywords_lower):
    harness, host = session.harness, session.host
    db_started = meta["started_at"] if meta else None
    prompts_with_ts: list[tuple[datetime, str]] = []
    hits_by_where: dict[str, list[tuple[datetime, str]]] = {
        "prompt": [],
        "assistant": [],
        "tool_use": [],
        "tool_result": [],
        "session_name": [],
    }
    text_event_count = 0
    parent_text_event_count = 0
    # Prompts the main agent sent to its subagents say nothing about what the
    # person kept coming back to.
    user_prompt_count = user_prompt_match_count = 0
    git_branches: set[str] = set()
    matched_keywords: set[str] = set()
    matched_keyword_counts: dict[str, int] = {}
    tok_input = tok_output = tok_cache_creation = tok_cache_read = 0
    models_seen: set[str] = set()
    providers_seen: set[str] = set()
    last_model_seen: str | None = None
    billed: list[NormalizedEvent] = []

    for event in session.events:
        if event.git_branch:
            git_branches.add(event.git_branch)
        if event.usage is not None:
            usage = event.usage
            billed.append(event)
            tok_input += usage.input
            tok_output += usage.output
            tok_cache_creation += usage.cache_creation
            tok_cache_read += usage.cache_read
        if event.provider:
            providers_seen.add(event.provider)
        if event.model and event.model != "<synthetic>":
            models_seen.add(event.model)
            last_model_seen = event.model

        searchable = event.text_surfaces
        if not searchable:
            continue
        text_event_count += 1
        if event.parent_scope:
            parent_text_event_count += 1
            if any(surface.where == "prompt" for surface in searchable):
                user_prompt_count += 1
        if event.ts is None:
            continue
        for surface in searchable:
            if surface.where == "prompt" and event.parent_scope:
                prompts_with_ts.append((event.ts, surface.start))
            if not surface.keywords:
                continue
            hits_by_where.setdefault(surface.where, []).append(
                (event.ts, surface.snippet)
            )
            if surface.where == "prompt" and event.parent_scope:
                user_prompt_match_count += 1
            for keyword in surface.keywords:
                matched_keywords.add(keyword)
                matched_keyword_counts[keyword] = (
                    matched_keyword_counts.get(keyword, 0) + 1
                )

    cwd_text = cwd or (session.cwd_slug if harness == "claude-code" else "")
    cwd_kw = _first_match(cwd_text.lower(), keywords_lower) if cwd_text else None
    if cwd_text:
        cwd_lower = cwd_text.lower()
        for keyword in keywords_lower:
            if _keyword_index(cwd_lower, keyword) >= 0:
                matched_keywords.add(keyword)

    ticket_keywords = [k for k in keywords_lower if _TICKET_KEY_RE.match(k)]
    branch_matches: list[tuple[str, str]] = []
    if ticket_keywords:
        for branch in sorted(git_branches):
            hits_on_branch = [
                keyword
                for keyword in ticket_keywords
                if re.search(
                    r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])",
                    branch.lower(),
                )
            ]
            if hits_on_branch:
                branch_matches.append((branch, hits_on_branch[0]))
                matched_keywords.update(hits_on_branch)
    branch_kw = bool(branch_matches)

    any_hit = any(hits_by_where.values())
    if not any_hit and not cwd_kw and not branch_kw:
        return None

    events, human_flags, event_words = _timeline(session)
    if db_started:
        started_at: str | None = db_started
    elif session.header_ts is not None:
        started_at = fmt_iso(session.header_ts)
    elif events:
        started_at = _fmt_iso(events[0][0])
    else:
        started_at = None
    ended_at = _ended_at(meta, events, session.header_ts)

    if since_dt or before_dt:
        check_dt: datetime | None = None
        if started_at:
            check_dt = _parse_ts(started_at)
        if check_dt is None and events:
            check_dt = events[0][0]
        if (
            check_dt is None
            or (since_dt is not None and check_dt < since_dt)
            or (before_dt is not None and check_dt >= before_dt)
        ):
            return None

    for key in hits_by_where:
        hits_by_where[key].sort(key=lambda item: item[0])

    hits: list[dict] = []
    for branch, _kw in branch_matches[:MAX_BRANCH_HITS]:
        hits.append({"ts": None, "where": "branch", "snippet": branch})
    if cwd_kw:
        hits.append({"ts": None, "where": "cwd", "snippet": cwd or session.cwd_slug})

    def _push(ts: datetime, snippet: str, where: str) -> None:
        hits.append({"ts": _fmt_iso(ts), "where": where, "snippet": snippet})

    for category in (
        "prompt",
        "session_name",
        "assistant",
        "tool_use",
        "tool_result",
    ):
        matches = hits_by_where.get(category, [])
        if not matches:
            continue
        _push(matches[0][0], matches[0][1], category)
        if len(matches) > 1:
            _push(matches[-1][0], matches[-1][1], category)
    hits = hits[:MAX_HITS]

    prompts_with_ts.sort(key=lambda item: item[0])
    first_prompt = prompts_with_ts[0][1] if prompts_with_ts else None
    last_prompt = prompts_with_ts[-1][1] if prompts_with_ts else None

    active_min = active_seconds(events) // 60
    all_match_ts = sorted(
        ts
        for category, category_hits in hits_by_where.items()
        if category != "session_name"
        for ts, _snippet in category_hits
    )
    match_count = sum(map(len, hits_by_where.values())) + (1 if cwd_kw else 0)
    first_match_ts = all_match_ts[0] if all_match_ts else None
    last_match_ts = all_match_ts[-1] if all_match_ts else None
    last_event_ts = events[-1][0] if events else None

    # Priced last, so models of sessions that did not match go unnamed.
    direct_cost = 0.0
    direct_unpriced = False
    for event in billed:
        event_cost = _event_cost_usd(event, harness)
        if event_cost is None:
            direct_unpriced = True
        else:
            direct_cost += event_cost

    row = {
        "sid": sid,
        "harness": harness,
        "host": (meta or {}).get("host") or host,
        "cwd": cwd,
        "cwd_slug": session.cwd_slug,
        "started_at": started_at,
        "ended_at": ended_at,
        "wall_min": _wall_min(started_at, ended_at),
        "active_min": active_min,
        "hits": hits,
        "first_prompt": first_prompt,
        "last_prompt": last_prompt,
        "event_count": len(events),
        "text_event_count": text_event_count,
        "parent_text_event_count": parent_text_event_count,
        "match_count": match_count,
        "user_prompt_count": user_prompt_count,
        "user_prompt_match_count": user_prompt_match_count,
        "first_match_ts": first_match_ts.isoformat().replace("+00:00", "Z")
        if first_match_ts
        else None,
        "last_match_ts": last_match_ts.isoformat().replace("+00:00", "Z")
        if last_match_ts
        else None,
        "last_event_ts": _fmt_iso(last_event_ts),
        "git_branches": sorted(git_branches),
        "git_branch_match": branch_kw,
        "matched_keywords": sorted(matched_keywords),
        "matched_keyword_counts": dict(matched_keyword_counts),
        "git_branch_matches": [branch for branch, _kw in branch_matches],
        "tokens": {
            "input": tok_input,
            "output": tok_output,
            "cache_creation": tok_cache_creation,
            "cache_read": tok_cache_read,
        },
        "models": sorted(models_seen),
        "providers": sorted(providers_seen),
        "pricing_model": last_model_seen,
        "cost_usd": direct_cost,
        "cost_unpriced": direct_unpriced,
        "session_name": session.name,
    }
    return row, events, human_flags, event_words


# ---------------------------------------------------------------------------
# `report` subcommand — runs candidates, brackets per session, density-gates,
# emits a single rich joined output.
# ---------------------------------------------------------------------------

DENSITY_HIGH = 0.20
DENSITY_MEDIUM = 0.08
DENSITY_LOW = 0.03
USER_DENSITY_DOMINANT = 0.20


# ---------------------------------------------------------------------------
# Pricing (lazy-loaded from aiusage's cache, PRICING_PATH)
# ---------------------------------------------------------------------------
# Cost is an API-retail estimate at list prices: what the tokens would cost
# when paid per call, useful for comparing topics. Prices come only from the
# LiteLLM list aiusage caches; topic-time has no rates of its own. A model the
# list does not price, or a missing list, leaves its cost unknown: the row is
# flagged `cost_unpriced` and renders as `?` (or `≥$X` when partly priced).

_PRICING_CACHE: dict | None = None
# Models seen with tokens but no price during the current run_report.
_UNPRICED_MODELS: set[str] = set()
# Same label tables as aiusage (aiusage/bin/aiusage) so both price a harness
# label alike. They point at other LiteLLM entries, never at rates.
_MODEL_ALIASES = {
    "gpt-5.3-codex-spark": "gpt-5.3-codex",
    "codex-auto-review": "gpt-5.5",
}
_MODEL_TIER_OVERRIDES = {
    "gpt-5.5-fast": ("gpt-5.5", "priority"),
}
_PRICING_PREFIXES = ("", "openai/", "anthropic/", "azure/", "openrouter/", "chatgpt/")
_RATE_KEYS = (
    "input_cost_per_token",
    "output_cost_per_token",
    "cache_creation_input_token_cost",
    "cache_creation_input_token_cost_above_1hr",
    "cache_read_input_token_cost",
)
# A model with no listed 1-hour cache write rate pays this times its input rate.
_ONE_HOUR_WRITE_INPUT_MULTIPLIER = 2.0


def _load_pricing() -> dict:
    """Load the cached LiteLLM list once. Returns {} when it is missing."""
    global _PRICING_CACHE
    if _PRICING_CACHE is not None:
        return _PRICING_CACHE
    _PRICING_CACHE = {}
    try:
        data = json.loads(PRICING_PATH.read_text())
    except (OSError, ValueError):
        return _PRICING_CACHE
    models = data.get("models") if isinstance(data, dict) else None
    if isinstance(models, dict):
        _PRICING_CACHE = models
    elif isinstance(data, dict) and all(isinstance(v, dict) for v in data.values()):
        _PRICING_CACHE = data
    return _PRICING_CACHE


def _has_nonzero_price(price: dict) -> bool:
    try:
        rates = [float(price[key]) for key in _RATE_KEYS if price.get(key) is not None]
    except (TypeError, ValueError, OverflowError):
        return False
    return any(rates) and all(math.isfinite(rate) and rate >= 0 for rate in rates)


def _resolve_price(name: str, *, copilot_fallback: bool = False) -> dict | None:
    """aiusage's lookup: tier override, then the name and its alias under
    each provider prefix; entries without real rates are skipped."""
    tier_override = _MODEL_TIER_OVERRIDES.get(name)
    if tier_override:
        base_name, tier = tier_override
        base = _resolve_price(base_name, copilot_fallback=copilot_fallback)
        if not base:
            return None
        suffix = f"_{tier}"
        entry = dict(base)
        for key, value in base.items():
            if key.endswith(suffix) and isinstance(value, (int, float)):
                entry[key[: -len(suffix)]] = value
        return entry if _has_nonzero_price(entry) else None
    pricing = _load_pricing()
    names = [name]
    if name in _MODEL_ALIASES:
        names.append(_MODEL_ALIASES[name])
    prefixes = ("github_copilot/",) if copilot_fallback else _PRICING_PREFIXES
    for candidate in names:
        for prefix in prefixes:
            entry = pricing.get(prefix + candidate)
            if isinstance(entry, dict) and _has_nonzero_price(entry):
                return entry
    return None


def _price_for_model(model: str) -> dict | None:
    """Return the per-token price dict for a model, or None when unpriced.

    A `provider/model` label falls back to its bare model name.
    """
    if not model:
        return None
    names = [model]
    if "/" in model:
        names.append(model.split("/", 1)[1])
    for name in names:
        entry = _resolve_price(name)
        if entry:
            return entry
    return None


def _token_count(tokens: dict) -> int:
    return sum(
        int(tokens.get(k, 0) or 0)
        for k in ("input", "output", "cache_creation", "cache_read")
    )


def _compute_cost_usd_raw(
    tokens: dict,
    models: list,
    provider: str | None = None,
    *,
    harness: str = "",
) -> float | None:
    """Price a token bundle; None when it has tokens but its model no price."""
    if not isinstance(tokens, dict) or _token_count(tokens) == 0:
        return 0.0
    model = models[-1] if models else ""
    lookup_model = f"{provider}/{model}" if provider and model else model
    p = _price_for_model(lookup_model)
    if p is None and model and lookup_model != model:
        p = _price_for_model(model)
    if p is None and model and harness == "copilot":
        p = _resolve_price(model.rsplit("/", 1)[-1], copilot_fallback=True)
    if p is None:
        _UNPRICED_MODELS.add(model or "(unknown model)")
        return None
    input_rate = float(p.get("input_cost_per_token") or 0)
    one_hour_rate = float(
        p.get("cache_creation_input_token_cost_above_1hr")
        or input_rate * _ONE_HOUR_WRITE_INPUT_MULTIPLIER
    )
    one_hour = tokens.get("cache_creation_1h", 0)
    return (
        tokens.get("input", 0) * input_rate
        + tokens.get("output", 0) * float(p.get("output_cost_per_token") or 0)
        + (tokens.get("cache_creation", 0) - one_hour)
        * float(p.get("cache_creation_input_token_cost") or 0)
        + one_hour * one_hour_rate
        + tokens.get("cache_read", 0) * float(p.get("cache_read_input_token_cost") or 0)
    )


def _compute_cost_usd(tokens: dict, models: list) -> tuple[float, bool]:
    """Return (priced cost rounded for presentation, whether any is unpriced)."""
    cost = _compute_cost_usd_raw(tokens, models)
    if cost is None:
        return 0.0, True
    return round(cost, 4), False


def _display_cost(cost: float, unpriced: bool) -> float:
    if unpriced:
        return float(
            Decimal(str(cost)).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
        )
    return round(cost, 4)


def _pricing_notice() -> str | None:
    """One line saying where prices were looked for when some are unknown."""
    if not _UNPRICED_MODELS:
        return None
    if not _load_pricing():
        return (
            f"⚠ prices unknown: no LiteLLM price list is cached at {PRICING_PATH}. "
            "Costs show as ?. Run `aiusage sync --refresh-pricing` to fetch it."
        )
    listed = ", ".join(sorted(_UNPRICED_MODELS))
    return (
        f"⚠ {len(_UNPRICED_MODELS)} model(s) unpriced in the LiteLLM list at "
        f"{PRICING_PATH}, shown as ?; totals marked ≥ leave them out: {listed}. "
        "`aiusage sync --refresh-pricing` refreshes the list."
    )


def _confidence(
    density: float,
    has_bracket: bool,
    dominant: bool = False,
    branch_attr: bool = False,
    min_density: float = DENSITY_LOW,
) -> str:
    if branch_attr:
        return "branch_attr"
    if dominant:
        return "dominant"
    if not has_bracket or density < min_density:
        return "incidental"
    if density >= DENSITY_HIGH:
        return "high"
    if density >= DENSITY_MEDIUM:
        return "medium"
    return "low"


def run_report(
    keywords: list[str],
    since_dt: datetime | None,
    cwd_match: str | None,
    density_threshold: float | None = None,
    user_density_threshold: float | None = None,
    jira: bool = False,
    human_cutoff_min: float | None = None,
    before_raw: str | None = None,
    workers: int = 1,
    search_cache: Path | None = None,
) -> dict:
    """Run candidates → bracket per session → density-gate → rich joined output.

    Jira is opt-in: every keyword is free text unless `jira` is true. Then
    ticket-shaped keys in `keywords` are expanded to their Jira subtasks
    BEFORE candidate matching, Jira metadata is fetched (batched search) for
    every ticket-shaped key in the resolved set, truncated worklog lists are
    backfilled via the `topic-time worklogs` subprocess, and a per-keyword
    breakdown is added. None of this affects the active-time math.
    """
    _UNPRICED_MODELS.clear()
    parent_by_child: dict[str, str] = {}
    if jira:
        keywords = expand_jira_parents(keywords, parent_by_child)
    keywords = _canonical_keywords(keywords)

    min_density = DENSITY_LOW if density_threshold is None else density_threshold
    user_min_density = (
        USER_DENSITY_DOMINANT
        if user_density_threshold is None
        else user_density_threshold
    )
    if human_cutoff_min is None:
        human_cutoff_min = human.HANDS_ON_CUTOFF_MIN
    event_cache: dict[tuple[str, str, str], list[Event]] = {}
    human_cache: dict[tuple[str, str, str], tuple[list[bool], list[int]]] = {}
    # An unmounted mirror can leave its mount point in place.
    try:
        hosts_before = sum(1 for _ in iter_host_dirs(ARCHIVE_ROOT))
    except (ArchiveSafetyError, OSError):
        hosts_before = None
    cands = run_candidates(
        keywords,
        since_dt,
        cwd_match,
        event_cache=event_cache,
        human_cache=human_cache,
        before_raw=before_raw,
        workers=workers,
        search_cache=search_cache,
    )
    kept_segments: list[human.Segment] = []

    per_session: list[dict] = []
    per_day_active_total: dict[str, int] = {}
    per_day_wall_total: dict[str, int] = {}
    per_day_claude_reported_total: dict[str, timedelta] = {}
    per_day_api_total: dict[str, int] = {}
    incidental_count = 0

    # Per-keyword breakdown needs Jira on and at least one ticket-shaped
    # keyword. Free-text topics omit the field entirely.
    has_ticket_keyword = jira and any(_TICKET_KEY_RE.match(k.lower()) for k in keywords)

    for c in cands:
        # Density uses parent-only text events (fallback to total for back-compat
        # with any future caller that doesn't emit the parent counter). Subagent
        # text contributes to match_count but not to the denominator — see the
        # candidate-walk comment for the rationale.
        text_events = max(c.get("parent_text_event_count", c["text_event_count"]), 1)
        density = c["match_count"] / text_events
        user_prompts = c.get("user_prompt_count", 0)
        user_density = (
            c.get("user_prompt_match_count", 0) / user_prompts if user_prompts else 0.0
        )
        branch_attr = bool(c.get("git_branch_match"))
        session_name_only = (
            c.get("harness") == "pi"
            and bool(c.get("hits"))
            and all(hit.get("where") == "session_name" for hit in c.get("hits", []))
        )

        first_ts = _parse_ts(c["first_match_ts"]) if c["first_match_ts"] else None
        last_ts = _parse_ts(c["last_match_ts"]) if c["last_match_ts"] else None

        # User-input density dominant: when the user keeps coming back to this
        # topic in their prompts, we extend the right bracket past last_match —
        # but only through the contiguous active window (stopping at the first
        # idle-drop gap), so a topic-focused opening followed by an idle break
        # and then unrelated sprawl doesn't get the sprawl credited.
        dominant_signal = (
            first_ts is not None
            and user_prompts > 0
            and user_density >= user_min_density
            and not session_name_only
        )

        # Load events for any session that might earn credit:
        #   - branch_attr (whole session counts)
        #   - dominant signal (extension past last_match needs events)
        #   - multi-match bracket
        #   - single-match where density would survive the gate (so we can
        #     extend the right bracket through a subagent tail or post-match
        #     agent work; without this, sessions like "one mention → 1h subagent"
        #     credit 0 minutes).
        has_multi_bracket = (
            first_ts is not None and last_ts is not None and last_ts > first_ts
        )
        events: list[Event] | None = None
        if (
            branch_attr
            or dominant_signal
            or (has_multi_bracket and not session_name_only)
            or (
                first_ts is not None
                and density >= min_density
                and not session_name_only
            )
        ):
            events = _candidate_events(c, event_cache)

        # Universal right-bracket extension: walk forward from last_match_ts
        # (or first_match_ts when they coincide) through the contiguous active
        # window — captures subagent tails and post-mention agent work that
        # follow on-topic prompts without further keyword hits. Stops at idle
        # breaks > IDLE_DROP_SEC, at assistant_text → user_prompt boundaries
        # and at decision waits (question answers, plan approvals).
        right_bracket_extended = False
        if events and last_ts is not None:
            anchor = last_ts
            extended = extend_active_window(events, anchor)
            if extended > anchor:
                last_ts = extended
                right_bracket_extended = True

        # Dominant tier requires the user_density signal AND a usable bracket
        # (either the extension fired, or the original multi-match bracket
        # already spans real time).
        dominant = False
        if dominant_signal and (right_bracket_extended or has_multi_bracket):
            dominant = True

        has_bracket = (
            first_ts is not None and last_ts is not None and last_ts > first_ts
        )

        # branch_attr is the highest-trust signal: a session whose own git
        # branch carries the topic keyword is on-topic by structural git
        # attribution, not text density. It bypasses every gate and credits
        # the whole session.
        conf = _confidence(
            density,
            has_bracket,
            dominant=dominant,
            branch_attr=branch_attr,
            min_density=min_density,
        )
        if session_name_only:
            conf = "incidental"

        # Session-scope totals (for the row's `session_totals` sub-object)
        # Computed iff we loaded events at all. For sessions we didn't load
        # (incidental + no usable bracket), fall back to candidate's whole-
        # session active_min and wall_min and leave claude_reported_min at 0
        # (no events → no clamping math possible).
        session_active_sec = active_seconds(events) if events else c["active_min"] * 60
        session_wall_sec = wall_seconds(events) if events else 0
        session_api_sec = api_seconds(events) if events else 0
        if events and len(events) >= 2:
            session_claude_sec = claude_reported_seconds(
                events, events[0][0], events[-1][0]
            )
        else:
            session_claude_sec = 0

        # Bracketed primary triple. The credit window depends on confidence:
        #   - branch_attr: whole session is on-topic (use all events; bracket
        #     bounds collapse to session window for clamping).
        #   - dominant / density-bucketed: the [first_ts, last_ts] window after
        #     dominant's optional right-extension.
        #   - incidental: 0 credit.
        bracketed_active_sec = 0
        bracketed_wall_sec = 0
        bracketed_claude_sec = 0
        bracketed_api_sec = 0
        # The human-time window: None (no credit), or bracket bounds where
        # None on both sides means the whole session.
        window: tuple[datetime | None, datetime | None] | None = None
        if conf == "branch_attr" and events:
            window = (None, None)
            bracketed_active_sec = session_active_sec
            bracketed_wall_sec = session_wall_sec
            bracketed_claude_sec = session_claude_sec
            bracketed_api_sec = session_api_sec
            for day, sec in per_day_gaps(events).items():
                per_day_active_total[day] = per_day_active_total.get(day, 0) + sec
            if len(events) >= 2:
                wall_day = events[0][0].date().isoformat()
                per_day_wall_total[wall_day] = (
                    per_day_wall_total.get(wall_day, 0) + session_wall_sec
                )
            for day, sec in per_day_claude_reported(
                events, events[0][0], events[-1][0]
            ).items():
                per_day_claude_reported_total[day] = per_day_claude_reported_total.get(
                    day, timedelta()
                ) + timedelta(seconds=sec)
            if len(events) >= 2:
                for day, sec in per_day_api(
                    events, events[0][0], events[-1][0]
                ).items():
                    per_day_api_total[day] = per_day_api_total.get(day, 0) + sec
        elif conf != "incidental" and has_bracket and events is not None:
            window = (first_ts, last_ts)
            bracketed_active_sec = active_seconds_bracketed(events, first_ts, last_ts)
            bracketed_wall_sec = int((last_ts - first_ts).total_seconds())
            # Pass the FULL events list (not bracket_events) to the
            # timing helpers so they can identify true predecessors and
            # clamp or exclude gaps at the bracket boundary.
            # Filtering happens inside the helpers.
            bracketed_claude_sec = claude_reported_seconds(events, first_ts, last_ts)
            bracketed_api_sec = api_seconds_bracketed(events, first_ts, last_ts)
            for day, sec in per_day_gaps_bracketed(events, first_ts, last_ts).items():
                per_day_active_total[day] = per_day_active_total.get(day, 0) + sec
            wall_day = first_ts.date().isoformat()
            per_day_wall_total[wall_day] = (
                per_day_wall_total.get(wall_day, 0) + bracketed_wall_sec
            )
            for day, sec in per_day_claude_reported(events, first_ts, last_ts).items():
                per_day_claude_reported_total[day] = per_day_claude_reported_total.get(
                    day, timedelta()
                ) + timedelta(seconds=sec)
            for day, sec in per_day_api(events, first_ts, last_ts).items():
                per_day_api_total[day] = per_day_api_total.get(day, 0) + sec

        if conf == "incidental":
            incidental_count += 1

        # Estimated human time inside the credited window: hands-on reading
        # and typing, plus supervised agent work (see topic_time/human.py).
        session_segments: list[human.Segment] = []
        if window is not None and events:
            human_flags, event_words = human_cache[_session_cache_key(c)]
            session_segments = [
                segment
                for segment in human.session_segments(
                    events,
                    human_flags,
                    _gap_seconds,
                    human_cutoff_min,
                    event_words,
                )
                if human.in_window(segment, *window)
            ]
            kept_segments.extend(session_segments)
        session_human = human.measure(human.usable(session_segments, human_cutoff_min))

        if c.get("cost_usd") is not None:
            cost_usd = c["cost_usd"]
            cost_unpriced = bool(c.get("cost_unpriced"))
        else:
            cost_usd, cost_unpriced = _compute_cost_usd(
                c.get("tokens", {}), [c.get("pricing_model") or ""]
            )
        per_session.append(
            {
                "sid": c["sid"],
                "harness": c.get("harness", "claude-code"),
                "host": c["host"],
                "cwd": c["cwd"],
                "started_at": c["started_at"],
                "ended_at": c["ended_at"],
                # Bracketed primary quad — the headline values
                "claude_reported_min": bracketed_claude_sec // 60,
                "active_min": bracketed_active_sec // 60,
                "api_min": bracketed_api_sec // 60,
                "wall_min": bracketed_wall_sec // 60,
                # Summed like the totals, so one session matches its total.
                "hands_on_min": sum(
                    human.floored_minutes(session_human.per_day_hands_on).values()
                ),
                "supervised_min": sum(
                    human.floored_minutes(session_human.per_day_supervised).values()
                ),
                # Whole-session figures for diagnostic comparison
                "session_totals": {
                    "claude_reported_min": session_claude_sec // 60,
                    "active_min": session_active_sec // 60,
                    "api_min": session_api_sec // 60,
                    "wall_min": session_wall_sec // 60
                    if events
                    else (c["wall_min"] if c.get("wall_min") is not None else None),
                },
                "event_count": c["event_count"],
                "text_event_count": c["text_event_count"],
                "match_count": c["match_count"],
                "density": round(density, 3),
                "user_prompt_count": user_prompts,
                "user_prompt_match_count": c.get("user_prompt_match_count", 0),
                "user_density": round(user_density, 3),
                "confidence": conf,
                "first_match_ts": c["first_match_ts"],
                "last_match_ts": c["last_match_ts"],
                "bracket_end_ts": _fmt_iso(last_ts) if last_ts else c["last_match_ts"],
                "right_bracket_extended": right_bracket_extended,
                "git_branches": c.get("git_branches", []),
                "git_branch_matches": c.get("git_branch_matches", []),
                "first_prompt": c["first_prompt"],
                "last_prompt": c["last_prompt"],
                "hits": c["hits"],
                "tokens": c.get(
                    "tokens",
                    {
                        "input": 0,
                        "output": 0,
                        "cache_creation": 0,
                        "cache_read": 0,
                    },
                ),
                "models": c.get("models", []),
                "providers": c.get("providers", []),
                "cost_usd": cost_usd,
                "cost_unpriced": cost_unpriced,
            }
        )

    # Per-day maps (minute-floored) — each view independent
    per_day_active = {d: sec // 60 for d, sec in sorted(per_day_active_total.items())}
    per_day_wall = {d: sec // 60 for d, sec in sorted(per_day_wall_total.items())}
    per_day_claude_reported_min = {
        d: duration // timedelta(minutes=1)
        for d, duration in sorted(per_day_claude_reported_total.items())
    }
    per_day_api_min = {d: sec // 60 for d, sec in sorted(per_day_api_total.items())}
    # Totals derived from per_day maps so sum(per_day_X.values()) == total_X
    total_active = sum(per_day_active.values())
    total_wall = sum(per_day_wall.values())
    total_claude_reported = sum(per_day_claude_reported_min.values())
    total_api = sum(per_day_api_min.values())

    per_session.sort(key=lambda r: (r["started_at"] or "", r["sid"]))
    human_total = human.measure(human.usable(kept_segments, human_cutoff_min))
    hands_on_total = human.measure(
        human.usable(human.hands_on_only(kept_segments), human_cutoff_min)
    )
    # Totals sum the floored per-day maps, like the other per_day_* fields;
    # hands-on is integrated alone, exactly as the sweep does.
    per_day_hands_on = human.floored_minutes(hands_on_total.per_day_hands_on)
    per_day_supervised = human.floored_minutes(human_total.per_day_supervised)
    # Token + cost rollup across KEPT sessions (incidentals contribute zero
    # bracketed credit, but their tokens were still spent — surface them only
    # in per-session rows, not the topic total).
    kept_for_tokens = [r for r in per_session if r["confidence"] != "incidental"]
    total_tokens = {
        "input": sum(r.get("tokens", {}).get("input", 0) for r in kept_for_tokens),
        "output": sum(r.get("tokens", {}).get("output", 0) for r in kept_for_tokens),
        "cache_creation": sum(
            r.get("tokens", {}).get("cache_creation", 0) for r in kept_for_tokens
        ),
        "cache_read": sum(
            r.get("tokens", {}).get("cache_read", 0) for r in kept_for_tokens
        ),
    }
    total_cost_unpriced = any(r.get("cost_unpriced") for r in kept_for_tokens)

    total_cost_usd = _display_cost(
        math.fsum(r["cost_usd"] for r in kept_for_tokens), total_cost_unpriced
    )

    out: dict = {
        "since": since_dt.date().isoformat() if since_dt else None,
        "before": before_raw,
        "total_claude_reported_min": total_claude_reported,
        "total_active_min": total_active,
        "total_api_min": total_api,
        "total_wall_min": total_wall,
        "total_tokens": total_tokens,
        "total_cost_usd": total_cost_usd,
        "total_cost_unpriced": total_cost_unpriced,
        "pricing_notice": _pricing_notice() if total_cost_unpriced else None,
        "per_day_claude_reported": per_day_claude_reported_min,
        "per_day_active": per_day_active,
        "per_day_api": per_day_api_min,
        "per_day_wall": per_day_wall,
        "per_session": per_session,
        # Estimated human time, every kept session on one timeline, so
        # parallel sessions count once and rows can sum to more than this.
        "human_cutoff_min": human_cutoff_min,
        "total_hands_on_min": sum(per_day_hands_on.values()),
        "total_supervised_min": sum(per_day_supervised.values()),
        "per_day_hands_on": per_day_hands_on,
        "per_day_supervised": per_day_supervised,
        "hands_on_by_cutoff_min": human.sweep(kept_segments, human_cutoff_min),
        "incidental_excluded": incidental_count,
        "kept": sum(1 for r in per_session if r["confidence"] != "incidental"),
    }

    # Jira metadata + inflated-session flags — additive context the
    # markdown renderer reads. `cmd_report` emits that renderer by default
    # and uses this same dict directly when `--json` is requested.
    jira_metadata: dict[str, dict] = {}
    ticket_keys_in_set = (
        [k for k in keywords if _is_ticket_shaped(k.upper())] if jira else []
    )
    if ticket_keys_in_set:
        try:
            server, login = _read_jira_config()
            token = _read_jira_token()
            auth_header = _jira_basic_auth_header(login, token)
        except JiraConfigError as e:
            print(
                f"topic-time: Jira metadata unavailable ({e})",
                file=sys.stderr,
            )
        else:
            try:
                jira_metadata = fetch_jira_metadata(
                    [k.upper() for k in ticket_keys_in_set],
                    server,
                    auth_header,
                )
            except (
                urllib.error.HTTPError,
                urllib.error.URLError,
                json.JSONDecodeError,
                TimeoutError,
            ) as e:
                print(
                    f"topic-time: Jira metadata fetch failed ({e}) — "
                    "rendering will show '—' for Jira columns",
                    file=sys.stderr,
                )
                jira_metadata = {}
        # Truncated-worklog auto-fallback
        truncated = [k for k, m in jira_metadata.items() if m.get("worklog_truncated")]
        if truncated:
            full = fetch_full_worklogs(truncated)
            for k, payload in (full or {}).items():
                if not isinstance(payload, dict) or "error" in payload:
                    continue
                jm = jira_metadata.get(k)
                if not jm:
                    continue
                full_entries: list[dict] = []
                for w in payload.get("worklogs", []) or []:
                    full_entries.append(
                        {
                            "started": w.get("started"),
                            "timeSpent": w.get("timeSpent"),
                            "timeSpentSeconds": w.get("timeSpentSeconds", 0),
                            "comment_text": w.get("comment_text") or w.get("comment"),
                        }
                    )
                jm["worklogs"] = full_entries
                jm["worklog_total"] = payload.get("total", len(full_entries))
                jm["worklog_truncated"] = False
    out["jira_metadata"] = jira_metadata
    out["inflated_sessions"] = compute_inflated_sessions(per_session)
    # Per-keyword breakdown is emitted only when the input has ≥1 ticket-shaped
    # keyword. One row per supplied keyword in CLI-supplied order. Time fields
    # are sums of contributing sessions' bracketed-primary values; a session
    # matching N keywords contributes to N rows.
    if has_ticket_keyword:
        # Only KEPT sessions contribute to per_keyword_breakdown — incidentals
        # have zero time fields, and counting them would inflate `sessions`
        # while contributing nothing to the time sums.
        kept_rows_by_session = {
            (r["host"], r.get("harness", "claude-code"), r["sid"]): r
            for r in per_session
            if r["confidence"] != "incidental"
        }
        # Precompute per-candidate keyword set for O(1) lookup
        cand_matched: list[tuple[dict, set[str]]] = [
            (c, set(c.get("matched_keywords", []))) for c in cands
        ]
        breakdown: list[dict] = []
        for keyword in keywords:
            kw_lower = keyword.lower()
            contributing_sessions: list[tuple[str, str, str]] = []
            sum_claude = sum_active = sum_api = sum_wall = 0
            kw_tokens = {
                "input": 0,
                "output": 0,
                "cache_creation": 0,
                "cache_read": 0,
            }
            kw_cost = 0.0
            kw_unpriced = False
            for c, matched in cand_matched:
                if kw_lower not in matched:
                    continue
                session_key = _session_cache_key(c)
                row = kept_rows_by_session.get(session_key)
                if row is None:
                    continue
                contributing_sessions.append(session_key)
                sum_claude += row["claude_reported_min"]
                sum_active += row["active_min"]
                sum_api += row["api_min"]
                sum_wall += row["wall_min"]
                t = row.get("tokens", {})
                kw_tokens["input"] += t.get("input", 0)
                kw_tokens["output"] += t.get("output", 0)
                kw_tokens["cache_creation"] += t.get("cache_creation", 0)
                kw_tokens["cache_read"] += t.get("cache_read", 0)
                kw_cost += row.get("cost_usd", 0)
                kw_unpriced = kw_unpriced or bool(row.get("cost_unpriced"))
            breakdown.append(
                {
                    "keyword": keyword,
                    "sessions": len(contributing_sessions),
                    "claude_reported_min": sum_claude,
                    "active_min": sum_active,
                    "api_min": sum_api,
                    "wall_min": sum_wall,
                    "tokens": kw_tokens,
                    "cost_usd": _display_cost(kw_cost, kw_unpriced),
                    "cost_unpriced": kw_unpriced,
                    "session_ids": [
                        sid for _host, _harness, sid in contributing_sessions
                    ],
                    "session_refs": [
                        {"host": host, "harness": harness, "sid": sid}
                        for host, harness, sid in contributing_sessions
                    ],
                }
            )
        out["per_keyword_breakdown"] = breakdown

        # Split unique totals by mentions. When a matched child belongs to a
        # matched parent, that child's mentions supersede the parent's.
        parent_by_child.update(
            {
                key.lower(): meta["parent"].lower()
                for key, meta in jira_metadata.items()
                if isinstance(meta.get("parent"), str)
            }
        )
        kw_index = {k.lower(): i for i, k in enumerate(keywords)}
        # Initialize per-keyword accumulators
        kw_active: list[float] = [0.0] * len(keywords)
        kw_claude: list[float] = [0.0] * len(keywords)
        kw_api: list[float] = [0.0] * len(keywords)
        kw_wall: list[float] = [0.0] * len(keywords)
        kw_cost: list[float] = [0.0] * len(keywords)
        kw_cost_unpriced: list[bool] = [False] * len(keywords)
        kw_sessions: list[float] = [0.0] * len(keywords)  # fractional
        kw_session_keys: list[list[tuple[str, str, str]]] = [[] for _ in keywords]
        kw_tokens_list: list[dict] = [
            {"input": 0.0, "output": 0.0, "cache_creation": 0.0, "cache_read": 0.0}
            for _ in keywords
        ]

        for c, matched in cand_matched:
            session_key = _session_cache_key(c)
            if session_key not in kept_rows_by_session:
                continue
            row = kept_rows_by_session[session_key]
            counts: dict[str, int] = c.get("matched_keyword_counts") or {}
            shadowed_parents = {parent_by_child.get(key) for key in matched}
            weighted_hits = [
                (kw_index[key], counts.get(key, 1))
                for key in matched
                if key in kw_index and key not in shadowed_parents
            ]
            if not weighted_hits:
                continue
            total = sum(count for _, count in weighted_hits) or 1
            targets = [(index, count / total) for index, count in weighted_hits]

            t = row.get("tokens", {})
            for idx, frac in targets:
                kw_active[idx] += row["active_min"] * frac
                kw_claude[idx] += row["claude_reported_min"] * frac
                kw_api[idx] += row["api_min"] * frac
                kw_wall[idx] += row["wall_min"] * frac
                kw_cost[idx] += row.get("cost_usd", 0) * frac
                if row.get("cost_unpriced"):
                    kw_cost_unpriced[idx] = True
                kw_sessions[idx] += frac
                kw_session_keys[idx].append(session_key)
                for tk in ("input", "output", "cache_creation", "cache_read"):
                    kw_tokens_list[idx][tk] += t.get(tk, 0) * frac

        # Largest-remainder integer allocation: floor each float share, then
        # hand out residual units (target_sum - Σ floors) to the keywords
        # with the largest fractional remainders. Preserves the invariant
        # Σ per_keyword[m] == Σ (per-session row).active_min exactly,
        # i.e. the split is conservative. NOTE: `total_active_min` in the
        # output is derived from `per_day_active` (per-day gap sums) and
        # can differ from Σ per-session active_min by a few minutes when
        # gaps straddle bracket boundaries — this allocation reconciles
        # against the per-session sum, not against `total_active_min`.
        # Other metrics (wall_min, tokens, cost) use simple rounding;
        # small drift there is below noise.
        matched_session_keys = {key for keys in kw_session_keys for key in keys}
        target_active = sum(
            kept_rows_by_session[key]["active_min"] for key in matched_session_keys
        )
        target_claude = sum(
            kept_rows_by_session[key]["claude_reported_min"]
            for key in matched_session_keys
        )
        target_api = sum(
            kept_rows_by_session[key]["api_min"] for key in matched_session_keys
        )

        def _largest_remainder(floats: list[float], target: int) -> list[int]:
            floors = [int(v) for v in floats]
            residual = target - sum(floors)
            if residual == 0:
                return floors
            # residual > 0 → distribute +1 to the largest fractional remainders.
            # residual < 0 → subtract 1 from the smallest fractional remainders
            # (closest to integer below — least lost by rounding down further).
            # The negative branch is defensive: FP non-associative summation of
            # `row[...] * frac` could in principle overshoot the integer target;
            # without this branch Σ floors > target would be returned silently.
            ascending = residual < 0
            remainders = sorted(
                ((v - int(v), i) for i, v in enumerate(floats)),
                key=lambda x: (x[0] if ascending else -x[0], x[1]),
            )
            step = -1 if ascending else 1
            for _, idx in remainders[: abs(residual)]:
                floors[idx] += step
            return floors

        active_int = _largest_remainder(kw_active, target_active)
        claude_int = _largest_remainder(kw_claude, target_claude)
        api_int = _largest_remainder(kw_api, target_api)

        unique_breakdown: list[dict] = []
        for i, keyword in enumerate(keywords):
            tk = {k: int(round(v)) for k, v in kw_tokens_list[i].items()}
            unique_breakdown.append(
                {
                    "keyword": keyword,
                    "sessions": round(kw_sessions[i], 2),
                    "claude_reported_min": claude_int[i],
                    "active_min": active_int[i],
                    "api_min": api_int[i],
                    "wall_min": int(round(kw_wall[i])),
                    "tokens": tk,
                    "cost_usd": kw_cost[i],
                    "cost_unpriced": kw_cost_unpriced[i],
                    "session_ids": [sid for _host, _harness, sid in kw_session_keys[i]],
                    "session_refs": [
                        {"host": host, "harness": harness, "sid": sid}
                        for host, harness, sid in kw_session_keys[i]
                    ],
                }
            )
        out["per_keyword_unique"] = unique_breakdown

        # Parent rollup for programmatic consumers that need one de-overlapped
        # row per requested Jira parent. It depends on Jira metadata because the
        # parent/subtask mapping is not recoverable from the archive alone. If
        # metadata is unavailable, omit the field rather than emitting misleading
        # subtask-keyed totals.
        if jira_metadata:
            keyword_set = set(keywords)
            parent_agg: dict[str, dict] = {}
            parent_order: list[str] = []
            for row in unique_breakdown:
                key = row["keyword"]
                meta = jira_metadata.get(key) or {}
                parent = meta.get("parent")
                group = parent if parent and parent in keyword_set else key
                if group not in parent_agg:
                    parent_agg[group] = {
                        "parent_key": group,
                        "claude_reported_min": 0,
                        "active_min": 0,
                        "api_min": 0,
                        "wall_min": 0,
                        "cost_usd": 0.0,
                        "cost_unpriced": False,
                    }
                    parent_order.append(group)
                agg = parent_agg[group]
                agg["claude_reported_min"] += row["claude_reported_min"]
                agg["active_min"] += row["active_min"]
                agg["api_min"] += row["api_min"]
                agg["wall_min"] += row["wall_min"]
                agg["cost_usd"] += row["cost_usd"]
                agg["cost_unpriced"] = agg["cost_unpriced"] or row["cost_unpriced"]
            for group in parent_order:
                agg = parent_agg[group]
                agg["cost_usd"] = _display_cost(agg["cost_usd"], agg["cost_unpriced"])
            out["per_parent_unique"] = [parent_agg[group] for group in parent_order]
        for row in unique_breakdown:
            row["cost_usd"] = _display_cost(row["cost_usd"], row["cost_unpriced"])
    for row in per_session:
        row["cost_usd"] = _display_cost(row["cost_usd"], row["cost_unpriced"])
    # A mirror may go offline between the session scan and this final lookup.
    try:
        out["archive_hosts"] = host_syncs(ARCHIVE_ROOT)
        if (
            hosts_before is None
            or len(out["archive_hosts"]) < hosts_before
            or not ARCHIVE_ROOT.is_dir()
        ):
            out["archive_coverage_unavailable"] = True
    except (ArchiveSafetyError, OSError):
        out["archive_hosts"] = []
        out["archive_coverage_unavailable"] = True
    return out


from topic_time.render import render_markdown  # noqa: E402,F401


# ---------------------------------------------------------------------------
# `time` subcommand
# ---------------------------------------------------------------------------


def run_time(sids: list[str]) -> dict:
    per_session: list[dict] = []
    missing: list[str] = []
    per_day_total: dict[str, int] = {}
    per_day_api_total: dict[str, int] = {}
    descriptors_by_sid: dict[str, list[SessionDescriptor]] = {}
    for descriptor in _discover_descriptors():
        descriptors_by_sid.setdefault(descriptor.sid, []).append(descriptor)

    for sid in dict.fromkeys(sids):
        descriptors = descriptors_by_sid.get(sid, [])
        previous_count = len(per_session)
        for descriptor in sorted(descriptors, key=lambda s: (s.host, s.harness)):
            session = _parse_descriptor(descriptor)
            if session is None:
                continue
            events = _event_tuples(session)
            active_min = active_seconds(events) // 60
            api_min = api_seconds(events) // 60
            for day, sec in per_day_gaps(events).items():
                per_day_total[day] = per_day_total.get(day, 0) + sec
            if events and len(events) >= 2:
                for day, sec in per_day_api(
                    events, events[0][0], events[-1][0]
                ).items():
                    per_day_api_total[day] = per_day_api_total.get(day, 0) + sec
            started_at = (
                _fmt_iso(events[0][0]) if events else fmt_iso(session.header_ts)
            )
            ended_at = _fmt_iso(events[-1][0]) if events else fmt_iso(session.header_ts)
            per_session.append(
                {
                    "sid": sid,
                    "harness": session.harness,
                    "host": session.host,
                    "active_min": active_min,
                    "api_min": api_min,
                    "wall_min": _wall_min(started_at, ended_at),
                }
            )

        if len(per_session) == previous_count:
            missing.append(sid)

    per_day_minutes = {d: sec // 60 for d, sec in sorted(per_day_total.items())}
    per_day_api_minutes = {d: sec // 60 for d, sec in sorted(per_day_api_total.items())}
    return {
        "total_active_min": sum(per_day_minutes.values()),
        "total_api_min": sum(per_day_api_minutes.values()),
        "per_day": per_day_minutes,
        "per_day_api": per_day_api_minutes,
        "per_session": per_session,
        "missing": missing,
    }


# ---------------------------------------------------------------------------
# `show` subcommand
# ---------------------------------------------------------------------------


def run_show(
    sid: str,
    sample: int,
    host_filter: str | None = None,
    harness_filter: str | None = None,
) -> dict:
    descriptors = [
        descriptor
        for descriptor in _discover_descriptors(harness_filter)
        if descriptor.sid == sid
        and (host_filter is None or descriptor.host == host_filter)
        and (harness_filter is None or descriptor.harness == harness_filter)
    ]
    if not descriptors:
        return {
            "sid": sid,
            "host": None,
            "harness": None,
            "cwd": None,
            "started_at": None,
            "ended_at": None,
            "active_min": 0,
            "wall_min": None,
            "samples": [],
            "missing": True,
        }
    refs = sorted({(descriptor.host, descriptor.harness) for descriptor in descriptors})
    if len(refs) > 1:
        hosts = sorted({host for host, _harness in refs})
        matches = (
            hosts
            if len(hosts) == len(refs)
            else [f"{host}/{harness}" for host, harness in refs]
        )
        return {"sid": sid, "ambiguous": True, "matches": matches}

    session = _parse_descriptor(descriptors[0])
    if session is None:
        return {
            "sid": sid,
            "host": None,
            "harness": None,
            "cwd": None,
            "started_at": None,
            "ended_at": None,
            "active_min": 0,
            "wall_min": None,
            "samples": [],
            "missing": True,
        }
    events = _event_tuples(session)
    prompts: list[tuple[datetime, str]] = []
    for event in session.events:
        # The main agent, not the person, writes a subagent's prompts.
        if event.ts is None or not event.parent_scope:
            continue
        for surface in event.text_surfaces:
            if (
                isinstance(surface, TextSurface)
                and surface.where == "prompt"
                and surface.text
            ):
                prompts.append((event.ts, surface.text))
    prompts.sort(key=lambda item: item[0])
    count = len(prompts)
    if count <= sample:
        picks = list(prompts)
    elif sample == 1:
        picks = [prompts[-1]]
    else:
        picks = [prompts[round(i * (count - 1) / (sample - 1))] for i in range(sample)]

    meta = _sessions_db_meta(
        load_sessions_db_index(), session.host, session.harness, session.sid
    )
    started_at = (meta or {}).get("started_at") or (
        _fmt_iso(events[0][0]) if events else fmt_iso(session.header_ts)
    )
    ended_at = _ended_at(meta, events, session.header_ts)
    return {
        "sid": sid,
        "harness": session.harness,
        "host": session.host,
        "cwd": (session.cwd or _metadata_cwd(meta))
        if session.harness != "claude-code"
        else (session.cwd or _cwd_from_metadata(meta, session.cwd_slug)),
        "started_at": started_at,
        "ended_at": ended_at,
        "active_min": active_seconds(events) // 60,
        "wall_min": _wall_min(started_at, ended_at),
        "samples": [{"ts": _fmt_iso(ts), "text": text} for ts, text in picks],
    }
