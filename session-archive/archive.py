#!/usr/bin/env python3
"""Claude Code JSONL archiver."""

from __future__ import annotations

import argparse
import atexit
import contextlib
import email.utils
import errno
import fcntl
import gzip
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

import s3


TOOL_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOL_ROOT / "lib"))
import aidt_paths  # noqa: E402

CHECKOUT_ROOT = aidt_paths.source_checkout(TOOL_ROOT)

TOOL_NAME = "session-archive"
DEFAULT_MIRROR_ROOT = aidt_paths.data_dir(TOOL_NAME)
CONFIG_PATH = aidt_paths.default_config(TOOL_NAME)
DEFAULT_REPORT_DIR = DEFAULT_MIRROR_ROOT / "report"
DEFAULT_LOG_DIR = DEFAULT_MIRROR_ROOT / "logs"

DEFAULT_CONFIG = {
    "local": True,
    "harnesses": {
        "claude-code": {"enabled": True},
        "pi": {"enabled": True},
        "codex": {"enabled": True},
        "copilot": {"enabled": True},
        "opencode": {"enabled": True},
    },
    "hosts": [],
    "sinks": [
        {"name": "local-mirror", "type": "local", "enabled": True},
        {
            "name": "s3-compatible",
            "type": "s3",
            "enabled": False,
            "endpoint_env": "AI_ARCHIVE_S3_ENDPOINT_URL",
            "bucket_env": "AI_ARCHIVE_S3_BUCKET",
            "access_key_env": "AI_ARCHIVE_S3_ACCESS_KEY_ID",
            "secret_key_env": "AI_ARCHIVE_S3_SECRET_ACCESS_KEY",
            "region_env": "AI_ARCHIVE_S3_REGION",
        },
    ],
    "logging": {
        "enabled": False,
    },
}
LASTSYNC_PATH = DEFAULT_MIRROR_ROOT / ".lastsync"
LASTSYNC_TTL_SECONDS = 24 * 3600
S3_LEDGER_DIR = DEFAULT_MIRROR_ROOT / "s3-ledger"
REMOTE_PROJECTS_ROOT = "~/.claude/projects"
REMOTE_PROJECTS_ROOT_SHELL = "$HOME/.claude/projects"
LOCAL_PROJECTS_ROOT = Path("~/.claude/projects").expanduser()
LOCAL_PI_SESSIONS_ROOT = Path("~/.pi/agent/sessions").expanduser()
REMOTE_PI_SESSIONS_ROOT_SHELL = "$HOME/.pi/agent/sessions"
LOCAL_CODEX_SESSIONS_ROOT = Path("~/.codex/sessions").expanduser()
REMOTE_CODEX_SESSIONS_ROOT_SHELL = "$HOME/.codex/sessions"
# Copilot CLI keeps auth tokens in ~/.copilot/config.json; the harness root must
# stay at session-state/, whose JSONL files are only per-session event logs.
LOCAL_COPILOT_SESSIONS_ROOT = Path("~/.copilot/session-state").expanduser()
REMOTE_COPILOT_SESSIONS_ROOT_SHELL = "$HOME/.copilot/session-state"
COPILOT_EVENTS_FILE = "events.jsonl"
COPILOT_EVENTS_DEPTH = 2  # <session-dir>/events.jsonl
OPENCODE_DB = "opencode.db"


def _xdg_data_home() -> Path:
    raw = os.environ.get("XDG_DATA_HOME", "")
    return Path(raw if os.path.isabs(raw) else "~/.local/share").expanduser()


LOCAL_OPENCODE_DB_PATH = _xdg_data_home() / "opencode" / OPENCODE_DB
# The remote side falls back to ~/.local/share, see REMOTE_EXPAND_PY and _SH.
REMOTE_OPENCODE_DB_PATH_SHELL = f"$XDG_DATA_HOME/opencode/{OPENCODE_DB}"
MIRROR_ROOT = DEFAULT_MIRROR_ROOT
SSH_AUTO_OPTS = {"StrictHostKeyChecking": "accept-new", "ConnectTimeout": "5"}
# ssh appends 17 characters while it creates a control socket, and macOS allows
# 103 in total.
SSH_SOCKET_MAX = 86
SSH_PROBE_TIMEOUT = 15
SSH_ENUM_TIMEOUT = 60
SSH_DOWNLOAD_TIMEOUT = 300
LOCAL_SNAPSHOT_TIMEOUT = 30

# --output sentinels for argparse nargs='?' semantics.
_OUTPUT_NONE = object()
_OUTPUT_DEFAULT = object()


class ConfigError(Exception):
    """Invalid session-archive config."""


class HostError(Exception):
    """A single host failed, but other hosts may continue."""


class RemoteSourceMissing(FileNotFoundError):
    """The remote snapshot command confirmed the source is missing."""


class DamagedObject(s3.S3Error):
    """A downloaded object is not the archive its metadata describes."""


class InvalidSidecar(HostError):
    """A regular sidecar file contains invalid metadata."""


@dataclass(frozen=True)
class HarnessDefinition:
    id: str
    kind: str
    default_local_path: Path
    default_remote_path: str
    config_path_key: str


HARNESS_CLAUDE_CODE = "claude-code"
HARNESS_PI = "pi"
HARNESS_CODEX = "codex"
HARNESS_COPILOT = "copilot"
HARNESS_OPENCODE = "opencode"
HARNESS_ORDER = [
    HARNESS_CLAUDE_CODE,
    HARNESS_PI,
    HARNESS_CODEX,
    HARNESS_COPILOT,
    HARNESS_OPENCODE,
]
HARNESS_DEFINITIONS: dict[str, HarnessDefinition] = {
    HARNESS_CLAUDE_CODE: HarnessDefinition(
        id=HARNESS_CLAUDE_CODE,
        kind="jsonl",
        default_local_path=LOCAL_PROJECTS_ROOT,
        default_remote_path=REMOTE_PROJECTS_ROOT_SHELL,
        config_path_key="root",
    ),
    HARNESS_PI: HarnessDefinition(
        id=HARNESS_PI,
        kind="jsonl",
        default_local_path=LOCAL_PI_SESSIONS_ROOT,
        default_remote_path=REMOTE_PI_SESSIONS_ROOT_SHELL,
        config_path_key="root",
    ),
    HARNESS_CODEX: HarnessDefinition(
        id=HARNESS_CODEX,
        kind="jsonl",
        default_local_path=LOCAL_CODEX_SESSIONS_ROOT,
        default_remote_path=REMOTE_CODEX_SESSIONS_ROOT_SHELL,
        config_path_key="root",
    ),
    HARNESS_COPILOT: HarnessDefinition(
        id=HARNESS_COPILOT,
        kind="jsonl",
        default_local_path=LOCAL_COPILOT_SESSIONS_ROOT,
        default_remote_path=REMOTE_COPILOT_SESSIONS_ROOT_SHELL,
        config_path_key="root",
    ),
    HARNESS_OPENCODE: HarnessDefinition(
        id=HARNESS_OPENCODE,
        kind="sqlite",
        default_local_path=LOCAL_OPENCODE_DB_PATH,
        default_remote_path=REMOTE_OPENCODE_DB_PATH_SHELL,
        config_path_key="db_path",
    ),
}


@dataclass(frozen=True)
class HarnessConfig:
    definition: HarnessDefinition
    enabled: bool = True
    local_path: Path | None = None
    remote_path: str | None = None
    configured_path: bool = False

    @property
    def id(self) -> str:
        return self.definition.id

    @property
    def kind(self) -> str:
        return self.definition.kind

    @property
    def path_key(self) -> str:
        return self.definition.config_path_key


@dataclass(frozen=True)
class Host:
    name: str
    slug: str
    ssh: str | None
    local: bool
    source_root: Path | None = None
    fixture: bool = False


@dataclass(frozen=True)
class Config:
    hosts: list[Host]
    harnesses: dict[str, HarnessConfig]
    logging_enabled: bool = False
    log_dir: Path = DEFAULT_LOG_DIR
    s3_env: dict[str, str] | None = None
    overrides: tuple[str, ...] = ()


def _warn_unknown_keys(
    data: dict[str, object], allowed: set[str], prefix: str = ""
) -> None:
    for key in sorted(set(data.keys()) - allowed):
        label = f"{prefix}.{key}" if prefix else key
        print(f"warning: unknown config key '{label}' ignored", file=sys.stderr)


def _mkdir_0700(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


def _ensure_mirror_dir(path: Path, root: Path) -> None:
    """Create mirror directories with mode 0700 regardless of umask."""
    _mkdir_0700(root)
    rel = path.relative_to(root)
    cur = root
    for part in rel.parts:
        cur = cur / part
        if not cur.exists():
            cur.mkdir(mode=0o700, exist_ok=True)
            cur.chmod(0o700)


@dataclass(frozen=True)
class SourceFile:
    rel_path: str
    size: int
    mtime_ns: int | None = None


@dataclass
class HarnessStats:
    status: str = "pending"
    files_seen: int = 0
    files_downloaded: int = 0
    # The source is now shorter than the archive, so the archive was kept.
    files_kept_longer: int = 0
    files_uploaded: int = 0
    files_s3_backstop_downloaded: int = 0
    bytes_pushed: int = 0
    errors: list[dict[str, str]] | None = None

    def add_error(self, phase: str, msg: str, path: str = "") -> None:
        if self.errors is None:
            self.errors = []
        self.errors.append({"phase": phase, "path": path, "msg": msg})
        self.status = "error"

    def to_json(self) -> dict[str, object]:
        errors = self.errors or []
        body: dict[str, object] = {
            "status": self.status,
            "files_seen": self.files_seen,
            "files_downloaded": self.files_downloaded,
            "files_kept_longer": self.files_kept_longer,
            "files_uploaded": self.files_uploaded,
            "files_s3_backstop_downloaded": self.files_s3_backstop_downloaded,
            "bytes_pushed": self.bytes_pushed,
            "errors": errors[-50:],
        }
        if len(errors) > 50:
            body["truncated"] = True
        return body


@dataclass
class HostStats:
    started: str
    completed: str | None = None
    files_seen: int = 0
    files_downloaded: int = 0
    files_uploaded: int = 0
    files_s3_backstop_downloaded: int = 0
    bytes_pushed: int = 0
    errors: list[dict[str, str]] | None = None
    harnesses: dict[str, HarnessStats] = field(default_factory=dict)
    opencode_source_verified: bool = False
    # S3 legs outcome: "disabled", "ok", "errors: N", or "skipped: <reason>".
    s3: str = "disabled"

    def harness(self, harness_id: str) -> HarnessStats:
        if harness_id not in self.harnesses:
            self.harnesses[harness_id] = HarnessStats()
        return self.harnesses[harness_id]

    def add_error(
        self, phase: str, msg: str, path: str = "", harness: str | None = None
    ) -> None:
        if self.errors is None:
            self.errors = []
        entry = {"phase": phase, "path": path, "msg": msg}
        if harness:
            entry["harness"] = harness
            self.harness(harness).add_error(phase, msg, path)
        self.errors.append(entry)

    def to_json(self) -> dict[str, object]:
        errors = self.errors or []
        truncated = len(errors) > 50
        body: dict[str, object] = {
            "started": self.started,
            "completed": self.completed,
            "files_seen": self.files_seen,
            "files_downloaded": self.files_downloaded,
            "files_uploaded": self.files_uploaded,
            "files_s3_backstop_downloaded": self.files_s3_backstop_downloaded,
            "bytes_pushed": self.bytes_pushed,
            "s3": self.s3,
            "harnesses": {
                harness_id: stats.to_json()
                for harness_id, stats in sorted(self.harnesses.items())
            },
            "errors": errors[-50:],
        }
        if truncated:
            body["truncated"] = True
        return body


def slugify_host(name: str) -> str:
    name = name.strip().lower()
    name = re.sub(r"[^a-z0-9-]+", "-", name)
    name = name.strip("-")
    return name or "unknown"


def load_config(
    path: Path | None = None,
    *,
    warn_self_reference: bool = True,
    require_hosts: bool = True,
) -> Config:
    raw = _read_json_config(path or CONFIG_PATH, allow_missing=path is None)
    path = path or CONFIG_PATH
    if not isinstance(raw, dict):
        raise ConfigError("config root must be an object")

    _warn_unknown_keys(
        raw,
        {"local", "sources", "harnesses", "hosts", "external", "sinks", "logging"},
    )
    _validate_provider_types(raw)
    _require_local_sink(raw)

    if "local" in raw:
        local_enabled = raw.get("local", True)
    else:
        local_enabled = _local_source_enabled(raw)
    if not isinstance(local_enabled, bool):
        raise ConfigError("config field 'local' must be a boolean")

    _apply_local_sink_path(raw, path.parent)
    harnesses = _load_harness_config(raw, path.parent)

    external = raw.get("hosts", raw.get("external", []))
    if not isinstance(external, list):
        raise ConfigError("config field 'hosts' must be an array")

    hosts: list[Host] = []
    seen: dict[str, str] = {}
    for fixture_host in _fixture_source_hosts(raw, path.parent):
        if fixture_host.slug in seen:
            raise ConfigError(f"host name collision for slug {fixture_host.slug!r}")
        hosts.append(fixture_host)
        seen[fixture_host.slug] = f"fixture source {fixture_host.name!r}"
    if local_enabled:
        local_name = socket.gethostname()
        local_slug = slugify_host(local_name)
        if local_slug in seen:
            raise ConfigError(f"host name collision for slug {local_slug!r}")
        hosts.append(Host(name=local_name, slug=local_slug, ssh=None, local=True))
        seen[local_slug] = f"local hostname {local_name!r}"

    for index, entry in enumerate(external):
        if not isinstance(entry, dict):
            raise ConfigError(f"hosts[{index}] must be an object")
        _warn_unknown_keys(entry, {"name", "ssh", "enabled"}, f"hosts[{index}]")
        enabled = entry.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError(f"hosts[{index}].enabled must be a boolean")
        if not enabled:
            continue
        name = entry.get("name")
        ssh = entry.get("ssh")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"hosts[{index}].name must be a non-empty string")
        if not isinstance(ssh, str) or not ssh.strip():
            raise ConfigError(f"hosts[{index}].ssh must be a non-empty string")
        slug = slugify_host(name)
        if slug in seen:
            # A config copied across machines can list this machine under hosts;
            # local already owns this name, so skip the benign self-reference.
            # Another spelling with the same slug may be a different machine.
            if (
                local_enabled
                and name.strip().casefold() == local_name.strip().casefold()
            ):
                if warn_self_reference:
                    print(
                        f"session-archive: hosts[{index}].name matches local hostname — skipping self-reference",
                        file=sys.stderr,
                    )
                continue
            raise ConfigError(
                f"host name collision for slug {slug!r}: {seen[slug]} and hosts[{index}].name {name!r}"
            )
        seen[slug] = f"hosts[{index}].name {name!r}"
        hosts.append(
            Host(
                name=name,
                slug=slug,
                ssh=augment_ssh_command(ssh, f"hosts[{index}].ssh"),
                local=False,
            )
        )

    if require_hosts and not hosts:
        raise ConfigError("config has no enabled hosts")
    logging_enabled, log_dir = _load_logging_config(raw, path.parent)
    s3_env = _load_s3_env_config(raw)

    overrides: list[str] = []
    if local_enabled is not True:
        overrides.append("local")
    if external:
        overrides.append("hosts")
    if any(h.fixture for h in hosts):
        overrides.append("sources")
    for harness_id in HARNESS_ORDER:
        hcfg = harnesses[harness_id]
        if not hcfg.enabled or hcfg.configured_path:
            overrides.append(f"harnesses.{harness_id}")
    if MIRROR_ROOT != DEFAULT_MIRROR_ROOT:
        overrides.append("sinks.local.path")
    if s3_env is not None:
        overrides.append("sinks.s3")
    if logging_enabled:
        overrides.append("logging.enabled")
    if log_dir != DEFAULT_LOG_DIR:
        overrides.append("logging.path")

    return Config(
        hosts=hosts,
        harnesses=harnesses,
        logging_enabled=logging_enabled,
        log_dir=log_dir,
        s3_env=s3_env,
        overrides=tuple(overrides),
    )


def _provider_unavailable(entry: dict) -> bool:
    return entry.get("optional") is True and entry.get("available") is False


def _validate_provider_types(raw: dict[str, object]) -> None:
    allowed_keys = {
        "sources": {
            "name",
            "type",
            "enabled",
            "local",
            "path",
            "optional",
            "available",
        },
        "sinks": {
            "name",
            "type",
            "enabled",
            "path",
            "optional",
            "available",
            "endpoint_env",
            "bucket_env",
            "access_key_env",
            "secret_key_env",
            "region_env",
        },
    }
    for section, allowed in (
        ("sources", {"claude-code", "fixture"}),
        ("sinks", {"local", "s3"}),
    ):
        entries = raw.get(section)
        if entries is None:
            continue
        if not isinstance(entries, list):
            raise ConfigError(f"config field {section!r} must be an array")
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise ConfigError(f"{section}[{index}] must be an object")
            _warn_unknown_keys(entry, allowed_keys[section], f"{section}[{index}]")
            default_enabled = (
                False if (section == "sinks" and entry.get("type") == "s3") else True
            )
            enabled = entry.get("enabled", default_enabled)
            if not isinstance(enabled, bool):
                raise ConfigError(f"{section}[{index}].enabled must be a boolean")
            if enabled is False:
                continue
            provider_type = entry.get("type")
            if _provider_unavailable(entry):
                continue
            if not isinstance(provider_type, str) or provider_type not in allowed:
                allowed_text = ", ".join(sorted(allowed))
                raise ConfigError(
                    f"unsupported enabled {section}[{index}].type {provider_type!r}; expected one of: {allowed_text}"
                )


