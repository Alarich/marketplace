import argparse
import io
import json
import os
import resource
import signal
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from test_aiusage_accounting import (
    PRICES,
    fixture_config,
    fixture_payload,
    load_aiusage,
)
from test_aiusage_flow import SMOKE_CONFIG


def put_usage(aiusage, conn, date, model, tokens, cost=0, *, host="example"):
    aiusage.upsert_daily_row(
        conn,
        date,
        host,
        "fixture",
        "openai",
        model,
        {"input_tokens": tokens},
        cost,
        "{}",
        "x",
        date,
    )


def test_legacy_naive_pricing_timestamp_is_utc(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    cache = tmp_path / "prices.json"
    fetched = datetime.now(timezone.utc).replace(tzinfo=None)
    cache.write_text(json.dumps({"_fetched_at": fetched.isoformat(), "models": PRICES}))
    monkeypatch.setattr(aiusage, "LITELLM_PRICING_CACHE", cache)
    assert aiusage.load_litellm_pricing() == PRICES
    assert 0 <= aiusage.pricing_cache_age_seconds() < 60


def test_fast_mode_requires_tier_prices():
    aiusage = load_aiusage()
    assert aiusage.resolve_model_pricing(PRICES, "openai", "gpt-5.5-fast") is None


def test_trend_uses_displayed_iso_weeks_and_literal_prefixes(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "usage.db")
    monday, _ = aiusage._trend_bounds(1)
    put_usage(
        aiusage,
        conn,
        (monday - timedelta(days=1)).date().isoformat(),
        "claude-opus-test",
        100,
    )
    put_usage(aiusage, conn, monday.date().isoformat(), "literal_%model", 4)
    put_usage(aiusage, conn, monday.date().isoformat(), "literalXXmodel", 1)
    assert aiusage._most_used_family(conn, 1) == ("literal_%model",)
    assert [row["model"] for row in aiusage.query_weekly(conn, 1, ("literal_%",))] == [
        "literal_%model"
    ]


def test_auto_selected_model_trend_excludes_longer_model_names(tmp_path, capfd):
    aiusage = load_aiusage()
    db = tmp_path / "usage.db"
    today = datetime.now().date().isoformat()
    with aiusage.open_db(db) as conn:
        put_usage(aiusage, conn, today, "gemini-2.5-flash", 100, cost=1)
        put_usage(aiusage, conn, today, "gemini-2.5-flash-lite", 50, cost=1)
    common = ["--no-sync", "--config", str(SMOKE_CONFIG), "--db", str(db)]

    for command in ("trend", "report"):
        assert aiusage.main([command, *common]) == 0
        trend = capfd.readouterr().out.split("=== aiusage trend: ")[1]
        assert trend.startswith("gemini-2.5-flash (")
        assert "lite" not in trend
    # An explicit family stays a prefix.
    assert aiusage.main(["trend", "--family", "gemini-2.5-flash", *common]) == 0
    assert "lite" in capfd.readouterr().out


def test_report_includes_local_usage_dated_after_the_utc_day(
    tmp_path, monkeypatch, capsys
):
    aiusage = load_aiusage()
    local_today = datetime.now().replace(
        hour=0, minute=0, second=0, microsecond=0, tzinfo=timezone.utc
    )
    monkeypatch.setattr(aiusage, "_today_utc", lambda: local_today - timedelta(days=1))
    conn = aiusage.open_db(tmp_path / "usage.db")
    put_usage(aiusage, conn, local_today.date().isoformat(), "gpt-5", 1, cost=12)
    assert aiusage.report_run(conn, 1, False) == 0
    assert "Window total |     | $12.00" in capsys.readouterr().out


def test_paths_requires_an_explicit_config_to_exist(tmp_path, capsys):
    aiusage = load_aiusage()
    missing = tmp_path / "missing.json"
    assert aiusage.main(["paths", "--config", str(missing)]) == 2
    output = capsys.readouterr()
    assert not output.out
    assert f"config file not found at {missing}" in output.err


def test_report_refuses_active_config_as_output(tmp_path, monkeypatch, capsys):
    aiusage = load_aiusage()
    config = tmp_path / "config.json"
    config.write_text(SMOKE_CONFIG.read_text())
    before = config.read_text()
    alias = tmp_path / "alias.txt"
    os.link(config, alias)
    monkeypatch.setattr(aiusage, "DEFAULT_CONFIG_PATH", config)
    db = tmp_path / "usage.db"
    for command in ("report", "trend"):
        for output in (config, alias):
            for selected in ([], ["--config", str(config)]):
                args = [command, "--no-sync", "--db", str(db), *selected]
                assert aiusage.main([*args, "--output", str(output)]) == 1
                assert "overlaps the config file" in capsys.readouterr().err
    assert config.read_text() == before


def test_short_report_collects_daily_month_and_trend_history(monkeypatch):
    aiusage = load_aiusage()
    monkeypatch.setattr(
        aiusage, "_today_utc", lambda: aiusage._parse_yyyymmdd("20260304")
    )
    monkeypatch.setattr(
        aiusage, "_trend_bounds", lambda _: (datetime(2026, 2, 9), datetime(2026, 3, 8))
    )
    calls = []
    monkeypatch.setattr(
        aiusage,
        "sync_run",
        lambda _, __, start, end, *args, **kwargs: calls.append((start, end)) or 0,
    )
    aiusage._maybe_auto_sync(
        argparse.Namespace(cmd="report", days=1, no_cache=False),
        fixture_config(aiusage, "example"),
        None,
        lastsync_path=None,
    )
    assert calls == [("20260201", "20260305")]


def test_config_errors_and_optional_logging(tmp_path, capsys):
    aiusage = load_aiusage()
    db = tmp_path / "usage.db"
    args = ["report", "--no-sync", "--db", str(db), "--config"]
    assert aiusage.main([*args, str(tmp_path)]) == 2
    assert "cannot read config file" in capsys.readouterr().err
    config = tmp_path / "config.json"
    log = tmp_path / "log"
    log.write_text("existing")
    config.write_text(json.dumps({"logging": {"enabled": True, "path": str(log)}}))
    assert aiusage.main([*args, str(config)]) == 0
    assert "cannot write optional aiusage log" in capsys.readouterr().err
    assert log.read_text() == "existing"


def test_quiet_sync_prints_reader_timeout(tmp_path, monkeypatch, capsys):
    aiusage = load_aiusage()
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda *_: {"exit_code": 124, "stdout": "", "stderr": ""},
    )
    assert (
        aiusage.main(
            [
                "sync",
                "--quiet",
                "--config",
                str(SMOKE_CONFIG),
                "--db",
                str(tmp_path / "usage.db"),
            ]
        )
        == 1
    )
    output = capsys.readouterr()
    assert not output.out
    assert "timeout" in output.err


