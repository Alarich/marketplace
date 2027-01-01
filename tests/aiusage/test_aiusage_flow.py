from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
AIUSAGE_BIN = ROOT / "aiusage" / "bin" / "aiusage"
SMOKE_CONFIG = ROOT / "tests" / "fixtures" / "aiusage" / "smoke.config.json"
PRICES_FIXTURE = ROOT / "tests" / "fixtures" / "aiusage" / "prices.json"


def seed_prices(data_home: Path) -> Path:
    """Write the synthetic price list as a fresh LiteLLM cache in a data home."""
    cache = data_home / "aiusage" / "cache" / "litellm_pricing.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    models = json.loads(PRICES_FIXTURE.read_text(encoding="utf-8"))
    cache.write_text(json.dumps({"_fetched_at": stamp, "models": models}))
    return cache


@pytest.fixture(autouse=True)
def seeded_prices(isolated_storage_homes):
    """Every test starts with a fresh synthetic price list, so none fetches."""
    return seed_prices(isolated_storage_homes["AI_DEV_TOOLS_DATA_HOME"])


def load_aiusage():
    loader = importlib.machinery.SourceFileLoader("aiusage_cli", str(AIUSAGE_BIN))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def test_pricing_overrides_and_aliases_have_real_rates():
    aiusage = load_aiusage()
    pricing = aiusage.load_litellm_pricing(refresh=False)

    fast = aiusage.resolve_model_pricing(pricing, "openai", "gpt-5.5-fast")
    spark = aiusage.resolve_model_pricing(pricing, "openai", "gpt-5.3-codex-spark")
    auto_review = aiusage.resolve_model_pricing(pricing, "openai", "codex-auto-review")

    assert fast["input_cost_per_token"] == 10.0 / 1_000_000
    assert fast["output_cost_per_token"] == 60.0 / 1_000_000
    assert spark["input_cost_per_token"] > 0
    assert spark["output_cost_per_token"] > 0
    assert auto_review["input_cost_per_token"] == 5.0 / 1_000_000

    pricing["codex-auto-review"] = {
        "input_cost_per_token": 0,
        "output_cost_per_token": 0,
    }
    assert (
        aiusage.resolve_model_pricing(pricing, "openai", "codex-auto-review")[
            "output_cost_per_token"
        ]
        > 0
    )


def fail_fetch(*_args, **_kwargs):
    raise OSError("offline")


def test_corrupt_cache_and_failed_fetch_leave_prices_empty(
    seeded_prices, monkeypatch, capsys
):
    seeded_prices.write_text(
        json.dumps({"_fetched_at": "not-a-date", "models": []}), encoding="utf-8"
    )
    monkeypatch.setattr("urllib.request.urlopen", fail_fetch)
    aiusage = load_aiusage()

    assert aiusage.load_litellm_pricing() == {}
    assert "no cached copy exists" in capsys.readouterr().err
    assert aiusage.last_pricing_error()["error"] == "offline"


def test_failed_refresh_keeps_the_stale_cache(seeded_prices, monkeypatch):
    raw = json.loads(seeded_prices.read_text())
    raw["_fetched_at"] = "2020-01-01T00:00:00Z"
    seeded_prices.write_text(json.dumps(raw))
    monkeypatch.setattr("urllib.request.urlopen", fail_fetch)
    aiusage = load_aiusage()

    pricing = aiusage.load_litellm_pricing()

    assert pricing["gpt-5"]["input_cost_per_token"] > 0
    lines = aiusage._doctor_pricing_lines()
    assert any(line.startswith("ok prices: 3 models cached") for line in lines)
    assert any("last fetch failed" in line for line in lines)


def write_offline_proxy_env(tmp_path: Path, payload: dict) -> dict[str, str]:
    """Reader fixture env whose price fetch fails fast through a dead proxy."""
    env = write_reader_fixture(tmp_path, payload)
    for name in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        env[name] = "http://127.0.0.1:9"
    env.pop("no_proxy", None)
    env.pop("NO_PROXY", None)
    return env


def usage_row(day: str, model: str) -> dict:
    return {
        "date": day,
        "provider": "openai",
        "model": model,
        "input_tokens": 1000,
        "output_tokens": 100,
        "cache_creation_tokens": 0,
        "cache_read_tokens": 0,
        "messages": 1,
    }


def test_report_without_a_price_list_shows_unknown_costs(tmp_path, seeded_prices):
    seeded_prices.unlink()
    today = load_aiusage()._today_utc().date().isoformat()
    db = tmp_path / "aiusage.db"
    env = write_offline_proxy_env(tmp_path, {"daily": [usage_row(today, "gpt-5")]})

    sync = run_aiusage_sync(db, env=env)
    report = run_aiusage_report(db, env=env)

    assert "no cached copy exists" in sync.stderr
    assert "no price for" not in sync.stderr
    first = report.stdout.splitlines()[0]
    assert first.startswith("⚠ prices unknown: no LiteLLM price list is cached")
    assert "the last fetch failed" in first
    assert "aiusage sync --refresh-pricing" in first
    assert "1 model(s) unpriced" in report.stdout
    model_rows = [
        line for line in report.stdout.splitlines() if "| fixture | gpt-5 " in line
    ]
    assert model_rows
    assert all("| ?" in line and "$0.00" not in line for line in model_rows)
    assert "Window total |     | ?" in report.stdout


def test_unpriced_model_is_listed_and_totals_are_lower_bounds(tmp_path):
    today = load_aiusage()._today_utc().date().isoformat()
    db = tmp_path / "aiusage.db"
    env = write_reader_fixture(
        tmp_path,
        {"daily": [usage_row(today, "gpt-5"), usage_row(today, "mystery-model")]},
    )

    sync = run_aiusage_sync(db, env=env)
    report = run_aiusage_report(db, env=env).stdout

    assert "mystery-model" not in sync.stderr
    assert "prices unknown" not in report
    assert "⚠ 1 model(s) unpriced" in report
    assert "mystery-model (1,100 tok)" in report
    assert "LiteLLM price list fetched" in report
    assert "≥$" in report
    mystery = next(
        line for line in report.splitlines() if "mystery-model" in line and "|" in line
    )
    assert "| ?" in mystery


