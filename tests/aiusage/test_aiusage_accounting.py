from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os

import pytest
import sqlite3
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

TOOL_ROOT = Path(__file__).resolve().parents[2] / "aiusage"
AIUSAGE_BIN = TOOL_ROOT / "bin" / "aiusage"
CLAUDE_READER = TOOL_ROOT / "readers" / "claude-reader.py"
CODEX_READER = TOOL_ROOT / "readers" / "codex-reader.py"

DAY = "2026-03-04"
DAY_ARGS = ["--since", "20260304", "--until", "20260304"]

# Synthetic LiteLLM-shaped rates; tests never fetch the real list.
PRICES = {
    "gpt-5": {
        "input_cost_per_token": 5e-06,
        "output_cost_per_token": 1.5e-05,
        "cache_read_input_token_cost": 5e-07,
        "cache_creation_input_token_cost": 0.0,
    },
    "gpt-5.5": {
        "input_cost_per_token": 5e-06,
        "output_cost_per_token": 1.5e-05,
    },
}


@pytest.fixture(autouse=True)
def seeded_prices(isolated_storage_homes):
    """A fresh cached price list in the test's data home, so sync never fetches."""
    cache = (
        isolated_storage_homes["AI_DEV_TOOLS_DATA_HOME"]
        / "aiusage"
        / "cache"
        / "litellm_pricing.json"
    )
    cache.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cache.write_text(json.dumps({"_fetched_at": stamp, "models": PRICES}))
    return cache


