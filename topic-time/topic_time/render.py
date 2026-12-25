"""Markdown rendering for topic-time reports."""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN

from .adapters.model import parse_ts as _parse_ts
from .human import cutoff_key
from session_archive_layout import iter_host_dirs, open_jsonl_binary, require_safe_file

INFLATED_WALL_MIN = 2880


def _runtime_report_module():
    return sys.modules.get("report")


def _archive_root():
    mod = _runtime_report_module()
    return getattr(mod, "ARCHIVE_ROOT", None)


# ---------------------------------------------------------------------------
# Markdown render layer
#
# Project-agnostic: no locale- or organisation-specific patterns, no
# hardcoded project key prefixes, no language-specific status mapping.
# Grouping comes from Jira's own `parent` field; Status renders verbatim
# from Jira's `status.name`. The render layer reads the JSON the rest of
# `run_report` produces and emits ready-to-paste markdown.
# ---------------------------------------------------------------------------


# Render-layer named constants
_SUBTASK_TITLE_MAX = 30  # max chars of Jira summary after the key in the Subtask cell
_OTHER_LABEL = "Other"  # group label for keys whose parent isn't in the resolved set

# Sentinel marking a horizontal rule between body sections in _ascii_table.
_RULE = object()


def _clean_cell(s: str) -> str:
    """Collapse all whitespace (tabs, newlines, runs of spaces) to single
    spaces so a value never breaks the box-table layout."""
    if not s:
        return ""
    return re.sub(r"\s+", " ", s).strip()


def _cell_width(value: str) -> int:
    width = 0
    previous = ""
    for char in value:
        category = unicodedata.category(char)
        # An emoji after a zero-width joiner, or a skin tone after an emoji,
        # is drawn as part of the glyph before it.
        joined = (previous == "\u200d" and category == "So") or (
            "\U0001f3fb" <= char <= "\U0001f3ff"
            and previous
            and unicodedata.category(previous) == "So"
        )
        if not joined and category not in {"Mn", "Me", "Cf"}:
            width += 2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1
        previous = char
    return width


def _ascii_table(
    headers: list[str],
    rows: list,
    aligns: list[str] | None = None,
) -> str:
    """Render an aligned Unicode box-drawing table, legible as raw text.

    `rows` is a list where each element is either a `list[str]` (a data row)
    or the `_RULE` sentinel (draws a ├─┼─┤ separator). `aligns` is a
    per-column "left"/"right" list (defaults to all-left). Column widths are
    computed from the widest cell so the output aligns in any terminal —
    no markdown renderer required.
    """
    ncols = len(headers)
    aligns = aligns or ["left"] * ncols
    widths = [_cell_width(h) for h in headers]
    for r in rows:
        if r is _RULE:
            continue
        for i in range(ncols):
            widths[i] = max(widths[i], _cell_width(str(r[i])))

    def _fmt(cells: list) -> str:
        out = []
        for i in range(ncols):
            s = str(cells[i])
            padding = " " * (widths[i] - _cell_width(s))
            out.append(padding + s if aligns[i] == "right" else s + padding)
        return "│ " + " │ ".join(out) + " │"

    def _rule(left: str, mid: str, right: str) -> str:
        return left + mid.join("─" * (w + 2) for w in widths) + right

    lines = [_rule("┌", "┬", "┐"), _fmt(headers), _rule("├", "┼", "┤")]
    for r in rows:
        lines.append(_rule("├", "┼", "┤") if r is _RULE else _fmt(r))
    lines.append(_rule("└", "┴", "┘"))
    return "\n".join(lines)


def _subtask_label(key: str, summary: str, key_width: int) -> str:
    """`<key padded> <title truncated>` — fixed-shape so the title always
    starts at the same offset and the column width stays bounded."""
    title = _clean_cell(summary)
    if len(title) > _SUBTASK_TITLE_MAX:
        title = title[: _SUBTASK_TITLE_MAX - 1] + "…"
    return f"{key.ljust(key_width)} {title}".rstrip()


