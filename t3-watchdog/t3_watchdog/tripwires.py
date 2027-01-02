"""Deterministic zero-LLM tripwire evaluation, anti-recursion, cooldowns, and escalation."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from typing import Any

from t3_watchdog import store

DRIVER_TITLE_PREFIX = "[Watchdog Driver] "
HARD_RULES = frozenset({"runaway_turn", "repeat_failure_loop"})
REVIEW_TITLE_PATTERNS = re.compile(
    r"^(?:review\b|pr review\b|code review\b)", re.IGNORECASE
)
FAILURE_LIKE_STATUSES = frozenset({"failed", "cancelled", "interrupted"})
ERROR_LINE_RE = re.compile(
    r"(?:error|failed|exception|traceback|exit(?:ed)?(?: with)? code [1-9])",
    re.IGNORECASE,
)
INTERRUPTED_WINDOW_MINUTES = 60


def _minutes_between(older: datetime | None, newer: datetime) -> float:
    if older is None:
        return 0.0
    return max(0.0, (newer - older).total_seconds() / 60.0)


def _active_run(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    for run in reversed(runs):
        if run.get("status") == "running" and not run.get("completed_at"):
            return run
    return None


def _is_snoozed(thread: dict[str, Any], now: datetime) -> bool:
    until = store.parse_iso(thread.get("snoozed_until"))
    return until is not None and until > now


def _is_review_only(thread: dict[str, Any]) -> bool:
    title = str(thread.get("title") or "").strip()
    return bool(REVIEW_TITLE_PATTERNS.search(title))


def _is_driver_thread(thread: dict[str, Any], driver_ids: set[str]) -> bool:
    if thread.get("thread_id") in driver_ids:
        return True
    return str(thread.get("title") or "").startswith(DRIVER_TITLE_PREFIX)


def filter_eligible_threads(
    threads: list[dict[str, Any]],
    *,
    driver_ids: set[str],
    now: datetime,
    include_review_threads: bool = False,
) -> list[dict[str, Any]]:
    open_ids: set[str] = set()
    for thread in threads:
        if (
            not thread.get("archived")
            and not thread.get("deleted")
            and not thread.get("settled")
            and not _is_snoozed(thread, now)
            and not _is_driver_thread(thread, driver_ids)
        ):
            open_ids.add(str(thread.get("thread_id") or ""))

    eligible: list[dict[str, Any]] = []
    for thread in threads:
        if thread.get("archived") or thread.get("deleted") or thread.get("settled"):
            continue
        if _is_snoozed(thread, now):
            continue
        if _is_driver_thread(thread, driver_ids):
            continue
        if not include_review_threads and _is_review_only(thread):
            continue
        parent_id = thread.get("parent_thread_id")
        rel = thread.get("relationship_to_parent")
        if rel == "subagent" or (parent_id and rel not in (None, "fork")):
            if parent_id and parent_id in open_ids:
                eligible.append(
                    {
                        **thread,
                        "is_delegated_child": True,
                        "target_thread_id": parent_id,
                    }
                )
            continue
        eligible.append(
            {
                **thread,
                "is_delegated_child": False,
                "target_thread_id": thread["thread_id"],
            }
        )
    return eligible


def _latest_pr_signals(thread: dict[str, Any]) -> dict[str, Any]:
    head_sha = None
    merged_count = 0
    latest_pr_update: datetime | None = None
    latest_merged_at: datetime | None = None
    conflicting = False
    max_behind = 0
    for pr in thread.get("pull_requests", []):
        snap = pr.get("snapshot") or {}
        if not isinstance(snap, dict):
            continue
        is_merged = bool(
            snap.get("mergedAt") or str(snap.get("state") or "").upper() == "MERGED"
        )
        if is_merged:
            merged_count += 1
            merged_ts = store.parse_iso(snap.get("mergedAt") or snap.get("updatedAt"))
            if merged_ts and (latest_merged_at is None or merged_ts > latest_merged_at):
                latest_merged_at = merged_ts
        sha = snap.get("headSha") or snap.get("headRefOid") or snap.get("headCommit")
        if isinstance(sha, str) and sha:
            head_sha = sha
        updated = store.parse_iso(snap.get("updatedAt") or snap.get("mergedAt"))
        if updated and (latest_pr_update is None or updated > latest_pr_update):
            latest_pr_update = updated
        mergeability = str(
            snap.get("mergeability") or snap.get("mergeable") or ""
        ).upper()
        if mergeability == "CONFLICTING":
            conflicting = True
        behind = snap.get("behindBy")
        if isinstance(behind, (int, float)) and not isinstance(behind, bool):
            max_behind = max(max_behind, int(behind))
    return {
        "head_sha": head_sha,
        "merged_count": merged_count,
        "latest_pr_update": latest_pr_update,
        "latest_merged_at": latest_merged_at,
        "conflicting": conflicting,
        "max_behind": max_behind,
    }


def _failure_signature(run: dict[str, Any], thread: dict[str, Any]) -> str:
    err = str(run.get("error_text") or "").strip()
    if not err:
        for msg in reversed(thread.get("recent_messages", [])):
            text = str(msg.get("text") or "")
            if ERROR_LINE_RE.search(text):
                err = text.strip()
                break
    normalized = re.sub(r"\s+", " ", err.lower())[:200]
    if not normalized:
        normalized = str(run.get("status") or "failed")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def _has_post_interrupt_activity(
    thread: dict[str, Any], interrupt_at: datetime
) -> bool:
    for run in thread.get("runs", []):
        req = store.parse_iso(run.get("requested_at") or run.get("started_at"))
        if req and req > interrupt_at:
            return True
    for msg in thread.get("recent_messages", []):
        created = store.parse_iso(msg.get("created_at"))
        if created and created > interrupt_at and msg.get("role") == "user":
            return True
    return False


def _active_minutes_since(
    runs: list[dict[str, Any]], since: datetime | None, now: datetime
) -> float:
    total = 0.0
    for run in runs:
        start = store.parse_iso(run.get("started_at") or run.get("requested_at"))
        if not start:
            continue
        end = store.parse_iso(run.get("completed_at")) or (
            now if run.get("status") == "running" else None
        )
        if not end or end <= start:
            continue
        if since and end <= since:
            continue
        clipped_start = max(start, since) if since else start
        total += _minutes_between(clipped_start, end)
    return total


def detect_progress_reset(
    thread: dict[str, Any],
    entry: dict[str, Any],
    pr_info: dict[str, Any],
    now: datetime,
) -> tuple[bool, str | None]:
    prev_commit = entry.get("last_commit_sha")
    prev_pr_sha = entry.get("last_pr_head_sha")
    prev_merged = int(entry.get("last_pr_merged_count") or 0)
    prev_completed = entry.get("last_completed_run_id")

    head_commit = thread.get("head_commit_sha")
    latest_completed = None
    for run in reversed(thread.get("runs", [])):
        if run.get("status") == "completed" and run.get("completed_at"):
            latest_completed = run
            break

    is_first_sighting = entry.get("last_progress_at") is None
    progressed = False
    reason = None
    if not is_first_sighting:
        if head_commit and head_commit != prev_commit:
            progressed = True
            reason = "commit_updated"
        elif pr_info["head_sha"] and pr_info["head_sha"] != prev_pr_sha:
            progressed = True
            reason = "pr_head_updated"
        elif pr_info["merged_count"] > prev_merged:
            progressed = True
            reason = "pr_merged"
        elif latest_completed and latest_completed["run_id"] != prev_completed:
            if (
                entry.get("active_episode_id")
                or entry.get("failed_interventions")
                or entry.get("escalated_episode_id")
            ):
                progressed = True
                reason = "run_completed_recovery"

    if head_commit:
        entry["last_commit_sha"] = head_commit
    if pr_info["head_sha"]:
        entry["last_pr_head_sha"] = pr_info["head_sha"]
    entry["last_pr_merged_count"] = max(prev_merged, pr_info["merged_count"])
    if latest_completed:
        entry["last_completed_run_id"] = latest_completed["run_id"]
    if progressed or is_first_sighting:
        entry["last_progress_at"] = store.iso_utc(now)
        entry["last_progress_items"] = int(thread.get("item_count") or 0)
    if progressed:
        store.reset_thread_episode(entry)
    return progressed, reason


def evaluate_host_pressure(
    capacity: dict[str, Any],
    *,
    state: dict[str, Any],
    settings: dict[str, Any],
    now: datetime,
    local_host_name: str = "",
) -> tuple[list[dict[str, Any]], bool]:
    alerts: list[dict[str, Any]] = []
    local_pressured = False
    if not capacity.get("ok"):
        return alerts, local_pressured
    min_ram = float(settings["min_free_ram_gib"])
    cooldown = timedelta(minutes=int(settings["cooldown_minutes"]))
    retry_after_delta = timedelta(minutes=int(settings["escalation_retry_minutes"]))

    for node in capacity.get("nodes", []):
        if not isinstance(node, dict) or not node.get("online", True):
            continue
        host = str(node.get("host") or "")
        if not host:
            continue
        available = node.get("available")
        pressure = (
            node.get("pressure") if isinstance(node.get("pressure"), dict) else {}
        )
        severe_keys = [k for k, v in pressure.items() if str(v).lower() == "severe"]
        is_local = bool(node.get("is_local")) or (
            bool(local_host_name) and host.lower() == local_host_name.lower()
        )
        ram_low = (
            is_local
            and isinstance(available, (int, float))
            and not isinstance(available, bool)
            and float(available) < min_ram
        )
        if not severe_keys and not ram_low:
            continue
        if is_local:
            local_pressured = True

        entry = store.get_host(state, host)
        cd_until = store.parse_iso(entry.get("pressure_cooldown_until"))
        retry_at = store.parse_iso(entry.get("pressure_retry_after"))
        is_retry = entry.get("pressure_notify_state") == "pending"
        if is_retry and retry_at and now < retry_at:
            continue
        if not is_retry and cd_until and now < cd_until:
            continue

        jobs = node.get("jobs") if isinstance(node.get("jobs"), list) else []
        top_jobs = []
        for job in sorted(
            [j for j in jobs if isinstance(j, dict)],
            key=lambda j: float(j.get("cpu") or 0.0) + float(j.get("ram") or 0.0),
            reverse=True,
        )[:4]:
            label = str(
                job.get("repo") or job.get("agent") or job.get("name") or "workload"
            )[:60]
            top_jobs.append(label)
        reasons = []
        if ram_low:
            reasons.append(
                f"free RAM {float(available):.2f} GiB < {min_ram:.1f} GiB floor"
            )
        if severe_keys:
            reasons.append(f"severe pressure: {', '.join(sorted(severe_keys))}")
        msg = f"Host pressure on {host}: {'; '.join(reasons)}."
        if top_jobs:
            msg += f" Top workloads: {', '.join(top_jobs)}."
        msg += " Skipping Driver wake to avoid adding load."
        alerts.append(
            {
                "host": host,
                "message": msg[:1500],
                "retry": bool(is_retry),
                "_cooldown_seconds": int(cooldown.total_seconds()),
                "_retry_seconds": int(retry_after_delta.total_seconds()),
            }
        )
    return alerts, local_pressured


def _evaluate_thread_rules(
    thread: dict[str, Any],
    entry: dict[str, Any],
    pr_info: dict[str, Any],
    repo_collision_keys: set[str],
    settings: dict[str, Any],
    now: datetime,
    *,
    is_first_sighting: bool = False,
) -> list[dict[str, str]]:
    fired: list[dict[str, str]] = []
    runs = thread.get("runs", [])
    schema_degraded = bool(thread.get("schema_degraded"))
    last_progress = store.parse_iso(entry.get("last_progress_at")) or store.parse_iso(
        thread.get("created_at")
    )
    if pr_info["latest_pr_update"] and (
        last_progress is None or pr_info["latest_pr_update"] > last_progress
    ):
        last_progress = pr_info["latest_pr_update"]
    commit_at = store.parse_iso(thread.get("head_commit_at"))
    if commit_at and (last_progress is None or commit_at > last_progress):
        last_progress = commit_at

    pending_int = store.parse_iso(entry.get("pending_interrupt_followup_at"))
    if pending_int:
        age = _minutes_between(pending_int, now)
        latest_run = runs[-1] if runs else None
        if _has_post_interrupt_activity(thread, pending_int):
            entry["pending_interrupt_followup_at"] = None
        elif (
            age <= INTERRUPTED_WINDOW_MINUTES
            and latest_run
            and latest_run.get("status") in ("interrupted", "cancelled")
        ):
            fired.append(
                {
                    "rule": "interrupted_followup_missing",
                    "severity": "soft",
                    "metrics": (
                        f"status={latest_run['status']} {age:.0f}m after "
                        "interrupt_allowed packet with no follow-up"
                    ),
                }
            )
        elif age > INTERRUPTED_WINDOW_MINUTES:
            entry["pending_interrupt_followup_at"] = None

    if not schema_degraded:
        active = _active_run(runs)
        if active:
            started = store.parse_iso(
                active.get("started_at") or active.get("requested_at")
            )
            elapsed = _minutes_between(started, now)
            pr_updated_since = (
                pr_info["latest_pr_update"]
                and started
                and pr_info["latest_pr_update"] > started
            )
            commit_updated_since = commit_at and started and commit_at > started
            if (
                elapsed >= int(settings["runaway_turn_minutes"])
                and not pr_updated_since
                and not commit_updated_since
            ):
                fired.append(
                    {
                        "rule": "runaway_turn",
                        "severity": "hard",
                        "metrics": (
                            f"active run {elapsed:.0f}m >= "
                            f"{settings['runaway_turn_minutes']}m with 0 PR/commit updates"
                        ),
                    }
                )

        consec_failures = 0
        for run in reversed(runs):
            status = run.get("status")
            if status in ("running", "queued", "preparing", "starting"):
                continue
            if status == "failed":
                consec_failures += 1
            else:
                break
        sig_counts: dict[str, int] = {}
        window_floor = now - timedelta(minutes=int(settings["cancel_window_minutes"]))
        sig_floor = (
            window_floor
            if is_first_sighting
            else max(
                [d for d in (last_progress, window_floor) if d is not None],
                default=window_floor,
            )
        )
        for run in runs:
            if run.get("status") != "failed":
                continue
            err = str(run.get("error_text") or "").strip()
            if not err:
                continue
            ts = store.parse_iso(run.get("completed_at") or run.get("requested_at"))
            if ts is None or ts >= sig_floor:
                sig = _failure_signature(run, thread)
                sig_counts[sig] = sig_counts.get(sig, 0) + 1
        max_sig = max(sig_counts.values(), default=0)
        threshold = int(settings["repeat_failure_count"])
        if consec_failures >= threshold or max_sig >= threshold:
            fired.append(
                {
                    "rule": "repeat_failure_loop",
                    "severity": "hard",
                    "metrics": (
                        f"consecutive_failures={consec_failures} "
                        f"same_signature={max_sig} (threshold {threshold})"
                    ),
                }
            )

        active_since_progress = _active_minutes_since(runs, last_progress, now)
        item_delta = max(
            0,
            int(thread.get("item_count") or 0)
            - int(entry.get("last_progress_items") or 0),
        )
        if active_since_progress >= int(
            settings["spinning_wheels_minutes"]
        ) or item_delta >= int(settings["spinning_wheels_items"]):
            fired.append(
                {
                    "rule": "spinning_wheels",
                    "severity": "soft",
                    "metrics": (
                        f"active_since_progress={active_since_progress:.0f}m "
                        f"item_delta={item_delta} "
                        f"(limits {settings['spinning_wheels_minutes']}m/"
                        f"{settings['spinning_wheels_items']})"
                    ),
                }
            )

        queued_count = sum(1 for r in runs if r.get("status") == "queued")
        window_start = now - timedelta(minutes=int(settings["cancel_window_minutes"]))
        bad_recent = 0
        for r in runs:
            if r.get("status") in FAILURE_LIKE_STATUSES:
                ts = store.parse_iso(r.get("completed_at") or r.get("requested_at"))
                if ts and ts >= window_start:
                    bad_recent += 1
        if queued_count >= int(settings["queue_pileup_count"]) or bad_recent >= int(
            settings["cancel_pileup_count"]
        ):
            fired.append(
                {
                    "rule": "queue_or_cancel_pileup",
                    "severity": "soft",
                    "metrics": (
                        f"queued={queued_count} (limit {settings['queue_pileup_count']}) "
                        f"recent_bad={bad_recent} in {settings['cancel_window_minutes']}m "
                        f"(limit {settings['cancel_pileup_count']})"
                    ),
                }
            )

        last_goal = store.parse_iso(entry.get("last_goal_check_at"))
        last_merged_anchor = pr_info["latest_merged_at"]
        drift_since = max(
            [d for d in (last_goal, last_merged_anchor) if d is not None], default=None
        )
        active_for_drift = _active_minutes_since(runs, drift_since, now)
        if not thread.get("is_delegated_child") and active_for_drift >= int(
            settings["goal_drift_minutes"]
        ):
            fired.append(
                {
                    "rule": "goal_drift_checkpoint",
                    "severity": "soft",
                    "metrics": (
                        f"active_without_milestone={active_for_drift:.0f}m >= "
                        f"{settings['goal_drift_minutes']}m"
                    ),
                }
            )

    if thread["thread_key"] in repo_collision_keys and not thread.get(
        "is_delegated_child"
    ):
        fired.append(
            {
                "rule": "repo_collision",
                "severity": "soft",
                "metrics": (
                    f"conflicting={pr_info['conflicting']} "
                    f"behindBy={pr_info['max_behind']} on {thread['project']}"
                ),
            }
        )

    return fired


def _find_repo_collisions(
    eligible: list[dict[str, Any]],
    pr_infos: dict[str, dict[str, Any]],
    behind_threshold: int,
) -> set[str]:
    by_repo: dict[str, list[dict[str, Any]]] = {}
    for thread in eligible:
        if thread.get("is_delegated_child"):
            continue
        if _active_run(thread.get("runs", [])) is not None:
            by_repo.setdefault(thread["project"], []).append(thread)
    colliding: set[str] = set()
    for _repo, group in by_repo.items():
        if len(group) < 2:
            continue
        has_conflict = any(
            pr_infos[t["thread_key"]]["conflicting"]
            or pr_infos[t["thread_key"]]["max_behind"] >= behind_threshold
            for t in group
        )
        if has_conflict:
            for t in group:
                colliding.add(t["thread_key"])
    return colliding


def _cooldown_allows(
    rule: str,
    severity: str,
    entry: dict[str, Any],
    now: datetime,
) -> bool:
    cooldowns = entry.get("cooldowns") or {}
    own_until = store.parse_iso(cooldowns.get(rule))
    if own_until and now < own_until:
        return False
    if rule == "interrupted_followup_missing":
        return True
    if severity == "hard":
        return True
    for other_rule, until_str in cooldowns.items():
        if other_rule == rule:
            continue
        until = store.parse_iso(until_str)
        if until and now < until and other_rule in HARD_RULES:
            return False
    return True


def _episode_id(thread_key: str, anchor: str) -> str:
    digest = hashlib.sha256(f"{thread_key}:{anchor}".encode("utf-8")).hexdigest()[:10]
    return f"ep-{digest}"


def _incident_id(
    thread_key: str, rule: str, episode_id: str, attempt: int, bucket_iso: str
) -> str:
    digest = hashlib.sha256(
        f"{thread_key}:{rule}:{episode_id}:{attempt}:{bucket_iso}".encode("utf-8")
    ).hexdigest()[:10]
    return f"inc-{digest}"


def evaluate_fleet(
    fleet: dict[str, Any],
    state: dict[str, Any],
    settings: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    drivers = state.get("drivers") or {}
    driver_ids = {
        str(d.get("driver_thread_id"))
        for d in drivers.values()
        if isinstance(d, dict) and d.get("driver_thread_id")
    }
    eligible = filter_eligible_threads(
        fleet.get("threads", []),
        driver_ids=driver_ids,
        now=now,
        include_review_threads=bool(settings["include_review_threads"]),
    )
    pr_infos = {t["thread_key"]: _latest_pr_signals(t) for t in eligible}
    repo_collisions = _find_repo_collisions(
        eligible, pr_infos, int(settings["behind_by_threshold"])
    )

    siblings_by_project: dict[str, list[dict[str, Any]]] = {}
    for t in eligible:
        if not t.get("is_delegated_child"):
            siblings_by_project.setdefault(t["project"], []).append(t)

    resets: list[str] = []
    actions: list[dict[str, Any]] = []
    escalations: list[dict[str, Any]] = []
    max_attempts = int(settings["max_driver_attempts"])
    allow_interrupt = bool(settings["allow_hard_interrupt"])
    retry_after_delta = timedelta(minutes=int(settings["escalation_retry_minutes"]))

    for thread in eligible:
        tkey = thread["thread_key"]
        entry = store.get_thread(state, tkey, thread["project"])
        is_first_sighting = entry.get("last_progress_at") is None
        progressed, _reason = detect_progress_reset(thread, entry, pr_infos[tkey], now)
        if progressed:
            resets.append(tkey)

        fired = _evaluate_thread_rules(
            thread,
            entry,
            pr_infos[tkey],
            repo_collisions,
            settings,
            now,
            is_first_sighting=is_first_sighting,
        )
        if not fired:
            continue

        fired.sort(key=lambda f: (0 if f["severity"] == "hard" else 1, f["rule"]))
        chosen = next(
            (
                f
                for f in fired
                if _cooldown_allows(f["rule"], f["severity"], entry, now)
            ),
            None,
        )
        if chosen is None:
            continue

        rule = chosen["rule"]
        severity = chosen["severity"]
        episode = entry.get("active_episode_id") or _episode_id(
            tkey, str(entry.get("last_progress_at") or now.isoformat())
        )
        entry["active_episode_id"] = episode
        attempts = int(entry.get("failed_interventions") or 0)

        if (
            entry.get("escalated_episode_id") == episode
            and entry.get("escalation_state") == "pending"
        ):
            retry_at = store.parse_iso(entry.get("escalation_retry_after"))
            if retry_at is None or now >= retry_at:
                driver_rec = drivers.get(thread["project"]) or {}
                driver_tid = str(driver_rec.get("driver_thread_id") or "")
                escalations.append(
                    {
                        "thread_key": tkey,
                        "episode_id": episode,
                        "rule": rule,
                        "project": thread["project"],
                        "driver_thread_id": driver_tid,
                        "message": _escalation_message(
                            thread, rule, attempts, chosen["metrics"], driver_tid
                        ),
                    }
                )
            continue

        if (
            entry.get("escalated_episode_id") == episode
            and entry.get("escalation_state") == "sent"
        ):
            continue

        if attempts >= max_attempts and rule != "interrupted_followup_missing":
            driver_rec = drivers.get(thread["project"]) or {}
            driver_tid = str(driver_rec.get("driver_thread_id") or "")
            entry["escalated_episode_id"] = episode
            entry["escalation_state"] = "pending"
            entry["escalation_retry_after"] = store.iso_utc(now + retry_after_delta)
            escalations.append(
                {
                    "thread_key": tkey,
                    "episode_id": episode,
                    "rule": rule,
                    "project": thread["project"],
                    "driver_thread_id": driver_tid,
                    "message": _escalation_message(
                        thread, rule, attempts, chosen["metrics"], driver_tid
                    ),
                }
            )
            continue

        is_child = bool(thread.get("is_delegated_child"))
        auth = (
            "interrupt_allowed"
            if (
                allow_interrupt
                and rule in HARD_RULES
                and not is_child
                and not progressed
            )
            else "queue_only"
        )
        attempt_num = attempts + 1
        bucket = now.strftime("%Y%m%d%H")
        inc_id = _incident_id(tkey, rule, episode, attempt_num, bucket)
        siblings = [
            {
                "thread_id": s["thread_id"],
                "title": s["title"],
                "branch": s["branch"],
                "link": s["link"],
                "conflicting": pr_infos[s["thread_key"]]["conflicting"],
                "behind_by": pr_infos[s["thread_key"]]["max_behind"],
            }
            for s in siblings_by_project.get(thread["project"], [])
            if s["thread_key"] != tkey
        ]
        actions.append(
            {
                "incident_id": inc_id,
                "episode_id": episode,
                "rule": rule,
                "severity": severity,
                "thread_key": tkey,
                "environment_id": thread["environment_id"],
                "thread_id": thread["thread_id"],
                "target_thread_id": thread["target_thread_id"],
                "is_delegated_child": is_child,
                "project": thread["project"],
                "project_path": thread["project_path"],
                "authorization": auth,
                "title": thread["title"][:200],
                "link": thread["link"],
                "metrics": chosen["metrics"],
                "attempt": attempt_num,
                "goal_messages": thread.get("goal_messages", []),
                "recent_messages": thread.get("recent_messages", []),
                "siblings": siblings,
                "history": list(entry.get("history", []))[-5:],
            }
        )

    actions.sort(
        key=lambda a: (0 if a["severity"] == "hard" else 1, a["project"], a["rule"])
    )
    host_alerts, local_host_pressured = evaluate_host_pressure(
        fleet.get("capacity", {}),
        state=state,
        settings=settings,
        now=now,
        local_host_name=str(fleet.get("local_host_name") or ""),
    )

    has_pending_reconcile = any(
        isinstance(d, dict) and (d.get("pending_launch") or d.get("pending_wake"))
        for d in drivers.values()
    )
    daily = state.get("daily_counts") or {}
    has_pending_daily = bool(
        (daily.get("cap_retry_after") and not daily.get("cap_notified"))
        or daily.get("quota_retry_after")
    )
    reconcile_only = (
        not actions
        and not host_alerts
        and not escalations
        and (has_pending_reconcile or has_pending_daily)
    )
    return {
        "eligible_runners": len(eligible),
        "actions": actions,
        "host_alerts": host_alerts,
        "local_host_pressured": local_host_pressured,
        "escalations": escalations,
        "resets": sorted(set(resets)),
        "reconcile_only": reconcile_only,
        "has_actions": bool(actions or host_alerts or escalations or reconcile_only),
    }


def _escalation_message(
    thread: dict[str, Any],
    rule: str,
    attempts: int,
    metrics: str,
    driver_tid: str,
) -> str:
    title = str(thread.get("title") or thread.get("thread_id") or "runner")[:120]
    parts = [
        (
            f't3-watchdog escalated {thread["project"]} runner "{title}" '
            f"after {attempts} Driver attempts with zero progress."
        ),
        f"Rule: {rule} ({metrics[:240]}).",
        f"Runner: {thread.get('link') or thread.get('thread_id')}.",
    ]
    if driver_tid:
        parts.append(f"Driver thread: {driver_tid}.")
    parts.append(
        "Automated Driver wakes are paused for this episode until progress is observed."
    )
    return " ".join(parts)[:1500]
