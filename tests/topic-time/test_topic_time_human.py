from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOPIC_TIME = ROOT / "topic-time" / "bin" / "topic-time"
sys.path.insert(0, str(ROOT / "topic-time"))

import report as topic_report  # noqa: E402
from topic_time import human  # noqa: E402
from topic_time.adapters import claude, codex  # noqa: E402
from topic_time.adapters.model import (  # noqa: E402
    NormalizedEvent,
    NormalizedSession,
    SessionDescriptor,
)

T0 = datetime(2026, 2, 3, 10, 0, tzinfo=timezone.utc)
PATH = Path("/synthetic/session.jsonl")


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def ev(seconds: float, kind: str, tool: str = "", path: Path = PATH):
    return (at(seconds), path, int(seconds * 10), kind, 0, tool)


def segments(events, human_events, cutoff=10, words=None):
    """``words`` maps an event to its word count; others carry none."""
    flags = [event in human_events for event in events]
    counts = [(words or {}).get(event, 0) for event in events]
    return human.session_segments(
        events, flags, topic_report._gap_seconds, cutoff, counts
    )


def minutes(segs, cutoff=10):
    measured = human.measure(human.usable(segs, cutoff))
    return measured.hands_on_sec / 60, measured.supervised_sec / 60


def spans(segs, kind=human.HANDS_ON):
    return [
        ((s.start - T0).total_seconds(), (s.end - T0).total_seconds())
        for s in segs
        if s.kind == kind
    ]


# --- human.py: hands-on -----------------------------------------------------


def test_hands_on_is_the_gap_before_input_and_a_long_gap_counts_as_away():
    p1, p2, p3 = ev(0, "user_prompt"), ev(240, "user_prompt"), ev(3600, "user_prompt")
    events = [p1, ev(30, "assistant_text"), p2, ev(300, "assistant_text"), p3]

    segs = segments(events, [p1, p2, p3])

    # The 55-minute gap is away time: it earns only its 20 s budget.
    assert minutes(segs)[0] == 3.5 + 20 / 60
    assert human.sweep(segs, 10) == {
        "1": 0,
        "2": 0,
        "3": 0,
        "5": 3,
        "10": 3,
        "15": 3,
    }


def test_a_long_output_stretches_the_away_threshold():
    p1, p2 = ev(0, "user_prompt"), ev(930, "user_prompt")
    answer = ev(30, "assistant_text")
    events = [p1, answer, p2]

    short = minutes(segments(events, [p1, p2]))[0]
    long = minutes(segments(events, [p1, p2], words={answer: 3000}))[0]

    assert short == 20 / 60  # away: only the orientation budget
    assert long == 15  # 3000 words is about 12.6 min of reading


def test_an_away_gap_earns_the_reading_and_typing_budget():
    p1, answer = ev(0, "user_prompt"), ev(30, "assistant_text")
    p2 = ev(30 + 7200, "user_prompt")
    events = [p1, answer, p2]

    hands_on = minutes(segments(events, [p1, p2], words={answer: 476, p2: 52}))[0]

    assert hands_on == pytest.approx((20 + 120 + 60) / 60)


def test_only_the_last_reply_counts_as_read():
    p1, p2 = ev(0, "user_prompt"), ev(7200, "user_prompt")
    progress, final = ev(30, "assistant_text"), ev(60, "assistant_text")
    events = [p1, progress, final, p2]

    hands_on = minutes(segments(events, [p1, p2], words={progress: 20000, final: 238}))[
        0
    ]

    assert hands_on == pytest.approx((20 + 60) / 60)


def test_long_inputs_count_as_pasted_past_the_typing_cap():
    assert human.type_seconds(52) == pytest.approx(60)
    assert human.type_seconds(150 + 238) == pytest.approx(150 * 60 / 52 + 60)


def test_a_reaction_after_a_long_answer_subtracts_its_reading_time():
    p1 = ev(0, "user_prompt")
    work = [ev(10, "assistant_tool"), ev(70, "tool_result")]
    answer = ev(80, "assistant_text")
    p2 = ev(80 + 150, "user_prompt")
    events = [p1, *work, answer, p2]

    plain = minutes(segments(events, [p1, p2]))[1]
    read = minutes(segments(events, [p1, p2], words={answer: 476}))[1]

    # 150 s is a half-weight reaction; minus 2 min of reading it is fast.
    assert (plain, read) == (pytest.approx(80 / 60 / 2), pytest.approx(80 / 60))


def test_a_gap_of_exactly_the_cutoff_still_counts():
    p1, p2 = ev(0, "user_prompt"), ev(630, "user_prompt")

    assert minutes(segments([p1, ev(30, "assistant_text"), p2], [p1, p2]))[0] == 10


def test_consecutive_inputs_anchor_on_the_previous_input():
    p1, p2, p3 = ev(0, "user_prompt"), ev(60, "user_prompt"), ev(100, "user_prompt")

    segs = segments([p1, ev(30, "assistant_text"), p2, p3], [p1, p2, p3])

    assert spans(segs) == [(30, 60), (60, 100)]


def test_a_tool_result_moves_the_reading_anchor():
    p1, p2 = ev(0, "user_prompt"), ev(410, "user_prompt")
    events = [
        p1,
        ev(30, "assistant_text"),
        ev(40, "assistant_tool"),
        ev(400, "tool_result"),
        p2,
    ]

    assert spans(segments(events, [p1, p2])) == [(400, 410)]