def _worklog_bounds(report: dict) -> tuple[str, str] | None:
    """The requested period as inclusive dates, or None when it is open.

    Hours logged before or after the assistant worked on the topic, such as
    meetings, count too.
    """
    since = report.get("since")
    before = report.get("before")
    if not (since or before):
        return None
    upper = date.max.isoformat()
    if before:
        boundary = date.fromisoformat(before)
        upper = (
            (boundary - timedelta(days=1)).isoformat() if boundary > date.min else ""
        )
    return since or "", upper


def _logged_seconds_for_key(report: dict, key: str) -> int:
    meta = (report.get("jira_metadata") or {}).get(key) or {}
    bounds = _worklog_bounds(report)
    worklogs = meta.get("worklogs") or []
    if worklogs:
        total = 0
        for item in worklogs:
            started = (item or {}).get("started") or ""
            day = started[:10] if started else ""
            if not day:
                continue
            if bounds and not (bounds[0] <= day <= bounds[1]):
                continue
            total += int((item or {}).get("timeSpentSeconds") or 0)
        return total
    return 0 if bounds else int(meta.get("timeSpentSeconds", 0) or 0)


def _topic_logged_min(report: dict, keys: list[str]) -> int:
    """Sum Jira-side logged minutes for the resolved keyword set.

    Every worklog dated within `--since` and `--before` counts, including days
    on which the assistant did nothing.
    """
    total_s = sum(_logged_seconds_for_key(report, k) for k in keys)
    return total_s // 60 if total_s else 0


_LEGEND_BLOCK = (
    "Legend:\n"
    "  Assistant(A) / A — Agent active time (headline). Sum of credited\n"
    "    inter-event gaps: model generation, tool execution (Bash / fetch /\n"
    "    subagent), and post-tool model continuation. Drops user-reads-and-\n"
    "    types, question and plan-approval waits, and idle stretches > 75s\n"
    "    with no tool_result. Tool spans count in full at any length;\n"
    "    model-thinking after a tool/prompt counts up to 300s.\n"
    "  API / P — Per-call API wall time. Sum of (assistant_ts − prev_ts) for\n"
    "    every assistant event whose predecessor is a request boundary\n"
    "    (user_prompt or tool_result); per-call gaps > 300s are dropped.\n"
    "    Strict subset of A: counts only time the assistant API was generating;\n"
    "    excludes tool/subagent runtime. A − API ≈ tool runtime.\n"
    "  R (reported) — Sum of assistant self-timed durations\n"
    "    (tool_result.totalDurationMs, hook durations, compaction) clamped\n"
    "    to the bracket window and the active-math idle-drop rule.\n"
    "  W (wall) — Raw bracket-elapsed time, no drops. W − A is idle / pause.\n"
    "  User — Human time logged to the subtask (Tempo / Jira native worklog)\n"
    "    in the requested period, with or without assistant activity that day;\n"
    '    unlike "Your time" below, it is what you logged, not inferred.\n'
    "  Hands-on — Estimated time you spent reading and typing: the gap from\n"
    "    the agent's latest event to your next prompt or answer. A gap\n"
    "    longer than the cutoff (--human-cutoff) and than twice the time\n"
    "    to read the agent's last reply (238 wpm) and type your input (52 wpm)\n"
    "    is time away, and earns only that reading-and-typing time.\n"
    "  Supervised — Estimated time you watched the agent work: its active\n"
    "    time in the 30 min before you reacted to it stopping (messages\n"
    "    sent mid-run do not count), 100% if you reacted within\n"
    "    30s of its last event (after reading it and typing your reply),\n"
    "    50% within 5 min, else 0 (and 0 past the cutoff); silent\n"
    "    stretches longer than the cutoff are left out.\n"
    "  Your time — Hands-on + Supervised for all kept sessions on one\n"
    "    timeline, so overlapping sessions count once and rows can add up\n"
    "    to more than the total. Both are inferred from log timestamps, not\n"
    "    measured or calibrated, and miss editor, browser and meeting time.\n"
    '    "Hands-on by cutoff" repeats the hands-on total at other cutoffs\n'
    "    to show how much it depends on that choice; * marks the one used.\n"
    "  API$ — Retail dollar cost across the keyword's contributing sessions\n"
    "    (cache-read tokens typically dominate; relative-comparison figure).\n"
    "    Prices come from aiusage's cached LiteLLM list: ? means no price is\n"
    "    known, and ≥$X is a total that leaves unpriced models out.\n"
    "\n"
    "Assistant(A) excludes your reading and typing (that is Hands-on).\n"
    "Multi-day sessions with heavy subagent use can inflate A above\n"
    "attended time (flagged in the ⚠ block when wall ≥ 2 days AND\n"
    'active > 6h). Neither A nor "Your time" covers work done outside\n'
    "the agent sessions."
)


