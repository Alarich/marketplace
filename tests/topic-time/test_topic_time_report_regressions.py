from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "topic-time"))

import report  # noqa: E402
from topic_time import human, render  # noqa: E402
from topic_time.adapters import claude  # noqa: E402
from topic_time.adapters.model import (  # noqa: E402
    NormalizedEvent,
    NormalizedSession,
    SessionDescriptor,
    TextSurface,
    UsageBundle,
)

UTC = timezone.utc
START = datetime(2026, 2, 1, tzinfo=UTC)
SOURCE = Path("session.jsonl")


def _event(seconds, kind, tool="", duration_ms=0, origin=START):
    return origin + timedelta(seconds=seconds), SOURCE, 0, kind, duration_ms, tool


def _normalized(seconds, kind, text="", model=None, tokens=0):
    surfaces = ()
    if text:
        where = {"user_prompt": "prompt", "other": "session_name"}[kind]
        surfaces = (TextSurface(text, where),)
    return NormalizedEvent(
        START + timedelta(seconds=seconds),
        SOURCE,
        int(seconds * 100),
        kind,
        text_surfaces=surfaces,
        model=model,
        usage=UsageBundle(input=tokens) if tokens else None,
    )


def _set_sessions(monkeypatch, sessions):
    descriptors = [
        SessionDescriptor(harness, "host", sid, "", (SOURCE,))
        for sid, (harness, _) in sessions.items()
    ]
    parsed = {
        sid: NormalizedSession(harness, "host", sid, "", (SOURCE,), events=events)
        for sid, (harness, events) in sessions.items()
        if events is not None
    }
    monkeypatch.setattr(report, "_discover_descriptors", lambda: descriptors)
    # SOURCE does not exist, so skip the raw search and per-file parsing.
    monkeypatch.setattr(
        report, "_sessions_to_parse", lambda found, *_: list(range(len(found)))
    )
    monkeypatch.setattr(report, "split_adapter", lambda desc: None)

    def parse(desc, **_):
        session = parsed.get(desc.sid)
        # A search drops the text of the session it is given.
        return session and replace(session)

    monkeypatch.setattr(report, "parse_session_descriptor", parse)
    monkeypatch.setattr(report, "load_sessions_db_index", dict)


def test_parallel_result_does_not_replace_question_as_supervision_anchor():
    events = [
        _event(0, "user_prompt"),
        _event(60, "assistant_tool", "AskUserQuestion"),
        _event(70, "tool_result"),
        _event(72, "tool_result", "AskUserQuestion"),
    ]
    segments = human.session_segments(
        events, [True, False, False, True], report._gap_seconds
    )
    assert human.measure(segments).supervised_sec == 60


def test_supervised_and_daily_measurement_at_datetime_limits():
    origin = datetime.min.replace(tzinfo=UTC)
    events = [
        _event(0, "user_prompt", origin=origin),
        _event(60, "assistant_text", origin=origin),
        _event(65, "user_prompt", origin=origin),
    ]
    segments = human.session_segments(events, [True, False, True], report._gap_seconds)
    assert human.measure(segments).supervised_sec == 60

    end = datetime.max.replace(tzinfo=UTC)
    segment = human.Segment(end - timedelta(seconds=60), end, 1.0, human.HANDS_ON)
    assert human.in_window(segment, None, end)
    assert human.in_window(segments[0], origin, None)
    assert human.measure([segment]).per_day_hands_on == {"9999-12-31": 60}


def test_cutoff_sweep_preserves_two_nearly_identical_cutoffs():
    segment = human.Segment(
        START, START + timedelta(seconds=600), 1.0, human.HANDS_ON, 60
    )
    results = human.sweep([segment], 9.999999)
    assert results["9.999999"] == 1
    assert results["10"] == 10


def test_topic_extension_crosses_simultaneous_events():
    events = [
        _event(0, "user_prompt"),
        _event(60, "assistant_tool"),
        _event(60, "assistant_tool"),
        _event(120, "tool_result"),
    ]
    assert report.extend_active_window(events, START) == events[-1][0]


@pytest.mark.parametrize("gap", [0.2, 0.5])
def test_topic_extension_crosses_sub_second_gaps(gap):
    events = [
        _event(0, "user_prompt"),
        _event(10, "assistant_text"),
        _event(10 + gap, "assistant_tool"),
        _event(3600, "tool_result"),
    ]
    assert report.extend_active_window(events, START) == events[-1][0]