def test_error_rate_uses_only_tool_uses_with_error_measurements(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "usage.db")
    for date, counters in [
        ("2026-03-04", {"tool_uses": 10, "tool_errors": 5}),
        ("2026-03-05", {"tool_uses": 90}),
    ]:
        put_usage(aiusage, conn, date, "gpt-5", 1)
        aiusage.upsert_shape_row(
            conn,
            date,
            "example",
            "fixture",
            "openai",
            "gpt-5",
            counters,
            set(counters),
            "x",
            date,
        )
    [row] = aiusage.query_shape_efficiency(conn, "2026-03-04", "2026-03-05")
    assert row["tool_uses"] == 100
    assert row["tool_error_rate"] == 0.5


def test_month_pace_falls_back_to_first_days_spend(tmp_path, capsys):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "usage.db")
    put_usage(aiusage, conn, "2026-03-01", "gpt-5", 1, cost=12)
    aiusage._render_month_pace(conn, datetime(2026, 3, 1))
    output = capsys.readouterr().out
    assert "pace $372.00" in output
    assert "MTD avg $12.00/day" in output


def test_default_database_and_bare_output_reject_checkout_paths(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    checkout = tmp_path / "checkout"
    reports = tmp_path / "reports"
    for directory in (checkout, reports):
        directory.mkdir()
    monkeypatch.setattr(aiusage, "CHECKOUT_ROOT", checkout)
    monkeypatch.setattr(aiusage, "DEFAULT_DB_PATH", checkout / "usage.db")
    with pytest.raises(ValueError, match="--db inside this repo"):
        aiusage._resolve_db_path_arg(None)
    monkeypatch.setattr(aiusage, "DEFAULT_REPORT_DIR", checkout / "reports")
    with pytest.raises(ValueError, match="--output inside this repo"):
        aiusage._resolve_output_path(aiusage._OUTPUT_DEFAULT, "report")
    assert not (checkout / "reports").exists()

    monkeypatch.setattr(aiusage, "DEFAULT_REPORT_DIR", reports)
    output = reports / f"{datetime.now().date().isoformat()}_report.txt"
    output.symlink_to(checkout / "private.txt")
    with pytest.raises(ValueError, match="--output inside this repo"):
        aiusage._resolve_output_path(aiusage._OUTPUT_DEFAULT, "report")


def test_legacy_rollup_survives_a_smaller_backfill(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "usage.db")
    date = "2026-03-04"
    put_usage(aiusage, conn, date, aiusage.MODEL_ALL, 500)
    payload = fixture_payload(date)
    payload["daily"][0]["input_tokens"] = 100
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda *_: {
            "exit_code": 0,
            "stdout": json.dumps(payload),
            "stderr": "",
        },
    )
    cfg = fixture_config(aiusage, "example")
    assert aiusage.sync_run(cfg, conn, "20260304", "20260304", None) == 0
    assert conn.execute("SELECT model, input_tokens FROM daily_usage").fetchall() == [
        (aiusage.MODEL_ALL, 500)
    ]
    payload["daily"][0]["input_tokens"] = 600
    assert aiusage.sync_run(cfg, conn, "20260304", "20260304", None) == 0
    assert conn.execute("SELECT model, input_tokens FROM daily_usage").fetchall() == [
        ("gpt-5", 600)
    ]