def _fmt_duration_min(n: int | None, *, zero_blank: bool = False) -> str:
    """`H:MMh` for ≥60min, `Nm` for <60min and >0, `0:00h` or blank for zero.

    `zero_blank=True` is used for cadence cells (don't pollute the grid with
    `0:00h` noise). The default (for totals) keeps zeros visible.
    """
    if n is None:
        return "—"
    if n <= 0:
        return "" if zero_blank else "0:00h"
    if n < 60:
        return f"{n}m"
    h, m = divmod(int(n), 60)
    return f"{h}:{m:02d}h"


def _fmt_wall_min(n: int | None) -> str:
    """Days-and-hours rendering for the inflated-session ⚠ block."""
    if n is None:
        return "—"
    if n >= INFLATED_WALL_MIN:
        days, rem = divmod(int(n), 60 * 24)
        hours = rem // 60
        return f"{days}d {hours}h"
    return _fmt_duration_min(n)


def _fmt_currency(usd: float | int | None, unpriced: bool = False) -> str:
    """Format a cost; `unpriced` marks a sum that leaves out models with no
    price (`?` when nothing is priced, `≥$X` otherwise), as aiusage does."""
    if usd is None:
        return "?" if unpriced else "—"
    try:
        v = float(usd)
    except (TypeError, ValueError):
        return "—"
    if unpriced and v <= 0:
        return "?"
    if unpriced:
        amount = Decimal(str(v))
        if v < 0.01:
            return f"≥${amount}"
        quantum = Decimal("0.01") if v < 10 else Decimal("1")
        return f"≥${amount.quantize(quantum, rounding=ROUND_DOWN)}"
    if v == 0:
        return "$0.00"
    if v < 10:
        return f"${v:.2f}"
    # Bankers' rounding via Python's built-in round() — half-to-even.
    return f"${int(round(v))}"


def _status_or_dash(v) -> str:
    return v if v else "—"


def _resolved_keys(report: dict) -> list[str]:
    """The full keyword set the report covered, in stable order.

    Pulls from per_keyword_unique (the post-split, deduped view). Both
    per_keyword_unique and per_keyword_breakdown are populated together
    under the same `has_ticket_keyword` gate in run_report, so a single
    lookup is sufficient.
    """
    pku = report.get("per_keyword_unique") or []
    return [r["keyword"] for r in pku]


