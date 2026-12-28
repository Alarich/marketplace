"""Durations, human time, tokens and cost of whole sessions, worked out by hand."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from topic_sessions import (
    CLIENTS,
    HOST,
    REQUEST,
    START,
    call,
    codex_meta,
    codex_row,
    codex_rows,
    only_timeline,
    pi_entries,
    pi_header,
    reply,
    report,
    result,
    rows_by_sid,
    stamp,
    times,
    typed,
    write_claude,
    write_codex,
    write_opencode,
    write_pi,
    write_rows,
    write_session,
    write_subagent,
)

DAY = "2026-03-10"
HALF_MINUTE_READ = "gearbox " + "word " * 118  # 119 of 238 words a minute
HALF_MINUTE_TYPED = "gearbox " + "word " * 25  # 26 of 52 words a minute

STEPS = [
    (0, "prompt", "gearbox plan"),
    (300, "call", "make"),  # thinking up to 300 s counts: 300
    (1200, "result", "built"),  # a tool counts at any length: 900
    (1500, "reply", "gearbox ready"),  # 300 s after a tool result: 300
    (1650, "prompt", "gearbox next"),  # the person's time
    (1951, "call", "make"),  # 301 s: idle
    (1960, "result", "built"),  # 9
    (1990, "reply", HALF_MINUTE_READ),  # 30
    (2050, "prompt", "gearbox more"),  # the person's, though it is under 75 s
    (2070, "ask", "which"),  # 20
    (2670, "answer", "this"),  # the person's
    (2700, "reply", HALF_MINUTE_READ),  # 30
    (3301, "prompt", HALF_MINUTE_TYPED),  # the person's
    (3376, "reply", "gearbox shipped"),  # 75
]


@pytest.mark.parametrize("client", CLIENTS)
def test_the_same_work_takes_the_same_time_in_every_client(archive, client):
    write_session(archive, client, "s", STEPS)

    out = report.run_report(["gearbox"], None, None)

    (row,) = out["per_session"]
    assert (row["harness"], row["confidence"]) == (client, "dominant")
    # Agent 300+900+300+9+30+20+30+75 = 1664 s. Model 300+300+30+20+30+75 = 755 s.
    assert times(row) == (27, 12, 56)
    assert row["session_totals"]["active_min"] == 27
    # 150 + 60 + 600 s in full. The gap of 601 s is over the cutoff of 10 minutes
    # and earns 20 s to get oriented, 30 s to read and 30 s to type: 890 s.
    assert row["hands_on_min"] == 14
    # A reaction after 150 s earns half of 300 + 300 s; the silent 900 s are left
    # out. One within 30 s of reading and typing earns all of 9 + 30 s. The others
    # took more than 5 minutes: 339 s.
    assert row["supervised_min"] == 5
    assert out["hands_on_by_cutoff_min"] == {
        # 23 + 60 + 21 + 80 s: gaps over the cutoff earn only their budget.
        "1": 3,
        "2": 3,
        "3": 5,
        "5": 5,
        "10": 14,
        "15": 23,  # 150 + 60 + 600 + 601 s
    }
    # Four replies, one request each.
    assert row["tokens"] == {key: 4 * count for key, count in REQUEST.items()}
    assert row["cost_usd"] == 19.2
    assert row["cost_unpriced"] is False
    assert (row["started_at"], row["ended_at"]) == (stamp(0), stamp(3376))
    # One session on one day: every total is its row.
    for name in ("active", "api", "wall"):
        assert out[f"total_{name}_min"] == row[f"{name}_min"]
        assert out[f"per_day_{name}"] == {DAY: row[f"{name}_min"]}
    for name in ("hands_on", "supervised"):
        assert out[f"total_{name}_min"] == row[f"{name}_min"]
        assert out[f"per_day_{name}"] == {DAY: row[f"{name}_min"]}
    assert out["total_tokens"] == row["tokens"]
    assert out["total_cost_usd"] == 19.2


@pytest.mark.parametrize("client", CLIENTS)
def test_time_and_show_agree_with_the_report(archive, client):
    write_session(archive, client, "s", STEPS)

    out = report.run_time(["s"])
    shown = report.run_show("s", 2)

    assert times(out["per_session"][0]) == (27, 12, 56)
    assert (out["total_active_min"], out["total_api_min"]) == (27, 12)
    assert (out["per_day"], out["per_day_api"]) == ({DAY: 27}, {DAY: 12})
    assert (shown["active_min"], shown["wall_min"]) == (27, 56)
    assert shown["cwd"] == ("/synthetic/repo")
    assert [sample["ts"] for sample in shown["samples"]] == [stamp(0), stamp(3301)]


@pytest.mark.parametrize(
    ("before", "after", "gap", "counted"),
    [
        ("prompt", "reply", 300, 300),
        ("prompt", "reply", 301, 0),
        ("result", "call", 300, 300),
        ("result", "reply", 301, 0),
        ("reply", "call", 75, 75),
        ("reply", "call", 76, 0),
        ("call", "prompt", 75, 75),
        ("call", "prompt", 76, 0),
        ("result", "prompt", 75, 75),
        ("result", "prompt", 76, 0),
        ("prompt", "prompt", 75, 75),
        ("prompt", "prompt", 76, 0),
        ("call", "result", 86400, 86400),
        ("reply", "prompt", 1, 0),
    ],
)
def test_a_gap_counts_up_to_the_limit_of_its_kind(archive, before, after, gap, counted):
    record = {
        "prompt": lambda at: typed(at, "gearbox"),
        "reply": lambda at: reply(at, "gearbox"),
        "call": call,
        "result": result,
    }
    rows = [record[before](0), record[after](gap)]
    write_claude(archive, "s", rows)

    events = only_timeline()

    assert report.active_seconds(events) == counted
    is_model = before in ("prompt", "result") and after in ("reply", "call")
    assert report.api_seconds(events) == (counted if is_model else 0)
    # The bracket of a topic ends where the work does.
    end = START + timedelta(seconds=gap)
    assert report.extend_active_window(events, START) == (end if counted else START)


def test_only_the_part_of_a_session_about_the_topic_counts(archive):
    write_claude(
        archive,
        "s",
        [
            typed(0, "something else"),
            call(100),
            result(400, "gearbox log", toolUseResult={"totalDurationMs": 300_000}),
            reply(430, "unrelated"),
            typed(460, "go on"),
            call(500),
            result(700, toolUseResult={"totalDurationMs": 350_000}),
            reply(720, "gearbox fixed"),
            {"type": "system", "timestamp": stamp(730), "durationMs": 5000},
            reply(805, "all done"),
            typed(1000, "something new"),
            reply(1030, "yes"),
        ],
    )

    out = report.run_report(["gearbox"], None, None)

    (row,) = out["per_session"]
    # From the first match at 400 to 805: the last match at 720, and what the agent
    # went on to do until the person spoke again.
    assert row["bracket_end_ts"] == stamp(805)
    assert row["right_bracket_extended"] is True
    # 30 + 40 + 200 + 20 + 10 + 75 s, of which the model 30 + 40 + 20 s.
    assert times(row) == (6, 1, 6)
    # The tool says 350 s, but 50 s of them are before the topic: 300 + 5 s.
    assert row["claude_reported_min"] == 5
    # The whole: 100+300+30+40+200+20+10+75+30 s, 100+30+40+20+30 s, 300+350+5 s.
    assert row["session_totals"] == {
        "active_min": 13,
        "api_min": 3,
        "claude_reported_min": 10,
        "wall_min": 17,
    }
    assert out["total_active_min"] == 6
    assert out["total_claude_reported_min"] == 5
    assert out["total_wall_min"] == 6


@pytest.mark.parametrize(
    ("record", "seconds"),
    [
        ({"toolUseResult": {"totalDurationMs": 60_000, "durationMs": 120_000}}, 60),
        ({"toolUseResult": {"durationMs": 120_000, "durationSeconds": 180}}, 120),
        ({"toolUseResult": {"durationSeconds": 180.5}}, 180),
        ({"toolUseResult": {"durationMs": True, "durationSeconds": 240}}, 240),
        ({"toolUseResult": {"totalDurationMs": -1, "durationMs": 60_000}}, 60),
        ({"toolUseResult": {"durationMs": float("nan")}}, 0),
        ({"toolUseResult": {"durationSeconds": 1e308}}, 0),
        ({"toolUseResult": "a text"}, 0),
        ({"durationMs": 60_000}, 0),  # only a system record says its own time there
        ({}, 0),
    ],
)
def test_the_time_a_tool_reports_for_itself(archive, record, seconds):
    rows = [typed(0, "gearbox"), call(10), result(400, "gearbox", **record)]
    write_claude(archive, "s", rows)
    events = only_timeline()

    spans = report.claude_reported_seconds(events, events[0][0], events[-1][0])

    assert spans == seconds


def test_hooks_and_compaction_report_their_time_unless_the_session_was_idle(archive):
    def system(second, **fields):
        return {"type": "system", "timestamp": stamp(second), **fields}

    write_claude(
        archive,
        "s",
        [
            typed(0, "gearbox"),
            system(70, durationMs=60_000),
            system(140, compactMetadata={"durationMs": 30_000}),
            system(300, durationMs=90_000),  # after 160 s of silence
            system(301, durationMs=-5, compactMetadata={"durationMs": 1000}),
            reply(310, "gearbox"),
        ],
    )
    events = only_timeline()

    assert report.claude_reported_seconds(events, events[0][0], events[-1][0]) == 91


# --- Subagents, forks and resumed sessions ------------------------------------


def test_claude_subagents_fill_the_wait_but_do_not_add_to_it(archive):
    write_claude(
        archive,
        "s",
        [
            typed(0, "gearbox plan"),
            call(10, "Agent", "a"),
            call(11, "Agent", "b"),
            result(600, "gearbox a", "a"),
            result(900, "gearbox b", "b"),
            reply(960, "gearbox done"),
        ],
    )
    # Two at the same time, each with work of its own and tokens.
    usage = {"input_tokens": 1000, "output_tokens": 100}
    message = {"model": "demo-model", "usage": usage}
    for name, offset in (("a", 0), ("b", 5)):
        rows = [typed(20 + offset, "part", isSidechain=True)]
        rows += [call(40 + offset), result(400 + offset)]
        rows += [reply(500 + offset, "part done", message=message)]
        write_subagent(archive, "s", name, rows)

    (row,) = report.run_report(["gearbox"], None, None)["per_session"]

    # Every second from 0 to 960 is work, and counts once.
    assert row["active_min"] == row["wall_min"] == 16
    # The model answers at 10, 40, 500 and 960, after 10 + 15 + 95 + 60 s. What the
    # other subagent asks at the same time adds seconds, not minutes.
    assert row["api_min"] == 3
    assert row["tokens"]["input"] == 2000
    assert row["cost_usd"] == 4.0
    # Their prompts are the agent's, not the person's.
    assert (row["user_prompt_count"], row["hands_on_min"]) == (1, 0)


def test_a_pause_inside_a_tool_run_is_tool_time(archive):
    rows = [typed(0, "gearbox plan"), call(10, "Agent", "a")]
    rows += [result(1210, "gearbox a", "a"), reply(1220, "gearbox done")]
    write_claude(archive, "s", rows)
    # The subagent thinks from 30 to 1200, longer than a model alone may.
    rows = [typed(11, "part", isSidechain=True), call(20), result(30)]
    write_subagent(archive, "s", "a", [*rows, reply(1200, "part done")])

    out = report.run_report(["gearbox"], None, None)

    (row,) = out["per_session"]
    assert (row["active_min"], row["wall_min"]) == (20, 20)
    assert out["per_day_active"] == {DAY: 20}


def test_a_quick_call_of_the_same_message_does_not_end_a_long_one(archive):
    rows = [typed(0, "gearbox plan"), call(10, "Agent", "a"), call(11, "Read", "b")]
    # The quick one is back before the last call of the message is logged.
    rows += [result(12, "ok", "b"), call(13, "Read", "c"), result(14, "ok", "c")]
    rows += [result(1210, "gearbox a", "a"), reply(1220, "gearbox done")]
    write_claude(archive, "s", rows)
    rows = [typed(15, "part", isSidechain=True), call(20), result(30)]
    write_subagent(archive, "s", "a", [*rows, reply(1200, "part done")])

    (row,) = report.run_report(["gearbox"], None, None)["per_session"]

    assert (row["active_min"], row["wall_min"]) == (20, 20)


def test_a_result_logged_before_its_call_keeps_nothing_running(archive):
    rows = [typed(0, "gearbox plan"), result(9, "ok", "a"), call(10, "Read", "a")]
    rows += [reply(20, "gearbox done"), typed(4000, "gearbox"), reply(4010, "gearbox")]
    write_claude(archive, "s", rows)

    (row,) = report.run_report(["gearbox"], None, None)["per_session"]

    assert (row["active_min"], row["wall_min"]) == (0, 66)


def test_a_message_sent_during_a_tool_run_does_not_shorten_it(archive):
    rows = [typed(0, "gearbox plan"), call(10), typed(900, "gearbox too")]
    write_claude(archive, "s", [*rows, result(1190), reply(1200, "gearbox done")])

    (row,) = report.run_report(["gearbox"], None, None)["per_session"]

    assert (row["active_min"], row["wall_min"]) == (20, 20)


def test_a_tool_that_never_returned_does_not_count_the_time_after_it(archive):
    rows = [typed(0, "gearbox plan"), call(60)]  # the session died here
    rows += [typed(86400, "gearbox again"), reply(86460, "gearbox done")]
    write_claude(archive, "s", rows)

    (row,) = report.run_report(["gearbox"], None, None)["per_session"]

    assert (row["active_min"], row["wall_min"]) == (2, 1441)


def test_a_codex_subagent_joins_its_root_and_a_fork_skips_its_copy(archive):
    root = [
        (0, "prompt", "gearbox plan"),
        (60, "call", "x"),
        (660, "result", "gearbox"),
    ]
    write_codex(archive, "root", [codex_meta("root"), *codex_rows(root)])
    child = [(120, "prompt", "part"), (180, "reply", "part done")]
    meta = codex_meta("child", 120, session_id="root", source={"subagent": "x"})
    write_codex(archive, "child", [meta, *codex_rows(child)])
    # The fork opens with the root's records, stamped with the time of the fork.
    copied = [(5000, kind, text) for _, kind, text in root]
    started = int((START + timedelta(seconds=5000)).timestamp())
    begin = {"type": "task_started", "started_at": started}
    own = [(5010, "prompt", "gearbox again"), (5130, "reply", "gearbox done")]
    write_codex(
        archive,
        "fork",
        [
            codex_meta("fork", 5000, forked_from_id="root"),
            *codex_rows(copied),
            codex_row(5000, "event_msg", begin),
            *codex_rows(own),
        ],
    )

    out = report.run_report(["gearbox"], None, None)

    rows = rows_by_sid(out)
    assert set(rows) == {"root", "fork"}
    assert times(rows["root"]) == (11, 2, 11)  # 660 s, the model 60 + 60 s
    assert rows["root"]["tokens"] == REQUEST  # the subagent's one request
    assert times(rows["fork"]) == (2, 2, 2)  # 120 s
    assert rows["fork"]["tokens"] == REQUEST
    assert out["total_active_min"] == 13


def test_a_pi_fork_counts_only_what_came_after_it(archive):
    entries = pi_entries(
        [(0, "prompt", "gearbox plan"), (240, "reply", "gearbox done")]
    )
    parent = write_pi(archive, "parent", [pi_header("parent"), *entries])
    own = pi_entries(
        [(1000, "prompt", "gearbox again"), (1180, "reply", "gearbox done")],
        prefix="own",
    )
    header = pi_header("fork", 900, parentSession=str(parent))
    write_pi(archive, "fork", [header, *entries, *own])

    out = report.run_report(["gearbox"], None, None)

    rows = rows_by_sid(out)
    assert times(rows["parent"]) == (4, 4, 4)
    assert times(rows["fork"]) == (3, 3, 3)
    assert out["total_active_min"] == 7
    assert out["total_tokens"]["input"] == 2 * REQUEST["input"]


def test_an_opencode_child_joins_its_root(archive):
    root = [
        (0, "prompt", "gearbox plan"),
        (60, "call", "x"),
        (660, "result", "gearbox"),
        (700, "reply", "gearbox done"),
    ]
    child = [(0, "prompt", "part"), (80, "reply", "part done")]
    write_opencode(
        archive,
        {
            "root": (None, root, START),
            "child": ("root", child, START + timedelta(seconds=100)),
        },
    )

    out = report.run_report(["gearbox"], None, None)

    (row,) = out["per_session"]
    assert times(row) == (11, 3, 11)  # 700 s, the model 60 + 80 + 40 s
    assert row["tokens"]["output"] == 2 * REQUEST["output"]
    assert row["cost_usd"] == 9.6
    assert row["user_prompt_count"] == 1


@pytest.mark.parametrize("client", CLIENTS)
def test_a_resumed_session_does_not_count_the_days_between(archive, client):
    later = 2 * 86400
    write_session(
        archive,
        client,
        "s",
        [
            (0, "prompt", "gearbox plan"),
            (120, "reply", "gearbox done"),
            (later, "prompt", "gearbox again"),
            (later + 240, "reply", "gearbox done"),
        ],
    )

    out = report.run_report(["gearbox"], None, None)

    (row,) = out["per_session"]
    assert times(row) == (6, 6, 2 * 24 * 60 + 4)
    assert out["per_day_active"] == {DAY: 2, "2026-03-12": 4}
    # Away for two days: 20 s to get oriented, and seconds to read and type.
    assert (row["hands_on_min"], out["hands_on_by_cutoff_min"]["15"]) == (0, 0)
    assert out["inflated_sessions"] == []


# --- Days ---------------------------------------------------------------------


@pytest.fixture(params=["UTC", "America/New_York", "Pacific/Auckland"])
def machine_zone(request, monkeypatch):
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_days_are_utc_days_whatever_the_zone_of_the_log_and_machine(
    archive,
    machine_zone,
):
    # Ten to two in the morning in a zone two hours ahead: 23:50 UTC the day before.
    local = datetime(2026, 3, 11, 1, 50, tzinfo=timezone(timedelta(hours=2)))
    write_claude(
        archive,
        "s",
        [
            typed(0, "gearbox plan", local),
            call(300, start=local),  # 23:55
            result(1200, start=local),  # 00:10: a gap belongs to the day it starts on
            reply(1320, "gearbox done", local),
            typed(1620, "gearbox next", local),
            reply(1680, "gearbox done", local),
        ],
    )

    out = report.run_report(["gearbox"], None, None)

    assert out["per_day_active"] == {DAY: 20, "2026-03-11": 3}
    assert out["per_day_api"] == {DAY: 5, "2026-03-11": 3}
    assert out["per_day_wall"] == {DAY: 28}
    assert out["per_day_hands_on"] == {"2026-03-11": 5}
    assert (out["total_active_min"], out["total_api_min"]) == (23, 8)
    assert out["per_session"][0]["started_at"] == "2026-03-10T23:50:00Z"
    assert report.run_time(["s"])["per_day"] == out["per_day_active"]

    # The start date is a UTC date too.
    def kept(since, before=None):
        since_dt = report._parse_since(since)
        found = report.run_report(["gearbox"], since_dt, None, before_raw=before)
        return found["kept"]

    assert kept(DAY) == kept(DAY, "2026-03-11") == 1
    assert kept("2026-03-11") == 0


def test_the_persons_time_is_split_at_midnight(archive):
    evening = datetime(2026, 3, 10, 23, 0, tzinfo=timezone.utc)
    write_claude(
        archive,
        "s",
        [
            typed(0, "gearbox plan", evening),
            reply(57 * 60, "gearbox done", evening),
            typed(64 * 60, "gearbox next", evening),  # 7 minutes, 3 before midnight
            reply(65 * 60, "gearbox done", evening),
        ],
    )

    out = report.run_report(["gearbox"], None, None)

    assert out["per_day_hands_on"] == {DAY: 3, "2026-03-11": 4}
    assert out["total_hands_on_min"] == out["per_session"][0]["hands_on_min"] == 7


# --- Damaged logs -------------------------------------------------------------


@pytest.mark.parametrize("client", ["claude-code", "codex", "copilot", "pi"])
def test_damaged_lines_cost_only_themselves(archive, client):
    write_session(archive, client, "s", STEPS)
    (path,) = archive.rglob("*.jsonl")
    lines = path.read_text(encoding="utf-8").splitlines()
    # Half a record, no object, and a record without a time.
    damage = ['{"type": "user", "timest', "[1, 2]", '{"type": "session.info"}', ""]
    middle = len(lines) // 2
    write_rows(path, lines[:middle] + damage + lines[middle:] + ['{"cut": "of'])

    (row,) = report.run_report(["gearbox"], None, None)["per_session"]

    assert times(row) == (27, 12, 56)
    assert (row["hands_on_min"], row["supervised_min"]) == (14, 5)
    assert row["cost_usd"] == 19.2


def test_records_are_ordered_by_time_not_by_line(archive):
    rows = [
        typed(0, "gearbox plan"),
        call(60),
        result(360),
        reply(400, "gearbox done"),
    ]
    write_claude(archive, "s", [rows[3], rows[1], rows[0], rows[2]])

    (row,) = report.run_report(["gearbox"], None, None)["per_session"]

    assert times(row) == (6, 1, 6)
    assert row["host"] == HOST


def test_pi_entries_dated_only_inside_the_message_keep_their_time(archive):
    entries = pi_entries([(0, "prompt", "gearbox"), (240, "reply", "done")])
    for entry, second in zip(entries, (0, 240), strict=False):
        del entry["timestamp"]
        entry["message"]["timestamp"] = (START.timestamp() + second) * 1000
    write_pi(archive, "s", [pi_header("s"), *entries])

    (row,) = report.run_report(["gearbox"], None, None)["per_session"]

    assert times(row) == (4, 4, 4)