# --- human.py: supervised ---------------------------------------------------


def run_with_reaction(reaction: float) -> float:
    p1 = ev(0, "user_prompt")
    work = [ev(s, "assistant_tool") for s in range(10, 550, 60)]
    work.append(ev(550, "assistant_text"))  # the agent stops
    p2 = ev(550 + reaction, "user_prompt")
    return minutes(segments([p1, *work, p2], [p1, p2]))[1]


def test_supervised_weight_follows_reaction_speed():
    credited = (10 + 9 * 60) / 60  # first model wait plus nine tool gaps

    assert run_with_reaction(20) == pytest.approx(credited)
    assert run_with_reaction(30) == pytest.approx(credited)
    assert run_with_reaction(31) == pytest.approx(credited / 2)
    assert run_with_reaction(300) == pytest.approx(credited / 2)
    assert run_with_reaction(301) == 0


def test_supervised_counts_credited_agent_seconds_not_wall_clock():
    p1, p2 = ev(0, "user_prompt"), ev(235, "user_prompt")
    events = [
        p1,
        ev(30, "assistant_text"),
        ev(230, "assistant_text"),  # a 200 s idle gap the agent math drops
        p2,
    ]

    assert minutes(segments(events, [p1, p2]))[1] == 0.5


def test_supervised_credit_stops_thirty_minutes_before_the_reaction():
    p1 = ev(0, "user_prompt")
    # 70 s steps do not land on the 30-minute boundary, so it clips a gap.
    work = [ev(s, "assistant_tool") for s in range(70, 3 * 3600, 70)]
    end = (work[-1][0] - T0).total_seconds() + 5
    work.append(ev(end, "assistant_text"))
    p2 = ev(end + 10, "user_prompt")

    assert minutes(segments([p1, *work, p2], [p1, p2]))[1] == pytest.approx(30)


def test_supervised_skips_silent_stretches_longer_than_the_cutoff():
    p1, p2 = ev(0, "user_prompt"), ev(1270, "user_prompt")
    events = [
        p1,
        ev(30, "assistant_tool"),
        ev(1230, "tool_result"),  # a 20-minute silent tool wait
        ev(1260, "assistant_text"),
        p2,
    ]

    assert minutes(segments(events, [p1, p2]))[1] == 1.0


def silent_tool_wait(wait: float) -> tuple[list, list]:
    p1 = ev(0, "user_prompt")
    events = [
        p1,
        ev(30, "assistant_tool"),
        ev(30 + wait, "tool_result"),
        ev(60 + wait, "assistant_text"),
    ]
    p2 = ev(70 + wait, "user_prompt")
    return [*events, p2], [p1, p2]


def test_the_silent_stretch_rule_uses_the_cutoff_and_keeps_an_exact_match():
    events, inputs = silent_tool_wait(180)

    assert minutes(segments(events, inputs, cutoff=10))[1] == 4
    assert minutes(segments(events, inputs, cutoff=2), cutoff=2)[1] == 1
    exact, inputs = silent_tool_wait(120)
    assert minutes(segments(exact, inputs, cutoff=2), cutoff=2)[1] == 3


def test_a_reaction_slower_than_the_cutoff_earns_no_supervised_weight():
    p1 = ev(0, "user_prompt")
    run = [ev(30, "assistant_tool"), ev(60, "tool_result"), ev(90, "assistant_text")]
    slow, exact = ev(240, "user_prompt"), ev(210, "user_prompt")

    assert minutes(segments([p1, *run, slow], [p1, slow]))[1] == 0.75
    assert minutes(segments([p1, *run, slow], [p1, slow], cutoff=2), cutoff=2)[1] == 0
    assert minutes(segments([p1, *run, exact], [p1, exact], cutoff=2), cutoff=2)[
        1
    ] == pytest.approx(0.75)


def test_a_record_that_is_neither_input_nor_agent_leaves_the_anchor():
    p1, p2 = ev(0, "user_prompt"), ev(400, "user_prompt")
    events = [p1, ev(30, "assistant_text"), ev(330, "user_prompt"), p2]

    assert spans(segments(events, [p1, p2])) == [(30, 400)]


def test_a_message_sent_mid_run_is_not_supervised():
    p1, p2 = ev(0, "user_prompt"), ev(250, "user_prompt")
    events = [p1, ev(30, "assistant_tool"), ev(240, "tool_result"), p2]

    # Only the 10 s since the tool result is hands-on; the run is not watched.
    assert minutes(segments(events, [p1, p2])) == (10 / 60, 0)


def test_a_question_waiting_on_the_person_counts_as_stopped():
    p1, p2 = ev(0, "user_prompt"), ev(70, "user_prompt")
    events = [p1, ev(30, "assistant_tool"), ev(60, "assistant_tool", "AskUserQuestion")]

    assert minutes(segments([*events, p2], [p1, p2]))[1] == 1


# --- decisions --------------------------------------------------------------


def test_an_answer_is_input_when_the_adapter_marks_it():
    p1, answer = ev(0, "user_prompt"), ev(130, "tool_result", "AskUserQuestion")
    events = [
        p1,
        ev(10, "assistant_tool", "AskUserQuestion"),
        answer,
        ev(140, "assistant_tool"),
        ev(150, "tool_result"),
    ]

    assert spans(segments(events, [p1, answer])) == [(10, 130)]
    assert spans(segments(events, [p1])) == []


