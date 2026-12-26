"""The usage-log reader, and how aiusage stores, prices and shows its calls."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_aiusage_accounting import (
    AIUSAGE_BIN,
    PRICES,
    load_aiusage,
    quiet_sync,
    seeded_prices,  # noqa: F401  (autouse: no test fetches prices)
)

READER = AIUSAGE_BIN.parents[1] / "readers" / "usage-log-reader.py"
DAY = "2026-04-20"
TOOL = "example-runner"


def line(call_id, **fields):
    record = {
        "v": 1,
        "id": call_id,
        "time": f"{DAY}T12:00:00+00:00",
        "run": "run-1",
        "workflow": "nightly",
        "stage": "inspect",
        "ok": True,
        "harness": "codex",
        "provider": "openai",
        "model": "gpt-5",
        "billing": "subscription",
        "session_logged": False,
        "requests": 2,
        "tool_calls": 3,
        "reasoning": 5,
        "input": 100,
        "cache_read": 40,
        "cache_write_5m": 20,
        "cache_write_1h": 10,
        "output": 50,
        "tokens_estimated": False,
        "cost_usd": 0.25,
        "cost_source": "list",
        **fields,
    }
    return json.dumps(record) + "\n"


def write(root: Path, *lines, month="2026-04"):
    root.mkdir(parents=True, exist_ok=True)
    data = b"".join(x if isinstance(x, bytes) else x.encode() for x in lines)
    (root / f"usage-{month}.jsonl").write_bytes(data)


def read(root, since="20260420", until="20260420", tz="UTC", check=True):
    result = subprocess.run(
        [sys.executable, "-I", "-", "--since", since, "--until", until]
        + ["--root", str(root)],
        input=READER.read_text(),
        text=True,
        capture_output=True,
        check=check,
        env={**os.environ, "TZ": tz},
        timeout=10,
    )
    return json.loads(result.stdout)


@pytest.fixture
def log(tmp_path):
    return tmp_path / "usage"


@pytest.fixture
def synced(tmp_path, monkeypatch, log):
    """aiusage with one usage-log tool on one host, and a function that syncs a day."""
    monkeypatch.setenv("TZ", "UTC")
    aiusage = load_aiusage()
    aiusage.conn = aiusage.open_db(tmp_path / "usage.db")
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda *_, **__: PRICES)

    def sync(*hosts, day=DAY, **options):
        cfg = aiusage.Config(
            hosts=list(hosts) or [aiusage.HostCfg(name="host-a")],
            tools=[aiusage.ToolCfg(TOOL, f"test -d {log}", "usage-log", str(log))],
            pricing=aiusage.PricingCfg(),
        )
        compact = day.replace("-", "")
        return aiusage.sync_run(cfg, aiusage.conn, compact, compact, None, **options)

    aiusage.sync = sync
    return aiusage


def usage(aiusage, columns="input_tokens, cost_usd, partial"):
    return aiusage.conn.execute(
        f"SELECT {columns} FROM daily_usage ORDER BY date, host, model"
    ).fetchall()


# --- Reader -------------------------------------------------------------------


def test_reader_maps_tokens_and_counts_failed_calls(log):
    write(log, line("a", ok=False))
    report = read(log)
    assert report["calls"] == [
        {
            "id": "a",
            "date": DAY,
            "workflow": "nightly",
            "provider": "openai",
            "model": "gpt-5",
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_creation_tokens": 30,
            "cache_creation_1h_tokens": 10,
            "cache_read_tokens": 40,
            "requests": 2,
            "tool_calls": 3,
            "tokens_estimated": False,
            "cost_usd": 0.25,
        }
    ]
    assert report["warnings"] == report["notices"] == []


def test_reader_shows_unreported_cache_writes_as_cache_writes(log):
    write(log, line("a", cost_source="derived", cache_write_5m=0, cache_write_1h=0))
    (call,) = read(log)["calls"]
    assert (call["input_tokens"], call["cache_creation_tokens"]) == (0, 100)
    assert call["cache_creation_1h_tokens"] == 0


def test_reader_uses_the_local_date_across_a_month_change(log):
    # Local 1 May in Tokyo, but written to April's file; and the reverse in May's.
    write(log, line("late", time="2026-04-30T20:00:00Z"))
    write(
        log,
        line("early", time="2026-05-01T01:00:00.1234567+14:00"),
        line("next", time="2026-05-01T12:00:00+09:00"),
        month="2026-05",
    )

    def ids(day, tz):
        return [c["id"] for c in read(log, day, day, tz)["calls"]]

    assert ids("20260501", "Asia/Tokyo") == ["late", "next"]
    assert ids("20260430", "Asia/Tokyo") == ["early"]
    assert ids("20260430", "UTC") == ["late", "early"]
    assert ids("20260501", "UTC") == ["next"]


def test_reader_counts_a_repeated_id_once_even_in_two_files(log):
    write(log, line("a"), line("a"), line("b", time="2026-04-30T23:30:00Z"))
    write(log, line("b", time="2026-04-30T23:30:00Z"), month="2026-05")
    report = read(log, until="20260430")
    assert [c["id"] for c in report["calls"]] == ["a", "b"]


def test_the_last_line_with_an_id_counts(log):
    write(
        log,
        *(line("a"), line("b"), line("c", session_logged=True)),
        *(line("a", output=60), line("b", session_logged=True), line("c")),
    )
    report = read(log)
    assert {c["id"]: c["output_tokens"] for c in report["calls"]} == {"a": 60, "c": 50}
    assert report["notices"][0].startswith("left out 1 call(s)")


def test_reader_keeps_good_lines_around_damage(log):
    write(
        log,
        line("a"),
        b"\0\0\0\0\n",
        b'{"v": 1, "id": "\xff"}\n',
        line("no-zone", time=f"{DAY}T12:00:00"),
        line("negative", input=-1),
        line("", input=1),
        line("b"),
        line("cut").encode()[:60],
    )
    report = read(log)
    assert [c["id"] for c in report["calls"]] == ["a", "b"]
    assert report["warnings"] == [
        "incomplete scan: damaged lines=2",
        "incomplete scan: lines with invalid values=2",
        "incomplete scan: lines without a usable time=1",
    ]
    assert report["notices"] == ["unfinished last lines=1"]


def test_reader_dates_damage_by_the_lines_around_it(log):
    write(
        log,
        line("old", time="2026-04-10T12:00:00Z"),
        b"broken\n",
        line("older-end", time="2026-04-12T12:00:00Z"),
        line("a"),
    )
    assert read(log)["warnings"] == []
    assert read(log, since="20260411")["warnings"] == [
        "incomplete scan: damaged lines=1"
    ]


def test_reader_skips_unknown_formats_with_a_warning(log):
    write(log, line("a"), line("b", v=2), line("c", v="1"), line("d", v=True))
    report = read(log)
    assert [c["id"] for c in report["calls"]] == ["a"]
    assert report["warnings"] == ["incomplete scan: unknown format lines=3"]


def test_reader_reports_calls_that_have_a_session(log):
    write(log, line("a"), line("b", session_logged=True))
    report = read(log)
    assert [c["id"] for c in report["calls"]] == ["a"]
    assert report["notices"][0].startswith("left out 1 call(s)")


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"provider": None, "model": None}, ("", "")),
        ({"harness": "pi", "provider": None, "model": "openai/gpt-5"}, ("openai", "gpt-5")),
        ({"harness": "pi", "model": "openai/gpt-5"}, ("openai", "gpt-5")),
        (
            {"harness": "pi", "provider": "openrouter", "model": "openai/gpt-5"},
            ("openrouter", "openai/gpt-5"),
        ),
        ({"provider": None, "model": "openai/gpt-5"}, ("", "openai/gpt-5")),
    ],
)  # fmt: skip
def test_reader_resolves_provider_and_model(log, fields, expected):
    write(log, line("a", **fields))
    (call,) = read(log)["calls"]
    assert (call["provider"], call["model"]) == expected


COUNTS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")


@pytest.mark.parametrize("count", COUNTS)
def test_reader_refuses_a_call_with_an_unusable_count(log, count):
    odd = [-1, 1.0, "5", True, 2**63]
    write(log, *[line(f"odd-{i}", **{count: value}) for i, value in enumerate(odd)])
    report = read(log)
    assert report["calls"] == []
    assert report["warnings"] == ["incomplete scan: lines with invalid values=5"]


def test_reader_takes_a_missing_count_as_none_used(log):
    write(log, line("a", **dict.fromkeys(COUNTS)))
    (call,) = read(log)["calls"]
    assert [value for key, value in call.items() if key.endswith("_tokens")] == [0] * 5


@pytest.mark.parametrize("cost", [None, -0.5, True, "1.5", float("nan"), float("inf")])
def test_reader_drops_an_unusable_cost_or_counter_but_keeps_the_call(log, cost):
    write(log, line("a", cost_usd=cost, requests=-1, tool_calls=1.5))
    (call,) = read(log)["calls"]
    assert call["input_tokens"] == 100
    assert call["cost_usd"] is call["requests"] is call["tool_calls"] is None


def test_reader_fails_on_a_missing_folder(log):
    assert "folder not found" in read(log, check=False)["error"]


# --- Sync ---------------------------------------------------------------------


def test_logged_costs_are_summed_and_survive_repricing_and_reingest(synced, log):
    write(log, line("a"), line("b", cost_usd=0.5))
    assert synced.sync() == 0
    assert usage(synced) == [(200, 0.75, 0)]
    assert synced.sync(reingest=True, refresh_pricing=True) == 0
    assert usage(synced) == [(200, 0.75, 0)]


def test_a_logged_cost_of_zero_is_a_known_price(synced, log):
    write(log, line("a", cost_usd=0))
    assert synced.sync() == 0
    assert synced.heal_zero_cost_rows(synced.conn, PRICES) == 0
    assert synced.unpriced_models(synced.conn, {}) == []
    assert usage(synced) == [(100, 0, 0)]
    (row,) = synced.query_totals(synced.conn, DAY, DAY)
    assert not row["unpriced"]


def test_one_missing_cost_prices_the_whole_group_from_the_list(synced, log):
    write(log, line("a"), line("b", cost_usd=None), line("c", model="gpt-5.5"))
    assert synced.sync() == 0
    rate = PRICES["gpt-5"]
    expected = 2 * (
        100 * rate["input_cost_per_token"]
        + 50 * rate["output_cost_per_token"]
        + 40 * rate["cache_read_input_token_cost"]
        + 20 * rate["input_cost_per_token"]  # no 5-minute write rate listed
        + 10 * 2 * rate["input_cost_per_token"]
    )
    rows = dict(usage(synced, "model, cost_usd"))
    assert rows == {"gpt-5": pytest.approx(expected), "gpt-5.5": 0.25}
    calls = "SELECT SUM(counted_cost_usd) FROM logged_calls"
    assert synced.conn.execute(calls).fetchone()[0] == pytest.approx(expected + 0.25)


def test_an_unpriced_group_is_repriced_once_a_price_exists(synced, log, capsys):
    write(log, line("a", model="new-model", cost_usd=None))
    assert synced.sync() == 0
    assert "no price for openai/new-model" in capsys.readouterr().err
    assert usage(synced) == [(100, 0, 0)]
    prices = {"new-model": PRICES["gpt-5"]}
    assert synced.heal_zero_cost_rows(synced.conn, prices) == 1
    calls = "SELECT counted_cost_usd FROM logged_calls"
    assert synced.conn.execute(calls).fetchone()[0] == usage(synced, "cost_usd")[0][0]


def test_null_model_is_stored_as_unknown(synced, log):
    write(log, line("a", provider=None, model=None))
    assert synced.sync() == 0
    assert usage(synced, "provider, model, cost_usd") == [("", "unknown", 0.25)]


@pytest.mark.parametrize("reingest", [False, True])
def test_deleted_files_do_not_shrink_history(synced, log, monkeypatch, reingest):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    write(log, line("a", time="2026-04-30T20:00:00Z"))
    write(log, line("b", time="2026-05-01T12:00:00+09:00"), month="2026-05")
    assert synced.sync(day="2026-05-01") == 0
    assert usage(synced) == [(200, 0.5, 0)]
    # One day's calls lay in two files, and only one of them is left.
    (log / "usage-2026-04.jsonl").unlink()
    assert synced.sync(day="2026-05-01", reingest=reingest) == 0
    assert usage(synced) == [(200, 0.5, 0)]
    (log / "usage-2026-05.jsonl").unlink()
    log.rmdir()
    assert synced.sync(day="2026-05-01", reingest=reingest) == 0
    assert usage(synced) == [(200, 0.5, 0)]


def test_a_later_line_corrects_a_stored_call(synced, log):
    write(log, line("a"))
    assert synced.sync() == 0
    write(log, line("a"), line("a", model="gpt-5.5", input=70, cost_usd=0.1))
    assert synced.sync() == 0
    columns = "model, input_tokens, cost_usd"
    assert usage(synced, columns) == [("gpt-5.5", 70, 0.1)]
    shape = synced.conn.execute("SELECT model FROM daily_usage_shape").fetchall()
    assert shape == [("gpt-5.5",)]


def test_a_stored_call_leaves_once_a_later_line_says_a_session_counts_it(synced, log):
    write(log, line("a"), line("b"), line("c", model="gpt-5.5"))
    assert synced.sync() == 0
    assert sorted(usage(synced, "model, input_tokens")) == [
        ("gpt-5", 200),
        ("gpt-5.5", 100),
    ]
    saved = [line("a", session_logged=True), line("c", session_logged=True)]
    write(log, line("a"), line("b"), line("c", model="gpt-5.5"), *saved)
    for _ in range(2):
        assert synced.sync() == 0
        assert usage(synced, "model, input_tokens") == [("gpt-5", 100)]
    write(log, *(line(x, session_logged=True) for x in "abc"))
    assert synced.sync() == 0
    assert usage(synced) == []


def test_new_calls_grow_a_past_day_despite_a_damaged_line(synced, log, capsys):
    write(log, line("a"))
    assert synced.sync() == 0
    write(log, line("a"), b"broken\n", line("b"))
    assert synced.sync() == 1
    assert "damaged lines=1" in capsys.readouterr().err
    assert usage(synced) == [(200, 0.5, 1)]


def test_counters_need_every_call_to_report_them(synced, log):
    write(log, line("a"), line("b", requests=None))
    assert synced.sync() == 0
    assert synced.conn.execute(
        "SELECT tool_uses, assistant_turns, supported_counters FROM daily_usage_shape"
    ).fetchall() == [(6, 0, '["tool_uses"]')]


def test_folder_missing_after_the_probe_is_an_error(synced, log, monkeypatch):
    monkeypatch.setattr(synced, "detect_tool", lambda *_: True)
    assert synced.sync() == 1
    assert usage(synced) == []


def test_remote_host_expands_its_own_home_and_shares_no_call(
    synced, tmp_path, monkeypatch
):
    home = tmp_path / "remote home"
    write(home / "my logs", line("a"), line("b"))
    ssh = tmp_path / "ssh"
    ssh.write_text(
        "#!/bin/sh\nfor last do :; done\n"
        f"HOME='{home}'; export HOME\nexec sh -c \"$last\"\n"
    )
    ssh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    tool = synced.ToolCfg(TOOL, 'test -d ~/"my logs"', "usage-log", "~/my logs")
    hosts = [
        synced.HostCfg(name=name, ssh=f"ssh -S none {name}.invalid")
        for name in ("host-a", "host-b")
    ]
    cfg = synced.Config(hosts=hosts, tools=[tool], pricing=synced.PricingCfg())
    assert quiet_sync(synced, cfg, synced.conn, DAY) == 0
    # Both names reach the same log, so its calls count once.
    assert usage(synced, "host, input_tokens, cost_usd") == [("host-a", 200, 0.5)]


def test_a_call_with_a_claude_session_counts_once(synced, log, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    session = tmp_path / ".claude" / "projects" / "demo" / "session.jsonl"
    session.parent.mkdir(parents=True)
    message = {
        "id": "msg-1",
        "model": "gpt-5",
        "usage": {"input_tokens": 100, "output_tokens": 50},
    }
    record = {
        "type": "assistant",
        "requestId": "req-1",
        "timestamp": f"{DAY}T12:00:00Z",
        "message": message,
    }
    session.write_text(json.dumps(record) + "\n")
    write(log, line("saved", harness="claude", session_logged=True), line("own"))
    cfg = synced.Config(
        hosts=[synced.HostCfg(name="host-a")],
        tools=[
            synced.ToolCfg("claude", "true"),
            synced.ToolCfg(TOOL, "true", "usage-log", str(log)),
        ],
        pricing=synced.PricingCfg(),
    )
    assert quiet_sync(synced, cfg, synced.conn, DAY) == 0
    rows = synced.conn.execute("SELECT tool, input_tokens FROM daily_usage")
    assert dict(rows) == {"claude": 100, TOOL: 100}


# --- Config -------------------------------------------------------------------

ENTRY = {"name": TOOL, "reader": "usage-log", "path": "~/usage", "detect": "true"}


def load(aiusage, tmp_path, tools):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"tools": tools}))
    return aiusage.load_config(config)


def test_a_folder_entry_adds_to_the_tools(tmp_path):
    aiusage = load_aiusage()
    defaults = [t["name"] for t in aiusage.DEFAULT_TOOLS]

    def names(tools):
        return sorted(t.name for t in load(aiusage, tmp_path, tools).tools)

    assert names([ENTRY]) == sorted([*defaults, TOOL])
    # A list that names built-in tools still decides which of them run.
    codex = {"name": "codex", "detect": "true"}
    assert names([codex, ENTRY]) == ["codex", TOOL]
    plain, extended = (
        aiusage._collection_scope(load(aiusage, tmp_path, tools))
        for tools in ([codex], [codex, ENTRY])
    )
    moved = load(aiusage, tmp_path, [codex, {**ENTRY, "path": "/other"}])
    assert len({plain, extended, aiusage._collection_scope(moved)}) == 3


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"reader": "claude"}, "reader must be one of"),
        ({"reader": None}, "reader must be one of"),
        ({"path": "usage"}, "path must be a folder"),
        ({"path": None}, "path must be a folder"),
        ({"name": "claude-code"}, "is a built-in tool"),
    ],
)
def test_bad_folder_entries_are_rejected(tmp_path, change, message):
    aiusage = load_aiusage()
    with pytest.raises(aiusage.ConfigError, match=message):
        load(aiusage, tmp_path, [{**ENTRY, **change}])


# --- Reports ------------------------------------------------------------------


def cli(*args):
    return subprocess.run(
        [sys.executable, str(AIUSAGE_BIN), *args],
        text=True,
        capture_output=True,
        env={**os.environ, "TZ": "UTC"},
        timeout=60,
    )


def cells(output, first):
    return [
        [cell.strip() for cell in row.strip("|").split("|")]
        for row in output.splitlines()
        if row.startswith("|") and row.strip("|").split("|")[0].strip() == first
    ]


def test_reports_show_the_tool_and_its_workflows(tmp_path, log):
    now = load_aiusage()._today_utc()
    today = now.date().isoformat()
    time = f"{today}T00:00:00Z"
    write(
        log,
        line("a", time=time),
        line("b", time=time, workflow="review", cost_usd=2),
        line("c", time=time, workflow="review", cost_usd=1, tokens_estimated=True),
        line("d", time=time, workflow=None, model="no-price", cost_usd=None),
        month=today[:7],
    )
    config = tmp_path / "config.json"
    entry = {**ENTRY, "path": str(log)}
    fixture = {"name": "fixture", "detect": "true"}
    config.write_text(json.dumps({"tools": [fixture, entry]}))
    common = ["--config", str(config), "--db", str(tmp_path / "usage.db")]

    result = cli("report", "--by-workflow", *common)
    assert result.returncode == 0, result.stderr
    assert cells(result.stdout, TOOL) == [
        [TOOL, "review", "gpt-5", "2", "200", "100", "60", "80", "$3.00"],
        [TOOL, "nightly", "gpt-5", "1", "100", "50", "30", "40", "$0.25"],
        [TOOL, "(none)", "no-price", "1", "100", "50", "30", "40", "?"],
    ]
    assert cells(result.stdout, "Total")[0][3:] == [
        *("4", "400", "200", "120", "160"),
        "≥$3.25",
    ]
    assert "estimates for 1 call(s)" in result.stdout
    assert "No price for no-price;" in result.stdout

    result = cli("report", "--verbose", "--no-sync", *common)
    assert [TOOL, "gpt-5", "300", "150"] in [
        row[:4] for row in cells(result.stdout, TOOL)
    ]
    result = cli("trend", "--family", "gpt-5", "--weeks", "1", "--no-sync", *common)
    ((_, _, cost, *_),) = cells(result.stdout, TOOL)
    assert cost == "$3.25"

    result = cli("report", "--by-workflow", "--by-host", *common)
    assert result.returncode == 2


def test_workflow_view_without_logged_calls_says_what_it_needs(tmp_path):
    result = cli("report", "--by-workflow", "--no-sync", "--db", str(tmp_path / "x.db"))
    assert result.returncode == 0
    assert "usage-log reader" in result.stdout
