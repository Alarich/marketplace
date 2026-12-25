import argparse
import json
import sqlite3

import pytest

from test_aiusage_accounting import (
    PRICES,
    fixture_config,
    fixture_payload,
    load_aiusage,
    quiet_sync,
)
from test_aiusage_flow import SMOKE_CONFIG


def test_partial_alias_cannot_double_count_a_shared_store(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    day = aiusage._today_utc().date().isoformat()
    conn = aiusage.open_db(tmp_path / "usage.db")
    cfg = fixture_config(aiusage, "owner", "alias")
    full = fixture_payload(day, source_anchors=["shared"])
    partial = json.loads(json.dumps(full))
    partial["warnings"] = ["incomplete scan: unreadable records"]
    partial["daily"][0]["input_tokens"] = 20
    payloads = {"owner": full, "alias": partial}

    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda host, *_: {
            "exit_code": 0,
            "stdout": json.dumps(payloads[host.name]),
            "stderr": "",
        },
    )
    assert quiet_sync(aiusage, cfg, conn, day) == 1
    assert conn.execute("SELECT host, input_tokens FROM daily_usage").fetchall() == [
        ("owner", full["daily"][0]["input_tokens"])
    ]
    # A previous release may have left a lower provisional copy under the alias.
    aiusage.upsert_daily_row(
        conn,
        day,
        "alias",
        "fixture",
        "openai",
        "gpt-5",
        {"input_tokens": 20},
        0,
        "{}",
        "x",
        day,
        partial=True,
    )
    conn.commit()
    payloads["alias"] = full
    assert quiet_sync(aiusage, cfg, conn, day) == 0
    assert conn.execute("SELECT host FROM daily_usage").fetchall() == [("owner",)]


SPLIT = [("alias", 1100), ("owner", 1000)]


@pytest.mark.parametrize(
    ("owner", "alias", "expected_rc", "expected_rows"),
    [
        # The owner's rescan matches, so both hosts read one store.
        ([1000, 1100], [1100], 0, [("owner", 1100)]),
        # The store keeps growing through every scan.
        ([1000, 1200], [1100, 1300], 0, [("owner", 1100)]),
        # A copied store stands still while the other host's log grows.
        ([1000, 1000], [1100], 0, SPLIT),
        ([1000, 1200], [1100, 1100], 0, SPLIT),
        # A lower total cannot come from the same growing store.
        ([1000], [900], 0, [("alias", 900), ("owner", 1000)]),
        # Unknown: store nothing for the alias and retry on the next sync.
        ([1000, None], [1100], 1, [("owner", 1000)]),
        ([1000, 1200], [1100, None], 1, [("owner", 1000)]),
    ],
)
@pytest.mark.parametrize("known_alias", [False, True])
def test_growth_between_scans_of_a_shared_store_is_counted_once(
    tmp_path, monkeypatch, owner, alias, expected_rc, expected_rows, known_alias
):
    aiusage = load_aiusage()
    day = aiusage._today_utc().date().isoformat()
    conn = aiusage.open_db(tmp_path / "usage.db")
    scans = {"owner": [500] * known_alias + owner, "alias": [500] * known_alias + alias}

    def read(host, *_):
        tokens = scans[host.name].pop(0)
        if tokens is None:
            return {"exit_code": 124, "stdout": "", "stderr": ""}
        payload = fixture_payload(day, source_anchors=["shared"])
        payload["daily"][0]["input_tokens"] = tokens
        return {"exit_code": 0, "stdout": json.dumps(payload), "stderr": ""}

    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    monkeypatch.setattr(aiusage, "run_local_reader", read)
    cfg = fixture_config(aiusage, "owner", "alias")
    if known_alias:
        assert quiet_sync(aiusage, cfg, conn, day) == 0
    assert quiet_sync(aiusage, cfg, conn, day) == expected_rc
    assert scans == {"owner": [], "alias": []}
    assert (
        conn.execute(
            "SELECT host, input_tokens FROM daily_usage ORDER BY host"
        ).fetchall()
        == expected_rows
    )