def test_rapid_events_add_up_before_rounding():
    events = [_event(0, "user_prompt")]
    events += [_event(i * 0.4, "assistant_tool") for i in range(1, 101)]
    day = START.date().isoformat()
    assert report.active_seconds(events) == 40
    assert report.per_day_gaps(events) == {day: 40}

    turns = [_event(i * 0.4, "user_prompt") for i in range(0, 101, 2)]
    turns += [_event(i * 0.4, "assistant_text") for i in range(1, 101, 2)]
    turns.sort(key=lambda event: event[0])
    assert report.api_seconds(turns) == 20
    assert report.per_day_api(turns, turns[0][0], turns[-1][0]) == {day: 20}


def _human_time(*rows):
    """Hands-on and supervised seconds of (seconds, kind, tool, words, scope) rows.

    Launching `Agent` leaves it running until its result, as in a real log.
    A path as scope puts the row in that subagent's own log.
    """
    session = NormalizedSession("claude-code", "host", "s", "", (SOURCE,))
    for line, (seconds, kind, tool, words, main) in enumerate(rows):
        launched = tool == "Agent" and kind == "assistant_tool"
        session.events.append(
            NormalizedEvent(
                START + timedelta(seconds=seconds),
                main if isinstance(main, Path) else SOURCE,
                line,
                kind,
                text_surfaces=(TextSurface("word " * words, "assistant"),),
                tool_name="" if tool == "Agent" and not launched else tool,
                parent_scope=main is True,
                tool_calls=(("a", "Agent"),) if launched else (),
                tool_results=("a",) if tool == "Agent" and not launched else (),
            )
        )
    events, flags, words = report._timeline(session)
    segments = human.session_segments(events, flags, report._gap_seconds, words=words)
    measured = human.measure(human.usable(segments, 10))
    return round(measured.hands_on_sec), round(measured.supervised_sec)


PROMPT = (0, "user_prompt", "", 0, True)
LAUNCH = (5, "assistant_tool", "Agent", 0, True)
BACKGROUND = (PROMPT, LAUNCH, (6, "tool_result", "Agent", 0, True))
REPLY = (10, "assistant_text", "", 0, True)
SUB_ASKS = (400, "assistant_tool", "AskUserQuestion", 0, False)
SUB_ANSWER = (420, "tool_result", "AskUserQuestion", 0, False)


def test_background_subagent_text_is_not_the_agents_reply():
    # 5,000 words from the subagent would excuse any slow reaction.
    text = (65, "assistant_text", "", 5000, False)

    # Reading starts at the main reply, and the slow reaction is judged from it.
    assert _human_time(*BACKGROUND, REPLY, text, (75, "user_prompt", "", 0, True)) == (
        65,
        5,
    )
    # The main agent never stopped: the subagent's text is not a reason to react.
    working = (12, "assistant_tool", "Read", 0, True)
    assert _human_time(
        *BACKGROUND, working, text, (75, "user_prompt", "", 0, True)
    ) == (0, 0)


def test_foreground_subagent_text_is_not_a_reply():
    text = (65, "assistant_text", "", 5000, False)
    second, third = (75, "user_prompt", "", 0, True), (300, "user_prompt", "", 0, True)

    assert _human_time(PROMPT, LAUNCH, text, second) == (0, 0)
    # Still running since before the previous input.
    assert _human_time(PROMPT, LAUNCH, second, text, third) == (0, 0)


@pytest.mark.parametrize("launch", [(PROMPT, LAUNCH), (*BACKGROUND, REPLY)])
def test_a_subagents_question_to_the_person_counts_like_the_main_agents(launch):
    text = (390, "assistant_text", "", 5000, False)

    hands_on, supervised = _human_time(*launch, text, SUB_ASKS, SUB_ANSWER)

    assert hands_on == 20
    # A fast answer: the agent work before the question was watched.
    assert supervised > 0


def test_a_subagents_question_nobody_answered_is_not_a_wait():
    closed = (*SUB_ANSWER[:2], "", 0, False)
    prompt = (430, "user_prompt", "", 0, True)

    assert _human_time(PROMPT, LAUNCH, SUB_ASKS, closed, prompt) == (0, 0)


def test_a_parallel_subagents_result_leaves_a_question_open():
    other = (410, "tool_result", "", 0, Path("agent-2.jsonl"))

    asked = _human_time(PROMPT, LAUNCH, SUB_ASKS, other, SUB_ANSWER)

    assert asked == _human_time(PROMPT, LAUNCH, SUB_ASKS, SUB_ANSWER)
    assert asked[0] == 20