def _group_rows_by_parent(
    keywords: list[str], jira_metadata: dict
) -> list[tuple[str | None, list[str]]]:
    """Return [(group_label, [member_keys])] in render order.

    Rules:
      - A key K's group is `jira_metadata[K].parent` IF that parent is also
        in the keyword set; otherwise `None` (the trailing "Other" group).
      - When the parent IS in the keyword set, the parent's own row leads
        its children.
      - Groups sorted by parent key alphabetic; "Other" last.
      - Members within a group sorted by key.
    """
    in_set = set(keywords)
    groups: dict[str | None, list[str]] = {}
    parents_in_set: set[str] = set()
    for k in keywords:
        meta = jira_metadata.get(k) if jira_metadata else None
        parent = meta.get("parent") if meta else None
        if parent and parent in in_set:
            groups.setdefault(parent, []).append(k)
            parents_in_set.add(parent)
        else:
            # Could be the parent itself (a key that is itself a parent
            # of some children in the set) — handled below.
            groups.setdefault(None, []).append(k)
    # Pull each parent out of "Other" if it has children in the set and is
    # itself in the keyword set: the parent becomes the group label and
    # appears as the first row of its own group.
    other = groups.get(None, [])
    new_other: list[str] = []
    for k in other:
        if k in parents_in_set:
            # Prepend the parent's own row at the front of its group.
            groups[k] = [k] + groups.get(k, [])
        else:
            new_other.append(k)
    if new_other:
        groups[None] = new_other
    else:
        groups.pop(None, None)
    # Order: parent groups alphabetic, then None ("Other") last.
    ordered: list[tuple[str | None, list[str]]] = []
    for parent in sorted(k for k in groups.keys() if k is not None):
        members = sorted(set(groups[parent]))
        # Parent row first; then children sorted alphabetically.
        if parent in members:
            children = [m for m in sorted(members) if m != parent]
            ordered.append((parent, [parent] + children))
        else:
            ordered.append((parent, sorted(members)))
    if None in groups:
        ordered.append((None, sorted(set(groups[None]))))
    return ordered


def _render_header_line(report: dict) -> str:
    jm = report.get("jira_metadata") or {}
    keys = _resolved_keys(report)
    parent_keys = [
        k
        for k in keys
        if jm.get(k) and not (jm[k].get("parent") and jm[k]["parent"] in keys)
    ]
    if not jm:
        return ""
    if not parent_keys:
        # All keys are subtasks of a parent not in the set; fall back to all
        # resolved keys.
        parent_keys = keys
    issuetypes = {
        jm[k].get("issuetype")
        for k in parent_keys
        if jm.get(k) and jm[k].get("issuetype")
    }
    if len(issuetypes) == 1:
        type_token = issuetypes.pop()
    else:
        type_token = "Topic"
    statuses = sorted(
        {jm[k].get("status") for k in keys if jm.get(k) and jm[k].get("status")}
    )
    status_token = ", ".join(statuses) if statuses else "—"
    return f"{'/'.join(parent_keys)} · {type_token} · {status_token}"


def _render_window_line(report: dict) -> str:
    pda = report.get("per_day_active") or {}
    days = sorted(pda.keys()) if isinstance(pda, dict) else []
    if not days:
        return (
            f"Window: (no kept days) · {report.get('kept', 0)} sessions kept "
            f"({report.get('incidental_excluded', 0)} incidental excluded) · "
            "mention-proportional attribution"
        )
    return (
        f"Window: {days[0]} → {days[-1]} · {report.get('kept', 0)} sessions kept "
        f"({report.get('incidental_excluded', 0)} incidental excluded) · "
        "mention-proportional attribution"
    )


def _render_subtask_table(report: dict) -> str:
    keys = _resolved_keys(report)
    if not keys:
        return ""
    jm = report.get("jira_metadata") or {}
    pku = {r["keyword"]: r for r in (report.get("per_keyword_unique") or [])}
    groups = _group_rows_by_parent(keys, jm)
    # Pad keys to a common width so titles line up across all rows.
    all_member_keys = [k for _, members in groups for k in members]
    key_width = max((len(k) for k in all_member_keys), default=0)

    headers = ["Subtask", "Status", "User", "Assistant(A)", "API", "API$"]
    aligns = ["left", "left", "right", "right", "right", "right"]
    body: list = []
    first_group = True
    for parent_label, members in groups:
        if not first_group:
            body.append(_RULE)
        first_group = False
        if parent_label is None:
            body.append([_OTHER_LABEL, "", "", "", "", ""])
        for k in members:
            meta = jm.get(k) or {}
            row = pku.get(k) or {}
            logged_s = _logged_seconds_for_key(report, k)
            logged_min = logged_s // 60 if logged_s else None
            body.append(
                [
                    _subtask_label(k, meta.get("summary") or "", key_width),
                    _status_or_dash(meta.get("status")),
                    _fmt_duration_min(logged_min) if logged_min else "—",
                    _fmt_duration_min(row.get("active_min")),
                    _fmt_duration_min(row.get("api_min")),
                    _fmt_currency(row.get("cost_usd"), row.get("cost_unpriced", False)),
                ]
            )
    total_logged_min = _topic_logged_min(report, keys) or None
    body.append(_RULE)
    body.append(
        [
            "Total (in-window)",
            "",
            _fmt_duration_min(total_logged_min) if total_logged_min else "—",
            _fmt_duration_min(report.get("total_active_min", 0)),
            _fmt_duration_min(report.get("total_api_min", 0)),
            _fmt_currency(
                report.get("total_cost_usd", 0),
                report.get("total_cost_unpriced", False),
            ),
        ]
    )
    return _ascii_table(headers, body, aligns)


