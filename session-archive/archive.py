#!/usr/bin/env python3
"""Claude Code JSONL archiver."""

from __future__ import annotations

import argparse
import atexit
import contextlib
import errno
import fcntl
import fnmatch
import functools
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
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import IO, Generator


TOOL_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(TOOL_ROOT / "lib"), str(TOOL_ROOT)]
import aidt_paths  # noqa: E402
import zstd_stream  # noqa: E402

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
        "antigravity": {"enabled": True},
    },
    "hosts": [],
    "sinks": [
        {"name": "local-mirror", "type": "local", "enabled": True},
    ],
    "logging": {
        "enabled": False,
    },
    "prune": {
        "days": 14,
    },
}
LASTSYNC_PATH = DEFAULT_MIRROR_ROOT / ".lastsync"
LASTSYNC_TTL_SECONDS = 24 * 3600
REMOTE_PROJECTS_ROOT = "~/.claude/projects"
REMOTE_PROJECTS_ROOT_SHELL = "$HOME/.claude/projects"
LOCAL_PROJECTS_ROOT = Path("~/.claude/projects").expanduser()
LOCAL_PI_SESSIONS_ROOT = Path("~/.pi/agent/sessions").expanduser()
REMOTE_PI_SESSIONS_ROOT_SHELL = "$HOME/.pi/agent/sessions"
LOCAL_CODEX_SESSIONS_ROOT = Path("~/.codex/sessions").expanduser()
REMOTE_CODEX_SESSIONS_ROOT_SHELL = "$HOME/.codex/sessions"
# Copilot CLI keeps auth tokens in ~/.copilot/config.json; the harness root must
# stay at session-state/. Beside it, only session-store.db is read.
LOCAL_COPILOT_SESSIONS_ROOT = Path("~/.copilot/session-state").expanduser()
REMOTE_COPILOT_SESSIONS_ROOT_SHELL = "$HOME/.copilot/session-state"
COPILOT_EVENTS_FILE = "events.jsonl"
COPILOT_EVENTS_DEPTH = 2  # <session-dir>/events.jsonl
# Left out of a Copilot session: copies of repository files, and locks.
COPILOT_SKIPPED = re.compile(
    r"rewind-(file-)?snapshots|.*-survival-pending\.json|.*\.(lock|hold)"
)
# The token file is in the parent folder, where only history.jsonl is read.
LOCAL_ANTIGRAVITY_ROOT = Path("~/.gemini/antigravity-cli/conversations").expanduser()
REMOTE_ANTIGRAVITY_ROOT_SHELL = "$HOME/.gemini/antigravity-cli/conversations"
CODEX_ROLLOUT = re.compile(
    r"rollout-(\d{4})-(\d\d)-(\d\d)T.*-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\.jsonl"
)
# Codex compresses older sessions in place, from X.jsonl to X.jsonl.zst.
COMPRESSED_LOG = ".jsonl.zst"
SESSION_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# Claude Desktop keeps a copy of a session it runs over SSH in ssh-<session id>/.
SSH_COPY_PREFIX = "ssh-"
NO_ZSTD = (
    "no zstd decoder found. Install the zstd library or command, for example with "
    "`apt install zstd` or `brew install zstd`"
)
OPENCODE_DB = "opencode.db"


def _xdg_data_home() -> Path:
    raw = os.environ.get("XDG_DATA_HOME", "")
    return Path(raw if os.path.isabs(raw) else "~/.local/share").expanduser()


LOCAL_OPENCODE_DB_PATH = _xdg_data_home() / "opencode" / OPENCODE_DB
# The remote side falls back to ~/.local/share, see REMOTE_EXPAND_PY and _SH.
REMOTE_OPENCODE_DB_PATH_SHELL = f"$XDG_DATA_HOME/opencode/{OPENCODE_DB}"
MIRROR_ROOT = DEFAULT_MIRROR_ROOT
SSH_AUTO_OPTS = {"StrictHostKeyChecking": "accept-new", "ConnectTimeout": "5"}
DEFAULT_PRUNE_DAYS = 14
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
HARNESS_ANTIGRAVITY = "antigravity"
HARNESS_ORDER = [
    HARNESS_CLAUDE_CODE,
    HARNESS_PI,
    HARNESS_CODEX,
    HARNESS_COPILOT,
    HARNESS_OPENCODE,
    HARNESS_ANTIGRAVITY,
]


@dataclass(frozen=True)
class Part:
    """A folder with files of one harness: its root, or a folder beside that."""

    folder: str = ""  # relative to the root: "", ".." or "../<name>"
    # What to list besides *.jsonl, matched against the whole path.
    patterns: tuple[str, ...] = ()
    max_depth: int | None = None


HISTORY = Part("..", max_depth=1)
CODEX_ARCHIVED = "../archived_sessions"
HARNESS_PARTS = {
    # A Claude session keeps tool results and subagent details in a folder named
    # after its id.
    HARNESS_CLAUDE_CODE: (
        Part(patterns=(f"*/{'-'.join('?' * n for n in (8, 4, 4, 4, 12))}/*",)),
        HISTORY,
    ),
    HARNESS_PI: (Part(),),
    HARNESS_CODEX: (
        Part(patterns=(f"*{COMPRESSED_LOG}",)),
        # Archiving a thread in Codex moves its log here.
        Part(CODEX_ARCHIVED, (f"*{COMPRESSED_LOG}",), max_depth=1),
        HISTORY,
    ),
    HARNESS_COPILOT: (
        Part(patterns=("*",)),
        Part("..", ("*/session-store.db", "*/session-store.db-wal"), max_depth=1),
    ),
    HARNESS_ANTIGRAVITY: (
        Part(patterns=("*.db", "*.db-wal"), max_depth=1),
        Part("../brain", ("*",)),
        HISTORY,
    ),
}
# Files beside a root, with their folder in the archive.
FILES_BESIDE = {
    (HARNESS_CLAUDE_CODE, "history.jsonl"): "history",
    (HARNESS_CODEX, "history.jsonl"): "history",
    (HARNESS_ANTIGRAVITY, "history.jsonl"): "history",
    (HARNESS_COPILOT, "session-store.db"): "store/latest",
}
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
    HARNESS_ANTIGRAVITY: HarnessDefinition(
        id=HARNESS_ANTIGRAVITY,
        kind="mixed",
        default_local_path=LOCAL_ANTIGRAVITY_ROOT,
        default_remote_path=REMOTE_ANTIGRAVITY_ROOT_SHELL,
        config_path_key="root",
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
    # Another home folder on this machine, such as the Windows one under WSL.
    home: Path | None = None


@dataclass(frozen=True)
class Config:
    hosts: list[Host]
    harnesses: dict[str, HarnessConfig]
    logging_enabled: bool = False
    log_dir: Path = DEFAULT_LOG_DIR
    overrides: tuple[str, ...] = ()
    prune_days: int = DEFAULT_PRUNE_DAYS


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
    size: int | None  # uncompressed; None when a compressed file does not say
    mtime_ns: int | None = None
    compressed_size: int | None = None

    @property
    def compressed(self) -> bool:
        return self.rel_path.endswith(COMPRESSED_LOG)

    @property
    def archive_rel_path(self) -> str:
        """The name to archive under, the same before and after compression."""
        return self.rel_path[: -len(".zst")] if self.compressed else self.rel_path


@dataclass
class HarnessStats:
    status: str = "pending"
    files_seen: int = 0
    files_downloaded: int = 0
    # The source is now shorter than the archive, so the archive was kept.
    files_kept_longer: int = 0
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
    errors: list[dict[str, str]] | None = None
    harnesses: dict[str, HarnessStats] = field(default_factory=dict)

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
        {
            "local",
            "local_name",
            "sources",
            "harnesses",
            "hosts",
            "external",
            "sinks",
            "logging",
            "prune",
        },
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
        local_name = raw.get("local_name", socket.gethostname())
        if not isinstance(local_name, str) or not local_name.strip():
            raise ConfigError("config field 'local_name' must be a non-empty string")
        local_slug = slugify_host(local_name)
        if local_slug in seen:
            raise ConfigError(f"host name collision for slug {local_slug!r}")
        hosts.append(Host(name=local_name, slug=local_slug, ssh=None, local=True))
        seen[local_slug] = f"local hostname {local_name!r}"

    for index, entry in enumerate(external):
        if not isinstance(entry, dict):
            raise ConfigError(f"hosts[{index}] must be an object")
        _warn_unknown_keys(entry, {"name", "ssh", "home", "enabled"}, f"hosts[{index}]")
        enabled = entry.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError(f"hosts[{index}].enabled must be a boolean")
        if not enabled:
            continue
        name = entry.get("name")
        ssh = entry.get("ssh")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"hosts[{index}].name must be a non-empty string")
        home = _load_host_home(entry, f"hosts[{index}]")
        if home is None and (not isinstance(ssh, str) or not ssh.strip()):
            raise ConfigError(f"hosts[{index}].ssh must be a non-empty string")
        slug = slugify_host(name)
        if slug in seen:
            # A config copied across machines can list this machine under hosts;
            # local already owns this name, so skip the benign self-reference.
            # Another spelling with the same slug may be a different machine.
            if (
                local_enabled
                and home is None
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
                ssh=augment_ssh_command(ssh, f"hosts[{index}].ssh")
                if home is None
                else None,
                local=home is not None,
                home=home,
            )
        )

    if require_hosts and not hosts:
        raise ConfigError("config has no enabled hosts")
    logging_enabled, log_dir = _load_logging_config(raw, path.parent)
    prune_days = _load_prune_days(raw)

    overrides: list[str] = []
    if local_enabled is not True:
        overrides.append("local")
    if "local_name" in raw:
        overrides.append("local_name")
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
    if logging_enabled:
        overrides.append("logging.enabled")
    if log_dir != DEFAULT_LOG_DIR:
        overrides.append("logging.path")
    if prune_days != DEFAULT_PRUNE_DAYS:
        overrides.append("prune.days")

    return Config(
        hosts=hosts,
        harnesses=harnesses,
        logging_enabled=logging_enabled,
        log_dir=log_dir,
        overrides=tuple(overrides),
        prune_days=prune_days,
    )