def norm(kind, line, tool="", parent_scope=True, human_input=None):
    return NormalizedEvent(
        ts=at(line),
        source_path=PATH,
        line=line,
        kind=kind,
        tool_name=tool,
        parent_scope=parent_scope,
        human_input=human_input,
    )


def flags(*events, harness="copilot"):
    session = NormalizedSession(
        harness=harness, host="h", sid="s", cwd_slug="x", paths=(PATH,)
    )
    session.events.extend(events)
    return topic_report._timeline(session)[1]


def test_answers_alone_do_not_make_a_session_human_driven():
    answer = norm("tool_result", 5, "AskUserQuestion")
    sub_answer = norm("tool_result", 6, "AskUserQuestion", parent_scope=False)
    undated = NormalizedEvent(
        ts=None, source_path=PATH, line=2, kind="user_prompt", parent_scope=True
    )

    assert flags(answer, sub_answer) == [False, False]
    # A subagent's plan goes to the main agent, its question to the person.
    sub_plan = norm("tool_result", 7, "ExitPlanMode", parent_scope=False)
    assert flags(undated, answer) == [False]
    assert flags(norm("user_prompt", 1), answer, sub_answer, sub_plan) == [
        True,
        True,
        True,
        False,
    ]


def test_events_sharing_a_line_are_judged_one_by_one():
    # OpenCode gives every part of one message the same path and line.
    def part(kind, tool=""):
        return NormalizedEvent(
            ts=at(10), source_path=PATH, line=7, kind=kind, tool_name=tool
        )

    assert flags(
        norm("user_prompt", 1),
        part("assistant_text"),
        part("assistant_tool", "AskUserQuestion"),
        part("tool_result", "AskUserQuestion"),
        part("tool_result"),
        harness="opencode",
    ) == [True, False, False, True, False]


# --- human.py: one timeline -------------------------------------------------


def test_one_timeline_counts_parallel_sessions_once():
    other = Path("/synthetic/other.jsonl")
    a = [ev(0, "assistant_text"), ev(300, "user_prompt")]
    b = [ev(120, "assistant_text", path=other), ev(420, "user_prompt", path=other)]
    segs = segments(a, [a[1]]) + segments(b, [b[1]])

    assert human.measure(segs).hands_on_sec == 420


def test_per_day_time_splits_at_utc_midnight():
    late = T0.replace(hour=23, minute=58)
    split = human.measure(
        [human.Segment(late, late + timedelta(minutes=4), 1.0, human.HANDS_ON)]
    )

    assert split.per_day_hands_on == {"2026-02-03": 120.0, "2026-02-04": 120.0}


def test_overlaps_take_hands_on_first_then_the_highest_weight():
    def supervised(start, end, weight):
        return human.Segment(at(start), at(end), weight, human.SUPERVISED)

    mixed = human.measure(
        [
            supervised(0, 600, 1.0),
            human.Segment(at(300), at(900), 1.0, human.HANDS_ON),
            supervised(800, 1200, 0.5),
        ]
    )
    weights = human.measure([supervised(0, 600, 1.0), supervised(300, 900, 0.5)])
    same = human.measure([supervised(0, 600, 1.0), supervised(100, 700, 1.0)])

    assert (mixed.hands_on_sec, mixed.supervised_sec) == (600, 300 + 150)
    assert weights.supervised_sec == 600 + 150
    assert same.supervised_sec == 700


def test_bracket_membership_uses_the_exact_segment_end():
    seg = human.Segment(at(0), at(100), 1.0, human.HANDS_ON)

    assert human.in_window(seg, at(50), at(200))
    assert not human.in_window(seg, at(100.5), None)
    assert not human.in_window(seg, None, at(99.5))
    assert not human.in_window(seg, at(102), None)
    assert not human.in_window(seg, None, at(98))


# --- adapters ---------------------------------------------------------------


def claude_user(content, **extra) -> dict:
    return {"type": "user", "message": {"content": content}, **extra}


def test_claude_origin_and_prompt_source_decide_before_the_text():
    assert claude._human_input(claude_user("fix it", promptSource="typed"))
    assert claude._human_input(claude_user("also", promptSource="queued"))
    assert claude._human_input(claude_user("hi", origin={"kind": "human"}))
    # origin wins over promptSource, and over innocuous text.
    assert claude._human_input(
        claude_user("hi", origin={"kind": "human"}, promptSource="system")
    )
    assert not claude._human_input(claude_user("ok", origin={"kind": "peer"}))
    assert not claude._human_input(
        claude_user("ok", origin={"kind": "task-notification"})
    )
    assert not claude._human_input(claude_user("Continue", promptSource="system"))
    # A person may paste machine-looking text; origin and promptSource win.
    pasted = "<system-reminder>pasted</system-reminder>"
    assert claude._human_input(claude_user(pasted, origin={"kind": "human"}))
    assert claude._human_input(claude_user(pasted, promptSource="typed"))


