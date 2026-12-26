"""Which sessions a topic takes in, and how their time, tokens and cost add up."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from topic_sessions import (
    HOST,
    MODEL,
    START,
    call,
    codex_meta,
    codex_rows,
    pi_entries,
    pi_header,
    reply,
    report,
    result,
    rows_by_sid,
    stamp,
    talk,
    times,
    typed,
    write_claude,
    write_codex,
    write_pi,
    write_rows,
    write_subagent,
)


def topic(*keywords, since=None, before=None, cwd=None, **options):
    since_dt = report._parse_since(since) if since else None
    return report.run_report(
        list(keywords), since_dt, cwd, before_raw=before, **options
    )


# --- Which sessions count -----------------------------------------------------


def test_a_topic_takes_in_its_sessions_and_no_others(archive):
    write_claude(archive, "in-prompt", talk("Fix the GearBox", 10))
    write_claude(archive, "in-reply", [typed(0, "hello"), reply(60, "a gearbox")])
    write_claude(
        archive,
        "in-tool",
        [typed(0, "hello"), call(5, file="/src/gearbox.py"), result(65)],
    )
    write_claude(
        archive,
        "in-output",
        [typed(0, "hello"), call(5), result(65, "gearbox.py"), reply(125, "ok")],
    )
    write_claude(archive, "other", talk("Fix the gear box", 30))
    write_claude(
        archive,
        "injected",
        [
            {**typed(0, "<system-reminder>gearbox"), "promptSource": "system"},
            typed(1, "gearbox skill text", isMeta=True),
            reply(60, "ok"),
        ],
    )

    out = topic("gearbox")

    assert {sid: row["active_min"] for sid, row in rows_by_sid(out).items()} == {
        "in-prompt": 10,
        "in-reply": 0,  # matched at its last event, so no work follows the topic
        "in-tool": 1,
        "in-output": 1,
    }
    assert (out["kept"], out["incidental_excluded"]) == (3, 1)
    assert out["total_active_min"] == 12


@pytest.mark.parametrize(
    ("matches", "replies", "confidence", "minutes"),
    [
        (1, 34, "incidental", 0),
        (1, 33, "low", 1),  # 3%
        (2, 25, "medium", 1),  # 8%
        (4, 20, "high", 1),  # 20%
    ],
)
def test_the_share_of_the_topic_decides_whether_a_session_counts(
    archive, matches, replies, confidence, minutes
):
    texts = ["gearbox"] * matches + ["something"] * (replies - matches)
    rows = [reply(5 * number, text) for number, text in enumerate(texts)]
    write_claude(archive, "s", rows)

    out = topic("gearbox")

    (row,) = out["per_session"]
    assert (row["confidence"], row["active_min"]) == (
        confidence,
        minutes * (replies - 1) * 5 // 60,
    )
    assert row["density"] == round(matches / replies, 3)
    assert out["kept"] == minutes
    assert out["incidental_excluded"] == 1 - minutes


@pytest.mark.parametrize(
    ("others", "threshold", "confidence"),
    [(4, None, "dominant"), (5, None, "low"), (5, 0.1, "dominant"), (4, 0.5, "low")],
)
def test_one_prompt_in_five_makes_a_topic_dominant(
    archive, others, threshold, confidence
):
    rows = [typed(0, "gearbox"), reply(10, "ok")]
    for number in range(1, others + 1):
        rows += [typed(20 * number, "x"), reply(20 * number + 10, "ok")]
    rows += [reply(20 * others + 20 + number, "more") for number in range(10)]
    write_claude(archive, "s", rows)

    (row,) = topic("gearbox", user_density_threshold=threshold)["per_session"]

    assert row["confidence"] == confidence
    assert row["user_density"] == round(1 / (others + 1), 3)


def test_a_mention_in_passing_is_listed_but_adds_nothing(archive):
    usage = {"input_tokens": 1000}
    passing = talk("hello", 50, usage=usage)
    passing += [reply(3001 + number, "text") for number in range(60)]
    passing.append(reply(3100, "gearbox"))
    write_claude(archive, "passing", passing)
    write_claude(archive, "real", talk("gearbox", 10, usage=usage))
    # Only the folder is named like the topic.
    write_claude(archive, "folder", talk("hello", 20, cwd="/src/gearbox"))

    out = topic("gearbox")

    rows = rows_by_sid(out)
    assert {sid: row["confidence"] for sid, row in rows.items()} == {
        "passing": "incidental",
        "folder": "incidental",
        "real": "dominant",
    }
    assert times(rows["passing"]) == times(rows["folder"]) == (0, 0, 0)
    # What the session took as a whole is still there to compare.
    assert rows["passing"]["session_totals"]["active_min"] == 51
    assert rows["folder"]["session_totals"]["active_min"] == 20
    assert (out["kept"], out["incidental_excluded"]) == (1, 2)
    assert out["total_active_min"] == 10
    assert out["total_tokens"]["input"] == 1000
    assert out["total_cost_usd"] == 1.0
    assert rows["passing"]["cost_usd"] == 1.0


def test_a_branch_named_after_the_ticket_takes_in_the_whole_session(archive):
    rows = talk("hello", 10, gitBranch="feature/demo-1-gears")
    rows[2]["toolUseResult"] = {"totalDurationMs": 300_000}
    # After an idle hour, which text alone would not reach.
    rows += [typed(4200, "go on"), reply(4320, "done")]
    write_claude(archive, "s", rows)
    write_claude(archive, "longer", talk("hello", 30, gitBranch="feature/demo-10"))
    # An everyday word in a branch says nothing about the topic.
    write_claude(archive, "word", talk("hello", 30, gitBranch="fix/report"))

    out = topic("DEMO-1", "report")

    (row,) = out["per_session"]
    assert (row["sid"], row["confidence"]) == ("s", "branch_attr")
    assert times(row) == (12, 2, 72)
    assert row["claude_reported_min"] == 5
    assert row["git_branch_matches"] == ["feature/demo-1-gears"]
    assert out["per_day_active"] == {"2026-03-10": 12}
    assert out["per_day_api"] == {"2026-03-10": 2}
    assert out["per_day_wall"] == {"2026-03-10": 72}
    assert out["per_day_claude_reported"] == {"2026-03-10": 5}


def test_matches_name_where_and_when_they_were_found(archive):
    long_text = "word " * 100 + "GearBox" + " word" * 100
    write_claude(
        archive,
        "s",
        [
            typed(0, "gearbox first"),
            typed(5, "gearbox middle"),
            typed(10, "gearbox last"),
            reply(20, long_text),
            call(30, command="open gearbox"),
            result(40, "gearbox opened"),
        ],
    )
    write_subagent(archive, "s", "a", [typed(35, "gearbox part")])

    (row,) = report.run_candidates(["gearbox"], None, None)

    hits = [(hit["where"], hit["ts"]) for hit in row["hits"]]
    assert hits == [
        ("prompt", stamp(0)),
        ("prompt", stamp(35)),
        ("assistant", stamp(20)),
        ("tool_use", stamp(30)),
        ("tool_result", stamp(40)),
    ]
    snippet = row["hits"][2]["snippet"]
    assert len(snippet) == 240
    assert snippet.startswith("…") and snippet.endswith("…")
    assert abs(snippet.index("GearBox") - 120) <= 1
    assert (row["first_match_ts"], row["last_match_ts"]) == (stamp(0), stamp(40))
    # The person's prompts, not the one for the subagent.
    assert (row["first_prompt"], row["last_prompt"]) == (
        "gearbox first",
        "gearbox last",
    )
    assert (row["user_prompt_count"], row["user_prompt_match_count"]) == (3, 3)
    assert (row["text_event_count"], row["parent_text_event_count"]) == (7, 6)
    assert row["match_count"] == 7
    assert row["matched_keyword_counts"] == {"gearbox": 7}


def test_a_snippet_near_either_end_keeps_the_match_and_its_length():
    start = report._build_snippet("gearbox" + " word" * 100, "gearbox")
    end = report._build_snippet("word " * 100 + "gearbox", "gearbox")

    assert len(start) == len(end) == 240
    assert start.startswith("gearbox") and start.endswith("…")
    assert end.startswith("…") and end.endswith("gearbox")
    assert report._build_snippet("a  gearbox\n\tb", "gearbox") == "a gearbox b"


# --- Time windows -------------------------------------------------------------


def day(number: int, hour: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 3, number, hour, 0, second, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("since", "before", "kept"),
    [
        (None, None, {"a", "b", "c", "d"}),
        ("2026-03-11", None, {"b", "c", "d"}),
        (None, "2026-03-12", {"a", "b", "c"}),
        ("2026-03-11", "2026-03-12", {"b", "c"}),
        ("2026-03-12", "2026-03-12", set()),
    ],
)
def test_a_window_holds_sessions_from_its_first_to_before_its_last_day(
    archive, since, before, kept
):
    write_claude(archive, "a", talk("gearbox", 1, day(10, 23)))
    write_claude(archive, "b", talk("gearbox", 2, day(11)))
    # Codex and Pi name their start up front, Claude Code only in its records.
    late = [(0, "prompt", "gearbox"), (240, "reply", "done")]
    start = day(12) - timedelta(seconds=1)
    write_codex(archive, "c", [codex_meta("c", start=start), *codex_rows(late, start)])
    start = day(12)
    write_pi(archive, "d", [pi_header("d", start=start), *pi_entries(late, start)])

    out = topic("gearbox", since=since, before=before)

    minutes = {"a": 1, "b": 2, "c": 4, "d": 4}
    assert set(rows_by_sid(out)) == kept
    assert out["total_active_min"] == sum(minutes[sid] for sid in kept)
    assert (out["since"], out["before"]) == (since, before)


def test_the_index_of_the_analyzer_supplies_start_folder_and_host(
    archive, tmp_path, monkeypatch
):
    write_claude(archive, "s", talk("gearbox", 3, day(11)))
    write_claude(archive, "s", talk("gearbox", 5, day(11)), host="second-host")
    data = tmp_path / "analyzer"
    data.mkdir()
    db = sqlite3.connect(data / "sessions.db")
    db.execute(
        "CREATE TABLE sessions (session_id, host, harness, cwd, started_at, ended_at)"
    )
    # Indexed from an earlier part of the log, which is no longer in the archive.
    row = ("s", HOST, "claude-code", "/src/indexed", "2026-03-10T23:59:00Z", None)
    db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?)", row)
    db.commit()
    db.close()
    monkeypatch.setattr(report, "DATA_DIR", data)

    (late,) = topic("gearbox", since="2026-03-11")["per_session"]
    (early,) = topic("gearbox", before="2026-03-11")["per_session"]

    assert (late["host"], late["active_min"]) == ("second-host", 5)
    assert (early["host"], early["active_min"]) == (HOST, 3)
    assert (early["cwd"], early["started_at"]) == ("/src/indexed", row[4])
    assert report.run_show("s", 5, HOST)["started_at"] == row[4]
    assert report.run_show("s", 5, HOST)["wall_min"] == 4
    assert [r["sid"] for r in topic("gearbox", cwd="/src/*")["per_session"]] == ["s"]


@pytest.mark.parametrize(
    ("pattern", "kept"),
    [
        (None, {"claude", "pi", "nowhere"}),
        ("*", {"claude", "pi", "nowhere"}),
        ("/src/*", {"claude", "pi"}),
        ("/src/a", {"claude"}),
        ("/SRC/a", set()),
    ],
)
def test_the_folder_filter(archive, pattern, kept):
    steps = [(0, "prompt", "gearbox"), (60, "reply", "done")]
    write_claude(archive, "claude", talk("gearbox", 1, cwd="/src/a"))
    write_pi(archive, "pi", [pi_header("pi", cwd="/src/b"), *pi_entries(steps)])
    nowhere = pi_header("nowhere", cwd=None)
    write_pi(archive, "nowhere", [nowhere, *pi_entries(steps)])

    assert set(rows_by_sid(topic("gearbox", cwd=pattern))) == kept


# --- Sums ---------------------------------------------------------------------


def test_totals_are_the_sums_of_their_days_and_kept_rows(archive):
    usage = {"input_tokens": 1000, "output_tokens": 7, "cache_read_input_tokens": 30}
    second = {"input_tokens": 500, "cache_creation_input_tokens": 60}
    # 90 s of work on each of two sessions on one day: 1 minute each, 3 together.
    for number, (sid, start) in enumerate(
        [("a", START), ("b", START), ("c", START + timedelta(days=1))]
    ):
        rows = [typed(0, "gearbox", start), call(0, start=start)]
        rows.append(result(90, start=start, toolUseResult={"totalDurationMs": 50_000}))
        message = {"model": MODEL, "usage": second if number else usage}
        rows.append(reply(90, "done", start, message=message))
        write_claude(archive, sid, rows)

    out = topic("gearbox")

    assert [row["active_min"] for row in out["per_session"]] == [1, 1, 1]
    assert out["per_day_active"] == {"2026-03-10": 3, "2026-03-11": 1}
    assert out["per_day_wall"] == {"2026-03-10": 3, "2026-03-11": 1}
    assert out["per_day_claude_reported"] == {"2026-03-10": 1, "2026-03-11": 0}
    for name in ("active", "api", "wall", "claude_reported"):
        assert out[f"total_{name}_min"] == sum(out[f"per_day_{name}"].values())
    assert out["total_active_min"] == 4
    assert out["total_tokens"] == {
        "input": 2000,
        "output": 7,
        "cache_creation": 120,
        "cache_read": 30,
    }
    # 1 + 0.07 + 0.003, and twice 0.5 + 0.12.
    assert [row["cost_usd"] for row in out["per_session"]] == [1.073, 0.62, 0.62]
    assert out["total_cost_usd"] == 2.313


def test_a_cost_without_a_price_makes_the_total_a_lower_bound(archive):
    usage = {"input_tokens": 1000}
    write_claude(archive, "priced", talk("gearbox", 1, usage=usage))
    write_claude(archive, "free", talk("gearbox", 1))
    write_claude(archive, "unknown", talk("gearbox", 1, usage=usage, model="new"))

    out = topic("gearbox")

    rows = rows_by_sid(out)
    assert {sid: (r["cost_usd"], r["cost_unpriced"]) for sid, r in rows.items()} == {
        "priced": (1.0, False),
        "free": (0.0, False),
        "unknown": (0.0, True),
    }
    assert (out["total_cost_usd"], out["total_cost_unpriced"]) == (1.0, True)
    assert "1 model(s) unpriced" in out["pricing_notice"]
    assert out["pricing_notice"].count("new") == 1
    # Without that session the total is whole again, and there is nothing to say.
    out = topic("gearbox", cwd="/no-such-folder")
    assert (out["total_cost_unpriced"], out["pricing_notice"]) == (False, None)


@pytest.mark.parametrize(
    ("value", "tokens"),
    [
        (12, 12),
        (12.9, 12),
        ("12", 12),
        (0, 0),
        (None, 0),
        (-1, 0),
        (-1.5, 0),
        ("-1", 0),
        ("1.5", 0),
        (True, 0),
        ([12], 0),
        (2**63 - 1, 2**63 - 1),
        (2**63, 0),
        (float("nan"), 0),
        (float("inf"), 0),
    ],
)
def test_pi_token_counts_that_are_no_counts_are_nothing(archive, value, tokens):
    entries = pi_entries([(0, "prompt", "gearbox"), (60, "reply", "done")])
    entries[1]["message"]["usage"] = {"input": value, "output": 5}
    write_pi(archive, "s", [pi_header("s"), *entries])

    (row,) = topic("gearbox")["per_session"]

    assert (row["tokens"]["input"], row["tokens"]["output"]) == (tokens, 5)


def test_long_multi_day_sessions_are_flagged(archive):
    def session(sid, hours, days, text="gearbox"):
        rows = talk(text, hours * 60, gitBranch="fix/gears")
        end = days * 86400
        rows += [typed(end, text), reply(end + 60, text)]
        write_claude(archive, sid, rows)

    session("both", 7, 3)
    session("long", 7, 1)
    session("late", 5, 3)

    out = topic("gearbox")

    assert out["inflated_sessions"] == [
        {
            "session_id": "both",
            "host": HOST,
            "active_min": 421,
            "wall_min": 3 * 1440 + 1,
            "git_branches": ["fix/gears"],
            "dominant": True,
        }
    ]
    # Flagging changes no total.
    assert out["total_active_min"] == 421 + 421 + 301


def test_a_session_of_exactly_two_days_is_flagged(archive):
    rows = talk("gearbox", 7 * 60)
    end = 2 * 86400
    write_claude(archive, "s", [*rows, typed(end - 60, "gearbox"), reply(end, "ok")])
    (flagged,) = topic("gearbox")["inflated_sessions"]
    assert (flagged["wall_min"], flagged["active_min"]) == (2880, 421)


# --- Jira keys ----------------------------------------------------------------


def test_time_of_a_shared_session_is_split_by_mentions_and_adds_up(archive, jira):
    jira({})
    usage = {"input_tokens": 1000}
    # 10 minutes for three keys, and 5 minutes with three mentions to one.
    write_claude(archive, "a", talk("DEMO-1 DEMO-2 DEMO-3", 10, usage=usage))
    shared = talk("DEMO-1 and DEMO-2", 5)
    shared += [reply(300, "DEMO-1"), reply(300, "DEMO-1")]
    write_claude(archive, "b", shared)

    out = topic("DEMO-1", "demo-2", "DEMO-3", "DEMO-4", jira=True)

    # Every key's row holds all of each session that names it.
    counted = {
        row["keyword"]: (row["sessions"], row["active_min"], row["tokens"]["input"])
        for row in out["per_keyword_breakdown"]
    }
    assert counted == {
        "DEMO-1": (2, 15, 1000),
        "DEMO-2": (2, 15, 1000),
        "DEMO-3": (1, 10, 1000),
        "DEMO-4": (0, 0, 0),
    }
    # 3.33 + 3.75, 3.33 + 1.25 and 3.33: the minute left over goes to the largest rest.
    unique = {row["keyword"]: row for row in out["per_keyword_unique"]}
    assert {key: row["active_min"] for key, row in unique.items()} == {
        "DEMO-1": 7,
        "DEMO-2": 5,
        "DEMO-3": 3,
        "DEMO-4": 0,
    }
    assert sum(row["active_min"] for row in unique.values()) == 15
    assert [row["sessions"] for row in unique.values()] == [1.08, 0.58, 0.33, 0]
    assert [row["tokens"]["input"] for row in unique.values()] == [333, 333, 333, 0]
    assert [row["cost_usd"] for row in unique.values()] == [0.3333] * 3 + [0]
    assert [row["wall_min"] for row in unique.values()] == [7, 5, 3, 0]
    assert unique["DEMO-1"]["session_ids"] == ["a", "b"]
    assert unique["DEMO-3"]["session_refs"] == [
        {"host": HOST, "harness": "claude-code", "sid": "a"}
    ]
    assert "per_parent_unique" not in out


def test_a_subtask_takes_the_time_from_its_parent_and_the_parent_sums_it(archive, jira):
    task = {"parent": "DEMO-1"}
    jira(
        {"DEMO-1": {}, "DEMO-2": task, "DEMO-3": task, "DEMO-9": {"parent": "OPS-1"}},
        subtasks=[("DEMO-1", "DEMO-2"), ("DEMO-1", "DEMO-3")],
    )
    usage = {"input_tokens": 1000}
    # The parent's key comes first and more often, and still the subtask gets it all.
    write_claude(
        archive, "child", talk("DEMO-1 DEMO-1", 10, gitBranch="demo-2", usage=usage)
    )
    write_claude(archive, "parent", talk("DEMO-1", 4, usage=usage))
    write_claude(archive, "other", talk("DEMO-9", 2, usage=usage, model="new"))

    out = topic("DEMO-1", "DEMO-9", jira=True)

    unique = {r["keyword"]: r["active_min"] for r in out["per_keyword_unique"]}
    assert unique == {"DEMO-1": 4, "DEMO-9": 2, "DEMO-2": 10, "DEMO-3": 0}
    rollup = {
        row["parent_key"]: (row["active_min"], row["wall_min"], row["cost_usd"])
        for row in out["per_parent_unique"]
    }
    assert rollup == {"DEMO-1": (14, 14, 2.0), "DEMO-9": (2, 2, 0.0)}
    unpriced = {r["parent_key"]: r["cost_unpriced"] for r in out["per_parent_unique"]}
    assert unpriced == {"DEMO-1": False, "DEMO-9": True}
    breakdown = {r["keyword"]: r for r in out["per_keyword_breakdown"]}
    assert breakdown["DEMO-9"]["cost_unpriced"] is True
    assert breakdown["DEMO-1"]["cost_usd"] == 2.0


def test_reported_and_model_time_are_split_too_and_left_out_when_incidental(
    archive, jira
):
    jira({})
    rows = [
        typed(0, "DEMO-1 DEMO-2"),
        call(180),
        result(480, toolUseResult={"totalDurationMs": 300_000}),
        reply(480, "done"),
    ]
    write_claude(archive, "s", rows)
    passing = [reply(number, "text") for number in range(60)] + [reply(70, "DEMO-1")]
    write_claude(archive, "passing", passing)

    out = topic("DEMO-1", "DEMO-2", jira=True)

    assert out["incidental_excluded"] == 1
    for row in out["per_keyword_breakdown"]:
        assert (row["sessions"], row["api_min"], row["claude_reported_min"]) == (
            1,
            3,
            5,
        )
    # An odd minute goes to the first of two equal keys.
    split = [
        (r["api_min"], r["claude_reported_min"]) for r in out["per_keyword_unique"]
    ]
    assert split == [(2, 3), (1, 2)]


def test_a_cut_off_worklog_list_is_replaced_by_the_full_one(archive, jira):
    entry = {"started": "2026-03-10T09:00:00.000+0000", "timeSpentSeconds": 600}
    short = {"worklogs": [entry], "worklog_total": 3, "worklog_truncated": True}
    metadata = {"DEMO-1": dict(short), "DEMO-2": dict(short), "DEMO-3": dict(short)}
    metadata["DEMO-4"] = {**short, "worklog_truncated": False}
    everything = {"total": 3, "worklogs": [{**entry, "comment": "a note"}] * 3}
    failed = {"error": "HTTP 500", "total": 3, "worklogs": []}
    asked = jira(metadata, full={"DEMO-1": everything, "DEMO-2": failed, "DEMO-8": {}})

    out = topic("DEMO-1", "DEMO-2", "DEMO-3", "DEMO-4", jira=True)

    assert asked == [["DEMO-1", "DEMO-2", "DEMO-3"]]
    found = out["jira_metadata"]
    logged = {
        key: sum(entry["timeSpentSeconds"] for entry in meta["worklogs"])
        for key, meta in found.items()
    }
    assert logged == {"DEMO-1": 1800, "DEMO-2": 600, "DEMO-3": 600, "DEMO-4": 600}
    assert found["DEMO-1"]["worklogs"][0]["comment_text"] == "a note"
    assert found["DEMO-1"]["worklog_total"] == 3
    cut = {key for key, meta in found.items() if meta["worklog_truncated"]}
    assert cut == {"DEMO-2", "DEMO-3"}


def test_jira_failures_leave_the_time_and_say_so(archive, jira, monkeypatch, capsys):
    write_claude(archive, "s", talk("DEMO-1", 10))
    read_token = report._read_jira_token
    jira({})

    def fail(*_):
        raise TimeoutError("synthetic")

    monkeypatch.setattr(report, "fetch_jira_metadata", fail)
    out = topic("DEMO-1", jira=True)
    assert (out["total_active_min"], out["jira_metadata"]) == (10, {})
    assert "metadata fetch failed (synthetic)" in capsys.readouterr().err

    monkeypatch.delenv("JIRA_API_TOKEN", raising=False)
    monkeypatch.setattr(report, "_read_jira_token", read_token)
    out = topic("DEMO-1", jira=True)
    assert out["total_active_min"] == 10
    assert "JIRA_API_TOKEN is not set" in capsys.readouterr().err


# --- time and show ------------------------------------------------------------


def test_time_adds_up_sessions_on_every_host_and_names_the_missing(archive):
    write_claude(archive, "a", talk("x", 3))
    write_claude(archive, "a", talk("x", 5), host="second-host")
    evening = [
        typed(0, "x", START + timedelta(days=1)),
        reply(150, "y", START + timedelta(days=1)),
    ]
    write_claude(archive, "b", evening)
    write_claude(archive, "c", talk("x", 60))

    out = report.run_time(["b", "a", "gone", "a"])

    found = [(r["sid"], r["host"], *times(r)) for r in out["per_session"]]
    assert found == [
        ("b", HOST, 2, 2, 2),
        ("a", HOST, 3, 0, 3),
        ("a", "second-host", 5, 0, 5),
    ]
    assert out["per_day"] == {"2026-03-10": 8, "2026-03-11": 2}
    assert out["per_day_api"] == {"2026-03-11": 2}
    assert (out["total_active_min"], out["total_api_min"]) == (10, 2)
    assert out["missing"] == ["gone"]


@pytest.mark.parametrize(
    ("sample", "picked"),
    [(1, [8]), (2, [0, 8]), (3, [0, 4, 8]), (5, [0, 2, 4, 6, 8]), (20, range(9))],
)
def test_show_samples_prompts_evenly_with_the_first_and_last(archive, sample, picked):
    write_claude(archive, "s", [typed(60 * n, f"prompt {n}") for n in range(9)])

    shown = report.run_show("s", sample)

    assert [s["text"] for s in shown["samples"]] == [f"prompt {n}" for n in picked]
    assert (shown["host"], shown["harness"]) == (HOST, "claude-code")
    # Eight times 60 s between prompts that nobody answered.
    assert (shown["active_min"], shown["wall_min"]) == (8, 8)


def test_show_asks_which_of_two_sessions_is_meant(archive):
    write_claude(archive, "s", talk("one", 1))
    write_pi(archive, "s", [pi_header("s"), *pi_entries([(0, "prompt", "pi")])])

    both = report.run_show("s", 5)
    assert both == {
        "sid": "s",
        "ambiguous": True,
        "matches": [f"{HOST}/claude-code", f"{HOST}/pi"],
    }
    write_claude(archive, "s", talk("two", 2), host="second-host")
    (archive / "hosts" / HOST / "harnesses/pi/sessions/project/s.jsonl").unlink()
    assert report.run_show("s", 5)["matches"] == [HOST, "second-host"]
    assert report.run_show("s", 5, "second-host")["active_min"] == 2
    missing = report.run_show("s", 5, "third-host")
    assert (missing["missing"], missing["active_min"]) == (True, 0)


# --- Age of the archive -------------------------------------------------------


@pytest.mark.parametrize(
    ("synced", "warning"),
    [
        ([], None),
        ([6], None),
        ([8], "archive last synced 8 days ago"),
        ([30, 2], None),  # the newest host counts
        ([2, 30], None),
        ([30, 12], "archive last synced 12 days ago"),
        ([None], "archive has incomplete/failed sync metadata for 1 host(s)"),
        ([None, None], "archive has incomplete/failed sync metadata for 2 host(s)"),
        ([None, 9], "archive last synced 9 days ago"),
        (["damaged", 9], "archive last synced 9 days ago"),
    ],
)
def test_an_old_archive_is_reported(archive, synced, warning):
    now = datetime.now(timezone.utc)
    for number, days in enumerate(synced):
        data: object = {"completed": None, "errors": ["unreachable"]}
        if days == "damaged":
            data = [1]
        elif days is not None:
            data = {"completed": (now - timedelta(days=days, hours=1)).isoformat()}
        path = archive / "hosts" / f"host-{number}" / ".meta" / "last-sync.json"
        write_rows(path, [json.dumps(data)])

    assert report.archive_freshness_warning() == warning


def test_a_price_of_the_provider_goes_before_the_price_of_the_model(
    archive, monkeypatch
):
    prices = {
        "maker-a/shared": {"input_cost_per_token": 0.5},
        "shared": {"input_cost_per_token": 0.25},
    }
    monkeypatch.setattr(report, "_PRICING_CACHE", prices)
    for provider in ("maker-a", "maker-b"):
        entries = pi_entries([(0, "prompt", "gearbox"), (60, "reply", "done")])
        message = {"provider": provider, "model": "shared", "usage": {"input": 4}}
        entries[1]["message"].update(message)
        write_pi(archive, provider, [pi_header(provider), *entries])

    rows = rows_by_sid(topic("gearbox"))

    assert {sid: row["cost_usd"] for sid, row in rows.items()} == {
        "maker-a": 2.0,
        "maker-b": 1.0,
    }
