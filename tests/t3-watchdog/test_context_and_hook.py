"""Tests for T3 context detection and the SessionStart hook."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import watchdog_test_helpers  # noqa: F401
from t3_watchdog import context

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "t3-watchdog" / "hooks" / "t3-context-check"


def _clean_env(tmp_path: Path) -> dict[str, str]:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("T3CODE_", "T3_ACP_"))
    }
    env["AI_DEV_TOOLS_DATA_HOME"] = str(tmp_path / "data")
    env["AI_DEV_TOOLS_CONFIG_HOME"] = str(tmp_path / "config")
    return env


def test_context_detection_ignores_auth_secret():
    env = {"T3_ACP_MCP_AUTHORIZATION": "secret-token-never-read"}
    assert context.in_t3_context(env) is False
    assert context.detect_report(env) == {
        "in_t3_context": False,
        "matched_vars": [],
    }
    env_ok = {"T3CODE_THREAD_ID": "t-1", "T3_ACP_MCP_AUTHORIZATION": "secret"}
    report = context.detect_report(env_ok)
    assert report["in_t3_context"] is True
    assert report["matched_vars"] == ["T3CODE_THREAD_ID"]
    assert "secret" not in json.dumps(report)


def test_hook_silent_outside_t3_and_when_healthy(tmp_path):
    env = _clean_env(tmp_path)
    state_dir = tmp_path / "data" / "t3-watchdog"
    state_dir.mkdir(parents=True)
    stale_time = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    (state_dir / "watchdog-state.json").write_text(
        json.dumps({"last_sweep": {"at": stale_time, "grace_minutes": 20}}),
        encoding="utf-8",
    )
    out = subprocess.run(
        [str(HOOK)], env=env, capture_output=True, text=True, check=False
    )
    assert out.returncode == 0
    assert out.stdout == ""
    assert out.stderr == ""

    env_t3 = dict(env, T3CODE_THREAD_ID="t-live")
    fresh = datetime.now(timezone.utc).isoformat()
    (state_dir / "watchdog-state.json").write_text(
        json.dumps({"last_sweep": {"at": fresh, "grace_minutes": 20}}),
        encoding="utf-8",
    )
    out_fresh = subprocess.run(
        [str(HOOK)], env=env_t3, capture_output=True, text=True, check=False
    )
    assert out_fresh.returncode == 0
    assert out_fresh.stdout == ""

    # Missing state file inside T3 also stays silent.
    (state_dir / "watchdog-state.json").unlink()
    out_missing = subprocess.run(
        [str(HOOK)], env=env_t3, capture_output=True, text=True, check=False
    )
    assert out_missing.returncode == 0
    assert out_missing.stdout == ""


def test_hook_emits_stale_warning_client_shapes(tmp_path):
    env = _clean_env(tmp_path)
    env["T3_ACP_MCP_ENDPOINT"] = "http://localhost:1234"
    state_dir = tmp_path / "data" / "t3-watchdog"
    state_dir.mkdir(parents=True)
    stale = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat()
    (state_dir / "watchdog-state.json").write_text(
        json.dumps({"last_sweep": {"at": stale, "grace_minutes": 20}}),
        encoding="utf-8",
    )

    out_codex = subprocess.run(
        [str(HOOK)], env=env, capture_output=True, text=True, check=False
    )
    assert out_codex.returncode == 0
    parsed = json.loads(out_codex.stdout)
    assert set(parsed.keys()) == {"hookSpecificOutput"}
    assert "stale" in parsed["hookSpecificOutput"]["additionalContext"]

    env_copilot = dict(env)
    env_copilot["CLAUDE_PLUGIN_ROOT"] = str(ROOT / "t3-watchdog")
    env_copilot["COPILOT_PLUGIN_ROOT"] = str(ROOT / "t3-watchdog")
    out_cp = subprocess.run(
        [str(HOOK)], env=env_copilot, capture_output=True, text=True, check=False
    )
    assert out_cp.returncode == 0
    parsed_cp = json.loads(out_cp.stdout)
    assert "additionalContext" in parsed_cp
    assert "hookSpecificOutput" in parsed_cp


def test_hook_handles_xdg_and_invalid_state(tmp_path):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("T3CODE_", "T3_ACP_", "AI_DEV_TOOLS_"))
    }
    env["T3CODE_LISTENER_OWNER"] = "owner"
    env["XDG_DATA_HOME"] = str(tmp_path / "xdg")
    state_dir = tmp_path / "xdg" / "ai-dev-tools" / "t3-watchdog"
    state_dir.mkdir(parents=True)
    for bad in ("{bad", json.dumps({"last_sweep": {"at": "not-a-date"}})):
        (state_dir / "watchdog-state.json").write_text(bad, encoding="utf-8")
        out = subprocess.run(
            [str(HOOK)], env=env, capture_output=True, text=True, check=False
        )
        assert out.returncode == 0
        assert out.stdout == ""
