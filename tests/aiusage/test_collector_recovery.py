import argparse
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from test_aiusage_accounting import (
    AIUSAGE_BIN,
    PRICES,
    fixture_config,
    fixture_payload,
    load_aiusage,
    quiet_sync,
)
from test_aiusage_flow import SMOKE_CONFIG


def test_interrupted_provider_migration_is_atomic_and_restores_stranded_rows(
    tmp_path, monkeypatch
):
    aiusage = load_aiusage()
    path = tmp_path / "usage.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE daily_usage (date TEXT, host TEXT, tool TEXT, model TEXT, "
            "input_tokens INTEGER, PRIMARY KEY (date, host, tool, model))"
        )
        conn.execute(
            "INSERT INTO daily_usage VALUES ('2026-03-04', 'example', 'codex', 'gpt-5', 123)"
        )

    real_create = aiusage._create_schema

    def fail_after_rename(conn):
        real_create(conn)
        if aiusage._table_columns(conn, "daily_usage_old_provider_key"):
            raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(aiusage, "_create_schema", fail_after_rename)
        with pytest.raises(RuntimeError, match="interrupted"):
            aiusage.open_db(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT input_tokens FROM daily_usage").fetchall() == [
            (123,)
        ]
        conn.execute("ALTER TABLE daily_usage RENAME TO daily_usage_old_provider_key")

    with aiusage.open_db(path) as conn:
        assert conn.execute(
            "SELECT provider, input_tokens FROM daily_usage"
        ).fetchall() == [("openai", 123)]
        assert not aiusage._table_columns(conn, "daily_usage_old_provider_key")


@pytest.mark.parametrize("alias", ["same", "symbolic", "hard"])
def test_report_refuses_database_as_output(tmp_path, alias):
    aiusage = load_aiusage()
    db = tmp_path / "usage.db"
    aiusage.open_db(db).close()
    output = db if alias == "same" else tmp_path / "output.txt"
    if alias == "symbolic":
        output.symlink_to(db)
    if alias == "hard":
        os.link(db, output)
    before = db.read_bytes()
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
        == 1
    )
    assert db.read_bytes() == before


def test_partial_sync_preserves_existing_rows_and_clean_sync_repairs_shape(
    tmp_path, monkeypatch
):
    aiusage = load_aiusage()
    yesterday = "2026-03-04"
    today = aiusage._today_utc().date().isoformat()
    conn = aiusage.open_db(tmp_path / "usage.db")
    cfg = fixture_config(aiusage, "host-a")
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    payload = {}

    def scan(day, tokens, turns, *, partial=False, invalid=False):
        nonlocal payload
        payload = fixture_payload(day)
        payload["daily"][0]["input_tokens"] = tokens
        payload["shape"] = [{"date": day, "model": "gpt-5", "assistant_turns": turns}]
        if partial:
            payload["warnings"] = ["incomplete scan: unreadable test fixture"]
        if invalid:
            payload["daily"].append(
                {
                    **payload["daily"][0],
                    "model": "gpt-5.5",
                    "input_tokens": 2**63,
                }
            )
        return quiet_sync(aiusage, cfg, conn, day)

    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda *_: {
            "exit_code": 0,
            "stdout": json.dumps(payload),
            "stderr": "",
        },
    )

    assert scan(today, 100, 4) == 0
    assert scan(today, 10, 1, partial=True) == 1
    assert scan(yesterday, 50, 3, invalid=True) == 1
    assert scan(yesterday, 40, 2) == 0
    assert scan(yesterday, 80, 5) == 0
    assert conn.execute(
        "SELECT date, input_tokens, partial FROM daily_usage ORDER BY date"
    ).fetchall() == [(yesterday, 80, 0), (today, 100, 0)]
    assert conn.execute(
        "SELECT date, assistant_turns, partial FROM daily_usage_shape ORDER BY date"
    ).fetchall() == [(yesterday, 5, 0), (today, 4, 0)]


@pytest.mark.parametrize("code", [124, 255])
def test_probe_failures_are_distinguished_from_absence(monkeypatch, code):
    aiusage = load_aiusage()
    monkeypatch.setattr(
        aiusage, "_run", lambda *_args, **_kw: (code, "", "probe failed")
    )
    with pytest.raises(RuntimeError, match="probe failed"):
        aiusage.detect_tool(
            aiusage.HostCfg("example"), aiusage.ToolCfg("codex", "false")
        )