def _render_session_table(report: dict) -> str:
    """Fallback table for free-text topics: per-kept-session rows.

    Triggered when `per_keyword_unique` is empty (no ticket-shaped keys
    in the input) but kept sessions exist. Gives the user a useful
    breakdown instead of a sparse window + coverage + legend layout.

    Columns: Session | Host | [Harness] | Hands-on | Supervised |
    Assistant(A) | API | API$ | Confidence
    """
    per_session = report.get("per_session") or []
    kept = [r for r in per_session if r.get("confidence") != "incidental"]
    if not kept:
        return ""
    # Order by active_min desc — most-on-topic sessions surface first.
    kept = sorted(kept, key=lambda r: -(r.get("active_min") or 0))
    harnesses = {r.get("harness") for r in kept if r.get("harness")}
    show_harness = len(harnesses) > 1
    headers = ["Session", "Host"]
    aligns = ["left", "left"]
    if show_harness:
        headers.append("Harness")
        aligns.append("left")
    headers.extend(
        ["Hands-on", "Supervised", "Assistant(A)", "API", "API$", "Confidence"]
    )
    aligns.extend(["right", "right", "right", "right", "right", "left"])
    body: list = []
    for r in kept:
        row = [
            r.get("sid") or "",  # whole, as `show` and `time` need it
            r.get("host") or "?",
        ]
        if show_harness:
            row.append(r.get("harness") or "?")
        row.extend(
            [
                _fmt_duration_min(r.get("hands_on_min") or 0),
                _fmt_duration_min(r.get("supervised_min") or 0),
                _fmt_duration_min(r.get("active_min") or 0),
                _fmt_duration_min(r.get("api_min") or 0),
                _fmt_currency(r.get("cost_usd") or 0, r.get("cost_unpriced", False)),
                r.get("confidence") or "—",
            ]
        )
        body.append(row)
    # Source the Total row from the report-level aggregates (same as
    # _render_subtask_table) so it reconciles with the AI-coverage line
    # rendered just below — NOT from a per-session re-sum, which floors
    # each session independently and drifts by a few minutes.
    body.append(_RULE)
    total_row = ["Total (in-window)", ""]
    if show_harness:
        total_row.append("")
    total_row.extend(
        [
            _fmt_duration_min(report.get("total_hands_on_min", 0)),
            _fmt_duration_min(report.get("total_supervised_min", 0)),
            _fmt_duration_min(report.get("total_active_min", 0)),
            _fmt_duration_min(report.get("total_api_min", 0)),
            _fmt_currency(
                report.get("total_cost_usd", 0),
                report.get("total_cost_unpriced", False),
            ),
            "",
        ]
    )
    body.append(total_row)
    return _ascii_table(headers, body, aligns)


def _render_source_line(report: dict) -> str:
    rows = [
        row
        for row in (report.get("per_session") or [])
        if row.get("confidence") != "incidental"
    ]
    counts: dict[str, int] = {}
    for row in rows:
        harness = row.get("harness") or "unknown"
        counts[harness] = counts.get(harness, 0) + 1
    if len(counts) <= 1:
        return ""
    parts = ", ".join(f"{h}:{counts[h]}" for h in sorted(counts))
    return f"Sources: {parts}"