@pytest.mark.parametrize("command", ["report", "doctor"])
def test_logging_creates_a_private_data_folder(tmp_path, monkeypatch, capsys, command):
    aiusage = load_aiusage()
    data = tmp_path / "data"
    monkeypatch.setattr(aiusage, "DATA_ROOT", data)
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({"logging": {"enabled": True, "path": str(data / "logs")}})
    )
    options = ["--no-sync", "--db", str(data / "usage.db")]
    args = [command, "--config", str(config), *(options if command == "report" else [])]
    assert aiusage.main(args) == 0
    assert (data / "logs").is_dir()
    assert data.stat().st_mode & 0o777 == 0o700


def test_failed_price_write_keeps_the_cached_list(tmp_path, monkeypatch, capsys):
    aiusage = load_aiusage()
    cache = tmp_path / "prices.json"
    stored = json.dumps({"_fetched_at": "2020-01-01T00:00:00Z", "models": PRICES})
    cache.write_text(stored)
    monkeypatch.setattr(aiusage, "LITELLM_PRICING_CACHE", cache)
    monkeypatch.setattr(aiusage, "LITELLM_PRICING_ERROR", tmp_path / "error.json")
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *_, **__: io.BytesIO(b'{"new-model": {}}')
    )
    # A real full disk: the write fails after the file was opened.
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (8, limits[1]))
    try:
        assert aiusage.load_litellm_pricing() == PRICES
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
        signal.signal(signal.SIGXFSZ, handler)
    assert cache.read_text() == stored
    assert "using the cached copy" in capsys.readouterr().err
    assert not list(tmp_path.glob("tmp*"))

    assert aiusage.load_litellm_pricing() == {"new-model": {}}
    assert json.loads(cache.read_text())["models"] == {"new-model": {}}