def test_claude_older_logs_reject_injected_records():
    assert claude._human_input(claude_user("plain prompt"))
    assert claude._human_input(
        claude_user([{"type": "text", "text": "[Request interrupted by user]"}])
    )
    assert claude._human_input(claude_user([{"type": "image", "source": {}}]))
    for injected in (
        "<task-notification><task-id>x</task-id>",
        "  <system-reminder>note</system-reminder>",
        "Stop hook feedback:\nkeep going",
        "Caveat: The messages below were generated by the user",
        "Another Claude session sent a message",
        "<local-command-stdout>ok</local-command-stdout>",
        "<bash-stdout>ok</bash-stdout>",
        "<bash-stderr>no</bash-stderr>",
        "This session is being continued from a previous conversation that ran",
    ):
        assert not claude._human_input(claude_user(injected))
    assert not claude._human_input(
        claude_user([{"type": "text", "text": "<system-reminder>x"}])
    )
    assert not claude._human_input(claude_user("skill body", isMeta=True))
    assert not claude._human_input(claude_user("side", isSidechain=True))
    assert not claude._human_input(claude_user("bot", entrypoint="sdk-cli"))
    assert not claude._human_input(
        claude_user([{"type": "tool_result", "content": "ok"}])
    )


def parse_claude(tmp_path: Path, rows: list, name: str = "s.jsonl"):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    descriptor = SessionDescriptor(
        harness="claude-code", host="h", sid="s", cwd_slug="x", paths=(path,)
    )
    return claude.parse_descriptor(descriptor).events


def use(tool_id, name):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": {}}


def result(tool_id, content="ok", **extra):
    return {"type": "tool_result", "tool_use_id": tool_id, "content": content, **extra}


def turn(role, second, *blocks):
    return {
        "type": role,
        "timestamp": f"2026-02-03T10:{second // 60:02d}:{second % 60:02d}Z",
        "message": {"content": list(blocks)},
    }


def test_claude_tags_only_the_result_that_answers_a_decision(tmp_path):
    rows = [
        {
            "type": "assistant",
            "timestamp": "2026-02-03T10:00:00Z",
            "message": {"content": [use("r1", "Read"), use("q1", "AskUserQuestion")]},
        },
        {
            "type": "user",
            "timestamp": "2026-02-03T10:00:01Z",
            "message": {"content": [result("r1")]},
        },
        {
            "type": "user",
            "timestamp": "2026-02-03T10:02:00Z",
            "message": {"content": [result("q1")]},
        },
        {
            "type": "assistant",
            "timestamp": "2026-02-03T10:03:00Z",
            "message": {"content": [use("p1", "ExitPlanMode")]},
        },
        {
            "type": "user",
            "timestamp": "2026-02-03T10:05:00Z",
            "message": {"content": [result("p1")]},
        },
    ]

    results = [
        (e.tool_name, e.human_input)
        for e in parse_claude(tmp_path, rows)
        if e.kind == "tool_result"
    ]

    assert results == [
        ("", False),
        ("AskUserQuestion", True),
        ("ExitPlanMode", True),
    ]


def test_claude_harness_errors_on_a_decision_are_not_answers(tmp_path):
    rejected = "The user doesn't want to proceed with this tool use."
    rows = [
        turn("assistant", 0, use("a", "AskUserQuestion"), use("b", "ExitPlanMode")),
        turn(
            "user",
            0,
            result(
                "a",
                "<tool_use_error>InputValidationError</tool_use_error>",
                is_error=True,
            ),
            result("b", "Auto-denied: not accepted", is_error=True),
        ),
        turn("assistant", 10, use("c", "ExitPlanMode")),
        turn(
            "user", 90, result("c", [{"type": "text", "text": rejected}], is_error=True)
        ),
        turn("assistant", 100, use("d", "AskUserQuestion")),
        # An answer shares its record with other results after it.
        turn("user", 150, result("d"), result({"not": "hashable"}), result("r9")),
        turn("assistant", 160, use("e", "ExitPlanMode")),
        turn("user", 200, result("e", rejected, is_error=True)),
    ]

    tagged = [
        (e.tool_name, e.human_input)
        for e in parse_claude(tmp_path, rows)
        if e.kind == "tool_result"
    ]

    assert tagged == [
        ("", False),
        ("ExitPlanMode", True),
        ("AskUserQuestion", True),
        ("ExitPlanMode", True),
    ]


def test_claude_subagent_questions_are_tagged_but_not_its_plans(tmp_path):
    rows = [
        turn("assistant", 0, use("p", "ExitPlanMode")),
        turn("user", 30, result("p")),
        turn("assistant", 40, use("q", "AskUserQuestion")),
        turn("user", 50, result("q")),
    ]

    sub = parse_claude(tmp_path, rows, "s/subagents/agent-1.jsonl")

    assert [(e.tool_name, e.human_input) for e in sub if e.kind == "tool_result"] == [
        ("", False),
        ("AskUserQuestion", True),
    ]


def test_claude_a_question_answered_in_the_next_file_is_tagged(tmp_path):
    first, second = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    first.write_text(json.dumps(turn("assistant", 0, use("q", "AskUserQuestion"))))
    second.write_text(json.dumps(turn("user", 60, result("q"))))
    descriptor = claude.SessionDescriptor(
        harness="claude-code",
        host="h",
        sid="s",
        cwd_slug="x",
        paths=(first, second),
    )

    session = claude.parse_descriptor(descriptor)

    assert [e.tool_name for e in session.events if e.kind == "tool_result"] == [
        "AskUserQuestion"
    ]


def test_a_decision_answer_stops_the_bracket_extension():
    events = [
        (at(0), PATH, 1, "user_prompt", 0, "", False, False, False),
        (at(30), PATH, 2, "assistant_tool", 0, "Read", False, False, False),
        (at(200), PATH, 3, "tool_result", 0, "ExitPlanMode", False, False, False),
        (at(230), PATH, 4, "assistant_tool", 0, "Edit", False, False, False),
    ]

    assert topic_report.extend_active_window(events, at(0)) == at(30)