def test_clean_scan_replaces_provisional_rows_it_only_relabels(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "usage.db")
    cfg = fixture_config(aiusage, "example")
    payload = {}
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda *_: {"exit_code": 0, "stdout": json.dumps(payload), "stderr": ""},
    )

    def scan(day, models, *, partial=False):
        payload.clear()
        payload.update(
            daily=[
                {"date": day, "provider": "openai", "model": m, "input_tokens": n}
                for m, n in models.items()
            ],
            shape=[
                {"date": day, "provider": "openai", "model": m, "assistant_turns": 1}
                for m in models
            ],
            warnings=["incomplete scan: unreadable records"] if partial else [],
        )
        quiet_sync(aiusage, cfg, conn, day)
        usage, shape = (
            conn.execute(f"SELECT model, {column} FROM {table} WHERE date=?", (day,))
            for table, column in (
                ("daily_usage", "input_tokens"),
                ("daily_usage_shape", "assistant_turns"),
            )
        )
        usage = dict(usage)
        assert set(dict(shape)) == set(usage)
        return usage

    provisional = {"gpt-5": 100, "unknown": 50}
    assert scan("2026-03-04", provisional, partial=True) == provisional
    assert scan("2026-03-04", {"gpt-5": 150}) == {"gpt-5": 150}
    # Verified rows are history, not provisional copies.
    assert scan("2026-03-04", {"gpt-5.5": 150}) == {"gpt-5": 150, "gpt-5.5": 150}
    # Any other total could mean the provisional usage's logs are gone.
    for day, tokens in (("2026-03-05", 120), ("2026-03-06", 170)):
        assert scan(day, provisional, partial=True) == provisional
        assert scan(day, {"gpt-5": tokens}) == {"gpt-5": tokens, "unknown": 50}


def test_dedupe_revalidates_candidates_after_concurrent_update(tmp_path):
    aiusage = load_aiusage()
    path = tmp_path / "usage.db"
    db = aiusage.open_db(path)
    sync_db = aiusage.open_db(path)
    day = "2026-03-04"
    for host in ("owner", "alias"):
        aiusage.canonical_host_for_source(db, "fixture", host, ["shared"], "x")
        aiusage.upsert_daily_row(
            db,
            day,
            host,
            "fixture",
            "openai",
            "gpt-5",
            {"input_tokens": 10},
            0,
            "{}",
            "x",
            day,
        )
        aiusage.upsert_shape_row(
            db,
            day,
            host,
            "fixture",
            "openai",
            "gpt-5",
            {"tool_results": 1},
            {"tool_results"},
            "x",
            day,
        )
    db.commit()
    candidates = aiusage.find_duplicate_host_rows(db)
    assert len(candidates) == 1
    sync_db.execute("UPDATE daily_usage SET input_tokens=99 WHERE host='alias'")
    sync_db.commit()

    assert aiusage.delete_duplicate_host_rows(db, candidates) == 0
    assert db.execute(
        "SELECT input_tokens FROM daily_usage WHERE host='alias'"
    ).fetchone() == (99,)
    assert db.execute(
        "SELECT tool_results FROM daily_usage_shape WHERE host='alias'"
    ).fetchone() == (1,)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"daily": {}},
        {"daily": None},
        {"daily": [], "shape": {}},
        {"daily": [], "warnings": {}},
    ],
)
def test_malformed_envelopes_fail_collection(tmp_path, monkeypatch, data):
    aiusage = load_aiusage()
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda *_: {
            "exit_code": 0,
            "stdout": json.dumps(data),
            "stderr": "",
        },
    )
    conn = aiusage.open_db(tmp_path / "usage.db")
    assert (
        quiet_sync(aiusage, fixture_config(aiusage, "example"), conn, "2026-03-04") == 1
    )
    assert conn.execute("SELECT status FROM ingest_log").fetchall() == [
        (aiusage.STATUS_INVALID_JSON,)
    ]


def test_existing_request_rows_survive_open_and_sync(tmp_path, monkeypatch, capsys):
    db = tmp_path / "usage.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE request_usage (session_id TEXT, request_id TEXT, "
        "model TEXT NOT NULL, input_tokens INTEGER NOT NULL DEFAULT 0, cost_usd REAL)"
    )
    conn.executemany(
        "INSERT INTO request_usage VALUES (?, ?, ?, ?, ?)",
        [("s", "1", "claude-test", 3, 0.5), ("s", "2", "claude-test", 0, 0)],
    )
    conn.commit()

    def stored():
        return (
            conn.execute(
                "SELECT sql FROM sqlite_master WHERE name='request_usage'"
            ).fetchall(),
            conn.execute("SELECT rowid, * FROM request_usage").fetchall(),
        )

    before = stored()
    assert len(before[1]) == 2
    aiusage = load_aiusage()
    day = aiusage._today_utc().date().isoformat()
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda *_: {
            "exit_code": 0,
            "stdout": json.dumps(fixture_payload(day)),
            "stderr": "",
        },
    )
    common = ["--config", str(SMOKE_CONFIG), "--db", str(db)]
    assert aiusage.main(["sync", *common]) == 0
    assert aiusage.main(["sync", "--reingest", *common]) == 0
    assert aiusage.main(["dedupe-hosts", "--apply", "--db", str(db)]) == 0
    assert conn.execute("SELECT COUNT(*) FROM daily_usage").fetchone()[0] > 0
    assert stored() == before
    conn.close()

    # A new database has no such table.
    with aiusage.open_db(tmp_path / "new.db") as new:
        assert not aiusage._table_columns(new, "request_usage")


