"""Tests for t3_watchdog.tripwires."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import watchdog_test_helpers  # noqa: F401
from t3_watchdog import config, store, tripwires


def _now() -> datetime:
    return datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _thread(
    tid: str,
    *,
    title: str = "Implement task",
    project: str = "example/service",
    runs: list[dict] | None = None,
    prs: list[dict] | None = None,
    items: int = 10,
    parent: str | None = None,
    rel: str | None = None,
    settled: bool = False,
    snoozed: str | None = None,
    recent: list[dict] | None = None,
    schema_degraded: bool = False,
) -> dict:
    return {
        "thread_key": f"env:{tid}",
        "environment_id": "env",
        "thread_id": tid,
        "title": title,
        "project": project,
        "project_path": "/home/user/code/service",
        "branch": "feat/x",
        "link": f"https://app.t3.codes/threads/env/{tid}",
        "created_at": "2026-01-01T08:00:00Z",
        "updated_at": "2026-01-01T11:55:00Z",
        "archived": False,
        "deleted": False,
        "settled": settled,
        "snoozed_until": snoozed,
        "parent_thread_id": parent,
        "relationship_to_parent": rel,
        "item_count": items,
        "runs": runs or [],
        "pull_requests": prs or [],
        "goal_messages": ["Ship feature"],
        "recent_messages": recent or [],
        "schema_degraded": schema_degraded,
    }


def test_first_sighting_does_not_reset_and_filters_apply():
    now = _now()
    cfg = config.default_config_copy()
    st = store.default_state()
    st["drivers"] = {"example/service": {"driver_thread_id": "drv-1"}}
    threads = [
        _thread("drv-1", title="Other"),
        _thread("drv-2", title="[Watchdog Driver] service"),
        _thread("rev-1", title="PR review: #12"),
        _thread("set-1", settled=True),
        _thread("snz-1", snoozed="2026-01-01T15:00:00Z"),
        _thread("orphan-sub", parent="missing", rel="subagent"),
        _thread("parent-1"),
        _thread("child-1", parent="parent-1", rel="subagent"),
        _thread(
            "healthy",
            prs=[
                {
                    "snapshot": {
                        "headSha": "sha1",
                        "state": "MERGED",
                        "mergedAt": "2026-01-01T11:00:00Z",
                    }
                }
            ],
        ),
    ]
    res = tripwires.evaluate_fleet(
        {"threads": threads, "capacity": {"ok": False}, "local_host_name": "local"},
        st,
        cfg,
        now,
    )
    assert res["eligible_runners"] == 3
    assert res["resets"] == []
    assert res["actions"] == []


def test_all_core_rules_and_host_pressure():
    now = _now()
    cfg = config.default_config_copy()
    cfg["allow_hard_interrupt"] = True
    st = store.default_state()

    t_runaway = _thread(
        "t-run",
        runs=[
            {"run_id": "r1", "status": "running", "started_at": "2026-01-01T11:00:00Z"}
        ],
    )
    t_parent = _thread("t-par", project="example/other")
    t_child = _thread(
        "t-sub",
        project="example/other",
        parent="t-par",
        rel="subagent",
        runs=[
            {
                "run_id": f"f{i}",
                "status": "failed",
                "requested_at": "2026-01-01T11:30:00Z",
                "completed_at": "2026-01-01T11:31:00Z",
                "error_text": "exit code 1",
            }
            for i in range(3)
        ],
    )
    t_spin = _thread("t-spin", project="example/spin", items=150)
    spin_entry = store.get_thread(st, "env:t-spin", "example/spin")
    spin_entry["last_progress_at"] = "2026-01-01T11:50:00Z"
    spin_entry["last_progress_items"] = 10
    t_queue = _thread(
        "t-q",
        project="example/q",
        runs=[
            {
                "run_id": f"q{i}",
                "status": "queued",
                "requested_at": "2026-01-01T11:50:00Z",
            }
            for i in range(3)
        ],
    )
    t_c1 = _thread(
        "t-c1",
        project="example/col",
        runs=[
            {"run_id": "c1", "status": "running", "started_at": "2026-01-01T11:55:00Z"}
        ],
        prs=[{"snapshot": {"mergeability": "CONFLICTING", "behindBy": 6}}],
    )
    t_c2 = _thread(
        "t-c2",
        project="example/col",
        runs=[
            {"run_id": "c2", "status": "running", "started_at": "2026-01-01T11:55:00Z"}
        ],
    )
    t_drift = _thread(
        "t-drift",
        project="example/drift",
        runs=[
            {
                "run_id": "d1",
                "status": "completed",
                "started_at": "2026-01-01T08:00:00Z",
                "completed_at": "2026-01-01T11:30:00Z",
            }
        ],
    )
    drift_entry = store.get_thread(st, "env:t-drift", "example/drift")
    drift_entry["last_progress_at"] = "2026-01-01T11:30:00Z"
    t_int = _thread(
        "t-int",
        project="example/int",
        runs=[
            {
                "run_id": "i1",
                "status": "interrupted",
                "requested_at": "2026-01-01T11:20:00Z",
                "completed_at": "2026-01-01T11:21:00Z",
            }
        ],
    )
    int_entry = store.get_thread(st, "env:t-int", "example/int")
    int_entry["pending_interrupt_followup_at"] = "2026-01-01T11:30:00Z"

    fleet = {
        "local_host_name": "example-host",
        "threads": [
            t_runaway,
            t_parent,
            t_child,
            t_spin,
            t_queue,
            t_c1,
            t_c2,
            t_drift,
            t_int,
        ],
        "capacity": {
            "ok": True,
            "nodes": [
                {
                    "host": "example-host",
                    "online": True,
                    "is_local": True,
                    "available": 2.0,
                    "pressure": {"memory": "severe"},
                    "jobs": [{"repo": "service", "cpu": 4, "ram": 8}],
                }
            ],
        },
    }
    res = tripwires.evaluate_fleet(fleet, st, cfg, now)
    by_tid = {a["thread_id"]: a for a in res["actions"]}
    assert by_tid["t-run"]["rule"] == "runaway_turn"
    assert by_tid["t-run"]["authorization"] == "interrupt_allowed"
    assert by_tid["t-sub"]["rule"] == "repeat_failure_loop"
    assert by_tid["t-sub"]["target_thread_id"] == "t-par"
    assert by_tid["t-sub"]["authorization"] == "queue_only"
    assert by_tid["t-spin"]["rule"] == "spinning_wheels"
    assert by_tid["t-q"]["rule"] == "queue_or_cancel_pileup"
    assert by_tid["t-c1"]["rule"] == "repo_collision"
    assert by_tid["t-c2"]["rule"] == "repo_collision"
    assert by_tid["t-drift"]["rule"] == "goal_drift_checkpoint"
    assert by_tid["t-int"]["rule"] == "interrupted_followup_missing"
    assert len(res["host_alerts"]) == 1
    assert "example-host" in res["host_alerts"][0]["message"]


def test_progress_reset_cooldown_and_escalation():
    now = _now()
    cfg = config.default_config_copy()
    st = store.default_state()
    entry = store.get_thread(st, "env:t1", "example/service")
    entry["last_progress_at"] = "2026-01-01T10:00:00Z"
    entry["last_pr_head_sha"] = "old"
    entry["failed_interventions"] = 2
    entry["active_episode_id"] = "ep-1"
    entry["cooldowns"] = {"runaway_turn": "2026-01-01T12:30:00Z"}

    # Progress via new PR head resets strikes and cooldowns.
    t_prog = _thread("t1", prs=[{"snapshot": {"headSha": "new"}}])
    res_prog = tripwires.evaluate_fleet(
        {"threads": [t_prog], "capacity": {"ok": False}}, st, cfg, now
    )
    assert res_prog["resets"] == ["env:t1"]
    assert entry["failed_interventions"] == 0
    assert entry["cooldowns"] == {}

    # Progress via PR merge.
    entry_m = store.get_thread(st, "env:tm", "example/service")
    entry_m["last_progress_at"] = "2026-01-01T10:00:00Z"
    entry_m["last_pr_merged_count"] = 0
    t_merged = _thread(
        "tm",
        prs=[{"snapshot": {"state": "MERGED", "mergedAt": "2026-01-01T11:50:00Z"}}],
    )
    assert tripwires.evaluate_fleet(
        {"threads": [t_merged], "capacity": {"ok": False}}, st, cfg, now
    )["resets"] == ["env:tm"]

    # Progress via completed run recovery.
    entry_r = store.get_thread(st, "env:tr", "example/service")
    entry_r["last_progress_at"] = "2026-01-01T10:00:00Z"
    entry_r["last_completed_run_id"] = "old-r"
    entry_r["active_episode_id"] = "ep-r"
    t_rec = _thread(
        "tr",
        runs=[
            {
                "run_id": "new-r",
                "status": "completed",
                "requested_at": "2026-01-01T11:50:00Z",
                "completed_at": "2026-01-01T11:55:00Z",
            }
        ],
    )
    assert tripwires.evaluate_fleet(
        {"threads": [t_rec], "capacity": {"ok": False}}, st, cfg, now
    )["resets"] == ["env:tr"]

    # Hard rule cooldown suppresses soft rules.
    entry_cd = store.get_thread(st, "env:tcd", "example/service")
    entry_cd["last_progress_at"] = "2026-01-01T11:00:00Z"
    entry_cd["cooldowns"] = {"runaway_turn": "2026-01-01T12:30:00Z"}
    t_cd = _thread(
        "tcd",
        runs=[
            {
                "run_id": "r1",
                "status": "queued",
                "requested_at": "2026-01-01T11:50:00Z",
            },
            {
                "run_id": "r2",
                "status": "queued",
                "requested_at": "2026-01-01T11:51:00Z",
            },
            {
                "run_id": "r3",
                "status": "queued",
                "requested_at": "2026-01-01T11:52:00Z",
            },
        ],
    )
    assert (
        tripwires.evaluate_fleet(
            {"threads": [t_cd], "capacity": {"ok": False}}, st, cfg, now
        )["actions"]
        == []
    )

    # 2 strikes without progress escalates once and retries while pending.
    t_fail = _thread(
        "t2",
        runs=[
            {"run_id": "r1", "status": "running", "started_at": "2026-01-01T10:00:00Z"}
        ],
    )
    e2 = store.get_thread(st, "env:t2", "example/service")
    e2["last_progress_at"] = "2026-01-01T10:00:00Z"
    e2["failed_interventions"] = 2
    e2["active_episode_id"] = "ep-2"
    res_esc = tripwires.evaluate_fleet(
        {"threads": [t_fail], "capacity": {"ok": False}}, st, cfg, now
    )
    assert len(res_esc["escalations"]) == 1
    assert e2["escalation_state"] == "pending"
    res_wait = tripwires.evaluate_fleet(
        {"threads": [t_fail], "capacity": {"ok": False}},
        st,
        cfg,
        now + timedelta(minutes=2),
    )
    assert res_wait["escalations"] == []
    res_retry = tripwires.evaluate_fleet(
        {"threads": [t_fail], "capacity": {"ok": False}},
        st,
        cfg,
        now + timedelta(minutes=11),
    )
    assert len(res_retry["escalations"]) == 1
    e2["escalation_state"] = "sent"
    res_sent = tripwires.evaluate_fleet(
        {"threads": [t_fail], "capacity": {"ok": False}},
        st,
        cfg,
        now + timedelta(minutes=30),
    )
    assert res_sent["escalations"] == []


def test_tripwire_edge_cases_messages_and_host_cooldowns():
    now = _now()
    cfg = config.default_config_copy()
    st = store.default_state()

    # Post-interrupt activity clears pending_interrupt_followup_at.
    t_clear = _thread(
        "t-clr",
        runs=[
            {
                "run_id": "r1",
                "status": "completed",
                "requested_at": "2026-01-01T11:45:00Z",
                "completed_at": "2026-01-01T11:46:00Z",
            }
        ],
    )
    e_clr = store.get_thread(st, "env:t-clr", "example/service")
    e_clr["pending_interrupt_followup_at"] = "2026-01-01T11:30:00Z"
    assert (
        tripwires.evaluate_fleet(
            {"threads": [t_clear], "capacity": {"ok": False}}, st, cfg, now
        )["actions"]
        == []
    )
    assert e_clr["pending_interrupt_followup_at"] is None

    # Expired pending_interrupt_followup_at clears without firing.
    t_exp = _thread("t-exp")
    e_exp = store.get_thread(st, "env:t-exp", "example/service")
    e_exp["pending_interrupt_followup_at"] = "2026-01-01T09:00:00Z"
    tripwires.evaluate_fleet(
        {"threads": [t_exp], "capacity": {"ok": False}}, st, cfg, now
    )
    assert e_exp["pending_interrupt_followup_at"] is None

    # Failure signature falls back to recent error message text.
    t_sig = _thread(
        "t-sig",
        runs=[
            {
                "run_id": f"f{i}",
                "status": "failed",
                "requested_at": "2026-01-01T11:30:00Z",
                "completed_at": "2026-01-01T11:31:00Z",
            }
            for i in range(3)
        ],
        recent=[
            {
                "role": "assistant",
                "created_at": "2026-01-01T11:31:00Z",
                "text": "Error: boom",
            }
        ],
    )
    res_sig = tripwires.evaluate_fleet(
        {"threads": [t_sig], "capacity": {"ok": False}}, st, cfg, now
    )
    assert res_sig["actions"][0]["rule"] == "repeat_failure_loop"

    # Host pressure cooldown & retry backoff suppress duplicate notices.
    h = store.get_host(st, "node-cd")
    h["pressure_cooldown_until"] = "2026-01-01T12:30:00Z"
    h2 = store.get_host(st, "node-rt")
    h2["pressure_notify_state"] = "pending"
    h2["pressure_retry_after"] = "2026-01-01T12:30:00Z"
    alerts, local_pressured = tripwires.evaluate_host_pressure(
        {
            "ok": True,
            "nodes": [
                {"host": "node-off", "online": False, "pressure": {"cpu": "severe"}},
                {"host": "node-cd", "online": True, "pressure": {"cpu": "severe"}},
                {"host": "node-rt", "online": True, "pressure": {"cpu": "severe"}},
            ],
        },
        state=st,
        settings=cfg,
        now=now,
    )
    assert alerts == []
    assert local_pressured is False


def test_review_fixes_for_resets_drift_commits_signatures_and_interrupts():
    now = _now()
    cfg = config.default_config_copy()
    st = store.default_state()

    # F7: Opening the first PR clears prior strikes/escalation.
    e_pr = store.get_thread(st, "env:t-pr1", "example/service")
    e_pr["last_progress_at"] = "2026-01-01T10:00:00Z"
    e_pr["last_pr_head_sha"] = None
    e_pr["failed_interventions"] = 2
    e_pr["active_episode_id"] = "ep-pr1"
    t_pr1 = _thread("t-pr1", prs=[{"snapshot": {"headSha": "first-sha"}}])
    res_pr1 = tripwires.evaluate_fleet(
        {"threads": [t_pr1], "capacity": {"ok": False}}, st, cfg, now
    )
    assert res_pr1["resets"] == ["env:t-pr1"]
    assert e_pr["failed_interventions"] == 0

    # F8: First completed run clears an escalated failure loop.
    e_rec = store.get_thread(st, "env:t-rec1", "example/service")
    e_rec["last_progress_at"] = "2026-01-01T10:00:00Z"
    e_rec["last_completed_run_id"] = None
    e_rec["escalated_episode_id"] = "ep-rec1"
    e_rec["escalation_state"] = "sent"
    t_rec1 = _thread(
        "t-rec1",
        runs=[
            {
                "run_id": "r-first-ok",
                "status": "completed",
                "requested_at": "2026-01-01T11:40:00Z",
                "completed_at": "2026-01-01T11:45:00Z",
            }
        ],
    )
    res_rec1 = tripwires.evaluate_fleet(
        {"threads": [t_rec1], "capacity": {"ok": False}}, st, cfg, now
    )
    assert res_rec1["resets"] == ["env:t-rec1"]
    assert e_rec["escalated_episode_id"] is None

    # F9: Recent git commit suppresses runaway_turn and resets prior episode on SHA change.
    t_cmt = _thread(
        "t-cmt",
        runs=[
            {"run_id": "r1", "status": "running", "started_at": "2026-01-01T10:00:00Z"}
        ],
    )
    t_cmt["head_commit_sha"] = "abc999"
    t_cmt["head_commit_at"] = "2026-01-01T11:40:00Z"
    e_cmt = store.get_thread(st, "env:t-cmt", "example/service")
    e_cmt["last_progress_at"] = "2026-01-01T10:00:00Z"
    e_cmt["last_commit_sha"] = "abc000"
    e_cmt["failed_interventions"] = 1
    res_cmt = tripwires.evaluate_fleet(
        {"threads": [t_cmt], "capacity": {"ok": False}}, st, cfg, now
    )
    assert res_cmt["resets"] == ["env:t-cmt"]
    assert res_cmt["actions"] == []

    # F10: Open PR updates do NOT reset goal_drift_checkpoint anchor.
    t_drift = _thread(
        "t-drift2",
        runs=[
            {
                "run_id": "d1",
                "status": "completed",
                "started_at": "2026-01-01T08:00:00Z",
                "completed_at": "2026-01-01T11:30:00Z",
            }
        ],
        prs=[
            {"snapshot": {"state": "MERGED", "mergedAt": "2026-01-01T08:00:00Z"}},
            {"snapshot": {"state": "OPEN", "updatedAt": "2026-01-01T11:50:00Z"}},
        ],
    )
    e_drift = store.get_thread(st, "env:t-drift2", "example/service")
    e_drift["last_progress_at"] = "2026-01-01T11:50:00Z"
    res_drift = tripwires.evaluate_fleet(
        {"threads": [t_drift], "capacity": {"ok": False}}, st, cfg, now
    )
    assert any(a["rule"] == "goal_drift_checkpoint" for a in res_drift["actions"])

    # F11: interrupted_followup_missing bypasses hard-rule cooldown.
    t_int = _thread(
        "t-int2",
        runs=[
            {
                "run_id": "i1",
                "status": "interrupted",
                "requested_at": "2026-01-01T11:50:00Z",
                "completed_at": "2026-01-01T11:51:00Z",
            }
        ],
    )
    e_int = store.get_thread(st, "env:t-int2", "example/service")
    e_int["pending_interrupt_followup_at"] = "2026-01-01T11:50:00Z"
    e_int["cooldowns"] = {"runaway_turn": "2026-01-01T12:30:00Z"}
    res_int = tripwires.evaluate_fleet(
        {"threads": [t_int], "capacity": {"ok": False}}, st, cfg, now
    )
    assert [a["rule"] for a in res_int["actions"]] == ["interrupted_followup_missing"]

    # F27 & F12: Same per-run error across alternating turns triggers even on first sighting.
    t_alt = _thread(
        "t-alt",
        runs=[
            {
                "run_id": "f1",
                "status": "failed",
                "completed_at": "2026-01-01T11:20:00Z",
                "error_text": "disk full",
            },
            {
                "run_id": "ok1",
                "status": "completed",
                "completed_at": "2026-01-01T11:25:00Z",
            },
            {
                "run_id": "f2",
                "status": "failed",
                "completed_at": "2026-01-01T11:30:00Z",
                "error_text": "disk full",
            },
            {
                "run_id": "ok2",
                "status": "completed",
                "completed_at": "2026-01-01T11:35:00Z",
            },
            {
                "run_id": "f3",
                "status": "failed",
                "completed_at": "2026-01-01T11:40:00Z",
                "error_text": "disk full",
            },
        ],
    )
    res_alt = tripwires.evaluate_fleet(
        {"threads": [t_alt], "capacity": {"ok": False}}, st, cfg, now
    )
    assert any(a["rule"] == "repeat_failure_loop" for a in res_alt["actions"])

    # F2: Alternating failed runs WITHOUT per-run error_text do NOT group together.
    t_noerr = _thread(
        "t-noerr",
        runs=[
            {
                "run_id": "f1",
                "status": "failed",
                "completed_at": "2026-01-01T11:20:00Z",
            },
            {
                "run_id": "ok1",
                "status": "completed",
                "completed_at": "2026-01-01T11:25:00Z",
            },
            {
                "run_id": "f2",
                "status": "failed",
                "completed_at": "2026-01-01T11:30:00Z",
            },
            {
                "run_id": "ok2",
                "status": "completed",
                "completed_at": "2026-01-01T11:35:00Z",
            },
            {
                "run_id": "f3",
                "status": "failed",
                "completed_at": "2026-01-01T11:40:00Z",
            },
        ],
        recent=[
            {
                "role": "assistant",
                "created_at": "2026-01-01T11:40:00Z",
                "text": "Error: unrelated",
            }
        ],
    )
    res_noerr = tripwires.evaluate_fleet(
        {"threads": [t_noerr], "capacity": {"ok": False}}, st, cfg, now
    )
    assert not any(a["rule"] == "repeat_failure_loop" for a in res_noerr["actions"])

    # F4: First sweep does NOT count failures older than observed PR/commit progress.
    t_old_fail = _thread(
        "t-oldf",
        runs=[
            {
                "run_id": "of0",
                "status": "failed",
                "completed_at": "2026-01-01T11:10:00Z",
                "error_text": "boom",
            },
            {
                "run_id": "ok0",
                "status": "completed",
                "completed_at": "2026-01-01T11:15:00Z",
            },
            {
                "run_id": "of1",
                "status": "failed",
                "completed_at": "2026-01-01T11:20:00Z",
                "error_text": "boom",
            },
            {
                "run_id": "ok1",
                "status": "completed",
                "completed_at": "2026-01-01T11:25:00Z",
            },
            {
                "run_id": "of2",
                "status": "failed",
                "completed_at": "2026-01-01T11:30:00Z",
                "error_text": "boom",
            },
        ],
    )
    t_old_fail["head_commit_sha"] = "fresh-sha"
    t_old_fail["head_commit_at"] = "2026-01-01T11:50:00Z"
    res_oldf = tripwires.evaluate_fleet(
        {"threads": [t_old_fail], "capacity": {"ok": False}}, st, cfg, now
    )
    assert not any(a["rule"] == "repeat_failure_loop" for a in res_oldf["actions"])

    # F5: Deferred first-sweep alternating failures still fire on the next sweep inside window.
    t_defer = _thread(
        "t-def",
        runs=[
            {
                "run_id": "d1",
                "status": "failed",
                "completed_at": "2026-01-01T11:20:00Z",
                "error_text": "oom",
            },
            {
                "run_id": "ok1",
                "status": "completed",
                "completed_at": "2026-01-01T11:25:00Z",
            },
            {
                "run_id": "d2",
                "status": "failed",
                "completed_at": "2026-01-01T11:30:00Z",
                "error_text": "oom",
            },
            {
                "run_id": "ok2",
                "status": "completed",
                "completed_at": "2026-01-01T11:35:00Z",
            },
            {
                "run_id": "d3",
                "status": "failed",
                "completed_at": "2026-01-01T11:40:00Z",
                "error_text": "oom",
            },
        ],
    )
    res_d1 = tripwires.evaluate_fleet(
        {"threads": [t_defer], "capacity": {"ok": False}}, st, cfg, now
    )
    assert any(a["rule"] == "repeat_failure_loop" for a in res_d1["actions"])
    res_d2 = tripwires.evaluate_fleet(
        {"threads": [t_defer], "capacity": {"ok": False}},
        st,
        cfg,
        now + timedelta(minutes=5),
    )
    assert any(a["rule"] == "repeat_failure_loop" for a in res_d2["actions"])

    # F3: local_host_pressured stays True even while alert is in cooldown.
    hl = store.get_host(st, "local-host")
    hl["pressure_cooldown_until"] = "2026-01-01T12:30:00Z"
    alerts_cd, pressured_cd = tripwires.evaluate_host_pressure(
        {
            "ok": True,
            "nodes": [
                {
                    "host": "local-host",
                    "online": True,
                    "is_local": True,
                    "available": 1.0,
                }
            ],
        },
        state=st,
        settings=cfg,
        now=now,
    )
    assert alerts_cd == []
    assert pressured_cd is True
