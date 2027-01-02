"""Configuration loading, validation, defaults, and path resolution for t3-watchdog."""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

import aidt_paths

PLUGIN_NAME = "t3-watchdog"
TOOL_ROOT = Path(__file__).resolve().parents[1]

DEFAULTS: dict[str, Any] = {
    "t3_home": "~/.t3",
    "t3_bin": None,
    "fallback_project": None,
    "require_t3_context": False,
    "include_review_threads": False,
    "allow_hard_interrupt": False,
    "runaway_turn_minutes": 45,
    "spinning_wheels_minutes": 75,
    "spinning_wheels_items": 120,
    "queue_pileup_count": 3,
    "cancel_pileup_count": 3,
    "cancel_window_minutes": 60,
    "repeat_failure_count": 3,
    "behind_by_threshold": 5,
    "min_free_ram_gib": 4.0,
    "goal_drift_minutes": 180,
    "cooldown_minutes": 30,
    "goal_drift_cooldown_minutes": 180,
    "escalation_retry_minutes": 10,
    "unsure_escalation_minutes": 30,
    "max_driver_attempts": 2,
    "max_drivers_per_sweep": 3,
    "max_wakes_per_day": 30,
    "packet_field_chars": 2500,
    "ssh_timeout_s": 15,
    "watchdog_grace_minutes": 20,
    "driver": {
        "primary_provider": "default",
        "primary_model": "default",
        "primary_options": [],
        "fallback_provider": "fallback",
        "fallback_model": "default",
        "fallback_options": [],
        "min_quota_remaining_pct": 5.0,
    },
    "peers": [],
    "projects": {},
    "capacity_command": None,
    "notifier_command": None,
    "logging": {
        "enabled": False,
        "path": None,
    },
}

_INT_MINS: dict[str, int] = {
    "runaway_turn_minutes": 1,
    "spinning_wheels_minutes": 1,
    "spinning_wheels_items": 1,
    "queue_pileup_count": 1,
    "cancel_pileup_count": 1,
    "cancel_window_minutes": 1,
    "repeat_failure_count": 2,
    "behind_by_threshold": 1,
    "goal_drift_minutes": 1,
    "cooldown_minutes": 1,
    "goal_drift_cooldown_minutes": 1,
    "escalation_retry_minutes": 1,
    "unsure_escalation_minutes": 1,
    "max_driver_attempts": 1,
    "max_drivers_per_sweep": 1,
    "max_wakes_per_day": 1,
    "packet_field_chars": 100,
    "ssh_timeout_s": 1,
    "watchdog_grace_minutes": 5,
}

_BOOL_KEYS = (
    "require_t3_context",
    "include_review_threads",
    "allow_hard_interrupt",
)


class ConfigError(ValueError):
    """Raised when configuration or target path validation fails."""


def default_config_copy() -> dict[str, Any]:
    return copy.deepcopy(DEFAULTS)


def _is_inside(candidate: Path, checkout: Path) -> bool:
    resolved = candidate.resolve()
    root = checkout.resolve()
    return resolved == root or root in resolved.parents


def ensure_outside_checkout(path: Path, label: str) -> Path:
    checkout = aidt_paths.source_checkout(TOOL_ROOT)
    if checkout is not None and _is_inside(path, checkout):
        raise ConfigError(
            f"{label} must not point inside the marketplace checkout: {path}"
        )
    return path


def resolve_paths(
    *,
    config_path: str | Path | None = None,
    data_dir_override: str | Path | None = None,
    t3_home_override: str | None = None,
    logging_path_override: str | None = None,
) -> dict[str, Path]:
    if config_path is not None:
        cfg_file = Path(config_path).expanduser().resolve()
    else:
        cfg_file = aidt_paths.default_config(PLUGIN_NAME)
    if data_dir_override is not None:
        runtime_dir = Path(data_dir_override).expanduser().resolve()
    else:
        runtime_dir = aidt_paths.data_dir(PLUGIN_NAME)
    env_t3 = os.environ.get("T3CODE_HOME")
    raw_t3 = env_t3 or t3_home_override or "~/.t3"
    t3_home = Path(raw_t3).expanduser()
    logs_dir = (
        Path(logging_path_override).expanduser()
        if logging_path_override
        else runtime_dir / "logs"
    )
    return {
        "config": cfg_file,
        "data_dir": runtime_dir,
        "state": runtime_dir / "watchdog-state.json",
        "lock": runtime_dir / "watchdog.lock",
        "logs": logs_dir,
        "t3_home": t3_home,
    }