def test_a_plan_approval_wait_is_not_agent_time():
    approval = (
        at(0),
        PATH,
        1,
        "assistant_tool",
        0,
        "ExitPlanMode",
        False,
        False,
        False,
    )
    answer = (at(400), PATH, 2, "tool_result", 0, "ExitPlanMode", False, False, False)

    beside = (at(0), PATH, 1, "assistant_tool", 0, "Read", False, False, False)

    assert topic_report._gap_seconds(approval, answer) == 0
    # Tagged on the result, it counts even when another tool was named first.
    assert topic_report._gap_seconds(beside, answer) == 0


def test_claude_subagent_prompts_are_not_human_input(tmp_path):
    rows = [claude_user("delegated", timestamp="2026-02-03T10:00:00Z")]

    main = parse_claude(tmp_path, rows)
    sub = parse_claude(tmp_path, rows, "s/subagents/agent-1.jsonl")

    assert [e.human_input for e in main] == [True]
    assert [e.human_input for e in sub] == [False]


def codex_thread(tmp_path: Path, meta: dict, *, parent_scope: bool = True) -> list:
    path = tmp_path / "rollout.jsonl"
    rows = [
        {
            "timestamp": "2026-02-03T10:00:00Z",
            "type": "session_meta",
            "payload": {"id": "t", **meta},
        },
        {
            "timestamp": "2026-02-03T10:00:05Z",
            "type": "event_msg",
            "payload": {"type": "user_message", "message": "build it"},
        },
        {
            "timestamp": "2026-02-03T10:00:06Z",
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "item": {"type": "UserMessage", "content": [{"text": "and this"}]},
            },
        },
        {
            "timestamp": "2026-02-03T10:00:09Z",
            "type": "response_item",
            "payload": {"type": "message", "role": "assistant", "content": "ok"},
        },
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    events = codex.parse_thread_file(path, [], parent_scope=parent_scope)
    return [(e.kind, topic_report._is_human_input(e)) for e in events]


def test_codex_prompts_count_as_human_only_in_threads_a_person_drives(tmp_path):
    def prompts(meta, **kw):
        return [
            h for kind, h in codex_thread(tmp_path, meta, **kw) if kind == "user_prompt"
        ]

    tui = {"source": "vscode", "originator": "codex-tui"}
    assert codex_thread(tmp_path, tui) == [
        ("user_prompt", True),
        ("user_prompt", True),
        ("assistant_text", False),
    ]
    assert prompts({"originator": "codex-tui"}) == [True, True]  # pre-source logs
    assert prompts({"source": "vscode", "originator": "Claude Code"}) == [False] * 2
    assert prompts({"originator": "codex_exec"}) == [False] * 2
    assert prompts({"source": "exec", "originator": "codex-tui"}) == [False] * 2
    assert (
        prompts(
            {"source": {"subagent": {"other": "guardian"}}, "originator": "codex-tui"}
        )
        == [False] * 2
    )
    assert prompts(tui, parent_scope=False) == [False] * 2


def test_codex_answers_count_only_in_threads_a_person_drives(tmp_path):
    path = tmp_path / "ask.jsonl"

    def answers(meta, **scope):
        rows = [
            {
                "timestamp": "2026-02-03T10:00:00Z",
                "type": "session_meta",
                "payload": {"id": "t", **meta},
            },
            {
                "timestamp": "2026-02-03T10:00:05Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "request_user_input",
                    "call_id": "c1",
                    "arguments": "{}",
                },
            },
            {
                "timestamp": "2026-02-03T10:01:05Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "c1",
                    "output": "yes",
                },
            },
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        events = codex.parse_thread_file(path, [], **scope)
        return [(e.kind, e.tool_name, topic_report._is_human_input(e)) for e in events]

    tui = {"source": "cli", "originator": "codex-tui"}
    call = ("assistant_tool", "AskUserQuestion", False)
    answered = [call, ("tool_result", "AskUserQuestion", True)]
    assert answers(tui) == answered
    assert answers(tui, parent_scope=False, asks_person=True) == answered
    for machine in (
        answers(tui, parent_scope=False),
        answers({"originator": "codex_exec"}),
    ):
        assert machine == [call, ("tool_result", "AskUserQuestion", False)]


def test_adapters_without_a_flag_count_parent_scope_prompts_and_answers():
    is_human = topic_report._is_human_input

    assert is_human(norm("user_prompt", 1))
    assert is_human(norm("tool_result", 1, "ExitPlanMode"))
    assert not is_human(norm("user_prompt", 1, parent_scope=False))
    assert is_human(norm("tool_result", 1, "AskUserQuestion", parent_scope=False))
    assert not is_human(norm("tool_result", 1, "ExitPlanMode", parent_scope=False))
    assert not is_human(norm("tool_result", 1))
    assert not is_human(norm("assistant_text", 1))
    assert not is_human(norm("user_prompt", 1, human_input=False))
    assert is_human(norm("other", 1, human_input=True))


def test_claude_list_content_prompts_reach_the_timeline(tmp_path):
    rows = [
        turn("user", 0, {"type": "text", "text": "start"}),
        turn("assistant", 30, {"type": "text", "text": "working"}),
        turn("user", 90, {"type": "text", "text": "[Request interrupted by user]"}),
    ]
    events = parse_claude(tmp_path, rows)
    session = NormalizedSession(
        harness="claude-code", host="h", sid="s", cwd_slug="x", paths=(PATH,)
    )
    session.events.extend(events)

    tuples, flags, words = topic_report._timeline(session)
    segs = human.session_segments(tuples, flags, topic_report._gap_seconds, words=words)

    assert [e.kind for e in events] == ["user_prompt", "assistant_text", "user_prompt"]
    assert topic_report.api_seconds(tuples) == 30
    assert [
        (s.end - s.start).total_seconds() for s in segs if s.kind == "hands_on"
    ] == [60]


