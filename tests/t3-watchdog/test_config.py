"""Tests for t3_watchdog.config."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import watchdog_test_helpers  # noqa: F401
from t3_watchdog import config

ROOT = Path(__file__).resolve().parents[2]


def test_worked_example_matches_schema_with_no_warnings(tmp_path):
    doc = (
        ROOT
        / "t3-watchdog"
        / "skills"
        / "t3-watchdog"
        / "references"
        / "configuration.md"
    ).read_text(encoding="utf-8")
    blocks = re.findall(r"```json\n(.*?)\n```", doc, flags=re.DOTALL)
    assert blocks
    sample = json.loads(blocks[0])
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(sample), encoding="utf-8")
    loaded, path, warnings, exists = config.load_config(cfg_path, warn_stderr=False)
    assert exists is True
    assert path == cfg_path.resolve()
    assert warnings == []
    assert loaded["allow_hard_interrupt"] is False
    assert loaded["peers"][0]["name"] == "worker-1"
    assert "example/service" in loaded["projects"]


def test_defaults_when_missing_and_error_when_explicit(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(tmp_path / "data"))
    loaded, path, warnings, exists = config.load_config(warn_stderr=False)
    assert exists is False
    assert warnings == []
    assert loaded == config.DEFAULTS
    assert path == tmp_path / "cfg" / "t3-watchdog" / "config.json"
    with pytest.raises(config.ConfigError, match="not found"):
        config.load_config(tmp_path / "missing.json")


def test_unknown_keys_warn_and_invalid_values_raise(tmp_path, capsys):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "extra_top": 1,
                "driver": {"extra_drv": True, "primary_provider": "p1"},
                "logging": {"extra_log": "x", "enabled": True},
                "projects": {"Example/App": "rel/app"},
                "capacity_command": ["cap", "--json"],
                "notifier_command": ["notify"],
                "t3_bin": "bin/t3",
                "fallback_project": "fallback",
                "min_free_ram_gib": 6,
            }
        ),
        encoding="utf-8",
    )
    loaded, _, warnings, _ = config.load_config(cfg_path)
    err = capsys.readouterr().err
    assert len(warnings) == 3
    assert "extra_top" in err
    assert loaded["projects"]["example/app"] == str((tmp_path / "rel/app").resolve())
    assert loaded["t3_bin"] == str((tmp_path / "bin/t3").resolve())
    assert loaded["fallback_project"] == str((tmp_path / "fallback").resolve())
    assert loaded["min_free_ram_gib"] == 6.0
    diffs = config.diff_from_defaults(loaded)
    assert "driver.primary_provider" in diffs
    assert "logging.enabled" in diffs
    assert "min_free_ram_gib" in diffs


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"allow_hard_interrupt": "yes"},
        {"runaway_turn_minutes": 0},
        {"runaway_turn_minutes": True},
        {"min_free_ram_gib": 0},
        {"t3_home": ""},
        {"t3_bin": ""},
        {"driver": "bad"},
        {"driver": {"primary_provider": ""}},
        {"driver": {"primary_options": "bad"}},
        {"driver": {"min_quota_remaining_pct": -1}},
        {"peers": "bad"},
        {"peers": ["bad"]},
        {"peers": [{"name": "", "ssh_host": "h"}]},
        {"peers": [{"name": "n", "ssh_host": ""}]},
        {"peers": [{"name": "n", "ssh_host": "h", "environment_id": 1}]},
        {"peers": [{"name": "n", "ssh_host": "h", "t3_home": ""}]},
        {"projects": []},
        {"projects": {"": "/x"}},
        {"projects": {"a/b": ""}},
        {"capacity_command": []},
        {"notifier_command": [1]},
        {"logging": "bad"},
        {"logging": {"enabled": "no"}},
        {"logging": {"path": ""}},
    ],
)
def test_validation_errors(tmp_path, payload):
    cfg_path = tmp_path / "bad.json"
    cfg_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load_config(cfg_path)


def test_bad_json_and_init_force_and_checkout_refusal(tmp_path):
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(config.ConfigError, match="failed to read config"):
        config.load_config(bad)

    cfg_file = tmp_path / "c" / "config.json"
    data_dir = tmp_path / "d"
    path, runtime, created = config.init_config(
        config_path=cfg_file, data_dir_override=data_dir
    )
    assert created is True
    assert path == cfg_file.resolve()
    assert runtime == data_dir.resolve()
    path.write_text('{"custom": true}\n', encoding="utf-8")
    _, _, created_again = config.init_config(
        config_path=cfg_file, data_dir_override=data_dir, force=False
    )
    assert created_again is False
    assert "custom" in path.read_text(encoding="utf-8")
    _, _, forced = config.init_config(
        config_path=cfg_file, data_dir_override=data_dir, force=True
    )
    assert forced is True
    assert "custom" not in path.read_text(encoding="utf-8")

    with pytest.raises(config.ConfigError, match="marketplace checkout"):
        config.ensure_outside_checkout(ROOT / "t3-watchdog" / "bad", "data directory")