def test_partial_host_does_not_skip_a_second_scan_with_rows(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    cfg = fixture_config(aiusage, "host-a", "host-b")
    conn = aiusage.open_db(tmp_path / "usage.db")
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    payloads = {
        "host-a": {
            "daily": [],
            "source_anchors": ["shared"],
            "warnings": ["incomplete scan"],
        },
        "host-b": fixture_payload(today, source_anchors=["shared"]),
    }

    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda host, *_: {
            "exit_code": 0,
            "stdout": json.dumps(payloads[host.name]),
            "stderr": "",
        },
    )
    assert quiet_sync(aiusage, cfg, conn, today) == 1
    assert conn.execute("SELECT host FROM daily_usage").fetchall() == [("host-b",)]

    payloads["host-a"] = fixture_payload(today, source_anchors=["shared"])
    payloads["host-a"]["daily"][0]["input_tokens"] = 25
    cfg.hosts.reverse()
    assert quiet_sync(aiusage, cfg, conn, today) == 0
    assert conn.execute(
        "SELECT host, input_tokens FROM daily_usage ORDER BY host"
    ).fetchall() == [
        ("host-a", 25),
        ("host-b", payloads["host-b"]["daily"][0]["input_tokens"]),
    ]

    monkeypatch.setattr(
        aiusage, "ping_host", lambda host: (host.name == "host-a", "unreachable")
    )
    assert quiet_sync(aiusage, cfg, conn, today) == 1


def test_auto_sync_checks_coverage_and_marker_write_failure(
    tmp_path, monkeypatch, capsys
):
    aiusage = load_aiusage()
    marker = tmp_path / "usage.db.lastsync"
    cfg = fixture_config(aiusage, "host-a")
    cfg.tools.append(aiusage.ToolCfg("codex", "true"))
    args = argparse.Namespace(cmd="report", days=30, no_cache=False)
    monkeypatch.setattr(
        aiusage, "_today_utc", lambda: aiusage._parse_yyyymmdd("20260304")
    )
    calls = []

    def sync(cfg, conn, since, until, tools, **_options):
        calls.append((since, until, tools))
        return 0

    monkeypatch.setattr(aiusage, "sync_run", sync)
    aiusage._lastsync_write(
        marker,
        since="20260303",
        until="20260305",
        scope=aiusage._collection_scope(cfg, ["fixture"]),
    )
    aiusage._maybe_auto_sync(args, cfg, None, lastsync_path=marker)
    aiusage._maybe_auto_sync(args, cfg, None, lastsync_path=marker)
    assert calls == [("20260104", "20260305", None)]

    marker.unlink()
    marker.mkdir()
    aiusage._maybe_auto_sync(args, cfg, None, lastsync_path=marker)
    assert "cannot write sync freshness marker" in capsys.readouterr().err


def test_cache_only_usage_is_unpriced(tmp_path):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "usage.db")
    aiusage.upsert_daily_row(
        conn,
        date="2026-03-04",
        host="example",
        tool="claude",
        provider="anthropic",
        model="claude-unknown",
        tokens={"cache_create_tokens": 5},
        cost_usd=0.0,
        source_raw="{}",
        last_ingested_at="x",
        today="2026-03-04",
    )
    assert aiusage.unpriced_models(conn, {}) == ["claude-unknown"]