def _load_harness_config(
    raw: dict[str, object], base_dir: Path
) -> dict[str, HarnessConfig]:
    harnesses_raw = raw.get("harnesses", {})
    if harnesses_raw in ({}, None):
        harnesses_raw = {}
    if not isinstance(harnesses_raw, dict):
        raise ConfigError("config field 'harnesses' must be an object")

    configs: dict[str, HarnessConfig] = {}
    for harness_id in HARNESS_ORDER:
        definition = HARNESS_DEFINITIONS[harness_id]
        entry = harnesses_raw.get(harness_id, {})
        if entry in ({}, None):
            entry = {}
        if not isinstance(entry, dict):
            raise ConfigError(f"harnesses.{harness_id} must be an object")
        _warn_unknown_keys(
            entry, {"enabled", "root", "path", "db_path"}, f"harnesses.{harness_id}"
        )
        enabled = entry.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError(f"harnesses.{harness_id}.enabled must be a boolean")
        path_key = definition.config_path_key
        raw_path = entry.get(path_key)
        if raw_path is None and "path" in entry:
            raw_path = entry.get("path")
        if raw_path is not None and (
            not isinstance(raw_path, str)
            or not raw_path.strip()
            or any(ord(c) < 0x20 for c in raw_path)
        ):
            raise ConfigError(
                f"harnesses.{harness_id}.{path_key} must be a non-empty string path"
            )
        if definition.kind == "sqlite" and "root" in entry:
            raise ConfigError(
                f"harnesses.{harness_id}.root is not supported; use db_path"
            )
        if definition.kind == "jsonl" and "db_path" in entry:
            raise ConfigError(
                f"harnesses.{harness_id}.db_path is not supported; use root"
            )
        local_path = None
        remote_path = None
        configured_path = raw_path is not None
        if raw_path is not None:
            local_path = _resolve_config_path(raw_path, base_dir)
            remote_path = raw_path
        configs[harness_id] = HarnessConfig(
            definition=definition,
            enabled=enabled,
            local_path=local_path,
            remote_path=remote_path,
            configured_path=configured_path,
        )

    for harness_id in harnesses_raw:
        if harness_id not in HARNESS_DEFINITIONS:
            allowed = ", ".join(HARNESS_ORDER)
            raise ConfigError(
                f"unsupported harness {harness_id!r}; expected one of: {allowed}"
            )
    return configs


def _resolve_config_path(raw_path: str, base_dir: Path) -> Path:
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = (base_dir / path).resolve()
    return path


def _load_s3_env_config(raw: dict[str, object]) -> dict[str, str] | None:
    sinks = raw.get("sinks")
    if not isinstance(sinks, list):
        return None
    for sink in sinks:
        if not isinstance(sink, dict) or _provider_unavailable(sink):
            continue
        if sink.get("type") != "s3" or sink.get("enabled", False) is not True:
            continue
        out = {
            "endpoint_url": str(sink.get("endpoint_env", "AI_ARCHIVE_S3_ENDPOINT_URL")),
            "bucket": str(sink.get("bucket_env", "AI_ARCHIVE_S3_BUCKET")),
            "access_key": str(
                sink.get("access_key_env", "AI_ARCHIVE_S3_ACCESS_KEY_ID")
            ),
            "secret_key": str(
                sink.get("secret_key_env", "AI_ARCHIVE_S3_SECRET_ACCESS_KEY")
            ),
            "region": str(sink.get("region_env", "AI_ARCHIVE_S3_REGION")),
        }
        return out
    return None


def _load_logging_config(raw: dict[str, object], base_dir: Path) -> tuple[bool, Path]:
    logging_raw = raw.get("logging", {})
    if logging_raw in ({}, None):
        return False, DEFAULT_LOG_DIR
    if not isinstance(logging_raw, dict):
        raise ConfigError("config field 'logging' must be an object")
    _warn_unknown_keys(logging_raw, {"enabled", "path"}, "logging")
    enabled = logging_raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigError("config field 'logging.enabled' must be a boolean")
    raw_path = logging_raw.get("path", str(DEFAULT_LOG_DIR))
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ConfigError("config field 'logging.path' must be a non-empty string")
    return enabled, aidt_paths.resolve_in(base_dir, raw_path)


def _fixture_source_hosts(raw: dict[str, object], base_dir: Path) -> list[Host]:
    sources = raw.get("sources")
    if not isinstance(sources, list):
        return []
    hosts: list[Host] = []
    for index, source in enumerate(sources):
        if not isinstance(source, dict) or _provider_unavailable(source):
            continue
        if source.get("type") != "fixture" or source.get("enabled", True) is False:
            continue
        name = source.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"sources[{index}].name must be a non-empty string")
        raw_path = source.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ConfigError(f"sources[{index}].path must be a non-empty string")
        source_root = Path(raw_path).expanduser()
        if not source_root.is_absolute():
            source_root = (base_dir / source_root).resolve()
        hosts.append(
            Host(
                name=name,
                slug=slugify_host(name),
                ssh=None,
                local=True,
                source_root=source_root,
                fixture=True,
            )
        )
    return hosts


def _local_source_enabled(raw: dict[str, object]) -> bool:
    sources = raw.get("sources")
    if not isinstance(sources, list):
        return True
    for source in sources:
        if not isinstance(source, dict) or _provider_unavailable(source):
            continue
        if source.get("type") == "claude-code" and source.get("local", False):
            return bool(source.get("enabled", True))
    return False


def _require_local_sink(raw: dict[str, object]) -> None:
    """Refuse a config that turns the mirror off, since every sync writes it."""
    local = [
        sink
        for sink in raw.get("sinks") or []
        if sink.get("type") == "local" and not _provider_unavailable(sink)
    ]
    if local and not any(sink.get("enabled", True) for sink in local):
        raise ConfigError(
            "the local sink cannot be disabled: every sync writes the local "
            "mirror, and S3 uploads are made from it. Set its 'path' to keep the "
            "mirror elsewhere, or stop running sync to archive nothing"
        )


def _apply_local_sink_path(raw: dict[str, object], base_dir: Path) -> None:
    sinks = raw.get("sinks")
    if not isinstance(sinks, list):
        return
    for sink in sinks:
        if not isinstance(sink, dict) or _provider_unavailable(sink):
            continue
        if sink.get("type") != "local" or sink.get("enabled", True) is False:
            continue
        path = sink.get("path")
        if isinstance(path, str) and path.strip():
            set_archive_root(
                str(aidt_paths.resolve_in(base_dir, path)), source="sinks[].path"
            )
        return


def augment_ssh_command(ssh_prefix: str, field: str = "ssh") -> str:
    try:
        parts = shlex.split(ssh_prefix)
    except ValueError as exc:
        raise ConfigError(f"{field} is not a valid shell command: {exc}") from exc
    if not parts or parts[0] != "ssh":
        return ssh_prefix
    # ssh keeps the first value given for an option, so an option the user set in
    # the command is left out.
    defaults: list[str] = []
    for option, value in SSH_AUTO_OPTS.items():
        given = re.compile(rf"(-\w*o)?\s*{option}[\s=]", re.IGNORECASE)
        if not any(given.match(part) for part in parts[1:]):
            defaults += ["-o", f"{option}={value}"]
    return " ".join(
        shlex.quote(os.path.expanduser(part))
        for part in [parts[0], *defaults, *parts[1:]]
    )


_SSH_SOCKETS: dict[str, str] = {}  # ssh command -> socket, "" when not shared


