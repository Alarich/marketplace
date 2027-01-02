"""Tests for t3_watchdog.engine (scan, dispatch, reconciliation, reporting)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import watchdog_test_helpers  # noqa: F401
from t3_watchdog import config, engine, store, t3_cli


class FakeCLI:
    def __init__(self) -> None:
        self.threads: list[dict] = []
        self.shown: dict[str, dict] = {}
        self.started: list[tuple] = []
        self.sent: list[tuple[str, str]] = []
        self.configured: list[tuple] = []
        self.start_exc: Exception | None = None
        self.send_exc: Exception | None = None
        self.show_exc: Exception | None = None
        self.list_exc: Exception | None = None

    def list_threads(
        self, project_path: str, timeout: int = 30, t3_bin=None, t3_home=None
    ):
        if self.list_exc:
            raise self.list_exc
        return list(self.threads)

    def show_thread(
        self,
        thread_id: str,
        messages: int = 20,
        timeout: int = 30,
        t3_bin=None,
        t3_home=None,
    ):
        if self.show_exc:
            raise self.show_exc
        return self.shown.get(thread_id, {"thread": {"status": "idle"}, "messages": []})

    def configure_thread(
        self,
        thread_id: str,
        provider: str,
        model: str,
        options=None,
        timeout: int = 30,
        t3_bin=None,
        t3_home=None,
    ):
        self.configured.append((thread_id, provider, model, list(options or [])))
        return {"ok": True}

    def start_driver_thread(
        self,
        project_path: str,
        title: str,
        message: str,
        *,
        provider: str,
        model: str,
        options=None,
        timeout: int = 45,
        t3_bin=None,
        t3_home=None,
    ):
        if self.start_exc:
            raise self.start_exc
        self.started.append(
            (project_path, title, message, provider, model, list(options or []))
        )
        return {"threadId": "drv-new"}

    def send_message(
        self,
        thread_id: str,
        message: str,
        timeout: int = 45,
        t3_bin=None,
        t3_home=None,
    ):
        if self.send_exc:
            raise self.send_exc
        self.sent.append((thread_id, message))
        return {"ok": True}

    @staticmethod
    def is_busy(shown: dict) -> bool:
        return t3_cli.is_busy(shown)


def _sample_action(
    inc: str = "inc-1",
    proj: str = "example/service",
    severity: str = "hard",
    thread_key: str = "env:t1",
) -> dict:
    tid = thread_key.split(":", 1)[-1]
    short = proj.rsplit("/", 1)[-1]
    return {
        "incident_id": inc,
        "episode_id": "ep-1",
        "rule": "runaway_turn",
        "severity": severity,
        "thread_key": thread_key,
        "environment_id": "env",
        "thread_id": tid,
        "target_thread_id": tid,
        "is_delegated_child": False,
        "project": proj,
        "project_path": f"/home/user/code/{short}",
        "authorization": "queue_only",
        "title": "Runner",
        "link": f"https://app.t3.codes/threads/env/{tid}",
        "metrics": "active 50m",
        "attempt": 1,
        "packet": f"WATCHDOG-INCIDENT: {inc}\n\n## Tripwire Packet\n",
    }


def _now() -> datetime:
    return datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def test_dry_run_makes_zero_writes_and_live_scan_writes_checkpoint(tmp_path):
    cfg = config.default_config_copy()
    cfg["logging"]["enabled"] = True
    fleet = {
        "local_host_name": "local",
        "host_status": {"local": "ok"},
        "degraded_hosts": [],
        "threads": [],
        "capacity": {"ok": False},
        "quota": {"ok": False, "providers": {}},
    }
    data_dir = tmp_path / "data"
    dry = engine.run_scan(
        cfg=cfg, data_dir=data_dir, dry_run=True, fleet=fleet, now=_now()
    )
    assert dry["mode"] == "dry"
    assert not (data_dir / "watchdog-state.json").exists()
    assert "no sweep data yet" in engine.format_report(data_dir)
    assert (
        json.loads(engine.format_report(data_dir, as_json=True))["status"] == "no_data"
    )

    dry_disp = engine.run_dispatch(
        {
            "actions": [_sample_action()],
            "host_alerts": [{"host": "h1", "message": "low"}],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        dry_run=True,
        now=_now(),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert dry_disp["launched"] == ["example/service"]
    assert dry_disp["notified"] == ["would_notify:host_pressure:h1"]
    assert not (data_dir / "watchdog-state.json").exists()

    live = engine.run_scan(
        cfg=cfg, data_dir=data_dir, dry_run=False, fleet=fleet, now=_now()
    )
    assert live["mode"] == "live"
    assert (data_dir / "watchdog-state.json").is_file()
    assert (data_dir / "logs" / "watchdog.log").is_file()
    rep = engine.format_report(data_dir)
    assert "last_sweep:" in rep
    assert json.loads(engine.format_report(data_dir, as_json=True))["status"] == "ok"


def test_dispatch_launch_reuse_configure_caps_and_quota_fallback(tmp_path):
    cfg = config.default_config_copy()
    cfg["driver"]["primary_provider"] = "p1"
    cfg["driver"]["primary_model"] = "m1"
    cfg["driver"]["fallback_provider"] = "p2"
    cfg["driver"]["fallback_model"] = "m2"
    cfg["driver"]["fallback_options"] = ["effort=low"]
    cfg["max_drivers_per_sweep"] = 1
    cfg["max_wakes_per_day"] = 2
    data_dir = tmp_path / "data"
    cli = FakeCLI()
    notices: list[str] = []

    def ok_notify(text, **kwargs):
        notices.append(text)
        return True, "ok"

    out1 = engine.run_dispatch(
        {
            "actions": [
                _sample_action("inc-1", thread_key="env:t1"),
                _sample_action(
                    "inc-cap",
                    proj="example/other",
                    severity="soft",
                    thread_key="env:t2",
                ),
            ],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=ok_notify,
        quota_reader=lambda t3_bin=None, t3_home=None: {
            "ok": True,
            "providers": {"p1": {"min_remaining_pct": 50}},
        },
    )
    assert out1["launched"] == ["example/service"]
    assert out1["deferred"] == ["inc-cap"]
    assert "Watchdog Driver Operating Rules" in cli.started[0][2]

    # Busy Driver defers provider switch.
    cli.shown["drv-new"] = {"thread": {"status": "running"}, "messages": []}
    out_busy = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-2", thread_key="env:t2")],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=ok_notify,
        quota_reader=lambda t3_bin=None, t3_home=None: {
            "ok": True,
            "providers": {
                "p1": {"min_remaining_pct": 1},
                "p2": {"min_remaining_pct": 40},
            },
        },
    )
    assert out_busy["deferred"] == ["inc-2"]
    assert cli.configured == []

    # Idle Driver switches via configure_thread and wakes with incremental packet.
    cli.shown["drv-new"] = {"thread": {"status": "idle"}, "messages": []}
    out_sw = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-3", thread_key="env:t3")],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=ok_notify,
        quota_reader=lambda t3_bin=None, t3_home=None: {
            "ok": True,
            "providers": {
                "p1": {"min_remaining_pct": 1},
                "p2": {"min_remaining_pct": 40},
            },
        },
    )
    assert out_sw["configured"] == ["example/service"]
    assert out_sw["woken"] == ["inc-3"]
    assert cli.configured[0] == ("drv-new", "p2", "m2", ["effort=low"])

    # Daily cap hit notifies once and defers.
    out_day = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-day", thread_key="env:t4")],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=ok_notify,
        quota_reader=lambda t3_bin=None, t3_home=None: {
            "ok": True,
            "providers": {"p2": {"min_remaining_pct": 40}},
        },
    )
    assert out_day["deferred"] == ["inc-day"]
    assert "daily_cap" in out_day["notified"]

    # Both quotas exhausted notifies once and defers.
    out_q = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-4", thread_key="env:t5")],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=ok_notify,
        quota_reader=lambda t3_bin=None, t3_home=None: {
            "ok": True,
            "providers": {
                "p1": {"min_remaining_pct": 1},
                "p2": {"min_remaining_pct": 1},
            },
        },
    )
    assert out_q["deferred"] == ["inc-4"]
    assert "quota_exhausted" in out_q["notified"]


def test_reconcile_pending_launch_wake_absent_and_unsure_escalation(tmp_path):
    cfg = config.default_config_copy()
    cfg["unsure_escalation_minutes"] = 10
    data_dir = tmp_path / "data"
    cli = FakeCLI()
    cli.start_exc = t3_cli.Unsure("timeout")
    out1 = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-1")],
            "host_alerts": [{"host": "h1", "message": "low"}],
            "escalations": [
                {
                    "thread_key": "env:t1",
                    "episode_id": "ep-1",
                    "project": "example/service",
                    "driver_thread_id": "",
                    "message": "esc",
                }
            ],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (False, "down"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert out1["deferred"] == ["inc-1"]
    assert "host_pressure:h1" in out1["notify_failed"]
    assert "escalation:env:t1" in out1["notify_failed"]

    # Reconcile pending launch by adopting matching thread from thread list.
    cli.start_exc = None
    cli.threads = [
        {
            "threadId": "drv-adopted",
            "title": "[Watchdog Driver] service",
            "createdAt": "2026-01-01T12:00:00Z",
        }
    ]
    cli.send_exc = t3_cli.Unsure("send timeout")
    out2 = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-2", thread_key="env:t2")],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now() + timedelta(minutes=1),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert "adopted launch example/service:drv-adopted" in out2["reconciled"]
    assert out2["deferred"] == ["inc-2"]

    # Unverifiable wake beyond unsure_escalation_minutes notifies once.
    cli.shown["drv-adopted"] = {
        "thread": {"status": "running", "updatedAt": "2026-01-01T12:15:00Z"},
        "messages": [],
    }
    out_unsure = engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now() + timedelta(minutes=15),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert "unsure_wake:inc-2" in out_unsure["notified"]

    # Reconcile pending wake by finding WATCHDOG-INCIDENT marker in show_thread.
    cli.send_exc = None
    cli.shown["drv-adopted"] = {
        "thread": {"status": "idle", "updatedAt": "2026-01-01T12:01:05Z"},
        "messages": [
            {
                "text": "WATCHDOG-INCIDENT: inc-2\nbody",
                "createdAt": "2026-01-01T12:01:00Z",
            }
        ],
    }
    out3 = engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now() + timedelta(minutes=16),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert "confirmed wake inc-2" in out3["reconciled"]
    st = store.load(data_dir)
    assert st["threads"]["env:t2"]["failed_interventions"] == 1

    # Confirmed-absent wake clears pending_wake.
    with store.lock(data_dir):
        st2 = store.load(data_dir)
        st2["drivers"]["example/service"]["pending_wake"] = {
            "incident_id": "inc-ghost",
            "driver_thread_id": "drv-adopted",
            "requested_at": "2026-01-01T12:15:00Z",
            "notified": False,
        }
        store.save(st2, data_dir)
    cli.shown["drv-adopted"] = {
        "thread": {"status": "idle", "updatedAt": "2026-01-01T12:01:05Z"},
        "messages": [],
    }
    out4 = engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now() + timedelta(minutes=17),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert "confirmed absent wake inc-ghost" in out4["reconciled"]


def test_dispatch_adopt_existing_missing_launch_and_errors(tmp_path):
    cfg = config.default_config_copy()
    cfg["unsure_escalation_minutes"] = 5
    data_dir = tmp_path / "data"
    cli = FakeCLI()

    # Adopt existing unrecorded Driver thread.
    cli.threads = [{"threadId": "drv-exist", "title": "[Watchdog Driver] service"}]
    out_adopt = engine.run_dispatch(
        {"actions": [_sample_action("inc-ad")], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert out_adopt["woken"] == ["inc-ad"]
    assert any("adopted existing driver" in r for r in out_adopt["reconciled"])

    # Pending launch confirmed absent past unsure_escalation_minutes notifies and clears.
    with store.lock(data_dir):
        st = store.load(data_dir)
        st["drivers"]["example/other"] = {
            "driver_thread_id": None,
            "project_path": "/p",
            "title": "[Watchdog Driver] other",
            "pending_launch": {
                "requested_at": "2026-01-01T11:40:00Z",
                "title": "[Watchdog Driver] other",
                "project_path": "/p",
                "notified": False,
            },
        }
        store.save(st, data_dir)
    cli.threads = []
    out_clear = engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert "cleared missing launch example/other" in out_clear["reconciled"]
    assert "unsure_launch:example/other" in out_clear["notified"]

    # Launch refused records failed state and skips cleanly.
    cli.start_exc = t3_cli.Refused("denied")
    out_ref = engine.run_dispatch(
        {
            "actions": [
                _sample_action("inc-ref", proj="example/ref", thread_key="env:tref")
            ],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert out_ref["skipped"] == ["inc-ref:launch_refused"]

    # Empty project_path skips cleanly.
    act_no_path = _sample_action("inc-np", proj="example/np", thread_key="env:tnp")
    act_no_path["project_path"] = ""
    out_np = engine.run_dispatch(
        {"actions": [act_no_path], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert out_np["skipped"] == ["inc-np:missing_project_path"]

    # Existing Driver disappears on send_message -> self-heals via relaunch.
    cli.start_exc = None
    cli.send_exc = t3_cli.Gone("gone")
    out_heal = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-heal", thread_key="env:theal")],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert out_heal["launched"] == ["example/service"]

    # Report on state file without last_sweep reports no sweep data yet.
    empty_dir = tmp_path / "empty-state"
    store.save(store.default_state(), empty_dir)
    assert "no sweep data yet" in engine.format_report(empty_dir)
    assert (
        json.loads(engine.format_report(empty_dir, as_json=True))["status"] == "no_data"
    )

    # last_sweep_epoch rejects invalid/corrupt/future checkpoints.
    bad_file = tmp_path / "bad-state"
    bad_file.mkdir()
    (bad_file / "watchdog-state.json").write_text("{bad", encoding="utf-8")
    assert engine.last_sweep_epoch(bad_file / "watchdog-state.json", 1000)[0] is None
    (bad_file / "watchdog-state.json").write_text(
        json.dumps({"last_sweep": "nope"}), encoding="utf-8"
    )
    assert engine.last_sweep_epoch(bad_file / "watchdog-state.json", 1000)[0] is None
    (bad_file / "watchdog-state.json").write_text(
        json.dumps({"last_sweep": {"at": "2099-01-01T00:00:00Z", "grace_minutes": 10}}),
        encoding="utf-8",
    )
    assert engine.last_sweep_epoch(bad_file / "watchdog-state.json", 1000)[0] is None

    # Non-marker watchdog check returns healthy/unhealthy cleanly.
    ok_f, _ = engine.check_watchdog(bad_file, 1000, grace_minutes=15)
    assert ok_f is False
    ok_t, _ = engine.check_watchdog(data_dir, 1000, grace_minutes=15)
    assert ok_t is False


def test_review_fixes_pressure_dedupe_adoption_recovery_and_report(tmp_path):
    cfg = config.default_config_copy()
    cfg["driver"]["primary_provider"] = "p1"
    cfg["driver"]["primary_model"] = "m1"
    cfg["driver"]["fallback_provider"] = "p2"
    cfg["driver"]["fallback_model"] = "m2"
    cfg["unsure_escalation_minutes"] = 5
    data_dir = tmp_path / "data"
    cli = FakeCLI()
    quota_calls: list[int] = []

    def count_quota(t3_bin=None, t3_home=None):
        quota_calls.append(1)
        return {
            "ok": True,
            "providers": {
                "p1": {"min_remaining_pct": 1},
                "p2": {"min_remaining_pct": 80},
            },
        }

    # F23: Quiet live dispatch does not invoke quota_reader.
    engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=count_quota,
    )
    assert quota_calls == []

    # F3: local_host_pressured defers Driver wakes in both dry and live modes.
    out_p = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-p")],
            "host_alerts": [{"host": "local", "message": "low RAM"}],
            "local_host_pressured": True,
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=count_quota,
    )
    assert out_p["deferred"] == ["inc-p"]
    assert out_p["launched"] == []
    assert quota_calls == []

    # F22: Dry run predicts one launch and one wake for two sibling runners.
    out_dry_sib = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-s1"), _sample_action("inc-s2")],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        dry_run=True,
        now=_now(),
        cli=cli,
        quota_reader=count_quota,
    )
    assert out_dry_sib["launched"] == ["example/service"]
    assert out_dry_sib["woken"] == ["inc-s2"]

    # F24: Adopting existing Driver switches idle Driver to fallback provider.
    cli.threads = [
        {
            "threadId": "drv-old",
            "title": "[Watchdog Driver] service",
            "providerInstanceId": "p1",
            "model": "m1",
        }
    ]
    out_adopt = engine.run_dispatch(
        {"actions": [_sample_action("inc-ad")], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=count_quota,
    )
    assert out_adopt["configured"] == ["example/service"]
    assert out_adopt["woken"] == ["inc-ad"]

    # F4: Replaying already-delivered or already-escalated incident is skipped under lock.
    out_dup = engine.run_dispatch(
        {"actions": [_sample_action("inc-ad")], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=count_quota,
    )
    assert out_dup["skipped"] == ["inc-ad:already_delivered"]
    with store.lock(data_dir):
        st = store.load(data_dir)
        e_esc = store.get_thread(st, "env:tesc", "example/service")
        e_esc["escalated_episode_id"] = "ep-1"
        e_esc["escalation_state"] = "sent"
        store.save(st, data_dir)
    out_esc = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-esc", thread_key="env:tesc")],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=count_quota,
    )
    assert out_esc["skipped"] == ["inc-esc:already_escalated"]

    # F1: Driver registered under short name migrates to canonical slug by project_path.
    with store.lock(data_dir):
        st = store.load(data_dir)
        st["drivers"] = {
            "service": {
                "driver_thread_id": "drv-short",
                "project_path": "/home/user/code/service",
                "provider": "p2",
                "model": "m2",
                "options": [],
            }
        }
        store.save(st, data_dir)
    act_mig = _sample_action("inc-mig", thread_key="env:tmig")
    out_mig = engine.run_dispatch(
        {"actions": [act_mig], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now() + timedelta(hours=1),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=count_quota,
    )
    assert out_mig["woken"] == ["inc-mig"]
    assert "example/service" in store.load(data_dir)["drivers"]
    assert "service" not in store.load(data_dir)["drivers"]

    # F5: Server outage (Unavailable) on send_message defers cleanly without crashing.
    cli.send_exc = t3_cli.Unavailable("offline")
    out_off = engine.run_dispatch(
        {
            "actions": [_sample_action("inc-off", thread_key="env:toff")],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now() + timedelta(hours=2),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=count_quota,
    )
    assert out_off["deferred"] == ["inc-off"]
    cli.send_exc = None

    # F2: show_thread raising Gone during pending_wake retires the Driver cleanly.
    with store.lock(data_dir):
        st = store.load(data_dir)
        st["drivers"]["example/service"]["pending_wake"] = {
            "incident_id": "inc-gone",
            "driver_thread_id": "drv-short",
            "requested_at": "2026-01-01T12:00:00Z",
        }
        store.save(st, data_dir)
    cli.show_exc = t3_cli.Gone("not found")
    out_gone = engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now() + timedelta(hours=2),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=count_quota,
    )
    assert "retired missing driver example/service:drv-short" in out_gone["reconciled"]
    cli.show_exc = None

    # F19: Unverifiable pending_launch alerts past unsure_escalation_minutes.
    with store.lock(data_dir):
        st = store.load(data_dir)
        st["drivers"]["example/out"] = {
            "driver_thread_id": None,
            "project_path": "/p",
            "title": "[Watchdog Driver] out",
            "pending_launch": {
                "requested_at": "2026-01-01T11:40:00Z",
                "title": "[Watchdog Driver] out",
                "project_path": "/p",
                "notified": False,
                "action": _sample_action("inc-out", proj="example/out"),
            },
        }
        store.save(st, data_dir)
    cli.list_exc = t3_cli.Unavailable("down")
    out_ul_fail = engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (False, "down"),
        quota_reader=count_quota,
    )
    assert "unsure_launch:example/out" in out_ul_fail["notify_failed"]
    out_ul = engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now() + timedelta(minutes=11),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=count_quota,
    )
    assert "unsure_launch:example/out" in out_ul["notified"]
    cli.list_exc = None

    # F6, F20, F21: Adopted launch charges daily wakes & skips restoring strike if runner progressed.
    with store.lock(data_dir):
        st = store.load(data_dir)
        st["daily_counts"] = {"day": store.local_day(_now()), "wakes": 0}
        e = store.get_thread(st, "env:t1", "example/out")
        e["last_progress_at"] = "2026-01-01T12:05:00Z"
        e["failed_interventions"] = 0
        store.save(st, data_dir)
    cli.threads = [
        {
            "threadId": "drv-out-1",
            "title": "[Watchdog Driver] out",
            "createdAt": "2026-01-01T11:40:00Z",
        }
    ]
    engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now() + timedelta(minutes=10),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=count_quota,
    )
    st_after = store.load(data_dir)
    assert st_after["daily_counts"]["wakes"] == 1
    assert st_after["threads"]["env:t1"]["failed_interventions"] == 0

    # F25: Report shows 0 daily wakes when stored day is yesterday.
    with store.lock(data_dir):
        st = store.load(data_dir)
        store.record_sweep(
            st,
            checked_at="2026-01-01T00:00:00Z",
            hosts={"local": "ok"},
            eligible_runners=0,
            actions_emitted=0,
            grace_minutes=20,
        )
        st["daily_counts"] = {"day": "1999-12-31", "wakes": 7}
        store.save(st, data_dir)
    assert json.loads(engine.format_report(data_dir, as_json=True))["daily_wakes"] == 0


def test_incremental_review_fixes_fallback_dryrun_blocked_and_timestamps(tmp_path):
    cfg = config.default_config_copy()
    cfg["fallback_project"] = "/home/user/fallback"
    data_dir = tmp_path / "data"
    cli = FakeCLI()

    # F1: Two remote repos sharing fallback_project do NOT steal each other's Driver.
    with store.lock(data_dir):
        st = store.load(data_dir)
        st["drivers"] = {
            "repo-a": {
                "driver_thread_id": "drv-a",
                "project_path": "/home/user/fallback",
                "provider": "default",
                "model": "default",
                "options": [],
            }
        }
        store.save(st, data_dir)
    act_b = _sample_action("inc-fb", proj="org/repo-b", thread_key="env:tb")
    act_b["project_path"] = "/home/user/fallback"
    out_fb = engine.run_dispatch(
        {"actions": [act_b], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert out_fb["launched"] == ["org/repo-b"]
    assert "repo-a" in store.load(data_dir)["drivers"]

    # F10: Dry run predicts reuse of a legacy Driver matched by checkout path.
    with store.lock(data_dir):
        st = store.load(data_dir)
        st["drivers"]["widget"] = {
            "driver_thread_id": "drv-w",
            "project_path": "/home/user/code/widget",
            "provider": "default",
            "model": "default",
            "options": [],
        }
        store.save(st, data_dir)
    act_w = _sample_action("inc-w", proj="example/widget", thread_key="env:tw")
    out_dry = engine.run_dispatch(
        {"actions": [act_w], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        dry_run=True,
        now=_now(),
        cli=cli,
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert out_dry["launched"] == []
    assert out_dry["woken"] == ["inc-w"]
    assert "widget" in store.load(data_dir)["drivers"]

    # F11: Migrating legacy Driver with unresolved pending_wake still defers.
    with store.lock(data_dir):
        st = store.load(data_dir)
        st["drivers"]["widget"]["pending_wake"] = {
            "incident_id": "inc-old",
            "driver_thread_id": "drv-w",
            "requested_at": "2026-01-01T11:55:00Z",
        }
        store.save(st, data_dir)
    cli.show_exc = t3_cli.Unavailable("offline")
    out_blk = engine.run_dispatch(
        {"actions": [act_w], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert out_blk["deferred"] == ["inc-w"]
    cli.show_exc = None

    # F8: Late launch confirmation records req_at (not now) for pending_interrupt_followup_at.
    int_act = _sample_action("inc-int", proj="example/int", thread_key="env:tint")
    int_act["authorization"] = "interrupt_allowed"
    with store.lock(data_dir):
        st = store.load(data_dir)
        st["drivers"]["example/int"] = {
            "driver_thread_id": None,
            "project_path": "/home/user/code/int",
            "title": "[Watchdog Driver] int",
            "pending_launch": {
                "requested_at": "2026-01-01T10:00:00Z",
                "title": "[Watchdog Driver] int",
                "project_path": "/home/user/code/int",
                "action": int_act,
            },
        }
        store.save(st, data_dir)
    cli.threads = [
        {
            "threadId": "drv-int",
            "title": "[Watchdog Driver] int",
            "createdAt": "2026-01-01T10:00:00Z",
        }
    ]
    engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert (
        store.load(data_dir)["threads"]["env:tint"]["pending_interrupt_followup_at"]
        == "2026-01-01T10:00:00Z"
    )

    # F9: Confirmed goal_drift_checkpoint wake after progress still preserves last_goal_check_at.
    gd_act = _sample_action("inc-gd", proj="example/gd", thread_key="env:tgd")
    gd_act["rule"] = "goal_drift_checkpoint"
    with store.lock(data_dir):
        st = store.load(data_dir)
        e_gd = store.get_thread(st, "env:tgd", "example/gd")
        e_gd["last_progress_at"] = "2026-01-01T11:50:00Z"
        st["drivers"]["example/gd"] = {
            "driver_thread_id": "drv-gd",
            "project_path": "/home/user/code/gd",
            "pending_wake": {
                "incident_id": "inc-gd",
                "driver_thread_id": "drv-gd",
                "requested_at": "2026-01-01T11:40:00Z",
                "action": gd_act,
            },
        }
        store.save(st, data_dir)
    cli.shown["drv-gd"] = {
        "thread": {"status": "idle", "updatedAt": "2026-01-01T11:41:00Z"},
        "messages": [
            {
                "text": "WATCHDOG-INCIDENT: inc-gd\ncheck",
                "createdAt": "2026-01-01T11:40:05Z",
            }
        ],
    }
    engine.run_dispatch(
        {"actions": [], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert (
        store.load(data_dir)["threads"]["env:tgd"]["last_goal_check_at"]
        == "2026-01-01T11:40:00Z"
    )

    # F2: Adoption by title skips a Driver whose id is in blocked_driver_ids.
    with store.lock(data_dir):
        st = store.load(data_dir)
        st["drivers"] = {
            "legacy-other": {
                "driver_thread_id": "drv-blk",
                "project_path": "/home/user/fallback",
                "pending_wake": {
                    "incident_id": "inc-pending",
                    "driver_thread_id": "drv-blk",
                    "requested_at": "2026-01-01T11:55:00Z",
                },
            }
        }
        store.save(st, data_dir)
    cli.show_exc = t3_cli.Unavailable("offline")
    cli.threads = [{"threadId": "drv-blk", "title": "[Watchdog Driver] blk"}]
    act_blk = _sample_action("inc-blk2", proj="org/blk", thread_key="env:tblk2")
    act_blk["project_path"] = "/home/user/fallback"
    out_adopt_blk = engine.run_dispatch(
        {"actions": [act_blk], "host_alerts": [], "escalations": []},
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert out_adopt_blk["deferred"] == ["inc-blk2"]
    cli.show_exc = None

    # F3: Stale attempt number after late confirmation is skipped so next scan advances strike count.
    with store.lock(data_dir):
        st = store.load(data_dir)
        e_st = store.get_thread(st, "env:tstale", "example/stale")
        e_st["active_episode_id"] = "ep-1"
        e_st["failed_interventions"] = 1
        e_st["cooldowns"] = {}
        store.save(st, data_dir)
    out_stale = engine.run_dispatch(
        {
            "actions": [
                _sample_action(
                    "inc-stale", proj="example/stale", thread_key="env:tstale"
                )
            ],
            "host_alerts": [],
            "escalations": [],
        },
        cfg=cfg,
        data_dir=data_dir,
        now=_now(),
        cli=cli,
        notifier=lambda *a, **kw: (True, "ok"),
        quota_reader=lambda t3_bin=None, t3_home=None: {"ok": False, "providers": {}},
    )
    assert out_stale["skipped"] == ["inc-stale:stale_attempt"]