def test_doctor_reports_a_missing_price_list(seeded_prices):
    seeded_prices.unlink()
    doctor = subprocess.run(
        [str(AIUSAGE_BIN), "doctor", "--config", str(SMOKE_CONFIG)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert "warn prices: no LiteLLM price list cached" in doctor.stdout


def test_bundled_pricing_source_is_a_config_error(tmp_path):
    config = tmp_path / "aiusage.json"
    config.write_text(
        json.dumps(
            {
                "local": False,
                "tools": [{"name": "fixture", "detect": "true"}],
                "pricing": {"source": "bundled"},
            }
        ),
        encoding="utf-8",
    )
    doctor = subprocess.run(
        [str(AIUSAGE_BIN), "doctor", "--config", str(config)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert doctor.returncode == 1
    assert "pricing.source' must be 'litellm'" in doctor.stdout


def test_trend_defaults_to_the_most_used_family(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    today = aiusage._today_utc().date().isoformat()
    for model, tokens in [("claude-opus-x", 100), ("gpt-5.5", 1000)]:
        aiusage.upsert_daily_row(
            conn,
            date=today,
            host="example-host",
            tool="fixture",
            provider="openai",
            model=model,
            tokens={"input_tokens": tokens, "output_tokens": tokens},
            cost_usd=0.01,
            source_raw="{}",
            last_ingested_at=aiusage._now_iso(),
            today=today,
        )
    assert aiusage._most_used_family(conn, 4) == aiusage._resolve_family("codex")


def test_codex_family_trend_includes_harness_labels(tmp_path):
    aiusage = load_aiusage()
    db = tmp_path / "aiusage.db"
    conn = aiusage.open_db(db)
    # The one-week trend starts on local Monday, when UTC may still be Sunday.
    today = datetime.now().date().isoformat()
    ingested = aiusage._now_iso()
    for model in ["gpt-5", "codex-auto-review"]:
        assert aiusage.upsert_daily_row(
            conn,
            date=today,
            host="example-host",
            tool="fixture",
            provider="openai",
            model=model,
            tokens={
                "input_tokens": 100,
                "output_tokens": 200,
                "cache_create_tokens": 0,
                "cache_read_tokens": 0,
            },
            cost_usd=0.01,
            source_raw="{}",
            last_ingested_at=ingested,
            today=today,
        )

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = aiusage.trend_run(conn, 1, aiusage._resolve_family("codex"), "cost")

    assert rc == 0
    out = buf.getvalue()
    assert "gpt-5*" in out
    assert "codex*" in out
    assert "auto-review" in out


def test_provider_is_part_of_storage_key(tmp_path):
    aiusage = load_aiusage()
    db = tmp_path / "aiusage.db"
    conn = aiusage.open_db(db)
    today = aiusage._today_utc().date().isoformat()
    ingested = aiusage._now_iso()

    for provider, output in [("openai", 100), ("gateway", 200)]:
        assert aiusage.upsert_daily_row(
            conn,
            date=today,
            host="example-host",
            tool="fixture",
            provider=provider,
            model="gpt-5",
            tokens={
                "input_tokens": output,
                "output_tokens": output,
                "cache_create_tokens": 0,
                "cache_read_tokens": 0,
            },
            cost_usd=0.01,
            source_raw=json.dumps({"provider": provider}),
            last_ingested_at=ingested,
            today=today,
        )

    count = conn.execute(
        "SELECT COUNT(*) FROM daily_usage WHERE model='gpt-5'"
    ).fetchone()[0]
    providers = {
        row[0]
        for row in conn.execute(
            "SELECT provider FROM daily_usage WHERE model='gpt-5'"
        ).fetchall()
    }
    total = aiusage.query_totals(conn, today, today)[0]
    assert count == 2
    assert providers == {"openai", "gateway"}
    assert total["output_tokens"] == 300


def test_shape_upsert_unknown_rendering_and_alias_migration(tmp_path):
    aiusage = load_aiusage()
    db = tmp_path / "aiusage.db"
    conn = aiusage.open_db(db)
    today = aiusage._today_utc().date().isoformat()
    ingested = aiusage._now_iso()

    for model, output in [("gpt-5", 100), ("gpt-5-alt", 200)]:
        aiusage.upsert_daily_row(
            conn,
            date=today,
            host="example-host",
            tool="fixture",
            provider="openai",
            model=model,
            tokens={
                "input_tokens": output,
                "output_tokens": output,
                "cache_create_tokens": 0,
                "cache_read_tokens": 0,
            },
            cost_usd=0.01,
            source_raw="{}",
            last_ingested_at=ingested,
            today=today,
        )

    aiusage.upsert_shape_row(
        conn,
        today,
        "example-host",
        "fixture",
        "openai",
        "gpt-5",
        {"assistant_turns": 1},
        {"assistant_turns"},
        ingested,
        today,
    )
    aiusage.upsert_shape_row(
        conn,
        today,
        "example-host",
        "fixture",
        "openai",
        "gpt-5",
        {"assistant_turns": 2},
        {"assistant_turns"},
        ingested,
        today,
    )

    turns = conn.execute(
        "SELECT assistant_turns FROM daily_usage_shape WHERE model='gpt-5'"
    ).fetchone()[0]
    assert turns == 2
    assert (
        aiusage.parse_shape_row(
            {"date": "not-a-date", "model": "gpt-5", "assistant_turns": 1}
        )
        is None
    )

    rows = aiusage.query_shape_efficiency(conn, today, today)
    by_model = {row["model"]: row for row in rows}
    assert by_model["gpt-5"]["out_turn"] == 50
    assert by_model["gpt-5-alt"]["out_turn"] is None

    out = io.StringIO()
    with redirect_stdout(out):
        aiusage._render_efficiency_drivers(rows, by_host=False)
    rendered = out.getvalue()
    assert "unknown" in rendered
    assert "—" in rendered

    conn.execute(
        """
        INSERT INTO daily_usage_shape (
          date, host, tool, model, assistant_turns, supported_counters, last_ingested_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            today,
            "example-host",
            "claude-code",
            "gpt-5",
            1,
            '["assistant_turns"]',
            ingested,
        ),
    )
    conn.commit()
    conn.close()

    conn = aiusage.open_db(db)
    count_alias = conn.execute(
        "SELECT COUNT(*) FROM daily_usage_shape WHERE tool='claude-code'"
    ).fetchone()[0]
    count_canon = conn.execute(
        "SELECT COUNT(*) FROM daily_usage_shape WHERE tool='claude'"
    ).fetchone()[0]
    assert count_alias == 0
    assert count_canon == 1
    conn.close()


def run_aiusage_sync(db: Path, *, env: dict[str, str] | None = None):
    return subprocess.run(
        [
            str(AIUSAGE_BIN),
            "sync",
            "--config",
            str(SMOKE_CONFIG),
            "--db",
            str(db),
            "--quiet",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )


def run_aiusage_report(db: Path, *, env: dict[str, str] | None = None):
    return subprocess.run(
        [
            str(AIUSAGE_BIN),
            "report",
            "--config",
            str(SMOKE_CONFIG),
            "--db",
            str(db),
            "--no-cache",
            "--quiet",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )


def write_reader_fixture(tmp_path: Path, payload: dict) -> dict[str, str]:
    fixture = tmp_path / "reader.json"
    fixture.write_text(json.dumps(payload), encoding="utf-8")
    env = dict(os.environ)
    env["AIUSAGE_FIXTURE_READER_JSON"] = str(fixture)
    return env


def test_fixture_sync_report_flow_populates_efficiency_table(tmp_path):
    db = tmp_path / "aiusage.db"
    sync = run_aiusage_sync(db)
    assert sync.stderr == ""

    report = run_aiusage_report(db)
    assert "Window total" in report.stdout
    assert "efficiency drivers" in report.stdout
    assert "Out/Turn" in report.stdout
    assert "Tools/100k" in report.stdout

    conn = sqlite3.connect(db)
    shape_rows = conn.execute("SELECT COUNT(*) FROM daily_usage_shape").fetchone()[0]
    assert shape_rows == 1
    conn.close()


def test_daily_only_reader_reports_unknown_shape_values(tmp_path):
    today = load_aiusage()._today_utc().date().isoformat()
    db = tmp_path / "aiusage.db"
    env = write_reader_fixture(
        tmp_path,
        {
            "daily": [
                {
                    "date": today,
                    "provider": "openai",
                    "model": "gpt-5",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                    "cache_creation_tokens": 0,
                    "cache_read_tokens": 0,
                    "messages": 3,
                }
            ]
        },
    )

    sync = run_aiusage_sync(db, env=env)
    assert sync.stderr == ""
    report = run_aiusage_report(db, env=env)

    assert "efficiency drivers" in report.stdout
    assert "unknown" in report.stdout
    assert "—" in report.stdout
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM daily_usage").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM daily_usage_shape").fetchone()[0] == 0
    conn.close()


def test_malformed_shape_preserves_daily_ingest(tmp_path):
    today = load_aiusage()._today_utc().date().isoformat()
    db = tmp_path / "aiusage.db"
    env = write_reader_fixture(
        tmp_path,
        {
            "daily": [
                {
                    "date": today,
                    "provider": "openai",
                    "model": "gpt-5",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                    "cache_creation_tokens": 0,
                    "cache_read_tokens": 0,
                    "messages": 3,
                }
            ],
            "shape": [
                {
                    "date": today,
                    "provider": "openai",
                    "model": "gpt-5",
                    "assistant_turns": "not-a-number",
                }
            ],
        },
    )

    sync_cmd = [
        str(AIUSAGE_BIN),
        "sync",
        "--config",
        str(SMOKE_CONFIG),
        "--db",
        str(db),
    ]
    sync = subprocess.run(sync_cmd, env=env, text=True, capture_output=True)
    assert sync.returncode == 1
    assert "incomplete scan: malformed usage rows=1" in sync.stderr
    quiet_sync = subprocess.run(
        sync_cmd + ["--quiet"], env=env, text=True, capture_output=True
    )
    assert quiet_sync.returncode == 1
    assert quiet_sync.stderr == ""
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM daily_usage").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM daily_usage_shape").fetchone()[0] == 0
    conn.close()
    assert "unknown" in run_aiusage_report(db, env=env).stdout


def test_pricing_labels_are_accounted_for_through_sync(tmp_path):
    today = load_aiusage()._today_utc().date().isoformat()
    db = tmp_path / "aiusage.db"
    env = write_reader_fixture(
        tmp_path,
        {
            "daily": [
                {
                    "date": today,
                    "provider": "openai",
                    "model": model,
                    "input_tokens": 1000,
                    "output_tokens": 100,
                    "cache_creation_tokens": 0,
                    "cache_read_tokens": 1000,
                    "messages": 1,
                }
                for model in (
                    "gpt-5.5-fast",
                    "gpt-5.3-codex-spark",
                    "codex-auto-review",
                )
            ]
        },
    )

    sync = run_aiusage_sync(db, env=env)

    assert "no pricing" not in sync.stderr
    conn = sqlite3.connect(db)
    costs = dict(
        conn.execute(
            "SELECT model, cost_usd FROM daily_usage WHERE model IN (?, ?, ?)",
            ("gpt-5.5-fast", "gpt-5.3-codex-spark", "codex-auto-review"),
        ).fetchall()
    )
    conn.close()
    assert set(costs) == {"gpt-5.5-fast", "gpt-5.3-codex-spark", "codex-auto-review"}
    assert all(cost > 0 for cost in costs.values())
    assert costs["gpt-5.5-fast"] > costs["codex-auto-review"]


def test_opencode_reader_skips_malformed_token_rows(tmp_path):
    db = tmp_path / "opencode.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE message (time_created INTEGER, data TEXT)")
    conn.executemany(
        "INSERT INTO message(time_created, data) VALUES (?, ?)",
        [
            (
                1770076800000,
                json.dumps(
                    {
                        "role": "assistant",
                        "providerID": "openai",
                        "modelID": "gpt-5",
                        "time": {"created": 1770076800000},
                        "tokens": {"input": 2, "output": 3, "cache": {"read": 1}},
                    }
                ),
            ),
            (
                1770076800000,
                json.dumps(
                    {
                        "role": "assistant",
                        "providerID": "openai",
                        "modelID": "gpt-5",
                        "time": {"created": "bad"},
                        "tokens": {"input": "bad"},
                    }
                ),
            ),
            (
                1770076800000,
                json.dumps(
                    {
                        "role": "assistant",
                        "providerID": "openai",
                        "modelID": "gpt-5",
                        "time": {"created": 1770076800000},
                        "tokens": [],
                    }
                ),
            ),
            (1770076800000, "not-json"),
            (
                1770076800000,
                json.dumps(
                    {
                        "role": "assistant",
                        "providerID": ["bad"],
                        "modelID": "gpt-5",
                        "time": {"created": 1770076800000},
                        "tokens": {"input": 1},
                    }
                ),
            ),
            (
                1770076800000,
                json.dumps(
                    {
                        "role": "assistant",
                        "providerID": "openai",
                        "modelID": "gpt-5",
                        "time": {"created": 1770163200000},
                        "tokens": {"input": 1},
                    }
                ),
            ),
            (
                1770076800000,
                json.dumps(
                    {
                        "role": "assistant",
                        "providerID": "openai",
                        "modelID": "gpt-5",
                        "time": {"created": 0},
                        "tokens": {"input": 1},
                    }
                ),
            ),
            (
                1770076800000,
                '{"role":"assistant","providerID":"openai","modelID":"gpt-5","time":{"created":1770076800000},"tokens":{"input":1e309}}',
            ),
        ],
    )
    conn.commit()
    conn.close()

    result = subprocess.run(
        [
            str(ROOT / "aiusage" / "readers" / "opencode-reader.py"),
            "--since",
            "20260203",
            "--until",
            "20260203",
            "--db",
            str(db),
        ],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["skipped_rows"] == 5
    assert payload["daily"][0]["input_tokens"] == 2
    assert payload["daily"][0]["output_tokens"] == 3


def test_codex_reader_fallback_emits_shape(tmp_path):
    session_dir = tmp_path / "codex" / "2026" / "01" / "01"
    session_dir.mkdir(parents=True)
    (session_dir / "session.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-01-01T00:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {
                            "input_tokens": 10,
                            "cached_input_tokens": 2,
                            "output_tokens": 3,
                            "reasoning_output_tokens": 4,
                        }
                    },
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            str(ROOT / "aiusage" / "readers" / "codex-reader.py"),
            "--root",
            str(tmp_path / "codex"),
            "--since",
            "20260101",
            "--until",
            "20260101",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env={**os.environ, "TZ": "UTC"},
    )
    out = json.loads(result.stdout)
    assert out["stats"]["unknown_model"] == 1
    assert out["daily"][0]["model"] == "gpt-5"
    assert out["shape"][0]["assistant_turns"] == 1
    # output_tokens already include reasoning_output_tokens.
    assert out["daily"][0]["output_tokens"] == 3
    assert out["daily"][0]["input_tokens"] == 8


def test_pi_readers_skip_fork_parent_history(tmp_path):
    root = tmp_path / "pi" / "agent" / "sessions" / "session-dir"
    root.mkdir(parents=True)
    path = root / "fork.jsonl"
    rows = [
        {
            "type": "session",
            "id": "fork",
            "timestamp": "2026-02-03T10:00:00Z",
            "parentSession": {"id": "parent"},
        },
        {
            "type": "message",
            "timestamp": "2026-02-03T09:59:59Z",
            "message": {
                "role": "assistant",
                "provider": "openai",
                "model": "gpt-5",
                "usage": {"input": 1000, "output": 1000},
            },
        },
        {
            "type": "message",
            "timestamp": "2026-02-03T10:00:01Z",
            "message": {
                "role": "assistant",
                "provider": "openai",
                "model": "gpt-5",
                "usage": {"input": 10, "output": 5},
            },
        },
        {
            "type": "message",
            "timestamp": "2026-02-03T10:00:02Z",
            "message": {
                "role": "assistant",
                "provider": "openai-codex",
                "model": "gpt-5.3-codex-spark",
                "usage": {"input": 7, "output": 3},
            },
        },
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    outside = tmp_path / "outside.jsonl"
    outside.write_text(
        json.dumps(
            {
                "type": "message",
                "timestamp": "2026-02-03T10:00:03Z",
                "message": {
                    "role": "assistant",
                    "provider": "openai",
                    "model": "gpt-5",
                    "usage": {"input": 999, "output": 999},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (root / "outside-link.jsonl").symlink_to(outside)

    pi = subprocess.run(
        [
            str(ROOT / "aiusage" / "readers" / "pi-reader.py"),
            "--since",
            "20260203",
            "--until",
            "20260203",
            "--root",
            str(tmp_path / "pi" / "agent" / "sessions"),
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    pi_out = json.loads(pi.stdout)
    assert pi_out["daily"] == [
        {
            "date": "2026-02-03",
            "provider": "openai",
            "model": "gpt-5",
            "input_tokens": 10,
            "output_tokens": 5,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "messages": 1,
        }
    ]
    assert pi_out["shape"] == [
        {
            "date": "2026-02-03",
            "provider": "openai",
            "model": "gpt-5",
            "assistant_turns": 1,
            "supported_counters": ["assistant_turns"],
        }
    ]

    pi_codex = subprocess.run(
        [
            str(ROOT / "aiusage" / "readers" / "pi-codex-reader.py"),
            "--since",
            "20260203",
            "--until",
            "20260203",
            "--root",
            str(tmp_path / "pi" / "agent" / "sessions"),
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    codex_out = json.loads(pi_codex.stdout)
    assert codex_out["daily"] == [
        {
            "date": "2026-02-03",
            "provider": "openai",
            "model": "gpt-5.3-codex-spark",
            "input_tokens": 7,
            "output_tokens": 3,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "messages": 1,
        }
    ]
    assert codex_out["shape"] == [
        {
            "date": "2026-02-03",
            "provider": "openai",
            "model": "gpt-5.3-codex-spark",
            "assistant_turns": 1,
            "supported_counters": ["assistant_turns"],
        }
    ]


def test_historical_usage_row_self_heals_monotonically(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    old_date = "2026-02-03"
    today = "2026-02-04"
    ingested = aiusage._now_iso()

    base = dict(
        conn=conn,
        date=old_date,
        host="example-host",
        tool="fixture",
        provider="openai",
        model="gpt-5",
        cost_usd=0.01,
        source_raw="{}",
        last_ingested_at=ingested,
        today=today,
    )

    assert aiusage.upsert_daily_row(
        **base,
        tokens={
            "input_tokens": 10,
            "output_tokens": 10,
            "cache_create_tokens": 0,
            "cache_read_tokens": 0,
        },
    )
    assert not aiusage.upsert_daily_row(
        **base,
        tokens={
            "input_tokens": 5,
            "output_tokens": 5,
            "cache_create_tokens": 0,
            "cache_read_tokens": 0,
        },
    )
    assert aiusage.upsert_daily_row(
        **base,
        tokens={
            "input_tokens": 20,
            "output_tokens": 20,
            "cache_create_tokens": 0,
            "cache_read_tokens": 0,
        },
    )

    tokens = conn.execute(
        "SELECT input_tokens, output_tokens FROM daily_usage WHERE date=? AND model='gpt-5'",
        (old_date,),
    ).fetchone()
    assert tokens == (20, 20)

    assert aiusage.upsert_daily_row(
        **base,
        tokens={
            "input_tokens": 1,
            "output_tokens": 1,
            "cache_create_tokens": 0,
            "cache_read_tokens": 0,
        },
        reingest=True,
    )
    tokens = conn.execute(
        "SELECT input_tokens, output_tokens FROM daily_usage WHERE date=? AND model='gpt-5'",
        (old_date,),
    ).fetchone()
    assert tokens == (1, 1)


def test_complete_historical_shape_counters_can_grow(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "aiusage.db")
    old_date = "2026-02-03"
    today = "2026-02-04"
    ingested = aiusage._now_iso()

    assert (
        aiusage.upsert_shape_row(
            conn,
            old_date,
            "example-host",
            "fixture",
            "openai",
            "gpt-5",
            {"assistant_turns": 1},
            {"assistant_turns"},
            ingested,
            today,
        )
        is True
    )
    assert (
        aiusage.upsert_shape_row(
            conn,
            old_date,
            "example-host",
            "fixture",
            "openai",
            "gpt-5",
            {"assistant_turns": 9},
            {"assistant_turns"},
            ingested,
            today,
        )
        is True
    )

    turns = conn.execute(
        "SELECT assistant_turns FROM daily_usage_shape WHERE date=? AND model='gpt-5'",
        (old_date,),
    ).fetchone()[0]
    assert turns == 9


def test_aiusage_rejects_public_scope_output_and_db_paths(
    tmp_path, monkeypatch, capsys
):
    aiusage = load_aiusage()
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.setattr(aiusage, "CHECKOUT_ROOT", checkout)
    public_output = checkout / "report.txt"
    public_db = checkout / "usage.sqlite"
    for path in (public_output, public_db):
        path.write_text("existing", encoding="utf-8")

    args = ["report", "--config", str(SMOKE_CONFIG), "--no-sync"]
    assert (
        aiusage.main(
            [*args, "--db", str(tmp_path / "usage.db"), "--output", str(public_output)]
        )
        == 1
    )
    assert aiusage.main([*args, "--db", str(public_db)]) == 2
    assert "--db inside this repo" in capsys.readouterr().err
    assert public_output.read_text(encoding="utf-8") == "existing"
    assert public_db.read_text(encoding="utf-8") == "existing"


def test_aiusage_unknown_tool_is_config_error_for_doctor_and_report(tmp_path):
    config = tmp_path / "aiusage.json"
    config.write_text(
        json.dumps(
            {
                "local": False,
                "hosts": [],
                "tools": [
                    {"name": "unknown-tool", "provider": "builtin", "detect": "true"}
                ],
            }
        ),
        encoding="utf-8",
    )

    doctor = subprocess.run(
        [str(AIUSAGE_BIN), "doctor", "--config", str(config)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert doctor.returncode == 1
    assert "unknown" in doctor.stdout

    report = subprocess.run(
        [
            str(AIUSAGE_BIN),
            "report",
            "--config",
            str(config),
            "--db",
            str(tmp_path / "db.sqlite"),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert report.returncode == 2
    assert "unknown-tool" in report.stderr


def test_aiusage_lastsync_is_tracked_per_db(tmp_path):
    aiusage = load_aiusage()
    custom_db = tmp_path / "custom.sqlite"

    assert (
        aiusage._lastsync_path_for_db(aiusage.DEFAULT_DB_PATH) == aiusage.LASTSYNC_PATH
    )
    assert (
        aiusage._lastsync_path_for_db(custom_db) == tmp_path / "custom.sqlite.lastsync"
    )

    marker = aiusage._lastsync_path_for_db(custom_db)
    assert not aiusage._lastsync_is_fresh(marker)
    aiusage._lastsync_write(marker)
    assert aiusage._lastsync_is_fresh(marker)
    data = json.loads(marker.read_text(encoding="utf-8"))
    data["collected_at"] = data["collected_at"].replace("+00:00", "Z")
    marker.write_text(json.dumps(data) + "\n", encoding="utf-8")
    assert aiusage._lastsync_is_fresh(marker)


COPILOT_FIXTURE = ROOT / "tests" / "fixtures" / "copilot" / "session-state"


def run_copilot_reader(root: Path) -> dict:
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "aiusage" / "readers" / "copilot-reader.py"),
            "--root",
            str(root),
            "--since",
            "20260203",
            "--until",
            "20260203",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        # The reader buckets by local date; pin it so 10:00Z stays on Feb 3.
        env=dict(os.environ, TZ="UTC"),
    )
    return json.loads(result.stdout)


def test_copilot_reader_counts_requests_and_compactions():
    out = run_copilot_reader(COPILOT_FIXTURE)

    rows = {(r["provider"], r["model"]): r for r in out["daily"]}
    assert set(rows) == {("openai", "gpt-5.5"), ("gemini", "gemini-3-pro")}
    main = rows[("openai", "gpt-5.5")]
    # Two requests plus one compaction; cache reads and writes are subtracted
    # from input, and reasoning is already inside output.
    assert main["messages"] == 3
    assert main["input_tokens"] == (1000 - 400) + (500 - 100) + (300 - 7)
    assert main["cache_read_tokens"] == 500
    assert main["output_tokens"] == 100 + 50 + 30
    assert main["cache_creation_tokens"] == 7
    sub = rows[("gemini", "gemini-3-pro")]
    assert (sub["input_tokens"], sub["output_tokens"], sub["messages"]) == (200, 20, 1)
    assert out["stats"]["unparseable_lines"] == 1
    assert out["warnings"] == [
        "incomplete scan: malformed JSON lines=1",
        "problematic lines: 1/16 (unparseable=1, unknown_model=0)",
    ]

    shape = {r["model"]: r for r in out["shape"]}["gpt-5.5"]
    assert shape["user_prompts"] == 1
    assert shape["tool_uses"] == 1
    assert shape["read_calls"] == 1
    assert shape["tool_errors"] == 1
    assert shape["sessions"] == 1
    assert len(out["source_anchors"]) == 1


def test_copilot_reader_counts_in_window_events_with_preserved_old_mtime(tmp_path):
    session_dir = tmp_path / "session-state" / "old-session"
    session_dir.mkdir(parents=True)
    log = session_dir / "events.jsonl"
    log.write_bytes(
        (COPILOT_FIXTURE / "copilot-session-001" / "events.jsonl").read_bytes()
    )
    expected = run_copilot_reader(tmp_path / "session-state")["daily"]
    assert expected

    old = 1_700_000_000  # well before the 2026-02-03 window
    os.utime(log, (old, old))

    assert run_copilot_reader(tmp_path / "session-state")["daily"] == expected


def write_copilot_log(session_dir: Path, rows: list[dict]) -> None:
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "events.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )


def copilot_usage(ts: str, model: str | None) -> dict:
    usage = {"inputTokens": 10, "outputTokens": 1, "cacheReadTokens": 0}
    if model is not None:
        usage["model"] = model
    return {"type": "session.usage_record", "data": {"usage": usage}, "timestamp": ts}


def test_copilot_reader_model_fallbacks_and_window(tmp_path):
    root = tmp_path / "session-state"
    write_copilot_log(
        root / "fallback-session",
        [
            {
                "type": "session.start",
                "data": {"selectedModel": "chatgpt/gpt-5.5-high"},
                "timestamp": "2026-02-03T10:00:00Z",
            },
            # No model on the record: the session's selected model served it.
            copilot_usage("2026-02-03T10:01:00Z", None),
            # A subagent's model change must not move the main session model.
            {
                "type": "session.model_change",
                "data": {"newModel": "gemini-other-high"},
                "agentId": "agent-1",
                "timestamp": "2026-02-03T10:02:00Z",
            },
            copilot_usage("2026-02-03T10:03:00Z", None),
            {
                "type": "session.model_change",
                "data": {"newModel": "claude-sonnet-test-high"},
                "timestamp": "2026-02-03T10:04:00Z",
            },
            copilot_usage("2026-02-03T10:05:00Z", None),
            # Copilot's own dotted Claude ids map to Anthropic's dashed ids.
            copilot_usage("2026-02-03T10:05:30Z", "claude-sonnet-test.5"),
            # `-max` is part of real model ids and must not be stripped.
            copilot_usage("2026-02-03T10:06:00Z", "gpt-test-codex-max"),
            # Outside the one-day window, on both sides.
            copilot_usage("2026-02-01T10:00:00Z", "gpt-5.5"),
            copilot_usage("2026-02-05T10:00:00Z", "gpt-5.5"),
        ],
    )
    write_copilot_log(
        root / "modelless-session",
        [
            {"type": "session.start", "data": {}, "timestamp": "2026-02-03T10:00:00Z"},
            copilot_usage("2026-02-03T10:01:00Z", None),
        ],
    )

    # A resumed session serves later requests with the resume's model.
    write_copilot_log(
        root / "resumed-session",
        [
            {
                "type": "session.start",
                "data": {"selectedModel": "gpt-5.5"},
                "timestamp": "2026-02-03T09:00:00Z",
            },
            {
                "type": "session.resume",
                "data": {"selectedModel": "claude-sonnet-test-medium"},
                "timestamp": "2026-02-03T11:00:00Z",
            },
            copilot_usage("2026-02-03T11:01:00Z", None),
        ],
    )
    # Only <session>/events.jsonl is read: not sibling or nested JSONL, and
    # not a symlinked session directory.
    stray = [copilot_usage("2026-02-03T10:00:00Z", "gpt-5.5")]
    write_copilot_log(root / "fallback-session" / "files", stray)
    (root / "fallback-session" / "other.jsonl").write_text(
        json.dumps(stray[0]) + "\n", encoding="utf-8"
    )
    write_copilot_log(tmp_path / "outside", stray)
    (root / "linked-session").symlink_to(tmp_path / "outside")

    out = run_copilot_reader(root)

    rows = {(r["provider"], r["model"]): r["messages"] for r in out["daily"]}
    assert rows == {
        ("openai", "gpt-5.5"): 2,
        ("anthropic", "claude-sonnet-test"): 2,
        ("anthropic", "claude-sonnet-test-5"): 1,
        ("openai", "gpt-test-codex-max"): 1,
    }
    assert {r["date"] for r in out["daily"]} == {"2026-02-03"}
    assert out["stats"]["unknown_model"] == 1


@pytest.mark.parametrize(("tz", "utc_hour"), [("UTC", 0), ("Etc/GMT-14", 23)])
def test_copilot_sync_prices_usage_into_the_database(tmp_path, tz, utc_hour):
    aiusage = load_aiusage()
    now = aiusage._today_utc().replace(hour=utc_hour)
    home = tmp_path / "home"
    write_copilot_log(
        home / ".copilot" / "session-state" / "sync-session",
        [
            {
                "type": "session.start",
                "data": {"selectedModel": "gpt-5.5-high"},
                "timestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            {
                "type": "session.usage_record",
                "data": {
                    "usage": {
                        "model": "gpt-5.5-high",
                        "inputTokens": 1000,
                        "outputTokens": 100,
                        "cacheReadTokens": 400,
                    }
                },
                "timestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        ],
    )
    config = tmp_path / "aiusage.json"
    config.write_text(
        json.dumps(
            {
                "local": True,
                "hosts": [],
                "tools": [{"name": "copilot", "detect": "true"}],
            }
        ),
        encoding="utf-8",
    )
    db = tmp_path / "aiusage.db"
    # The reader buckets by local date, which can already be tomorrow in UTC
    # terms, so sync's window ends one day after UTC today.
    env = dict(os.environ, HOME=str(home), TZ=tz)

    subprocess.run(
        [str(AIUSAGE_BIN), "sync", "--config", str(config), "--db", str(db), "--quiet"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )

    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT provider, model, input_tokens, cache_read_tokens, cost_usd "
        "FROM daily_usage WHERE tool = 'copilot'"
    ).fetchall()
    conn.close()
    assert len(rows) == 1
    provider, model, input_tokens, cache_read, cost = rows[0]
    assert (provider, model, input_tokens, cache_read) == (
        "openai",
        "gpt-5.5",
        600,
        400,
    )
    rates = aiusage.resolve_model_pricing(
        aiusage.load_litellm_pricing(), "openai", "gpt-5.5"
    )
    expected = aiusage.compute_cost_from_pricing(
        {"input_tokens": 600, "output_tokens": 100, "cache_read_tokens": 400}, rates
    )
    assert expected > 0
    assert abs(cost - expected) < 1e-9


def test_copilot_reader_skips_unsafe_logs_and_bad_counts(tmp_path):
    root = tmp_path / "session-state"
    start = {
        "type": "session.start",
        "data": {"selectedModel": "gpt-5.5"},
        "timestamp": "2026-02-03T10:00:00Z",
    }
    write_copilot_log(
        tmp_path / "outside", [start, copilot_usage("2026-02-03T10:01:00Z", None)]
    )
    # A symlinked log inside a real session directory is not followed.
    (root / "linked-log").mkdir(parents=True)
    (root / "linked-log" / "events.jsonl").symlink_to(
        tmp_path / "outside" / "events.jsonl"
    )
    # A FIFO named like a log must not block the reader.
    (root / "fifo-log").mkdir()
    os.mkfifo(root / "fifo-log" / "events.jsonl")
    # Non-finite counts (valid JSON for Python) are read as zero, not fatal.
    write_copilot_log(
        root / "nan-session",
        [
            start,
            {
                "type": "session.usage_record",
                "data": {
                    "usage": {
                        "model": "gpt-5.5",
                        "inputTokens": float("nan"),
                        "outputTokens": float("inf"),
                        "cacheReadTokens": 4,
                    }
                },
                "timestamp": "2026-02-03T10:02:00Z",
            },
        ],
    )

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "aiusage" / "readers" / "copilot-reader.py"),
            "--root",
            str(root),
            "--since",
            "20260203",
            "--until",
            "20260203",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
        env=dict(os.environ, TZ="UTC"),
    )
    out = json.loads(result.stdout)

    assert [
        (r["model"], r["input_tokens"], r["output_tokens"], r["cache_read_tokens"])
        for r in out["daily"]
    ] == [("gpt-5.5", 0, 0, 4)]


def load_copilot_reader():
    path = ROOT / "aiusage" / "readers" / "copilot-reader.py"
    loader = importlib.machinery.SourceFileLoader("copilot_reader", str(path))
    spec = importlib.util.spec_from_loader("copilot_reader", loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_copilot_model_normalisation_matches_between_aiusage_and_topic_time():
    # The reader cannot import topic-time (it is streamed over SSH), so the
    # two copies are held in sync by this table.
    reader = load_copilot_reader()
    sys.path.insert(0, str(ROOT / "topic-time"))
    from topic_time.adapters import copilot as adapter

    cases = {
        "chatgpt/gpt-test-high": ("gpt-test", "openai"),
        "claude-sonnet-test.5": ("claude-sonnet-test-5", "anthropic"),
        "claude-opus-test-xhigh": ("claude-opus-test", "anthropic"),
        "gpt-test-codex-max": ("gpt-test-codex-max", "openai"),
        "gemini-test-medium": ("gemini-test", "gemini"),
        "": (None, None),
        None: (None, None),
    }
    for raw, (model, provider) in cases.items():
        for impl in (reader, adapter):
            got = impl.normalize_model(raw)
            assert got == model, (impl.__name__, raw)
            if model is not None:
                assert impl.provider_for_model(got) == provider, (impl.__name__, raw)


def test_copilot_source_anchors_identify_the_store(tmp_path):
    reader = load_copilot_reader()
    store_a = tmp_path / "a"
    store_b = tmp_path / "b"
    write_copilot_log(store_a / "session-1", [])
    write_copilot_log(store_b / "session-2", [])
    (store_a / "no-log").mkdir()
    (tmp_path / "link").symlink_to(store_a)

    anchors_a = reader.source_anchors(str(store_a))

    assert len(anchors_a) == 1
    assert reader.source_anchors(str(tmp_path / "link")) == anchors_a
    assert set(reader.source_anchors(str(store_b))).isdisjoint(anchors_a)


def test_aiusage_config_contract_defaults_unknown_keys_and_worked_example(
    tmp_path, capsys
):
    import re

    aiusage = load_aiusage()

    empty_cfg = tmp_path / "empty.json"
    empty_cfg.write_text("{}\n", encoding="utf-8")
    loaded_empty = aiusage.load_config(empty_cfg)
    assert len(loaded_empty.tools) == len(aiusage.DEFAULT_TOOLS)
    assert loaded_empty.overrides == ()
    assert capsys.readouterr().err == ""

    unknown_cfg = tmp_path / "unknown.json"
    unknown_cfg.write_text(
        json.dumps({"bogus": 1, "pricing": {"extra": True}, "logging": {"foo": "bar"}}),
        encoding="utf-8",
    )
    aiusage.load_config(unknown_cfg)
    err = capsys.readouterr().err
    assert "unknown config key 'bogus'" in err
    assert "unknown config key 'pricing.extra'" in err
    assert "unknown config key 'logging.foo'" in err

    ref = (
        ROOT / "aiusage" / "skills" / "aiusage" / "references" / "configuration.md"
    ).read_text(encoding="utf-8")
    blocks = re.findall(r"^```json[ \t]*\n(.*?)^```[ \t]*$", ref, re.M | re.S)
    assert blocks
    worked = tmp_path / "worked.json"
    worked.write_text(blocks[0], encoding="utf-8")
    loaded_worked = aiusage.load_config(worked)
    assert capsys.readouterr().err == ""
    assert "hosts" in loaded_worked.overrides
    assert "logging.enabled" in loaded_worked.overrides


def test_aiusage_first_use_without_config(tmp_path):
    env = dict(
        os.environ,
        AI_DEV_TOOLS_CONFIG_HOME=str(tmp_path / "cfg"),
        AI_DEV_TOOLS_DATA_HOME=str(tmp_path / "data"),
    )
    config_path = tmp_path / "cfg" / "aiusage" / "config.json"
    data_dir = tmp_path / "data" / "aiusage"

    def run(*args):
        return subprocess.run(
            [str(AIUSAGE_BIN), *args], text=True, capture_output=True, env=env
        )

    report = run("report", "--no-sync")
    assert report.returncode == 0, report.stderr
    assert (data_dir / "aiusage.db").is_file()
    assert (data_dir.stat().st_mode & 0o777) == 0o700

    doctor = run("doctor")
    assert doctor.returncode == 0, doctor.stdout
    assert "using built-in defaults" in doctor.stdout
    assert "ok tools: 6 configured" in doctor.stdout
    assert "ok hosts: 1 enabled" in doctor.stdout
    assert "ok logs: disabled" in doctor.stdout
    assert not config_path.parent.exists()

    explicit = run("report", "--no-sync", "--config", str(config_path))
    assert explicit.returncode == 2
    assert "config file not found" in explicit.stderr
    explicit_doctor = run("doctor", "--config", str(config_path))
    assert explicit_doctor.returncode == 1
    assert "config file not found" in explicit_doctor.stdout

    config_path.parent.mkdir(parents=True)
    config_path.write_text("{", encoding="utf-8")
    invalid = run("report", "--no-sync")
    assert invalid.returncode == 2
    assert "config JSON is invalid" in invalid.stderr
    invalid_doctor = run("doctor")
    assert invalid_doctor.returncode == 1
    assert "config JSON is invalid" in invalid_doctor.stdout


def test_aiusage_init_creates_0700_data_dir_and_doctor_reports_overrides(tmp_path):
    env = dict(
        os.environ,
        AI_DEV_TOOLS_CONFIG_HOME=str(tmp_path / "cfg"),
        AI_DEV_TOOLS_DATA_HOME=str(tmp_path / "data"),
    )
    init = subprocess.run(
        [str(AIUSAGE_BIN), "init"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    cfg_path = tmp_path / "cfg" / "aiusage" / "config.json"
    data_dir = tmp_path / "data" / "aiusage"
    assert cfg_path.is_file()
    assert (data_dir.stat().st_mode & 0o777) == 0o700
    assert "created config:" in init.stdout

    doctor_default = subprocess.run(
        [str(AIUSAGE_BIN), "doctor"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert f"ok config: {cfg_path}" in doctor_default.stdout
    assert "ok keys changed from defaults: none (all defaults)" in doctor_default.stdout

    cfg_path.write_text(json.dumps({"logging": {"enabled": True}}), encoding="utf-8")
    doctor_changed = subprocess.run(
        [str(AIUSAGE_BIN), "doctor"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert "ok keys changed from defaults: logging.enabled" in doctor_changed.stdout


def test_timeout_preserves_partial_byte_streams(monkeypatch, tmp_path):
    aiusage = load_aiusage()

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(
            args[0], kwargs["timeout"], output=b"partial\xc3", stderr=b"warning\xc3"
        )

    monkeypatch.setattr(subprocess, "run", timeout)
    assert aiusage._run("synthetic", timeout=3) == (
        124,
        "partial�",
        "warning�\n[aiusage] timeout after 3s",
    )
    reader = tmp_path / "reader.py"
    reader.write_text("")
    host = aiusage.HostCfg(name="synthetic")
    result = aiusage.run_local_reader(host, reader, "20260101", "20260102")
    assert result == {
        "exit_code": 124,
        "stdout": "partial�",
        "stderr": "warning�\n[aiusage] timeout after 180s",
    }
