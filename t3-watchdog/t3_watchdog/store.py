"""Durable locked state store for t3-watchdog."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator

SCHEMA_VERSION = 1
STATE_FILENAME = "watchdog-state.json"
LOCK_FILENAME = "watchdog.lock"


def state_path(directory: Path) -> Path:
    return directory / STATE_FILENAME


def lock_path(directory: Path) -> Path:
    return directory / LOCK_FILENAME


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime | None = None) -> str:
    return (
        (dt or utc_now())
        .astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def parse_iso(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def local_day(dt: datetime | None = None) -> str:
    return (dt or utc_now()).astimezone().date().isoformat()


def default_daily_counts(day: str | None = None) -> dict[str, Any]:
    return {
        "day": day or local_day(),
        "wakes": 0,
        "cap_notified": False,
        "cap_retry_after": None,
        "quota_notified_at": None,
        "quota_retry_after": None,
    }


def default_state() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "last_sweep": None,
        "hosts": {},
        "drivers": {},
        "threads": {},
        "daily_counts": default_daily_counts(),
    }


def default_thread_entry(project: str = "") -> dict[str, Any]:
    return {
        "project": project,
        "last_commit_sha": None,
        "last_pr_head_sha": None,
        "last_pr_merged_count": 0,
        "last_progress_at": None,
        "last_progress_items": 0,
        "last_reset_at": None,
        "last_completed_run_id": None,
        "last_goal_check_at": None,
        "active_episode_id": None,
        "cooldowns": {},
        "failed_interventions": 0,
        "pending_attempt_at": None,
        "pending_interrupt_followup_at": None,
        "escalated_episode_id": None,
        "escalation_state": None,
        "escalation_retry_after": None,
        "history": [],
    }


def default_host_entry() -> dict[str, Any]:
    return {
        "pressure_cooldown_until": None,
        "pressure_notify_state": None,
        "pressure_retry_after": None,
    }


def ensure_daily_rollover(
    state: dict[str, Any], now: datetime | None = None
) -> dict[str, Any]:
    today = local_day(now)
    counts = state.get("daily_counts")
    if not isinstance(counts, dict) or counts.get("day") != today:
        counts = default_daily_counts(today)
        state["daily_counts"] = counts
    counts.setdefault("wakes", 0)
    counts.setdefault("cap_notified", False)
    counts.setdefault("cap_retry_after", None)
    counts.setdefault("quota_notified_at", None)
    counts.setdefault("quota_retry_after", None)
    return counts


def _normalize_state(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return default_state()
    merged = default_state()
    merged["schema_version"] = SCHEMA_VERSION
    if isinstance(raw.get("last_sweep"), dict) or raw.get("last_sweep") is None:
        merged["last_sweep"] = raw.get("last_sweep")
    for key in ("hosts", "drivers", "threads"):
        if isinstance(raw.get(key), dict):
            merged[key] = raw[key]
    if isinstance(raw.get("daily_counts"), dict):
        merged["daily_counts"] = raw["daily_counts"]
    return merged


def _ensure_private_dir(directory: Path) -> None:
    existed = directory.exists()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not existed:
        with contextlib.suppress(OSError):
            directory.chmod(0o700)


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def lock(directory: Path, blocking: bool = True) -> Generator[None, None, None]:
    _ensure_private_dir(directory)
    target = lock_path(directory)
    with open(target, "a+b") as handle:
        with contextlib.suppress(OSError):
            os.chmod(target, 0o600)
        flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(handle.fileno(), flags)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def load(directory: Path, quarantine_corrupt: bool = False) -> dict[str, Any]:
    target = state_path(directory)
    try:
        raw_text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default_state()
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        if quarantine_corrupt:
            stamp = int(time.time())
            corrupt = target.with_name(f"watchdog-state.corrupt-{stamp}.json")
            with contextlib.suppress(OSError):
                os.replace(target, corrupt)
        return default_state()
    return _normalize_state(parsed)


def save(data: dict[str, Any], directory: Path) -> Path:
    _ensure_private_dir(directory)
    target = state_path(directory)
    fd, tmp_name = tempfile.mkstemp(
        dir=directory, prefix=".watchdog-state-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.chmod(tmp_name, 0o600)
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name)
        raise
    _fsync_dir(directory)
    return target


def get_thread(state: dict[str, Any], key: str, project: str = "") -> dict[str, Any]:
    threads = state.setdefault("threads", {})
    entry = threads.get(key)
    if not isinstance(entry, dict):
        entry = default_thread_entry(project)
        threads[key] = entry
    else:
        for field, default_value in default_thread_entry(project).items():
            entry.setdefault(field, default_value)
        if project and not entry.get("project"):
            entry["project"] = project
    return entry


def get_host(state: dict[str, Any], host_name: str) -> dict[str, Any]:
    hosts = state.setdefault("hosts", {})
    entry = hosts.get(host_name)
    if not isinstance(entry, dict):
        entry = default_host_entry()
        hosts[host_name] = entry
    else:
        for field, default_value in default_host_entry().items():
            entry.setdefault(field, default_value)
    return entry


def reset_thread_episode(entry: dict[str, Any]) -> None:
    entry["failed_interventions"] = 0
    entry["active_episode_id"] = None
    entry["pending_attempt_at"] = None
    entry["pending_interrupt_followup_at"] = None
    entry["escalated_episode_id"] = None
    entry["escalation_state"] = None
    entry["escalation_retry_after"] = None
    entry["cooldowns"] = {}


def record_sweep(
    state: dict[str, Any],
    *,
    checked_at: str,
    hosts: dict[str, str],
    eligible_runners: int,
    actions_emitted: int,
    grace_minutes: int,
) -> None:
    state["last_sweep"] = {
        "at": checked_at,
        "hosts": dict(sorted(hosts.items())),
        "eligible_runners": int(eligible_runners),
        "actions_emitted": int(actions_emitted),
        "grace_minutes": int(grace_minutes),
    }


def append_history(
    entry: dict[str, Any], record: dict[str, Any], limit: int = 20
) -> None:
    history = entry.setdefault("history", [])
    if not isinstance(history, list):
        history = []
        entry["history"] = history
    history.append(record)
    if len(history) > limit:
        del history[:-limit]