def _render_human_line(report: dict) -> str:
    if "total_hands_on_min" not in report or not report.get("kept"):
        return ""
    hands = report.get("total_hands_on_min") or 0
    supervised = report.get("total_supervised_min") or 0
    line = (
        f"Your time (uncalibrated estimate): hands-on {_fmt_duration_min(hands)} + "
        f"supervised {_fmt_duration_min(supervised)} = "
        f"{_fmt_duration_min(hands + supervised)}"
    )
    by_cutoff = report.get("hands_on_by_cutoff_min") or {}
    if by_cutoff:
        cutoff = report.get("human_cutoff_min")
        used = cutoff_key(cutoff) if cutoff is not None else None
        cells = " · ".join(
            f"≤{key} min{'*' if key == used else ''}: "
            f"{_fmt_duration_min(by_cutoff[key])}"
            for key in by_cutoff
        )
        line += f"\nHands-on by cutoff: {cells} (set with --human-cutoff)"
    return line


def _render_coverage_line(report: dict) -> str:
    keys = _resolved_keys(report)
    total_logged_min = _topic_logged_min(report, keys)
    active = report.get("total_active_min", 0) or 0
    api = report.get("total_api_min", 0) or 0
    ratio_str = f"{(active / total_logged_min):.1f}×" if total_logged_min > 0 else "n/a"
    api_pct = round(100 * api / active) if active > 0 else 0
    line1 = (
        f"AI coverage: {_fmt_duration_min(active)} on "
        f"{_fmt_duration_min(total_logged_min) if total_logged_min else '—'} "
        f"= {ratio_str}"
    )
    line2 = (
        f"API / Assistant(A) = {api_pct}% · API$ is typically dominated by "
        "cache-read tokens."
    )
    return f"{line1}\n{line2}"