def test_auto_sync_names_the_failed_host_and_tool(tmp_path, monkeypatch, capsys):
    aiusage = load_aiusage()
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    monkeypatch.setattr(
        aiusage,
        "ping_host",
        lambda host: (host.name != "host-a", "no route"),
    )
    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda *_: {"exit_code": 124, "stdout": "", "stderr": ""},
    )
    conn = aiusage.open_db(tmp_path / "usage.db")
    args = argparse.Namespace(cmd="report", days=30, no_cache=False)
    cfg = fixture_config(aiusage, "host-a", "host-b")
    aiusage._maybe_auto_sync(args, cfg, conn, lastsync_path=None)
    conn.close()
    output = capsys.readouterr()
    assert not output.out
    assert "host-a unreachable — no route" in output.err
    (failure,) = [line for line in output.err.splitlines() if "timeout" in line]
    assert "fixture" in failure and "host-b" in failure


def test_read_only_reports_match_stored_rows_without_writes(
    tmp_path, monkeypatch, capsys
):
    aiusage = load_aiusage()
    db = tmp_path / "snapshot #1?.db"
    today = aiusage._today_utc().date().isoformat()
    conn = aiusage.open_db(db)
    with conn:
        put_usage(aiusage, conn, today, "gpt-5.5", 1200, cost=1.5)
    conn.close()
    common = ["--config", str(SMOKE_CONFIG), "--db", str(db)]
    expected = {}
    for command in ("report", "trend"):
        assert aiusage.main([command, "--no-sync", *common]) == 0
        expected[command] = capsys.readouterr().out
        assert expected[command]

    def forbidden(*args, **kwargs):
        pytest.fail("snapshot report attempted a write or collection")

    for name in (
        "open_db",
        "_write_internal_log",
        "load_config",
        "_maybe_auto_sync",
        "load_litellm_pricing",
    ):
        monkeypatch.setattr(aiusage, name, forbidden)
    db.chmod(0o400)

    def snapshot():
        return {
            p: (p.stat().st_mtime_ns, p.read_bytes())
            for p in tmp_path.rglob("*")
            if p.is_file()
        }

    before = snapshot()
    for command in ("report", "trend"):
        assert aiusage.main([command, "--read-only", *common]) == 0
        assert capsys.readouterr().out == expected[command]
    conn = aiusage.open_snapshot(db)
    assert conn.execute("PRAGMA query_only").fetchone() == (1,)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM daily_usage")
    conn.close()
    assert snapshot() == before


def test_read_only_refuses_live_or_outdated_files(tmp_path, capsys):
    aiusage = load_aiusage()
    db = tmp_path / "snapshot.db"
    args = ["report", "--read-only", "--db", str(db)]
    assert aiusage.main(args) == 2
    assert not db.exists()
    assert aiusage.main(["trend", "--read-only"]) == 2
    assert aiusage.main([*args, "--no-cache"]) == 2
    assert aiusage.main([*args, "--output", str(tmp_path / "report")]) == 2
    assert not list(tmp_path.iterdir())
    conn = aiusage.open_db(db)
    conn.close()
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = tmp_path / ("snapshot.db" + suffix)
        sidecar.touch()
        assert aiusage.main(args) == 2
        assert "standalone" in capsys.readouterr().err
        sidecar.unlink()
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE daily_usage DROP COLUMN partial")
    conn.close()
    before = db.read_bytes()
    assert aiusage.main(args) == 2
    assert "Migrate a working copy" in capsys.readouterr().err
    assert db.read_bytes() == before
    assert list(tmp_path.iterdir()) == [db]
    db.write_bytes(b"not sqlite")
    assert aiusage.main(args) == 2
    assert "cannot open read-only snapshot" in capsys.readouterr().err


def test_read_only_refuses_pending_alias_migration(tmp_path, capsys):
    aiusage = load_aiusage()
    db = tmp_path / "snapshot.db"
    conn = aiusage.open_db(db)
    with conn:
        put_usage(aiusage, conn, "2026-01-01", "gpt-5.5", 1)
        conn.execute("UPDATE daily_usage SET tool='claude-code'")
    conn.close()
    assert aiusage.main(["trend", "--read-only", "--db", str(db)]) == 2
    assert "legacy tool names" in capsys.readouterr().err
