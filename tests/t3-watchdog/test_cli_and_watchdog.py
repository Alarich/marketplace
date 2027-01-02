"""Tests for t3_watchdog.cli and watchdog health check."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import time
from pathlib import Path

from watchdog_test_helpers import create_synthetic_t3_db

from t3_watchdog import cli, engine, store

ROOT = Path(__file__).resolve().parents[2]


def test_cli_detect_init_paths_doctor_report_and_require_t3(
    tmp_path, monkeypatch, capsys
):
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    t3_home = tmp_path / "t3"
    create_synthetic_t3_db(t3_home / "userdata" / "statev2.sqlite")
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", str(cfg_dir))
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(data_dir))
    monkeypatch.setenv("T3CODE_HOME", str(t3_home))
    for name in (
        "T3CODE_THREAD_ID",
        "T3_ACP_MCP_ENDPOINT",
        "T3_ACP_MCP_NODE",
        "T3CODE_DESKTOP_HOST_SCOPE",
        "T3CODE_LISTENER_OWNER",
    ):
        monkeypatch.delenv(name, raising=False)

    assert cli.main(["detect"]) == 1
    capsys.readouterr()
    assert cli.main(["doctor", "--require-t3"]) == 1
    assert "requires an active T3 Code context" in capsys.readouterr().err
    assert cli.main(["scan", "--dry-run", "--require-t3"]) == 1
    assert cli.main(["dispatch", "--dry-run", "--require-t3"]) == 1
    assert cli.main(["run", "--dry-run", "--require-t3"]) == 1
    capsys.readouterr()

    monkeypatch.setenv("T3CODE_THREAD_ID", "t-1")
    assert cli.main(["detect"]) == 0
    assert "t3_context: active" in capsys.readouterr().out
    assert cli.main(["detect", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["in_t3_context"] is True

    # Run the bin entrypoint directly.
    proc = subprocess.run(
        [sys.executable, str(ROOT / "t3-watchdog" / "bin" / "t3-watchdog"), "detect"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0

    assert cli.main(["init"]) == 0
    assert cli.main(["paths"]) == 0
    assert cli.main(["doctor"]) == 0
    assert cli.main(["report"]) == 0
    out = capsys.readouterr().out
    assert "no sweep data yet" in out

    assert cli.main(["scan", "--dry-run", "--json"]) == 0
    scan_json = json.loads(capsys.readouterr().out)
    assert scan_json["mode"] == "dry"
    assert cli.main(["scan", "--dry-run"]) == 0
    assert "mode=dry" in capsys.readouterr().out

    scan_file = tmp_path / "scan.json"
    scan_file.write_text(json.dumps(scan_json), encoding="utf-8")
    assert cli.main(["dispatch", "--dry-run", "--json", "--input", str(scan_file)]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "dry"
    assert cli.main(["dispatch", "--dry-run", "--input", str(scan_file)]) == 0
    assert "mode=dry" in capsys.readouterr().out

    # Stdin dispatch path.
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(scan_json)))
    assert cli.main(["dispatch", "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "dry"

    # TTY with no --input fails with exit 2.
    class _FakeTty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", _FakeTty(""))
    assert cli.main(["dispatch", "--dry-run"]) == 2

    bad_file = tmp_path / "bad.json"
    bad_file.write_text("{broken", encoding="utf-8")
    assert cli.main(["dispatch", "--dry-run", "--input", str(bad_file)]) == 2
    list_file = tmp_path / "list.json"
    list_file.write_text("[]", encoding="utf-8")
    assert cli.main(["dispatch", "--dry-run", "--input", str(list_file)]) == 2

    assert cli.main(["run", "--dry-run"]) == 0
    assert "mode=dry" in capsys.readouterr().out
    assert cli.main(["run", "--dry-run", "--json"]) == 0
    assert "scan" in json.loads(capsys.readouterr().out)

    # Explicit missing config and OSError return exit 1 cleanly.
    assert cli.main(["doctor", "--config", str(tmp_path / "nope.json")]) == 1
    assert (
        cli.main(["dispatch", "--dry-run", "--input", str(tmp_path / "missing.json")])
        == 1
    )


def test_watchdog_fresh_stale_and_deduped_notify(tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "data"
    marker = tmp_path / "marker"
    calls: list[str] = []

    def fake_notify(text, **kwargs):
        calls.append(text)
        return True, "ok"

    now_epoch = int(time.time())
    ok, msg = engine.check_watchdog(
        data_dir, now_epoch, grace_minutes=20, marker=marker, notifier=fake_notify
    )
    assert ok is False
    assert "20 minutes" in msg
    assert len(calls) == 1

    # Second call while still stale suppresses duplicate notification.
    ok2, _ = engine.check_watchdog(
        data_dir, now_epoch + 60, grace_minutes=20, marker=marker, notifier=fake_notify
    )
    assert ok2 is False
    assert len(calls) == 1

    # Fresh checkpoint clears marker.
    st = store.default_state()
    store.record_sweep(
        st,
        checked_at=store.iso_utc(),
        hosts={"local": "ok"},
        eligible_runners=0,
        actions_emitted=0,
        grace_minutes=20,
    )
    store.save(st, data_dir)
    ok3, _ = engine.check_watchdog(
        data_dir, now_epoch + 120, grace_minutes=20, marker=marker, notifier=fake_notify
    )
    assert ok3 is True

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert cli.main(["watchdog", "--data-dir", str(data_dir)]) == 0
    assert "recent sweep" in capsys.readouterr().out
    assert (
        cli.main(["watchdog", "--data-dir", str(tmp_path / "empty-a"), "--notify"]) == 1
    )
    assert (
        cli.main(["watchdog", "--data-dir", str(tmp_path / "empty-b"), "--notify"]) == 1
    )
    markers = list(tmp_path.glob("t3-watchdog-warning-*"))
    assert len(markers) == 2

    # F13: paths prints configured logging.path and t3_home overrides.
    custom_cfg = tmp_path / "custom-paths.json"
    custom_logs = tmp_path / "custom-logs"
    custom_cfg.write_text(
        json.dumps(
            {
                "t3_home": str(tmp_path / "alt-t3"),
                "logging": {"enabled": True, "path": str(custom_logs)},
            }
        ),
        encoding="utf-8",
    )
    env_t3 = tmp_path / "env-t3"
    monkeypatch.setenv("T3CODE_HOME", str(env_t3))
    assert cli.main(["paths", "--config", str(custom_cfg)]) == 0
    paths_out = capsys.readouterr().out
    assert f"logs: {custom_logs.resolve()}" in paths_out
    assert f"t3_home: {env_t3}" in paths_out

    # F4: Clearing T3CODE_HOME lets paths show config t3_home.
    monkeypatch.delenv("T3CODE_HOME", raising=False)
    assert cli.main(["paths", "--config", str(custom_cfg)]) == 0
    assert f"t3_home: {tmp_path / 'alt-t3'}" in capsys.readouterr().out

    # F3: Invalid config warns on stderr yet paths still succeeds.
    broken_cfg = tmp_path / "broken-paths.json"
    broken_cfg.write_text("{bad", encoding="utf-8")
    assert cli.main(["paths", "--config", str(broken_cfg)]) == 0
    captured = capsys.readouterr()
    assert "warning:" in captured.err
    assert f"config: {broken_cfg.resolve()}" in captured.out