def _check_int(name: str, value: Any, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"{name} must be an integer >= {minimum}")
    return value


def _check_argv(name: str, value: Any) -> list[str] | None:
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) and item for item in value)
    ):
        raise ConfigError(f"{name} must be null or a non-empty array of strings")
    return list(value)


def _check_str_list(name: str, value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{name} must be an array of strings")
    return list(value)


def _merge_and_validate(
    raw: dict[str, Any], config_base: Path
) -> tuple[dict[str, Any], list[str]]:
    cfg = default_config_copy()
    warnings: list[str] = []
    for key in raw:
        if key not in DEFAULTS:
            warnings.append(f"warning: ignoring unknown config key '{key}'")

    for key in _BOOL_KEYS:
        if key in raw:
            val = raw[key]
            if not isinstance(val, bool):
                raise ConfigError(f"{key} must be a boolean")
            cfg[key] = val

    for key, minimum in _INT_MINS.items():
        if key in raw:
            cfg[key] = _check_int(key, raw[key], minimum)

    if "min_free_ram_gib" in raw:
        val = raw["min_free_ram_gib"]
        if (
            isinstance(val, bool)
            or not isinstance(val, (int, float))
            or float(val) <= 0
        ):
            raise ConfigError("min_free_ram_gib must be a number > 0")
        cfg["min_free_ram_gib"] = float(val)

    for key in ("t3_home",):
        if key in raw:
            if not isinstance(raw[key], str) or not raw[key].strip():
                raise ConfigError(f"{key} must be a non-empty string")
            cfg[key] = str(raw[key].strip())

    for key in ("t3_bin", "fallback_project"):
        if key in raw:
            val = raw[key]
            if val is not None and (not isinstance(val, str) or not val.strip()):
                raise ConfigError(f"{key} must be null or a non-empty string")
            cfg[key] = str(aidt_paths.resolve_in(config_base, val)) if val else None

    if "driver" in raw:
        drv = raw["driver"]
        if not isinstance(drv, dict):
            raise ConfigError("driver must be an object")
        for key in drv:
            if key not in DEFAULTS["driver"]:
                warnings.append(f"warning: ignoring unknown config key 'driver.{key}'")
        for key in (
            "primary_provider",
            "primary_model",
            "fallback_provider",
            "fallback_model",
        ):
            if key in drv:
                if not isinstance(drv[key], str) or not drv[key].strip():
                    raise ConfigError(f"driver.{key} must be a non-empty string")
                cfg["driver"][key] = drv[key].strip()
        for key in ("primary_options", "fallback_options"):
            if key in drv:
                cfg["driver"][key] = _check_str_list(f"driver.{key}", drv[key])
        if "min_quota_remaining_pct" in drv:
            pct = drv["min_quota_remaining_pct"]
            if (
                isinstance(pct, bool)
                or not isinstance(pct, (int, float))
                or float(pct) < 0
            ):
                raise ConfigError(
                    "driver.min_quota_remaining_pct must be a number >= 0"
                )
            cfg["driver"]["min_quota_remaining_pct"] = float(pct)

    if "peers" in raw:
        peers = raw["peers"]
        if not isinstance(peers, list):
            raise ConfigError("peers must be an array of objects")
        normalized_peers: list[dict[str, str]] = []
        for idx, peer in enumerate(peers):
            if not isinstance(peer, dict):
                raise ConfigError(f"peers[{idx}] must be an object")
            name = peer.get("name")
            ssh_host = peer.get("ssh_host")
            if not isinstance(name, str) or not name.strip():
                raise ConfigError(f"peers[{idx}].name must be a non-empty string")
            if not isinstance(ssh_host, str) or not ssh_host.strip():
                raise ConfigError(f"peers[{idx}].ssh_host must be a non-empty string")
            env_id = peer.get("environment_id", "")
            if not isinstance(env_id, str):
                raise ConfigError(f"peers[{idx}].environment_id must be a string")
            t3_home = peer.get("t3_home", "~/.t3")
            if not isinstance(t3_home, str) or not t3_home.strip():
                raise ConfigError(f"peers[{idx}].t3_home must be a non-empty string")
            normalized_peers.append(
                {
                    "name": name.strip(),
                    "environment_id": env_id.strip(),
                    "ssh_host": ssh_host.strip(),
                    "t3_home": t3_home.strip(),
                }
            )
        cfg["peers"] = normalized_peers

    if "projects" in raw:
        projects = raw["projects"]
        if not isinstance(projects, dict):
            raise ConfigError("projects must be an object mapping slug to local path")
        normalized_projects: dict[str, str] = {}
        for slug, path_val in projects.items():
            if not isinstance(slug, str) or not slug.strip():
                raise ConfigError("projects keys must be non-empty strings")
            if not isinstance(path_val, str) or not path_val.strip():
                raise ConfigError(f"projects.{slug} must be a non-empty string")
            normalized_projects[slug.strip().lower()] = str(
                aidt_paths.resolve_in(config_base, path_val.strip())
            )
        cfg["projects"] = normalized_projects

    if "capacity_command" in raw:
        cfg["capacity_command"] = _check_argv(
            "capacity_command", raw["capacity_command"]
        )
    if "notifier_command" in raw:
        cfg["notifier_command"] = _check_argv(
            "notifier_command", raw["notifier_command"]
        )

    if "logging" in raw:
        log_cfg = raw["logging"]
        if not isinstance(log_cfg, dict):
            raise ConfigError("logging must be an object")
        for key in log_cfg:
            if key not in DEFAULTS["logging"]:
                warnings.append(f"warning: ignoring unknown config key 'logging.{key}'")
        if "enabled" in log_cfg:
            if not isinstance(log_cfg["enabled"], bool):
                raise ConfigError("logging.enabled must be a boolean")
            cfg["logging"]["enabled"] = log_cfg["enabled"]
        if "path" in log_cfg:
            p = log_cfg["path"]
            if p is not None and (not isinstance(p, str) or not p.strip()):
                raise ConfigError("logging.path must be null or a non-empty string")
            cfg["logging"]["path"] = (
                str(aidt_paths.resolve_in(config_base, p.strip())) if p else None
            )

    return cfg, warnings


def load_config(
    config_path: str | Path | None = None,
    *,
    warn_stderr: bool = True,
) -> tuple[dict[str, Any], Path, list[str], bool]:
    """Load config JSON, returning (config, path, warnings, exists)."""
    explicit = config_path is not None
    target = (
        Path(config_path).expanduser().resolve()
        if explicit
        else aidt_paths.default_config(PLUGIN_NAME)
    )
    if not target.is_file():
        if explicit:
            raise ConfigError(f"config file not found: {target}")
        return default_config_copy(), target, [], False
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"failed to read config {target}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"config file must contain a JSON object: {target}")
    cfg, warnings = _merge_and_validate(raw, target.parent)
    if warn_stderr:
        for line in warnings:
            print(line, file=sys.stderr)
    return cfg, target, warnings, True


def diff_from_defaults(cfg: dict[str, Any]) -> list[str]:
    """Return dotted config keys whose effective values differ from built-in defaults."""
    changed: list[str] = []
    for key, default_val in DEFAULTS.items():
        cur_val = cfg.get(key)
        if isinstance(default_val, dict) and isinstance(cur_val, dict):
            for sub_key, sub_def in default_val.items():
                if cur_val.get(sub_key) != sub_def:
                    changed.append(f"{key}.{sub_key}")
        elif cur_val != default_val:
            changed.append(key)
    return sorted(changed)


def init_config(
    *,
    config_path: str | Path | None = None,
    data_dir_override: str | Path | None = None,
    force: bool = False,
) -> tuple[Path, Path, bool]:
    """Create config.json from defaults and ensure the runtime data directory exists."""
    paths = resolve_paths(config_path=config_path, data_dir_override=data_dir_override)
    cfg_file = ensure_outside_checkout(paths["config"], "config path")
    runtime_dir = ensure_outside_checkout(paths["data_dir"], "data directory")
    runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cfg_file.exists() and not force:
        return cfg_file, runtime_dir, False
    cfg_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    cfg_file.write_text(json.dumps(DEFAULTS, indent=2) + "\n", encoding="utf-8")
    try:
        cfg_file.chmod(0o600)
    except OSError:
        pass
    return cfg_file, runtime_dir, True