def test_user_command_gaps_are_not_agent_time():
    events = [
        _event(0, "user_prompt"),
        _event(60, "assistant_text"),
        _event(36000, "user_command"),
        _event(36030, "user_command"),
        _event(36060, "user_prompt"),
        _event(36100, "assistant_text"),
    ]
    assert report.active_seconds(events) == 100


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        ({"cache_creation_input_token_cost_above_1hr": 7.0}, 4 * 3.0 + 6 * 7.0),
        ({}, 4 * 3.0 + 6 * 2 * 1.0),
    ],
)
def test_one_hour_cache_writes_use_their_own_rate(monkeypatch, price, expected):
    base = {"input_cost_per_token": 1.0, "cache_creation_input_token_cost": 3.0}
    monkeypatch.setattr(report, "_PRICING_CACHE", {"m": {**base, **price}})
    event = NormalizedEvent(
        START,
        SOURCE,
        1,
        "assistant_text",
        model="m",
        usage=UsageBundle(cache_creation=10, cache_creation_1h=6),
    )
    assert report._event_cost_usd(event, "claude-code") == expected


def test_pi_title_does_not_anchor_bracket_before_fractional_prompt(monkeypatch):
    _set_sessions(
        monkeypatch,
        {
            "pi-session": (
                "pi",
                [
                    _normalized(0, "other", "example-feature"),
                    _normalized(60, "user_prompt", "unrelated"),
                    _normalized(120, "assistant_text"),
                    _normalized(300.25, "user_prompt", "example-feature"),
                    _normalized(370, "assistant_text"),
                ],
            ),
        },
    )
    result = report.run_report(["example-feature"], None, None)
    row = result["per_session"][0]
    assert row["active_min"] == 1
    assert row["wall_min"] == 1


def test_time_deduplicates_ids_and_reports_parse_failure(monkeypatch):
    _set_sessions(
        monkeypatch,
        {
            "healthy": (
                "claude-code",
                [
                    _normalized(0, "user_prompt"),
                    _normalized(70, "assistant_text"),
                ],
            ),
            "unreadable": ("pi", None),
        },
    )
    result = report.run_time(["healthy", "healthy", "unreadable"])
    assert [row["sid"] for row in result["per_session"]] == ["healthy"]
    assert result["total_active_min"] == 1
    assert result["missing"] == ["unreadable"]


def test_report_before_excludes_sessions_starting_on_the_end_date(monkeypatch):
    _set_sessions(
        monkeypatch,
        {
            sid: (
                "claude-code",
                [
                    _normalized(start, "user_prompt", "example-feature"),
                    _normalized(start + 70, "assistant_text"),
                ],
            )
            for sid, start in [("prior", -86400), ("included", 0), ("end-date", 86400)]
        },
    )
    result = report.run_report(
        ["example-feature"], START, None, before_raw="2026-02-02"
    )
    assert [row["sid"] for row in result["per_session"]] == ["included"]


def test_claude_mixed_model_cost_and_bad_rates_are_handled_per_usage(monkeypatch):
    _set_sessions(
        monkeypatch,
        {
            "session": (
                "claude-code",
                [
                    _normalized(0, "user_prompt", "example-feature"),
                    _normalized(60, "assistant_text", model="one", tokens=3),
                    _normalized(65, "assistant_text", model="broken", tokens=5),
                    _normalized(70, "assistant_text", model="two", tokens=2),
                ],
            ),
        },
    )
    monkeypatch.setattr(
        report,
        "_PRICING_CACHE",
        {
            "one": {"input_cost_per_token": 0.1},
            "two": {"input_cost_per_token": 0.01},
            "broken": {"input_cost_per_token": 0.2, "output_cost_per_token": "n/a"},
        },
    )
    result = report.run_report(["example-feature"], None, None)
    assert result["total_cost_usd"] == 0.32
    assert result["total_cost_unpriced"]


def test_tiny_session_costs_accumulate_before_rounding(monkeypatch):
    _set_sessions(
        monkeypatch,
        {
            str(index): (
                "claude-code",
                [
                    _normalized(0, "user_prompt", "example-feature"),
                    _normalized(70, "assistant_text", model="tiny", tokens=1),
                ],
            )
            for index in range(10)
        },
    )
    monkeypatch.setattr(
        report, "_PRICING_CACHE", {"tiny": {"input_cost_per_token": 0.00004}}
    )
    result = report.run_report(["example-feature"], None, None)
    assert result["total_cost_usd"] == 0.0004