def test_offline_report_discloses_provisional_rows(tmp_path, capfd, monkeypatch):
    aiusage = load_aiusage()
    monkeypatch.setattr(aiusage, "LITELLM_PRICING_CACHE", tmp_path / "missing-cache")
    db = tmp_path / "usage.db"
    day = aiusage._today_utc().date().isoformat()
    with aiusage.open_db(db) as conn:
        aiusage.upsert_daily_row(
            conn,
            day,
            "example",
            "fixture",
            "openai",
            "gpt-5",
            {"input_tokens": 3},
            0,
            "{}",
            "x",
            day,
            partial=True,
        )
    output = tmp_path / "report.txt"
    assert (
        aiusage.main(
            [
                "report",
                "--no-sync",
                "--config",
                str(SMOKE_CONFIG),
                "--db",
                str(db),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    assert "1 provisional usage rows" in capfd.readouterr().out
    assert "Totals may be understated." in output.read_text()


def test_doctor_warns_about_optional_log_and_continues(tmp_path, monkeypatch, capsys):
    aiusage = load_aiusage()
    config = tmp_path / "config.json"
    logs = tmp_path / "existing-file"
    logs.write_text("keep")
    config.write_text(json.dumps({"logging": {"enabled": True, "path": str(logs)}}))
    monkeypatch.setattr(aiusage, "DATA_ROOT", tmp_path / "data")
    assert aiusage.main(["doctor", "--config", str(config)]) == 0
    stdout = capsys.readouterr().out
    assert "warn logs:" in stdout
    assert "ok writable data:" in stdout
    assert "prices:" in stdout
    assert logs.read_text() == "keep"


@pytest.mark.parametrize(
    ("cmd", "window"), [("report", "--days"), ("trend", "--weeks"), ("sync", "--days")]
)
def test_oversized_windows_fail_before_opening_db(tmp_path, capsys, cmd, window):
    aiusage = load_aiusage()
    db = tmp_path / "usage.db"
    assert aiusage.main([cmd, window, "10000000", "--db", str(db)]) == 2
    assert f"{window} exceeds the supported date range" in capsys.readouterr().err
    assert not db.exists()


def test_freshness_sidecar_cannot_bless_replaced_database(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    path = tmp_path / "usage.db"
    marker = aiusage._lastsync_path_for_db(path)
    cfg = fixture_config(aiusage, "example")
    args = argparse.Namespace(cmd="report", days=7, by_host=False, no_cache=False)
    calls = []

    def sync(*_args, **_kwargs):
        calls.append(True)
        return 0

    monkeypatch.setattr(aiusage, "sync_run", sync)
    conn = aiusage.open_db(path)
    aiusage._maybe_auto_sync(args, cfg, conn, lastsync_path=marker)
    aiusage._maybe_auto_sync(args, cfg, conn, lastsync_path=marker)
    assert len(calls) == 1
    conn.close()
    path.unlink()
    conn = aiusage.open_db(path)
    aiusage._maybe_auto_sync(args, cfg, conn, lastsync_path=marker)
    assert len(calls) == 2


def test_coverage_identifies_affected_tool_and_counter_dates(tmp_path, capsys):
    aiusage = load_aiusage()
    with aiusage.open_db(tmp_path / "usage.db") as conn:
        for day in ("2026-03-01", "2026-03-03"):
            aiusage.upsert_shape_row(
                conn,
                day,
                "example",
                "copilot",
                "openai",
                "demo",
                {"assistant_turns": 2},
                {"assistant_turns"},
                "x",
                day,
                partial=True,
            )
        aiusage._print_coverage_notice(conn, "2026-03-01", "2026-03-07", ("other",))
        assert not capsys.readouterr().out
        aiusage._print_coverage_notice(conn, "2026-03-01", "2026-03-07")
        note = capsys.readouterr().out
        assert "copilot (2026-03-01 to 2026-03-03)" in note
        assert "2 provisional counter rows" in note
        assert "Totals may be understated" not in note


def test_gap_growth_keeps_verified_history_prices_and_each_counter(tmp_path):
    a = load_aiusage()
    conn = a.open_db(tmp_path / "usage.db")
    today = "2026-03-04"
    for date in (today, "2026-03-03"):
        key = (conn, date, "demo", "codex", "openai", "demo")

        def usage(i, o, cost, gap=True):
            return a.upsert_daily_row(
                *key,  # noqa: B023
                {"input_tokens": i, "output_tokens": o},
                cost,
                "{}",
                "x",
                today,
                partial=gap,
                allow_gap_growth=gap,
            )

        def shape(turns, calls, gap=True):
            counts = {"assistant_turns": turns, "tool_uses": calls}
            return a.upsert_shape_row(
                *key,  # noqa: B023
                counts,
                set(counts),
                "x",
                today,
                partial=gap,
                allow_gap_growth=gap,
            )

        assert usage(10, 20, 1, False)
        assert shape(10, 20, False)
        assert not usage(50, 19, 2)
        assert not usage(50, 20, 0)
        assert not shape(50, 19)
        assert usage(50, 20, 2) == (date == today)
        assert shape(50, 20) == (date == today)