def load_aiusage():
    loader = importlib.machinery.SourceFileLoader(
        "aiusage_accounting_cli", str(AIUSAGE_BIN)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def ts(minute: int, second: int = 0) -> str:
    return f"{DAY}T12:{minute:02d}:{second:02d}.000Z"


def assistant(
    req: str,
    msg: str,
    *,
    model: str = "claude-opus-test",
    usage: dict,
    content: list | None = None,
    minute: int = 0,
    second: int = 0,
    **extra,
) -> dict:
    return {
        "type": "assistant",
        "requestId": req,
        "timestamp": ts(minute, second),
        "sessionId": "session-one",
        "message": {
            "id": msg,
            "model": model,
            "usage": usage,
            "content": content or [{"type": "text", "text": "ok"}],
        },
        **extra,
    }


def user(content, *, minute: int = 0, second: int = 0, **extra) -> dict:
    return {
        "type": "user",
        "timestamp": ts(minute, second),
        "sessionId": "session-one",
        "message": {"role": "user", "content": content},
        **extra,
    }


def write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def run_reader(reader: Path, root: Path, *extra: str) -> dict:
    result = subprocess.run(
        [sys.executable, str(reader), *DAY_ARGS, "--root", str(root), *extra],
        env={**os.environ, "TZ": "UTC"},
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout)


def daily_by_model(out: dict) -> dict:
    return {row["model"]: row for row in out["daily"]}


def shape_by_model(out: dict) -> dict:
    return {row["model"]: row for row in out["shape"]}


ADVISOR_USAGE = {
    "input_tokens": 4,
    "output_tokens": 900,
    "cache_read_input_tokens": 396000,
    "cache_creation_input_tokens": 5600,
    "cache_creation": {
        "ephemeral_1h_input_tokens": 4000,
        "ephemeral_5m_input_tokens": 0,
    },
    "iterations": [
        {
            "type": "message",
            "input_tokens": 2,
            "output_tokens": 400,
            "cache_read_input_tokens": 196000,
            "cache_creation_input_tokens": 4000,
            "cache_creation": {
                "ephemeral_5m_input_tokens": 0,
                "ephemeral_1h_input_tokens": 4000,
            },
        },
        {
            "type": "advisor_message",
            "model": "claude-advisor-test",
            "input_tokens": 220000,
            "output_tokens": 12000,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "cache_creation": {
                "ephemeral_5m_input_tokens": 0,
                "ephemeral_1h_input_tokens": 0,
            },
        },
        {
            "type": "message",
            "input_tokens": 2,
            "output_tokens": 500,
            "cache_read_input_tokens": 200000,
            "cache_creation_input_tokens": 1600,
            "cache_creation": {
                "ephemeral_5m_input_tokens": 1600,
                "ephemeral_1h_input_tokens": 0,
            },
        },
    ],
}


# --- 1. Advisor iterations -----------------------------------------------------


def test_claude_reader_counts_advisor_iterations_under_their_own_model(tmp_path):
    root = tmp_path / "projects"
    write_jsonl(
        root / "proj" / "session-one.jsonl",
        [
            assistant("req-1", "msg-1", usage=ADVISOR_USAGE, minute=1),
            assistant(
                "req-1",
                "msg-1",
                usage=ADVISOR_USAGE,
                minute=1,
                second=1,
                content=[{"type": "text", "text": "second block"}],
            ),
        ],
    )

    by_model = daily_by_model(run_reader(CLAUDE_READER, root))

    assert set(by_model) == {"claude-opus-test", "claude-advisor-test"}
    main = by_model["claude-opus-test"]
    assert main["input_tokens"] == 4
    assert main["output_tokens"] == 900
    assert main["cache_read_tokens"] == 396000
    assert main["cache_creation_tokens"] == 5600
    assert main["messages"] == 1
    advisor = by_model["claude-advisor-test"]
    assert advisor["input_tokens"] == 220000
    assert advisor["output_tokens"] == 12000
    assert advisor["cache_read_tokens"] == 0
    assert advisor["cache_creation_tokens"] == 0
    assert advisor["messages"] == 1


def test_claude_reader_counts_a_fallback_request_once(tmp_path):
    def tokens(written, one_hour, **extra):
        return {
            "input_tokens": 2,
            "output_tokens": 158,
            "cache_read_input_tokens": 7852,
            "cache_creation_input_tokens": written,
            "cache_creation": {"ephemeral_1h_input_tokens": one_hour},
            **extra,
        }

    # The top level repeats the model that took over, not the first attempt.
    usage = tokens(
        2000,
        500,
        iterations=[
            tokens(1500, 1500, type="message", model="claude-first-test"),
            tokens(2000, 500, type="fallback_message", model="claude-opus-test"),
        ],
    )
    root = tmp_path / "projects"
    write_jsonl(root / "proj" / "s.jsonl", [assistant("r", "m", usage=usage, minute=1)])

    by_model = daily_by_model(run_reader(CLAUDE_READER, root))

    assert set(by_model) == {"claude-opus-test"}
    row = by_model["claude-opus-test"]
    assert (row["input_tokens"], row["output_tokens"], row["messages"]) == (2, 158, 1)
    assert (row["cache_read_tokens"], row["cache_creation_tokens"]) == (7852, 2000)
    assert row["cache_creation_1h_tokens"] == 500


# --- 2. Cache-write TTL --------------------------------------------------------


def test_claude_reader_emits_one_hour_cache_writes_as_a_subset(tmp_path):
    root = tmp_path / "projects"
    write_jsonl(
        root / "proj" / "session-one.jsonl",
        [
            assistant("req-1", "msg-1", usage=ADVISOR_USAGE, minute=1),
            assistant(
                "req-2",
                "msg-2",
                minute=2,
                usage={
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "cache_creation_input_tokens": 150,
                    "cache_creation": {
                        "ephemeral_1h_input_tokens": 100,
                        "ephemeral_5m_input_tokens": 50,
                    },
                },
            ),
            assistant(
                "req-3",
                "msg-3",
                minute=3,
                usage={
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "cache_creation_input_tokens": 70,
                },
            ),
        ],
    )

    main = daily_by_model(run_reader(CLAUDE_READER, root))["claude-opus-test"]

    assert main["cache_creation_tokens"] == 5600 + 150 + 70
    assert main["cache_creation_1h_tokens"] == 4000 + 100


def test_cost_prices_one_hour_writes_at_their_own_rate():
    aiusage = load_aiusage()
    tokens = {"cache_create_tokens": 300, "cache_create_1h_tokens": 100}
    entry = {
        "input_cost_per_token": 1.0,
        "cache_creation_input_token_cost": 1.25,
        "cache_creation_input_token_cost_above_1hr": 2.5,
    }
    assert aiusage.compute_cost_from_pricing(tokens, entry) == 200 * 1.25 + 100 * 2.5

    without_1h_rate = {
        "input_cost_per_token": 1.0,
        "cache_creation_input_token_cost": 1.25,
    }
    assert aiusage.compute_cost_from_pricing(tokens, without_1h_rate) == (
        200 * 1.25 + 100 * 2.0
    )


def test_cost_uses_the_input_rate_when_a_write_rate_is_missing():
    aiusage = load_aiusage()
    entry = {"input_cost_per_token": 2.0}
    assert aiusage.compute_cost_from_pricing({"cache_create_tokens": 3}, entry) == 6.0


@pytest.mark.parametrize("estimated", [False, True])
def test_report_says_when_cache_writes_are_estimated(
    tmp_path, monkeypatch, capsys, estimated
):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    payload = fixture_payload(today)
    if estimated:
        payload["daily"][0]["cache_creation_estimated_tokens"] = 300
    use_fixture(monkeypatch, tmp_path, payload)
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    assert quiet_sync(aiusage, fixture_config(aiusage, "host-a"), conn, today) == 0
    capsys.readouterr()
    aiusage.report_run(conn, 7, by_host=False)
    assert ("did not report all cache writes" in capsys.readouterr().out) is estimated


def test_open_db_adds_one_hour_column_to_existing_db(tmp_path):
    aiusage = load_aiusage()
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE daily_usage (
          date TEXT NOT NULL, host TEXT NOT NULL, tool TEXT NOT NULL,
          provider TEXT NOT NULL DEFAULT '', model TEXT NOT NULL,
          input_tokens INTEGER NOT NULL DEFAULT 0,
          output_tokens INTEGER NOT NULL DEFAULT 0,
          cache_create_tokens INTEGER NOT NULL DEFAULT 0,
          cache_read_tokens INTEGER NOT NULL DEFAULT 0,
          cost_usd REAL NOT NULL DEFAULT 0,
          last_ingested_at TEXT NOT NULL, source_raw TEXT,
          PRIMARY KEY (date, host, tool, provider, model)
        )
        """
    )
    conn.execute(
        "INSERT INTO daily_usage (date, host, tool, provider, model, cache_create_tokens,"
        " cost_usd, last_ingested_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (DAY, "host-a", "claude", "anthropic", "m", 10, 1.5, "x"),
    )
    conn.commit()
    conn.close()

    conn = aiusage.open_db(db)

    row = conn.execute(
        "SELECT cache_create_tokens, cache_create_1h_tokens, cost_usd FROM daily_usage"
    ).fetchone()
    assert row == (10, 0, 1.5)


def write_fixture_config(tmp_path: Path, hosts: list[dict]) -> Path:
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "local": False,
                "hosts": hosts,
                "tools": [{"name": "fixture", "detect": "true"}],
            }
        ),
        encoding="utf-8",
    )
    return config


def fixture_config(aiusage, *host_names: str):
    return aiusage.Config(
        hosts=[aiusage.HostCfg(name=name, ssh="") for name in host_names],
        tools=[aiusage.ToolCfg(name="fixture", detect="true")],
        pricing=aiusage.PricingCfg(),
    )


def fixture_payload(today: str, **extra) -> dict:
    return {
        "daily": [
            {
                "date": today,
                "provider": "openai",
                "model": "gpt-5",
                "input_tokens": 1000,
                "output_tokens": 100,
                "cache_creation_tokens": 300,
                "cache_creation_1h_tokens": 100,
                "cache_read_tokens": 0,
                "messages": 1,
            }
        ],
        **extra,
    }


def use_fixture(monkeypatch, tmp_path: Path, payload: dict) -> None:
    fixture = tmp_path / "reader.json"
    fixture.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("AIUSAGE_FIXTURE_READER_JSON", str(fixture))


def quiet_sync(aiusage, cfg, conn, today: str) -> int:
    day = today.replace("-", "")
    with redirect_stdout(io.StringIO()):
        return aiusage.sync_run(cfg, conn, day, day, None)


def test_sync_stores_and_prices_one_hour_cache_writes(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    use_fixture(monkeypatch, tmp_path, fixture_payload(today))
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    pricing = aiusage.load_litellm_pricing()
    pricing["gpt-5"] = dict(
        pricing["gpt-5"],
        cache_creation_input_token_cost=1e-6,
        cache_creation_input_token_cost_above_1hr=3e-6,
    )
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda *a, **k: pricing)

    assert quiet_sync(aiusage, fixture_config(aiusage, "host-a"), conn, today) == 0

    cw, cw1h, cost = conn.execute(
        "SELECT cache_create_tokens, cache_create_1h_tokens, cost_usd FROM daily_usage"
    ).fetchone()
    assert (cw, cw1h) == (300, 100)
    entry = pricing["gpt-5"]
    expected = (
        1000 * entry["input_cost_per_token"]
        + 100 * entry["output_cost_per_token"]
        + 200 * 1e-6
        + 100 * 3e-6
    )
    assert abs(cost - expected) < 1e-12


# --- 3. Duplicate hosts --------------------------------------------------------


def test_hosts_reporting_the_same_source_store_rows_once(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    use_fixture(
        monkeypatch, tmp_path, fixture_payload(today, source_anchors=["shared-home"])
    )
    conn = aiusage.open_db(tmp_path / "aiusage.db")

    cfg = fixture_config(aiusage, "host-a", "host-b")
    assert quiet_sync(aiusage, cfg, conn, today) == 0
    assert quiet_sync(aiusage, fixture_config(aiusage, "host-b"), conn, today) == 0

    hosts = [r[0] for r in conn.execute("SELECT host FROM daily_usage").fetchall()]
    assert hosts == ["host-a"]


def test_hosts_with_different_sources_keep_separate_rows(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    for host, source in [("host-a", "home-a"), ("host-b", "home-b")]:
        use_fixture(
            monkeypatch, tmp_path, fixture_payload(today, source_anchors=[source])
        )
        assert quiet_sync(aiusage, fixture_config(aiusage, host), conn, today) == 0

    hosts = sorted(
        r[0] for r in conn.execute("SELECT host FROM daily_usage").fetchall()
    )
    assert hosts == ["host-a", "host-b"]


def test_source_identity_drift_keeps_the_canonical_host(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    use_fixture(
        monkeypatch, tmp_path, fixture_payload(today, source_anchors=["s1", "s2"])
    )
    assert (
        quiet_sync(aiusage, fixture_config(aiusage, "host-a", "host-b"), conn, today)
        == 0
    )
    use_fixture(
        monkeypatch, tmp_path, fixture_payload(today, source_anchors=["s2", "s3"])
    )
    assert (
        quiet_sync(aiusage, fixture_config(aiusage, "host-b", "host-a"), conn, today)
        == 0
    )

    hosts = [r[0] for r in conn.execute("SELECT host FROM daily_usage").fetchall()]
    assert hosts == ["host-a"]


def test_host_whose_store_changes_gets_its_own_rows(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    conn = aiusage.open_db(tmp_path / "aiusage.db")

    def sync_one(host: str, anchors: list[str], output: int) -> None:
        payload = fixture_payload(today, source_anchors=anchors)
        payload["daily"][0]["output_tokens"] = output
        use_fixture(monkeypatch, tmp_path, payload)
        assert quiet_sync(aiusage, fixture_config(aiusage, host), conn, today) == 0

    sync_one("host-a", ["shared"], 100)
    sync_one("host-b", ["shared"], 100)
    sync_one("host-a", ["shared"], 150)
    sync_one("host-b", ["fresh"], 70)

    rows = dict(conn.execute("SELECT host, output_tokens FROM daily_usage").fetchall())
    assert rows == {"host-a": 150, "host-b": 70}


def test_empty_store_reports_no_source_anchors(tmp_path):
    root = tmp_path / "projects"
    root.mkdir()
    assert run_reader(CLAUDE_READER, root)["source_anchors"] == []
    codex = tmp_path / "codex"
    codex.mkdir()
    assert run_reader(CODEX_READER, codex)["source_anchors"] == []


def test_claude_source_anchors_follow_path_and_sessions(tmp_path):
    root = tmp_path / "projects"
    record = assistant("req-1", "msg-1", usage={"input_tokens": 1, "output_tokens": 1})
    write_jsonl(root / "proj" / "session-one.jsonl", [record])
    first = run_reader(CLAUDE_READER, root)["source_anchors"]
    assert len(first) == 1
    assert first == run_reader(CLAUDE_READER, root)["source_anchors"]

    write_jsonl(root / "proj" / "session-two.jsonl", [record])
    grown = run_reader(CLAUDE_READER, root)["source_anchors"]
    assert set(first) < set(grown)

    copy = tmp_path / "elsewhere" / "projects"
    write_jsonl(copy / "proj" / "session-one.jsonl", [record])
    assert not set(run_reader(CLAUDE_READER, copy)["source_anchors"]) & set(grown)


def test_codex_reader_emits_source_anchors(tmp_path):
    session_dir = tmp_path / "codex" / "2026" / "03" / "04"
    session_dir.mkdir(parents=True)
    (session_dir / "rollout.jsonl").write_text("{}\n", encoding="utf-8")
    out = run_reader(CODEX_READER, tmp_path / "codex")
    assert len(out["source_anchors"]) == 1


def test_dedupe_hosts_removes_identical_historical_rows(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    base = dict(
        conn=conn,
        date="2026-02-03",
        tool="codex",
        provider="openai",
        model="gpt-5",
        cost_usd=1.0,
        source_raw="{}",
        last_ingested_at="x",
        today="2026-02-04",
    )
    same = {"input_tokens": 10, "output_tokens": 20}
    for host, anchors in [
        ("host-a", ["shared-source"]),
        ("host-b", ["shared-source"]),
        ("host-c", ["shared-source"]),
        ("host-e", ["independent-source"]),
    ]:
        aiusage.upsert_daily_row(host=host, tokens=same, **base)
        aiusage.canonical_host_for_source(conn, "codex", host, anchors, "x")
    aiusage.upsert_daily_row(host="host-d", tokens={"input_tokens": 11}, **base)
    for host in ["host-a", "host-b"]:
        aiusage.upsert_shape_row(
            conn,
            "2026-02-03",
            host,
            "codex",
            "openai",
            "gpt-5",
            {"assistant_turns": 1},
            {"assistant_turns"},
            "x",
            "2026-02-04",
        )
    conn.commit()

    dupes = aiusage.find_duplicate_host_rows(conn)
    assert [(d["host"], d["kept_host"]) for d in dupes] == [
        ("host-b", "host-a"),
        ("host-c", "host-a"),
    ]
    assert aiusage.delete_duplicate_host_rows(conn, dupes) == 2

    hosts = sorted(
        r[0] for r in conn.execute("SELECT host FROM daily_usage").fetchall()
    )
    assert hosts == ["host-a", "host-d", "host-e"]
    shape_hosts = [r[0] for r in conn.execute("SELECT host FROM daily_usage_shape")]
    assert shape_hosts == ["host-a"]


# --- 4. Tool counts ------------------------------------------------------------


def test_claude_reader_counts_tool_uses_on_repeated_lines(tmp_path):
    root = tmp_path / "projects"
    usage = {"input_tokens": 1, "output_tokens": 1}
    agent_use = {"type": "tool_use", "id": "tool-1", "name": "Agent", "input": {}}
    write_jsonl(
        root / "proj" / "session-one.jsonl",
        [
            user("please do the thing", minute=0),
            user("<task-notification>done</task-notification>", minute=0, second=1),
            user("Caveat: meta", minute=0, second=2, isMeta=True),
            user(
                [
                    {"type": "text", "text": "look at this picture"},
                    {"type": "image", "source": {}},
                ],
                minute=0,
                second=3,
            ),
            assistant(
                "req-1",
                "msg-1",
                usage=usage,
                minute=1,
                content=[{"type": "thinking", "thinking": ""}],
            ),
            assistant(
                "req-1", "msg-1", usage=usage, minute=1, second=1, content=[agent_use]
            ),
            assistant(
                "req-1", "msg-1", usage=usage, minute=1, second=2, content=[agent_use]
            ),
            assistant(
                "req-1",
                "msg-1",
                usage=usage,
                minute=1,
                second=3,
                content=[{"type": "tool_use", "id": "tool-2", "name": "Task"}],
            ),
            assistant(
                "req-1",
                "msg-1",
                usage=usage,
                minute=1,
                second=4,
                content=[{"type": "tool_use", "id": "tool-3", "name": "Bash"}],
            ),
            user(
                [
                    {"type": "tool_result", "tool_use_id": "tool-1", "content": "x"},
                    {"type": "tool_result", "tool_use_id": "tool-2", "content": "x"},
                    {"type": "tool_result", "tool_use_id": "tool-3", "content": "x"},
                ],
                minute=2,
            ),
        ],
    )
    write_jsonl(
        root / "proj" / "session-one" / "subagents" / "agent-x.jsonl",
        [
            user("Subagent brief written by the parent agent", minute=3),
            assistant("req-9", "msg-9", usage=usage, minute=4),
        ],
    )

    shape = shape_by_model(run_reader(CLAUDE_READER, root))["claude-opus-test"]

    assert shape["tool_uses"] == 3
    assert shape["agent_calls"] == 2
    assert shape["bash_calls"] == 1
    assert shape["tool_results"] == 3
    assert shape["user_prompts"] == 2
    assert shape["assistant_turns"] == 2


def test_reingest_rewrites_historical_shape_rows(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    args = ("2026-02-03", "host-a", "claude", "anthropic", "m")
    common = ({"assistant_turns"}, "x", "2026-02-04")

    assert aiusage.upsert_shape_row(conn, *args, {"assistant_turns": 1}, *common)
    assert aiusage.upsert_shape_row(
        conn, *args, {"assistant_turns": 9}, *common, reingest=True
    )

    turns = conn.execute("SELECT assistant_turns FROM daily_usage_shape").fetchone()
    assert turns == (9,)


def test_historical_row_with_same_total_takes_a_new_one_hour_split(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    base = dict(
        conn=conn,
        date="2026-02-03",
        host="host-a",
        tool="claude",
        provider="anthropic",
        model="m",
        source_raw="{}",
        last_ingested_at="x",
        today="2026-02-04",
    )
    tokens = {"input_tokens": 10, "cache_create_tokens": 100}
    assert aiusage.upsert_daily_row(tokens=tokens, cost_usd=1.0, **base)

    split = dict(tokens, cache_create_1h_tokens=40)
    assert aiusage.upsert_daily_row(tokens=split, cost_usd=2.0, **base)
    smaller = {
        "input_tokens": 9,
        "cache_create_tokens": 100,
        "cache_create_1h_tokens": 90,
    }
    assert not aiusage.upsert_daily_row(tokens=smaller, cost_usd=3.0, **base)

    row = conn.execute(
        "SELECT cache_create_1h_tokens, cost_usd FROM daily_usage"
    ).fetchone()
    assert row == (40, 2.0)


# --- 5. Zero-cost heal ---------------------------------------------------------


def test_heal_reprices_zero_cost_rows_once_a_price_exists(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    base = dict(
        conn=conn,
        date="2026-02-03",
        host="host-a",
        tool="fixture",
        provider="openai",
        source_raw="{}",
        last_ingested_at="x",
        today="2026-02-04",
    )
    tokens = {"input_tokens": 1000, "output_tokens": 100}
    aiusage.upsert_daily_row(model="gpt-5", tokens=tokens, cost_usd=0.0, **base)
    aiusage.upsert_daily_row(model="gpt-5.5", tokens=tokens, cost_usd=123.0, **base)
    aiusage.upsert_daily_row(model="not-priced", tokens=tokens, cost_usd=0.0, **base)
    conn.commit()
    pricing = aiusage.load_litellm_pricing()

    assert aiusage.heal_zero_cost_rows(conn, pricing) == 1

    costs = dict(conn.execute("SELECT model, cost_usd FROM daily_usage").fetchall())
    expected = aiusage.compute_cost_from_pricing(
        tokens, aiusage.resolve_model_pricing(pricing, "openai", "gpt-5")
    )
    assert costs == {"gpt-5": expected, "gpt-5.5": 123.0, "not-priced": 0.0}
    assert expected > 0


def test_sync_heals_zero_cost_rows(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    use_fixture(monkeypatch, tmp_path, fixture_payload(today))
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    aiusage.upsert_daily_row(
        conn,
        date="2026-02-03",
        host="host-a",
        tool="fixture",
        provider="openai",
        model="gpt-5",
        tokens={"input_tokens": 1000},
        cost_usd=0.0,
        source_raw="{}",
        last_ingested_at="x",
        today=today,
    )
    conn.commit()

    assert quiet_sync(aiusage, fixture_config(aiusage, "host-a"), conn, today) == 0

    cost = conn.execute(
        "SELECT cost_usd FROM daily_usage WHERE date='2026-02-03'"
    ).fetchone()[0]
    assert cost > 0


@pytest.mark.parametrize(("cache_age", "refetched"), [(7200, True), (60, False)])
def test_sync_refetches_pricing_for_an_unpriced_model(
    tmp_path, monkeypatch, cache_age, refetched
):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    use_fixture(monkeypatch, tmp_path, fixture_payload(today))
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    aiusage.upsert_daily_row(
        conn,
        date="2026-02-03",
        host="host-a",
        tool="fixture",
        provider="openai",
        model="brand-new-model",
        tokens={"input_tokens": 1000},
        cost_usd=0.0,
        source_raw="{}",
        last_ingested_at="x",
        today=today,
    )
    conn.commit()
    calls = []

    def fake_load(refresh=False, **_kw):
        calls.append(refresh)
        if refresh:
            return {**PRICES, "brand-new-model": dict(PRICES["gpt-5"])}
        return dict(PRICES)

    monkeypatch.setattr(aiusage, "load_litellm_pricing", fake_load)
    monkeypatch.setattr(aiusage, "pricing_cache_age_seconds", lambda: cache_age)
    cfg = fixture_config(aiusage, "host-a")

    assert quiet_sync(aiusage, cfg, conn, today) == 0

    cost = conn.execute(
        "SELECT cost_usd FROM daily_usage WHERE model='brand-new-model'"
    ).fetchone()[0]
    assert calls == ([False, True] if refetched else [False])
    assert (cost > 0) is refetched


# --- report --no-sync ------------------------------------------------------------


def test_report_no_sync_skips_collection(tmp_path):
    config = write_fixture_config(
        tmp_path,
        hosts=[{"name": "host-a", "ssh": "ssh -o BatchMode=yes host-a.invalid"}],
    )
    db = tmp_path / "aiusage.db"

    result = subprocess.run(
        [
            str(AIUSAGE_BIN),
            "report",
            "--no-sync",
            "--config",
            str(config),
            "--db",
            str(db),
        ],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM ingest_log").fetchone()[0] == 0
    conn.close()
    assert not (tmp_path / "aiusage.db.lastsync").exists()


# --- 6. Session ledger -----------------------------------------------------------


def write_session(root: Path) -> None:
    project = root / "proj"
    spawn = {"type": "tool_use", "id": "spawn-1", "name": "Agent", "input": {}}
    write_jsonl(
        project / "session-one.jsonl",
        [
            {"type": "api-request", "id": "ref-1", "timestamp": ts(0, 30)},
            assistant(
                "req-1",
                "msg-1",
                usage=ADVISOR_USAGE,
                minute=1,
                requestRef="ref-1",
                content=[{"type": "thinking", "thinking": ""}],
            ),
            assistant(
                "req-1",
                "msg-1",
                usage=ADVISOR_USAGE,
                minute=2,
                requestRef="ref-1",
                content=[spawn],
            ),
        ],
    )
    sub = project / "session-one" / "subagents"
    write_jsonl(
        sub / "agent-sub1.jsonl",
        [
            {"type": "api-request", "id": "ref-2", "timestamp": ts(3)},
            assistant(
                "req-2",
                "msg-2",
                model="claude-sub-test",
                minute=5,
                requestRef="ref-2",
                usage={
                    "input_tokens": 5,
                    "output_tokens": 7,
                    "cache_creation_input_tokens": 30,
                    "cache_creation": {
                        "ephemeral_5m_input_tokens": 30,
                        "ephemeral_1h_input_tokens": 0,
                    },
                    "cache_read_input_tokens": 11,
                },
            ),
        ],
    )
    (sub / "agent-sub1.meta.json").write_text(
        json.dumps(
            {
                "description": "Synthetic helper",
                "agentType": "general-purpose",
                "model": "sub",
                "toolUseId": "spawn-1",
                "spawnDepth": 1,
            }
        ),
        encoding="utf-8",
    )


def test_session_ledger_stores_one_row_per_request(tmp_path):
    aiusage = load_aiusage()
    root = tmp_path / "projects"
    write_session(root)
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    pricing = {
        "claude-opus-test": {"input_cost_per_token": 1.0},
        "claude-advisor-test": {"input_cost_per_token": 10.0},
    }

    assert aiusage.ingest_claude_session(conn, root, "session-one", pricing) == 2

    rows = {
        r["agent_id"]: r for r in aiusage.query_session_requests(conn, "session-one")
    }
    main = rows["main"]
    assert main["model"] == "claude-opus-test"
    assert main["started_at"] == f"{DAY}T12:00:30Z"
    assert main["ended_at"] == f"{DAY}T12:02:00Z"
    assert main["cache_create_5m_tokens"] == 1600
    assert main["cache_create_1h_tokens"] == 4000
    assert main["advisor_model"] == "claude-advisor-test"
    assert main["advisor_calls"] == 1
    assert main["advisor_input_tokens"] == 220000
    assert main["advisor_output_tokens"] == 12000
    assert main["cost_usd"] == (4 + 1600) * 1.0 + 4000 * 2.0
    assert main["advisor_cost_usd"] == 2200000.0
    sub = rows["sub1"]
    assert sub["parent_agent_id"] == "main"
    assert sub["description"] == "Synthetic helper"
    assert sub["requested_model"] == "sub"
    assert sub["model"] == "claude-sub-test"
    assert sub["cache_create_5m_tokens"] == 30
    assert sub["advisor_calls"] == 0

    assert aiusage.ingest_claude_session(conn, root, "session-one", pricing) == 2
    count = conn.execute("SELECT COUNT(*) FROM request_usage").fetchone()[0]
    assert count == 2


def test_session_command_reports_agents(tmp_path):
    root = tmp_path / "projects"
    write_session(root)
    config = write_fixture_config(tmp_path, hosts=[])

    result = subprocess.run(
        [
            str(AIUSAGE_BIN),
            "session",
            "session-one",
            "--root",
            str(root),
            "--config",
            str(config),
            "--db",
            str(tmp_path / "aiusage.db"),
        ],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Synthetic helper" in result.stdout
    assert "main" in result.stdout
    assert "claude-advisor-test" in result.stdout