def test_report_markdown_preserves_rows_and_floors_cost_lower_bounds(monkeypatch):
    monkeypatch.setattr(render, "_render_session_table", lambda _: "┌─┐\n│a│\n└─┘")
    monkeypatch.setattr(render, "_archive_root", lambda: None)
    assert "```text\n┌─┐\n│a│\n└─┘\n```" in render.render_markdown({})
    assert render._fmt_currency(10.60, True) == "≥$10"
    assert render._fmt_currency(1.239, True) == "≥$1.23"


def test_future_archive_sync_has_nonnegative_age(monkeypatch, tmp_path):
    meta = tmp_path / "hosts" / "host" / ".meta"
    meta.mkdir(parents=True)
    (meta / "last-sync.json").write_text('{"completed":"9999-12-31T23:59:59Z"}')
    monkeypatch.setattr(render, "_archive_root", lambda: tmp_path)
    assert render._render_archive_freshness_line({}) == "Archive last synced 0 min ago"


def test_reported_duration_can_overlap_both_bracket_edges():
    events = [_event(0, "user_prompt"), _event(60, "tool_result", duration_ms=60000)]
    lo, hi = START + timedelta(seconds=10), START + timedelta(seconds=40)
    assert report.claude_reported_seconds(events, lo, hi) == 30
    assert report.per_day_claude_reported(events, lo, hi) == {"2026-02-01": 30}


def test_fractional_reported_spans_sum_before_rounding():
    events = [_event(0, "user_prompt")] + [
        _event(index, "tool_result", duration_ms=500) for index in range(1, 121)
    ]
    assert report.claude_reported_seconds(events, START, events[-1][0]) == 60
    assert report.per_day_claude_reported(events, START, events[-1][0]) == {
        "2026-02-01": 60,
    }


def test_lower_density_threshold_admits_sparse_matched_bracket(monkeypatch):
    events = [_normalized(0, "user_prompt", "example-feature")]
    events.extend(_normalized(i, "user_prompt", "unrelated") for i in range(1, 99))
    events.append(_normalized(120, "user_prompt", "example-feature"))
    _set_sessions(monkeypatch, {"sparse": ("claude-code", events)})
    assert report.run_report(["example-feature"], None, None)["kept"] == 0
    result = report.run_report(["example-feature"], None, None, density_threshold=0.01)
    assert result["per_session"][0]["confidence"] == "low"
    assert result["total_active_min"] == 2


def test_progress_reply_followed_by_tool_result_is_not_a_stop():
    events = [
        _event(0, "user_prompt"),
        _event(60, "assistant_text"),
        _event(64, "tool_result"),
        _event(68, "user_prompt"),
    ]
    segments = human.session_segments(
        events, [True, False, False, True], report._gap_seconds
    )
    assert human.measure(segments).supervised_sec == 0


def test_show_and_time_reject_empty_parse_with_read_failure(monkeypatch):
    from topic_time.adapters.model import AdapterWarning

    descriptor = SessionDescriptor("codex", "host", "unreadable", "", (SOURCE,))
    session = NormalizedSession(
        "codex",
        "host",
        "unreadable",
        "",
        (SOURCE,),
        warnings=[AdapterWarning(SOURCE, 0, "read_failed", "EOFError")],
    )
    monkeypatch.setattr(report, "_discover_descriptors", lambda _: [descriptor])
    monkeypatch.setattr(report, "parse_session_descriptor", lambda *a, **k: session)
    assert report.run_show("unreadable", 1)["missing"]
    monkeypatch.setattr(report, "_discover_descriptors", lambda: [descriptor])
    assert report.run_time(["unreadable"])["missing"] == ["unreadable"]


def _kept(monkeypatch, keyword, text):
    _set_sessions(
        monkeypatch,
        {
            "session": (
                "claude-code",
                [
                    _normalized(0, "user_prompt", text),
                    _normalized(70, "assistant_text"),
                ],
            ),
        },
    )
    return report.run_report([keyword], None, None)["kept"]