def _load_host_home(entry: dict[str, object], field: str) -> Path | None:
    raw = entry.get("home")
    if raw is None:
        return None
    if "ssh" in entry:
        raise ConfigError(f"{field} must have either ssh or home, not both")
    if not isinstance(raw, str) or not os.path.isabs(raw):
        raise ConfigError(f"{field}.home must be an absolute path")
    home = Path(raw)
    if os.path.realpath(home) == os.path.realpath(Path.home()):
        raise ConfigError(f"{field}.home is this account's own home; use 'local'")
    return home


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
        },
    }
    removed_s3: list[str] = []
    for section, allowed in (
        ("sources", {"claude-code", "fixture"}),
        ("sinks", {"local"}),
    ):
        entries = raw.get(section)
        if entries is None:
            continue
        if not isinstance(entries, list):
            raise ConfigError(f"config field {section!r} must be an array")
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise ConfigError(f"{section}[{index}] must be an object")
            if section == "sinks" and entry.get("type") == "s3":
                removed_s3.append(f"sinks[{index}]")
                continue
            _warn_unknown_keys(entry, allowed_keys[section], f"{section}[{index}]")
            enabled = entry.get("enabled", True)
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
    if removed_s3:
        print(
            f"warning: S3 support was removed; {', '.join(removed_s3)} in the config "
            "is ignored and can be deleted",
            file=sys.stderr,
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
        if definition.kind != "sqlite" and "db_path" in entry:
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


def _load_prune_days(raw: dict[str, object]) -> int:
    prune_raw = raw.get("prune", {})
    if not isinstance(prune_raw, dict):
        raise ConfigError("config field 'prune' must be an object")
    _warn_unknown_keys(prune_raw, {"days"}, "prune")
    days = prune_raw.get("days", DEFAULT_PRUNE_DAYS)
    if type(days) is not int or days < 1:
        raise ConfigError("config field 'prune.days' must be a whole number from 1")
    return days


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
    sinks = raw.get("sinks")
    if not isinstance(sinks, list):
        return
    local = [
        sink
        for sink in sinks
        if sink.get("type") == "local" and not _provider_unavailable(sink)
    ]
    if local and not any(sink.get("enabled", True) for sink in local):
        raise ConfigError(
            "the local sink cannot be disabled: every sync writes the local "
            "mirror. Set its 'path' to keep the mirror elsewhere, or stop running "
            "sync to archive nothing"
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
            check=False,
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
                check=False,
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
                check=False,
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


def _zstd_content_size(path: Path) -> int | None:
    with path.open("rb") as handle:
        return zstd_stream.content_size(handle.read(zstd_stream.HEADER_BYTES))


def enumerate_local(
    root: Path = LOCAL_PROJECTS_ROOT,
    limit: int | None = None,
    max_depth: int | None = None,
    errors: list[str] | None = None,
    patterns: tuple[str, ...] = (),
) -> list[SourceFile]:
    """List `*.jsonl` under root; max_depth bounds the path parts of a result.

    `patterns` adds files whose whole path matches one of them. Unreadable entries are added to `errors`, or raise HostError without it.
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
                        elif entry.is_file(follow_symlinks=False) and (
                            entry.name.endswith(".jsonl")
                            or any(fnmatch.fnmatchcase(entry.path, p) for p in patterns)
                        ):
                            path = Path(entry.path)
                            metadata = entry.stat(follow_symlinks=False)
                            files.append(
                                SourceFile(
                                    path.relative_to(root).as_posix(),
                                    _zstd_content_size(path)
                                    if entry.name.endswith(COMPRESSED_LOG)
                                    else metadata.st_size,
                                    metadata.st_mtime_ns,
                                    metadata.st_size
                                    if entry.name.endswith(COMPRESSED_LOG)
                                    else None,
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
import fnmatch
import os
import sys
import stat

root_arg = sys.argv[1] if len(sys.argv) > 1 else "~/.claude/projects"
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 0
max_depth = int(sys.argv[3]) if len(sys.argv) > 3 else 0
patterns = sys.argv[4:]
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
        path = os.path.join(dirpath, filename)
        if not filename.endswith(".jsonl") and not any(
            fnmatch.fnmatchcase(path, pattern) for pattern in patterns
        ):
            continue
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
shift $(($# < 3 ? $# : 3))
for pattern do
  set -- "$@" -o -path "$pattern"
  shift
done
set -- \( -name '*.jsonl' "$@" \)
if [ "$max_depth" -gt 0 ]; then
  set -- -maxdepth "$max_depth" "$@"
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
(find -H "${prefix%/}" "$@" -type f -print; printf '%s/%s\n' "$prefix" "$?") |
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


@functools.lru_cache(maxsize=None)
def remote_has_python(ssh_prefix: str) -> bool:
    try:
        # Run it: macOS without developer tools has a python3 that only fails.
        probe = subprocess.run(
            [
                *ssh_argv(ssh_prefix),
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
    return probe.returncode == 0


def enumerate_remote(
    ssh_prefix: str,
    root: str = REMOTE_PROJECTS_ROOT_SHELL,
    limit: int | None = None,
    max_depth: int | None = None,
    errors: list[str] | None = None,
    patterns: tuple[str, ...] = (),
) -> list[SourceFile]:
    """List a remote root; `errors` and `patterns` work as in enumerate_local."""
    argv = ssh_argv(ssh_prefix)
    arguments = " ".join(
        [shlex.quote(root), str(int(limit or 0)), str(int(max_depth or 0))]
        + [shlex.quote(pattern) for pattern in patterns]
    )
    if remote_has_python(ssh_prefix):
        try:
            result = subprocess.run(
                [
                    *argv,
                    f"python3 -I - {arguments}",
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
                    f"sh -s -- {arguments}",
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
    # A remote listing only knows the compressed size.
    return [
        replace(source, size=None, compressed_size=source.size)
        if source.compressed
        else source
        for source in parse_manifest(result.stdout)
    ]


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


def is_session_file(harness_id: str, rel_path: str) -> bool:
    """Whether a listed file belongs in the archive."""
    if harness_id == HARNESS_COPILOT:
        return is_copilot_events_path(rel_path)
    if rel_path.endswith(".jsonl"):
        return True
    if harness_id == HARNESS_CODEX:
        return rel_path.endswith(COMPRESSED_LOG)
    parts = PurePosixPath(rel_path).parts
    return (
        harness_id == HARNESS_CLAUDE_CODE
        and len(parts) > 2
        and SESSION_UUID.fullmatch(parts[1]) is not None
    )


LOG = "log"  # append-only, so the longer copy wins
DOCUMENT = "document"  # may be rewritten, so an old copy with other lines stays
LATEST = "latest"
DATABASE = "database"


def _placement(
    harness_id: str, folder: str, source: SourceFile
) -> tuple[str, str] | None:
    """Kind and archive path below hosts/<host>/ of a listed file, if it belongs."""
    rel = source.rel_path
    parts = PurePosixPath(rel).parts
    own = f"harnesses/{harness_id}"
    if folder == "..":
        area = FILES_BESIDE.get((harness_id, rel))
        kind = DATABASE if rel.endswith(".db") else DOCUMENT
        return (kind, f"{own}/{area}/{rel}") if area else None
    if harness_id == HARNESS_ANTIGRAVITY:
        if folder:
            return DOCUMENT, f"{own}/brain/{rel}"
        return (DATABASE, f"{own}/conversations/{rel}") if rel.endswith(".db") else None
    if folder == CODEX_ARCHIVED:
        # Where Codex had the log before it was archived.
        date = CODEX_ROLLOUT.fullmatch(source.archive_rel_path)
        dated = "/".join(date.groups()[:3]) + "/" if date else ""
        return LOG, f"{own}/sessions/{dated}{source.archive_rel_path}"
    if is_session_file(harness_id, rel):
        sessions = (
            "projects" if harness_id == HARNESS_CLAUDE_CODE else f"{own}/sessions"
        )
        return LOG, f"{sessions}/{source.archive_rel_path}"
    if (
        harness_id == HARNESS_COPILOT
        and len(parts) > 1
        and SESSION_UUID.fullmatch(parts[0])
        and not COPILOT_SKIPPED.fullmatch(parts[1])
        and not rel.endswith((".db-wal", ".db-shm", ".db-journal"))
    ):
        kind = {"session.db": DATABASE, "workspace.yaml": LATEST}.get(
            "/".join(parts[1:]), DOCUMENT
        )
        # Not beside events.jsonl, where a reader could take one for a session.
        return kind, f"{own}/session-files/{rel}"
    return None


@dataclass(frozen=True)
class PlannedFile:
    source: SourceFile
    root: Path | str  # str on an SSH host
    label: str  # the path from the harness root
    kind: str
    final_path: Path


def _beside(root: Path | str, folder: str) -> Path | str:
    if not folder:
        return root
    name = folder[len("../") :]
    if isinstance(root, Path):
        return root.parent / name
    return str(PurePosixPath(root).parent / name)


def _with_wal_times(files: list[SourceFile]) -> list[SourceFile]:
    """Give each database the time of its write-ahead log when that is newer."""
    logs = {f.rel_path: f for f in files if f.rel_path.endswith(".db-wal") and f.size}
    merged = []
    for source in files:
        wal = logs.get(f"{source.rel_path}-wal")
        if wal is not None:
            newest = None
            if source.mtime_ns is not None and wal.mtime_ns is not None:
                newest = max(source.mtime_ns, wal.mtime_ns)
            source = replace(source, mtime_ns=newest)
        merged.append(source)
    return merged


def _archived_rollouts(host_slug: str) -> dict[str, Path]:
    """The Codex logs in the mirror by file name, wherever they are."""
    sessions = host_root(host_slug) / "harnesses" / HARNESS_CODEX / "sessions"
    return {path.name: path for path in sorted(sessions.rglob("rollout-*.jsonl.gz"))}


def _plan_files(
    host_slug: str,
    harness_id: str,
    folder: str,
    root: Path | str,
    files: list[SourceFile],
    rollouts: dict[str, Path],
) -> list[PlannedFile]:
    """Where to archive the files of a listing that belong in the archive."""
    planned = []
    for source in files:
        placed = _placement(harness_id, folder, source)
        if placed is None:
            continue
        kind, rel = placed
        path = PurePosixPath(rel)
        final_path = host_root(host_slug) / path.parent / f"{path.name}.gz"
        # Codex moves a log, which must not give it a second entry.
        if CODEX_ROLLOUT.fullmatch(path.name) and not final_path.is_file():
            final_path = rollouts.get(final_path.name, final_path)
        label = f"{folder}/{source.rel_path}" if folder else source.rel_path
        planned.append(PlannedFile(source, root, label, kind, final_path))
    return planned


def _one_file_per_entry(planned: list[PlannedFile]) -> list[PlannedFile]:
    """Keep the first file for each archive entry unless a later one is longer.

    A file of unknown size stays too. The download then keeps the longer content.
    """
    chosen: dict[Path, PlannedFile] = {}
    unknown = []
    for item in planned:
        if item.source.size is None:
            unknown.append(item)
            continue
        first = chosen.setdefault(item.final_path, item)
        if item.source.size > (first.source.size or 0):
            chosen[item.final_path] = item
    return [*chosen.values(), *unknown]


def _one_source_per_session(files: list[SourceFile]) -> list[SourceFile]:
    """Drop a compressed file while its plain one, which may be newer, exists."""
    plain = {source.rel_path for source in files}
    return [
        source
        for source in files
        if not source.compressed or source.archive_rel_path not in plain
    ]


def _without_ssh_copies(host_slug: str, files: list[SourceFile]) -> list[SourceFile]:
    """Drop Claude Desktop's copies of SSH sessions archived from their own host."""
    copies = {}
    for source in files:
        folder, _, _ = source.rel_path.partition("/")
        sid = folder[len(SSH_COPY_PREFIX) :]
        if folder.startswith(SSH_COPY_PREFIX) and SESSION_UUID.fullmatch(sid):
            copies[source.rel_path] = sid
    if not copies:
        return files
    # The copy is flat, while the original nests its subagent logs.
    archived: dict[tuple[str, str], int] = {}
    for sid in set(copies.values()):
        for projects in MIRROR_ROOT.glob("hosts/*/projects"):
            if projects.parent.name == host_slug:
                continue
            found = [*projects.glob(f"*/{sid}.jsonl.gz")]
            for folder in projects.glob(f"*/{sid}"):
                found += folder.rglob("*.jsonl.gz")
            for path in found:
                key = (sid, path.name[: -len(".gz")])
                size = read_sidecar_size(path) or 0
                archived[key] = max(size, archived.get(key, 0))
    return [
        source
        for source in files
        if source.rel_path not in copies
        or source.size is None
        or archived.get(
            (copies[source.rel_path], PurePosixPath(source.rel_path).name), -1
        )
        < source.size
    ]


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


# Older copies kept beside the latest one, named after their content.
KEPT_COPY = re.compile(r".+-kept-[0-9a-f]{16}(\.[^.]+)?\.gz")
# Rows that hold session history, by the columns that identify them. The tools
# rewrite their other tables freely. In databases not listed here all rows count.
HISTORY_TABLES = {
    OPENCODE_DB: {
        "session": "id",
        "message": "id",
        "part": "id",
        "session_message": "id",
    },
    "session-store.db": {
        "sessions": "id",
        "turns": "session_id, turn_index",
        "checkpoints": "session_id, checkpoint_number",
        "assistant_usage_events": "session_id, created_at",
    },
}


def size_sidecar(path: Path) -> Path:
    return path.with_name(f"{path.name}.size")


def hash_sidecar(path: Path) -> Path:
    return path.with_name(f"{path.name}.sha256")


def source_mtime_sidecar(path: Path) -> Path:
    return path.with_name(f"{path.name}.source-mtime")


def pruned_marker(path: Path) -> Path:
    """Marks an archive whose source `prune` deleted."""
    return path.with_name(f"{path.name}.pruned")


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


def _source_mtime_matches(local_gz_path: Path, mtime_ns: int) -> bool:
    try:
        sidecar = source_mtime_sidecar(local_gz_path)
        with os.fdopen(_regular_file(sidecar), encoding="ascii") as handle:
            return handle.read().strip() == str(mtime_ns)
    except (FileNotFoundError, UnicodeError):
        return False


@contextlib.contextmanager
def _uncompressed(raw: IO[bytes], rel_path: str) -> Generator[IO[bytes], None, None]:
    if not rel_path.endswith(COMPRESSED_LOG):
        yield raw
        return
    try:
        with zstd_stream.open_zstd(raw) as content:
            yield content
    except zstd_stream.ZstdError as exc:
        raise HostError(f"cannot decompress {rel_path!r}: {exc}") from exc


def _archive_holds(
    source_path: Path, local_gz_path: Path, *, prefix: bool = False
) -> bool:
    """Whether the archive has exactly the source's content, compared byte by byte.

    With `prefix`, the source may continue after the archived content.
    """
    try:
        with contextlib.ExitStack() as stack:
            raw = stack.enter_context(os.fdopen(_regular_file(source_path), "rb"))
            raw_gz = stack.enter_context(os.fdopen(_regular_file(local_gz_path), "rb"))
            source = stack.enter_context(_uncompressed(raw, source_path.name))
            archived = stack.enter_context(gzip.GzipFile(fileobj=raw_gz))
            while True:
                chunk = archived.read(1024 * 1024)
                if source.read(len(chunk) or 1) != chunk:
                    return prefix and not chunk
                if not chunk:
                    return True
    except (OSError, EOFError, HostError, zlib.error):
        return False


def needs_download(
    remote_size: int | None, local_gz_path: Path, source: SourceFile | None = None
) -> bool:
    if not local_gz_path.is_file():
        return True
    try:
        local_size = read_sidecar_size(local_gz_path)
    except InvalidSidecar:
        local_size = None
    if remote_size is None:
        if local_size is None:
            return True
        remote_size = local_size  # the time decides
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
    if not _source_mtime_matches(local_gz_path, source.mtime_ns):
        return True
    return gzip_uncompressed_size(local_gz_path) != local_size


def _archive_is_longer(local_gz_path: Path, source_size: int | None) -> bool:
    """Whether a file that needs no download was kept for being longer."""
    if source_size is None:
        return False
    try:
        return read_sidecar_size(local_gz_path) != source_size
    except InvalidSidecar:
        return True


def atomic_gzip_from_stream(source, final_path: Path) -> int:
    tmp_path, tmp_sidecar, count = write_gzip_temps(source, final_path)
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


@contextlib.contextmanager
def _open_local(rel_path: str, root: Path) -> Generator[IO[bytes], None, None]:
    rel = _safe_relative_path(rel_path)
    source_path = root / rel
    if source_path.is_symlink() or not source_path.is_file():
        raise HostError(f"unsafe local source file: {rel_path!r}")
    if not _under_root(source_path.resolve(), root.resolve()):
        raise HostError(f"local source outside root: {rel_path!r}")
    with os.fdopen(_regular_file(source_path), "rb") as raw:
        with _uncompressed(raw, rel_path) as source:
            yield source


def _preserve_rewrite(archive: Path, candidate: Path) -> str:
    """A proper prefix adds no history. Keep other shorter logs out of the reader glob."""
    if os.path.lexists(pruned_marker(archive)):
        return ""
    same = True
    digest = hashlib.sha256()
    size = 0
    with (
        os.fdopen(_regular_file(archive), "rb") as old,
        os.fdopen(_regular_file(candidate), "rb") as new,
        gzip.GzipFile(fileobj=old) as original,
        gzip.GzipFile(fileobj=new) as shorter,
    ):
        for chunk in iter(lambda: shorter.read(1024 * 1024), b""):
            size += len(chunk)
            digest.update(chunk)
            if same and original.read(len(chunk)) != chunk:
                same = False
    if same:
        return ""
    checksum = digest.hexdigest()
    revision = archive.with_name(f"{archive.name}.rewrite-{checksum[:16]}")
    # Sync holds the archive lock. Publish the private, complete transfer
    # atomically on filesystems that do not support hard links.
    if os.path.lexists(revision):
        if _gzip_metadata(revision, with_hash=True) != (size, checksum):
            raise HostError("conflicting or damaged shorter revision")
    else:
        os.replace(candidate, revision)
        print(
            f"{archive.name}: kept divergent shorter log as {revision.name}", flush=True
        )
    return checksum


def _comparison_stamp(source: SourceFile, final: Path) -> tuple[Path, str]:
    # Unlike the canonical mtime, this stamp never authorizes pruning the source.
    info = final.stat()
    key = f"{source.size}:{source.compressed_size}:{source.mtime_ns}:{info.st_ino}:{info.st_ctime_ns}"
    return final.with_name(final.name + ".shorter"), key


def _check_shorter_log(host: Host, item: PlannedFile) -> bool:
    """False when a fresh comparison needs an unavailable decoder."""
    source, final, root = item.source, item.final_path, item.root
    if source.size == 0 or os.path.lexists(pruned_marker(final)):
        return True
    stamp, key = _comparison_stamp(source, final)
    if source.mtime_ns is not None:
        try:
            with os.fdopen(_regular_file(stamp), encoding="ascii") as handle:
                previous, _, checksum = handle.read(256).strip().partition(" ")
            if previous == key and (
                checksum == "prefix"
                or (
                    re.fullmatch("[0-9a-f]{64}", checksum)
                    and (
                        meta := _gzip_metadata(
                            final.with_name(f"{final.name}.rewrite-{checksum[:16]}"),
                            with_hash=True,
                        )
                    )
                    is not None
                    and meta[1] == checksum
                    and source.size in (None, meta[0])
                )
            ):
                return True
        except (FileNotFoundError, UnicodeError):
            pass
    if source.compressed and zstd_stream.decoder() is None:
        return False
    if isinstance(root, Path):
        fetched = _fetched_local(source.rel_path, final, root)
    else:
        fetched = _fetched_remote(
            host.ssh or "", source.rel_path, final, source.size or 0, root
        )
    with fetched as (candidate, _, count):
        if count < (source.size or 0):
            raise HostError("shorter source changed during transfer. Retry sync")
        checksum = _preserve_rewrite(final, candidate) or "prefix"
    if source.mtime_ns is not None and source.size in (count, None):
        _atomic_text_write(stamp, f"{key} {checksum}\n", "ascii")
    return True


def _save_shorter(final: Path, candidate: Path, source: SourceFile | None) -> None:
    checksum = _preserve_rewrite(final, candidate) or "prefix"
    if (
        source is not None
        and source.size is None
        and source.mtime_ns is not None
        and not os.path.lexists(pruned_marker(final))
    ):
        stamp, key = _comparison_stamp(source, final)
        _atomic_text_write(stamp, f"{key} {checksum}\n", "ascii")


def _keeps_longer(final_path: Path, rel_path: str, count: int) -> bool:
    """Whether the archive is longer than a log whose length was unknown until now."""
    if not rel_path.endswith(COMPRESSED_LOG):
        return False
    archived_size = gzip_uncompressed_size(final_path)
    return archived_size is not None and archived_size > count


def download_local(
    rel_path: str,
    final_path: Path,
    root: Path = LOCAL_PROJECTS_ROOT,
    expected_size: int = 0,
    source: SourceFile | None = None,
) -> bool:
    """Archive a file. False if the archive stays because it is longer."""
    with _fetched_local(rel_path, final_path, root) as (tmp_path, tmp_sidecar, count):
        if count < expected_size:
            raise HostError(
                f"local download truncated: expected at least {expected_size}, got {count}"
            )
        if _keeps_longer(final_path, rel_path, count):
            _save_shorter(final_path, tmp_path, source)
            return False
        promote_gzip_temps(final_path, tmp_path, tmp_sidecar)
        return True


@contextlib.contextmanager
def _fetched_local(
    rel_path: str, final_path: Path, root: Path
) -> Generator[tuple[Path, Path, int], None, None]:
    with _open_local(rel_path, root) as source:
        tmp_path, tmp_sidecar, count = write_gzip_temps(source, final_path)
    try:
        yield tmp_path, tmp_sidecar, count
    finally:
        tmp_path.unlink(missing_ok=True)
        tmp_sidecar.unlink(missing_ok=True)


@contextlib.contextmanager
def _receive_remote_gzip(
    argv: list[str],
    final_path: Path,
    payload: bytes | None = None,
    rel_path: str = "",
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
            with _uncompressed(process.stdout, rel_path) as source:
                tmp_path, tmp_sidecar, count = write_gzip_temps(source, final_path)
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


@contextlib.contextmanager
def _fetched_remote(
    ssh_prefix: str, rel_path: str, final_path: Path, expected_size: int, root: str
) -> Generator[tuple[Path, Path, int], None, None]:
    """A complete remote file as temporary gzip and size files beside final_path."""
    with _receive_remote_gzip(
        remote_cat_argv(ssh_prefix, rel_path, root), final_path, rel_path=rel_path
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
        yield tmp_path, tmp_sidecar, count


def download_remote(
    ssh_prefix: str,
    rel_path: str,
    final_path: Path,
    expected_size: int,
    root: str = REMOTE_PROJECTS_ROOT_SHELL,
    source: SourceFile | None = None,
) -> bool:
    """Archive a file. False if the archive stays because it is longer."""
    with _fetched_remote(ssh_prefix, rel_path, final_path, expected_size, root) as (
        tmp_path,
        tmp_sidecar,
        count,
    ):
        if _keeps_longer(final_path, rel_path, count):
            _save_shorter(final_path, tmp_path, source)
            return False
        promote_gzip_temps(final_path, tmp_path, tmp_sidecar)
        return True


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
                raise HostError("local database snapshot timed out")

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


def _snapshot_covers(
    new_db: Path, old_db: Path, tables: dict[str, str] | None = None
) -> bool:
    """Whether new_db has every row of old_db in `tables`, or in all tables."""

    def uri(path: Path) -> str:
        # immutable keeps SQLite from creating WAL files beside the snapshot.
        return f"{path.resolve().as_uri()}?mode=ro&immutable=1"

    try:
        with contextlib.closing(sqlite3.connect(uri(old_db), uri=True)) as conn:
            conn.execute("ATTACH ? AS new", (uri(new_db),))
            rows = conn.execute(
                "SELECT name FROM main.sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite~_%' ESCAPE '~'"
            )
            present = [name for (name,) in rows]
            if tables is None:
                tables = {}
                for name in present:
                    info = conn.execute(
                        "SELECT name, pk FROM pragma_table_info(?)", (name,)
                    )
                    keys = [_sql_name(column) for column, key in info if key]
                    tables[name] = ", ".join(keys) or "rowid"
            elif next(iter(tables)) not in present:
                return False
            return not any(
                conn.execute(
                    f"SELECT {keys} FROM main.{_sql_name(table)} EXCEPT "
                    f"SELECT {keys} FROM new.{_sql_name(table)} LIMIT 1"
                ).fetchone()
                for table, keys in tables.items()
                if table in present
            )
    except sqlite3.Error:
        return False


def _sql_name(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _lines_cover(new_gz: Path, old_gz: Path) -> bool:
    """Whether every line of old_gz is also in new_gz."""
    with gzip.open(new_gz) as new, gzip.open(old_gz) as old:
        lines = {line.rstrip(b"\n") for line in new}
        return all(line.rstrip(b"\n") in lines for line in old)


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


def _keep_beside(old_gz: Path, content: tuple[int, str | None] | None) -> None:
    """Keep a copy of an archive about to be replaced.

    `content` is its uncompressed size and hash, or None when it is damaged.
    """
    stem, suffix = os.path.splitext(old_gz.name[: -len(".gz")])
    if content is None:
        # Not named .gz, since no reader can use it.
        name = f"{stem}-kept-{sha256_file(old_gz)[:16]}{suffix}.damaged"
        kept = old_gz.with_name(name)
        _copy_beside(old_gz, kept)
    else:
        size, digest = content
        assert digest is not None
        kept = old_gz.with_name(f"{stem}-kept-{digest[:16]}{suffix}.gz")
        if _gzip_metadata(kept, with_hash=True) != content:
            _copy_beside(old_gz, kept)
            write_size_sidecar(kept, size)
            write_hash_sidecar(kept, digest)
    print(
        f"{stem}: the new copy lacks archived history, kept the old one as {kept}",
        flush=True,
    )


def _keep_superseded_snapshot(old_gz: Path, new: Path, new_digest: str) -> None:
    """Before `new` replaces `old_gz`, keep a copy if history would be lost.

    `new` is a database or a gzip of one. Snapshots that cannot be compared are
    kept.
    """
    if not old_gz.is_file() or old_gz.stat().st_size == 0:
        return
    folder = old_gz.parent
    old_db = new_db = None
    try:
        try:
            old_db = _unpack_snapshot(old_gz, folder)
        except (gzip.BadGzipFile, EOFError, zlib.error):
            with contextlib.suppress(InvalidSidecar):
                if read_hash_sidecar(old_gz) == new_digest:
                    return
            _keep_beside(old_gz, None)
            return
        digest = sha256_file(old_db)
        if digest == new_digest:
            return
        if not new.name.endswith(".db"):
            new = new_db = _unpack_snapshot(new, folder)
        tables = HISTORY_TABLES.get(old_gz.name[: -len(".gz")])
        if not _snapshot_covers(new, old_db, tables):
            _keep_beside(old_gz, (old_db.stat().st_size, digest))
    finally:
        for path in (old_db, new_db):
            if path is not None:
                path.unlink(missing_ok=True)


def mirror_database_local(source_path: Path, final_path: Path) -> tuple[bool, int, str]:
    _ensure_safe_mirror_output(final_path)
    snapshot_path: Path | None = None
    try:
        snapshot_path, size, digest = create_sqlite_snapshot(
            source_path, final_path.parent
        )
        if _snapshot_is_current(final_path, size, digest):
            return False, size, digest
        _keep_superseded_snapshot(final_path, snapshot_path, digest)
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


def mirror_database_remote(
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
                    f"remote database backup failed: exit {returncode}{detail}"
                )
            size, digest = _parse_remote_opencode_meta(stderr)
            if count != size:
                raise HostError(
                    f"remote database backup size mismatch: {count} != {size}"
                )
            if _snapshot_is_current(final_path, size, digest):
                return False, size, digest
            _keep_superseded_snapshot(final_path, tmp_path, digest)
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
            raise HostError("invalid remote database metadata") from exc
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise HostError("invalid remote database digest")
        return size, digest
    raise HostError("remote database metadata missing")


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
                (
                    ".gz",
                    ".gz.size",
                    ".gz.sha256",
                    ".gz.source-mtime",
                    ".gz.pruned",
                    ".damaged",
                )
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


def write_size_sidecar(final_path: Path, size: int) -> None:
    sidecar = size_sidecar(final_path)
    _ensure_safe_mirror_output(sidecar)
    _atomic_text_write(sidecar, f"{size}\n", "ascii")


# --- Universal CLI contract helpers -------------------------------------------


def _lastsync_is_fresh() -> bool:
    if not LASTSYNC_PATH.exists():
        return False
    try:
        with os.fdopen(_regular_file(LASTSYNC_PATH), encoding="utf-8") as handle:
            raw = handle.read().strip()
        ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (HostError, OSError, ValueError):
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
        help="verbose stderr (per-file decisions, SSH commands)",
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
    sys.stdout.write(buf)
    sys.stdout.flush()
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
    decoder = zstd_stream.decoder()
    if decoder:
        print(f"ok zstd decoder: {decoder}")
    else:
        print(f"warning compressed Codex sessions cannot be archived: {NO_ZSTD}")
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


def _is_session_artifact(host_slug: str, path: Path) -> bool:
    """Whether an archived file is a session, and not a file that belongs to one."""
    parts = path.relative_to(host_root(host_slug)).parts
    if {"subagents", "tool-results"} & set(parts) or KEPT_COPY.fullmatch(path.name):
        return False
    if parts[0] == "harnesses" and len(parts) > 3:
        areas = {"sessions": ".jsonl.gz", "latest": ".db.gz", "conversations": ".db.gz"}
        return parts[2] in areas and path.name.endswith(areas[parts[2]])
    return path.name.endswith((".jsonl.gz", ".db.gz"))


def _walk_mirror_artifacts(host_slug: str) -> list[Path]:
    return [
        path
        for path in list_local_mirror(host_slug)
        if _is_session_artifact(host_slug, path)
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
    size: float = n
    for unit in ("B", "KB", "MB", "GB"):
        if abs(size) < 1024:
            return f"{size:.1f}{unit}" if unit != "B" else f"{n}{unit}"
        size /= 1024
    return f"{size:.1f}TB"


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
    if stats.files_seen == 0 and errors:
        return "✗"
    if errors:
        return "⚠"
    return "✓"


def print_sync_summary(hosts: list[Host], stats_by_host: list[HostStats]) -> None:
    print("\n=== sync summary ===")
    for host, stats in zip(hosts, stats_by_host, strict=False):
        marker = host_marker(stats)
        errors = stats.errors or []
        print(f"{marker} {host.slug}:")
        print(f"    seen={stats.files_seen} downloaded={stats.files_downloaded}")
        for harness_id in HARNESS_ORDER:
            hstats = stats.harnesses.get(harness_id)
            if hstats is None:
                continue
            print(
                f"    {harness_id}: status={hstats.status} seen={hstats.files_seen} "
                f"downloaded={hstats.files_downloaded}"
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
    if host.home:
        # Custom roots belong to this account, so another home uses the defaults.
        default = harness.definition.default_remote_path
        default = default.replace("$XDG_DATA_HOME/", "$HOME/.local/share/")
        return host.home / default.replace("$HOME/", "")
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


def _write_source_mtime(
    final_path: Path, source: SourceFile, *, identical: bool = True
) -> None:
    if source.mtime_ns is not None:
        if identical and source.compressed and source.size is None:
            # The entire source is already here. Avoid a second SSH transfer.
            stamp, key = _comparison_stamp(source, final_path)
            _atomic_text_write(stamp, f"{key} prefix\n", "ascii")
        _atomic_text_write(
            source_mtime_sidecar(final_path), f"{source.mtime_ns}\n", "ascii"
        )


def _is_current(item: PlannedFile) -> bool:
    """Whether the source has the time of the last sync that dealt with it."""
    size = item.source.size or 0
    if item.kind != DATABASE and item.final_path.is_file():
        try:
            if size > (read_sidecar_size(item.final_path) or 0):
                return False
        except InvalidSidecar:
            return False
    return not needs_download(None, item.final_path, item.source)


def _mirror_other(host: Host, item: PlannedFile) -> str:
    """Archive a file that is not an append-only log, and say what was done."""
    source, final_path, root = item.source, item.final_path, item.root
    if _is_current(item):
        return "unchanged"
    if item.kind == DATABASE:
        if isinstance(root, Path):
            updated, _, _ = mirror_database_local(root / source.rel_path, final_path)
        elif remote_has_python(host.ssh or ""):
            path = f"{root}/{source.rel_path}"
            updated, _, _ = mirror_database_remote(host.ssh or "", path, final_path)
        else:
            return "needs python3"
        _write_source_mtime(final_path, source)
        return "archived" if updated else "unchanged"
    if isinstance(root, Path):
        fetched = _fetched_local(source.rel_path, final_path, root)
    else:
        fetched = _fetched_remote(
            host.ssh or "", source.rel_path, final_path, source.size or 0, root
        )
    outcome = "archived"
    with fetched as (tmp_path, tmp_sidecar, count):
        if item.kind == DOCUMENT and final_path.is_file():
            old = _gzip_metadata(final_path, with_hash=True)
            if old is None:
                _keep_beside(final_path, None)
            elif count <= old[0] and _lines_cover(final_path, tmp_path):
                write_size_sidecar(final_path, old[0])
                outcome = "kept" if count < old[0] else "unchanged"
            elif not _lines_cover(tmp_path, final_path):
                _keep_beside(final_path, old)
        if outcome == "archived":
            promote_gzip_temps(final_path, tmp_path, tmp_sidecar)
    _write_source_mtime(final_path, source)
    return outcome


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

    root = (
        _harness_local_path(host, harness)
        if host.local
        else _harness_remote_path(harness)
    )
    parts = HARNESS_PARTS[harness.id]
    if host.fixture:
        parts = parts[:1]
    # The download limit applies after the plan, which only leaves a Pi listing
    # as it is.
    enum_limit = remaining_limit if harness.id == HARNESS_PI else None
    unreadable: list[str] = []
    planned: list[PlannedFile] = []
    t_enum = time.monotonic()
    try:
        present = (
            root.is_dir()
            if isinstance(root, Path)
            else remote_path_exists(host.ssh or "", root, "dir")
        )
        if present:
            print(f"{host.slug}: enumerating {harness.id}", flush=True)
        rollouts = _archived_rollouts(host.slug) if harness.id == HARNESS_CODEX else {}
        for part in parts:
            if not part.folder and not present:
                continue
            folder = _beside(root, part.folder)
            options = (enum_limit, part.max_depth, unreadable, part.patterns)
            if isinstance(folder, Path):
                files = enumerate_local(folder, *options)
            else:
                files = enumerate_remote(host.ssh or "", folder, *options)
            files = _one_source_per_session(_with_wal_times(files))
            if harness.id == HARNESS_CLAUDE_CODE and not part.folder:
                found = len(files)
                files = _without_ssh_copies(host.slug, files)
                if len(files) < found:
                    print(
                        f"{host.slug}: {harness.id} skipped {found - len(files)} "
                        "copies of SSH sessions archived from another host",
                        flush=True,
                    )
            planned += _plan_files(
                host.slug, harness.id, part.folder, folder, files, rollouts
            )
    except (HostError, OSError) as exc:
        stats.add_error("enumerate", str(exc), harness=harness.id)
        print(f"{host.slug}: {harness.id} enumerate FAILED: {exc}", flush=True)
        return remaining_limit
    for message in unreadable:
        stats.add_error("enumerate", message, harness=harness.id)
    if not present and not planned and not unreadable:
        hstats.status = "absent"
        print(f"{host.slug}: {harness.id} absent", flush=True)
        return remaining_limit

    files = _one_file_per_entry(planned)
    files.sort(key=lambda item: item.kind != LOG)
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
    for item in files:
        try:
            _safe_relative_path(item.source.rel_path)
            destinations[item.label] = item.final_path
        except HostError as exc:
            stats.add_error("download", str(exc), item.label, harness.id)
    undecodable = without_python = 0
    try:
        conflicts = _mirror_conflicts(destinations)
    except (HostError, OSError) as exc:
        stats.add_error("local_io", str(exc), harness=harness.id)
        return remaining_limit
    total_files = len(files)
    progress(host.slug, f"{harness.id} mirror", 0, total_files, downloaded=0, errors=0)
    for index, item in enumerate(files, start=1):
        source = item.source
        final_path = item.final_path
        try:
            if item.label not in destinations:
                continue
            if item.label in conflicts:
                stats.add_error(
                    "local_write",
                    "archive path collision on this filesystem",
                    item.label,
                    harness.id,
                )
                continue
            if item.kind != LOG:
                outcome = _mirror_other(host, item)
                hstats.files_downloaded += outcome == "archived"
                stats.files_downloaded += outcome == "archived"
                hstats.files_kept_longer += outcome == "kept"
                without_python += outcome == "needs python3"
                if verbose:
                    print(
                        f"{host.slug}: {harness.id} {outcome} {item.label}", flush=True
                    )
                continue
            if not needs_download(source.size, final_path, source):
                kept_longer = _archive_is_longer(final_path, source.size)
                hstats.files_kept_longer += kept_longer
                # Old versions also stamped shorter, unknown-length compressed
                # files without comparing them. Check those once after upgrade.
                if kept_longer or (source.compressed and source.size is None):
                    if not _check_shorter_log(host, item):
                        undecodable += 1
                        continue
                if verbose:
                    reason = "keep longer archive" if kept_longer else "skip"
                    print(
                        f"{host.slug}: {harness.id} {reason} {item.label} ({source.size} bytes)",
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
            if source.compressed and zstd_stream.decoder() is None:
                undecodable += 1
                continue
            if host.local and final_path.is_file():
                source_path = Path(item.root) / source.rel_path
                if source.compressed and _archive_holds(source_path, final_path):
                    # Compression left the content alone, so only the time is new.
                    size = source.size or gzip_uncompressed_size(final_path)
                    if size is not None:
                        write_size_sidecar(final_path, size)
                    _write_source_mtime(final_path, source)
                    continue
                if pruned_marker(final_path).is_file() and not _archive_holds(
                    source_path, final_path, prefix=True
                ):
                    raise HostError(
                        "this session started again after its log was pruned; the "
                        "archive keeps the pruned log, the new one is only at its source"
                    )
            if verbose:
                print(
                    f"{host.slug}: {harness.id} download {item.label} ({source.size} bytes)",
                    flush=True,
                )
            if isinstance(item.root, Path):
                archived = download_local(
                    source.rel_path, final_path, item.root, source.size or 0, source
                )
            else:
                archived = download_remote(
                    host.ssh or "",
                    source.rel_path,
                    final_path,
                    source.size or 0,
                    item.root,
                    source,
                )
            _write_source_mtime(final_path, source, identical=archived)
            hstats.files_downloaded += archived
            stats.files_downloaded += archived
            hstats.files_kept_longer += not archived
        except OSError as exc:
            stats.add_error("local_write", str(exc), item.label, harness.id)
            if verbose:
                print(
                    f"{host.slug}: {harness.id} local write error {item.label}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        except (HostError, sqlite3.Error) as exc:
            stats.add_error("download", str(exc), item.label, harness.id)
            if verbose:
                print(
                    f"{host.slug}: {harness.id} download error {item.label}: {exc}",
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
    if undecodable:
        message = f"{undecodable} compressed sessions could not be read: {NO_ZSTD}"
        stats.add_error("download", message, harness=harness.id)
        print(f"{host.slug}: {harness.id} {message}", flush=True)
    if without_python:
        message = f"{without_python} databases were not archived: this needs python3 on the host"
        stats.add_error("download", message, harness=harness.id)
        print(f"{host.slug}: {harness.id} {message}", flush=True)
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
            updated, size, digest = mirror_database_local(db_path, final_path)
        else:
            db_text = _harness_remote_path(harness)
            if not remote_path_exists(host.ssh or "", db_text, "file"):
                hstats.status = "absent"
                print(f"{host.slug}: {harness.id} absent", flush=True)
                return remaining_limit
            updated, size, digest = mirror_database_remote(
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


def process_host(
    host: Host,
    harnesses: dict[str, HarnessConfig],
    limit: int | None = None,
    verbose: bool = False,
) -> HostStats:
    t_start = time.monotonic()
    stats = HostStats(started=utc_now())
    _mark_disabled_harnesses(stats, host, harnesses)
    remaining_limit = limit
    for harness in _active_harnesses_for_host(host, harnesses):
        if remaining_limit is not None and remaining_limit <= 0:
            break
        if harness.kind == "sqlite":
            remaining_limit = _mirror_opencode_harness(
                host, harness, stats, remaining_limit, verbose
            )
        else:
            remaining_limit = _mirror_jsonl_harness(
                host, harness, stats, remaining_limit, verbose
            )

    print(
        f"{host.slug}: mirror leg done in {time.monotonic() - t_start:.1f}s, downloaded={stats.files_downloaded}",
        flush=True,
    )
    write_last_sync(host.slug, stats, limited=limit is not None)
    return stats


def cmd_sync(_args: argparse.Namespace) -> int:
    config = load_config(
        Path(_args.config).expanduser() if _args.config is not None else None
    )
    set_archive_root(_args.archive_root)
    _write_internal_log(config, "start command=sync")
    if _args.limit is not None and _args.limit < 1:
        print("ERROR: --limit must be >= 1", file=sys.stderr)
        return 2
    debug = bool(getattr(_args, "debug", False))

    with sync_lock():
        cleanup_tmp_files()
        max_workers = min(4, max(1, len(config.hosts)))
        finished: dict[int, HostStats] = {}
        # Claude Desktop keeps copies of its SSH sessions, so a home that can
        # have them goes last, when the originals are archived.
        claude = config.harnesses[HARNESS_CLAUDE_CODE]

        def sync_round(host: Host) -> int:
            if host.home is not None:
                return 2
            if not host.local or host.fixture:
                return 0
            projects = _harness_local_path(host, claude)
            return int(any(projects.glob(f"{SSH_COPY_PREFIX}*")))

        # Decided once, because the sync changes what it looks at.
        rounds = [sync_round(host) for host in config.hosts]
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            for current_round in range(3):
                future_by_index = {
                    pool.submit(
                        process_host,
                        host,
                        config.harnesses,
                        _args.limit,
                        debug,
                    ): index
                    for index, host in enumerate(config.hosts)
                    if rounds[index] == current_round
                }
                for future in as_completed(future_by_index):
                    finished[future_by_index[future]] = future.result()
        stats_by_host = [finished[index] for index in range(len(config.hosts))]
        if (
            MIRROR_ROOT == DEFAULT_MIRROR_ROOT
            and _args.limit is None
            and all(not stats.errors for stats in stats_by_host)
        ):
            _lastsync_write()

    error_count = sum(len(stats.errors or []) for stats in stats_by_host)
    total_downloads = sum(stats.files_downloaded for stats in stats_by_host)
    hard_local_errors = sum(
        1
        for host, stats in zip(config.hosts, stats_by_host, strict=False)
        for err in (stats.errors or [])
        if err["phase"] in {"local_io", "local_write"}
        or (
            host.local
            and err["phase"] in {"enumerate", "download", "opencode_snapshot"}
        )
    )
    print_sync_summary(config.hosts, stats_by_host)
    print(f"total: downloaded={total_downloads}")
    if error_count:
        print(
            f"WARNING: sync completed with {error_count} per-file/provider warning(s); see host .meta/last-sync.json for details",
            file=sys.stderr,
        )
    if hard_local_errors:
        return 1
    return 0


# --- Prune -------------------------------------------------------------------

PRUNE_KEEP_REASONS = {
    "recent": "changed recently",
    "unarchived": "not archived",
    "changed": "differs from the archive",
    "busy": "in use",
    "parent": "needed by a kept session",
}
# How Codex and Pi headers name the session a fork or subagent came from.
PARENT_KEYS = ("forked_from_id", "parent_thread_id", "parentSession")


@dataclass
class PruneUnit:
    """The files of one session that go or stay together."""

    harness_id: str
    session_id: str
    folder: Path | None = None  # its own folder, which may hold other files too
    # Source path, archived copy, and the source's size, time and inode.
    files: list[tuple[Path, Path, tuple[int, int, int]]] = field(default_factory=list)

    @property
    def disk_bytes(self) -> int:
        return sum(state[0] for _source, _archived, state in self.files)


def _file_state(path: Path) -> tuple[int, int, int]:
    info = path.lstat()
    return info.st_size, info.st_mtime_ns, info.st_ino


def _folder_times(folder: Path | None) -> list[int]:
    """When each file in a session's folder changed, archived or not."""
    if folder is None or not folder.is_dir():
        return []
    files = enumerate_local(folder, patterns=("*",))
    return [source.mtime_ns or 0 for source in files]


def _prune_units(host: Host, harness: HarnessConfig) -> list[PruneUnit]:
    root = _harness_local_path(host, harness)
    units: dict[object, PruneUnit] = {}
    planned: list[PlannedFile] = []
    rollouts = _archived_rollouts(host.slug) if harness.id == HARNESS_CODEX else {}
    for part in HARNESS_PARTS[harness.id]:
        if part.folder in {"", CODEX_ARCHIVED}:
            folder = _beside(root, part.folder)
            assert isinstance(folder, Path)
            files = enumerate_local(folder, None, part.max_depth, None, part.patterns)
            planned += _plan_files(
                host.slug, harness.id, part.folder, folder, files, rollouts
            )
    for item in planned:
        if item.kind != LOG:
            continue
        source = item.source
        path = Path(item.root) / source.rel_path
        rel = PurePosixPath(source.archive_rel_path)
        session_id = rel.name[: -len(".jsonl")]
        key: object = rel
        folder = None
        if harness.id == HARNESS_CLAUDE_CODE:
            if len(rel.parts) > 2:
                session_id = rel.parts[1]
                if not SESSION_UUID.fullmatch(session_id):
                    continue  # such as the project's memory folder
            elif len(rel.parts) < 2:
                continue
            key = (rel.parts[0], session_id)
            folder = root / rel.parts[0] / session_id
        elif harness.id == HARNESS_COPILOT:
            session_id = rel.parts[0]
            folder = path.parent
        elif harness.id == HARNESS_CODEX:
            session_id = session_id[-36:]
            key = item.final_path
        unit = units.setdefault(key, PruneUnit(harness.id, session_id, folder))
        with contextlib.suppress(FileNotFoundError):
            unit.files.append((path, item.final_path, _file_state(path)))
    for unit in units.values():
        # The main log goes last, so that an interrupted run can be repeated.
        unit.files.sort(key=lambda item: -len(item[0].parts))
    return [unit for unit in units.values() if unit.files]


def _process_exists(pid: object) -> bool:
    try:
        os.kill(int(str(pid)), 0)
    except PermissionError:
        return True
    except (OSError, ValueError, OverflowError):
        return False
    return True


def _open_paths() -> set[str]:
    """Files that this user's processes have open."""
    if not Path("/proc/self/fd").is_dir():
        try:
            listing = subprocess.run(
                ["lsof", "-nP", "-Fn", "-u", str(os.getuid())],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=60,
            ).stdout
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HostError(f"cannot tell which files are in use: {exc}") from exc
        return {os.fsdecode(line[1:]) for line in listing.split(b"\n") if line}
    paths = set()
    for process in Path("/proc").iterdir():
        if process.name.isdigit():
            with contextlib.suppress(OSError):
                for entry in os.scandir(process / "fd"):
                    with contextlib.suppress(OSError):
                        paths.add(os.readlink(entry.path))
    return paths


def _in_use(unit: PruneUnit, root: Path, open_paths: set[str]) -> bool:
    if any(os.path.realpath(path) in open_paths for path, _, _ in unit.files):
        return True
    if unit.harness_id == HARNESS_COPILOT and unit.folder is not None:
        return any(
            _process_exists(lock.name.split(".")[1])
            for lock in unit.folder.glob("inuse.*.lock")
        )
    if unit.harness_id == HARNESS_CLAUDE_CODE:
        # Claude Code does not keep a log open, but lists its running sessions.
        for marker in (root.parent / "sessions").glob("*.json"):
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                running = json.loads(marker.read_text(encoding="utf-8"))
                if running["sessionId"] == unit.session_id and _process_exists(
                    running["pid"]
                ):
                    return True
    return False


def _keep_reason(
    unit: PruneUnit, root: Path, cutoff_ns: int, open_paths: set[str]
) -> str | None:
    """Why a session must stay, judged by times, sizes and locks only."""
    times = [state[1] for _source, _archived, state in unit.files]
    if max(times + _folder_times(unit.folder)) > cutoff_ns:
        return "recent"
    if not all(archived.is_file() for _source, archived, _state in unit.files):
        return "unarchived"
    for source, archived, state in unit.files:
        size: int | None = state[0]
        if source.name.endswith(COMPRESSED_LOG):
            size = _zstd_content_size(source)
        try:
            archived_size = read_sidecar_size(archived)
        except InvalidSidecar:
            archived_size = None
        if (
            archived_size is None
            or size not in (None, archived_size)
            or not _source_mtime_matches(archived, state[1])
        ):
            return "changed"
    return "busy" if _in_use(unit, root, open_paths) else None


def _parents(unit: PruneUnit) -> set[str]:
    """Sessions whose files this one may still need."""
    parents: set[str] = set()
    if unit.harness_id == HARNESS_COPILOT:
        return parents
    for path, _archived, _state in unit.files:
        if not path.name.endswith((".jsonl", COMPRESSED_LOG)):
            continue
        with os.fdopen(_regular_file(path), "rb") as raw:
            if unit.harness_id == HARNESS_CLAUDE_CODE:
                parents |= _claude_references(raw)
                continue
            with _uncompressed(raw, path.name) as content:
                try:
                    header = json.loads(content.readline())
                except ValueError:
                    continue
        if isinstance(header, dict) and isinstance(header.get("payload"), dict):
            header = header["payload"]
        if isinstance(header, dict):
            for key in PARENT_KEYS:
                if isinstance(header.get(key), str):
                    name = PurePosixPath(header[key]).name
                    parents.add(name[:-6] if name.endswith(".jsonl") else name)
    return parents - {unit.session_id}


def _claude_references(raw: IO[bytes]) -> set[str]:
    """Ids of the sessions whose saved tool results or subagents a log mentions.

    A fork copies such paths from its parent, whose folder they point into.
    """
    found: set[str] = set()
    tail = b""
    while True:
        chunk = raw.read(4 * 1024 * 1024)
        if not chunk:
            return found
        text = tail + chunk
        for folder in (b"/tool-results", b"/subagents"):
            at = text.find(folder)
            while at >= 0:
                name = text[max(0, at - 36) : at].decode("ascii", "replace")
                if SESSION_UUID.fullmatch(name):
                    found.add(name)
                at = text.find(folder, at + 1)
        tail = text[-64:]


def _delete_unit(unit: PruneUnit, root: Path, cutoff_ns: int) -> str | None:
    """Delete a session after comparing it with the archive, or say why not."""
    for source, archived, _state in unit.files:
        if not _archive_holds(source, archived):
            return "changed"
    # The comparison took time, so everything is checked again.
    for source, _archived, state in unit.files:
        if _file_state(source) != state:
            return "recent"
    reason = _keep_reason(unit, root, cutoff_ns, _open_paths())
    if reason:
        return reason
    for _source, archived, _state in unit.files:
        _atomic_text_write(pruned_marker(archived), utc_now() + "\n", "ascii")
    for source, _archived, _state in unit.files:
        source.unlink()
    if unit.harness_id == HARNESS_CLAUDE_CODE and unit.folder is not None:
        for folder, _folders, _files in os.walk(unit.folder, topdown=False):
            with contextlib.suppress(OSError):  # something new or unknown is in it
                os.rmdir(folder)
    return None


def _plan_prune(
    units: list[PruneUnit], root: Path, cutoff_ns: int
) -> tuple[list[PruneUnit], dict[str, list[PruneUnit]]]:
    """Split sessions into those to delete and those to keep, by reason."""
    open_paths = _open_paths()
    delete: list[PruneUnit] = []
    kept: dict[str, list[PruneUnit]] = {reason: [] for reason in PRUNE_KEEP_REASONS}
    for unit in units:
        reason = _keep_reason(unit, root, cutoff_ns, open_paths)
        (kept[reason] if reason else delete).append(unit)
    queue = [unit for group in kept.values() for unit in group]
    while queue and delete:
        parents = _parents(queue.pop())
        needed = [unit for unit in delete if unit.session_id in parents]
        if needed:
            delete = [unit for unit in delete if unit.session_id not in parents]
            kept["parent"] += needed
            queue += needed
    return delete, kept


def cmd_prune(args: argparse.Namespace) -> int:
    config = load_config(
        Path(args.config).expanduser() if args.config is not None else None
    )
    set_archive_root(args.archive_root)
    days = config.prune_days if args.days is None else args.days
    if days < 1:
        print("ERROR: --days must be >= 1", file=sys.stderr)
        return 2
    host = next(
        (h for h in config.hosts if h.local and not h.fixture and not h.home), None
    )
    if host is None:
        print("ERROR: the config does not archive this machine", file=sys.stderr)
        return 2
    _write_internal_log(config, "start command=prune")
    with sync_lock() if args.delete else contextlib.nullcontext():
        return _prune_host(host, config, args, days)


def _prune_host(host: Host, config: Config, args: argparse.Namespace, days: int) -> int:
    cutoff_ns = time.time_ns() - days * 86400 * 10**9
    print(
        f"Sessions on this machine that are archived and unchanged for {days} days:"
        if args.delete
        else f"Dry run, nothing is deleted. Sessions on this machine that are "
        f"archived and unchanged for {days} days:"
    )
    failed = False
    total_files = total_bytes = 0
    for harness_id in args.harness or HARNESS_ORDER:
        harness = config.harnesses[harness_id]
        root = _harness_local_path(host, harness)
        if harness.kind != "jsonl" or not harness.enabled:
            continue
        archived = harness_id == HARNESS_CODEX and _beside(root, CODEX_ARCHIVED)
        if not root.is_dir() and not (archived and Path(archived).is_dir()):
            continue
        try:
            units = _prune_units(host, harness)
            delete, kept = _plan_prune(units, root, cutoff_ns)
        except (HostError, OSError) as exc:
            print(f"{harness_id}: skipped, {exc}", file=sys.stderr)
            failed = True
            continue
        if args.delete:
            deleted = []
            for unit in delete:
                try:
                    reason = _delete_unit(unit, root, cutoff_ns)
                except (HostError, OSError) as exc:
                    print(f"{harness_id}: {unit.session_id}: {exc}", file=sys.stderr)
                    failed = True
                    continue
                failed |= reason == "changed"
                (kept[reason] if reason else deleted).append(unit)
            delete = deleted
        files = sum(len(unit.files) for unit in delete)
        size = sum(unit.disk_bytes for unit in delete)
        total_files += files
        total_bytes += size
        print(
            f"  {harness_id:<12} {len(delete):>6} sessions {files:>7} files "
            f"{_fmt_bytes(size):>9}  {'deleted' if args.delete else 'can be deleted'}"
        )
        for reason, group in kept.items():
            if group:
                print(
                    f"  {'':<12} {len(group):>6} sessions {'':>13} "
                    f"{_fmt_bytes(sum(unit.disk_bytes for unit in group)):>9}  "
                    f"kept: {PRUNE_KEEP_REASONS[reason]}"
                )
        if args.debug:
            for reason, group in [("delete", delete), *kept.items()]:
                for unit in group:
                    print(f"{harness_id}: {reason} {unit.session_id}", file=sys.stderr)
    print(
        f"  {'total':<12} {'':>15} {total_files:>7} files {_fmt_bytes(total_bytes):>9}"
    )
    if not args.delete:
        print("Run it again with --delete to remove them.")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    aidt_paths.require_python()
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
        "doctor", help="Check the config and data path"
    )
    doctor_parser.add_argument("--config", help="Override config path")
    doctor_parser.set_defaults(func=cmd_doctor)

    sync_parser = subparsers.add_parser(
        "sync",
        help="Copy new sessions from this machine and SSH hosts into the local mirror",
    )
    sync_parser.add_argument(
        "--limit", type=int, help="Limit downloads per host for smoke testing"
    )
    sync_parser.add_argument("--archive-root", help="Override archive root for testing")
    sync_parser.add_argument("--config", help="Override config path")
    _add_universal_flags(sync_parser, has_days=False, days_default=7, has_output=False)
    sync_parser.set_defaults(func=cmd_sync)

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

    prune_parser = subparsers.add_parser(
        "prune",
        help="List, or with --delete remove, old local sessions that are archived",
        description="Lists the local session logs that are safely archived and have "
        "not changed for some days. Nothing is deleted without --delete, which first "
        "compares every file with its archived copy.",
    )
    prune_parser.add_argument(
        "--delete", action="store_true", help="delete the listed files"
    )
    prune_parser.add_argument(
        "--days",
        type=int,
        help=f"days without a change (default: prune.days in the config, or {DEFAULT_PRUNE_DAYS})",
    )
    prune_parser.add_argument(
        "--harness",
        action="append",
        choices=[h for h in HARNESS_ORDER if HARNESS_DEFINITIONS[h].kind == "jsonl"],
        help="only this harness; can be repeated",
    )
    prune_parser.add_argument("--archive-root", help="Override archive root")
    prune_parser.add_argument("--config", help="Override config path")
    _add_universal_flags(prune_parser, has_days=False, days_default=7, has_output=False)
    prune_parser.set_defaults(func=cmd_prune)

    args = parser.parse_args(argv)
    if args.command is None:
        # Bare invocation runs report, per the universal contract.
        args = parser.parse_args(["report"])
    _resolve_verbosity(args)

    try:
        if args.command in {"init", "paths", "doctor", "prune"}:
            return args.func(args)
        if args.command == "report":
            # session-archive report is offline by design: it reads only the local mirror. Do NOT
            # auto-trigger a sync here — its SSH calls would contradict the
            # offline guarantee. The user runs `session-archive
            # sync` explicitly when they want fresh data.
            with _capture_stdout() as buf:
                rc = args.func(args)
            if rc:
                return rc
            return _emit_report(
                buf.getvalue(), getattr(args, "output", _OUTPUT_NONE), "report"
            )
        with _route_stdout_for_sync(args.quiet):
            return args.func(args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except HostError as exc:
        print(f"host error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
