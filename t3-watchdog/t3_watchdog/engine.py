"""Sweep, Driver dispatch, reconciliation, reporting, and watchdog health engine."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from t3_watchdog import collect, config, notify, packet, store, t3_cli, tripwires

DRIVER_TITLE_PREFIX = "[Watchdog Driver] "
DEFAULT_GRACE_MINUTES = 20

SCHEMA_ACTION_KEYS = (
    "incident_id",
    "episode_id",
    "rule",
    "severity",
    "thread_key",
    "environment_id",
    "thread_id",
    "target_thread_id",
    "is_delegated_child",
    "project",
    "project_path",
    "authorization",
    "title",
    "link",
    "metrics",
    "attempt",
    "packet",
)

NotifierFn = Callable[..., tuple[bool, str]]


def _driver_choice(cfg: dict[str, Any], slot: str) -> tuple[str, str, list[str]]:
    drv = cfg.get("driver") or {}
    return (
        str(drv.get(f"{slot}_provider") or "default"),
        str(drv.get(f"{slot}_model") or "default"),
        list(drv.get(f"{slot}_options") or []),
    )


def select_driver_provider(
    quota: dict[str, Any], cfg: dict[str, Any]
) -> tuple[str, str, list[str]] | None:
    primary = _driver_choice(cfg, "primary")
    fallback = _driver_choice(cfg, "fallback")
    if not quota.get("ok"):
        return primary
    providers = quota.get("providers") or {}
    floor = float((cfg.get("driver") or {}).get("min_quota_remaining_pct", 5.0))

    def _eligible(provider: str) -> bool:
        info = providers.get(provider)
        if not isinstance(info, dict):
            return True
        rem = info.get("min_remaining_pct")
        if rem is None:
            return True
        return float(rem) >= floor

    if _eligible(primary[0]):
        return primary
    if fallback[0] != primary[0] and _eligible(fallback[0]):
        return fallback
    return None


def _write_log(cfg: dict[str, Any], data_dir: Path, message: str) -> None:
    log_cfg = cfg.get("logging") or {}
    if not log_cfg.get("enabled"):
        return
    raw_dir = log_cfg.get("path")
    log_dir = Path(raw_dir) if raw_dir else data_dir / "logs"
    with contextlib.suppress(OSError, config.ConfigError):
        config.ensure_outside_checkout(log_dir, "logging path")
        log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        log_file = log_dir / "watchdog.log"
        line = f"{store.iso_utc()} {message}\n"
        fd = os.open(log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)


def _cooldown_for(rule: str, cfg: dict[str, Any]) -> timedelta:
    minutes = int(
        cfg["goal_drift_cooldown_minutes"]
        if rule == "goal_drift_checkpoint"
        else cfg["cooldown_minutes"]
    )
    return timedelta(minutes=minutes)


def _driver_title(project: str) -> str:
    short = project.rsplit("/", 1)[-1]
    return f"{DRIVER_TITLE_PREFIX}{short}"


def _make_notifier(cfg: dict[str, Any], override: NotifierFn | None) -> NotifierFn:
    if override is not None:
        return override
    cmd = cfg.get("notifier_command")

    def _send(
        text: str,
        *,
        thread_id: str = "",
        sender: str = "t3-watchdog",
        why: str = "problem",
    ) -> tuple[bool, str]:
        return notify.send_notice(
            text, command=cmd, thread_id=thread_id, sender=sender, why=why
        )

    return _send


def _mark_action_delivered(
    st: dict[str, Any],
    action: dict[str, Any],
    cfg: dict[str, Any],
    now: datetime,
    *,
    event_at: datetime | None = None,
) -> None:
    effective_at = event_at or now
    effective_iso = store.iso_utc(effective_at)
    entry = store.get_thread(st, action["thread_key"], action["project"])
    entry["active_episode_id"] = action["episode_id"]
    entry["pending_attempt_at"] = effective_iso
    entry["failed_interventions"] = max(
        int(entry.get("failed_interventions") or 0), int(action["attempt"])
    )
    cooldowns = entry.setdefault("cooldowns", {})
    cooldowns[action["rule"]] = store.iso_utc(
        effective_at + _cooldown_for(action["rule"], cfg)
    )
    if action["rule"] == "goal_drift_checkpoint":
        entry["last_goal_check_at"] = effective_iso
    if action["authorization"] == "interrupt_allowed":
        entry["pending_interrupt_followup_at"] = effective_iso
    elif action["rule"] == "interrupted_followup_missing":
        entry["pending_interrupt_followup_at"] = None
    store.append_history(
        entry,
        {
            "incident_id": action["incident_id"],
            "rule": action["rule"],
            "at": effective_iso,
            "auth": action["authorization"],
        },
    )


def _record_goal_check_if_needed(
    st: dict[str, Any],
    action: dict[str, Any],
    event_at: datetime,
) -> None:
    if action.get("rule") != "goal_drift_checkpoint":
        return
    entry = store.get_thread(st, action["thread_key"], action["project"])
    existing = store.parse_iso(entry.get("last_goal_check_at"))
    if existing is None or event_at > existing:
        entry["last_goal_check_at"] = store.iso_utc(event_at)


def _lookup_driver(
    drivers: dict[str, Any],
    proj: str,
    proj_path: str,
    *,
    fallback_project: str = "",
    mutate: bool = True,
) -> tuple[str, dict[str, Any]] | tuple[None, None]:
    existing = drivers.get(proj)
    if isinstance(existing, dict):
        return proj, existing
    if proj_path and proj_path != fallback_project and "/" in proj:
        short = proj.rsplit("/", 1)[-1].lower()
        for old_key, drv in list(drivers.items()):
            if (
                isinstance(drv, dict)
                and "/" not in old_key
                and old_key.lower() == short
                and drv.get("project_path") == proj_path
                and drv.get("driver_thread_id")
            ):
                if mutate:
                    drivers[proj] = drv
                    del drivers[old_key]
                    return proj, drv
                return old_key, drv
    return None, None


def _should_mark_delivered(
    st: dict[str, Any], action: dict[str, Any], req_at: datetime | None
) -> bool:
    if req_at is None:
        return True
    entry = st.get("threads", {}).get(action["thread_key"])
    if not isinstance(entry, dict):
        return True
    last_prog = store.parse_iso(entry.get("last_progress_at"))
    if last_prog is not None and last_prog > req_at:
        return False
    return True


def _maybe_escalate_unsure_launch(
    project: str,
    pending: dict[str, Any],
    *,
    now: datetime,
    cfg: dict[str, Any],
    notified: list[str],
    notify_failed: list[str],
    notifier: NotifierFn,
) -> bool:
    req_at = store.parse_iso(pending.get("requested_at"))
    age_min = ((now - req_at).total_seconds() / 60.0) if req_at else 0.0
    retry_at = store.parse_iso(pending.get("notify_retry_after"))
    title = str(pending.get("title") or _driver_title(project))
    if (
        age_min >= int(cfg["unsure_escalation_minutes"])
        and not pending.get("notified")
        and (retry_at is None or now >= retry_at)
    ):
        ok, _ = notifier(
            f"t3-watchdog launch for {project} ({title}) remains unverifiable after "
            f"{age_min:.0f}m; holding retry to avoid duplicate Driver threads."
        )
        if ok:
            pending["notified"] = True
            pending["notify_retry_after"] = None
            notified.append(f"unsure_launch:{project}")
        else:
            pending["notify_retry_after"] = store.iso_utc(
                now + timedelta(minutes=int(cfg["escalation_retry_minutes"]))
            )
            notify_failed.append(f"unsure_launch:{project}")
    return True


def _reconcile_pending_launch(
    project: str,
    drv: dict[str, Any],
    st: dict[str, Any],
    daily: dict[str, Any],
    *,
    now: datetime,
    cfg: dict[str, Any],
    t3_home: Path | None,
    reconciled: list[str],
    notified: list[str],
    notify_failed: list[str],
    notifier: NotifierFn,
    cli: Any,
) -> bool:
    pending = drv.get("pending_launch")
    if not isinstance(pending, dict):
        return False
    proj_path = str(pending.get("project_path") or drv.get("project_path") or "")
    title = str(pending.get("title") or drv.get("title") or _driver_title(project))
    req_at = store.parse_iso(pending.get("requested_at"))
    action = pending.get("action") if isinstance(pending.get("action"), dict) else None
    try:
        rows = cli.list_threads(proj_path, t3_bin=cfg.get("t3_bin"), t3_home=t3_home)
    except (t3_cli.Unavailable, t3_cli.Gone):
        return _maybe_escalate_unsure_launch(
            project,
            pending,
            now=now,
            cfg=cfg,
            notified=notified,
            notify_failed=notify_failed,
            notifier=notifier,
        )

    for row in rows:
        if row.get("archived") or row.get("title") != title:
            continue
        created = store.parse_iso(row.get("createdAt"))
        if (
            req_at is None
            or created is None
            or created >= req_at - timedelta(seconds=60)
        ):
            tid = str(row.get("threadId") or "")
            if tid:
                drv["driver_thread_id"] = tid
                drv["pending_launch"] = None
                drv["state"] = "active"
                drv["standing_prompt_sent"] = True
                drv["last_woken_at"] = store.iso_utc(now)
                if action:
                    effective_at = req_at or now
                    daily["wakes"] = int(daily.get("wakes") or 0) + 1
                    if _should_mark_delivered(st, action, req_at):
                        _mark_action_delivered(
                            st, action, cfg, now, event_at=effective_at
                        )
                    else:
                        _record_goal_check_if_needed(st, action, effective_at)
                reconciled.append(f"adopted launch {project}:{tid}")
                return False

    age_min = ((now - req_at).total_seconds() / 60.0) if req_at else 0.0
    if age_min >= int(cfg["unsure_escalation_minutes"]) and not pending.get("notified"):
        ok, _ = notifier(
            f"t3-watchdog launch for {project} ({title}) stayed unresolved for "
            f"{age_min:.0f}m; retrying launch after confirming absent from thread list."
        )
        if ok:
            notified.append(f"unsure_launch:{project}")
            pending["notified"] = True
        else:
            notify_failed.append(f"unsure_launch:{project}")
    drv["pending_launch"] = None
    reconciled.append(f"cleared missing launch {project}")
    return False


def _maybe_escalate_unsure_wake(
    project: str,
    pending: dict[str, Any],
    *,
    now: datetime,
    cfg: dict[str, Any],
    notified: list[str],
    notify_failed: list[str],
    notifier: NotifierFn,
) -> bool:
    req_at = store.parse_iso(pending.get("requested_at"))
    inc_id = str(pending.get("incident_id") or "")
    age_min = ((now - req_at).total_seconds() / 60.0) if req_at else 0.0
    retry_at = store.parse_iso(pending.get("notify_retry_after"))
    if (
        age_min >= int(cfg["unsure_escalation_minutes"])
        and not pending.get("notified")
        and (retry_at is None or now >= retry_at)
    ):
        ok, _ = notifier(
            f"t3-watchdog wake {inc_id} for {project} remains unverifiable after "
            f"{age_min:.0f}m; holding resend to avoid duplicate packets.",
            thread_id=str(pending.get("driver_thread_id") or ""),
        )
        if ok:
            pending["notified"] = True
            pending["notify_retry_after"] = None
            notified.append(f"unsure_wake:{inc_id}")
        else:
            pending["notify_retry_after"] = store.iso_utc(
                now + timedelta(minutes=int(cfg["escalation_retry_minutes"]))
            )
            notify_failed.append(f"unsure_wake:{inc_id}")
    return True


def _reconcile_pending_wake(
    project: str,
    drv: dict[str, Any],
    st: dict[str, Any],
    daily: dict[str, Any],
    *,
    now: datetime,
    cfg: dict[str, Any],
    t3_home: Path | None,
    reconciled: list[str],
    notified: list[str],
    notify_failed: list[str],
    notifier: NotifierFn,
    cli: Any,
) -> bool:
    pending = drv.get("pending_wake")
    if not isinstance(pending, dict):
        return False
    tid = str(pending.get("driver_thread_id") or drv.get("driver_thread_id") or "")
    inc_id = str(pending.get("incident_id") or "")
    marker = f"WATCHDOG-INCIDENT: {inc_id}"
    req_at = store.parse_iso(pending.get("requested_at"))
    action = pending.get("action") if isinstance(pending.get("action"), dict) else None
    try:
        shown = cli.show_thread(
            tid, messages=20, t3_bin=cfg.get("t3_bin"), t3_home=t3_home
        )
    except t3_cli.Gone:
        drv["pending_wake"] = None
        drv["driver_thread_id"] = None
        drv["state"] = "retired"
        reconciled.append(f"retired missing driver {project}:{tid}")
        return False
    except t3_cli.Unavailable:
        return _maybe_escalate_unsure_wake(
            project,
            pending,
            now=now,
            cfg=cfg,
            notified=notified,
            notify_failed=notify_failed,
            notifier=notifier,
        )

    messages = shown.get("messages") if isinstance(shown.get("messages"), list) else []
    for msg in messages:
        if isinstance(msg, dict) and marker in str(msg.get("text") or ""):
            if action:
                effective_at = req_at or now
                daily["wakes"] = int(daily.get("wakes") or 0) + 1
                if _should_mark_delivered(st, action, req_at):
                    _mark_action_delivered(st, action, cfg, now, event_at=effective_at)
                else:
                    _record_goal_check_if_needed(st, action, effective_at)
            drv["pending_wake"] = None
            drv["last_woken_at"] = store.iso_utc(now)
            reconciled.append(f"confirmed wake {inc_id}")
            return False

    valid_ts = [
        ts
        for m in messages
        if isinstance(m, dict)
        for ts in (store.parse_iso(m.get("createdAt")),)
        if ts is not None
    ]
    oldest = min(valid_ts) if valid_ts else None
    window_complete = (len(messages) < 20) or (
        req_at is not None and oldest is not None and oldest <= req_at
    )
    thread_obj = shown.get("thread") if isinstance(shown.get("thread"), dict) else {}
    updated = store.parse_iso(thread_obj.get("updatedAt"))
    newer_activity = bool(
        req_at and updated and updated >= req_at and cli.is_busy(shown)
    )

    if window_complete and not newer_activity:
        drv["pending_wake"] = None
        reconciled.append(f"confirmed absent wake {inc_id}")
        return False

    return _maybe_escalate_unsure_wake(
        project,
        pending,
        now=now,
        cfg=cfg,
        notified=notified,
        notify_failed=notify_failed,
        notifier=notifier,
    )


def _find_adoptable_driver(
    project_path: str,
    title: str,
    cli: Any,
    t3_bin: str | None,
    t3_home: Path | None = None,
) -> dict[str, Any] | None:
    try:
        rows = cli.list_threads(project_path, t3_bin=t3_bin, t3_home=t3_home)
    except (t3_cli.Unavailable, t3_cli.Gone):
        return None
    for row in rows:
        if (
            not row.get("archived")
            and row.get("title") == title
            and row.get("threadId")
        ):
            return row
    return None


def _handle_host_alerts(
    host_alerts: list[dict[str, Any]],
    st: dict[str, Any],
    cfg: dict[str, Any],
    now: datetime,
    *,
    notified: list[str],
    notify_failed: list[str],
    notifier: NotifierFn,
) -> None:
    cooldown = timedelta(minutes=int(cfg["cooldown_minutes"]))
    backoff = timedelta(minutes=int(cfg["escalation_retry_minutes"]))
    for alert in host_alerts:
        host = str(alert["host"])
        entry = store.get_host(st, host)
        ok, _ = notifier(str(alert["message"]))
        if ok:
            entry["pressure_notify_state"] = "sent"
            entry["pressure_cooldown_until"] = store.iso_utc(now + cooldown)
            entry["pressure_retry_after"] = None
            notified.append(f"host_pressure:{host}")
        else:
            entry["pressure_notify_state"] = "pending"
            entry["pressure_retry_after"] = store.iso_utc(now + backoff)
            notify_failed.append(f"host_pressure:{host}")


def _handle_escalations(
    escalations: list[dict[str, Any]],
    st: dict[str, Any],
    cfg: dict[str, Any],
    now: datetime,
    *,
    notified: list[str],
    notify_failed: list[str],
    notifier: NotifierFn,
) -> None:
    backoff = timedelta(minutes=int(cfg["escalation_retry_minutes"]))
    for esc in escalations:
        tkey = str(esc["thread_key"])
        entry = store.get_thread(st, tkey, str(esc.get("project") or ""))
        ok, _ = notifier(
            str(esc["message"]), thread_id=str(esc.get("driver_thread_id") or "")
        )
        if ok:
            entry["escalated_episode_id"] = esc["episode_id"]
            entry["escalation_state"] = "sent"
            entry["escalation_retry_after"] = None
            notified.append(f"escalation:{tkey}")
        else:
            entry["escalated_episode_id"] = esc["episode_id"]
            entry["escalation_state"] = "pending"
            entry["escalation_retry_after"] = store.iso_utc(now + backoff)
            notify_failed.append(f"escalation:{tkey}")


def _notify_daily_once(
    daily: dict[str, Any],
    *,
    flag_key: str,
    retry_key: str,
    label: str,
    message: str,
    now: datetime,
    cfg: dict[str, Any],
    notified: list[str],
    notify_failed: list[str],
    notifier: NotifierFn,
) -> None:
    if daily.get(flag_key):
        return
    retry_at = store.parse_iso(daily.get(retry_key))
    if retry_at and now < retry_at:
        return
    ok, _ = notifier(message)
    if ok:
        daily[flag_key] = True if flag_key == "cap_notified" else store.iso_utc(now)
        daily[retry_key] = None
        notified.append(label)
    else:
        daily[retry_key] = store.iso_utc(
            now + timedelta(minutes=int(cfg["escalation_retry_minutes"]))
        )
        notify_failed.append(label)


def _dispatch_result(
    mode: str,
    launched: list[str],
    woken: list[str],
    configured: list[str],
    reconciled: list[str],
    deferred: list[str],
    notified: list[str],
    notify_failed: list[str],
    skipped: list[str],
) -> dict[str, Any]:
    summary = (
        f"mode={mode} launched={len(launched)} woken={len(woken)} "
        f"configured={len(configured)} reconciled={len(reconciled)} "
        f"deferred={len(deferred)} notified={len(notified)} "
        f"notify_failed={len(notify_failed)} skipped={len(skipped)}"
    )
    return {
        "mode": mode,
        "launched": launched,
        "woken": woken,
        "configured": configured,
        "reconciled": reconciled,
        "deferred": deferred,
        "notified": notified,
        "notify_failed": notify_failed,
        "skipped": skipped,
        "summary": summary,
    }


def run_scan(
    *,
    cfg: dict[str, Any],
    data_dir: Path,
    dry_run: bool = False,
    fleet: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    mode = "dry" if dry_run else "live"
    if not dry_run:
        config.ensure_outside_checkout(data_dir, "data directory")
    current = now or store.utc_now()
    checked_at = store.iso_utc(current)
    snapshot = fleet if fleet is not None else collect.collect_fleet(cfg)

    def _evaluate(st: dict[str, Any]) -> dict[str, Any]:
        store.ensure_daily_rollover(st, current)
        result = tripwires.evaluate_fleet(snapshot, st, cfg, current)
        actions_out: list[dict[str, Any]] = []
        for raw_action in result["actions"]:
            rendered = packet.render_packet(
                raw_action,
                fleet=snapshot,
                max_field_chars=int(cfg["packet_field_chars"]),
                include_standing_instructions=False,
            )
            item = {k: raw_action[k] for k in SCHEMA_ACTION_KEYS if k != "packet"}
            item["packet"] = rendered
            actions_out.append(item)

        host_alerts_out = [
            {"host": a["host"], "message": a["message"], "retry": bool(a["retry"])}
            for a in result["host_alerts"]
        ]
        summary = (
            f"mode={mode} eligible={result['eligible_runners']} actions={len(actions_out)} "
            f"host_alerts={len(host_alerts_out)} escalations={len(result['escalations'])} "
            f"resets={len(result['resets'])} degraded={len(snapshot['degraded_hosts'])}"
        )
        output = {
            "has_actions": bool(result["has_actions"]),
            "mode": mode,
            "checked_at": checked_at,
            "eligible_runners": int(result["eligible_runners"]),
            "reconcile_only": bool(result["reconcile_only"]),
            "local_host_pressured": bool(result["local_host_pressured"]),
            "actions": actions_out,
            "host_alerts": host_alerts_out,
            "escalations": result["escalations"],
            "degraded_hosts": list(snapshot["degraded_hosts"]),
            "resets": list(result["resets"]),
            "summary": summary,
        }
        if not dry_run:
            store.record_sweep(
                st,
                checked_at=checked_at,
                hosts=snapshot["host_status"],
                eligible_runners=result["eligible_runners"],
                actions_emitted=(
                    len(actions_out) + len(host_alerts_out) + len(result["escalations"])
                ),
                grace_minutes=int(cfg["watchdog_grace_minutes"]),
            )
        return output

    if not dry_run:
        with store.lock(data_dir):
            st = store.load(data_dir, quarantine_corrupt=True)
            output = _evaluate(st)
            store.save(st, data_dir)
        _write_log(cfg, data_dir, f"scan {output['summary']}")
        return output

    st = store.load(data_dir, quarantine_corrupt=False)
    return _evaluate(st)


def run_dispatch(
    scan: dict[str, Any],
    *,
    cfg: dict[str, Any],
    data_dir: Path,
    dry_run: bool = False,
    now: datetime | None = None,
    cli: Any = t3_cli,
    notifier: NotifierFn | None = None,
    quota_reader: Callable[..., dict[str, Any]] = collect.read_quota_limits,
) -> dict[str, Any]:
    mode = "dry" if dry_run else "live"
    if not dry_run:
        config.ensure_outside_checkout(data_dir, "data directory")
    current = now or store.utc_now()
    send_fn = _make_notifier(cfg, notifier)
    t3_bin = cfg.get("t3_bin")
    t3_home = collect.local_t3_home(cfg.get("t3_home"))

    launched: list[str] = []
    woken: list[str] = []
    configured: list[str] = []
    reconciled: list[str] = []
    deferred: list[str] = []
    notified: list[str] = []
    notify_failed: list[str] = []
    skipped: list[str] = []

    actions = list(scan.get("actions") or [])
    host_alerts = list(scan.get("host_alerts") or [])
    escalations = list(scan.get("escalations") or [])
    local_pressured = bool(scan.get("local_host_pressured"))

    if dry_run:
        st = store.load(data_dir, quarantine_corrupt=False)
        daily = store.ensure_daily_rollover(st, current)
        drivers = st.get("drivers") or {}
        per_sweep = int(cfg["max_drivers_per_sweep"])
        remaining_daily = max(
            0, int(cfg["max_wakes_per_day"]) - int(daily.get("wakes") or 0)
        )
        for a in host_alerts:
            notified.append(f"would_notify:host_pressure:{a['host']}")
        for e in escalations:
            notified.append(f"would_notify:escalation:{e['thread_key']}")
        selected = (
            select_driver_provider(quota_reader(t3_bin=t3_bin, t3_home=t3_home), cfg)
            if actions and not local_pressured
            else None
        )
        planned_launches: set[str] = set()
        used = 0
        for act in actions:
            if (
                local_pressured
                or used >= per_sweep
                or used >= remaining_daily
                or selected is None
            ):
                deferred.append(act["incident_id"])
                continue
            proj = act["project"]
            _drv_key, drv = _lookup_driver(
                drivers,
                proj,
                act["project_path"],
                fallback_project=str(cfg.get("fallback_project") or ""),
                mutate=False,
            )
            if (
                isinstance(drv, dict) and drv.get("driver_thread_id")
            ) or proj in planned_launches:
                if (
                    isinstance(drv, dict)
                    and drv.get("driver_thread_id")
                    and (
                        drv.get("provider"),
                        drv.get("model"),
                        list(drv.get("options") or []),
                    )
                    != selected
                ):
                    configured.append(proj)
                woken.append(act["incident_id"])
            else:
                launched.append(proj)
                planned_launches.add(proj)
            used += 1
        summary = (
            f"mode=dry would_launch={len(launched)} would_wake={len(woken)} "
            f"would_configure={len(configured)} would_notify={len(notified)} "
            f"deferred={len(deferred)}"
        )
        return {
            "mode": "dry",
            "launched": launched,
            "woken": woken,
            "configured": configured,
            "reconciled": reconciled,
            "deferred": deferred,
            "notified": notified,
            "notify_failed": notify_failed,
            "skipped": skipped,
            "summary": summary,
        }

    with store.lock(data_dir):
        st = store.load(data_dir, quarantine_corrupt=True)
        daily = store.ensure_daily_rollover(st, current)
        drivers = st.setdefault("drivers", {})

        blocked_projects: set[str] = set()
        blocked_driver_ids: set[str] = set()
        for proj, drv in list(drivers.items()):
            if not isinstance(drv, dict):
                continue
            if drv.get("pending_launch") and _reconcile_pending_launch(
                proj,
                drv,
                st,
                daily,
                now=current,
                cfg=cfg,
                t3_home=t3_home,
                reconciled=reconciled,
                notified=notified,
                notify_failed=notify_failed,
                notifier=send_fn,
                cli=cli,
            ):
                blocked_projects.add(proj)
                if drv.get("driver_thread_id"):
                    blocked_driver_ids.add(str(drv["driver_thread_id"]))
            if drv.get("pending_wake") and _reconcile_pending_wake(
                proj,
                drv,
                st,
                daily,
                now=current,
                cfg=cfg,
                t3_home=t3_home,
                reconciled=reconciled,
                notified=notified,
                notify_failed=notify_failed,
                notifier=send_fn,
                cli=cli,
            ):
                blocked_projects.add(proj)
                if drv.get("driver_thread_id"):
                    blocked_driver_ids.add(str(drv["driver_thread_id"]))
        store.save(st, data_dir)

        _handle_host_alerts(
            host_alerts,
            st,
            cfg,
            current,
            notified=notified,
            notify_failed=notify_failed,
            notifier=send_fn,
        )
        _handle_escalations(
            escalations,
            st,
            cfg,
            current,
            notified=notified,
            notify_failed=notify_failed,
            notifier=send_fn,
        )
        store.save(st, data_dir)

        if actions and local_pressured:
            deferred.extend(a["incident_id"] for a in actions)
            out = _dispatch_result(
                mode,
                launched,
                woken,
                configured,
                reconciled,
                deferred,
                notified,
                notify_failed,
                skipped,
            )
            _write_log(cfg, data_dir, f"dispatch {out['summary']}")
            return out

        actions.sort(
            key=lambda a: (0 if a["severity"] == "hard" else 1, a["project"], a["rule"])
        )
        selected = (
            select_driver_provider(quota_reader(t3_bin=t3_bin, t3_home=t3_home), cfg)
            if actions
            else None
        )
        if actions and selected is None:
            _notify_daily_once(
                daily,
                flag_key="quota_notified_at",
                retry_key="quota_retry_after",
                label="quota_exhausted",
                message=(
                    "t3-watchdog paused Driver wakes: primary and fallback provider "
                    "quotas are below reserve."
                ),
                now=current,
                cfg=cfg,
                notified=notified,
                notify_failed=notify_failed,
                notifier=send_fn,
            )
            deferred.extend(a["incident_id"] for a in actions)
            store.save(st, data_dir)
            out = _dispatch_result(
                mode,
                launched,
                woken,
                configured,
                reconciled,
                deferred,
                notified,
                notify_failed,
                skipped,
            )
            _write_log(cfg, data_dir, f"dispatch {out['summary']}")
            return out

        max_sweep = int(cfg["max_drivers_per_sweep"])
        max_day = int(cfg["max_wakes_per_day"])
        used_sweep = 0

        for act in actions:
            inc_id = act["incident_id"]
            proj = act["project"]
            proj_path = act["project_path"]
            t_entry = st.get("threads", {}).get(act["thread_key"])
            if isinstance(t_entry, dict):
                hist = t_entry.get("history") or []
                if any(
                    isinstance(h, dict) and h.get("incident_id") == inc_id for h in hist
                ):
                    skipped.append(f"{inc_id}:already_delivered")
                    continue
                if (
                    t_entry.get("escalated_episode_id") == act["episode_id"]
                    and t_entry.get("escalation_state") == "sent"
                ):
                    skipped.append(f"{inc_id}:already_escalated")
                    continue
                if t_entry.get("active_episode_id") == act["episode_id"] and int(
                    t_entry.get("failed_interventions") or 0
                ) >= int(act["attempt"]):
                    skipped.append(f"{inc_id}:stale_attempt")
                    continue
                if not tripwires._cooldown_allows(
                    act["rule"], act["severity"], t_entry, current
                ):
                    skipped.append(f"{inc_id}:cooldown_active")
                    continue

            if proj in blocked_projects:
                deferred.append(inc_id)
                continue
            if int(daily.get("wakes") or 0) >= max_day:
                deferred.append(inc_id)
                _notify_daily_once(
                    daily,
                    flag_key="cap_notified",
                    retry_key="cap_retry_after",
                    label="daily_cap",
                    message=(
                        f"t3-watchdog reached its daily cap of {max_day} Driver wakes; "
                        "deferring further wakes until tomorrow."
                    ),
                    now=current,
                    cfg=cfg,
                    notified=notified,
                    notify_failed=notify_failed,
                    notifier=send_fn,
                )
                continue
            if used_sweep >= max_sweep:
                deferred.append(inc_id)
                continue

            assert selected is not None
            sel_provider, sel_model, sel_options = selected
            _drv_key, drv = _lookup_driver(
                drivers,
                proj,
                proj_path,
                fallback_project=str(cfg.get("fallback_project") or ""),
                mutate=True,
            )
            if isinstance(drv, dict) and (
                drv.get("pending_launch")
                or drv.get("pending_wake")
                or (
                    drv.get("driver_thread_id")
                    and str(drv["driver_thread_id"]) in blocked_driver_ids
                )
            ):
                blocked_projects.add(proj)
                deferred.append(inc_id)
                continue
            title = _driver_title(proj)

            if (
                not isinstance(drv, dict) or not drv.get("driver_thread_id")
            ) and proj_path:
                existing = _find_adoptable_driver(
                    proj_path, title, cli, t3_bin, t3_home
                )
                if existing is not None:
                    tid = str(existing["threadId"])
                    if tid in blocked_driver_ids:
                        blocked_projects.add(proj)
                        deferred.append(inc_id)
                        continue
                    drv = {
                        "driver_thread_id": tid,
                        "project_path": proj_path,
                        "title": title,
                        "provider": str(
                            existing.get("providerInstanceId") or sel_provider
                        ),
                        "model": str(existing.get("model") or sel_model),
                        "options": list(existing.get("options") or []),
                        "standing_prompt_sent": True,
                        "state": "active",
                        "pending_launch": None,
                        "pending_wake": None,
                        "last_woken_at": store.iso_utc(current),
                    }
                    drivers[proj] = drv
                    store.save(st, data_dir)
                    reconciled.append(f"adopted existing driver {proj}:{tid}")

            if isinstance(drv, dict) and drv.get("driver_thread_id"):
                tid = str(drv["driver_thread_id"])
                raw_opts = drv.get("options")
                cur_opts = list(raw_opts) if isinstance(raw_opts, list) else []
                needs_switch = (
                    drv.get("provider"),
                    drv.get("model"),
                    cur_opts,
                ) != (sel_provider, sel_model, sel_options)
                if needs_switch:
                    try:
                        shown = cli.show_thread(
                            tid, messages=1, t3_bin=t3_bin, t3_home=t3_home
                        )
                    except t3_cli.Gone:
                        drv["driver_thread_id"] = None
                        drv["state"] = "retired"
                        drv = None
                    except t3_cli.Unavailable:
                        deferred.append(inc_id)
                        continue
                    else:
                        if cli.is_busy(shown):
                            deferred.append(inc_id)
                            continue
                        try:
                            cli.configure_thread(
                                tid,
                                sel_provider,
                                sel_model,
                                options=sel_options,
                                t3_bin=t3_bin,
                                t3_home=t3_home,
                            )
                        except t3_cli.Gone:
                            drv["driver_thread_id"] = None
                            drv["state"] = "retired"
                            drv = None
                        except (t3_cli.Unavailable, t3_cli.Refused, t3_cli.Unsure):
                            deferred.append(inc_id)
                            continue
                        else:
                            drv["provider"] = sel_provider
                            drv["model"] = sel_model
                            drv["options"] = list(sel_options)
                            configured.append(proj)
                            store.save(st, data_dir)

                if isinstance(drv, dict) and drv.get("driver_thread_id"):
                    drv["pending_wake"] = {
                        "incident_id": inc_id,
                        "driver_thread_id": tid,
                        "requested_at": store.iso_utc(current),
                        "state": "unsure",
                        "notified": False,
                        "notify_retry_after": None,
                        "action": {
                            "incident_id": inc_id,
                            "episode_id": act["episode_id"],
                            "rule": act["rule"],
                            "thread_key": act["thread_key"],
                            "project": proj,
                            "authorization": act["authorization"],
                            "attempt": act["attempt"],
                        },
                    }
                    store.save(st, data_dir)
                    try:
                        cli.send_message(
                            tid, act["packet"], t3_bin=t3_bin, t3_home=t3_home
                        )
                    except t3_cli.Gone:
                        drv["pending_wake"] = None
                        drv["driver_thread_id"] = None
                        drv["state"] = "retired"
                        store.save(st, data_dir)
                    except t3_cli.Unavailable:
                        drv["pending_wake"] = None
                        blocked_projects.add(proj)
                        deferred.append(inc_id)
                        store.save(st, data_dir)
                        continue
                    except t3_cli.Unsure:
                        blocked_projects.add(proj)
                        deferred.append(inc_id)
                        continue
                    else:
                        drv["pending_wake"] = None
                        drv["last_woken_at"] = store.iso_utc(current)
                        _mark_action_delivered(st, act, cfg, current)
                        daily["wakes"] = int(daily.get("wakes") or 0) + 1
                        used_sweep += 1
                        woken.append(inc_id)
                        store.save(st, data_dir)
                        continue

            if not proj_path:
                skipped.append(f"{inc_id}:missing_project_path")
                continue

            launch_prompt = packet.prepend_standing_instructions(act["packet"])
            drivers[proj] = {
                "driver_thread_id": None,
                "project_path": proj_path,
                "title": title,
                "provider": sel_provider,
                "model": sel_model,
                "options": list(sel_options),
                "standing_prompt_sent": False,
                "state": "launching",
                "pending_launch": {
                    "requested_at": store.iso_utc(current),
                    "title": title,
                    "project_path": proj_path,
                    "state": "unsure",
                    "notified": False,
                    "notify_retry_after": None,
                    "action": {
                        "incident_id": inc_id,
                        "episode_id": act["episode_id"],
                        "rule": act["rule"],
                        "thread_key": act["thread_key"],
                        "project": proj,
                        "authorization": act["authorization"],
                        "attempt": act["attempt"],
                    },
                },
                "pending_wake": None,
                "last_woken_at": None,
            }
            store.save(st, data_dir)
            try:
                created = cli.start_driver_thread(
                    proj_path,
                    title,
                    launch_prompt,
                    provider=sel_provider,
                    model=sel_model,
                    options=sel_options,
                    t3_bin=t3_bin,
                    t3_home=t3_home,
                )
            except t3_cli.Unsure:
                blocked_projects.add(proj)
                deferred.append(inc_id)
                continue
            except (t3_cli.Refused, t3_cli.Unavailable):
                drivers[proj]["pending_launch"] = None
                drivers[proj]["state"] = "failed"
                skipped.append(f"{inc_id}:launch_refused")
                store.save(st, data_dir)
                continue

            tid = str(created["threadId"])
            drivers[proj].update(
                driver_thread_id=tid,
                standing_prompt_sent=True,
                state="active",
                pending_launch=None,
                last_woken_at=store.iso_utc(current),
            )
            _mark_action_delivered(st, act, cfg, current)
            daily["wakes"] = int(daily.get("wakes") or 0) + 1
            used_sweep += 1
            launched.append(proj)
            store.save(st, data_dir)

    out = _dispatch_result(
        mode,
        launched,
        woken,
        configured,
        reconciled,
        deferred,
        notified,
        notify_failed,
        skipped,
    )
    _write_log(cfg, data_dir, f"dispatch {out['summary']}")
    return out


def format_report(data_dir: Path, *, as_json: bool = False) -> str:
    state_file = store.state_path(data_dir)
    if not state_file.is_file():
        if as_json:
            return (
                json.dumps(
                    {"status": "no_data", "message": "no sweep data yet"}, indent=2
                )
                + "\n"
            )
        return "no sweep data yet\n"
    st = store.load(data_dir, quarantine_corrupt=False)
    last = st.get("last_sweep")
    if not isinstance(last, dict):
        if as_json:
            return (
                json.dumps(
                    {"status": "no_data", "message": "no sweep data yet"}, indent=2
                )
                + "\n"
            )
        return "no sweep data yet\n"
    drivers = st.get("drivers") or {}
    threads = st.get("threads") or {}
    daily = st.get("daily_counts") or {}
    escalated = sum(
        1
        for t in threads.values()
        if isinstance(t, dict) and t.get("escalated_episode_id")
    )
    daily_wakes = (
        int(daily.get("wakes") or 0) if daily.get("day") == store.local_day() else 0
    )
    payload = {
        "status": "ok",
        "last_sweep": last,
        "drivers": len(drivers),
        "tracked_threads": len(threads),
        "escalated_threads": escalated,
        "daily_wakes": daily_wakes,
    }
    if as_json:
        return json.dumps(payload, indent=2) + "\n"
    hosts = ", ".join(f"{k}={v}" for k, v in sorted((last.get("hosts") or {}).items()))
    lines = [
        f"last_sweep: {last.get('at')} (grace {last.get('grace_minutes')}m)",
        f"eligible_runners: {last.get('eligible_runners', 0)}",
        f"actions_emitted: {last.get('actions_emitted', 0)}",
        f"hosts: {hosts or 'none'}",
        f"drivers: {payload['drivers']}",
        f"tracked_threads: {payload['tracked_threads']}",
        f"escalated_threads: {payload['escalated_threads']}",
        f"daily_wakes: {payload['daily_wakes']}",
    ]
    return "\n".join(lines) + "\n"


def last_sweep_epoch(path: Path, now_epoch: int) -> tuple[int | None, int]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, DEFAULT_GRACE_MINUTES
    last = raw.get("last_sweep") if isinstance(raw, dict) else None
    if not isinstance(last, dict):
        return None, DEFAULT_GRACE_MINUTES
    grace = last.get("grace_minutes")
    grace_min = (
        int(grace) if isinstance(grace, int) and grace >= 5 else DEFAULT_GRACE_MINUTES
    )
    parsed = store.parse_iso(last.get("at"))
    if parsed is None:
        return None, grace_min
    epoch = int(parsed.timestamp())
    if epoch <= 0 or epoch > now_epoch + 60:
        return None, grace_min
    return epoch, grace_min


def check_watchdog(
    data_dir: Path,
    now_epoch: int | None = None,
    *,
    grace_minutes: int | None = None,
    marker: Path | None = None,
    notifier: NotifierFn | None = None,
    cfg: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    current_epoch = int(time.time()) if now_epoch is None else now_epoch
    last, saved_grace = last_sweep_epoch(store.state_path(data_dir), current_epoch)
    effective_grace = grace_minutes if grace_minutes is not None else saved_grace
    healthy = last is not None and (current_epoch - last) <= effective_grace * 60
    if marker is None:
        if healthy:
            return True, "t3-watchdog has a recent sweep checkpoint."
        return (
            False,
            f"t3-watchdog has no confirmed sweep checkpoint in the last {effective_grace} minutes.",
        )

    send_fn = _make_notifier(cfg or {}, notifier)
    marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with marker.open("a+b") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        if healthy:
            lock_file.truncate(0)
            return True, "t3-watchdog has a recent sweep checkpoint."
        lock_file.seek(0)
        prior = lock_file.read().strip()
        already_sent = prior.isdigit() and (last is None or last <= int(prior))
        warning = (
            f"t3-watchdog has no confirmed sweep checkpoint in the last "
            f"{effective_grace} minutes. Check the scheduled sweep and state writes."
        )
        if not already_sent:
            ok, _ = send_fn(warning)
            if ok:
                lock_file.truncate(0)
                lock_file.write(str(last or current_epoch).encode("ascii"))
        return False, warning