def test_ticket_keyword_does_not_match_a_longer_key(monkeypatch):
    for text in ("fix DEMO-10", "fix XDEMO-1", "fix 2DEMO-1"):
        assert _kept(monkeypatch, "DEMO-1", text) == 0, text
    for text in (
        "fix DEMO-1.",
        "(demo-1)",
        "feat/DEMO-1-change",
        "DEMO-10 blocks DEMO-1",
        '{"body": "done\\nDEMO-1"}',
    ):
        assert _kept(monkeypatch, "DEMO-1", text) == 1, text
    # Words that only look like a key keep matching their lettered variants.
    assert _kept(monkeypatch, "gpt-4", "try gpt-4o") == 1
    assert _kept(monkeypatch, "pric", "repricing") == 1


def test_longer_key_adds_no_mentions_to_a_shorter_keyword(monkeypatch):
    events = [
        _normalized(0, "user_prompt", "DEMO-1"),
        _normalized(10, "user_prompt", "DEMO-10"),
        _normalized(20, "user_prompt", "DEMO-10"),
    ]
    _set_sessions(monkeypatch, {"session": ("claude-code", events)})
    (row,) = report.run_candidates(["DEMO-1", "DEMO-10"], None, None)
    assert row["matched_keyword_counts"] == {"demo-1": 1, "demo-10": 2}


def test_ticket_keyword_does_not_match_a_longer_key_in_the_cwd(monkeypatch):
    _set_sessions(
        monkeypatch, {"session": ("claude-code", [_normalized(0, "user_prompt", "hi")])}
    )
    for cwd, count in [("/synthetic/demo-10", 0), ("/synthetic/demo-1", 1)]:
        monkeypatch.setattr(report, "_cwd_from_metadata", lambda *_, cwd=cwd: cwd)
        assert len(report.run_candidates(["DEMO-1"], None, None)) == count
    rows = report.run_candidates(["DEMO-1", "synthetic"], None, None)
    assert rows[0]["matched_keywords"] == ["demo-1", "synthetic"]
    monkeypatch.setattr(report, "_cwd_from_metadata", lambda *_: "/synthetic/demo-10")
    rows = report.run_candidates(["DEMO-1", "synthetic"], None, None)
    assert rows[0]["matched_keywords"] == ["synthetic"]


def test_ticket_snippet_centres_on_the_matching_key():
    text = "DEMO-10 " + "filler " * 100 + "DEMO-1 here"
    assert "DEMO-1 here" in report._build_snippet(text, "demo-1")


def test_daily_active_time_rounds_after_summing_fractional_gaps():
    events = [_event(index * 0.6, "assistant_tool") for index in range(61)]
    bounds = events[0][0], events[-1][0]
    assert report.active_seconds_bracketed(events, *bounds) == 36
    assert report.per_day_gaps_bracketed(events, *bounds) == {"2026-02-01": 36}


def test_oversized_token_count_does_not_abort_the_report(monkeypatch):
    record = {"message": {"usage": {"input_tokens": 10**400, "output_tokens": 3}}}
    damaged = NormalizedEvent(
        START + timedelta(seconds=70),
        SOURCE,
        2,
        "assistant_text",
        model="demo",
        usage=claude._usage_by_model(record, "demo")[0][1],
    )
    _set_sessions(
        monkeypatch,
        {
            "session": (
                "claude-code",
                [_normalized(0, "user_prompt", "example-feature"), damaged],
            )
        },
    )
    rates = {"input_cost_per_token": 0.1, "output_cost_per_token": 0.1}
    monkeypatch.setattr(report, "_PRICING_CACHE", {"demo": rates})
    result = report.run_report(["example-feature"], None, None)
    assert result["total_cost_usd"] == 0.3


def _correlated(seconds, kind, calls=(), results=(), tool=""):
    return NormalizedEvent(
        START + timedelta(seconds=seconds),
        SOURCE,
        int(seconds * 10),
        kind,
        tool_name=tool,
        tool_calls=calls,
        tool_results=results,
    )


def _active(*events):
    session = NormalizedSession("codex", "host", "sid", "", (SOURCE,))
    session.events.extend(events)
    return report.active_seconds(report._event_tuples(session))


def test_question_sibling_tool_runtime_is_active_time():
    calls = (("bash", "Bash"), ("ask", "AskUserQuestion"))
    dispatch = _correlated(0, "assistant_tool", calls, tool="AskUserQuestion")
    answer = _correlated(500, "tool_result", results=("ask",), tool="AskUserQuestion")
    bash = _correlated(200, "tool_result", results=("bash",))
    assert _active(dispatch, bash, answer) == 200
    # A result that is not known to belong to another tool stays a wait.
    unanswered = _correlated(200, "tool_result", results=("ask",))
    shared = _correlated(200, "tool_result", results=("bash", "ask"))
    unknown = _correlated(200, "tool_result")
    for result in (unanswered, shared, unknown):
        assert _active(dispatch, result) == 0