def _choose_ssh_socket(argv: list[str]) -> str:
    """Return a private control socket path, or "" to leave connections alone."""
    if any(
        arg.startswith("-S")
        or re.match(r"(-o)?\s*control(master|path|persist)\b", arg, re.IGNORECASE)
        for arg in argv
    ):
        return ""
    try:
        resolved = subprocess.run(
            [argv[0], "-G", *argv[1:]],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=SSH_PROBE_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    # The user's own ssh_config may already share connections.
    if resolved.returncode or re.search(
        r"^control(path |master (?!false|no))", resolved.stdout, re.MULTILINE
    ):
        return ""
    for base in dict.fromkeys((tempfile.gettempdir(), "/tmp")):
        # ssh expands % and $ in the path and splits it at spaces.
        if not re.fullmatch(r"[\w./+-]+", base, re.ASCII):
            continue
        if len(f"{base}/ai-ssh-12345678/s") > SSH_SOCKET_MAX:
            continue
        try:
            folder = tempfile.mkdtemp(prefix="ai-ssh-", dir=base)  # mode 0700
        except OSError:
            continue
        atexit.register(_close_ssh, f"{folder}/s")
        return f"{folder}/s"
    return ""


def _close_ssh(control_socket: str) -> None:
    if os.path.exists(control_socket):
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                ["ssh", "-o", f"ControlPath={control_socket}", "-O", "exit", "x"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
    shutil.rmtree(os.path.dirname(control_socket), ignore_errors=True)


def ssh_argv(ssh_prefix: str) -> list[str]:
    """Split a host's ssh command, adding a shared connection when possible."""
    argv = shlex.split(ssh_prefix)
    if argv[:1] != ["ssh"]:
        return argv
    if ssh_prefix not in _SSH_SOCKETS:
        _SSH_SOCKETS[ssh_prefix] = _choose_ssh_socket(argv)
    control_socket = _SSH_SOCKETS[ssh_prefix]
    if not control_socket:
        return argv
    shared = [argv[0], "-o", f"ControlPath={control_socket}", *argv[1:]]
    if not os.path.exists(control_socket):
        # Open the connection in a call of its own: in older OpenSSH the
        # background master keeps the caller's stderr pipe open.
        options = ["-o", "ControlMaster=auto", "-o", "ControlPersist=60"]
        if "serveralive" not in ssh_prefix.lower():
            # Drop a dead connection instead of stalling every later command.
            options += ["-o", "ServerAliveInterval=15"]
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                [shared[0], *options, *shared[1:], "true"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=SSH_PROBE_TIMEOUT,
            )
        if not os.path.exists(control_socket):
            _SSH_SOCKETS[ssh_prefix] = ""
            return argv
    return shared


def _read_json_config(path: Path, *, allow_missing: bool = False) -> object:
    try:
        with os.fdopen(_regular_file(path.resolve()), encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError as exc:
        if allow_missing and not path.is_symlink():
            return DEFAULT_CONFIG
        raise ConfigError(
            f"missing config: {path}. Run `session-archive init` to create "
            f"{CONFIG_PATH} or pass --config PATH."
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc
    except (OSError, HostError) as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc


def enumerate_local(
    root: Path = LOCAL_PROJECTS_ROOT,
    limit: int | None = None,
    max_depth: int | None = None,
    errors: list[str] | None = None,
) -> list[SourceFile]:
    """List `*.jsonl` under root; max_depth bounds the path parts of a result.

    Unreadable entries are added to `errors`, or raise HostError without it.
    """

    def failed(path: object, exc: OSError) -> None:
        if isinstance(exc, FileNotFoundError):
            return  # deleted during the scan
        message = f"local enumerate failed for {path}: {exc}"
        if errors is None:
            raise HostError(message) from exc
        errors.append(message)

    files: list[SourceFile] = []
    if not root.exists():
        return files
    stack = [(root, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if max_depth is None or depth + 1 < max_depth:
                                stack.append((Path(entry.path), depth + 1))
                        elif entry.is_file(
                            follow_symlinks=False
                        ) and entry.name.endswith(".jsonl"):
                            path = Path(entry.path)
                            metadata = entry.stat(follow_symlinks=False)
                            files.append(
                                SourceFile(
                                    path.relative_to(root).as_posix(),
                                    metadata.st_size,
                                    metadata.st_mtime_ns,
                                )
                            )
                            if limit is not None and len(files) >= limit:
                                return files
                    except OSError as exc:
                        failed(entry.path, exc)
        except OSError as exc:
            failed(current, exc)
    return files


REMOTE_EXPAND_PY = r"""
def expand_remote_path(path):
    home = os.environ.get("HOME", "")
    data_home = os.environ.get("XDG_DATA_HOME", "")
    if not os.path.isabs(data_home):
        data_home = home + "/.local/share"
    for prefix, value in (("~", home), ("$HOME", home), ("$XDG_DATA_HOME", data_home)):
        if path == prefix:
            return value
        if path.startswith(prefix + "/"):
            return value + path[len(prefix):]
    return path
"""


# Exit status of a remote listing that lacks some unreadable entries.
ENUM_PARTIAL = 4

REMOTE_ENUM_PY = (
    r"""
import os
import sys
import stat

root_arg = sys.argv[1] if len(sys.argv) > 1 else "~/.claude/projects"
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 0
max_depth = int(sys.argv[3]) if len(sys.argv) > 3 else 0
emitted = 0
"""
    + REMOTE_EXPAND_PY
    + r"""

root = expand_remote_path(root_arg)
if not os.path.isdir(root):
    sys.exit(0)
failed = False
def report_walk_error(exc):
    global failed
    if not isinstance(exc, FileNotFoundError):
        failed = True
        sys.stderr.write(ascii(str(exc)) + "\n")

for dirpath, dirnames, files in os.walk(root, onerror=report_walk_error):
    rel_dir = os.path.relpath(dirpath, root)
    depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
    if max_depth and depth + 1 >= max_depth:
        dirnames[:] = []
    for filename in files:
        if not filename.endswith(".jsonl"):
            continue
        path = os.path.join(dirpath, filename)
        try:
            stat_result = os.lstat(path)
            if not stat.S_ISREG(stat_result.st_mode):
                continue
            size = stat_result.st_size
            rel = os.path.relpath(path, root)
        except OSError as exc:
            report_walk_error(exc)
            continue
        # Bytes, since a name that is not valid UTF-8 cannot be written as text.
        record = f"{size}\t{stat_result.st_mtime_ns}\t{rel}\0"
        sys.stdout.buffer.write(os.fsencode(record))
        emitted += 1
        if limit and emitted >= limit:
            sys.exit(0)
if failed:
    sys.exit(4)
""".strip()
)


REMOTE_ENUM_SH = r"""
root="$1"
limit="${2:-0}"
max_depth="${3:-0}"
count=0
case "$root" in
  "~") root="$HOME" ;;
  "~/"*) root="$HOME/${root#\~/}" ;;
  '$HOME') root="$HOME" ;;
  '$HOME/'*) root="$HOME/${root#\$HOME/}" ;;
esac
[ -d "$root" ] || exit 0
while [ "${root%/}" != "$root" ] && [ "$root" != "/" ]; do
  root=${root%/}
done
# No name can contain "/./", so a line without this prefix continues a name that
# holds a newline. That needs neither find -print0 nor read -d.
prefix="${root%/}/./"
if [ "$max_depth" -gt 0 ]; then
  set -- -maxdepth "$max_depth"
else
  set --
fi
now=$(date +%s)
emit() {
  if ! info=$(stat -c '%s %Y' "$path" 2>/dev/null); then
    if ! info=$(stat -f '%z %m' "$path" 2>/dev/null); then
      [ -e "$path" ] || return 0
      printf 'cannot stat %s\n' "$path" >&2
      failed=1
      return 0
    fi
  fi
  mtime=${info#* }
  # stat gives whole seconds. Report the time only when a later edit must
  # change it; an empty time makes the caller download the file again.
  if [ "$mtime" -lt "$now" ] 2>/dev/null; then
    mtime="${mtime}000000000"
  else
    mtime=
  fi
  printf '%s\t%s\t%s\000' "${info%% *}" "$mtime" "${path#"$prefix"}"
  count=$((count + 1))
  if [ "$limit" -gt 0 ] && [ "$count" -ge "$limit" ]; then
    exit 0
  fi
}
# The last line carries the exit status of find.
(find -H "${prefix%/}" "$@" -type f -name '*.jsonl' -print; printf '%s/%s\n' "$prefix" "$?") |
{
  path=
  failed=0
  while IFS= read -r line; do
    case "$line" in
      "$prefix"*) ;;
      *)
        path="$path
$line"
        continue
        ;;
    esac
    [ -z "$path" ] || emit
    path=$line
    case "$line" in
      "$prefix"/*)
        [ "$failed" -eq 0 ] && [ "${line#"$prefix/"}" -eq 0 ] || exit 4
        exit 0
        ;;
    esac
  done
  exit 1
}
""".strip()


def enumerate_remote(
    ssh_prefix: str,
    root: str = REMOTE_PROJECTS_ROOT_SHELL,
    limit: int | None = None,
    max_depth: int | None = None,
    errors: list[str] | None = None,
) -> list[SourceFile]:
    """List a remote root; `errors` works as in enumerate_local."""
    argv = ssh_argv(ssh_prefix)
    try:
        # Run it: macOS without developer tools has a python3 that only fails.
        probe = subprocess.run(
            [
                *argv,
                f"sh -c {shlex.quote('python3 -I -c pass >/dev/null 2>&1')}",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=SSH_PROBE_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise HostError(
            f"remote python probe timed out after {SSH_PROBE_TIMEOUT}s"
        ) from exc
    if probe.returncode == 0:
        try:
            result = subprocess.run(
                [
                    *argv,
                    f"python3 -I - {shlex.quote(root)} {int(limit or 0)} {int(max_depth or 0)}",
                ],
                input=REMOTE_ENUM_PY,
                text=True,
                errors="surrogateescape",
                capture_output=True,
                check=False,
                timeout=SSH_ENUM_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            raise HostError(
                f"remote enumeration timed out after {SSH_ENUM_TIMEOUT}s"
            ) from exc
    else:
        try:
            result = subprocess.run(
                [
                    *argv,
                    f"sh -s -- {shlex.quote(root)} {int(limit or 0)} {int(max_depth or 0)}",
                ],
                input=f"{REMOTE_ENUM_SH}\n",
                text=True,
                errors="surrogateescape",
                capture_output=True,
                check=False,
                timeout=SSH_ENUM_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            raise HostError(
                f"remote fallback enumeration timed out after {SSH_ENUM_TIMEOUT}s"
            ) from exc
    if result.returncode != 0:
        stderr = result.stderr.strip() or f"exit {result.returncode}"
        if result.returncode != ENUM_PARTIAL or errors is None:
            raise HostError(f"remote enumeration failed: {stderr}")
        errors.append(f"remote enumeration is incomplete: {stderr}")
    return parse_manifest(result.stdout)


def parse_manifest(stdout: str) -> list[SourceFile]:
    """Parse NUL-terminated `size, mtime, path` records separated by tabs."""
    files: list[SourceFile] = []
    *records, rest = stdout.split("\0")
    if rest:
        raise HostError(f"invalid manifest ending: {rest!r}")
    for record in records:
        try:
            size_text, mtime_text, rel_path = record.split("\t", 2)
            size = int(size_text)
            mtime_ns = int(mtime_text) if mtime_text else None
        except ValueError as exc:
            raise HostError(f"invalid manifest record: {record!r}") from exc
        # Control characters are rejected per file, by _safe_relative_path.
        rel = Path(rel_path)
        if rel.is_absolute() or ".." in rel.parts:
            raise HostError(f"unsafe manifest path: {rel_path!r}")
        files.append(SourceFile(rel_path=rel_path, size=size, mtime_ns=mtime_ns))
    return files


# Used inside $(...), where Bash 3.2 (the macOS sh) needs the opening parentheses.
REMOTE_EXPAND_SH = r"""
case "$1" in
  ("~") printf '%s\n' "$HOME" ;;
  ("~/"*) printf '%s\n' "$HOME/${1#\~/}" ;;
  ('$HOME') printf '%s\n' "$HOME" ;;
  ('$HOME/'*) printf '%s\n' "$HOME/${1#\$HOME/}" ;;
  ('$XDG_DATA_HOME/'*)
    case "$XDG_DATA_HOME" in
      (/*) printf '%s\n' "$XDG_DATA_HOME/${1#\$XDG_DATA_HOME/}" ;;
      (*) printf '%s\n' "$HOME/.local/share/${1#\$XDG_DATA_HOME/}" ;;
    esac ;;
  (*) printf '%s\n' "$1" ;;
esac
""".strip()


def remote_abs_path(rel_path: str) -> str:
    return f"{REMOTE_PROJECTS_ROOT_SHELL}/{rel_path}"


def remote_cat_argv(
    ssh_prefix: str, rel_path: str, root: str = REMOTE_PROJECTS_ROOT_SHELL
) -> list[str]:
    script = f'root=$({REMOTE_EXPAND_SH}); path="$root/$2"; '
    script += '[ -f "$path" ] && [ ! -L "$path" ] && cat "$path"'
    # Pass one shell-quoted remote command to OpenSSH; separate argv after the
    # host are not shell-escaped by ssh itself.
    return [
        *ssh_argv(ssh_prefix),
        f"sh -c {shlex.quote(script)} sh {shlex.quote(root)} {shlex.quote(rel_path)}",
    ]


def remote_path_exists(ssh_prefix: str, path: str, kind: str) -> bool:
    test_op = "-d" if kind == "dir" else "-f"
    script = f'root=$({REMOTE_EXPAND_SH}); [ {test_op} "$root" ]'
    try:
        result = subprocess.run(
            [
                *ssh_argv(ssh_prefix),
                f"sh -c {shlex.quote(script)} sh {shlex.quote(path)}",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=SSH_PROBE_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise HostError(
            f"remote {kind} probe timed out after {SSH_PROBE_TIMEOUT}s"
        ) from exc
    except OSError as exc:
        raise HostError(f"could not start remote {kind} probe: {exc}") from exc
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    stderr = result.stderr.decode("utf-8", errors="replace").strip()
    detail = f": {stderr}" if stderr else ""
    raise HostError(f"remote {kind} probe failed for configured path{detail}")


def _path_is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def set_archive_root(path: str | None, source: str = "--archive-root") -> None:
    global MIRROR_ROOT
    root = Path(path).expanduser() if path else MIRROR_ROOT
    if not root.is_absolute():
        root = (Path.cwd() / root).resolve()
    if root.is_symlink():
        raise ConfigError(f"{source} must not traverse symlinks")
    resolved = root.resolve()
    if CHECKOUT_ROOT is not None and _path_is_relative_to(resolved, CHECKOUT_ROOT):
        origin = source if path else "configured archive root"
        raise ConfigError(
            f"{origin} inside this repo is refused; use a path outside it"
        )
    MIRROR_ROOT = root


def _safe_relative_path(rel_path: str) -> Path:
    rel = Path(rel_path)
    if (
        rel.is_absolute()
        or ".." in rel.parts
        or not rel.name
        or any(ord(c) < 0x20 for c in rel_path)
    ):
        raise HostError(f"unsafe relative path: {rel_path!r}")
    return rel


def _under_root(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _ensure_safe_mirror_output(final_path: Path) -> None:
    if MIRROR_ROOT.exists() and MIRROR_ROOT.is_symlink():
        raise HostError("archive root must not traverse symlinks")
    root = MIRROR_ROOT.resolve()
    try:
        final_path.relative_to(MIRROR_ROOT)
    except ValueError as exc:
        raise HostError(
            f"mirror output outside archive root: {final_path.name}"
        ) from exc
    for ancestor in (final_path.parent, *final_path.parent.parents):
        if ancestor == MIRROR_ROOT or ancestor == MIRROR_ROOT.parent:
            break
        if ancestor.exists() and ancestor.is_symlink():
            raise HostError(f"unsafe symlinked mirror directory: {ancestor.name}")
    _ensure_mirror_dir(final_path.parent, MIRROR_ROOT)
    if not _under_root(final_path.parent.resolve(), root):
        raise HostError(f"mirror output outside archive root: {final_path.name}")
    if final_path.exists() and final_path.is_symlink():
        raise HostError(f"unsafe symlinked mirror file: {final_path.name}")


def is_copilot_events_path(rel_path: str) -> bool:
    """Copilot session dirs also hold agent artifacts and file snapshots; only
    each session's own `<session-dir>/events.jsonl` log is archived."""
    parts = PurePosixPath(rel_path).parts
    return len(parts) == COPILOT_EVENTS_DEPTH and parts[1] == COPILOT_EVENTS_FILE


def _mirror_name_rules() -> tuple[bool, bool]:
    """Probe the mounted archive volume, which can differ from the host OS."""
    if MIRROR_ROOT.is_symlink():
        raise HostError("archive root must not traverse symlinks")
    MIRROR_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".names-", dir=MIRROR_ROOT) as tmp:
        probe = Path(tmp)
        (probe / "A").touch()
        (probe / "\u00e9").touch()
        return (probe / "a").exists(), (probe / "e\u0301").exists()


def _mirror_rewrites_names() -> bool:
    """Whether listings return another spelling of a stored name, as on HFS+."""
    MIRROR_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".names-", dir=MIRROR_ROOT) as tmp:
        (Path(tmp) / "\u00e9").touch()
        return os.listdir(tmp) != ["\u00e9"]


def _mirror_conflicts(destinations: dict[str, Path]) -> set[str]:
    """Reject all spellings of a collision before deciding skips or starting writes."""
    if not destinations:
        return set()
    fold, normalize = _mirror_name_rules()
    if not fold and not normalize:
        return set()

    def key(name: str) -> str:
        if fold:
            name = name.casefold()
        return unicodedata.normalize("NFD", name) if normalize else name

    rewrites = normalize and _mirror_rewrites_names()

    def stored(name: str) -> str:
        return unicodedata.normalize("NFD", name) if rewrites else name

    # Compare each directory component, too. Merging two session directories
    # would silently change their identity even with disjoint file names.
    existing = {}
    spellings = {}
    aliases = set()
    for path in destinations.values():
        parent = MIRROR_ROOT
        for part in path.relative_to(MIRROR_ROOT).parts:
            if parent not in existing:
                existing[parent] = (
                    {key(name): name for name in os.listdir(parent)}
                    if not parent.is_symlink() and parent.is_dir()
                    else {}
                )
            slot = (parent, key(part))
            if (
                stored(existing[parent].get(slot[1], part)) != stored(part)
                or spellings.setdefault(slot, part) != part
            ):
                aliases.add(slot)
            parent = parent / part
            if parent.is_symlink():
                break

    rejected = set()
    for source, path in destinations.items():
        parent = MIRROR_ROOT
        for part in path.relative_to(MIRROR_ROOT).parts:
            if (parent, key(part)) in aliases:
                rejected.add(source)
                break
            parent = parent / part
    return rejected


def mirror_path_for_harness(
    host_slug: str, harness_id: str, rel_path: str, root: Path | None = None
) -> Path:
    root = root or MIRROR_ROOT
    rel = _safe_relative_path(rel_path)
    if harness_id == HARNESS_CLAUDE_CODE:
        return root / "hosts" / host_slug / "projects" / rel.parent / f"{rel.name}.gz"
    if harness_id in {HARNESS_PI, HARNESS_CODEX, HARNESS_COPILOT}:
        return (
            root
            / "hosts"
            / host_slug
            / "harnesses"
            / harness_id
            / "sessions"
            / rel.parent
            / f"{rel.name}.gz"
        )
    raise HostError(f"unsupported JSONL harness for mirror path: {harness_id}")


def mirror_path(host_slug: str, rel_path: str, root: Path | None = None) -> Path:
    return mirror_path_for_harness(host_slug, HARNESS_CLAUDE_CODE, rel_path, root)


def opencode_mirror_path(host_slug: str, root: Path | None = None) -> Path:
    root = root or MIRROR_ROOT
    return (
        root
        / "hosts"
        / host_slug
        / "harnesses"
        / HARNESS_OPENCODE
        / "latest"
        / f"{OPENCODE_DB}.gz"
    )


# Older snapshots kept beside the latest one, named after their content.
OPENCODE_KEPT = re.compile(r"opencode-kept-[0-9a-f]{16}\.db\.gz")
# Rows that hold session history. OpenCode rewrites its other tables freely.
OPENCODE_HISTORY_TABLES = ("session", "message", "part", "session_message")


def _is_latest_snapshot(path: Path) -> bool:
    return path.name == f"{OPENCODE_DB}.gz"


def size_sidecar(path: Path) -> Path:
    return path.with_name(f"{path.name}.size")


def hash_sidecar(path: Path) -> Path:
    return path.with_name(f"{path.name}.sha256")


def source_mtime_sidecar(path: Path) -> Path:
    return path.with_name(f"{path.name}.source-mtime")


def s3_base_sidecar(path: Path) -> Path:
    """Digest of the OpenCode snapshot last known to be in S3.

    Empty means unknown. While it differs from the local snapshot, the mirror
    may hold the only copy, so S3 must not replace it. S3_BASE_COMPARED after
    the digest means that later local snapshots were compared with that one.
    Versions that did not compare them wrote the digest alone.
    """
    return path.with_name(f"{path.name}.s3-base")


def _regular_file(path: Path, flags: int = os.O_RDONLY) -> int:
    try:
        fd = os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise HostError(f"unsafe symlink: {path}") from exc
        raise
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            return fd
        raise HostError(f"not a regular file: {path}")
    except BaseException:
        os.close(fd)
        raise


def _atomic_text_write(path: Path, text: str, encoding: str = "utf-8") -> None:
    fd, name = tempfile.mkstemp(prefix=f"{path.name}.tmp.", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def read_hash_sidecar(path: Path) -> str | None:
    sidecar = hash_sidecar(path)
    try:
        with os.fdopen(_regular_file(sidecar), encoding="ascii") as handle:
            text = handle.read().strip()
    except FileNotFoundError:
        return None
    except UnicodeError as exc:
        raise InvalidSidecar(f"invalid hash sidecar {sidecar}") from exc
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise InvalidSidecar(f"invalid hash sidecar {sidecar}")
    return text


def write_hash_sidecar(final_path: Path, digest: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise HostError(f"invalid sha256 digest for {final_path}")
    sidecar = hash_sidecar(final_path)
    _ensure_safe_mirror_output(sidecar)
    _atomic_text_write(sidecar, f"{digest}\n", "ascii")


S3_BASE_COMPARED = " compared"


def _read_s3_base_record(path: Path) -> tuple[str | None, bool]:
    try:
        with os.fdopen(_regular_file(s3_base_sidecar(path)), encoding="ascii") as f:
            text = f.read().strip()
    except FileNotFoundError:
        return None, False
    except (OSError, HostError, UnicodeError):
        return "", False
    match = re.fullmatch(rf"([0-9a-f]{{64}})({S3_BASE_COMPARED})?", text)
    return (match[1], bool(match[2])) if match else ("", False)


def read_s3_base(path: Path) -> str | None:
    """Return None when no base was ever recorded, "" when it is unknown."""
    return _read_s3_base_record(path)[0]


def write_s3_base(final_path: Path, digest: str | None) -> None:
    sidecar = s3_base_sidecar(final_path)
    _ensure_safe_mirror_output(sidecar)
    text = f"{digest}{S3_BASE_COMPARED}" if digest else ""
    _atomic_text_write(sidecar, f"{text}\n", "ascii")


def _track_s3_base(final_path: Path) -> None:
    # Runs before a source snapshot is published, so an interrupted run
    # cannot leave it looking like one that S3 may replace. Without a readable
    # local snapshot, S3 may hold history that was never compared.
    base = read_s3_base(final_path)
    metadata = _gzip_metadata(final_path, with_hash=True)
    if base is None or metadata is None:
        write_s3_base(final_path, None)
    elif base == metadata[1]:
        # Still the uploaded snapshot, so the coming comparison covers S3's copy.
        write_s3_base(final_path, base)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_sidecar_size(path: Path) -> int | None:
    sidecar = size_sidecar(path)
    try:
        with os.fdopen(_regular_file(sidecar), encoding="ascii") as handle:
            text = handle.read().strip()
    except FileNotFoundError:
        return None
    except UnicodeError as exc:
        raise InvalidSidecar(f"invalid size sidecar {sidecar}") from exc
    try:
        size = int(text)
        if size < 0:
            raise ValueError("negative size")
        return size
    except ValueError as exc:
        raise InvalidSidecar(f"invalid size sidecar {sidecar}: {exc}") from exc


def _gzip_metadata(path: Path, *, with_hash: bool) -> tuple[int, str | None] | None:
    count = 0
    digest = hashlib.sha256() if with_hash else None
    try:
        with os.fdopen(_regular_file(path), "rb") as raw:
            if raw.peek(2)[:2] != b"\x1f\x8b":
                return None
            with gzip.GzipFile(fileobj=raw) as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    count += len(chunk)
                    if digest is not None:
                        digest.update(chunk)
    except (OSError, EOFError, HostError, zlib.error):
        return None
    return count, digest.hexdigest() if digest is not None else None


def gzip_uncompressed_size(path: Path) -> int | None:
    metadata = _gzip_metadata(path, with_hash=False)
    return metadata[0] if metadata is not None else None


def needs_download(
    remote_size: int, local_gz_path: Path, source: SourceFile | None = None
) -> bool:
    if not local_gz_path.is_file():
        return True
    try:
        local_size = read_sidecar_size(local_gz_path)
    except InvalidSidecar:
        local_size = None
    if local_size is None or local_size > remote_size:
        # A shorter source may be truncated, so a readable longer archive stays
        # even when its size sidecar is missing or wrong.
        actual_size = gzip_uncompressed_size(local_gz_path)
        return actual_size is None or actual_size <= remote_size
    if local_size < remote_size:
        return True
    if source is None:
        return gzip_uncompressed_size(local_gz_path) != local_size
    if source.mtime_ns is None:
        # The remote could not prove that a same-size file is unchanged.
        return True
    try:
        with os.fdopen(
            _regular_file(source_mtime_sidecar(local_gz_path)), encoding="ascii"
        ) as handle:
            if handle.read().strip() != str(source.mtime_ns):
                return True
        return gzip_uncompressed_size(local_gz_path) != local_size
    except (FileNotFoundError, UnicodeError):
        return True


def _archive_is_longer(local_gz_path: Path, source_size: int) -> bool:
    """Whether a file that needs no download was kept for being longer."""
    try:
        return read_sidecar_size(local_gz_path) != source_size
    except InvalidSidecar:
        return True


def atomic_gzip_from_stream(source, final_path: Path, expected_size: int = 0) -> int:
    tmp_path, tmp_sidecar, count = write_gzip_temps(source, final_path)
    if count < expected_size:
        tmp_path.unlink(missing_ok=True)
        tmp_sidecar.unlink(missing_ok=True)
        raise HostError(
            f"local download truncated: expected at least {expected_size}, got {count}"
        )
    promote_gzip_temps(final_path, tmp_path, tmp_sidecar)
    return count


def write_gzip_temps(source, final_path: Path) -> tuple[Path, Path, int]:
    _ensure_safe_mirror_output(final_path)
    fd, name = tempfile.mkstemp(prefix=f"{final_path.name}.tmp.", dir=final_path.parent)
    tmp_path = Path(name)
    tmp_sidecar = size_sidecar(tmp_path)
    count = 0
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb") as gz:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    count += len(chunk)
                    gz.write(chunk)
            raw.flush()
            os.fsync(raw.fileno())
        _atomic_text_write(tmp_sidecar, f"{count}\n", "ascii")
    except Exception:
        for path in (tmp_path, tmp_sidecar):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        raise
    return tmp_path, tmp_sidecar, count


def promote_gzip_temps(final_path: Path, tmp_path: Path, tmp_sidecar: Path) -> None:
    try:
        # A failed publication must leave missing metadata, never old metadata
        # that could identify the replacement gzip as another snapshot.
        size = size_sidecar(final_path)
        size.unlink(missing_ok=True)
        hash_sidecar(final_path).unlink(missing_ok=True)
        source_mtime_sidecar(final_path).unlink(missing_ok=True)
        os.replace(tmp_path, final_path)
        os.replace(tmp_sidecar, size)
    finally:
        tmp_path.unlink(missing_ok=True)
        tmp_sidecar.unlink(missing_ok=True)


def download_local(
    rel_path: str,
    final_path: Path,
    root: Path = LOCAL_PROJECTS_ROOT,
    expected_size: int = 0,
) -> int:
    rel = _safe_relative_path(rel_path)
    source_path = root / rel
    if source_path.is_symlink() or not source_path.is_file():
        raise HostError(f"unsafe local source file: {rel_path!r}")
    if not _under_root(source_path.resolve(), root.resolve()):
        raise HostError(f"local source outside root: {rel_path!r}")
    with os.fdopen(_regular_file(source_path), "rb") as source:
        return atomic_gzip_from_stream(source, final_path, expected_size)


@contextlib.contextmanager
def _receive_remote_gzip(
    argv: list[str], final_path: Path, payload: bytes | None = None
):
    # A separate file lets SSH write diagnostics while we stream its stdout.
    with contextlib.ExitStack() as stack:
        diagnostics = stack.enter_context(tempfile.TemporaryFile())
        try:
            process = stack.enter_context(
                subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE
                    if payload is not None
                    else subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=diagnostics,
                )
            )
        except OSError as exc:
            raise HostError(f"could not start remote download: {exc}") from exc
        assert process.stdout is not None
        timed_out = threading.Event()

        def kill_on_timeout() -> None:
            timed_out.set()
            process.kill()

        timer = threading.Timer(SSH_DOWNLOAD_TIMEOUT, kill_on_timeout)
        timer.start()
        try:
            if payload is not None:
                assert process.stdin is not None
                try:
                    with process.stdin:
                        process.stdin.write(payload)
                except BrokenPipeError:
                    pass
            tmp_path, tmp_sidecar, count = write_gzip_temps(process.stdout, final_path)
            try:
                process.stdout.close()
                returncode = process.wait()
                timer.cancel()
                diagnostics.seek(max(0, diagnostics.tell() - 65536))
                stderr = diagnostics.read().decode("utf-8", errors="replace").strip()
                if timed_out.is_set():
                    raise HostError(
                        f"remote download timed out after {SSH_DOWNLOAD_TIMEOUT}s"
                    )
                yield tmp_path, tmp_sidecar, count, returncode, stderr
            finally:
                tmp_path.unlink(missing_ok=True)
                tmp_sidecar.unlink(missing_ok=True)
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()


def download_remote(
    ssh_prefix: str,
    rel_path: str,
    final_path: Path,
    expected_size: int,
    root: str = REMOTE_PROJECTS_ROOT_SHELL,
) -> int:
    with _receive_remote_gzip(
        remote_cat_argv(ssh_prefix, rel_path, root), final_path
    ) as received:
        tmp_path, tmp_sidecar, count, returncode, stderr = received
        if returncode != 0:
            detail = f": {stderr}" if stderr else ""
            raise HostError(
                f"remote download failed for {rel_path!r}: exit {returncode}{detail}"
            )
        if count < expected_size:
            raise HostError(
                f"remote download truncated for {rel_path!r}: expected at least {expected_size}, got {count}"
            )
        promote_gzip_temps(final_path, tmp_path, tmp_sidecar)
        return count


def copy_file_to_gzip(source_path: Path, final_path: Path) -> int:
    with source_path.open("rb") as source:
        counter = CountingReader(source)
        atomic_gzip_from_stream(counter, final_path)
        return counter.count


def write_snapshot_to_archive(
    snapshot_path: Path, final_path: Path, digest: str
) -> int:
    count = copy_file_to_gzip(snapshot_path, final_path)
    write_hash_sidecar(final_path, digest)
    return count


def create_sqlite_snapshot(source_path: Path, tmp_dir: Path) -> tuple[Path, int, str]:
    if not source_path.is_file():
        raise FileNotFoundError(source_path)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".opencode-snapshot.", suffix=".db", dir=tmp_dir
    )
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        os.close(fd)
        fd = -1
        source_uri = f"{source_path.resolve().as_uri()}?mode=ro"
        deadline = time.monotonic() + LOCAL_SNAPSHOT_TIMEOUT

        def watch_deadline(_status: int, _remaining: int, _total: int) -> None:
            if time.monotonic() >= deadline:
                raise HostError("local OpenCode snapshot timed out")

        with contextlib.closing(
            sqlite3.connect(source_uri, uri=True, timeout=0.1)
        ) as src:
            with contextlib.closing(sqlite3.connect(tmp_path, timeout=0.1)) as dst:
                src.backup(dst, pages=128, progress=watch_deadline, sleep=0.05)
        size = tmp_path.stat().st_size
        digest = sha256_file(tmp_path)
        return tmp_path, size, digest
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        if fd >= 0:
            os.close(fd)


def _snapshot_is_current(path: Path, size: int, digest: str) -> bool:
    try:
        existing_digest = read_hash_sidecar(path)
    except InvalidSidecar:
        return False
    if existing_digest != digest or _gzip_metadata(path, with_hash=True) != (
        size,
        digest,
    ):
        return False
    try:
        existing_size = read_sidecar_size(path)
    except InvalidSidecar:
        existing_size = None
    if existing_size != size:
        write_size_sidecar(path, size)
    return True


def _unpack_snapshot(path: Path, folder: Path) -> Path:
    fd, name = tempfile.mkstemp(prefix=".opencode-snapshot.", suffix=".db", dir=folder)
    try:
        with os.fdopen(fd, "wb") as out, os.fdopen(_regular_file(path), "rb") as raw:
            with gzip.GzipFile(fileobj=raw) as stream:
                shutil.copyfileobj(stream, out, 1024 * 1024)
    except BaseException:
        os.unlink(name)
        raise
    return Path(name)


def _snapshot_covers(new_db: Path, old_db: Path) -> bool:
    """Whether every session, message and part of old_db is also in new_db."""

    def uri(path: Path) -> str:
        # immutable keeps SQLite from creating WAL files beside the snapshot.
        return f"{path.resolve().as_uri()}?mode=ro&immutable=1"

    try:
        with contextlib.closing(sqlite3.connect(uri(old_db), uri=True)) as conn:
            conn.execute("ATTACH ? AS new", (uri(new_db),))
            rows = conn.execute(
                "SELECT name FROM main.sqlite_master WHERE type='table'"
            )
            tables = {name for (name,) in rows}
            if "session" not in tables:
                return False
            return not any(
                conn.execute(
                    f"SELECT 1 FROM main.{table} AS old WHERE NOT EXISTS "
                    f"(SELECT 1 FROM new.{table} AS n WHERE n.id = old.id) LIMIT 1"
                ).fetchone()
                for table in OPENCODE_HISTORY_TABLES
                if table in tables
            )
    except sqlite3.Error:
        return False


def _copy_beside(source: Path, kept: Path) -> None:
    _ensure_safe_mirror_output(kept)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{kept.name}.tmp.", dir=kept.parent)
    try:
        with os.fdopen(fd, "wb") as out, source.open("rb") as raw:
            shutil.copyfileobj(raw, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp_name, kept)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def _keep_superseded_snapshot(
    old_gz: Path, new: Path, new_digest: str, final_path: Path
) -> Path | None:
    """Before `new` replaces `old_gz`, keep a copy if history would be lost.

    `new` is a database or a gzip of one. Returns the copy, or None when `new`
    holds everything. Snapshots that cannot be compared are kept.
    """
    if not old_gz.is_file() or old_gz.stat().st_size == 0:
        return None
    folder = final_path.parent
    old_db = new_db = None
    try:
        try:
            old_db = _unpack_snapshot(old_gz, folder)
        except (gzip.BadGzipFile, EOFError, zlib.error):
            with contextlib.suppress(InvalidSidecar):
                if read_hash_sidecar(old_gz) == new_digest:
                    return None
            # Not named .gz, since neither S3 nor a reader can use it.
            name = f"opencode-kept-{sha256_file(old_gz)[:16]}.db.damaged"
        else:
            digest = sha256_file(old_db)
            if digest == new_digest:
                return None
            if new.name.endswith(".db"):
                covered = _snapshot_covers(new, old_db)
            else:
                new_db = _unpack_snapshot(new, folder)
                covered = _snapshot_covers(new_db, old_db)
            if covered:
                return None
            name = f"opencode-kept-{digest[:16]}.db.gz"
        kept = folder / name
        if old_db is None or _gzip_metadata(kept, with_hash=True) != (
            old_db.stat().st_size,
            digest,
        ):
            _copy_beside(old_gz, kept)
            if old_db is not None:
                write_size_sidecar(kept, old_db.stat().st_size)
                write_hash_sidecar(kept, digest)
        print(
            f"opencode: the new snapshot lacks archived history, kept the old one as {kept}",
            flush=True,
        )
        return kept
    finally:
        for path in (old_db, new_db):
            if path is not None:
                path.unlink(missing_ok=True)


def mirror_opencode_local(source_path: Path, final_path: Path) -> tuple[bool, int, str]:
    _ensure_safe_mirror_output(final_path)
    snapshot_path: Path | None = None
    try:
        snapshot_path, size, digest = create_sqlite_snapshot(
            source_path, final_path.parent
        )
        _track_s3_base(final_path)
        if _snapshot_is_current(final_path, size, digest):
            return False, size, digest
        _keep_superseded_snapshot(final_path, snapshot_path, digest, final_path)
        write_snapshot_to_archive(snapshot_path, final_path, digest)
        return True, size, digest
    finally:
        if snapshot_path is not None:
            snapshot_path.unlink(missing_ok=True)


REMOTE_OPENCODE_BACKUP_PY = (
    r"""
import hashlib
import os
import pathlib
import shutil
import sqlite3
import sys
import tempfile

raw_path = sys.argv[1]
"""
    + REMOTE_EXPAND_PY
    + r"""

path = pathlib.Path(expand_remote_path(raw_path))
if not path.is_file():
    sys.stderr.write("SESSION_ARCHIVE_OPENCODE_MISSING\n")
    sys.exit(3)
fd = -1
tmp_name = None
try:
    fd, tmp_name = tempfile.mkstemp(prefix=f".session-archive-opencode.{sys.argv[2]}.", suffix=".db")
    os.fchmod(fd, 0o600)
    os.close(fd)
    fd = -1
    tmp_path = pathlib.Path(tmp_name)
    with sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True) as src:
        with sqlite3.connect(tmp_path) as dst:
            src.backup(dst)
    digest = hashlib.sha256()
    size = 0
    with tmp_path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
            sys.stdout.buffer.write(chunk)
    sys.stdout.flush()
    sys.stderr.write(f"SESSION_ARCHIVE_OPENCODE_META\t{size}\t{digest.hexdigest()}\n")
finally:
    if fd >= 0:
        os.close(fd)
    if tmp_name:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
""".strip()
)


def remote_opencode_argv(ssh_prefix: str, db_path: str, run_id: str) -> list[str]:
    return [
        *ssh_argv(ssh_prefix),
        f"python3 -I - {shlex.quote(db_path)} {shlex.quote(run_id)}",
    ]


def best_effort_remote_opencode_cleanup(ssh_prefix: str, run_id: str) -> None:
    pattern = shlex.quote(f".session-archive-opencode.{run_id}.") + "*.db"
    script = f'rm -f "${{TMPDIR:-/tmp}}"/{pattern} /tmp/{pattern}'
    try:
        subprocess.run(
            [*ssh_argv(ssh_prefix), f"sh -c {shlex.quote(script)}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=SSH_PROBE_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return


def mirror_opencode_remote(
    ssh_prefix: str, db_path: str, final_path: Path
) -> tuple[bool, int, str]:
    run_id = uuid.uuid4().hex
    try:
        with _receive_remote_gzip(
            remote_opencode_argv(ssh_prefix, db_path, run_id),
            final_path,
            REMOTE_OPENCODE_BACKUP_PY.encode("utf-8"),
        ) as received:
            tmp_path, tmp_sidecar, count, returncode, stderr = received
            if returncode == 3 and "SESSION_ARCHIVE_OPENCODE_MISSING" in stderr:
                raise RemoteSourceMissing(db_path)
            if returncode != 0:
                detail = f": {stderr}" if stderr else ""
                raise HostError(
                    f"remote OpenCode backup failed: exit {returncode}{detail}"
                )
            size, digest = _parse_remote_opencode_meta(stderr)
            if count != size:
                raise HostError(
                    f"remote OpenCode backup size mismatch: {count} != {size}"
                )
            _track_s3_base(final_path)
            if _snapshot_is_current(final_path, size, digest):
                return False, size, digest
            _keep_superseded_snapshot(final_path, tmp_path, digest, final_path)
            promote_gzip_temps(final_path, tmp_path, tmp_sidecar)
            write_hash_sidecar(final_path, digest)
            return True, size, digest
    except (OSError, HostError):
        best_effort_remote_opencode_cleanup(ssh_prefix, run_id)
        raise


def _parse_remote_opencode_meta(stderr: str) -> tuple[int, str]:
    for line in stderr.splitlines():
        if not line.startswith("SESSION_ARCHIVE_OPENCODE_META\t"):
            continue
        try:
            _tag, size_text, digest = line.split("\t", 2)
            size = int(size_text)
        except ValueError as exc:
            raise HostError("invalid remote OpenCode metadata") from exc
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise HostError("invalid remote OpenCode digest")
        return size, digest
    raise HostError("remote OpenCode metadata missing")


class CountingReader:
    def __init__(self, source):
        self.source = source
        self.count = 0

    def read(self, size: int = -1) -> bytes:
        chunk = self.source.read(size)
        self.count += len(chunk)
        return chunk


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@contextlib.contextmanager
def sync_lock(root: Path | None = None):
    root = root or MIRROR_ROOT
    if root.is_symlink():
        raise HostError("archive root must not traverse symlinks")
    _mkdir_0700(root)
    lock_path = root / ".lock"
    with os.fdopen(_regular_file(lock_path, os.O_RDWR | os.O_CREAT), "r+") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise HostError(f"sync lock already held: {lock_path}") from exc
        yield


def cleanup_tmp_files(root: Path | None = None) -> None:
    root = root or MIRROR_ROOT
    hosts = root / "hosts"
    if not hosts.exists():
        return
    if hosts.is_symlink() or not _under_root(hosts.resolve(), root.resolve()):
        raise HostError("unsafe hosts directory during temp cleanup")
    patterns = ("**/*.tmp.*", "**/.opencode-snapshot.*.db")
    for pattern in patterns:
        for path in hosts.glob(pattern):
            if path.name.endswith(
                (".gz", ".gz.size", ".gz.sha256", ".gz.source-mtime", ".damaged")
            ):
                continue
            if path.is_symlink() or not _under_root(path.resolve(), root.resolve()):
                raise HostError(f"unsafe temp cleanup path: {path.name}")
            if path.is_file():
                path.unlink(missing_ok=True)


def host_root(host_slug: str, root: Path | None = None) -> Path:
    root = root or MIRROR_ROOT
    return root / "hosts" / host_slug


def write_last_sync(host_slug: str, stats: HostStats, *, limited: bool = False) -> None:
    # `completed` is consumed by downstream freshness checks. Leave it null for
    # partial/failed syncs so a failed mirror run cannot masquerade as fresh.
    stats.completed = None if stats.errors or limited else utc_now()
    meta_dir = host_root(host_slug) / ".meta"
    _ensure_safe_mirror_output(meta_dir / "last-sync.json")
    final_path = meta_dir / "last-sync.json"
    _atomic_text_write(
        final_path, json.dumps(stats.to_json(), indent=2, sort_keys=True) + "\n"
    )


def list_local_mirror(host_slug: str) -> list[Path]:
    root = host_root(host_slug)
    if not root.exists():
        return []
    if root.is_symlink():
        raise HostError(f"unsafe symlinked mirror host: {host_slug}")
    if not _under_root(root.resolve(), MIRROR_ROOT.resolve()):
        raise HostError(f"mirror host outside archive root: {host_slug}")
    out: list[Path] = []
    for path in root.rglob("*.gz"):
        if path.is_symlink():
            raise HostError(f"unsafe symlinked mirror artifact: {path.name}")
        if path.is_file():
            if not _under_root(path.resolve(), MIRROR_ROOT.resolve()):
                raise HostError(f"mirror artifact outside archive root: {path.name}")
            out.append(path)
    return sorted(out)


def s3_key_for_mirror(host_slug: str, gz_path: Path) -> str:
    rel = gz_path.relative_to(host_root(host_slug)).as_posix()
    return f"{host_slug}/{rel}"


def harness_for_mirror_path(host_slug: str, path: Path) -> str:
    try:
        rel = path.relative_to(host_root(host_slug))
    except ValueError:
        return "unknown"
    parts = rel.parts
    if parts[:1] == ("projects",):
        return HARNESS_CLAUDE_CODE
    if len(parts) >= 2 and parts[0] == "harnesses":
        return parts[1]
    return "unknown"


def s3_size(headers: dict[str, str] | None) -> int | None:
    if headers is None:
        return None
    raw = headers.get("x-amz-meta-uncompressed-size")
    if raw is None:
        return None
    try:
        size = int(raw)
    except ValueError:
        return None
    return size if size >= 0 else None


def s3_hash(headers: dict[str, str] | None) -> str | None:
    if headers is None:
        return None
    raw = headers.get("x-amz-meta-uncompressed-sha256")
    if raw is None:
        return None
    return raw if re.fullmatch(r"[0-9a-f]{64}", raw) else None


def write_size_sidecar(final_path: Path, size: int) -> None:
    sidecar = size_sidecar(final_path)
    _ensure_safe_mirror_output(sidecar)
    _atomic_text_write(sidecar, f"{size}\n", "ascii")


def mirror_path_from_s3_key(host_slug: str, key: str) -> Path:
    if key.startswith("/") or any(ord(c) < 0x20 for c in key):
        raise HostError(f"unsafe S3 key: {key}")
    parts = tuple(key.split("/"))
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise HostError(f"unsafe S3 key: {key}")
    if parts[0] != host_slug:
        raise HostError(f"unexpected key for host {host_slug}: {key}")
    rel_parts = parts[1:]
    if not rel_parts:
        raise HostError(f"malformed S3 key for host {host_slug}: {key}")
    if rel_parts[0] == "projects":
        if len(rel_parts) < 2 or not key.endswith(".jsonl.gz"):
            raise HostError(f"unexpected legacy Claude key for host {host_slug}: {key}")
        return host_root(host_slug).joinpath(*rel_parts)
    if rel_parts[0] != "harnesses" or len(rel_parts) < 4:
        raise HostError(f"unexpected key for host {host_slug}: {key}")
    harness_id = rel_parts[1]
    if harness_id not in {HARNESS_PI, HARNESS_CODEX, HARNESS_COPILOT, HARNESS_OPENCODE}:
        raise HostError(f"unexpected harness key for host {host_slug}: {key}")
    if harness_id in {HARNESS_PI, HARNESS_CODEX, HARNESS_COPILOT}:
        min_parts = 5 if harness_id == HARNESS_COPILOT else 4
        if len(rel_parts) < min_parts or rel_parts[2] != "sessions":
            raise HostError(f"malformed JSONL harness key for host {host_slug}: {key}")
        if not key.endswith(".jsonl.gz"):
            raise HostError(f"unexpected JSONL harness key for host {host_slug}: {key}")
        if harness_id == HARNESS_COPILOT and (
            len(rel_parts) != 5 or rel_parts[4] != f"{COPILOT_EVENTS_FILE}.gz"
        ):
            raise HostError(
                f"unexpected Copilot harness key for host {host_slug}: {key}"
            )
    if harness_id == HARNESS_OPENCODE and not (
        len(rel_parts) == 4
        and rel_parts[2] == "latest"
        and (
            rel_parts[3] == f"{OPENCODE_DB}.gz" or OPENCODE_KEPT.fullmatch(rel_parts[3])
        )
    ):
        raise HostError(f"unexpected OpenCode harness key for host {host_slug}: {key}")
    return host_root(host_slug).joinpath(*rel_parts)


# --- Universal CLI contract helpers -------------------------------------------


def _lastsync_is_fresh() -> bool:
    if not LASTSYNC_PATH.exists():
        return False
    try:
        with os.fdopen(_regular_file(LASTSYNC_PATH), encoding="utf-8") as handle:
            raw = handle.read().strip()
        ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except Exception:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ts).total_seconds() < LASTSYNC_TTL_SECONDS


def _lastsync_write() -> None:
    _ensure_safe_mirror_output(LASTSYNC_PATH)
    _atomic_text_write(LASTSYNC_PATH, utc_now() + "\n")


def _add_universal_flags(
    p: argparse.ArgumentParser, *, has_days: bool, days_default: int, has_output: bool
) -> None:
    if has_days:
        p.add_argument(
            "--days",
            type=int,
            default=days_default,
            help=f"window in days (default: {days_default})",
        )
    p.add_argument(
        "--no-cache",
        action="store_true",
        help="accepted for consistency; sync refreshes and report is offline",
    )
    p.add_argument(
        "--debug",
        action="store_true",
        help="verbose stderr (per-file decisions, SSH commands, S3 HEAD)",
    )
    p.add_argument("--quiet", action="store_true", help="suppress non-error stderr")
    if has_output:
        p.add_argument(
            "--output",
            nargs="?",
            const=_OUTPUT_DEFAULT,
            default=_OUTPUT_NONE,
            metavar="PATH",
            help=f"also save to {DEFAULT_REPORT_DIR.name}/<YYYY-MM-DD>_<subcmd>.txt or PATH",
        )


def _ensure_report_overlay_safe() -> None:
    for path in (DEFAULT_REPORT_DIR.parent, DEFAULT_REPORT_DIR):
        if path.exists() and path.is_symlink():
            raise ValueError(f"{DEFAULT_REPORT_DIR} must not traverse symlinks")


def _resolve_output_path(output_arg, subcommand: str) -> Path | None:
    if output_arg is _OUTPUT_NONE:
        return None
    _ensure_report_overlay_safe()
    if output_arg is _OUTPUT_DEFAULT:
        if CHECKOUT_ROOT is not None and _path_is_relative_to(
            DEFAULT_REPORT_DIR.resolve(), CHECKOUT_ROOT
        ):
            raise ValueError(
                "the default report folder is inside this repo; "
                "pass --output PATH outside it"
            )
        DEFAULT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        return (
            DEFAULT_REPORT_DIR / f"{datetime.now().date().isoformat()}_{subcommand}.txt"
        )
    path = Path(output_arg).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    resolved = path.resolve()
    if CHECKOUT_ROOT is not None and _path_is_relative_to(resolved, CHECKOUT_ROOT):
        raise ValueError(
            "--output inside this repo is refused; use a path outside it, "
            f"such as under {DEFAULT_REPORT_DIR}"
        )
    return resolved


def _resolve_verbosity(args) -> None:
    if getattr(args, "debug", False) and getattr(args, "quiet", False):
        print("note: --debug overrides --quiet", file=sys.stderr)
        args.quiet = False


@contextlib.contextmanager
def _route_stdout_for_sync(quiet: bool):
    target = io.StringIO() if quiet else sys.stderr
    with contextlib.redirect_stdout(target):
        yield


@contextlib.contextmanager
def _capture_stdout():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        yield buf


def _emit_report(buf: str, output_arg, subcommand: str) -> int:
    sys.__stdout__.write(buf)
    sys.__stdout__.flush()
    try:
        path = _resolve_output_path(output_arg, subcommand)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(buf)
    except (OSError, ValueError) as exc:
        print(f"ERROR: cannot write output: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    for path in (CONFIG_PATH, MIRROR_ROOT):
        if CHECKOUT_ROOT is not None and _under_root(path.resolve(), CHECKOUT_ROOT):
            raise ConfigError(f"init path inside this repo: {path}")
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _mkdir_0700(MIRROR_ROOT)
    if (CONFIG_PATH.exists() or CONFIG_PATH.is_symlink()) and not getattr(
        args, "force", False
    ):
        print(f"config exists: {CONFIG_PATH}")
        print("use --force to overwrite")
        return 0
    _atomic_text_write(CONFIG_PATH, json.dumps(DEFAULT_CONFIG, indent=2) + "\n")
    print(f"created config: {CONFIG_PATH}")
    print(f"created data dir: {MIRROR_ROOT}")
    return 0


def cmd_paths(args: argparse.Namespace) -> int:
    config_path = Path(args.config).expanduser() if args.config else CONFIG_PATH
    logging_enabled = False
    log_dir = DEFAULT_LOG_DIR
    if config_path.exists():
        try:
            raw = _read_json_config(config_path)
            if isinstance(raw, dict):
                _apply_local_sink_path(raw, config_path.parent)
                logging_enabled, log_dir = _load_logging_config(raw, config_path.parent)
        except ConfigError:
            pass
    print(f"config: {config_path}")
    print(f"data:   {MIRROR_ROOT}")
    print(f"mirror: {MIRROR_ROOT}")
    print(f"report: {DEFAULT_REPORT_DIR}")
    print(f"lastsync: {LASTSYNC_PATH}")
    print(f"logs: {log_dir} ({'enabled' if logging_enabled else 'off'})")
    return 0


def _configured_env_vars(raw: object) -> list[str]:
    found: list[str] = []
    if isinstance(raw, dict):
        if raw.get("enabled") is False or _provider_unavailable(raw):
            return found
        for key, value in raw.items():
            if key.endswith("_env") and isinstance(value, str):
                found.append(value)
            else:
                found.extend(_configured_env_vars(value))
    elif isinstance(raw, list):
        for item in raw:
            found.extend(_configured_env_vars(item))
    return found


def cmd_doctor(args: argparse.Namespace) -> int:
    config_path = Path(args.config).expanduser() if args.config is not None else None
    ok = True
    cfg: Config | None = None
    try:
        cfg = load_config(config_path)
        if config_path is None and not CONFIG_PATH.exists():
            print("ok config: built-in defaults (local only)")
        else:
            print(f"ok config: {config_path or CONFIG_PATH}")
        changed = ", ".join(cfg.overrides) or "none (all defaults)"
        print(f"ok keys changed from defaults: {changed}")
        print(f"ok hosts: {len(cfg.hosts)} enabled")
        set_archive_root(None)
        if cfg.logging_enabled:
            if CHECKOUT_ROOT is not None and _under_root(
                cfg.log_dir.resolve(), CHECKOUT_ROOT
            ):
                raise ConfigError("internal log path inside this repo is refused")
            try:
                cfg.log_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                print(f"error logs: {exc}")
                ok = False
            else:
                print(f"ok logs: {cfg.log_dir}")
        else:
            print(f"ok logs: disabled (default {cfg.log_dir})")
    except ConfigError as exc:
        print(f"error config: {exc}")
        ok = False
    try:
        set_archive_root(None)
        _mkdir_0700(MIRROR_ROOT)
        with tempfile.TemporaryFile(dir=MIRROR_ROOT) as probe:
            probe.write(b"ok\n")
        print(f"ok writable data: {MIRROR_ROOT}")
    except (ConfigError, OSError) as exc:
        print(f"error writable data: {exc}")
        ok = False
    if cfg and cfg.s3_env is not None:
        client = s3.client_from_env(cfg.s3_env)
        if isinstance(client, s3.MissingEnvError):
            for name in client.missing:
                print(f"missing optional env: {name} (S3 sync will be skipped)")
        elif isinstance(client, s3.EnvError):
            print(f"{client.message()} (S3 sync will be skipped)")
        else:
            print("ok optional S3 env")
    return 0 if ok else 1


# --- Report (offline; reads only the local mirror) ---------------------------


def _walk_mirror_jsonls(host_slug: str) -> list[Path]:
    root = MIRROR_ROOT / "hosts" / host_slug / "projects"
    if not root.exists():
        return []
    return [
        path
        for path in root.rglob("*.jsonl.gz")
        if "subagents" not in path.relative_to(root).parts
    ]


def _walk_mirror_artifacts(host_slug: str) -> list[Path]:
    return [
        path
        for path in list_local_mirror(host_slug)
        if "subagents" not in path.relative_to(host_root(host_slug)).parts
        and not OPENCODE_KEPT.fullmatch(path.name)
    ]


def _harness_counts(paths: list[Path], host_slug: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for path in paths:
        harness_id = harness_for_mirror_path(host_slug, path)
        counts[harness_id] = counts.get(harness_id, 0) + 1
    return counts


def _fmt_harness_counts(counts: dict[str, int]) -> str:
    if not counts:
        return "-"
    ordered = [h for h in HARNESS_ORDER if h in counts]
    ordered.extend(sorted(h for h in counts if h not in set(ordered)))
    return ",".join(f"{h}:{counts[h]}" for h in ordered)


def _load_last_sync(host_slug: str) -> dict[str, object]:
    path = host_root(host_slug) / ".meta" / "last-sync.json"
    try:
        with os.fdopen(_regular_file(path), encoding="utf-8") as handle:
            raw = json.load(handle)
    except (ValueError, OSError, HostError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _fmt_harness_report(host_slug: str, cur_files: list[Path]) -> str:
    counts = _harness_counts(cur_files, host_slug)
    last_sync = _load_last_sync(host_slug)
    harnesses = last_sync.get("harnesses", {})
    statuses: dict[str, str] = {}
    if isinstance(harnesses, dict):
        for harness_id, raw_stats in harnesses.items():
            if not isinstance(harness_id, str) or not isinstance(raw_stats, dict):
                continue
            status = raw_stats.get("status")
            if isinstance(status, str) and status:
                statuses[harness_id] = status
    keys = [h for h in HARNESS_ORDER if h in counts or h in statuses]
    keys.extend(sorted((set(counts) | set(statuses)) - set(keys)))
    if not keys:
        return "-"
    parts = []
    for harness_id in keys:
        count = counts.get(harness_id, 0)
        status = statuses.get(harness_id, "empty")
        if count and status in {"ok", "empty"}:
            parts.append(f"{harness_id}:{count}")
        elif count:
            parts.append(f"{harness_id}:{count}/{status}")
        else:
            parts.append(f"{harness_id}:{status}")
    return ",".join(parts)


def _artifact_time(path: Path) -> datetime:
    """When the session last changed at its source, else when it was archived."""
    try:
        sidecar = source_mtime_sidecar(path)
        with os.fdopen(_regular_file(sidecar), encoding="ascii") as handle:
            return datetime.fromtimestamp(int(handle.read()) / 1e9, tz=timezone.utc)
    except (OSError, HostError, ValueError, OverflowError):
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def _file_uncompressed_size(p: Path) -> int:
    try:
        sz = read_sidecar_size(p)
    except InvalidSidecar:
        sz = None
    if sz is not None:
        return sz
    sz = gzip_uncompressed_size(p)
    return sz or 0


def _list_host_slugs() -> list[str]:
    hosts_dir = MIRROR_ROOT / "hosts"
    if not hosts_dir.exists():
        return []
    if hosts_dir.is_symlink():
        raise HostError("unsafe symlinked hosts directory")
    out = []
    for path in hosts_dir.iterdir():
        if path.is_symlink():
            raise HostError(f"unsafe symlinked mirror host: {path.name}")
        if path.is_dir():
            out.append(path.name)
    return sorted(out)


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024:
            return f"{n:.1f}{unit}" if unit != "B" else f"{n}{unit}"
        n = n / 1024  # type: ignore[assignment]
    return f"{n:.1f}TB"


def _fmt_delta_int(cur: int, prev: int) -> str:
    d = cur - prev
    if d == 0:
        return "0"
    return f"{d:+d}"


def _fmt_delta_bytes(cur: int, prev: int) -> str:
    d = cur - prev
    if d == 0:
        return "0"
    sign = "+" if d > 0 else "-"
    return f"{sign}{_fmt_bytes(abs(d))}"


def _write_internal_log(config: Config, message: str) -> None:
    if not config.logging_enabled:
        return
    if CHECKOUT_ROOT is not None and _under_root(
        config.log_dir.resolve(), CHECKOUT_ROOT
    ):
        print("WARNING: internal log path inside this repo is refused", file=sys.stderr)
        return
    try:
        config.log_dir.mkdir(parents=True, exist_ok=True)
        path = config.log_dir / "session-archive.log"
        ts = datetime.now(timezone.utc).isoformat()
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{ts} {message}\n")
    except OSError as exc:
        print(f"WARNING: internal log unavailable: {exc}", file=sys.stderr)


def _load_optional_config(args: argparse.Namespace) -> Config | None:
    config_arg = getattr(args, "config", None)
    config_path = Path(config_arg).expanduser() if config_arg else CONFIG_PATH
    if not config_arg and not config_path.exists() and not config_path.is_symlink():
        return None
    return load_config(
        config_path, warn_self_reference=bool(config_arg), require_hosts=False
    )


def cmd_report(args: argparse.Namespace) -> int:
    """Per-host counts + uncompressed bytes for the current and prior --days windows.

    Offline by design — reads only the local mirror under MIRROR_ROOT.
    """
    config = _load_optional_config(args)
    set_archive_root(getattr(args, "archive_root", None))
    if config is not None:
        _write_internal_log(config, "start command=report")
    days = args.days
    if days < 1:
        print("ERROR: --days must be >= 1", file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    try:
        cur_start = now - timedelta(days=days)
        prev_start = now - timedelta(days=2 * days)
    except OverflowError:
        print("ERROR: --days is too large for the report date range", file=sys.stderr)
        return 2

    slugs = _list_host_slugs()
    if not slugs:
        print(
            f"no local mirror at {MIRROR_ROOT}/hosts — run `session-archive sync` first"
        )
        return 0

    print(
        f"=== session-archive {days}-day report: {cur_start.date()} .. {now.date()} "
        f"(vs {prev_start.date()} .. {cur_start.date()}) ==="
    )
    print()
    print(
        f"{'Host':<24} {'Artifacts':>9} {'ΔArt':>7} {'Bytes':>10} {'ΔBytes':>10} {'Sized':>9}  Harnesses"
    )
    print("-" * 100)
    grand_cur_files = grand_prev_files = 0
    grand_cur_bytes = grand_prev_bytes = 0
    grand_sized = 0
    for slug in slugs:
        files = _walk_mirror_artifacts(slug)
        cur_files = []
        prev_files = []
        sized = 0
        for p in files:
            try:
                mtime = _artifact_time(p)
            except OSError:
                continue
            if size_sidecar(p).exists():
                sized += 1
            if cur_start <= mtime <= now:
                cur_files.append(p)
            elif prev_start <= mtime < cur_start:
                prev_files.append(p)
        cur_bytes = sum(_file_uncompressed_size(p) for p in cur_files)
        prev_bytes = sum(_file_uncompressed_size(p) for p in prev_files)
        cur_count = len(cur_files)
        prev_count = len(prev_files)
        grand_cur_files += cur_count
        grand_prev_files += prev_count
        grand_cur_bytes += cur_bytes
        grand_prev_bytes += prev_bytes
        grand_sized += sized
        print(
            f"{slug:<24} {cur_count:>9d} {_fmt_delta_int(cur_count, prev_count):>7s} "
            f"{_fmt_bytes(cur_bytes):>10s} {_fmt_delta_bytes(cur_bytes, prev_bytes):>10s} "
            f"{sized:>9d}  {_fmt_harness_report(slug, cur_files)}"
        )
    print("-" * 100)
    print(
        f"{'total':<24} {grand_cur_files:>9d} "
        f"{_fmt_delta_int(grand_cur_files, grand_prev_files):>7s} "
        f"{_fmt_bytes(grand_cur_bytes):>10s} "
        f"{_fmt_delta_bytes(grand_cur_bytes, grand_prev_bytes):>10s} "
        f"{grand_sized:>9d}  -"
    )
    return 0


def progress(host_slug: str, phase: str, done: int, total: int, **counts: int) -> None:
    details = " ".join(f"{name}={value}" for name, value in counts.items())
    print(f"{host_slug}: {phase} {done}/{total} {details}".rstrip(), flush=True)


def should_report(index: int, total: int) -> bool:
    if total <= 0:
        return False
    previous_percent = ((index - 1) * 100) // total
    current_percent = (index * 100) // total
    return any(
        previous_percent < checkpoint <= current_percent
        for checkpoint in (25, 50, 75, 100)
    )


def host_marker(stats: HostStats) -> str:
    errors = stats.errors or []
    progress = stats.files_seen + stats.files_s3_backstop_downloaded
    if progress == 0 and errors:
        return "✗"
    if errors:
        return "⚠"
    return "✓"


def print_sync_summary(hosts: list[Host], stats_by_host: list[HostStats]) -> None:
    print("\n=== sync summary ===")
    for host, stats in zip(hosts, stats_by_host):
        marker = host_marker(stats)
        errors = stats.errors or []
        print(f"{marker} {host.slug}:")
        print(
            f"    seen={stats.files_seen} downloaded={stats.files_downloaded} "
            f"uploaded={stats.files_uploaded} "
            f"s3_backstop_downloaded={stats.files_s3_backstop_downloaded} "
            f"bytes_pushed={stats.bytes_pushed}"
        )
        for harness_id in HARNESS_ORDER:
            hstats = stats.harnesses.get(harness_id)
            if hstats is None:
                continue
            print(
                f"    {harness_id}: status={hstats.status} seen={hstats.files_seen} "
                f"downloaded={hstats.files_downloaded} uploaded={hstats.files_uploaded} "
                f"s3_backstop_downloaded={hstats.files_s3_backstop_downloaded}"
            )
        if errors:
            first = errors[0]
            print(f"    {first['phase']}: {first['msg']}")
            if len(errors) > 1:
                print(f"    + {len(errors) - 1} more error(s)")
            print(f"    log: {host_root(host.slug) / '.meta' / 'last-sync.json'}")


def _harness_local_path(host: Host, harness: HarnessConfig) -> Path:
    if host.fixture and harness.id == HARNESS_CLAUDE_CODE and host.source_root:
        return host.source_root
    return harness.local_path or harness.definition.default_local_path


def _harness_remote_path(harness: HarnessConfig) -> str:
    return harness.remote_path or harness.definition.default_remote_path


def _active_harnesses_for_host(
    host: Host, harnesses: dict[str, HarnessConfig]
) -> list[HarnessConfig]:
    if host.fixture:
        return [harnesses[HARNESS_CLAUDE_CODE]]
    return [harnesses[harness_id] for harness_id in HARNESS_ORDER]


def _mark_disabled_harnesses(
    stats: HostStats, host: Host, harnesses: dict[str, HarnessConfig]
) -> None:
    active = {h.id for h in _active_harnesses_for_host(host, harnesses)}
    for harness_id in HARNESS_ORDER:
        if harness_id not in active:
            continue
        harness = harnesses[harness_id]
        if not harness.enabled:
            stats.harness(harness_id).status = "disabled"


def _mirror_jsonl_harness(
    host: Host,
    harness: HarnessConfig,
    stats: HostStats,
    remaining_limit: int | None,
    verbose: bool,
) -> int | None:
    hstats = stats.harness(harness.id)
    if not harness.enabled:
        hstats.status = "disabled"
        return remaining_limit

    # Copilot keeps one log per session directory: walk only to that depth
    # (never into files/ or snapshot trees), then keep only events.jsonl, so
    # the download limit must apply after that filter.
    is_copilot = harness.id == HARNESS_COPILOT
    enum_limit = None if is_copilot else remaining_limit
    max_depth = COPILOT_EVENTS_DEPTH if is_copilot else None
    unreadable: list[str] = []
    try:
        if host.local:
            root = _harness_local_path(host, harness)
            if not root.is_dir():
                hstats.status = "absent"
                print(f"{host.slug}: {harness.id} absent", flush=True)
                return remaining_limit
            print(f"{host.slug}: enumerating {harness.id}", flush=True)
            t_enum = time.monotonic()
            files = enumerate_local(root, enum_limit, max_depth, unreadable)
        else:
            root_text = _harness_remote_path(harness)
            if not remote_path_exists(host.ssh or "", root_text, "dir"):
                hstats.status = "absent"
                print(f"{host.slug}: {harness.id} absent", flush=True)
                return remaining_limit
            print(f"{host.slug}: enumerating {harness.id}", flush=True)
            t_enum = time.monotonic()
            files = enumerate_remote(
                host.ssh or "", root_text, enum_limit, max_depth, unreadable
            )
    except (HostError, OSError) as exc:
        stats.add_error("enumerate", str(exc), harness=harness.id)
        print(f"{host.slug}: {harness.id} enumerate FAILED: {exc}", flush=True)
        return remaining_limit
    for message in unreadable:
        stats.add_error("enumerate", message, harness=harness.id)

    if is_copilot:
        files = [f for f in files if is_copilot_events_path(f.rel_path)]
    if remaining_limit is not None:
        files = files[:remaining_limit]
        remaining_limit -= len(files)
    hstats.files_seen += len(files)
    stats.files_seen += len(files)
    print(
        f"{host.slug}: {harness.id} enumerate done in {time.monotonic() - t_enum:.1f}s, files={len(files)}",
        flush=True,
    )

    destinations = {}
    for source in files:
        try:
            destinations[source.rel_path] = mirror_path_for_harness(
                host.slug, harness.id, source.rel_path
            )
        except HostError as exc:
            stats.add_error("download", str(exc), source.rel_path, harness.id)
    try:
        conflicts = _mirror_conflicts(destinations)
    except (HostError, OSError) as exc:
        stats.add_error("local_io", str(exc), harness=harness.id)
        return remaining_limit
    total_files = len(files)
    progress(host.slug, f"{harness.id} mirror", 0, total_files, downloaded=0, errors=0)
    for index, source in enumerate(files, start=1):
        try:
            if source.rel_path not in destinations:
                continue
            if source.rel_path in conflicts:
                stats.add_error(
                    "local_write",
                    "archive path collision on this filesystem",
                    source.rel_path,
                    harness.id,
                )
                continue
            final_path = destinations[source.rel_path]
            if not needs_download(source.size, final_path, source):
                kept_longer = _archive_is_longer(final_path, source.size)
                hstats.files_kept_longer += kept_longer
                if verbose:
                    reason = "keep longer archive" if kept_longer else "skip"
                    print(
                        f"{host.slug}: {harness.id} {reason} {source.rel_path} ({source.size} bytes)",
                        flush=True,
                    )
                elif should_report(index, total_files):
                    progress(
                        host.slug,
                        f"{harness.id} mirror",
                        index,
                        total_files,
                        downloaded=hstats.files_downloaded,
                        errors=len(hstats.errors or []),
                    )
                continue
            if verbose:
                print(
                    f"{host.slug}: {harness.id} download {source.rel_path} ({source.size} bytes)",
                    flush=True,
                )
            if host.local:
                download_local(
                    source.rel_path,
                    final_path,
                    _harness_local_path(host, harness),
                    source.size,
                )
            else:
                download_remote(
                    host.ssh or "",
                    source.rel_path,
                    final_path,
                    source.size,
                    _harness_remote_path(harness),
                )
            if source.mtime_ns is not None:
                _atomic_text_write(
                    source_mtime_sidecar(final_path), f"{source.mtime_ns}\n", "ascii"
                )
            hstats.files_downloaded += 1
            stats.files_downloaded += 1
        except OSError as exc:
            stats.add_error("local_write", str(exc), source.rel_path, harness.id)
            if verbose:
                print(
                    f"{host.slug}: {harness.id} local write error {source.rel_path}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        except HostError as exc:
            stats.add_error("download", str(exc), source.rel_path, harness.id)
            if verbose:
                print(
                    f"{host.slug}: {harness.id} download error {source.rel_path}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        if should_report(index, total_files):
            progress(
                host.slug,
                f"{harness.id} mirror",
                index,
                total_files,
                downloaded=hstats.files_downloaded,
                errors=len(hstats.errors or []),
            )
    if hstats.files_kept_longer:
        print(
            f"{host.slug}: {harness.id} {hstats.files_kept_longer} shorter at the source, "
            "kept the longer archive",
            flush=True,
        )
    if hstats.status != "error":
        hstats.status = "ok" if files else "empty"
    return remaining_limit


def _mirror_opencode_harness(
    host: Host,
    harness: HarnessConfig,
    stats: HostStats,
    remaining_limit: int | None,
    verbose: bool,
) -> int | None:
    hstats = stats.harness(harness.id)
    if not harness.enabled:
        hstats.status = "disabled"
        return remaining_limit
    if remaining_limit is not None and remaining_limit <= 0:
        hstats.status = "skipped"
        return remaining_limit

    final_path = opencode_mirror_path(host.slug)
    try:
        if host.local:
            db_path = _harness_local_path(host, harness)
            if not db_path.is_file():
                hstats.status = "absent"
                print(f"{host.slug}: {harness.id} absent", flush=True)
                return remaining_limit
            updated, size, digest = mirror_opencode_local(db_path, final_path)
        else:
            db_text = _harness_remote_path(harness)
            if not remote_path_exists(host.ssh or "", db_text, "file"):
                hstats.status = "absent"
                print(f"{host.slug}: {harness.id} absent", flush=True)
                return remaining_limit
            updated, size, digest = mirror_opencode_remote(
                host.ssh or "", db_text, final_path
            )
    except RemoteSourceMissing:
        hstats.status = "absent"
        print(f"{host.slug}: {harness.id} absent", flush=True)
        return remaining_limit
    except OSError as exc:
        stats.add_error("local_write", str(exc), harness=harness.id)
        if verbose:
            print(
                f"{host.slug}: {harness.id} local snapshot write error: {exc}",
                file=sys.stderr,
                flush=True,
            )
        return remaining_limit
    except (sqlite3.Error, HostError) as exc:
        stats.add_error("opencode_snapshot", str(exc), harness=harness.id)
        if verbose:
            print(
                f"{host.slug}: {harness.id} snapshot error: {exc}",
                file=sys.stderr,
                flush=True,
            )
        return remaining_limit

    hstats.files_seen += 1
    stats.files_seen += 1
    stats.opencode_source_verified = True
    if updated:
        hstats.files_downloaded += 1
        stats.files_downloaded += 1
        if verbose:
            print(
                f"{host.slug}: {harness.id} snapshot updated ({size} bytes {digest[:12]})",
                flush=True,
            )
    elif verbose:
        print(
            f"{host.slug}: {harness.id} snapshot unchanged ({size} bytes {digest[:12]})",
            flush=True,
        )
    if hstats.status != "error":
        hstats.status = "ok"
    if remaining_limit is not None:
        remaining_limit -= 1
    return remaining_limit


def _s3_object_is_current(
    headers: dict[str, str] | None,
    local_size: int,
    local_hash: str | None,
    *,
    snapshot: bool,
) -> bool:
    remote_size = s3_size(headers)
    if remote_size is None or remote_size < local_size:
        return False
    if remote_size > local_size and not snapshot:
        return True
    return s3_hash(headers) == local_hash


def _harness_s3_enabled(harness_id: str, harnesses: dict[str, HarnessConfig]) -> bool:
    harness = harnesses.get(harness_id)
    return bool(harness and harness.enabled)


def _disabled_harness_key(
    host_slug: str, key: str, harnesses: dict[str, HarnessConfig]
) -> str | None:
    parts = tuple(key.split("/"))
    if len(parts) >= 2 and parts[0] == host_slug and parts[1] == "projects":
        if not _harness_s3_enabled(HARNESS_CLAUDE_CODE, harnesses):
            return HARNESS_CLAUDE_CODE
    if len(parts) >= 3 and parts[0] == host_slug and parts[1] == "harnesses":
        harness_id = parts[2]
        if harness_id in HARNESS_DEFINITIONS and not _harness_s3_enabled(
            harness_id, harnesses
        ):
            return harness_id
    return None


def _s3_identity(etag: str, size: str, modified: datetime | None) -> dict | None:
    if not etag.strip('"') or not re.fullmatch("[0-9]+", size) or modified is None:
        return None
    # HEAD reports whole seconds, LIST may add a fraction.
    modified = modified.astimezone(timezone.utc)
    return {
        "etag": etag.strip('"'),
        "size": int(size),
        "modified": modified.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _listed_time(item: dict[str, str]) -> datetime | None:
    try:
        # Only the fraction, whose length varies, is dropped.
        raw = re.sub(r"\.\d+", "", item.get("last_modified", ""))
        return datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


def _listed_identity(item: dict[str, str]) -> dict | None:
    modified = _listed_time(item)
    return _s3_identity(item.get("etag", ""), item.get("size", ""), modified)


def _headers_time(headers: dict[str, str]) -> datetime | None:
    try:
        return email.utils.parsedate_to_datetime(headers.get("last-modified", ""))
    except (TypeError, ValueError):
        return None


def _headers_identity(headers: dict[str, str]) -> dict | None:
    modified = _headers_time(headers)
    return _s3_identity(
        headers.get("etag", ""), headers.get("content-length", ""), modified
    )


class S3Index:
    """One host's S3 listing, and a ledger of the objects a HEAD verified.

    A ledger entry stands in for a HEAD only while the listing still shows the
    object it describes and the mirrored file has the same content.
    """

    def __init__(self, client: s3.S3Client, host_slug: str) -> None:
        self.client = client
        self.prefix = f"{host_slug}/"
        self.listing: dict[str, dict[str, str]] | None = None
        self.uploaded: dict[str, tuple[int, str | None, int]] = {}
        self.current: dict[str, dict[str, str]] = {}
        self.path: Path | None = None
        self.entries: dict[str, object] = {}
        endpoint = getattr(client, "endpoint_url", None)
        if endpoint is None or (
            CHECKOUT_ROOT is not None
            and _under_root(S3_LEDGER_DIR.resolve(), CHECKOUT_ROOT)
        ):
            return
        store = hashlib.sha256(json.dumps([endpoint, client.bucket]).encode())
        self.path = S3_LEDGER_DIR / f"{store.hexdigest()[:16]}-{host_slug}.json"
        try:
            with os.fdopen(_regular_file(self.path), encoding="utf-8") as handle:
                entries = json.load(handle)
        except (OSError, HostError, ValueError, RecursionError):
            return
        if isinstance(entries, dict):
            self.entries = entries

    def load_listing(self) -> dict[str, dict[str, str]]:
        """List the host's objects once; raise if any page fails."""
        if self.listing is None:
            objects = list(self.client.list_objects_v2(self.client.bucket, self.prefix))
            self.listing = {item["key"]: item for item in objects}
        return self.listing

    def is_current(self, key: str, size: int, digest: str | None) -> bool:
        """Whether S3 is known to hold exactly this content under the key."""
        listed = _listed_identity((self.listing or {}).get(key, {}))
        if listed is None or digest is None:
            return False
        if self.entries.get(key) != _ledger_entry(listed, size, digest):
            return False
        self.current[key] = {
            "x-amz-meta-uncompressed-size": str(size),
            "x-amz-meta-uncompressed-sha256": digest,
        }
        return True

    def record(self, key: str, headers: dict[str, str] | None) -> None:
        """Remember what a HEAD said about the object now in the listing."""
        if self.listing is None and key not in self.uploaded:
            return
        size, digest = s3_size(headers), s3_hash(headers)
        found = _headers_identity(headers) if headers else None
        self.entries.pop(key, None)
        if found is None or size is None or digest is None:
            return
        if key in self.uploaded:
            verified = self.uploaded[key] == (size, digest, found["size"])
        else:
            verified = found == _listed_identity((self.listing or {}).get(key, {}))
        if verified:
            self.entries[key] = _ledger_entry(found, size, digest)

    def add_upload(self, key: str, size: int, digest: str | None, stored: int) -> None:
        self.uploaded[key] = (size, digest, stored)
        if self.listing is not None:
            # The listing predates the upload; the backstop checks it by HEAD.
            self.listing[key] = {"key": key, "size": str(stored)}

    def save(self) -> None:
        if self.path is None:
            return
        entries = self.entries
        if self.listing is not None:
            entries = {k: v for k, v in entries.items() if k in self.listing}
        try:
            _mkdir_0700(self.path.parent)
            _atomic_text_write(self.path, json.dumps(entries, sort_keys=True) + "\n")
        except OSError as exc:
            print(f"{self.prefix[:-1]}: S3 ledger not saved: {exc}", flush=True)


def _ledger_entry(identity: dict, size: int, digest: str) -> dict:
    return {**identity, "uncompressed_size": size, "sha256": digest}


def _put_archive(
    client: s3.S3Client,
    key: str,
    path: Path,
    metadata: dict[str, str],
    headers: dict[str, str] | None,
) -> None:
    """Upload over the object that `headers` describes, waiting when throttled."""
    attempt = 0
    while True:
        try:
            client.put_object(client.bucket, key, path, metadata)
            return
        except s3.S3Error as exc:
            wait = getattr(client, "wait_for_retry", None)
            if wait is None or not wait("PUT", exc, attempt):
                raise
            attempt += 1
            # Another machine may have uploaded during the wait.
            latest = client.head_object(client.bucket, key)
            if headers is None or latest is None:
                unchanged = headers is latest
            else:
                known = _headers_identity(headers)
                unchanged = known is not None and known == _headers_identity(latest)
            if not unchanged:
                raise


def _run_s3_push(
    host: Host,
    stats: HostStats,
    harnesses: dict[str, HarnessConfig],
    client: s3.S3Client,
    verbose: bool,
    index: S3Index | None = None,
) -> None:
    t_s3 = time.monotonic()
    index = index or S3Index(client, host.slug)
    try:
        upload_candidates = list_local_mirror(host.slug)
    except HostError as exc:
        stats.add_error("local_io", str(exc))
        print(f"{host.slug}: s3 push local mirror scan FAILED: {exc}", flush=True)
        return
    total_upload_candidates = len(upload_candidates)
    print(
        f"{host.slug}: s3 push pass over {total_upload_candidates} local objects",
        flush=True,
    )
    progress(
        host.slug,
        "s3",
        0,
        total_upload_candidates,
        uploaded=0,
        errors=len(stats.errors or []),
    )
    s3_snapshot_compared = False
    unsent_kept: set[str] = set()
    for position, gz_path in enumerate(upload_candidates, start=1):
        key = s3_key_for_mirror(host.slug, gz_path)
        harness_id = harness_for_mirror_path(host.slug, gz_path)
        if harness_id == HARNESS_COPILOT:
            # Upload only what the backstop would accept back: session event logs.
            try:
                mirror_path_from_s3_key(host.slug, key)
            except HostError:
                if verbose:
                    print(f"{host.slug}: s3 skip non-event {key}", flush=True)
                continue
        if not _harness_s3_enabled(harness_id, harnesses):
            if verbose:
                print(f"{host.slug}: s3 skip disabled {key}", flush=True)
            continue
        hstats = stats.harness(harness_id)
        try:
            key.encode("utf-8")
        except UnicodeEncodeError:
            message = "file name is not valid UTF-8, so it has no S3 copy"
            stats.add_error("s3_key", message, key, harness_id)
            print(
                f"WARNING: {host.slug}: {message}: {key!a}", file=sys.stderr, flush=True
            )
            continue
        try:
            snapshot = _is_latest_snapshot(gz_path)
            if OPENCODE_KEPT.fullmatch(gz_path.name):
                unsent_kept.add(key)
            local_metadata = _gzip_metadata(gz_path, with_hash=True)
            if (
                not snapshot
                and local_metadata is not None
                and index.is_current(key, *local_metadata)
            ):
                headers = index.current[key]
            else:
                headers = client.head_object(client.bucket, key)
                if not snapshot:
                    index.record(key, headers)
                    if local_metadata is not None:
                        index.is_current(key, *local_metadata)
            if local_metadata is None:
                # The backstop may still restore a good S3 copy.
                if headers is None:
                    stats.add_error(
                        "local_io", "cannot read gzip archive", key, harness_id
                    )
                continue
            local_size, local_hash = local_metadata
            base, base_compared = (
                _read_s3_base_record(gz_path) if snapshot else (None, False)
            )
            if _s3_object_is_current(
                headers, local_size, local_hash, snapshot=snapshot
            ):
                unsent_kept.discard(key)
                if snapshot and (base != local_hash or not base_compared):
                    write_s3_base(gz_path, local_hash)
                if verbose:
                    print(
                        f"{host.slug}: s3 skip {key} ({local_size} bytes)", flush=True
                    )
                elif should_report(position, total_upload_candidates):
                    progress(
                        host.slug,
                        "s3",
                        position,
                        total_upload_candidates,
                        uploaded=stats.files_uploaded,
                        errors=len(stats.errors or []),
                    )
                continue
            if snapshot and headers is not None:
                remote_hash = s3_hash(headers)
                if stats.opencode_source_verified:
                    pass
                elif base is None or base == local_hash:
                    # S3 already had this snapshot, so its copy may be newer.
                    continue
                elif not base or remote_hash != base:
                    stats.add_error(
                        "s3_conflict",
                        "S3 and the local snapshot both changed; kept both until "
                        "the source is available again",
                        key,
                        harness_id,
                    )
                    continue
                if not s3_snapshot_compared and (
                    remote_hash is None or remote_hash != base or not base_compared
                ):
                    # No record that the mirror's history covers this S3 copy,
                    # so it may have sessions found nowhere else.
                    s3_snapshot_compared = True
                    with _fetched_archive(
                        client, key, gz_path, s3_size(headers), remote_hash, headers
                    ) as fetched:
                        kept = _keep_superseded_snapshot(
                            fetched[0], gz_path, local_hash, gz_path
                        )
                    if kept is not None and kept.name.endswith(".gz"):
                        # Upload the kept copy first, then come back here.
                        upload_candidates += [kept, gz_path]
                        continue
                # The local snapshot supersedes this S3 copy even if the PUT fails.
                write_s3_base(gz_path, remote_hash)
                if unsent_kept:
                    raise s3.S3Error("waiting for a kept OpenCode snapshot to upload")
            elif headers is not None and (
                s3_size(headers) is None and s3_hash(headers) != local_hash
            ):
                # Nothing says how long the object is, so measure it. The upload
                # below records the size, which makes this a one-time download.
                with _fetched_archive(
                    client, key, gz_path, None, s3_hash(headers), headers
                ) as fetched:
                    tmp_path, tmp_sidecar, remote_size, remote_hash = fetched
                    if remote_size is None:
                        # Its length is unknown, so it may hold lines found
                        # nowhere else. Not named .gz, since no reader can use it.
                        name = f"{gz_path.name}.{sha256_file(tmp_path)[:16]}.damaged"
                        _copy_beside(tmp_path, gz_path.with_name(name))
                    elif remote_size > local_size:
                        _set_upload_time(tmp_path, _headers_time(headers))
                        promote_gzip_temps(gz_path, tmp_path, tmp_sidecar)
                        local_size, local_hash = remote_size, remote_hash
                        stats.files_s3_backstop_downloaded += 1
                        hstats.files_s3_backstop_downloaded += 1
            if verbose:
                print(f"{host.slug}: s3 put {key} ({local_size} bytes)", flush=True)
            metadata = {"uncompressed-size": str(local_size)}
            if local_hash:
                metadata["uncompressed-sha256"] = local_hash
            _put_archive(client, key, gz_path, metadata, headers)
            if snapshot:
                write_s3_base(gz_path, local_hash)
            unsent_kept.discard(key)
            stats.files_uploaded += 1
            hstats.files_uploaded += 1
            pushed = gz_path.stat().st_size
            index.add_upload(key, local_size, local_hash, pushed)
            stats.bytes_pushed += pushed
            hstats.bytes_pushed += pushed
        except (OSError, HostError) as exc:
            stats.add_error("local_io", str(exc), key, harness_id)
            if verbose:
                print(
                    f"{host.slug}: local archive read error {key}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        except s3.S3Error as exc:
            stats.add_error("s3_put", str(exc), key, harness_id)
            if verbose:
                print(
                    f"{host.slug}: s3 error {key}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        if should_report(position, total_upload_candidates):
            progress(
                host.slug,
                "s3",
                position,
                total_upload_candidates,
                uploaded=stats.files_uploaded,
                errors=len(stats.errors or []),
            )
    print(
        f"{host.slug}: s3 push leg done in {time.monotonic() - t_s3:.1f}s, uploaded={stats.files_uploaded}",
        flush=True,
    )


def _snapshot_is_unpushed(local_path: Path) -> bool:
    base = read_s3_base(local_path)
    if base is None:
        return False
    metadata = _gzip_metadata(local_path, with_hash=True)
    return metadata is not None and metadata[1] != base


def _remote_artifact_needs_pull(
    local_path: Path, remote_size: int, remote_hash: str | None, *, snapshot: bool
) -> bool:
    # A same-size JSONL copy in the mirror wins even if its backup upload failed.
    compare_hash = snapshot and remote_hash is not None
    metadata = _gzip_metadata(local_path, with_hash=compare_hash)
    if metadata is None:
        return True
    local_size, local_hash = metadata
    return local_size < remote_size or (compare_hash and local_hash != remote_hash)


def _verify_archive(
    path: Path, key: str, remote_size: int | None, remote_hash: str | None
) -> tuple[int, str]:
    count = 0
    digest = hashlib.sha256()
    try:
        with path.open("rb") as raw:
            if raw.peek(2)[:2] != b"\x1f\x8b":
                raise gzip.BadGzipFile("missing gzip header")
            with gzip.GzipFile(fileobj=raw) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    count += len(chunk)
                    if remote_size is not None and count > remote_size:
                        raise DamagedObject(f"GET {key}: uncompressed size mismatch")
                    digest.update(chunk)
    except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
        raise DamagedObject(f"GET {key}: invalid gzip") from exc
    if remote_size is not None and count != remote_size:
        raise DamagedObject(f"GET {key}: uncompressed size mismatch")
    if remote_hash and digest.hexdigest() != remote_hash:
        raise DamagedObject(f"GET {key}: uncompressed digest mismatch")
    return count, digest.hexdigest()


def _downloaded_whole(
    client: s3.S3Client, key: str, headers: dict[str, str], downloaded: int
) -> bool:
    """Whether a download is all of the object that `headers` still describes."""

    def version(found: dict[str, str]) -> tuple:
        return _headers_identity(found), s3_size(found), s3_hash(found)

    known = _headers_identity(headers)
    if known is None or known["size"] != downloaded:
        return False
    # Another machine may have replaced the object between its HEAD and GET.
    return version(client.head_object(client.bucket, key) or {}) == version(headers)


@contextlib.contextmanager
def _fetched_archive(
    client: s3.S3Client,
    key: str,
    local_path: Path,
    remote_size: int | None,
    remote_hash: str | None,
    headers: dict[str, str] | None = None,
):
    """Download and verify an object; yield its temp files, size and digest.

    Given the object's `headers`, one that is itself damaged is yielded with None
    as size and digest. A download that may be at fault always raises.
    """
    fd, name = tempfile.mkstemp(prefix=f"{local_path.name}.tmp.", dir=local_path.parent)
    os.close(fd)
    tmp_path = Path(name)
    tmp_sidecar = size_sidecar(tmp_path)
    try:
        client.get_object(client.bucket, key, tmp_path)
        count = digest = None
        try:
            count, digest = _verify_archive(tmp_path, key, remote_size, remote_hash)
        except DamagedObject as exc:
            if headers is None or not _downloaded_whole(
                client, key, headers, tmp_path.stat().st_size
            ):
                raise
            print(f"WARNING: replacing a damaged S3 object: {exc}", file=sys.stderr)
        else:
            _atomic_text_write(tmp_sidecar, f"{count}\n", "ascii")
        yield tmp_path, tmp_sidecar, count, digest
    finally:
        tmp_path.unlink(missing_ok=True)
        tmp_sidecar.unlink(missing_ok=True)


def _set_upload_time(path: Path, modified: datetime | None) -> None:
    """Date a restored file; its upload is closer to the session than now."""
    if modified is not None:
        os.utime(path, (modified.timestamp(), modified.timestamp()))


def _pull_archive(
    client: s3.S3Client,
    key: str,
    local_path: Path,
    remote_size: int | None,
    remote_hash: str | None,
    modified: datetime | None = None,
) -> None:
    with _fetched_archive(client, key, local_path, remote_size, remote_hash) as fetched:
        tmp_path, tmp_sidecar, _count, digest = fetched
        if _is_latest_snapshot(local_path):
            _keep_superseded_snapshot(local_path, tmp_path, digest, local_path)
        _set_upload_time(tmp_path, modified)
        promote_gzip_temps(local_path, tmp_path, tmp_sidecar)
        if remote_hash:
            write_hash_sidecar(local_path, remote_hash)


def _s3_list_object_size(item: dict[str, str]) -> int:
    try:
        size = int(item.get("size", "0"))
    except ValueError:
        return 0
    return max(size, 0)


def _run_s3_backstop(
    host: Host,
    stats: HostStats,
    harnesses: dict[str, HarnessConfig],
    client: s3.S3Client,
    verbose: bool,
    index: S3Index | None = None,
) -> None:
    t_back = time.monotonic()
    index = index or S3Index(client, host.slug)
    print(f"{host.slug}: backstop list start", flush=True)
    try:
        listing = index.load_listing()
    except (OSError, s3.S3Error) as exc:
        stats.add_error("s3_list", str(exc))
        listing = {}
    objects_by_key = {key: item for key, item in listing.items() if key.endswith(".gz")}
    keys = sorted(objects_by_key)
    print(
        f"{host.slug}: backstop list returned {len(keys)} keys in {time.monotonic() - t_back:.1f}s",
        flush=True,
    )

    pull_plan: dict[str, tuple[int | None, str | None, int]] = {}
    destinations = {}
    for key in keys:
        disabled_harness = _disabled_harness_key(host.slug, key, harnesses)
        if disabled_harness is not None:
            if verbose:
                print(f"{host.slug}: backstop skip disabled {key}", flush=True)
            continue
        try:
            local_path = mirror_path_from_s3_key(host.slug, key)
            harness_id = harness_for_mirror_path(host.slug, local_path)
            if not _harness_s3_enabled(harness_id, harnesses):
                if verbose:
                    print(f"{host.slug}: backstop skip disabled {key}", flush=True)
                continue
        except HostError as exc:
            stats.add_error("s3_backstop_key", str(exc), key)
            if verbose:
                print(
                    f"{host.slug}: backstop reject key {key!r}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
            continue
        destinations[key] = local_path
    try:
        conflicts = _mirror_conflicts(destinations)
    except (HostError, OSError) as exc:
        stats.add_error("local_io", str(exc))
        return
    for key, local_path in destinations.items():
        harness_id = harness_for_mirror_path(host.slug, local_path)
        if key in conflicts:
            stats.add_error(
                "s3_backstop_key",
                "archive path collision on this filesystem",
                key,
                harness_id,
            )
            continue
        try:
            _ensure_safe_mirror_output(local_path)
        except (HostError, OSError) as exc:
            stats.add_error("s3_backstop_key", str(exc), key, harness_id)
            continue
        try:
            headers = index.current.get(key)
            if headers is None:
                headers = client.head_object(client.bucket, key)
                if not _is_latest_snapshot(local_path):
                    index.record(key, headers)
            remote_uncompressed = s3_size(headers)
            remote_hash = s3_hash(headers)
        except (OSError, s3.S3Error) as exc:
            stats.add_error(
                "s3_backstop_head",
                str(exc),
                key,
                harness_id,
            )
            if verbose:
                print(
                    f"{host.slug}: backstop preflight head error {key}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
            continue
        if _is_latest_snapshot(local_path) and (
            stats.opencode_source_verified or _snapshot_is_unpushed(local_path)
        ):
            # Keep a source snapshot that S3 is not known to hold.
            continue
        if (
            remote_uncompressed is None
            and gzip_uncompressed_size(local_path) is not None
        ):
            stats.add_error(
                "s3_backstop_head",
                "cannot compare existing archive with object missing uncompressed size metadata",
                key,
                harness_id,
            )
            continue
        if remote_uncompressed is None or _remote_artifact_needs_pull(
            local_path,
            remote_uncompressed,
            remote_hash,
            snapshot=_is_latest_snapshot(local_path),
        ):
            plan_bytes = max(
                remote_uncompressed or 0, _s3_list_object_size(objects_by_key[key])
            )
            pull_plan[key] = (remote_uncompressed, remote_hash, plan_bytes)
    to_pull_keys = sorted(pull_plan)
    to_pull_bytes = sum(plan_bytes for _size, _digest, plan_bytes in pull_plan.values())
    plan_line = (
        f"{host.slug}: S3→local: {len(to_pull_keys)} files, "
        f"{to_pull_bytes / (1024 * 1024):.1f} MB to pull"
    )
    # Plan line survives --quiet so unattended runs still surface pull size.
    print(plan_line, file=sys.stderr, flush=True)

    t_heads = time.monotonic()
    stats_lock = threading.Lock()
    progress_counter = [0]

    def _backstop_one(
        key: str, remote_uncompressed: int | None, remote_hash: str | None
    ) -> None:
        try:
            local_path = mirror_path_from_s3_key(host.slug, key)
            _ensure_safe_mirror_output(local_path)
            harness_id = harness_for_mirror_path(host.slug, local_path)
        except HostError as exc:
            with stats_lock:
                stats.add_error("s3_backstop_key", str(exc), key)
            print(
                f"{host.slug}: backstop skip unsafe key {key!r}: {exc}",
                file=sys.stderr,
                flush=True,
            )
            return
        try:
            if remote_uncompressed is None:
                if local_path.exists():
                    raise s3.S3Error(
                        "cannot replace existing archive without size metadata"
                    )
            elif not _remote_artifact_needs_pull(
                local_path,
                remote_uncompressed,
                remote_hash,
                snapshot=_is_latest_snapshot(local_path),
            ):
                if (
                    local_path.exists()
                    and read_sidecar_size(local_path) != remote_uncompressed
                ):
                    write_size_sidecar(local_path, remote_uncompressed)
                return
            _ensure_safe_mirror_output(local_path)
            _pull_archive(
                client,
                key,
                local_path,
                remote_uncompressed,
                remote_hash,
                _listed_time(objects_by_key[key]),
            )
            if _is_latest_snapshot(local_path):
                pulled = _gzip_metadata(local_path, with_hash=True)
                write_s3_base(local_path, pulled[1] if pulled else None)
            with stats_lock:
                stats.files_s3_backstop_downloaded += 1
                stats.harness(harness_id).files_s3_backstop_downloaded += 1
            if verbose:
                print(f"{host.slug}: backstop pulled {key}", flush=True)
        except OSError as exc:
            with stats_lock:
                stats.add_error("local_io", str(exc), key, harness_id)
            if verbose:
                print(
                    f"{host.slug}: backstop local write error {key}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        except (s3.S3Error, HostError) as exc:
            with stats_lock:
                stats.add_error("s3_backstop", str(exc), key, harness_id)
            if verbose:
                print(
                    f"{host.slug}: backstop error {key}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )

    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [
            pool.submit(_backstop_one, key, pull_plan[key][0], pull_plan[key][1])
            for key in to_pull_keys
        ]
        for fut in as_completed(futures):
            fut.result()
            progress_counter[0] += 1
            if progress_counter[0] % 500 == 0:
                with stats_lock:
                    pulled_so_far = stats.files_s3_backstop_downloaded
                print(
                    f"{host.slug}: backstop pulls={progress_counter[0]}/{len(to_pull_keys)} "
                    f"pulled={pulled_so_far} elapsed={time.monotonic() - t_heads:.1f}s",
                    flush=True,
                )


def process_host(
    host: Host,
    harnesses: dict[str, HarnessConfig],
    client: s3.S3Client | None,
    limit: int | None = None,
    verbose: bool = False,
    s3_state: str = "disabled",
) -> HostStats:
    t_start = time.monotonic()
    stats = HostStats(started=utc_now(), s3=s3_state)
    _mark_disabled_harnesses(stats, host, harnesses)
    remaining_limit = limit
    for harness in _active_harnesses_for_host(host, harnesses):
        if remaining_limit is not None and remaining_limit <= 0:
            break
        if harness.kind == "jsonl":
            remaining_limit = _mirror_jsonl_harness(
                host, harness, stats, remaining_limit, verbose
            )
        elif harness.kind == "sqlite":
            remaining_limit = _mirror_opencode_harness(
                host, harness, stats, remaining_limit, verbose
            )

    print(
        f"{host.slug}: mirror leg done in {time.monotonic() - t_start:.1f}s, downloaded={stats.files_downloaded}",
        flush=True,
    )
    if client is not None and limit is None:
        index = S3Index(client, host.slug)
        with contextlib.suppress(OSError, s3.S3Error):
            # Without a listing the push checks every object, and the backstop
            # lists again and reports a failure.
            index.load_listing()
        _run_s3_push(host, stats, harnesses, client, verbose, index)
        _run_s3_backstop(host, stats, harnesses, client, verbose, index)
        index.save()
        s3_errors = sum(
            1
            for err in (stats.errors or [])
            if str(err.get("phase", "")).startswith("s3_")
        )
        stats.s3 = f"errors: {s3_errors}" if s3_errors else "ok"
    elif client is not None:
        stats.s3 = "skipped: --limit"
        if verbose:
            print(
                f"{host.slug}: S3 push/backstop SKIPPED under --limit",
                file=sys.stderr,
                flush=True,
            )

    write_last_sync(host.slug, stats, limited=limit is not None)
    return stats


def cmd_s3_smoke(args: argparse.Namespace) -> int:
    config_path = Path(args.config).expanduser() if args.config else CONFIG_PATH
    if not config_path.exists():
        print(
            f"session-archive s3-smoke: missing config: {config_path}", file=sys.stderr
        )
        return 2
    try:
        config = load_config(config_path)
    except (ConfigError, json.JSONDecodeError, OSError) as exc:
        print(f"session-archive s3-smoke: {exc}", file=sys.stderr)
        return 2
    if config.s3_env is None:
        print("session-archive s3-smoke: no enabled S3 sink in config", file=sys.stderr)
        return 2
    client = s3.client_from_env(config.s3_env)
    if isinstance(client, s3.EnvError):
        print(client.message(), file=sys.stderr)
        return 2
    source = Path(args.path)
    if not source.is_file():
        print(f"smoke source not found: {source}", file=sys.stderr)
        return 2
    expected = source.read_bytes()
    # Runs with different input must not read each other's objects. A digest
    # keeps repeated runs from piling up keys, since nothing here deletes them.
    folder = f"session-archive-smoke/{hashlib.sha256(expected).hexdigest()[:16]}"
    cases = [
        f"{folder}/known.jsonl.gz",
        f"{folder}/special +=: ('key').jsonl.gz",
    ]
    for key in cases:
        size = str(len(expected))
        client.put_object(client.bucket, key, source, {"uncompressed-size": size})
        headers = client.head_object(client.bucket, key)
        if headers is None:
            raise s3.S3Error(f"HEAD {key}: object missing after PUT")
        actual_size = headers.get("x-amz-meta-uncompressed-size")
        if actual_size != size:
            raise s3.S3Error(f"HEAD {key}: metadata size {actual_size!r} != {size!r}")
        dest = Path(f"/tmp/{Path(key).name}.{os.getpid()}.download")
        try:
            client.get_object(client.bucket, key, dest)
            if dest.read_bytes() != expected:
                raise s3.S3Error(f"GET {key}: downloaded bytes differ")
        finally:
            dest.unlink(missing_ok=True)
        print(f"ok: {key}")
    return 0


def cmd_sync(_args: argparse.Namespace) -> int:
    config = load_config(
        Path(_args.config).expanduser() if _args.config is not None else None
    )
    set_archive_root(_args.archive_root)
    _write_internal_log(config, "start command=sync")
    if _args.limit is not None and _args.limit < 1:
        print("ERROR: --limit must be >= 1", file=sys.stderr)
        return 2
    require_s3 = bool(getattr(_args, "require_s3", False))
    if require_s3 and _args.limit is not None:
        print(
            "ERROR: --require-s3 cannot be combined with --limit (--limit skips the S3 legs)",
            file=sys.stderr,
        )
        return 2
    client: s3.S3Client | None = None
    s3_state = "disabled"
    if config.s3_env is None:
        # No enabled S3 sink is a normal setup: stay silent.
        if require_s3:
            s3_state = "missing enabled S3 sink in config"
    else:
        maybe_client = s3.client_from_env(config.s3_env)
        if isinstance(maybe_client, s3.EnvError):
            s3_state = f"skipped: {maybe_client.message()}"
            # A configured backup that did not run is a warning even under
            # --quiet: cron runs often lack the S3 env a login shell has.
            print(
                f"S3 push and S3→local backstop skipped: {maybe_client.message()}",
                file=sys.stderr,
            )
        else:
            client = maybe_client
            s3_state = "ok"
    _write_internal_log(config, f"s3 {s3_state}")

    debug = bool(getattr(_args, "debug", False))

    with sync_lock():
        cleanup_tmp_files()
        max_workers = min(4, max(1, len(config.hosts)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_by_index = {
                pool.submit(
                    process_host,
                    host,
                    config.harnesses,
                    client,
                    _args.limit,
                    debug,
                    s3_state,
                ): index
                for index, host in enumerate(config.hosts)
            }
            stats_by_host: list[HostStats | None] = [None] * len(config.hosts)
            for future in as_completed(future_by_index):
                stats_by_host[future_by_index[future]] = future.result()
        stats_by_host = [stats for stats in stats_by_host if stats is not None]
        if (
            MIRROR_ROOT == DEFAULT_MIRROR_ROOT
            and _args.limit is None
            and (not require_s3 or client is not None)
            and all(not stats.errors for stats in stats_by_host)
        ):
            _lastsync_write()

    error_count = sum(len(stats.errors or []) for stats in stats_by_host)
    total_downloads = sum(stats.files_downloaded for stats in stats_by_host)
    total_uploads = sum(stats.files_uploaded for stats in stats_by_host)
    total_backstop = sum(stats.files_s3_backstop_downloaded for stats in stats_by_host)
    total_put_errors = sum(
        1
        for stats in stats_by_host
        for err in (stats.errors or [])
        if err["phase"] == "s3_put"
    )
    total_s3_errors = sum(
        1
        for stats in stats_by_host
        for err in (stats.errors or [])
        if str(err.get("phase", "")).startswith("s3_")
    )
    hard_local_errors = sum(
        1
        for host, stats in zip(config.hosts, stats_by_host)
        for err in (stats.errors or [])
        if err["phase"] in {"local_io", "local_write", "s3_backstop_key"}
        or (
            host.local
            and err["phase"] in {"enumerate", "download", "opencode_snapshot"}
        )
    )
    print_sync_summary(config.hosts, stats_by_host)
    print(
        f"total: downloaded={total_downloads} uploaded={total_uploads} s3_backstop_downloaded={total_backstop}"
    )
    if error_count:
        print(
            f"WARNING: sync completed with {error_count} per-file/provider warning(s); see host .meta/last-sync.json for details",
            file=sys.stderr,
        )
    if client is not None and total_put_errors > 0 and total_uploads == 0:
        print(
            "WARNING: S3 PUTs attempted but zero succeeded; check SigV4 signing and bucket policy",
            file=sys.stderr,
        )
    if require_s3 and client is None:
        print(f"ERROR: --require-s3: {s3_state}", file=sys.stderr)
        return 2
    if client is not None and require_s3 and total_s3_errors:
        return 1
    if hard_local_errors:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="session-archive")
    subparsers = parser.add_subparsers(dest="command")

    init_parser = subparsers.add_parser(
        "init", help="Create the config file and data directory"
    )
    init_parser.add_argument(
        "--force", action="store_true", help="overwrite an existing config"
    )
    init_parser.set_defaults(func=cmd_init)

    paths_parser = subparsers.add_parser("paths", help="Print config and data paths")
    paths_parser.add_argument("--config", help="Override config path")
    paths_parser.set_defaults(func=cmd_paths)

    doctor_parser = subparsers.add_parser(
        "doctor", help="Check local config, data path, and env vars"
    )
    doctor_parser.add_argument("--config", help="Override config path")
    doctor_parser.set_defaults(func=cmd_doctor)

    sync_parser = subparsers.add_parser(
        "sync",
        help="Pull from hosts (SSH→local), push to S3 (local→S3), and reconcile (S3→local)",
    )
    sync_parser.add_argument(
        "--require-s3",
        action="store_true",
        help="Exit non-zero (after the local mirror) if the S3 legs cannot run; not with --limit",
    )
    sync_parser.add_argument(
        "--limit", type=int, help="Limit downloads per host for smoke testing"
    )
    sync_parser.add_argument("--archive-root", help="Override archive root for testing")
    sync_parser.add_argument("--config", help="Override config path")
    _add_universal_flags(sync_parser, has_days=False, days_default=7, has_output=False)
    sync_parser.set_defaults(func=cmd_sync)

    smoke_parser = subparsers.add_parser(
        "s3-smoke",
        help="End-to-end S3 PUT/GET check against the configured bucket",
    )
    smoke_parser.add_argument("path")
    smoke_parser.add_argument("--config", help="Override config path")
    _add_universal_flags(smoke_parser, has_days=False, days_default=7, has_output=False)
    smoke_parser.set_defaults(func=cmd_s3_smoke)

    report_parser = subparsers.add_parser(
        "report",
        help="Per-host session count and bytes for the local mirror over a window",
    )
    report_parser.add_argument(
        "--archive-root", help="Override archive root for testing"
    )
    report_parser.add_argument(
        "--config", help="Accepted for consistency; report is offline"
    )
    _add_universal_flags(report_parser, has_days=True, days_default=7, has_output=True)
    report_parser.set_defaults(func=cmd_report)

    args = parser.parse_args(argv)
    if args.command is None:
        # Bare invocation runs report, per the universal contract.
        args = parser.parse_args(["report"])
    _resolve_verbosity(args)

    try:
        if args.command in {"init", "paths", "doctor"}:
            return args.func(args)
        if args.command == "report":
            # session-archive report is offline by design: it reads only the local mirror. Do NOT
            # auto-trigger a sync here — leg-1 SSH and leg-3 S3 calls would
            # contradict the offline guarantee. The user runs `session-archive
            # sync` explicitly when they want fresh data.
            with _capture_stdout() as buf:
                rc = args.func(args)
            if rc:
                return rc
            return _emit_report(
                buf.getvalue(), getattr(args, "output", _OUTPUT_NONE), "report"
            )
        if args.command == "sync":
            quiet = bool(getattr(args, "quiet", False))
            with _route_stdout_for_sync(quiet):
                return args.func(args)
        return args.func(args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except HostError as exc:
        print(f"host error: {exc}", file=sys.stderr)
        return 1
    except s3.S3Error as exc:
        print(f"s3 error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