def claude_timeline(tmp_path, *rows):
    session = NormalizedSession(
        harness="claude-code", host="h", sid="s", cwd_slug="x", paths=(PATH,)
    )
    session.events.extend(parse_claude(tmp_path, list(rows)))
    return topic_report._timeline(session)


def hands_on_seconds(tmp_path, *rows) -> float:
    events, flags, _words = claude_timeline(tmp_path, *rows)
    segs = human.session_segments(events, flags, topic_report._gap_seconds)
    return human.measure(human.usable(segs, 10)).hands_on_sec


def test_input_while_a_parallel_tool_still_runs_only_credits_typing(tmp_path):
    start = turn("user", 0, {"type": "text", "text": "start"})
    calls = [
        turn("assistant", 10, use("a", "Read")),
        turn("assistant", 10, use("b", "Bash")),
    ]
    queued = turn("user", 200, {"type": "text", "text": "also this"})
    first, second = turn("user", 20, result("a")), turn("user", 30, result("b"))

    # No word counts are passed, so typing earns nothing here.
    assert hands_on_seconds(tmp_path, start, *calls, first, queued) == 0
    assert hands_on_seconds(tmp_path, start, *calls, first, second, queued) == 170


def test_a_tool_call_with_no_result_does_not_affect_later_turns(tmp_path):
    rows = [
        turn("user", 0, {"type": "text", "text": "start"}),
        turn("assistant", 10, use("lost", "Bash"), use("a", "Read")),
        turn("user", 20, result("a")),
        turn("assistant", 30, use("c", "Read")),
        turn("user", 40, result("c")),
        turn("user", 100, {"type": "text", "text": "next"}),
    ]
    assert hands_on_seconds(tmp_path, *rows) == 60


def test_an_answer_beside_a_running_tool_keeps_its_reading_time(tmp_path):
    rows = [
        turn("user", 0, {"type": "text", "text": "start"}),
        turn("assistant", 10, use("q", "AskUserQuestion"), use("b", "Bash")),
        turn("assistant", 10, use("a", "Read")),
        turn("user", 20, result("a")),
        turn("user", 80, result("q")),
    ]
    assert hands_on_seconds(tmp_path, *rows) == 60


def test_claude_parallel_bash_result_before_the_answer_is_active_time(tmp_path):
    events, _flags, _words = claude_timeline(
        tmp_path,
        turn("assistant", 0, use("b", "Bash")),
        turn("assistant", 0, use("q", "AskUserQuestion")),
        turn("user", 200, result("b")),
        turn("user", 500, result("q")),
    )
    assert topic_report.active_seconds(events) == 200


# --- report -----------------------------------------------------------------

START = T0