def test_copilot_namespace_prices_only_unresolved_copilot_usage(monkeypatch):
    _set_sessions(
        monkeypatch,
        {
            sid: (
                harness,
                [
                    _normalized(0, "user_prompt", "example-feature"),
                    _normalized(70, "assistant_text", model=model, tokens=10),
                ],
            )
            for sid, harness, model in [
                ("fallback", "copilot", "copilot-only"),
                ("claude", "claude-code", "copilot-only"),
                ("standard", "copilot", "both"),
            ]
        },
    )
    monkeypatch.setattr(
        report,
        "_PRICING_CACHE",
        {
            "github_copilot/copilot-only": {"input_cost_per_token": 0.02},
            "github_copilot/both": {"input_cost_per_token": 0.03},
            "openai/both": {"input_cost_per_token": 0.01},
        },
    )
    result = report.run_report(["example-feature"], None, None)
    costs = {
        row["sid"]: (row["cost_usd"], row["cost_unpriced"])
        for row in result["per_session"]
    }
    assert costs == {
        "fallback": (0.2, False),
        "claude": (0.0, True),
        "standard": (0.1, False),
    }
    assert (
        report._compute_cost_usd_raw(
            {"input": 1}, ["github_copilot/copilot-only"], harness="claude-code"
        )
        == 0.02
    )
    assert (
        report._compute_cost_usd_raw(
            {"input": 1}, ["copilot-only"], "github_copilot", harness="claude-code"
        )
        == 0.02
    )


def test_resumed_session_ends_at_its_last_event_not_the_indexed_one():
    first = datetime(2026, 2, 1, 10, tzinfo=timezone.utc)
    last = datetime(2026, 2, 1, 12, tzinfo=timezone.utc)
    events = [
        (moment, Path("s.jsonl"), 1, "user_prompt", 0, "", False, False, False)
        for moment in (first, last)
    ]
    stale, newer = "2026-02-01T10:05:00Z", "2026-02-01T12:30:00Z"
    assert report._ended_at({"ended_at": stale}, events, None) == report._fmt_iso(last)
    assert report._ended_at({"ended_at": newer}, events, None) == newer
    assert report._ended_at({"ended_at": stale}, [], None) == stale
    assert report._ended_at(None, [], first) == report._fmt_iso(first)


def test_prompts_to_subagents_are_not_the_persons_prompts():
    agent_prompt = _normalized(20, "user_prompt", "check pricing again")
    session = NormalizedSession(
        "claude-code",
        "host",
        "session",
        "",
        (SOURCE,),
        events=[
            _normalized(0, "user_prompt", "fix the login page"),
            replace(agent_prompt, parent_scope=False),
            _normalized(40, "user_prompt", "pricing next"),
        ],
    )
    session.events = [report._searched(e, ["pricing"]) for e in session.events]
    row, *_ = report._candidate_row(
        session, "session", None, "", None, None, ["pricing"]
    )
    assert (row["user_prompt_match_count"], row["user_prompt_count"]) == (1, 2)
    assert row["match_count"] == 2
    assert row["last_prompt"] == "pricing next"


def test_show_leaves_out_prompts_written_for_subagents(monkeypatch):
    descriptor = SessionDescriptor("claude-code", "host", "s", "", (SOURCE,))
    session = NormalizedSession(
        "claude-code",
        "host",
        "s",
        "",
        (SOURCE,),
        events=[
            _normalized(0, "user_prompt", "typed"),
            replace(_normalized(5, "user_prompt", "brief"), parent_scope=False),
        ],
    )
    monkeypatch.setattr(report, "_discover_descriptors", lambda _: [descriptor])
    monkeypatch.setattr(report, "parse_session_descriptor", lambda *a, **k: session)
    assert [row["text"] for row in report.run_show("s", 5)["samples"]] == ["typed"]


def test_session_table_prints_the_whole_id():
    from topic_time.render import _render_session_table

    sid = "00000000-0000-4000-8000-000000000001"
    row = {"sid": sid, "host": "h", "confidence": "high", "active_min": 1}
    assert sid in _render_session_table({"per_session": [row]})