def test_codex_nul_gaps_do_not_claim_complete_sync(tmp_path, monkeypatch, capsys):
    aiusage = load_aiusage()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    today = aiusage._today_utc().date()
    session = (
        tmp_path / ".codex/sessions" / today.strftime("%Y/%m/%d") / "session.jsonl"
    )
    session.parent.mkdir(parents=True)
    config = tmp_path / "demo.json"
    config.write_text(
        json.dumps(
            {
                "local": True,
                "hosts": [],
                "tools": [{"name": "codex", "detect": "true", "provider": "builtin"}],
            }
        )
    )
    db = tmp_path / "usage.db"
    marker = aiusage._lastsync_path_for_db(db)
    args = ["sync", "--config", str(config), "--db", str(db)]

    def event(tokens):
        return (
            json.dumps(
                {
                    "timestamp": f"{today}T10:00:00Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "model": "gpt-5",
                            "last_token_usage": {"input_tokens": tokens},
                        },
                    },
                }
            ).encode()
            + b"\n"
        )

    def usage():
        with sqlite3.connect(db) as conn:
            return conn.execute(
                "SELECT input_tokens, partial FROM daily_usage"
            ).fetchall()

    session.write_bytes(b"\0\n")
    assert aiusage.main(args) == 1
    assert not marker.exists()
    session.write_bytes(event(50) + b"\0" * 50)
    capsys.readouterr()
    with monkeypatch.context() as guard:

        def forbidden(*args, **kwargs):
            pytest.fail("preview must not write or refresh prices")

        for name in (
            "open_db",
            "load_litellm_pricing",
            "_write_internal_log",
            "_lastsync_write",
        ):
            guard.setattr(aiusage, name, forbidden)
        guard.setattr(aiusage, "_read_pricing_cache", lambda: (PRICES, None))
        before = db.read_bytes()
        assert aiusage.main([*args, "--reingest", "--preview"]) == 3
        output = capsys.readouterr()
        plan = json.loads(output.out)
        assert plan["sync_status"] == 3
        assert "NUL-only lines=1" in output.err
        assert plan["changes"][0]["token_delta"] == 50
        assert plan["changes"][0]["added"] == 1
        assert db.read_bytes() == before and not marker.exists()
    assert aiusage.main(args) == 3
    assert "NUL-only lines=1" in capsys.readouterr().err
    assert not marker.exists()
    assert usage() == [(50, 1)]
    session.write_bytes(event(100))
    assert aiusage.main(args) == 0
    assert usage() == [(100, 0)]
    marker.write_text("unchanged")
    session.write_bytes(event(20) + b"\0\n")
    assert aiusage.main(args + ["--reingest"]) == 3
    assert usage() == [(100, 0)]
    assert marker.read_text() == "unchanged"
    session.write_bytes(event(150) + b"\0\n{broken\n")
    assert aiusage.main(args) == 1
    assert "malformed JSON" in capsys.readouterr().err
    assert usage() == [(100, 0)]
    assert marker.read_text() == "unchanged"
    for tokens, expected in [(150, 150), (110, 150), (180, 180)]:
        session.write_bytes(event(tokens) + b"\0\n")
        assert aiusage.main(args) == 3
        assert usage() == [(expected, 1)]
        assert marker.read_text() == "unchanged"


@pytest.mark.parametrize("failure_first", [False, True])
def test_codex_gap_cannot_mask_another_reader_failure(
    tmp_path, monkeypatch, failure_first
):
    aiusage = load_aiusage()
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    cfg = fixture_config(aiusage, "host-a", "host-b")
    results = [
        aiusage.ToolOutcome("codex", aiusage.STATUS_PARTIAL, usable_with_gaps=True),
        aiusage.ToolOutcome("codex", aiusage.STATUS_EXEC_ERROR, error="timeout"),
    ]
    if failure_first:
        results.reverse()
    monkeypatch.setattr(aiusage, "_sync_one", lambda *a, **k: results.pop(0))
    with aiusage.open_db(tmp_path / "usage.db") as conn:
        assert quiet_sync(aiusage, cfg, conn, "2026-03-04") == 1
    assert not results