def iso(seconds: float) -> str:
    return (START + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def typed(seconds: float, text: str, **extra) -> dict:
    return {
        "type": "user",
        "timestamp": iso(seconds),
        "promptSource": "typed",
        "message": {"content": text},
        **extra,
    }


def reply(seconds: float, text: str, kind: str = "text", **extra) -> dict:
    block = (
        {"type": "text", "text": text}
        if kind == "text"
        else {"type": "tool_use", "id": f"t{seconds}", "name": "Bash", "input": {}}
    )
    return {
        "type": "assistant",
        "timestamp": iso(seconds),
        "message": {"content": [block], "model": "claude-opus-4-1"},
        **extra,
    }


def tool_done(seconds: float, **extra) -> dict:
    return {
        "type": "user",
        "timestamp": iso(seconds),
        "message": {"content": [{"type": "tool_result", "tool_use_id": "x"}]},
        **extra,
    }


def turns(prompts: Sequence[tuple[float, str]], offset: float = 0) -> list:
    rows = []
    for at_sec, text in prompts:
        rows.append(typed(at_sec + offset, text))
        rows.append(reply(at_sec + offset + 30, f"done: {text}"))
    return rows


def write_claude(tmp_path: Path, sid: str, rows: list) -> None:
    path = tmp_path / "archive" / "hosts" / "example-host" / "projects" / "-syn"
    path.mkdir(parents=True, exist_ok=True)
    (path / f"{sid}.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )


def run_report(tmp_path: Path, *args: str, keyword="widget", config_cutoff=None):
    config = tmp_path / "topic-time.json"
    body: dict = {
        "archive_root": str(tmp_path / "archive"),
        "session_analyzer_data": str(tmp_path / "no-db"),
    }
    if config_cutoff is not None:
        body["defaults"] = {"human_cutoff_min": config_cutoff}
    config.write_text(json.dumps(body), encoding="utf-8")
    return subprocess.run(
        [str(TOPIC_TIME), "report", "--keywords", keyword]
        + list(args)
        + ["--config", str(config)],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )


def report_json(tmp_path: Path, *args: str, **kw) -> dict:
    result = run_report(tmp_path, "--json", *args, **kw)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def cell_rows(rendered: str, first: str) -> tuple[list[str], list[str]]:
    """The session table's header cells and the cells of the row starting
    with ``first``."""
    lines = rendered.splitlines()
    header = next(line for line in lines if "Hands-on" in line and "│" in line)
    row = next(line for line in lines if first in line and "│" in line)

    def split(line):
        return [cell.strip() for cell in line.strip().strip("│").split("│")]

    return split(header), split(row)


def rows_by_sid(out: dict) -> dict:
    return {r["sid"]: r for r in out["per_session"]}


PROMPTS = [(0, "widget plan"), (150, "widget tests"), (300, "widget ship")]


def test_report_counts_offset_parallel_sessions_once(tmp_path):
    write_claude(tmp_path, "sess-a", turns(PROMPTS))
    write_claude(tmp_path, "sess-b", turns(PROMPTS, offset=60))

    out = report_json(tmp_path)
    rendered = run_report(tmp_path).stdout

    rows = rows_by_sid(out)
    assert rows["sess-a"]["hands_on_min"] == rows["sess-b"]["hands_on_min"] == 4
    assert out["total_hands_on_min"] == 5  # 30 s → 360 s, not 4 and not 8
    assert out["per_day_hands_on"] == {"2026-02-03": 5}
    # Merged hands-on (30 s → 360 s) covers every half-weight run but 0 → 30.
    assert out["total_supervised_min"] == 0
    # At 1 min the 120 s gaps are away and earn only their ~20 s budgets.
    assert out["hands_on_by_cutoff_min"]["1"] == 1
    assert out["hands_on_by_cutoff_min"]["2"] == 5
    header = next(line for line in rendered.splitlines() if "Session" in line)
    assert "Hands-on" in header and "Supervised" in header
    assert "Hands-on by cutoff: ≤1 min: 1m · ≤2 min: 5m" in rendered
    assert "≤10 min*: 5m" in rendered
    header, total = cell_rows(rendered, "Total")
    assert total[header.index("Hands-on")] == "5m"  # not 4m + 4m


def test_report_supervised_fields(tmp_path):
    rows = [typed(0, "widget build")]
    for second in range(20, 300, 40):
        rows.append(reply(second, "", kind="tool"))
        rows.append(tool_done(second + 20))
    rows.append(reply(300, "widget built"))
    rows.append(typed(310, "widget ship"))
    rows.append(reply(340, "widget shipped"))
    rows.append(typed(400, "widget done"))
    rows.append(reply(430, "widget closed"))
    write_claude(tmp_path, "sess-s", rows)

    out = report_json(tmp_path)
    rendered = run_report(tmp_path).stdout

    row = rows_by_sid(out)["sess-s"]
    assert (row["hands_on_min"], row["supervised_min"]) == (1, 5)
    assert out["total_supervised_min"] == 5
    assert out["per_day_supervised"] == {"2026-02-03": 5}
    assert out["human_cutoff_min"] == 10
    assert (
        "Your time (uncalibrated estimate): hands-on 1m + supervised 5m = 6m"
    ) in rendered
    header, cells = cell_rows(rendered, "sess-s")
    total = cell_rows(rendered, "Total")[1]
    for found in (cells, total):
        assert found[header.index("Hands-on")] == "1m"
        assert found[header.index("Supervised")] == "5m"


def test_cutoff_comes_from_the_flag_then_the_config(tmp_path):
    write_claude(tmp_path, "sess-a", turns(PROMPTS))

    flag = report_json(tmp_path, "--human-cutoff", "1")
    config = report_json(tmp_path, config_cutoff=1)
    both = report_json(tmp_path, "--human-cutoff", "10", config_cutoff=1)

    assert (flag["total_hands_on_min"], flag["human_cutoff_min"]) == (0, 1)
    assert rows_by_sid(flag)["sess-a"]["hands_on_min"] == 0
    # Gaps over the cutoff in use still reach the wider sweep cells.
    assert flag["hands_on_by_cutoff_min"]["2"] == 4
    fraction = report_json(tmp_path, "--human-cutoff", "2.5")
    assert fraction["human_cutoff_min"] == 2.5
    assert fraction["hands_on_by_cutoff_min"]["2.5"] == 4
    assert "≤2.5 min*: 4m" in run_report(tmp_path, "--human-cutoff", "2.5").stdout
    seven = report_json(tmp_path, "--human-cutoff", "7")
    assert seven["hands_on_by_cutoff_min"]["7"] == seven["total_hands_on_min"] == 4
    assert (config["total_hands_on_min"], config["human_cutoff_min"]) == (0, 1)
    assert (both["total_hands_on_min"], both["human_cutoff_min"]) == (4, 10)


def test_the_cutoff_reaches_supervised_time(tmp_path):
    rows = [
        typed(0, "widget build"),
        reply(30, "", kind="tool"),
        tool_done(210),  # a 3-minute silent tool run
        reply(240, "widget built"),
        typed(250, "widget ship"),
        reply(280, "widget shipped"),
    ]
    write_claude(tmp_path, "sess-c", rows)

    default = rows_by_sid(report_json(tmp_path))["sess-c"]
    short = rows_by_sid(report_json(tmp_path, "--human-cutoff", "2"))["sess-c"]

    assert (default["supervised_min"], short["supervised_min"]) == (4, 1)


def test_report_rejects_a_bad_cutoff_and_names_its_source(tmp_path):
    (tmp_path / "archive" / "hosts").mkdir(parents=True)

    flag = run_report(tmp_path, "--human-cutoff", "0")
    config = run_report(tmp_path, config_cutoff=-2)

    assert flag.returncode == config.returncode == 2
    assert "--human-cutoff must be a positive number of minutes, got 0" in flag.stderr
    assert "config defaults.human_cutoff_min must be" in config.stderr
    assert "got -2" in config.stderr


def test_injected_prompts_do_not_count_as_human_input(tmp_path):
    rows = [
        typed(0, "widget plan"),
        reply(30, "widget plan ready"),
        {
            "type": "user",
            "timestamp": iso(330),
            "origin": {"kind": "task-notification"},
            "message": {"content": "<task-notification>widget job done"},
        },
        reply(340, "widget job noted"),
        typed(400, "widget ship"),
        reply(430, "widget shipped"),
    ]
    write_claude(tmp_path, "sess-n", rows)

    row = rows_by_sid(report_json(tmp_path))["sess-n"]

    assert row["hands_on_min"] == 1  # 340 → 400, not 30 → 330 as well


def test_only_time_inside_the_topic_bracket_counts(tmp_path):
    rows = [
        typed(0, "hello"),
        reply(30, "hi"),
        typed(60, "more hello"),
        reply(90, "sure"),
        typed(210, "widget plan"),
        reply(240, "widget plan ready"),
        typed(360, "widget ship"),
        reply(390, "widget shipped"),
        typed(510, "bye"),
        reply(540, "bye"),
    ]
    write_claude(tmp_path, "sess-w", rows)

    row = rows_by_sid(report_json(tmp_path))["sess-w"]

    # 90 → 210 and 240 → 360 are in; 30 → 60 and 390 → 510 are outside.
    assert row["hands_on_min"] == 4


def test_supervised_time_outside_the_bracket_is_left_out(tmp_path):
    rows = [typed(0, "hello")]
    for second in range(20, 200, 20):
        rows.append(reply(second, "", kind="tool"))
        rows.append(tool_done(second + 10))
    rows += [
        reply(200, "done"),
        typed(210, "widget plan"),
        reply(240, "widget plan ready"),
        typed(300, "widget ship"),
        reply(330, "widget shipped"),
    ]
    write_claude(tmp_path, "sess-o", rows)

    row = rows_by_sid(report_json(tmp_path))["sess-o"]

    # The three minutes of tool work before the first widget prompt end
    # outside the bracket; only the 30 s reply inside it is supervised.
    assert row["supervised_min"] == 0
    assert row["hands_on_min"] == 1


def test_a_branch_match_credits_the_whole_session(tmp_path):
    branch = {"gitBranch": "widget-12"}
    rows = [
        typed(0, "start", **branch),
        reply(30, "started", **branch),
        typed(150, "go on", **branch),
        reply(180, "going", **branch),
        typed(300, "is widget-12 done", **branch),
        reply(330, "yes", **branch),
    ]
    write_claude(tmp_path, "sess-b", rows)

    row = rows_by_sid(report_json(tmp_path, keyword="widget-12"))["sess-b"]

    assert row["confidence"] == "branch_attr"
    assert row["hands_on_min"] == 4


def test_incidental_sessions_add_no_human_time(tmp_path):
    write_claude(tmp_path, "sess-a", turns(PROMPTS))
    chatter = []
    for index in range(35):
        text = "widget aside" if index in (10, 20) else f"note {index}"
        chatter.append(typed(4000 + index * 120, text))
        chatter.append(reply(4000 + index * 120 + 30, "noted"))
    write_claude(tmp_path, "sess-i", chatter)

    out = report_json(tmp_path)

    rows = rows_by_sid(out)
    assert rows["sess-i"]["confidence"] == "incidental"
    assert rows["sess-i"]["hands_on_min"] == 0
    assert out["total_hands_on_min"] == 4
    assert out["hands_on_by_cutoff_min"]["10"] == 4


def test_the_cutoff_cell_matches_the_total_across_days(tmp_path):
    day_two = 86400
    rows = turns([(0, "widget plan"), (119 + 30, "widget tests")])
    rows += turns([(day_two, "widget more"), (day_two + 119 + 30, "widget ship")])
    write_claude(tmp_path, "sess-d", rows)

    out = report_json(tmp_path)

    # Day two also gets the overnight gap's ~23 s reading-and-typing budget.
    assert out["per_day_hands_on"] == {"2026-02-03": 1, "2026-02-04": 2}
    assert out["hands_on_by_cutoff_min"]["10"] == out["total_hands_on_min"] == 3


def test_no_kept_sessions_prints_no_your_time_line(tmp_path):
    write_claude(tmp_path, "sess-x", turns([(0, "nothing here")]))

    assert "Your time (" not in run_report(tmp_path).stdout


def test_queued_input_during_unfinished_tool_only_credits_typing():
    p1, p2 = ev(0, "user_prompt"), ev(550, "user_prompt")
    events = [p1, ev(10, "assistant_tool", "Bash"), p2]
    hands_on, supervised = minutes(segments(events, [p1, p2], words={p2: 6}))
    assert hands_on == pytest.approx(human.type_seconds(6) / 60)
    assert supervised == 0


def test_api_bracket_excludes_calls_started_before_topic():
    first = ev(120, "assistant_text")
    last = ev(240, "assistant_text")
    events = [ev(0, "user_prompt"), first, ev(180, "user_prompt"), last]
    assert topic_report.api_seconds_bracketed(events, first[0], last[0]) == 60
    assert topic_report.per_day_api(events, first[0], last[0]) == {"2026-02-03": 60}
