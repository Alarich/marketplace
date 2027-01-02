"""Tests for t3_watchdog.store."""

from __future__ import annotations

import json
import stat
from datetime import datetime, timezone

import watchdog_test_helpers  # noqa: F401
from t3_watchdog import store


def test_roundtrip_permissions_and_quarantine(tmp_path):
    data_dir = tmp_path / "state"
    with store.lock(data_dir):
        st = store.load(data_dir)
        assert st["schema_version"] == store.SCHEMA_VERSION
        store.record_sweep(
            st,
            checked_at="2026-01-01T00:00:00Z",
            hosts={"local": "ok"},
            eligible_runners=2,
            actions_emitted=0,
            grace_minutes=20,
        )
        saved = store.save(st, data_dir)
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert stat.S_IMODE(data_dir.stat().st_mode) == 0o700
    # Existing data directory permissions are preserved on subsequent sweeps.
    existing_dir = tmp_path / "shared"
    existing_dir.mkdir(mode=0o750)
    existing_dir.chmod(0o750)
    with store.lock(existing_dir):
        store.save(store.default_state(), existing_dir)
    assert stat.S_IMODE(existing_dir.stat().st_mode) == 0o750
    loaded = store.load(data_dir)
    assert loaded["last_sweep"]["eligible_runners"] == 2

    saved.write_text("{corrupt", encoding="utf-8")
    recovered = store.load(data_dir, quarantine_corrupt=True)
    assert recovered["last_sweep"] is None
    assert list(data_dir.glob("watchdog-state.corrupt-*.json"))

    saved.write_text("[]", encoding="utf-8")
    assert store.load(data_dir)["schema_version"] == store.SCHEMA_VERSION


def test_parse_iso_daily_rollover_helpers_and_history():
    assert store.parse_iso("") is None
    assert store.parse_iso("bad") is None
    naive = store.parse_iso("2026-01-01T12:00:00")
    assert naive == datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    assert store.parse_iso("2026-01-01T12:00:00Z") == naive

    st = store.default_state()
    st["daily_counts"] = {"day": "1999-01-01", "wakes": 9}
    counts = store.ensure_daily_rollover(st, naive)
    assert counts["wakes"] == 0

    entry = store.get_thread(st, "env:t1", "example/repo")
    entry["failed_interventions"] = 2
    entry["cooldowns"] = {"runaway_turn": "2026-01-01T13:00:00Z"}
    store.reset_thread_episode(entry)
    assert entry["failed_interventions"] == 0
    assert entry["cooldowns"] == {}

    entry["history"] = "bad"
    for i in range(25):
        store.append_history(entry, {"n": i}, limit=20)
    assert len(entry["history"]) == 20
    assert entry["history"][0]["n"] == 5

    host = store.get_host(st, "node-a")
    host["pressure_notify_state"] = "sent"
    assert store.get_host(st, "node-a")["pressure_notify_state"] == "sent"
    assert json.loads(json.dumps(st))["threads"]["env:t1"]["project"] == "example/repo"