def test_ssh_probes_and_readers_share_one_connection(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    ssh = tmp_path / "ssh"
    ssh.write_text(
        "#!/bin/sh\n"
        f'log="{tmp_path}/log"\n'
        "for arg do\n"
        '  case "$arg" in\n'
        '    -G) echo "controlmaster false"; exit 0 ;;\n'
        "    ControlPath=*) socket=${arg#*=} ;;\n"
        '    exit) rm -f "$socket"; exit 0 ;;\n'
        "  esac\n"
        "  last=$arg\n"
        "done\n"
        'if [ -e "$socket" ]; then echo reuse; else echo connect; : > "$socket"; fi'
        ' >> "$log"\n'
        'exec sh -c "$last"\n'
    )
    ssh.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    reader = tmp_path / "reader.py"
    reader.write_text("print('ok')")
    host = aiusage.HostCfg(
        name="host-a", ssh=aiusage._augment_ssh_command("ssh host-a.invalid")
    )
    before = host.ssh
    assert aiusage.ping_host(host) == (True, "")
    assert aiusage.detect_tool(host, aiusage.ToolCfg(name="demo", detect="true"))
    result = aiusage.run_local_reader(host, reader, "20260101", "20260102")
    assert result["stdout"] == "ok\n"
    assert (tmp_path / "log").read_text().split() == ["connect"] + ["reuse"] * 3
    # The socket stays out of the command that sync freshness depends on.
    assert host.ssh == before
    (control_socket,) = aiusage._SSH_SOCKETS.values()
    aiusage._close_ssh(control_socket)
    assert not Path(control_socket).parent.exists()

    own = aiusage.HostCfg(name="host-b", ssh="ssh -o ControlPath=none host-b.invalid")
    assert aiusage._ssh_command(own) == own.ssh


def test_ssh_defaults_yield_to_options_in_the_command():
    augment = load_aiusage()._augment_ssh_command
    assert augment("ssh host-a.invalid") == (
        "ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 host-a.invalid"
    )
    own = "ssh -o StrictHostKeyChecking=yes -oconnecttimeout=20 host-a.invalid"
    assert augment(own) == own
    assert "ConnectTimeout=5" in augment("ssh -o 'StrictHostKeyChecking yes' a.invalid")


def test_non_utf8_ssh_banner_does_not_stop_the_sync(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    ssh = tmp_path / "ssh"
    ssh.write_bytes(b"#!/bin/sh\nprintf 'Gr\\374\\337e' >&2\ncat\nexit 1\n")
    ssh.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    host = aiusage.HostCfg(name="host-a", ssh="ssh -S none host-a.invalid")
    reachable, error = aiusage.ping_host(host)
    assert not reachable and error.startswith("Gr")
    reader = tmp_path / "reader.py"
    reader.write_text("print('ok')")
    result = aiusage.run_local_reader(host, reader, "20260101", "20260102")
    assert result["exit_code"] == 1 and result["stderr"].startswith("Gr")


def test_no_write_lock_during_price_fetch_and_rescans(tmp_path, monkeypatch):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    first = fixture_payload(today, source_anchors=["store"])
    grown = json.loads(json.dumps(first))
    grown["daily"][0]["input_tokens"] += 1
    results = [first, grown, grown]
    locked = []

    def read(*_args):
        locked.append(conn.in_transaction)
        return {"exit_code": 0, "stdout": json.dumps(results.pop(0)), "stderr": ""}

    def price(**_kwargs):
        locked.append(conn.in_transaction)
        return PRICES

    monkeypatch.setattr(aiusage, "run_local_reader", read)
    monkeypatch.setattr(aiusage, "load_litellm_pricing", price)
    cfg = fixture_config(aiusage, "host-a", "host-b")
    with aiusage.open_db(tmp_path / "usage.db") as conn:
        assert quiet_sync(aiusage, cfg, conn, today) == 0
        rows = conn.execute("SELECT host, input_tokens FROM daily_usage").fetchall()
        owners = conn.execute("SELECT canonical_host FROM source_hosts").fetchall()
    assert not results and not any(locked)
    assert rows == [("host-a", 1001)]
    assert owners == [("host-a",), ("host-a",)]


def test_reader_notice_does_not_make_the_sync_partial(tmp_path, monkeypatch, capsys):
    aiusage = load_aiusage()
    today = aiusage._today_utc().date().isoformat()
    payload = fixture_payload(today, notices=["other usage is not counted"])
    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda *_: {"exit_code": 0, "stdout": json.dumps(payload), "stderr": ""},
    )
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    with aiusage.open_db(tmp_path / "usage.db") as conn:
        assert quiet_sync(aiusage, fixture_config(aiusage, "host-a"), conn, today) == 0
        assert conn.execute("SELECT partial FROM daily_usage").fetchall() == [(0,)]
    assert "note: fixture: other usage is not counted" in capsys.readouterr().err


def test_readers_and_launcher_ignore_modules_in_the_working_folder(
    tmp_path, monkeypatch
):
    aiusage = load_aiusage()
    login = tmp_path / "login"
    login.mkdir()
    for name in ("argparse", "json", "sqlite3"):
        (login / f"{name}.py").write_text("raise SystemExit('planted module')")
    ssh = tmp_path / "ssh"
    ssh.write_text('#!/bin/sh\nfor last do :; done\nexec sh -c "$last"\n')
    ssh.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    monkeypatch.chdir(login)
    reader = aiusage.READERS["fixture"]
    for command in ("", "ssh -S none host-a.invalid"):
        host = aiusage.HostCfg(name="host-a", ssh=command)
        result = aiusage.run_local_reader(host, reader, "20260101", "20260102")
        assert result["exit_code"] == 0, result["stderr"]
        assert json.loads(result["stdout"])["daily"]
    launched = subprocess.run([str(AIUSAGE_BIN), "--help"], capture_output=True)
    assert launched.returncode == 0, launched.stderr