def _render_cadence_table(report: dict) -> str:
    jm = report.get("jira_metadata") or {}
    pda = report.get("per_day_active") or {}
    # Collect the requested period's worklog dates per key
    bounds = _worklog_bounds(report)
    worklog_days_by_key: dict[str, dict[str, int]] = {}
    all_worklog_days: set[str] = set()
    for k, meta in jm.items():
        for w in (meta or {}).get("worklogs") or []:
            started = (w or {}).get("started") or ""
            day = started[:10] if started else ""
            secs = (w or {}).get("timeSpentSeconds") or 0
            if not day or not secs:
                continue
            if bounds and not (bounds[0] <= day <= bounds[1]):
                continue
            worklog_days_by_key.setdefault(k, {}).setdefault(day, 0)
            worklog_days_by_key[k][day] += secs
            all_worklog_days.add(day)
    if not all_worklog_days:
        return ""
    # Window = UNION of per_day_active days and worklog days
    active_days = set(pda.keys()) if isinstance(pda, dict) else set()
    all_days = sorted(active_days | all_worklog_days)
    if len(all_days) < 2:
        return ""
    # Subtask columns: keys with ≥1 in-window worklog, parent-then-key ordered
    keys_with_worklog = sorted(worklog_days_by_key.keys())
    if not keys_with_worklog:
        return ""

    # Order by parent-key then key
    def _order(k: str) -> tuple:
        parent = (jm.get(k) or {}).get("parent") or k
        return (parent, k)

    keys_with_worklog.sort(key=_order)
    headers = ["Date"] + keys_with_worklog + ["Total", "Assistant(A)"]
    aligns = ["left"] + ["right"] * (len(keys_with_worklog) + 2)
    body: list = []
    col_totals_s: dict[str, int] = {k: 0 for k in keys_with_worklog}
    total_all_s = 0
    total_active_min = 0
    for day in all_days:
        day_cells: list[str] = []
        day_total_s = 0
        for k in keys_with_worklog:
            secs = worklog_days_by_key.get(k, {}).get(day, 0)
            day_total_s += secs
            col_totals_s[k] += secs
            day_cells.append(
                _fmt_duration_min(secs // 60, zero_blank=True) if secs else ""
            )
        total_all_s += day_total_s
        active_min = pda.get(day, 0) if isinstance(pda, dict) else 0
        total_active_min += active_min
        body.append(
            [day]
            + day_cells
            + [
                _fmt_duration_min(day_total_s // 60, zero_blank=True)
                if day_total_s
                else "",
                _fmt_duration_min(active_min, zero_blank=True) if active_min else "",
            ]
        )
    body.append(_RULE)
    body.append(
        ["Total"]
        + [_fmt_duration_min(col_totals_s[k] // 60) for k in keys_with_worklog]
        + [
            _fmt_duration_min(total_all_s // 60),
            _fmt_duration_min(total_active_min),
        ]
    )
    return "Daily cadence (in-window worklogs + assistant active):\n\n" + _ascii_table(
        headers, body, aligns
    )


def _render_inflated_warnings(report: dict) -> str:
    flagged = report.get("inflated_sessions") or []
    if not flagged:
        return ""
    lines = [
        "⚠️ Inflated sessions (Assistant(A) ≫ human-attention time, multi-day subagent waits):"
    ]
    for s in flagged:
        sid = (s.get("session_id") or "")[:8]
        host = s.get("host") or "?"
        a = _fmt_duration_min(s.get("active_min"))
        w = _fmt_wall_min(s.get("wall_min"))
        branches = ", ".join(s.get("git_branches") or []) or "(none)"
        dom_tag = " [dominant]" if s.get("dominant") else ""
        lines.append(
            f"- `{sid}` {host}{dom_tag} — A {a} over W {w} · branches: {branches}"
        )
    return "\n".join(lines)


def _render_archive_freshness_line(report: dict) -> str:
    # Surface the freshest sync timestamp from the live archive if accessible.
    # This is best-effort cosmetic context; the existing >7d stderr warning
    # path is unaffected. Uses `_parse_ts` so offsets like `+02:00` aren't
    # silently overwritten to UTC.
    try:
        latest: datetime | None = None
        root = _archive_root()
        if root is None:
            return ""
        for host_dir in iter_host_dirs(root):
            meta = host_dir / ".meta" / "last-sync.json"
            if not require_safe_file(meta, root, "sync metadata"):
                continue
            try:
                with open_jsonl_binary(meta) as fh:
                    data = json.load(fh)
                if not isinstance(data, dict):
                    continue
                ts = data.get("completed")
                if not isinstance(ts, str):
                    continue
                dt = _parse_ts(ts)
                if dt is None:
                    continue
                if latest is None or dt > latest:
                    latest = dt
            except (OSError, ValueError, RecursionError):
                continue
        if latest is None:
            return ""
        delta = datetime.now(timezone.utc) - latest
        secs = max(0, int(delta.total_seconds()))
        if secs < 3600:
            unit = f"{secs // 60} min"
        elif secs < 86400:
            unit = f"{secs // 3600}h"
        else:
            unit = f"{secs // 86400}d"
        return f"Archive last synced {unit} ago"
    except Exception:  # noqa: BLE001 — best-effort cosmetic line, never block render
        return ""


def render_markdown(report: dict) -> str:
    """Compose the markdown render. Single public entry point.

    Suppresses any component whose input is empty without leaving orphan
    headers — the spec contract.
    """
    parts: list[str] = []
    header = _render_header_line(report)
    if header:
        parts.append(header)
    parts.append(_render_window_line(report))
    fresh = _render_archive_freshness_line(report)
    if fresh:
        parts.append(fresh)
    # Subtask table for Jira topics; falls back to per-session table for
    # free-text topics (no jira_metadata / no per_keyword_unique).
    table = _render_subtask_table(report) or _render_session_table(report)
    if table:
        parts.append(f"```text\n{table}\n```")
    notice = report.get("pricing_notice")
    if notice:
        parts.append(notice)
    sources = _render_source_line(report)
    if sources:
        parts.append(sources)
    human_line = _render_human_line(report)
    if human_line:
        parts.append(human_line)
    parts.append(_render_coverage_line(report))
    cadence = _render_cadence_table(report)
    if cadence:
        parts.append(f"```text\n{cadence}\n```")
    warnings = _render_inflated_warnings(report)
    if warnings:
        parts.append(warnings)
    parts.append(_LEGEND_BLOCK)
    return "\n\n".join(p for p in parts if p)
