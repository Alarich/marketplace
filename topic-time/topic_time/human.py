"""Estimated human time from session-log timestamps.

Session logs record when a person sent input, never when they read or
looked at the screen, so every figure here is inferred from gaps. The
method follows the open-source agent-hours tool:

- Human input is a prompt the person typed or queued, or their answer to
  an agent question or plan approval. Adapters mark it with
  ``NormalizedEvent.human_input``; injected context, hook feedback, task
  notifications, peer-agent messages and machine-driven sessions are not
  human input.
- Subagent messages go to the main agent, so they are never a reply the
  person reads and never mean the agent stopped. A subagent's question to
  the person counts like the main agent's.
- Hands-on time is the gap from the agent's latest event (or, with no
  agent event in between, the previous human input) to the next human
  input: reading, thinking and typing. Unlike agent-hours, a tool result
  moves the anchor too, so an interrupt during a long tool run is
  supervised watching, not reading.
- Hands-on is length-aware: each gap gets a budget of orientation plus
  reading the agent's last reply before the input (238 words a minute,
  the mean silent-reading rate for non-fiction in Brysbaert's 2019
  meta-analysis) plus typing the input (52 words a minute, the mean in
  Dhakal et al. 2018, 136 million keystrokes; words past 150 count as
  pasted and are read instead). A gap within the larger of the cutoff and
  twice the budget counts in full. A longer gap means the person was away,
  but they still read the output and wrote the reply at some point, so it
  earns the budget instead of zero. Only the last reply counts as read:
  progress messages during a run are watched as they arrive, which is
  supervised time, and a long autonomous run can write tens of thousands
  of words nobody reads afterwards.
- Supervised time is agent working time between two human inputs,
  weighted by how fast the person reacted when the agent stopped, after
  subtracting the time to read its last output and type the reply: within
  30 seconds 100%, within 5 minutes 50%, slower 0%. Only a reaction to an
  agent that had stopped counts: its last event was a reply, or a question
  or plan waiting on the person. Input sent mid-run (the agent's last event
  was a tool call or result) proves presence only while typing, which is
  hands-on time; agent-hours scores it as a fast reaction, which on real
  logs credited most supervised time to queued messages. Work after the last
  input is autonomous. Unlike agent-hours, it counts the agent's credited
  active seconds rather than wall clock, drops any silent stretch longer
  than the cutoff, and credits at most the 30 minutes of work before the
  reaction: a quick reply proves presence when the run ended, not through
  a run of several hours.
- Totals put every session on one timeline, so parallel sessions are not
  counted twice: at any instant, at most one person-second accrues.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Sequence

from topic_time.adapters.model import ASK_USER_QUESTION, USER_DECISION_TOOLS

HANDS_ON_CUTOFF_MIN = 10.0
SWEEP_CUTOFFS_MIN = (1, 2, 3, 5, 10, 15)
WATCH_FULL_SEC = 30
WATCH_HALF_SEC = 300
FULL_WEIGHT = 1.0
HALF_WEIGHT = 0.5
SUPERVISED_LOOKBACK_SEC = 30 * 60
READ_WPM = 238
TYPE_WPM = 52
TYPED_WORDS_MAX = 150
ORIENT_SEC = 20
BUDGET_SLACK = 2.0
# Bracket bounds are whole seconds; events carry sub-second timestamps.

_AGENT_KINDS = frozenset({"assistant_text", "assistant_tool", "tool_result"})
_READ_KINDS = frozenset({"assistant_text"})

HANDS_ON = "hands_on"
SUPERVISED = "supervised"


@dataclass(frozen=True)
class Segment:
    start: datetime
    end: datetime
    weight: float
    kind: str
    # Hands-on only: seconds needed to read the output and type the input.
    budget: float = 0.0


@dataclass
class HumanTime:
    per_day_hands_on: dict[str, float] = field(default_factory=dict)
    per_day_supervised: dict[str, float] = field(default_factory=dict)

    @property
    def hands_on_sec(self) -> float:
        return sum(self.per_day_hands_on.values())

    @property
    def supervised_sec(self) -> float:
        return sum(self.per_day_supervised.values())


def watch_weight(reaction_sec: float) -> float:
    if reaction_sec <= WATCH_FULL_SEC:
        return FULL_WEIGHT
    if reaction_sec <= WATCH_HALF_SEC:
        return HALF_WEIGHT
    return 0.0


def read_seconds(words: int) -> float:
    return words * 60 / READ_WPM


def type_seconds(words: int) -> float:
    typed = min(words, TYPED_WORDS_MAX)
    return typed * 60 / TYPE_WPM + read_seconds(words - typed)


def session_segments(
    events: Sequence[tuple],
    human: Sequence[bool],
    gap_seconds: Callable[[tuple, tuple], float],
    cutoff_min: float = HANDS_ON_CUTOFF_MIN,
    words: Sequence[int] | None = None,
) -> list[Segment]:
    """Hands-on segments (whole gaps, credit decided in ``usable``) and
    supervised ones.

    ``events`` are report Event tuples ``(ts, path, line, kind, dur, tool,
    tools_running, from_subagent)`` sorted by time, where a missing trailing
    field means false; ``human[i]`` says whether ``events[i]`` is human input
    and ``words[i]`` how many words of text it carries. The cutoff also
    applies to supervised time: a reaction slower than it (after reading
    and typing) earns no weight, and silent stretches longer than it are
    skipped.
    """
    if not any(human):
        return []
    if words is None:
        words = [0] * len(events)
    cutoff_sec = cutoff_min * 60
    segments: list[Segment] = []
    previous_human: int | None = None
    run_end: int | None = None
    stopped_at: int | None = None
    # A subagent's open question, kept apart from the main agent's own state.
    asked_at: int | None = None
    last_read = 0
    for index, event in enumerate(events):
        if not human[index]:
            if any(event[7:]):
                if event[3] == "assistant_tool" and event[5] == ASK_USER_QUESTION:
                    asked_at = index
                elif (
                    asked_at is not None
                    and event[1] == events[asked_at][1]  # not a parallel subagent's
                    and event[3] == "tool_result"
                    and event[5] in ("", ASK_USER_QUESTION)
                ):
                    # Closed without an answer from the person.
                    asked_at = None
                continue
            if event[3] in _AGENT_KINDS:
                run_end = index
                waiting_for_decision = (
                    stopped_at is not None
                    and events[stopped_at][5] in USER_DECISION_TOOLS
                )
                if event[3] != "tool_result" or not waiting_for_decision:
                    stopped_at = index if _stopped(event) else None
            if event[3] in _READ_KINDS:
                last_read = words[index]
            continue
        ts = event[0]
        typing = type_seconds(words[index])
        if asked_at is not None:
            run_end = max(asked_at, asked_at if run_end is None else run_end)
            stopped_at = max(asked_at, asked_at if stopped_at is None else stopped_at)
        anchor = run_end if run_end is not None else previous_human
        if anchor is not None and ts > events[anchor][0]:
            start = events[anchor][0]
            budget = ORIENT_SEC + read_seconds(last_read) + typing
            if (
                stopped_at is None
                and (
                    events[anchor][3] == "assistant_tool"
                    # A tool still runs, after a parallel one returned or since
                    # before the previous input. An answer to a question was
                    # still read before it was given.
                    or (event[3] != "tool_result" and any(events[anchor][6:7]))
                )
            ):
                # An outstanding tool has no end marker before this input.
                # Credit only the evidenced typing, even at a generous cutoff.
                start = max(start, ts - min(timedelta(seconds=typing), ts - start))
            if start < ts:
                segments.append(Segment(start, ts, FULL_WEIGHT, HANDS_ON, budget))
        if previous_human is not None and stopped_at is not None:
            reaction = (ts - events[stopped_at][0]).total_seconds()
            reaction -= read_seconds(last_read) + typing
            weight = watch_weight(max(reaction, 0.0)) if reaction <= cutoff_sec else 0.0
            if weight:
                segments.extend(
                    _supervised(
                        events,
                        previous_human,
                        stopped_at,
                        weight,
                        gap_seconds,
                        cutoff_sec,
                    )
                )
        previous_human = index
        run_end = None
        stopped_at = None
        asked_at = None
        last_read = 0
    return segments


def _stopped(event: tuple) -> bool:
    """Whether the agent was waiting on the person after this event."""
    return event[3] == "assistant_text" or event[5] in USER_DECISION_TOOLS


def _supervised(
    events: Sequence[tuple],
    start: int,
    end: int,
    weight: float,
    gap_seconds: Callable[[tuple, tuple], float],
    cutoff_sec: float,
) -> Iterable[Segment]:
    end_ts = events[end][0]
    earliest = end_ts - min(
        timedelta(seconds=SUPERVISED_LOOKBACK_SEC), end_ts - events[start][0]
    )
    for index in range(end, start, -1):
        prev, curr = events[index - 1], events[index]
        if curr[0] <= earliest:
            break
        if (curr[0] - prev[0]).total_seconds() > cutoff_sec:
            continue
        credited = gap_seconds(prev, curr)
        if credited > 0:
            begin = curr[0] - min(timedelta(seconds=credited), curr[0] - earliest)
            yield Segment(begin, curr[0], weight, SUPERVISED)


def in_window(segment: Segment, lo: datetime | None, hi: datetime | None) -> bool:
    """A segment belongs to a topic bracket when the instant it ends does.

    For hands-on time that is the input it leads to; for supervised time it
    is the end of each credited stretch of agent work.
    """
    if lo is not None and segment.end < lo:
        return False
    if hi is not None and segment.end > hi:
        return False
    return True


def usable(segments: Iterable[Segment], cutoff_min: float) -> list[Segment]:
    """Credit each hands-on gap: in full when it is within the larger of
    the cutoff and twice its budget, else only its budget (the person was
    away, but still read and typed). Credit sits at the end of the gap."""
    out: list[Segment] = []
    for segment in segments:
        if segment.kind != HANDS_ON:
            out.append(segment)
            continue
        gap = (segment.end - segment.start).total_seconds()
        if gap > max(cutoff_min * 60, segment.budget * BUDGET_SLACK):
            gap = min(gap, segment.budget)
        out.append(
            Segment(
                segment.end - timedelta(seconds=gap),
                segment.end,
                segment.weight,
                segment.kind,
                segment.budget,
            )
        )
    return out


def measure(segments: Iterable[Segment]) -> HumanTime:
    """Integrate segments on one timeline.

    At each instant the person is hands-on if any hands-on segment covers
    it, else supervised at the highest weight covering it.
    """
    edges: list[tuple[datetime, int, Segment]] = []
    for segment in segments:
        if segment.end > segment.start:
            edges.append((segment.start, 1, segment))
            edges.append((segment.end, -1, segment))
    edges.sort(key=lambda item: (item[0], item[1]))
    out = HumanTime()
    hands = 0
    open_weights: dict[float, int] = {}
    previous: datetime | None = None
    for ts, delta, segment in edges:
        if previous is not None and ts > previous:
            if hands:
                _add_days(out.per_day_hands_on, previous, ts, FULL_WEIGHT)
            elif open_weights:
                _add_days(out.per_day_supervised, previous, ts, max(open_weights))
        if segment.kind == HANDS_ON:
            hands += delta
        else:
            count = open_weights.get(segment.weight, 0) + delta
            if count:
                open_weights[segment.weight] = count
            else:
                open_weights.pop(segment.weight, None)
        previous = ts
    return out


def _add_days(
    bucket: dict[str, float], start: datetime, end: datetime, weight: float
) -> None:
    start = start.astimezone(timezone.utc)
    end = end.astimezone(timezone.utc)
    while start < end:
        stop = end
        if start.date() < end.date():
            stop = start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
                days=1
            )
        day = start.date().isoformat()
        bucket[day] = bucket.get(day, 0.0) + (stop - start).total_seconds() * weight
        start = stop


def hands_on_only(segments: Iterable[Segment]) -> list[Segment]:
    return [s for s in segments if s.kind == HANDS_ON]


def floored_minutes(per_day: dict[str, float]) -> dict[str, int]:
    """Whole minutes per day, the way the report's per_day_* maps count."""
    return {day: int(sec // 60) for day, sec in sorted(per_day.items())}


def cutoff_key(cutoff_min: float) -> str:
    cutoff = float(cutoff_min)
    return str(int(cutoff)) if cutoff.is_integer() else repr(cutoff)


def sweep(segments: Sequence[Segment], cutoff_min: float) -> dict[str, int]:
    """Hands-on minutes at each sweep cutoff and the one in use.

    Each cell sums floored per-day minutes, so the cell for the cutoff in
    use equals the reported hands-on total. Supervised time is not swept:
    its silent-stretch rule is fixed when the segments are built.
    """
    hands_on = hands_on_only(segments)
    return {
        cutoff_key(cutoff): sum(
            floored_minutes(measure(usable(hands_on, cutoff)).per_day_hands_on).values()
        )
        for cutoff in sorted({*SWEEP_CUTOFFS_MIN, cutoff_min})
    }
