"""What a sync leaves in the database: every token and dollar once, and exit codes."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from test_aiusage_accounting import load_aiusage, seeded_prices  # noqa: F401

NOON = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
# Dollars per million tokens: input 2, output 10, writes 2.5 and 4, reads 0.2.
RATES = {
    "input_cost_per_token": 2e-6,
    "output_cost_per_token": 10e-6,
    "cache_creation_input_token_cost": 2.5e-6,
    "cache_creation_input_token_cost_above_1hr": 4e-6,
    "cache_read_input_token_cost": 0.2e-6,
}
USAGE = (
    "date, tool, provider, model, input_tokens, output_tokens, cache_create_tokens, "
)
USAGE += "cache_create_1h_tokens, cache_read_tokens"


def day(days_ago):
    return (NOON - timedelta(days=days_ago)).date().isoformat()


def stamp(days_ago):
    return (NOON - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def claude(request, days_ago, **usage):
    return {
        "type": "assistant",
        "requestId": request,
        "timestamp": stamp(days_ago),
        "message": {"id": request, "model": "claude-m", "usage": usage},
    }


def codex(days_ago, running, **usage):
    info = {
        "model": "gpt-5",
        "last_token_usage": usage,
        "total_token_usage": {"input_tokens": running},
    }
    return {
        "type": "event_msg",
        "timestamp": stamp(days_ago),
        "payload": {"type": "token_count", "info": info},
    }


class Machine:
    def __init__(self, tmp_path, aiusage, capsys):
        self.home = tmp_path / "home"
        self.config = tmp_path / "config.json"
        self.db = tmp_path / "usage.db"
        self.aiusage = aiusage
        self.capsys = capsys
        self.configure("claude", "codex")

    def configure(self, *tools, hosts=(), **detect):
        entries = [{"name": t, "detect": detect.get(t, "true")} for t in tools]
        settings = {"local_name": "laptop", "tools": entries, "hosts": list(hosts)}
        self.config.write_text(json.dumps(settings))

    def log(self, name, *records):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(record) + "\n" for record in records))
        return path

    def sync(self, *args, days=10):
        """Run `aiusage sync`. Returns its exit code and what it printed."""
        options = ["--config", str(self.config), "--db", str(self.db)]
        code = self.aiusage.main(["sync", "--days", str(days), *options, *args])
        out = self.capsys.readouterr()
        return code, out.out + out.err

    def query(self, sql):
        with sqlite3.connect(self.db) as conn:
            return conn.execute(sql).fetchall()

    def usage(self):
        return self.query(f"SELECT {USAGE} FROM daily_usage ORDER BY 1, 2, 4")

    def costs(self):
        rows = self.query("SELECT date, model, cost_usd FROM daily_usage")
        return {(date, model): cost for date, model, cost in rows}


@pytest.fixture
def machine(tmp_path, seeded_prices, monkeypatch, capsys):  # noqa: F811
    prices = json.loads(seeded_prices.read_text())
    prices["models"] = {"claude-m": RATES, "gpt-5": RATES}
    seeded_prices.write_text(json.dumps(prices))
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TZ", "UTC")
    return Machine(tmp_path, load_aiusage(), capsys)


CLAUDE_LOG = ".claude/projects/p/s.jsonl"
CODEX_LOG = f".codex/sessions/{day(4).replace('-', '/')}/rollout-a.jsonl"


def test_repeated_syncs_store_and_price_every_token_once(machine):
    first = claude(
        "r1",
        3,
        input_tokens=1_000_000,
        output_tokens=100_000,
        cache_creation_input_tokens=400_000,
        cache_creation={"ephemeral_1h_input_tokens": 100_000},
        cache_read_input_tokens=5_000_000,
    )
    second = claude("r2", 3, input_tokens=500_000)
    today = claude("r3", 0, output_tokens=200_000)
    machine.log(CLAUDE_LOG, first, second, today)
    machine.log(
        CODEX_LOG,
        codex(4, 1000, input_tokens=1000, cached_input_tokens=600, output_tokens=10),
        codex(2, 3000, input_tokens=2000, cached_input_tokens=0, output_tokens=20),
    )

    code, log = machine.sync()
    assert code == 0, log
    old = [
        (day(4), "codex", "openai", "gpt-5", 400, 10, 0, 0, 600),
        (day(3), "claude", "anthropic", "claude-m")
        + (1_500_000, 100_000, 400_000, 100_000, 5_000_000),
        (day(2), "codex", "openai", "gpt-5", 2000, 20, 0, 0, 0),
    ]
    new = (day(0), "claude", "anthropic", "claude-m", 0, 200_000, 0, 0, 0)
    assert machine.usage() == [*old, new]
    costs = {
        (day(4), "gpt-5"): 0.0008 + 0.0001 + 0.00012,
        # input 3, output 1, 300,000 short and 100,000 long writes, reads
        (day(3), "claude-m"): 3 + 1 + 0.75 + 0.4 + 1,
        (day(2), "gpt-5"): 0.004 + 0.0002,
        (day(0), "claude-m"): 2,
    }
    assert machine.costs() == pytest.approx(costs)

    before = machine.query("SELECT * FROM daily_usage_shape ORDER BY 1, 2, 3, 4, 5")
    code, log = machine.sync()
    assert code == 0
    assert machine.usage() == [*old, new]
    assert machine.costs() == pytest.approx(costs)
    # Only the current day is written again, the others are kept.
    assert "1 row (+1 kept)" in log and "0 rows (+2 kept)" in log
    after = machine.query("SELECT * FROM daily_usage_shape ORDER BY 1, 2, 3, 4, 5")
    assert [row[:-2] for row in after] == [row[:-2] for row in before]

    # The day goes on, and an old log is deleted.
    more = claude("r4", 0, output_tokens=100_000)
    machine.log(CLAUDE_LOG, today, more)
    assert machine.sync()[0] == 0
    grown = (*new[:5], 300_000, 0, 0, 0)
    assert machine.usage() == [*old, grown]
    assert machine.costs()[day(0), "claude-m"] == pytest.approx(3)
    assert machine.query(
        "SELECT date, assistant_turns, sessions FROM daily_usage_shape "
        "WHERE tool='claude' ORDER BY date"
    ) == [(day(3), 2, 1), (day(0), 2, 1)]


def test_a_longer_window_adds_older_days(machine):
    machine.configure("claude")
    machine.log(
        CLAUDE_LOG, *[claude(f"r{n}", n, input_tokens=n + 1) for n in (0, 1, 5)]
    )
    assert machine.sync(days=2)[0] == 0
    assert [(row[0], row[4]) for row in machine.usage()] == [(day(1), 2), (day(0), 1)]
    assert machine.sync(days=6)[0] == 0
    assert [row[4] for row in machine.usage()] == [6, 2, 1]


def test_sync_reprices_history_only_on_request(machine, seeded_prices):  # noqa: F811
    machine.configure("claude")
    machine.log(CLAUDE_LOG, claude("r1", 3, input_tokens=1_000_000))
    assert machine.sync()[0] == 0
    prices = json.loads(seeded_prices.read_text())
    prices["models"]["claude-m"] = {**RATES, "input_cost_per_token": 7e-6}
    seeded_prices.write_text(json.dumps(prices))
    assert machine.sync()[0] == 0
    assert machine.costs() == pytest.approx({(day(3), "claude-m"): 2})
    assert machine.sync("--reingest")[0] == 0
    assert machine.costs() == pytest.approx({(day(3), "claude-m"): 7})


def test_a_failing_reader_costs_no_other_tool_its_rows(machine):
    # Codex is found, but its folder is gone when the reader runs.
    machine.log(CLAUDE_LOG, claude("r1", 1, input_tokens=5))
    code, log = machine.sync()
    assert code == 1
    assert "root not found" in log and "(host laptop)" in log
    assert [row[4] for row in machine.usage()] == [5]
    ingests = "SELECT host, tool, status, rows_written FROM ingest_log ORDER BY tool"
    assert machine.query(ingests) == [
        ("laptop", "claude", "ok", 1),
        ("laptop", "codex", "exec_error", 0),
    ]
    ((error,),) = machine.query("SELECT error FROM ingest_log WHERE tool='codex'")
    assert error.startswith("root not found")


def test_absent_and_empty_tools_are_no_failure(machine):
    machine.configure("claude", "codex", codex="false")
    machine.log(CLAUDE_LOG, claude("r1", 60, input_tokens=5))
    assert machine.sync()[0] == 0
    assert machine.usage() == []
    assert machine.query("SELECT tool, status FROM ingest_log ORDER BY tool") == [
        ("claude", "no_data"),
        ("codex", "tool_absent"),
    ]


def test_sync_exit_codes_for_hosts(machine, tmp_path, monkeypatch):
    ssh = tmp_path / "bin" / "ssh"
    ssh.parent.mkdir()
    ssh.write_text("#!/bin/sh\nexit 255\n")
    ssh.chmod(0o755)
    monkeypatch.setenv("PATH", str(ssh.parent), prepend=":")
    machine.log(CLAUDE_LOG, claude("r1", 1, input_tokens=5))
    away = {"name": "away", "ssh": "ssh away.invalid"}

    machine.configure("claude", hosts=[{**away, "enabled": False}])
    code, log = machine.sync()
    assert code == 0
    assert "away: (disabled)" in log

    machine.configure("claude", hosts=[away])
    code, log = machine.sync()
    assert code == 1
    assert "away unreachable" in log
    assert machine.query(
        "SELECT host, status FROM ingest_log ORDER BY rowid DESC LIMIT 2"
    ) == [("away", "unreachable"), ("laptop", "ok")]
    assert [row[4] for row in machine.usage()] == [5]

    code, log = machine.sync("--tool", "claude", "--tool", "codex")
    assert code == 2
    assert "unknown tool(s): codex" in log


def test_tool_filter_syncs_only_that_tool(machine):
    machine.log(CLAUDE_LOG, claude("r1", 1, input_tokens=5))
    machine.log(CODEX_LOG, codex(1, 7, input_tokens=7))
    assert machine.sync("--tool", "codex")[0] == 0
    assert [(row[1], row[4]) for row in machine.usage()] == [("codex", 7)]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["sync", "--days", "0"], "--days must be >= 1"),
        (["report", "--days", "0"], "--days must be >= 1"),
        (["trend", "--weeks", "0"], "--weeks must be >= 1"),
        (["report", "--no-sync", "--no-cache"], "contradict"),
    ],
)
def test_wrong_use_exits_2_without_a_database(machine, args, message):
    assert machine.aiusage.main([*args, "--db", str(machine.db)]) == 2
    assert message in machine.capsys.readouterr().err
    assert not machine.db.exists()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"local": 1}, "'local' must be a boolean"),
        ({"local_name": " "}, "'local_name' must be"),
        ({"hosts": {}}, "'hosts' must be an array"),
        ({"tools": []}, "'tools' must be a non-empty array"),
        ({"hosts": ["ssh a"]}, r"hosts\[0\] must be an object"),
        ({"hosts": [{"name": "a", "ssh": ""}]}, r"hosts\[0\].ssh"),
        ({"hosts": [{"name": "a", "ssh": "ssh a", "enabled": 0}]}, "enabled must be"),
        # Two names for one source would count its usage twice.
        ({"hosts": [{"name": "laptop", "ssh": "ssh a"}]}, "collides"),
        ({"hosts": [{"name": "a", "ssh": "ssh a"}] * 2}, "collides"),
        ({"tools": [{"name": "codex", "detect": "true"}] * 2}, "is a duplicate"),
        (
            {"tools": [{"name": t, "detect": "x"} for t in ("claude", "claude-code")]},
            "duplicates canonical tool 'claude'",
        ),
        ({"tools": [{"name": "codex", "detect": ""}]}, "detect must be"),
        ({"pricing": {"refresh_days": 0}}, "refresh_days"),
        ({"pricing": {"refresh_days": True}}, "refresh_days"),
    ],
)
def test_bad_config_values_are_rejected(tmp_path, change, message):
    aiusage = load_aiusage()
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"local_name": "laptop", **change}))
    with pytest.raises(aiusage.ConfigError, match=message):
        aiusage.load_config(config)


def test_an_old_database_keeps_every_number(tmp_path):
    """Databases from before the provider was part of the key."""
    aiusage = load_aiusage()
    path = tmp_path / "usage.db"
    counters = [c for c in aiusage.SHAPE_COUNTERS if c != "hook_blocks"]
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE daily_usage (date TEXT, host TEXT, tool TEXT, model TEXT, "
            "input_tokens INTEGER, output_tokens INTEGER, cache_create_tokens INTEGER, "
            "cache_read_tokens INTEGER, cost_usd REAL, last_ingested_at TEXT, "
            "source_raw TEXT, PRIMARY KEY (date, host, tool, model))"
        )
        conn.executemany(
            "INSERT INTO daily_usage VALUES ('2026-03-04', 'a', ?, ?, 1, 2, 3, 4, ?, 'x', ?)",
            [
                ("codex", "gpt-5", 1.5, '{"provider": "Gateway"}'),
                ("codex", "plain", None, "no json"),
                ("claude", "claude-m", 2.5, None),
            ],
        )
        conn.execute(
            "CREATE TABLE daily_usage_shape (date TEXT, host TEXT, tool TEXT, "
            f"model TEXT, {', '.join(f'{c} INTEGER' for c in counters)}, "
            "last_ingested_at TEXT, PRIMARY KEY (date, host, tool, model))"
        )
        values = range(1, len(counters) + 1)
        conn.execute(
            f"INSERT INTO daily_usage_shape VALUES ('2026-03-04', 'a', 'codex', 'gpt-5', "
            f"{', '.join(map(str, values))}, 'x')"
        )
    conn.close()

    for _ in range(2):  # opening it again moves nothing twice
        conn = aiusage.open_db(path)
        assert conn.execute(
            f"SELECT {USAGE}, cost_usd FROM daily_usage ORDER BY model"
        ).fetchall() == [
            ("2026-03-04", "claude", "anthropic", "claude-m", 1, 2, 3, 0, 4, 2.5),
            ("2026-03-04", "codex", "gateway", "gpt-5", 1, 2, 3, 0, 4, 1.5),
            ("2026-03-04", "codex", "", "plain", 1, 2, 3, 0, 4, 0),
        ]
        (row,) = conn.execute(
            f"SELECT provider, hook_blocks, {', '.join(counters)} FROM daily_usage_shape"
        )
        assert row == ("openai", 0, *values)
        conn.close()


def test_an_old_tool_name_is_added_to_the_current_one(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "usage.db")
    for tool, tokens, cost in (("claude", 10, 1.0), ("claude-code", 32, 2.5)):
        key = (conn, "2026-03-04", "a", tool, "anthropic", "claude-m")
        counts = dict.fromkeys(aiusage.DUPLICATE_KEY_COLS, tokens)
        aiusage.upsert_daily_row(*key, counts, cost, "{}", "x", "2026-03-04")
        turns = {"assistant_turns": tokens}
        aiusage.upsert_shape_row(*key, turns, set(turns), "x", "2026-03-04")
    conn.commit()
    conn.close()
    conn = aiusage.open_db(tmp_path / "usage.db")
    assert conn.execute(f"SELECT {USAGE}, cost_usd FROM daily_usage").fetchall() == [
        ("2026-03-04", "claude", "anthropic", "claude-m", *[42] * 5, 3.5)
    ]
    shape = conn.execute("SELECT tool, assistant_turns FROM daily_usage_shape")
    assert shape.fetchall() == [("claude", 42)]


def test_dedupe_hosts_deletes_only_with_apply(tmp_path, capsys):
    aiusage = load_aiusage()
    db = tmp_path / "usage.db"
    conn = aiusage.open_db(db)
    # The last host has the same numbers from another store.
    for host, store in (("a", "shared"), ("b", "shared"), ("c", "own")):
        key = (conn, "2026-03-04", host, "claude", "anthropic", "claude-m")
        aiusage.upsert_daily_row(
            *key, {"input_tokens": 5}, 1.25, "{}", "x", "2026-03-04"
        )
        aiusage.canonical_host_for_source(conn, "claude", host, [store], "x")
    conn.commit()

    def hosts():
        return [h for (h,) in conn.execute("SELECT host FROM daily_usage ORDER BY 1")]

    command = ["dedupe-hosts", "--db", str(db)]
    assert aiusage.main(command) == 0
    assert "$1.25" in capsys.readouterr().out
    assert hosts() == ["a", "b", "c"]
    assert aiusage.main([*command, "--apply"]) == 0
    assert hosts() == ["a", "c"]
    conn.close()


# --- Prices -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tokens", "changes", "dollars"),
    [
        ({"input_tokens": 1_000_000}, {}, 2),
        ({"output_tokens": 1_000_000}, {}, 10),
        ({"cache_read_tokens": 1_000_000}, {}, 0.2),
        ({"cache_create_tokens": 1_000_000}, {}, 2.5),
        (
            {"cache_create_tokens": 1_000_000, "cache_create_1h_tokens": 250_000},
            {},
            1.875 + 1,
        ),
        # More long writes than writes at all cannot be billed.
        ({"cache_create_tokens": 1000, "cache_create_1h_tokens": 9999}, {}, 0.004),
        # Without their own rates, writes cost the input rate, long ones twice.
        (
            {"cache_create_tokens": 1_000_000, "cache_create_1h_tokens": 250_000},
            {
                "cache_creation_input_token_cost": None,
                "cache_creation_input_token_cost_above_1hr": None,
            },
            1.5 + 1,
        ),
        ({}, {}, 0),
    ],
)
def test_each_kind_of_token_has_its_own_price(tokens, changes, dollars):
    compute = load_aiusage().compute_cost_from_pricing
    assert compute(tokens, {**RATES, **changes}) == pytest.approx(dollars)
    assert compute(tokens, None) == 0


def test_a_price_is_looked_up_from_exact_to_general():
    resolve = load_aiusage().resolve_model_pricing
    own, prefixed, alias = ({"input_cost_per_token": n} for n in (1, 2, 3))
    empty = {"input_cost_per_token": 0, "output_cost_per_token": None}
    name = "gpt-5.3-codex-spark"
    prices = {name: own, f"gateway/{name}": prefixed, "gpt-5.3-codex": alias}
    assert resolve(prices, "gateway", name) is own
    # An entry without rates is no price.
    prices[name] = empty
    assert resolve(prices, "gateway", name) is prefixed
    assert resolve(prices, "", name) is alias
    assert resolve({name: empty}, "gateway", name) is None

    base = {
        "input_cost_per_token": 1,
        "output_cost_per_token": 2,
        "input_cost_per_token_priority": 3,
        "output_cost_per_token_priority": 4,
        "cache_read_input_token_cost_priority": 5,
    }
    assert resolve({"gpt-5.5": base}, "openai", "gpt-5.5-fast") == {
        "input_cost_per_token": 3,
        "output_cost_per_token": 4,
        "cache_read_input_token_cost": 5,
    }
    # With only one of its two rates, a tier would price the other tokens at 0.
    for kind in ("input", "output"):
        partial = {
            k: v for k, v in base.items() if k != f"{kind}_cost_per_token_priority"
        }
        assert resolve({"gpt-5.5": partial}, "openai", "gpt-5.5-fast") is None
    # Nor may it charge cache reads in full if the model has a lower rate for them.
    no_read = {
        k: v for k, v in base.items() if k != "cache_read_input_token_cost_priority"
    }
    assert resolve({"gpt-5.5": no_read}, "openai", "gpt-5.5-fast") == {
        "input_cost_per_token": 3,
        "output_cost_per_token": 4,
    }
    no_read["cache_read_input_token_cost"] = 1
    assert resolve({"gpt-5.5": no_read}, "openai", "gpt-5.5-fast") is None
