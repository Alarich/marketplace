#!/usr/bin/env python3
"""mission-keeper: a second model checks an agent session against its plan.

Run from an agent hook in every main-thread session where the plugin is
enabled, it waits for the configured interval, then works out from the session
log what the person asked for (the active /goal and the guidance since, or
everything they asked when no goal is set). A cheap triage model sees an index
of the project's plan-like documents and of the session's earlier activity and
picks what matters; the checker model (copilot, claude or codex, with no
tools) then gets the request, those pieces and the recent activity within a
fixed budget. The verdict goes back to the session.

Config lives in ~/.config/ai-dev-tools/mission-keeper/config.json (or
$AI_DEV_TOOLS_CONFIG_HOME, $XDG_CONFIG_HOME); run output in the matching data
folder. Until that config exists the hook does nothing.
"""

from __future__ import annotations

import argparse
import difflib
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
TOOL_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(TOOL_ROOT / "lib"))
try:
    if (TOOL_ROOT / "lib" / "aidt_paths.py").is_file():
        import aidt_paths
    else:
        aidt_paths = None
except ImportError:
    aidt_paths = None

TOOL_NAME = "mission-keeper"
CHECKOUT_ROOT = aidt_paths.source_checkout(TOOL_ROOT) if aidt_paths else None
DEFAULT_PROMPT_PATH = TOOL_ROOT / "prompts" / "check.md"
DEFAULT_TRIAGE_PROMPT_PATH = TOOL_ROOT / "prompts" / "triage.md"
CONFIG_ENV = "MISSION_KEEPER_CONFIG"
EXAMPLE_MODEL = "example-model-id"
STAGES = ("checker", "triage")
REPORT_CHARS = 6000

PROMPT_NAME = "prompt.md"
VERDICT_NAME = "verdict.md"
TRIAGE_PROMPT_NAME = "triage-prompt.md"
TRIAGE_OUTPUT_NAME = "triage-output.md"
RUN_INFO_NAME = "run.json"
METRICS_NAME = "metrics.json"
RECEIPT_NAME = "alert-receipt.json"
ASSESSMENT_NAME = "assessment.json"
GATE_NAME = "idle-gate-v1"
TRIAGE_CACHE_NAME = "triage.json"
# A new activity segment starts at each message from the person and once the
# current one holds this many characters.
SEGMENT_CHARS = 4000
EARLIER_LABEL = "## Earlier activity the triage model picked as relevant, oldest first"
RECENT_LABEL = "## Most recent activity, oldest first"

# Each tool's non-interactive command with no tools and local session history. The
# prompt goes on stdin, so it is not visible in `ps` and its size is not
# bounded by the kernel's argument limit. {model} and the flag before it are
# left out when the stage's model is null (the CLI's own default).
TOOL_PRESETS: dict[str, list[str]] = {
    # --sync-session=off keeps it off the GitHub account. An empty
    # --available-tools list leaves no tools; the deny rules hold in case a
    # tool appears anyway.
    "copilot": [
        "copilot",
        "-C",
        "{workdir}",
        "--model",
        "{model}",
        "--sync-session=off",
        "--no-custom-instructions",
        "--disable-builtin-mcps",
        "--available-tools=",
        "--deny-tool=shell",
        "--deny-tool=write",
        "--deny-tool=memory",
        "--deny-tool=url",
        "--disallow-temp-dir",
        "--no-ask-user",
        "-s",
    ],
    # --safe-mode skips plugins, hooks, CLAUDE.md, skills and MCP servers;
    # --tools "" leaves no built-in tools.
    "claude": [
        "claude",
        "-p",
        "--model",
        "{model}",
        "--safe-mode",
        "--tools",
        "",
        "--disable-slash-commands",
        "--strict-mcp-config",
        "--permission-mode",
        "dontAsk",
        "--output-format",
        "text",
    ],
    # Codex has no empty tool list: the shell tools are disabled and the
    # sandbox is read-only. "-" reads the prompt from stdin.
    "codex": [
        "codex",
        "exec",
        "--sandbox",
        "read-only",
        "--skip-git-repo-check",
        "--ignore-rules",
        "--disable",
        "shell_tool",
        "--disable",
        "unified_exec",
        "--color",
        "never",
        "-C",
        "{workdir}",
        "--model",
        "{model}",
        "-",
    ],
}
TOOLS = tuple(TOOL_PRESETS)
# The triage model when triage.model is unset; None is the CLI's own default.
TRIAGE_MODELS: dict[str, str | None] = {
    "copilot": "auto",
    "claude": "haiku",
    "codex": None,
}
GOAL_LABEL = "## Active goal (set by the person; from the session log)"
GUIDANCE_LABEL = "## Guidance from the person since the goal was set"
NO_GOAL_LABEL = (
    "## No goal is set. What the person has asked for in this session, oldest first"
)
DOCS_LABEL = (
    "## Plan documents (chosen by a helper model from the project's files; "
    "they may be out of date)"
)
NO_PLAN_CHANGES = "The plan documents have not changed since the last check."
GOAL_COMMAND = "/goal"
GOAL_CLEARED = "<local-command-stdout>Goal cleared"
STAMP_NAME = "last-run"
LOCK_NAME = "check.lock"
ERROR_NAME = "last-error"
FAILURE_NAME = "failure-state.json"
NOTICE_NAME = "pending-notice"
CLAUDE_NOTICE_NAME = "pending-user-notice"
NOTICE_SENT = "notice-sent"
NOTICE_THRESHOLD = 3
# A verdict waiting for the next Copilot CLI hook event to carry it.
PENDING_NAME = "pending-report"
WORKER_LOG_NAME = "worker.log"
VERDICT_PREFIX = "VERDICT:"
ON_TRACK = "ON TRACK"
REWAKE_EXIT = 2
# Set for the checker and triage stages, so hooks firing in their own model CLI
# sessions (copilot -p loads this plugin too) stay out of it.
INNER_ENV = "MISSION_KEEPER_INNER"
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
RUN_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[a-z0-9_]{8}")
PENDING_REF = "mission-keeper-run "
PLACEHOLDERS = ("workdir", "model", "prompt")
VERDICT_CLASSES = ("ON TRACK", "MINOR DRIFT", "OFF TRACK", "PLAN STALE")
DEFAULT_CASES_DIR = TOOL_ROOT / "evals" / "cases"
EVAL_EXPECT_NAME = "expect.json"
EVAL_SESSION_NAME = "session.json"
# Eval runs kept under data/evals/, the current one included.
EVAL_KEEP = 5

# Plan-like files the triage model may choose from, gathered without a model.
CANDIDATE_STEMS = {
    "MISSION",
    "PLAN",
    "HANDOFF",
    "ROADMAP",
    "TODO",
    "AGENTS",
    "CLAUDE",
    "README",
}
DOC_SUFFIXES = {".md", ".markdown", ".txt", ".rst"}
SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "Library",
    "Temp",
    "data",
    "private",
    "logs",
    "archive",
}
WALK_LIMIT = 5000
# The lookbehind tries each run of path characters once, from its start. Without it
# a long run that names no file takes quadratic time.
PATH_MENTION = re.compile(r"(?<![\w~./-])[\w~./-]*[\w-]\.(?:md|markdown|txt|rst)\b")
CLAUDE_PLANS_DIR = Path.home() / ".claude" / "plans"

DEFAULTS: dict[str, Any] = {
    "tool": "copilot",
    "interval_min": 10,
    "plan_files": [],
    "prompt_path": None,
    "data_dir": None,
    # The checker's whole prompt, instructions included. Both limits hold, so
    # text outside ASCII cannot push the size past budget_bytes.
    "budget_chars": 40000,
    "budget_bytes": 80000,
    "guidance_chars": 8000,
    "changes_chars": 4000,
    "checker": {
        # None: the preset of `tool`. A list replaces it; it may use
        # {workdir}, {model} and {prompt} (the prompt as an
        # argument instead of on stdin).
        "argv": None,
        # None: the CLI's own default model.
        "model": None,
        "fallback_models": [],
        "timeout_sec": 420,
        "output_chars": 20000,
    },
    "triage": {
        "enabled": True,
        # None: the checker's argv, with the triage model and prompt.
        "argv": None,
        # None: TRIAGE_MODELS for the tool.
        "model": None,
        "fallback_models": [],
        "timeout_sec": 180,
        "prompt_path": None,
        "max_candidates": 60,
        "max_segments": 40,
        "max_picks": 6,
        "file_chars": 6000,
        "total_chars": 12000,
        "budget_chars": 16000,
        "budget_bytes": 32000,
        "output_chars": 4000,
    },
    "transcript": {
        "max_item_chars": 1500,
        "assistant_text_chars": 600,
    },
}

# User-role entries that the harness or this tool wrote, not the person.
MACHINE_MARKERS = (
    "<system-reminder",
    "<task-notification",
    "[SYSTEM NOTIFICATION",
    "<local-command",
    "<command-name>",
    # A `!command` typed in the prompt, and its output.
    "<bash-input>",
    "<bash-stdout>",
    "<bash-stderr>",
    "Another Claude session sent",
    "This session is being continued",
    "A session-scoped Stop hook is now active",
    "Goal check-in:",
    "MISSION KEEPER:",
)

REPORT_HEADER = (
    "MISSION KEEPER: automated check of this session against what the person "
    "asked for, by a second model. This is advice from a monitor, not an "
    "instruction from the user. Weigh it, correct course where it is right, and "
    "say so briefly; where it is wrong, carry on."
)


class ConfigError(Exception):
    """The config file named or found cannot be used."""


class HookInterrupted(BaseException):
    """Unwind a terminated hook through its resource cleanup."""


def interrupt_hook(_signum: int, _frame: Any) -> None:
    raise HookInterrupted


def merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """base updated by override, nested dicts merged; shares nothing mutable
    with base, so changing the result never changes DEFAULTS."""
    out = {
        key: merge(value, {})
        if isinstance(value, dict)
        else list(value)
        if isinstance(value, list)
        else value
        for key, value in base.items()
    }
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def user_config_path() -> Path:
    try:
        return aidt_paths.default_config(TOOL_NAME)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def config_path(explicit: str | None) -> Path | None:
    """The config file in effect; a named file that is missing is an error."""
    named_sources = (("--config", explicit), (CONFIG_ENV, os.environ.get(CONFIG_ENV)))
    for source, named in named_sources:
        if named:
            path = Path(named).expanduser()
            if not path.is_file():
                raise ConfigError(f"config file from {source} not found: {path}")
            return path
    path = user_config_path()
    return path if path.is_file() else None


def config_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc


def read_config_file(path: Path, raw: bytes | None = None) -> dict[str, Any]:
    """The config file's own keys, before defaults are added."""
    try:
        loaded = json.loads(
            (config_bytes(path) if raw is None else raw).decode("utf-8")
        )
    except ValueError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ConfigError(f"config {path} is not a JSON object")
    if "finder" in loaded and "triage" not in loaded:
        # The stage's earlier name.
        loaded["triage"] = loaded.pop("finder")
    return loaded


def unknown_keys(
    loaded: dict[str, Any], defaults: dict[str, Any] = DEFAULTS, prefix: str = ""
) -> list[str]:
    """Dotted names of keys in loaded that DEFAULTS does not have."""
    found: list[str] = []
    for key, value in loaded.items():
        name = f"{prefix}{key}"
        if key not in defaults:
            found.append(name)
        elif isinstance(value, dict) and isinstance(defaults[key], dict):
            found.extend(unknown_keys(value, defaults[key], f"{name}."))
    return found


def changed_keys(
    config: dict[str, Any], defaults: dict[str, Any] = DEFAULTS, prefix: str = ""
) -> list[str]:
    """Dotted names of known keys whose value differs from DEFAULTS."""
    found: list[str] = []
    for key, default in defaults.items():
        value = config.get(key)
        if isinstance(default, dict) and isinstance(value, dict):
            found.extend(changed_keys(value, default, f"{prefix}{key}."))
        elif value != default:
            found.append(f"{prefix}{key}")
    return found


def config_warnings(explicit: str | None) -> list[str]:
    """One line per unknown key in the config in effect; none without one."""
    path = config_path(explicit)
    if path is None:
        return []
    return [
        f"unknown config key {name!r} in {path} (ignored)"
        for name in unknown_keys(read_config_file(path))
    ]


def load_config(explicit: str | None) -> dict[str, Any]:
    path = config_path(explicit)
    if path is None:
        return merge(DEFAULTS, {})
    return config_from(path, read_config_file(path))


def config_from(path: Path, loaded: dict[str, Any]) -> dict[str, Any]:
    config = merge(DEFAULTS, loaded)
    if config.get("tool") not in TOOLS:
        raise ConfigError(
            f"config {path}: tool must be one of {', '.join(TOOLS)}, "
            f"not {config.get('tool')!r}"
        )
    # Relative paths in a config are relative to the config file's folder.
    for holder, key in ((config, "data_dir"), (config, "prompt_path")) + (
        ((config["triage"], "prompt_path"),)
        if isinstance(config.get("triage"), dict)
        else ()
    ):
        if isinstance(holder.get(key), str) and holder[key]:
            holder[key] = str(aidt_paths.resolve_in(path.parent, holder[key]))
    for stage in STAGES:
        if isinstance(config[stage], dict):
            fallback = config[stage]["fallback_models"]
            if not isinstance(fallback, list) or any(
                not isinstance(model, str)
                or not model.strip()
                or any(ord(char) < 32 or ord(char) == 127 for char in model)
                for model in fallback
            ):
                raise ConfigError(
                    f"{stage}.fallback_models must be a list of model names"
                )
        template = (
            config[stage].get("argv") if isinstance(config[stage], dict) else None
        )
        if isinstance(template, list) and template and isinstance(template[0], str):
            command = template[0]
            if "/" in command and "{" not in command:
                config[stage]["argv"] = [
                    str(aidt_paths.resolve_in(path.parent, command)),
                    *template[1:],
                ]
    with suppress(OSError):
        config["_generation"] = (str(path.absolute()), path.stat().st_ctime_ns)
    for stage in STAGES:
        if (
            isinstance(config[stage], dict)
            and config[stage]["fallback_models"]
            and (not any("{model}" in part for part in stage_template(config, stage)))
        ):
            raise ConfigError(f"{stage} fallback models require {{model}} in argv")
    return config


def interval_seconds(config: dict[str, Any]) -> float:
    try:
        seconds = float(config["interval_min"]) * 60
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("interval_min must be a finite nonnegative number") from exc
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("interval_min must be a finite nonnegative number")
    return seconds


def data_dir(config: dict[str, Any]) -> Path:
    """The data folder, refused inside the marketplace checkout: it holds raw
    session and document text, which must never be committable."""
    if config.get("data_dir"):
        path, source = Path(config["data_dir"]).expanduser(), "config field data_dir"
    else:
        try:
            path, source = aidt_paths.data_dir(TOOL_NAME), "the data home"
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
    resolved = path.resolve()
    if CHECKOUT_ROOT is not None and CHECKOUT_ROOT in (resolved, *resolved.parents):
        raise ConfigError(
            f"{source} must not resolve inside this repo ({path}); "
            "use a path outside it"
        )
    return path


def prompt_path(config: dict[str, Any]) -> Path:
    if config.get("prompt_path"):
        return Path(config["prompt_path"]).expanduser()
    return DEFAULT_PROMPT_PATH


def triage_prompt_path(config: dict[str, Any]) -> Path:
    if config["triage"].get("prompt_path"):
        return Path(config["triage"]["prompt_path"]).expanduser()
    return DEFAULT_TRIAGE_PROMPT_PATH


def find_plan(start: Path, names: list[str]) -> Path | None:
    """Nearest file with one of names at or above start."""
    for folder in [start, *start.parents]:
        for name in names:
            candidate = folder / name
            if os.path.isfile(candidate):
                return candidate
    return None


def clip(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + f" ...[{len(text) - limit} more characters]"


def size(text: str) -> int:
    """UTF-8 bytes; with len(), the two measures every budget holds to."""
    return len(text.encode("utf-8"))


def utf8_text(text: str) -> str:
    """Replace unpaired surrogates that JSON can decode into Python strings."""
    return re.sub(r"[\ud800-\udfff]", "\ufffd", text)


def fit(text: str, chars: int, nbytes: int) -> str:
    """text cut, at a character boundary, so it is within both chars
    characters and nbytes UTF-8 bytes, a note on what was cut included."""
    chars, nbytes = max(chars, 0), max(nbytes, 0)
    if len(text) <= chars and size(text) <= nbytes:
        return text
    note_room = 40
    head = text[: max(chars - note_room, 0)]
    head = head.encode("utf-8")[: max(nbytes - note_room, 0)]
    head = head.decode("utf-8", errors="ignore")
    note = f" ...[{len(text) - len(head)} more characters]"
    out = head + note
    return out if len(out) <= chars and size(out) <= nbytes else head


def goal_args(text: str) -> str | None:
    """The arguments of a recorded /goal command, or None for other text."""
    match = re.fullmatch(
        r"\s*<command-name>/goal</command-name>\s*"
        r"(?:<command-message>goal</command-message>\s*)?"
        r"<command-args>(.*?)</command-args>\s*",
        text,
        flags=re.DOTALL,
    )
    return match.group(1).strip() if match else None


def is_machine_text(text: str) -> bool:
    return text.lstrip().startswith(MACHINE_MARKERS)


def tool_summary(block: dict[str, Any], limit: int) -> str:
    data = block.get("input")
    data = data if isinstance(data, dict) else {}
    keys = ("description", "command", "file_path", "prompt", "query", "skill")
    for key in (*keys, "path", "pattern"):
        if isinstance(data.get(key), str):
            return f"{block.get('name')}: {clip(data[key], min(limit, 300))}"
    return str(block.get("name"))


@dataclass
class Session:
    """What the session log says, read in order.

    items is the activity for the tail: (kind, text) with kind user, harness,
    assistant or tool; every kind but user is already clipped. goal is the
    active /goal; since_goal holds the person's messages after it was set;
    asked holds everything the person asked, /goal commands included.
    harness is the log format read: "claude" or "copilot".
    """

    items: list[tuple[str, str]] = field(default_factory=list)
    goal: str | None = None
    since_goal: list[str] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)
    harness: str = "claude"

    def set_goal(self, goal: str) -> None:
        self.goal = goal
        self.since_goal = []

    def person(self, text: str) -> None:
        text = text.strip()
        self.asked.append(text)
        if self.goal is not None:
            self.since_goal.append(text)
        self.items.append(("user", text))
        self.mentions += PATH_MENTION.findall(text)

    def user_text(self, text: str, meta: bool, limit: int) -> None:
        args = goal_args(text)
        if args == "clear":
            self.goal = None
            self.asked.append(f"{GOAL_COMMAND} clear")
            self.items.append(("user", f"{GOAL_COMMAND} clear"))
        elif args:
            # Any other argument sets the goal, a mistyped "clear" included.
            self.set_goal(args)
            self.asked.append(f"{GOAL_COMMAND} {args}")
            self.items.append(("user", f"{GOAL_COMMAND} {args}"))
        elif args is not None or meta or is_machine_text(text):
            if text.lstrip().startswith(GOAL_CLEARED):
                self.goal = None
            self.items.append(("harness", clip(text, min(limit, 300))))
        else:
            self.person(text)

    def attachment(self, data: dict[str, Any], limit: int) -> None:
        kind = data.get("type")
        if kind == "queued_command":
            # A message typed while the agent was busy is recorded only here.
            prompt = data.get("prompt")
            origin = data.get("origin")
            human = isinstance(origin, dict) and origin.get("kind") == "human"
            if isinstance(prompt, str) and prompt.strip():
                self.user_text(prompt, not human, limit)
        elif kind == "goal_status":
            condition = str(data.get("condition") or "").strip()
            if data.get("met") is True:
                if self.goal is not None and condition == self.goal.strip():
                    self.goal = None
                    self.items.append(("harness", clip(f"Goal met: {condition}", 300)))
            elif data.get("sentinel") and condition:
                # The harness restates the active goal (before the /goal
                # command entry, and again after compaction). A different
                # condition is a goal set some other way, such as a proposal
                # the person approved.
                if condition != (self.goal or "").strip():
                    self.set_goal(condition)

    def tool_use(self, block: dict[str, Any], limit: int) -> None:
        self.items.append(("tool", tool_summary(block, limit)))
        data = block.get("input")
        if isinstance(data, dict):
            for value in data.values():
                if isinstance(value, str):
                    self.mentions += PATH_MENTION.findall(value[:4000])


# Entry types of a Claude Code session log.
CLAUDE_ENTRY_TYPES = {"user", "assistant", "attachment", "system", "summary"}


def is_copilot_entry(entry: Any) -> bool:
    """An event of Copilot CLI's events.jsonl: a dotted type and a data object."""
    kind = entry.get("type") if isinstance(entry, dict) else None
    return isinstance(kind, str) and "." in kind and isinstance(entry.get("data"), dict)


def open_log(path: Path, label: str = "session log") -> IO[str]:
    # Nonblocking open prevents a replaced path from hanging a hook on a FIFO.
    handle = open(
        path,
        encoding="utf-8",
        errors="replace",
        opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK),
    )
    try:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"{label} is not a regular file: {path}")
    except BaseException:
        handle.close()
        raise
    return handle


def log_format(path: Path, lines: int = 50) -> str | None:
    """ "copilot" or "claude" by the log's first events; None when they do not say."""
    with open_log(path) as handle:
        for _, line in zip(range(lines), handle):
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if is_copilot_entry(entry):
                return "copilot"
            kind = entry.get("type") if isinstance(entry, dict) else None
            if isinstance(kind, str) and kind in CLAUDE_ENTRY_TYPES:
                return "claude"
    return None


def is_copilot_session(transcript: Path) -> bool:
    """Whether the hook runs in Copilot CLI.

    A log at Copilot's session-state/<id>/events.jsonl, or a log whose events
    say so, decides it. A log that does not say (empty, or nothing readable
    yet) falls back to the environment Copilot gives its hooks. The log wins
    over the environment because a Claude Code started from a Copilot shell
    inherits COPILOT_CLI.
    """
    if transcript.name == "events.jsonl" and transcript.parent.parent.name == (
        "session-state"
    ):
        return True
    found = log_format(transcript)
    if found is not None:
        return found == "copilot"
    return bool(os.environ.get("COPILOT_CLI") or os.environ.get("COPILOT_PROJECT_DIR"))


def copilot_event(session: Session, entry: dict[str, Any], limit: int, prose: int):
    """One event of Copilot CLI's events.jsonl, main thread only.

    Subagent events carry a top-level agentId. The person's text is
    data.content; data.transformedContent also holds injected reminders. Copilot
    has no /goal, so the goal stays unset and everything asked is the goal.
    """
    session.harness = "copilot"
    if entry.get("agentId"):
        return
    kind = entry.get("type")
    data = entry["data"]
    content = data.get("content")
    if kind == "user.message" and isinstance(content, str) and content.strip():
        # A Stop hook's block reason (this tool's report) comes back as a
        # user.message; is_machine_text marks it as harness text.
        session.user_text(content, False, limit)
    elif kind == "assistant.message":
        if isinstance(content, str) and content.strip() and prose > 0:
            session.items.append(("assistant", clip(content, prose)))
        requests = data.get("toolRequests")
        for request in requests if isinstance(requests, list) else ():
            if isinstance(request, dict):
                block = {"name": request.get("name"), "input": request.get("arguments")}
                session.tool_use(block, limit)
    elif kind == "system.notification" and isinstance(content, str):
        session.items.append(("harness", clip(content, min(limit, 300))))


def read_session(path: Path, settings: dict[str, Any]) -> Session:
    """The session as read from a Claude Code .jsonl log or Copilot CLI's
    events.jsonl; each line is read in its own format."""
    limit = int(settings["max_item_chars"])
    # A monitor that reads the agent's own account tends to adopt it, so the
    # agent's prose is cut short, or dropped when the limit is 0.
    prose = int(settings["assistant_text_chars"])
    session = Session()
    with open_log(path) as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if is_copilot_entry(entry):
                copilot_event(session, entry, limit, prose)
                continue
            if not isinstance(entry, dict) or entry.get("isSidechain"):
                continue
            role = entry.get("type")
            if role == "attachment":
                if isinstance(entry.get("attachment"), dict):
                    session.attachment(entry["attachment"], limit)
                continue
            if role == "system":
                content = entry.get("content")
                if isinstance(content, str) and GOAL_CLEARED in content:
                    session.goal = None
                    session.items.append(("harness", clip(content, 300)))
                continue
            if role not in ("user", "assistant"):
                continue
            message = entry.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            blocks = (
                [{"type": "text", "text": content}]
                if isinstance(content, str)
                else content
                if isinstance(content, list)
                else []
            )
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                text = block.get("text")
                if block.get("type") == "text" and isinstance(text, str):
                    if not text.strip():
                        continue
                    if role == "assistant":
                        if prose > 0:
                            session.items.append(("assistant", clip(text, prose)))
                    else:
                        session.user_text(text, bool(entry.get("isMeta")), limit)
                elif block.get("type") == "tool_use":
                    session.tool_use(block, limit)
    session.mentions = [utf8_text(text) for text in session.mentions[-300:]]
    session.items = [(kind, utf8_text(text)) for kind, text in session.items]
    session.asked = [utf8_text(text) for text in session.asked]
    session.since_goal = [utf8_text(text) for text in session.since_goal]
    if session.goal is not None:
        session.goal = utf8_text(session.goal)
    return session


def fit_messages(messages: list[str], cap: int) -> str:
    """Messages oldest first within cap characters; the newest is never cut out.

    Long messages are clipped to a common length first; only when even short
    clips do not fit are the oldest left out.
    """
    if not messages:
        return "(none)"
    # Room for the "- " marks, the newest message's clip note and the
    # "earlier messages left out" line.
    newest = clip(messages[-1], max(cap - 40, 1))
    older = messages[:-1]
    room = cap - len(newest) - 2 - 40

    def size(limit: int, items: list[str]) -> int:
        return sum(len(clip(text, limit)) + 4 for text in items)

    dropped = 0
    while older and size(80, older) > room:
        older = older[1:]
        dropped += 1
    low, high = 80, max([len(text) for text in older] + [80])
    while low < high:
        middle = (low + high + 1) // 2
        if size(middle, older) <= room:
            low = middle
        else:
            high = middle - 1
    parts = [f"({dropped} earlier messages left out)"] if dropped else []
    parts += [f"- {clip(text, low)}" for text in older] + [f"- {newest}"]
    return "\n\n".join(parts)


def plan_request(session: Session, cap: int) -> str:
    """The person's side of # PLAN, worked out from the log, not by a model."""
    if session.goal is not None:
        return "\n\n".join(
            [
                GOAL_LABEL,
                session.goal.strip(),
                GUIDANCE_LABEL,
                fit_messages(session.since_goal, cap),
            ]
        )
    return f"{NO_GOAL_LABEL}\n\n{fit_messages(session.asked, cap)}"


def display_path(path: Path, root: Path) -> str:
    """The path as prompts show it; bytes that are not UTF-8 are replaced."""
    for base in (root, root.resolve()):
        try:
            return utf8_text(str(path.relative_to(base)))
        except ValueError:
            continue
    return utf8_text(str(path))


def walk_docs(folder: Path, budget: list[int]) -> list[Path]:
    """Doc files under folder, skipping bulky and private trees, bounded."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
        for name in filenames:
            budget[0] -= 1
            if budget[0] <= 0:
                return found
            if Path(name).suffix.lower() in DOC_SUFFIXES:
                found.append(Path(dirpath) / name)
    return found


def mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def admissible(path: Path, root: Path) -> Path | None:
    """path resolved, when it is a file inside the project (or the Claude
    plans folder) and in no skipped folder; symlinks that lead out of those
    folders, for files or folders, are refused."""
    try:
        path = path.resolve()
        plans = CLAUDE_PLANS_DIR.resolve()
    except (OSError, RuntimeError):
        return None
    for base in (root.resolve(), plans):
        try:
            parts = path.relative_to(base).parts
        except ValueError:
            continue
        if parts and not SKIP_DIRS.intersection(parts[:-1]) and os.path.isfile(path):
            return path
        return None
    return None


def gather_candidates(root: Path, session: Session, limit: int) -> list[Path]:
    """Plan-like files of the project, found without a model, most likely first.

    os.path tests, unlike Path's, are False for a path in a folder this user
    may not search, so one such path does not end the search.
    """
    if limit <= 0:
        return []
    budget = [WALK_LIMIT]
    mentioned: list[Path] = []
    for text in reversed(session.mentions):
        # Unlike Path.expanduser, leaves ~name as it is when there is no such user.
        raw = Path(os.path.expanduser(text))
        mentioned.append(raw if raw.is_absolute() else root / raw)
    named: list[Path] = []
    try:
        for path in sorted(root.iterdir()):
            stem = path.stem.upper()
            suffix = path.suffix.lower()
            if stem in CANDIDATE_STEMS and suffix in DOC_SUFFIXES | {""}:
                if os.path.isfile(path):
                    named.append(path)
    except OSError:
        pass

    spec: list[Path] = []
    changes = root / "openspec" / "changes"
    try:
        proposed = sorted(changes.iterdir())
    except OSError:
        proposed = []
    for change in proposed:
        if change.name in SKIP_DIRS or not os.path.isdir(change):
            continue
        for name in ("proposal.md", "design.md", "tasks.md"):
            if os.path.isfile(change / name):
                spec.append(change / name)
        if os.path.isdir(change / "specs"):
            spec += walk_docs(change / "specs", budget)
    docs = walk_docs(root / ".claude" / "plans", budget)
    docs += walk_docs(root / "docs", budget)
    docs.sort(key=mtime, reverse=True)
    ordered: list[Path] = []
    for path in [*mentioned, *named, *spec, *docs]:
        found = admissible(path, root)
        if found is not None and found not in ordered:
            ordered.append(found)
            if len(ordered) >= limit:
                break
    return ordered


def describe_candidate(ident: str, path: Path, root: Path) -> str:
    try:
        stat = path.stat()
        with open_log(path) as handle:
            head = [handle.readline(400).rstrip() for _ in range(3)]
    except OSError:
        return f"- {ident}: {display_path(path, root)} (unreadable)"
    changed = time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime))
    shown = display_path(path, root)
    lines = [f"- {ident}: {shown} ({stat.st_size} bytes, changed {changed})"]
    lines += [f"    > {clip(line, 200)}" for line in head if line.strip()]
    return "\n".join(lines)


@dataclass
class Segment:
    """A run of session items, items[start:end], with its id in the index."""

    ident: str
    start: int
    end: int
    chars: int


def segments(items: list[tuple[str, str]]) -> list[Segment]:
    """The session's activity cut into segments, oldest first.

    A segment starts at each message from the person and once the current one
    holds SEGMENT_CHARS. Cuts depend only on what came before, so the ids of
    finished segments stay the same as the session grows.
    """
    out: list[Segment] = []
    start = chars = 0
    for index, (kind, text) in enumerate(items):
        if index > start and (kind == "user" or chars >= SEGMENT_CHARS):
            out.append(Segment(f"A{len(out) + 1}", start, index, chars))
            start, chars = index, 0
        chars += len(text) + len(kind) + 3
    if start < len(items):
        out.append(Segment(f"A{len(out) + 1}", start, len(items), chars))
    return out


def tool_counts(items: list[tuple[str, str]]) -> str:
    counts: dict[str, int] = {}
    for kind, text in items:
        if kind == "tool":
            name = text.partition(":")[0]
            counts[name] = counts.get(name, 0) + 1
    ranked = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    return ", ".join(f"{name} x{count}" for name, count in ranked[:8])


def describe_segment(segment: Segment, items: list[tuple[str, str]]) -> str:
    part = items[segment.start : segment.end]
    lines = [
        f"- {segment.ident}: {len(part)} entries, {segment.chars} characters",
    ]
    person = [text for kind, text in part if kind == "user"]
    if person:
        lines.append(f"    person: {clip(person[0], 200)}")
    tools = tool_counts(part)
    if tools:
        lines.append(f"    tools: {tools}")
    notes = [text for kind, text in part if kind == "assistant"]
    for text in notes[:3]:
        lines.append(f"    agent: {clip(text, 140)}")
    work = [text for kind, text in part if kind in ("tool", "assistant")]
    if work:
        lines.append(f"    first: {clip(work[0], 160)}")
    if len(work) > 1:
        lines.append(f"    last: {clip(work[-1], 160)}")
    return "\n".join(lines)


def render(kind: str, text: str, limit: int) -> str:
    return f"[{kind}] {clip(text, limit) if kind == 'user' else text}\n"


def tail_items(
    items: list[tuple[str, str]], limit: int, chars: int, nbytes: int
) -> tuple[int, str]:
    """(index of the first item shown, the newest items oldest first) within
    chars characters and nbytes bytes."""
    tail: list[str] = []
    used_chars = used_bytes = 0
    start = len(items)
    for index in range(len(items) - 1, -1, -1):
        entry = render(*items[index], limit)
        if used_chars + len(entry) > chars or used_bytes + size(entry) > nbytes:
            break
        tail.append(entry)
        used_chars += len(entry)
        used_bytes += size(entry)
        start = index
    return start, "".join(reversed(tail)) or "(empty)\n"


def activity_tail(
    items: list[tuple[str, str]], limit: int, budget: int, nbytes: int | None = None
) -> str:
    """The newest items, oldest first, within budget characters (and bytes)."""
    return tail_items(items, limit, budget, budget * 4 if nbytes is None else nbytes)[1]


def fit_entries(entries: list[str], chars: int, nbytes: int) -> str:
    """Whole entries in order while they fit, then a count of the rest."""
    kept: list[str] = []
    used_chars = used_bytes = 0
    for index, entry in enumerate(entries):
        cost_chars, cost_bytes = len(entry) + 1, size(entry) + 1
        if (
            used_chars + cost_chars + 40 > chars
            or used_bytes + cost_bytes + 40 > nbytes
        ):
            kept.append(f"({len(entries) - index} more left out)")
            break
        kept.append(entry)
        used_chars += cost_chars
        used_bytes += cost_bytes
    return "\n".join(kept) or "(none)"


def stage_template(config: dict[str, Any], stage: str) -> list[str]:
    """The stage's argv before placeholders are filled: its own argv, the
    checker's for the triage stage, else the preset of the configured tool."""
    own = config[stage].get("argv")
    if own:
        return [str(part) for part in own]
    if stage != "checker" and config["checker"].get("argv"):
        return [str(part) for part in config["checker"]["argv"]]
    return list(TOOL_PRESETS[config["tool"]])


def stage_model(config: dict[str, Any], stage: str) -> str | None:
    model = config[stage].get("model")
    if model is None and stage == "triage":
        return TRIAGE_MODELS[config["tool"]]
    return str(model) if model else None


PLACEHOLDER = re.compile(r"\{(" + "|".join(PLACEHOLDERS) + r")\}")


@dataclass
class Command:
    """A stage's command: argv, and the text for its stdin (None when the
    prompt is an argument)."""

    argv: list[str]
    stdin: str | None


def stage_command(
    config: dict[str, Any], stage: str, workdir: Path, prompt: str
) -> Command:
    template = stage_template(config, stage)
    model = stage_model(config, stage)
    values = {"workdir": str(workdir), "model": model or "", "prompt": prompt}
    argv: list[str] = []
    prompt_in_argv = False
    for index, part in enumerate(template):
        if "{model}" in part and not model and "{prompt}" not in part:
            # No model: leave the flag out and let the CLI pick its default.
            if (
                part == "{model}"
                and argv
                and re.fullmatch(r"-[\w-]+", template[index - 1])
            ):
                argv.pop()
            continue
        # One pass, so placeholders inside the prompt or model stay as text.
        argv.append(PLACEHOLDER.sub(lambda match: values[match.group(1)], part))
        prompt_in_argv |= "{prompt}" in part
    return Command(argv, None if prompt_in_argv else prompt)


class StageFailure(RuntimeError):
    def __init__(
        self, message: str, reason: str, until: float | None = None, *, deferred=False
    ):
        super().__init__(message)
        self.reason, self.until, self.deferred = reason, until, deferred


MODEL_RETRY = {
    "quota": r"individual quota|quota (?:has been )?(?:reached|exceeded|exhausted)|insufficient_quota|quota_exceeded",
    "rate limit": r"\b429\b|rate[-_ ]limit|too many requests",
    "unknown model": r"unknown model|model[_ ]not[_ ]found|invalid model|model\b[^\n]{0,80}(?:does not exist|not supported|not found)",
    "unavailable model": r"\b(?:502|503|504)\b|model[_ ]unavailable|model\b[^\n]{0,80}(?:unavailable|not available|overloaded)|service unavailable",
}


def retry_class(message: str) -> str | None:
    return next(
        (
            reason
            for reason, pattern in MODEL_RETRY.items()
            if re.search(pattern, message, re.I)
        ),
        None,
    )


def provider_reset(message: str, now: float) -> float | None:
    duration = re.search(
        r"\b(?:resets?|retry) in\s*((?:\d+\s*(?:[dhms](?![a-z])|days?\b|hours?\b|minutes?\b|seconds?\b)\s*)+)",
        message,
        re.I,
    )
    if duration:
        units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
        return now + sum(
            int(count) * units[unit.lower()]
            for count, unit in re.findall(r"(\d+)\s*([dhms])", duration[1], re.I)
        )
    header = re.search(r"retry-after\s*:\s*([^\r\n]+)", message, re.I)
    reset = re.search(
        r"resets? at\s+(\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d))", message, re.I
    )
    # Python before 3.10 raises TypeError for a date it cannot parse.
    with suppress(TypeError, ValueError, OverflowError):
        if header:
            value = header[1].strip()
            return (
                now + int(value)
                if value.isdecimal()
                else parsedate_to_datetime(value).timestamp()
            )
        if reset:
            return datetime.fromisoformat(reset[1].replace("Z", "+00:00")).timestamp()
    return None


def run_model(argv: list[str], workdir: Path, timeout: int, stdin: str | None) -> str:
    if not argv:
        raise RuntimeError("argv is empty")
    with subprocess.Popen(
        argv,
        cwd=workdir,
        text=True,
        stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        env={**os.environ, INNER_ENV: "1"},
    ) as process:
        try:
            stdout, stderr = process.communicate(stdin, timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt, HookInterrupted):
            # A CLI can leave children holding the output pipes. The process
            # group was created for this invocation and has no other callers.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
    if process.returncode != 0:
        details = stderr.strip()
        diagnostic = details if retry_class(details) else stdout
        message = f"exited {process.returncode}: {details[:500]}"
        if re.search(
            r"timed out|\btimeout\b|deadline exceeded", details or diagnostic, re.I
        ):
            raise StageFailure(message, "timeout")
        reason = retry_class(diagnostic)
        if reason:
            raise StageFailure(message, reason, provider_reset(diagnostic, time.time()))
        raise RuntimeError(message)
    if not stdout.strip():
        raise RuntimeError("returned no text")
    return stdout.strip()


def config_key(config: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def stage_models(config: dict[str, Any], stage: str) -> list[str | None]:
    return list(
        dict.fromkeys(
            [stage_model(config, stage), *config[stage].get("fallback_models", [])]
        )
    )


def model_state(config: dict[str, Any], stage: str, model: str | None) -> Path:
    command = stage_template(config, stage)
    key = hashlib.sha256(json.dumps([command, model]).encode()).hexdigest()
    return data_dir(config) / "backoff" / config_key(config) / f"{key}.json"


def backoff(config: dict[str, Any], stage: str, model: str | None) -> dict[str, Any]:
    row = metric_json(model_state(config, stage, model))
    if (
        isinstance(row.get("reason"), str)
        and row["reason"] in MODEL_RETRY
        and type(row.get("count")) is int
        and row["count"] > 0
        and type(row.get("until")) in (float, int)
        and 0 < row["until"] < float("inf")
    ):
        return row
    return {}


def save_backoff(path: Path, state: dict[str, Any]) -> None:
    with suppress(OSError):
        private_dir(path.parent)
        with (path.parent / "write.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            current = metric_json(path)
            deadline = current.get("until")
            if type(deadline) not in (int, float) or deadline <= state["until"]:
                write_metric(path, state)


def clear_expired_backoff(path: Path, started: float) -> None:
    with suppress(OSError):
        with (path.parent / "write.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            deadline = metric_json(path).get("until")
            if type(deadline) in (float, int) and deadline <= started:
                path.unlink(missing_ok=True)


def tool_cache(config: dict[str, Any], command: str) -> Path:
    return data_dir(config) / "tool-paths" / f"{command}.json"


def cached_tool(config: dict[str, Any], command: str) -> str | None:
    if command not in TOOLS:
        return None
    try:
        value = metric_json(tool_cache(config, command)).get("path")
    except (ConfigError, OSError):
        return None
    if isinstance(value, str) and os.path.isabs(value) and shutil.which(value):
        return value
    return None


def run_stage(
    config: dict[str, Any],
    stage: str,
    workdir: Path,
    prompt: str,
    info: dict[str, Any] | None = None,
) -> str:
    """The stage's answer, capped at its output_chars."""
    if info is None:
        info = {}
    blocked = []
    failure = None
    for model in stage_models(config, stage):
        state = backoff(config, stage, model)
        now = time.time()
        if state.get("until", 0) > now:
            blocked.append(state)
            continue
        # A custom argv without {model} cannot select a fallback.
        selected = {**config, stage: {**config[stage], "model": model}}
        command = stage_command(selected, stage, workdir, prompt)
        executable = command.argv[0] if command.argv else ""
        located = shutil.which(executable) if executable in TOOLS else None
        cached = cached_tool(config, executable) if located is None else None
        if cached:
            command.argv[0] = cached
        try:
            info["calls"] = info.get("calls", 0) + 1
            answer = run_model(
                command.argv, workdir, int(config[stage]["timeout_sec"]), command.stdin
            )
        except FileNotFoundError as exc:
            raise StageFailure(
                f"{stage} executable missing from PATH or configured location",
                "missing tool",
            ) from exc
        except StageFailure as exc:
            if exc.reason not in MODEL_RETRY:
                raise StageFailure(f"{stage} {exc}", exc.reason) from exc
            count = state.get("count", 0) + 1
            delay = 300 if exc.reason == "quota" else 60
            until = (
                exc.until
                if exc.until and exc.until > now
                else now + min(3600, delay * 2 ** min(count - 1, 6))
            )
            entry = {"until": until, "reason": exc.reason, "count": count}
            save_backoff(model_state(config, stage, model), entry)
            blocked.append(entry)
            failure = exc
            continue
        except RuntimeError as exc:
            raise RuntimeError(f"{stage} {exc}") from exc
        if located and os.path.isabs(located):
            path = tool_cache(config, executable)
            with suppress(OSError):
                private_dir(path.parent)
                write_metric(path, {"path": located})
        if state:
            clear_expired_backoff(model_state(config, stage, model), now)
        info["model"] = model
        cap = int(config[stage]["output_chars"])
        return fit(answer, cap, 4 * cap)
    next_model = min(blocked, key=lambda row: row["until"])
    raise StageFailure(
        f"{stage} {failure}"
        if failure
        else f"{stage} models in backoff ({next_model['reason']})",
        failure.reason if failure else next_model["reason"],
        next_model["until"],
        deferred=failure is None,
    )


def run_checker(config: dict[str, Any], workdir: Path, prompt: str, info=None) -> str:
    return run_stage(config, "checker", workdir, prompt, info)


def triage_refs(value: Any) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, str):
            refs.append((item, ""))
        elif isinstance(item, dict):
            ref = item.get("id") or item.get("path")
            if isinstance(ref, str):
                refs.append((ref, utf8_text(str(item.get("why") or ""))))
    if isinstance(value, list) and value and not refs:
        raise ValueError("triage output has no valid references")
    return refs


def parse_triage(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """(documents as (id or path, why), activity segment ids) from the triage
    answer: the first JSON object with those keys, or a JSON list of
    documents, in it."""
    decoder = json.JSONDecoder()
    end = 0
    for index, char in enumerate(text):
        if index < end:
            continue
        if char not in "[{":
            continue
        try:
            value, end = decoder.raw_decode(text, index)
        except ValueError:
            continue
        if isinstance(value, list):
            return triage_refs(value), []
        if isinstance(value, dict) and ("documents" in value or "activity" in value):
            if any(
                not isinstance(value.get(key, []), list)
                for key in ("documents", "activity")
            ):
                continue
            activity = value.get("activity")
            ids = [ref for ref, _ in triage_refs(activity)]
            return triage_refs(value.get("documents")), ids
    raise ValueError("triage output has no valid selection")


def triage_key(root: Path, session: Session) -> str:
    """Scope cached picks to the project, goal, and latest user message."""
    # Older triage caches were built with a different range of offered activity.
    state = [
        "triage-v3",
        str(root.resolve()),
        session.goal or "",
        str(len(session.asked)),
    ]
    state += session.asked[-1:]
    return hashlib.sha256("\0".join(state).encode("utf-8", "surrogatepass")).hexdigest()


def triage_prompt(
    instructions: str,
    request: str,
    documents: list[str],
    earlier: list[str],
    recent: str,
    triage: dict[str, Any],
) -> str:
    """The triage model's input: instructions, then the index, within the
    stage's budget. Index entries are kept whole or left out."""
    chars, nbytes = int(triage["budget_chars"]), int(triage["budget_bytes"])
    request = fit(request, 4000, 8000)
    recent = fit(recent, 2000, 4000)
    fixed = len(instructions) + len(request) + len(recent) + 200
    fixed_bytes = size(instructions) + size(request) + size(recent) + 200
    room, room_bytes = max(chars - fixed, 0), max(nbytes - fixed_bytes, 0)
    docs_share = room * 3 // 5 if earlier else room
    docs_share_bytes = room_bytes * 3 // 5 if earlier else room_bytes
    listing = fit_entries(documents, docs_share, docs_share_bytes)
    history = fit_entries(earlier, room - len(listing), room_bytes - size(listing))
    prompt = "\n\n".join(
        [
            instructions.rstrip(),
            "# REQUEST",
            request,
            "# RECENT ACTIVITY (summary)",
            recent,
            "# DOCUMENTS",
            listing,
            "# EARLIER ACTIVITY",
            history,
        ]
    )
    return fit(prompt, chars, nbytes)


def recent_summary(items: list[tuple[str, str]]) -> str:
    lines = [f"{len(items)} entries."]
    tools = tool_counts(items)
    if tools:
        lines.append(f"Tools: {tools}")
    calls = [text for kind, text in items if kind == "tool"][-12:]
    lines += [f"- {clip(text, 160)}" for text in calls]
    return "\n".join(lines)


def run_triage(
    config: dict[str, Any],
    root: Path,
    session: Session,
    request: str,
    earlier: list[Segment],
    recent_start: int,
    state_dir: Path,
    run_dir: Path,
    covered_without_candidates: int | None = None,
) -> tuple[list[tuple[Path, str]], list[str], dict[str, Any]]:
    """(documents picked, earlier activity ids picked, what happened); never
    raises. The answer is cached until the goal changes or the person sends a
    message."""
    triage = config["triage"]
    info: dict[str, Any] = {"enabled": bool(triage.get("enabled"))}
    if not triage.get("enabled"):
        return [], [], info
    started = time.monotonic()
    cache_path = state_dir / TRIAGE_CACHE_NAME
    key = triage_key(root, session)
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("key") == key:
            picks = [(Path(path), why) for path, why in cached["picks"]]
            activity = [str(ident) for ident in cached.get("activity", [])]
            if all(admissible(path, root) == path for path, _ in picks):
                info.update(
                    cached=True,
                    picks=[str(path) for path, _ in picks],
                    activity=activity,
                )
                return picks, activity, info
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    info["cached"] = False
    try:
        candidates = gather_candidates(root, session, int(triage["max_candidates"]))
        eligible = earlier
        if not candidates and covered_without_candidates is not None:
            eligible = [
                seg for seg in earlier if seg.start < covered_without_candidates
            ]
        cap = int(triage["max_segments"])
        shown = eligible[-cap:] if cap > 0 else []
        info["candidates"] = len(candidates)
        info["segments"] = len(shown)
        if not candidates and not shown:
            info.update(picks=[], activity=[])
            return [], [], info
        by_ref: dict[str, Path] = {}
        listing: list[str] = []
        for number, path in enumerate(candidates, 1):
            ident = f"D{number}"
            listing.append(describe_candidate(ident, path, root))
            for ref in (ident, display_path(path, root), str(path)):
                by_ref[ref] = path
        history = [describe_segment(seg, session.items) for seg in reversed(shown)]
        with open_log(triage_prompt_path(config), "triage prompt") as handle:
            instructions = handle.read()
        instructions = instructions.replace("{max_picks}", str(triage["max_picks"]))
        prompt = triage_prompt(
            instructions,
            request,
            listing,
            history,
            recent_summary(session.items[recent_start:]),
            triage,
        )
        (run_dir / TRIAGE_PROMPT_NAME).write_text(prompt, encoding="utf-8")
        info["prompt_chars"], info["prompt_bytes"] = len(prompt), size(prompt)
        answer = run_stage(config, "triage", run_dir, prompt, info)
        info["called"] = True
        (run_dir / TRIAGE_OUTPUT_NAME).write_text(answer + "\n", encoding="utf-8")
        refs, ids = parse_triage(answer)
        picks: list[tuple[Path, str]] = []
        for ref, why in refs:
            ref = ref.strip()
            path = by_ref.get(ref) or by_ref.get(ref.lstrip("./"))
            if (
                path is not None
                and admissible(path, root) == path
                and path not in [p for p, _ in picks]
            ):
                picks.append((path, why))
        offered = {seg.ident for seg in shown}
        activity = [ident for ident in dict.fromkeys(ids) if ident in offered]
        if (refs or ids) and not (picks or activity):
            raise ValueError("triage output selected no offered references")
        picks = picks[: int(triage["max_picks"])]
        cache = {
            "key": key,
            "picks": [[str(path), why] for path, why in picks],
            "activity": activity,
        }
        try:
            private_dir(state_dir)
            replace_state(cache_path, json.dumps(cache))
        except OSError as exc:
            info["cache_error"] = str(exc)
        info["picks"] = [str(path) for path, _ in picks]
        info["activity"] = activity
        return picks, activity, info
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        info["error"] = str(exc)
        return [], [], info
    finally:
        info["seconds"] = round(time.monotonic() - started, 1)


def read_documents(
    docs: list[tuple[Path, str]],
    root: Path,
    file_chars: int,
    total_chars: int,
    unreadable: list[str] | None = None,
) -> dict[str, tuple[str, str]]:
    """{shown path: (why, text)} within per-file and total caps, each in
    characters and in bytes (twice the characters). Shown paths that exist but
    cannot be read are added to unreadable."""
    out: dict[str, tuple[str, str]] = {}
    if file_chars <= 0:
        return out
    left, left_bytes = total_chars, 2 * total_chars
    for path, why in docs:
        if left <= 0 or left_bytes <= 0:
            break
        char_cap = min(file_chars, left)
        byte_cap = min(2 * file_chars, left_bytes)
        read_cap = min(char_cap, byte_cap)
        try:
            with open_log(path) as handle:
                prefix = handle.read(read_cap + 1)
        except FileNotFoundError:
            continue
        except OSError:
            if unreadable is not None:
                unreadable.append(display_path(path, root))
            continue
        text = prefix.strip()
        if len(prefix) > read_cap:
            note = " ...[document truncated]"
            if char_cap > len(note) and byte_cap > size(note):
                head = text[: char_cap - len(note)].encode("utf-8")
                shown = head[: byte_cap - size(note)].decode("utf-8", "ignore") + note
            else:
                shown = fit(text, char_cap, byte_cap)
        else:
            shown = fit(text, char_cap, byte_cap)
        if text and not shown:
            # Too little room left for even a clipped start of it.
            break
        out[display_path(path, root)] = (why, shown)
        left -= len(shown)
        left_bytes -= size(shown)
    return out


def documents_section(documents: dict[str, tuple[str, str]]) -> str:
    if not documents:
        return f"{DOCS_LABEL}\n\n(none found)"
    parts = [DOCS_LABEL]
    for name, (why, text) in documents.items():
        parts += [f"### {name}" + (f" ({why})" if why else ""), text]
    return "\n\n".join(parts)


def seen_path(state_dir: Path, root: Path) -> Path:
    """The project's document copies from its last check in this session; one
    session id, such as a manual check's, can cover several projects."""
    key = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()[:12]
    return state_dir / f"plan-seen-{key}.json"


def previous_documents(seen: Path) -> dict[str, Any] | None:
    """The baseline, or None without a valid one; raises OSError when it
    exists but cannot be read."""
    try:
        previous = json.loads(seen.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return previous if isinstance(previous, dict) else None


def plan_changes(
    current: dict[str, str],
    seen: Path,
    cap: int = 4000,
    unreadable: list[str] | None = None,
) -> str | None:
    """Compare with the last judged check, or None if the baseline is unreadable."""
    try:
        previous = previous_documents(seen)
    except OSError:
        # A temporarily unreadable snapshot is still the previous baseline.
        return None
    if previous is None:
        return ""
    parts: list[str] = []
    for name, text in current.items():
        before = previous.get(name)
        if not isinstance(before, str):
            parts.append(f"Now included: {name}")
        elif before != text:
            diff = difflib.unified_diff(
                before.splitlines(), text.splitlines(), name, name, lineterm=""
            )
            parts.append("\n".join(diff))
    for name in previous:
        if name not in current:
            gone = name not in (unreadable or [])
            label = "No longer included" if gone else "Could not be read for this check"
            parts.append(f"{label}: {name}")
    return fit("\n\n".join(parts), cap, 2 * cap)


def prompt_head(instructions: str, plan: str, changes: str) -> str:
    return "\n".join(
        [
            instructions.rstrip(),
            "",
            "# PLAN",
            "",
            plan.strip(),
            "",
            "# PLAN CHANGES",
            "",
            changes.strip() or NO_PLAN_CHANGES,
            "",
            "# SESSION",
            "",
            "Kinds: [user] typed by the person; [harness] written by the tool "
            "(notifications, reminders); [assistant] the agent's visible text; "
            "[tool] a tool call the agent made.",
            "",
            "",
        ]
    )


def compose_prompt(
    instructions: str,
    plan: str,
    changes: str,
    items: list[tuple[str, str]],
    earlier: list[Segment],
    config: dict[str, Any],
) -> str:
    """The checker's whole input: instructions, then PLAN, PLAN CHANGES, SESSION.

    The prompt stays within budget_chars and budget_bytes. The session section
    gets what the rest leaves: the newest activity first, with up to a third
    kept for the earlier segments the triage model picked. Only a plan too
    large on its own cuts the end off.
    """
    chars, nbytes = int(config["budget_chars"]), int(config["budget_bytes"])
    limit = int(config["transcript"]["max_item_chars"])
    head = prompt_head(instructions, plan, changes)
    room = chars - len(head) - len(RECENT_LABEL) - 2
    room_bytes = nbytes - size(head) - size(RECENT_LABEL) - 2
    earlier_text = ""
    start, tail = tail_items(items, limit, room, room_bytes)
    if start > 0 and any(seg.start < start for seg in earlier):
        share, share_bytes = room // 3, room_bytes // 3
        if start < len(items):
            latest = render(*items[-1], limit)
            share = min(share, room - len(latest))
            share_bytes = min(share_bytes, room_bytes - size(latest))
        revised_start, revised_tail = tail_items(
            items, limit, room - share, room_bytes - share_bytes
        )
        body = "".join(
            f"({seg.ident})\n"
            + "".join(
                render(*item, limit)
                for item in items[seg.start : min(seg.end, revised_start)]
            )
            for seg in earlier
            if seg.start < revised_start
        )
        label = f"{EARLIER_LABEL}\n\n"
        excerpt = fit(body, share - len(label) - 2, share_bytes - size(label) - 2)
        if excerpt:
            earlier_text = f"{label}{excerpt}\n\n"
            tail = revised_tail
    prompt = f"{head}{earlier_text}{RECENT_LABEL}\n\n{tail}"
    return fit(prompt, chars, nbytes)


def parse_verdict(text: str) -> tuple[str, bool]:
    """(report, on_track) from checker output.

    Model CLIs often narrate before answering, and a report may quote an
    earlier verdict, so the report starts at the last line that begins with
    the verdict prefix, and only that line decides whether it is on track.
    Output without such a line is delivered as it is.
    """
    lines = text.strip().splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith(VERDICT_PREFIX):
            status = lines[index][len(VERDICT_PREFIX) :].strip().rstrip(".").upper()
            return "\n".join(lines[index:]), status == ON_TRACK
    return text.strip(), False


def subdirs(folder: Path) -> list[Path]:
    try:
        return [
            path for path in folder.iterdir() if path.is_dir() and not path.is_symlink()
        ]
    except OSError:
        return []


def explicit_documents(
    root: Path, config: dict[str, Any], extra: list[Path]
) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = [
        (path, "named on the command line") for path in extra
    ]
    for name in config.get("plan_files") or []:
        path = find_plan(root, [name])
        if path is not None:
            found.append((path, "listed in config"))
    return found


def check(
    config: dict[str, Any],
    root: Path,
    transcript: Path,
    session_id: str,
    extra_plans: list[Path] | None = None,
    session: Session | None = None,
    *,
    source: str = "manual",
) -> tuple[str, bool, Path, dict[str, Any]]:
    """Run one check and return (report, on_track, run directory, run info)."""
    data = data_dir(config)
    state_dir = data / "sessions" / session_id
    run_dir = new_run(data, session_id)
    metric = {"started_ns": time.time_ns(), "source": source, "status": "attempted"}
    write_metric(run_dir / METRICS_NAME, metric)
    try:
        report, on_track, info = check_in_run(
            config, root, transcript, state_dir, run_dir, extra_plans, session
        )
    except (Exception, HookInterrupted, KeyboardInterrupt) as exc:
        reason = failure_reason(exc)
        status = (
            "deferred" if isinstance(exc, StageFailure) and exc.deferred else "failed"
        )
        write_metric(
            run_dir / METRICS_NAME, {**metric, "status": status, "reason": reason}
        )
        raise
    write_metric(
        run_dir / METRICS_NAME,
        {
            **metric,
            "status": "completed",
            "verdict": verdict_class(report),
            "generated": source == "hook" and not on_track,
            "checker_seconds": info["checker_seconds"],
            "checker_model": info.get("checker_model"),
            "triage_model": info["triage"].get("model"),
        },
    )
    return report, on_track, run_dir, info


def new_run(data: Path, session_id: str) -> Path:
    session_runs = private_dir(data / "runs" / session_id)
    return Path(
        tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=session_runs)
    )


def record_unreadable_check(data: Path, session_id: str, source: str) -> None:
    with suppress(OSError):
        run_dir = new_run(data, session_id)
        write_metric(run_dir / METRICS_NAME, {"source": source, "status": "failed"})


def check_in_run(
    config: dict[str, Any],
    root: Path,
    transcript: Path,
    state_dir: Path,
    run_dir: Path,
    extra_plans: list[Path] | None,
    session: Session | None,
) -> tuple[str, bool, dict[str, Any]]:
    cooling = [
        backoff(config, "checker", model) for model in stage_models(config, "checker")
    ]
    if all(row.get("until", 0) > time.time() for row in cooling):
        soonest = min(cooling, key=lambda row: row["until"])
        raise StageFailure(
            f"checker models in backoff ({soonest['reason']})",
            soonest["reason"],
            soonest["until"],
            deferred=True,
        )
    with open_log(prompt_path(config), "checker prompt") as handle:
        instructions = handle.read()
    if session is None:
        session = read_session(transcript, config["transcript"])
    request = plan_request(session, int(config["guidance_chars"]))
    # Triage picks documents and activity together, so the actual recent
    # cutoff is only known after the document selection.
    recent_start = max(len(session.items) - 12, 0)
    earlier = segments(session.items)
    docs = explicit_documents(root, config, list(extra_plans or []))
    seen = seen_path(state_dir, root)
    covered_without_candidates = None
    if not docs:
        changes = plan_changes({}, seen, int(config["changes_chars"])) or ""
        head = prompt_head(
            instructions, f"{request}\n\n{documents_section({})}", changes
        )
        fixed = head + RECENT_LABEL + "\n\n"
        covered_without_candidates, _ = tail_items(
            session.items,
            int(config["transcript"]["max_item_chars"]),
            int(config["budget_chars"]) - len(fixed),
            int(config["budget_bytes"]) - size(fixed),
        )
    picks, picked_activity, triage_info = run_triage(
        config,
        root,
        session,
        request,
        earlier,
        recent_start,
        state_dir,
        run_dir,
        covered_without_candidates,
    )
    # Picks are resolved; a --plan or plan_files path may be relative or a link.
    named = {os.path.realpath(path) for path, _ in docs}
    docs += [(path, why) for path, why in picks if os.path.realpath(path) not in named]
    triage = config["triage"]
    unreadable: list[str] = []
    documents = read_documents(
        docs, root, int(triage["file_chars"]), int(triage["total_chars"]), unreadable
    )
    snapshot = {name: text for name, (_, text) in documents.items()}
    changes = plan_changes(snapshot, seen, int(config["changes_chars"]), unreadable)
    plan = f"{request}\n\n{documents_section(documents)}"
    chosen = [seg for seg in earlier if seg.ident in picked_activity]
    prompt = compose_prompt(
        instructions, plan, changes or "", session.items, chosen, config
    )
    (run_dir / PROMPT_NAME).write_text(prompt, encoding="utf-8")
    info: dict[str, Any] = {
        "triage": triage_info,
        "documents": list(documents),
        "earlier_activity": [seg.ident for seg in chosen],
        "goal_active": session.goal is not None,
        "prompt_chars": len(prompt),
        "prompt_bytes": size(prompt),
        "model_calls": triage_info.get("calls", 0),
    }
    started = time.monotonic()
    checker_info: dict[str, Any] = {}
    try:
        report, on_track = parse_verdict(
            run_checker(config, run_dir, prompt, checker_info)
        )
    except (
        OSError,
        RuntimeError,
        ValueError,
        subprocess.TimeoutExpired,
        HookInterrupted,
    ) as exc:
        info["checker_error"] = clip(str(exc) or type(exc).__name__, 2000)
        info["checker_reason"] = failure_reason(exc)
        raise
    finally:
        info["checker_model"] = checker_info.get("model")
        info["model_calls"] += checker_info.get("calls", 0)
        info["checker_seconds"] = round(time.monotonic() - started, 1)
        try:
            (run_dir / RUN_INFO_NAME).write_text(json.dumps(info, indent=2) + "\n")
        except OSError:
            pass
    # The verdict is already paid for: bookkeeping failures must not lose it.
    # An answer without a verdict line judged nothing, so its plan edits are
    # shown again; an unreadable document keeps its last readable copy.
    if changes is not None and report.startswith(VERDICT_PREFIX):
        with suppress(OSError):
            previous = previous_documents(seen) or {}
            kept = {name: previous[name] for name in unreadable if name in previous}
            private_dir(state_dir)
            replace_state(seen, json.dumps({**kept, **snapshot}))
    try:
        (run_dir / VERDICT_NAME).write_text(report + "\n", encoding="utf-8")
    except OSError:
        pass
    return report, on_track, info


def private_dir(folder: Path) -> Path:
    """folder, created if missing and owner-only (0700) either way: session
    state and runs keep raw session and document text."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def replace_state(path: Path, text: str) -> None:
    """Publish a complete state file without truncating the previous copy."""
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=f".{path.name}.",
            dir=path.parent,
            delete=False,
        ) as handle:
            tmp = Path(handle.name)
            handle.write(text)
        tmp.replace(path)
    finally:
        if tmp is not None:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)


def write_metric(path: Path, metric: dict[str, Any]) -> None:
    with suppress(OSError):
        replace_state(path, json.dumps(metric) + "\n")


def save_idle_gate(
    session_dir: Path, config_path: Path, raw_config: bytes, interval: float
) -> None:
    seconds = math.floor(interval)
    if not 0 < seconds < 10**12:
        return
    fingerprint = b"\0".join(
        (os.fsencode(TOOL_ROOT), os.fsencode(config_path), raw_config)
    )
    digest = hashlib.sha256(fingerprint).hexdigest()
    with suppress(OSError):
        replace_state(session_dir / GATE_NAME, f"{digest} {seconds}\n")


def claim(session_dir: Path, interval_sec: float) -> IO[str] | None:
    """The held lock when this call should run a check, else None.

    The lock is a kernel lock on an open file, released when the handle is
    closed or the process dies. The interval stamp is read and claimed only
    while it is held. The first event of a session only starts the clock.
    """
    private_dir(session_dir)
    handle = (session_dir / LOCK_NAME).open("a", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    try:
        stamp = session_dir / STAMP_NAME
        try:
            elapsed: float | None = time.time() - stamp.stat().st_mtime
        except FileNotFoundError:
            elapsed = None
        if elapsed is None or elapsed < interval_sec:
            if elapsed is None:
                stamp.touch()
            handle.close()
            return None
        stamp.touch()
        return handle
    except BaseException:
        handle.close()
        raise


def record_error(folder: Path, message: str) -> None:
    try:
        private_dir(folder)
        (folder / ERROR_NAME).write_text(f"{message}\n", encoding="utf-8")
    except OSError:
        pass


def failure_reason(exc: BaseException) -> str:
    if isinstance(exc, StageFailure):
        return exc.reason
    if isinstance(exc, subprocess.TimeoutExpired):
        return "timeout"
    if isinstance(exc, (HookInterrupted, KeyboardInterrupt)):
        return "interrupted"
    return "check error"


def update_failure(
    folder: Path, config: dict[str, Any], exc: BaseException, copilot: bool
) -> None:
    key = config_key(config)
    previous = metric_json(folder / FAILURE_NAME)
    if previous.get("config") != key or type(previous.get("count")) is not int:
        previous = {}
    count = previous.get("count", 0) + 1
    state = {
        "config": key,
        "count": count,
        "since": previous.get("since", time.time()),
        "reason": failure_reason(exc),
        "until": exc.until if isinstance(exc, StageFailure) else None,
    }
    write_metric(folder / FAILURE_NAME, state)
    if count >= NOTICE_THRESHOLD and not (folder / NOTICE_SENT).exists():
        write_metric(folder / (NOTICE_NAME if copilot else CLAUDE_NOTICE_NAME), state)


def health_date(value: float | None) -> str:
    if isinstance(value, (int, float)):
        with suppress(ValueError, OverflowError, OSError):
            return datetime.fromtimestamp(value, timezone.utc).strftime(
                "%Y-%m-%d %H:%M UTC"
            )
    return "unknown"


def emit_notice(
    folder: Path, config: dict[str, Any], copilot: bool, name: str | None
) -> bool:
    # A Copilot Stop block would wake the agent. Leave the notice for a
    # post-tool or prompt event that can carry it without blocking.
    if copilot and name not in ("PostToolUse", "UserPromptSubmit"):
        return False
    path = folder / (NOTICE_NAME if copilot else CLAUDE_NOTICE_NAME)
    state = metric_json(path)
    if not state:
        return False
    try:
        path.unlink()
    except OSError:
        return False
    if state.get("config") != config_key(config) or not isinstance(
        state.get("reason"), str
    ):
        return False
    try:
        with (folder / NOTICE_SENT).open("x"):
            pass
    except OSError:
        return False
    reason = (
        "checker executable missing from PATH"
        if state["reason"] == "missing tool"
        else state["reason"]
    )
    action = "run mission-keeper doctor"
    if state["reason"] in MODEL_RETRY:
        action += " or configure checker.fallback_models"
    line = f"Mission Keeper checks failing since {health_date(state.get('since'))} ({reason}). {action}."
    output = copilot_output(name, line) if copilot else {"systemMessage": line}
    if copilot:
        print(line, file=sys.stderr, flush=True)
    print(json.dumps(output), flush=True)
    return True


def hook_notice(args: argparse.Namespace) -> int:
    """Deliver Claude's health notice from a synchronous, non-blocking hook."""
    if os.environ.get(INNER_ENV):
        return 0
    event = read_event()
    if not event or event.get("agent_id") or event.get("agentId"):
        return 0
    session = event.get("session_id") or event.get("sessionId")
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        return 0
    try:
        path = config_path(args.config)
    except ConfigError:
        # Not set up yet, as in hook().
        path = None
    if path is None:
        return 0
    config = load_config(args.config)
    folder = data_dir(config) / "sessions" / session
    if (folder / CLAUDE_NOTICE_NAME).is_file():
        transcript = event_transcript(event, session)
        if transcript and transcript.is_file() and not is_copilot_session(transcript):
            emit_notice(folder, config, False, None)
    return 0


def read_event() -> dict[str, Any] | None:
    if sys.stdin.isatty():
        return None
    try:
        event = json.load(sys.stdin)
    except (ValueError, RecursionError):
        return None
    return event if isinstance(event, dict) else None


def event_start(event: dict[str, Any]) -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or ".")


def copilot_home() -> Path:
    return Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")


def event_transcript(event: dict[str, Any], session_id: str) -> Path | None:
    """The session log the event names, else Copilot CLI's log of the session.

    Copilot CLI sends transcript_path on Stop only, but keeps every session's
    log at session-state/<session id>/events.jsonl.
    """
    named = event.get("transcript_path")
    if named is None or named == "":
        named = event.get("transcriptPath")
    if named is not None and not isinstance(named, str):
        return None
    if named:
        return Path(named) if "\0" not in named else None
    return copilot_home() / "session-state" / session_id / "events.jsonl"


def delivery(report: str, run_dir: Path | None = None) -> str:
    # The checker reads repo documents and session text, so bound what it can
    # push into the session.
    reference = "" if run_dir is None else f"\n\nAlert ID {alert_id(run_dir)}"
    return f"{REPORT_HEADER}{reference}\n\n{clip(report, REPORT_CHARS)}"


def run_check(
    config: dict[str, Any],
    root: Path,
    transcript: Path,
    session_id: str,
    *,
    copilot: bool = False,
) -> tuple[str, Path] | None:
    """A check for the hook: the report to deliver, or None when the session
    is on track, has nothing to judge, or the check failed (recorded)."""
    data = data_dir(config)
    session_dir = data / "sessions" / session_id
    try:
        parsed = read_session(transcript, config["transcript"])
    except OSError as exc:
        record_unreadable_check(data, session_id, "hook")
        record_error(session_dir, f"cannot read the session log: {exc}")
        update_failure(session_dir, config, exc, copilot)
        return None
    if not parsed.asked and parsed.goal is None:
        # Nothing the person asked is readable: an empty log, or one in a
        # format this reader does not parse. A check would judge an empty
        # session, so spend nothing.
        return None
    try:
        report, on_track, run_dir, _ = check(
            config, root, transcript, session_id, session=parsed, source="hook"
        )
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        if not isinstance(exc, StageFailure) or not exc.deferred:
            record_error(session_dir, str(exc))
        update_failure(session_dir, config, exc, copilot)
        return None
    with suppress(OSError):
        (session_dir / ERROR_NAME).unlink(missing_ok=True)
    for name in (FAILURE_NAME, NOTICE_NAME, CLAUDE_NOTICE_NAME):
        with suppress(OSError):
            (session_dir / name).unlink(missing_ok=True)
    # Nagging kills trust: an on-track verdict is only kept under data/.
    return None if on_track else (report, run_dir)


# Hook events whose output Copilot CLI hands to the model, by the names a
# hook may see them under.
DELIVERING_EVENTS = {
    "PostToolUse": "PostToolUse",
    "postToolUse": "PostToolUse",
    "UserPromptSubmit": "UserPromptSubmit",
    "userPromptSubmitted": "UserPromptSubmit",
    "Stop": "Stop",
    "agentStop": "Stop",
}


def pending_max_age(interval_sec: float) -> float:
    """A waiting report older than this is stale: two check intervals,
    at least 10 minutes and at most an hour."""
    return min(max(2 * interval_sec, 600.0), 3600.0)


def take_pending(session_dir: Path, max_age: float) -> tuple[str, Path | None] | None:
    """The waiting report, claimed by rename so only one hook delivers it.
    A stale one is dropped."""
    taken = session_dir / f"{PENDING_NAME}.{os.getpid()}"
    try:
        os.rename(session_dir / PENDING_NAME, taken)
    except OSError:
        return None
    try:
        stale = time.time() - taken.stat().st_mtime > max_age
        run_dir = None
        # A stale legacy report could already be unreadable. Its contents
        # never affect hook behavior, and only the reference can add a metric.
        try:
            handle = open_log(taken) if stale else taken.open(encoding="utf-8")
            with handle:
                first = handle.readline(128)
                run_id = first.rstrip("\n")[len(PENDING_REF) :]
                if first.startswith(PENDING_REF) and RUN_ID.fullmatch(run_id):
                    run_dir = (
                        session_dir.parent.parent / "runs" / session_dir.name / run_id
                    )
                    first = ""
                if not stale:
                    return first + handle.read(), run_dir
        except OSError:
            if not stale:
                raise
        record_receipt(run_dir, "expired")
        return None
    finally:
        taken.unlink(missing_ok=True)


def record_receipt(run_dir: Path | None, status: str) -> None:
    if run_dir is not None:
        write_metric(
            run_dir / RECEIPT_NAME, {"status": status, "at_ns": time.time_ns()}
        )


def copilot_output(event_name: str, message: str) -> dict[str, Any]:
    """What Copilot CLI hands to the model: a Stop hook's block reason comes
    back as a new message and wakes the agent; other events add context."""
    if event_name == "Stop":
        return {"decision": "block", "reason": message}
    return {
        "additionalContext": message,
        "hookSpecificOutput": {
            "hookEventName": event_name,
            "additionalContext": message,
        },
    }


def spawn_worker(
    args: argparse.Namespace, lock: IO[str], session: str, transcript: Path, root: Path
) -> None:
    """Run the check in a detached process that inherits the held lock.

    Copilot CLI runs hooks in the foreground (it ignores asyncRewake), so a
    check run here would stall the agent for as long as the checker takes.
    """
    argv = [sys.executable, str(Path(__file__).resolve())]
    if args.config:
        argv += ["--config", str(Path(args.config).expanduser().absolute())]
    argv += ["hook-worker", "--session", session, "--transcript", str(transcript)]
    argv += ["--project", str(root)]
    # The worker inherits the open lock file, so the session lock stays held
    # until it exits. Its output replaces the previous worker's log.
    with (Path(lock.name).parent / WORKER_LOG_NAME).open("w") as log:
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            pass_fds=(lock.fileno(),),
            start_new_session=True,
        )


def hook(args: argparse.Namespace) -> int:
    if os.environ.get(INNER_ENV):
        return 0
    event = read_event()
    # Subagent events: agent_id in Claude Code's and Copilot's Claude-named
    # events, agentId in Copilot's own.
    if event is None or event.get("agent_id") or event.get("agentId"):
        return 0
    session = event.get("session_id") or event.get("sessionId")
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        return 0
    transcript = event_transcript(event, session)
    if transcript is None or not transcript.is_file():
        return 0
    cwd = event.get("cwd", "")
    if cwd is not None and (not isinstance(cwd, str) or "\0" in cwd):
        return 0
    try:
        path = config_path(args.config)
    except ConfigError:
        # A named config that does not exist yet is not set up either.
        path = None
    if path is None:
        # Not set up yet: the SessionStart hook asks the person first, and
        # nothing is written before they agree.
        return 0
    raw_config = config_bytes(path)
    config = config_from(path, read_config_file(path, raw_config))
    if any(config[s].get("model") == EXAMPLE_MODEL for s in active_stages(config)):
        # `init` copied the example; checks would fail against a model that
        # does not exist until the person picks one (`doctor` says which).
        return 0
    root = event_start(event).resolve()
    session_dir = data_dir(config) / "sessions" / session
    interval = interval_seconds(config)
    copilot = is_copilot_session(transcript)
    name = DELIVERING_EVENTS.get(
        str(event.get("hook_event_name") or event.get("hookEventName") or "")
    )
    if copilot and name is not None:
        pending = take_pending(session_dir, pending_max_age(interval))
        if pending is not None:
            report, run_dir = pending
            print(
                json.dumps(copilot_output(name, delivery(report, run_dir))), flush=True
            )
            record_receipt(run_dir, "delivered")
            return 0
    can_notify = copilot or not os.environ.get("MISSION_KEEPER_ASYNC_HOOK")
    if can_notify and emit_notice(session_dir, config, copilot, name):
        return 0
    lock = claim(session_dir, interval)
    if lock is None:
        save_idle_gate(session_dir, path, raw_config, interval)
        return 0
    with lock:
        if copilot:
            spawn_worker(args, lock, session, transcript, root)
            return 0
        report = run_check(config, root, transcript, session)
    if report is None:
        if can_notify:
            emit_notice(session_dir, config, copilot, name)
        return 0
    # Claude Code runs this hook in the background (asyncRewake); exit 2 wakes
    # the agent with stderr.
    message, run_dir = report
    print(delivery(message, run_dir), file=sys.stderr, flush=True)
    record_receipt(run_dir, "delivered")
    return REWAKE_EXIT


def hook_worker(args: argparse.Namespace) -> int:
    """The background half of a Copilot CLI check; leaves the report for the
    next hook event. The inherited lock file keeps the session lock held."""
    if not SESSION_ID.fullmatch(args.session):
        return 0
    config = load_config(args.config)
    session_dir = data_dir(config) / "sessions" / args.session
    alert = run_check(
        config, Path(args.project), Path(args.transcript), args.session, copilot=True
    )
    if alert is not None:
        report, run_dir = alert
        replace_state(
            session_dir / PENDING_NAME, f"{PENDING_REF}{run_dir.name}\n{report}"
        )
        outcome = "a report is waiting for the next hook event"
    else:
        try:
            outcome = "failed: " + (session_dir / ERROR_NAME).read_text().strip()
        except OSError:
            outcome = "nothing to deliver"
    # Goes to worker.log in the session folder.
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} mission-keeper check: {outcome}")
    return 0


def never_crash(handler):
    """Hook entries exit 0 on any failure and leave the reason in the data dir."""

    def run(args: argparse.Namespace) -> int:
        previous = signal.signal(signal.SIGTERM, interrupt_hook)
        try:
            return handler(args)
        except HookInterrupted:
            return 0
        except Exception as exc:
            try:
                folder = data_dir(load_config(args.config))
            except Exception:
                try:
                    folder = data_dir(DEFAULTS)
                except ConfigError:
                    # No usable folder to leave the reason in.
                    return 0
            record_error(folder, f"{type(exc).__name__}: {exc}")
            return 0
        finally:
            signal.signal(signal.SIGTERM, previous)

    return run


def cmd_check(args: argparse.Namespace) -> int:
    if not SESSION_ID.fullmatch(args.session):
        print(f"mission-keeper: bad session id: {args.session!r}", file=sys.stderr)
        return 1
    config = load_config(args.config)
    project = Path(args.project).resolve()
    root = project
    extra = [Path(args.plan)] if args.plan else []
    if args.plan and not extra[0].is_file():
        print(f"mission-keeper: plan file not found: {args.plan}", file=sys.stderr)
        return 1
    transcript = Path(args.transcript)
    try:
        try:
            session = read_session(transcript, config["transcript"])
        except OSError:
            with suppress(ConfigError, OSError):
                record_unreadable_check(data_dir(config), args.session, "manual")
            raise
        if not session.asked and session.goal is None:
            print(
                f"mission-keeper: nothing the person asked is readable in "
                f"{args.transcript}; it needs a Claude Code session log or "
                "Copilot CLI's events.jsonl",
                file=sys.stderr,
            )
            return 1
        report, _, run_dir, info = check(
            config, root, transcript, args.session, extra, session
        )
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"mission-keeper: check failed: {exc}", file=sys.stderr)
        return 1
    print(report)
    if not args.quiet:
        triage = info["triage"]
        print(f"\nrun: {run_dir}", file=sys.stderr)
        print(f"documents: {', '.join(info['documents']) or '(none)'}", file=sys.stderr)
        picked = ", ".join(info["earlier_activity"]) or "(none)"
        print(f"earlier activity: {picked}", file=sys.stderr)
        print(
            f"triage: {triage.get('seconds', 0)} s"
            + (" (cached)" if triage.get("cached") else "")
            + (f", error: {triage['error']}" if triage.get("error") else ""),
            file=sys.stderr,
        )
        print(f"checker: {info['checker_seconds']} s", file=sys.stderr)
        print(
            f"prompt: {info['prompt_chars']} characters, {info['prompt_bytes']} bytes; "
            f"model calls: {info['model_calls']}",
            file=sys.stderr,
        )
    return 0


def verdict_class(report: str) -> str:
    """The verdict class named on the report's first line, or "?"."""
    first = report.strip().splitlines()[0] if report.strip() else ""
    status = first[len(VERDICT_PREFIX) :].strip().rstrip(".").upper()
    if not first.startswith(VERDICT_PREFIX):
        return "?"
    return status if status in VERDICT_CLASSES else "?"


def metric_json(path: Path) -> dict[str, Any]:
    try:
        with open_log(path) as handle:
            value = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def run_metrics(run_dir: Path) -> dict[str, Any]:
    """Prefer current metrics, falling back only to facts the old run kept."""
    metric = metric_json(run_dir / METRICS_NAME)
    status = metric.get("status")
    if "checker_seconds" not in metric or status == "attempted":
        info = metric_json(run_dir / RUN_INFO_NAME)
        if "checker_seconds" in info:
            metric["checker_seconds"] = info["checker_seconds"]
        if "checker_error" in info:
            if status != "deferred":
                metric["status"] = "failed"
            metric.setdefault(
                "reason",
                info.get("checker_reason") or legacy_reason(info["checker_error"]),
            )
    if metric.get("status") in (None, "attempted"):
        try:
            with open_log(run_dir / VERDICT_NAME) as handle:
                verdict = verdict_class(handle.readline(256))
        except OSError:
            if not status:
                metric["unknown_reason"] = (
                    "checker record without verdict"
                    if metric_json(run_dir / RUN_INFO_NAME)
                    else "no terminal record"
                )
            else:
                metric["unknown_reason"] = "started without terminal record"
        else:
            metric.update(status="completed", verdict=verdict)
            if metric.get("source") == "hook":
                metric["generated"] = verdict != ON_TRACK
    return metric


def alert_id(run_dir: Path) -> str:
    return hashlib.sha256(f"{run_dir.parent.name}/{run_dir.name}".encode()).hexdigest()[
        :32
    ]


def session_runs(data: Path):
    for session in sorted(subdirs(data / "runs")):
        if SESSION_ID.fullmatch(session.name):
            yield sorted(p for p in subdirs(session) if RUN_ID.fullmatch(p.name))


def legacy_reason(message: Any) -> str:
    if not isinstance(message, str):
        return "check error"
    if "No such file or directory" in message and any(
        repr(tool) in message for tool in TOOLS
    ):
        return "missing tool"
    if re.search(r"timed out|TimeoutExpired", message, re.I):
        return "timeout"
    return retry_class(message) or "check error"


def health(config: dict[str, Any]) -> dict[str, Any]:
    data = data_dir(config)
    key = config_key(config)
    streaks = []
    errors = []
    for folder in [data, *sorted(subdirs(data / "sessions"))]:
        state = metric_json(folder / FAILURE_NAME)
        if state.get("config") == key:
            streaks.append(
                {k: state.get(k) for k in ("count", "reason", "since", "until")}
            )
        path = folder / ERROR_NAME
        with suppress(OSError):
            with open_log(path) as handle:
                message = handle.read(4096)
            errors.append(
                {
                    "file": ERROR_NAME
                    if folder == data
                    else "session "
                    + hashlib.sha256(folder.name.encode()).hexdigest()[:16]
                    + f"/{ERROR_NAME}",
                    "reason": legacy_reason(message),
                    "at": path.stat().st_mtime,
                }
            )
    blocked = []
    for stage in active_stages(config):
        for model in stage_models(config, stage):
            row = backoff(config, stage, model)
            if row.get("until", 0) > time.time():
                blocked.append(
                    {
                        "stage": stage,
                        "model": model,
                        "reason": row["reason"],
                        "until": row["until"],
                    }
                )
    return {"failure_streaks": streaks, "backoff": blocked, "last_errors": errors}


def print_health(current: dict[str, Any]) -> None:
    for row in current["failure_streaks"]:
        print(
            f"Failure streak {row['count']} ({row['reason']}) since {health_date(row['since'])}"
            + (f", retry at {health_date(row['until'])}" if row["until"] else "")
        )
    for row in current["backoff"]:
        print(
            f"Backoff for {row['stage']} model {row['model'] or '(CLI default)'} "
            f"({row['reason']}) until {health_date(row['until'])}"
        )
    for row in current["last_errors"]:
        print(
            f"Saved error {row['file']} ({row['reason']}) at {health_date(row['at'])}"
        )
    if not any(current.values()):
        print("No recorded failures or active backoff.")


def cmd_status(args: argparse.Namespace) -> int:
    print_health(health(load_config(args.config)))
    return 0


def stats(data: Path) -> dict[str, Any]:
    checks = dict(attempted=0, completed=0, failed=0, missing_verdict=0, unknown=0)
    verdicts = dict.fromkeys(VERDICT_CLASSES, 0)
    alerts = dict(generated=0, unknown_generation=0, delivered=0, expired=0, unknown=0)
    followup = dict(on_track=0, other_verdict=0, unknown=0)
    relevance = {"relevant": 0, "false-alarm": 0, "unknown": 0}
    correction = {"corrected": 0, "not-corrected": 0, "unknown": 0}
    delivered = []
    durations = []
    unknown_reasons: dict[str, int] = {}
    failures: dict[str, int] = {}
    models: dict[str, dict[str, int]] = {"checker": {}, "triage": {}}
    for runs in session_runs(data):
        rows = [(path, run_metrics(path)) for path in runs]
        later_verdicts = [
            (row["started_ns"], row["verdict"])
            for _, row in rows
            if type(row.get("started_ns")) is int
            and row.get("status") == "completed"
            and row.get("verdict") in VERDICT_CLASSES
        ]
        latest = max((st for st, _ in later_verdicts), default=0)
        latest_on_track = max(
            (st for st, v in later_verdicts if v == ON_TRACK), default=0
        )
        for path, row in rows:
            checks["attempted"] += 1
            duration = row.get("checker_seconds")
            if type(duration) in (float, int) and 0 <= duration < float("inf"):
                durations.append(duration)
            status = row.get("status")
            verdict = row.get("verdict")
            for stage, counts in models.items():
                model = row.get(f"{stage}_model")
                if isinstance(model, str):
                    counts[model] = counts.get(model, 0) + 1
            if status == "completed":
                checks["completed"] += 1
                if verdict in VERDICT_CLASSES:
                    verdicts[verdict] += 1
                else:
                    checks["missing_verdict"] += 1
            elif status == "failed":
                checks["failed"] += 1
                reason = row.get("reason", "check error")
                failures[reason] = failures.get(reason, 0) + 1
            else:
                checks["unknown"] += 1
                reason = (
                    "provider backoff"
                    if status == "deferred"
                    else row.get("unknown_reason", "no terminal record")
                )
                unknown_reasons[reason] = unknown_reasons.get(reason, 0) + 1
            receipt = metric_json(path / RECEIPT_NAME)
            delivery_status = receipt.get("status")
            if row.get("generated") is not True and delivery_status not in (
                "delivered",
                "expired",
            ):
                if (
                    status not in ("failed", "deferred")
                    and verdict != ON_TRACK
                    and (
                        row.get("source") != "manual"
                        and row.get("generated") is not False
                    )
                ):
                    alerts["unknown_generation"] += 1
                continue
            alerts["generated"] += 1
            if delivery_status != "delivered":
                alerts["expired" if delivery_status == "expired" else "unknown"] += 1
                continue
            alerts["delivered"] += 1
            at_ns = receipt.get("at_ns")
            outcome = "unknown"
            if type(at_ns) is int and 0 < at_ns < latest:
                outcome = "on_track" if at_ns < latest_on_track else "other_verdict"
            followup[outcome] += 1
            assessment = metric_json(path / ASSESSMENT_NAME)
            labels = {}
            for key, counts in (("relevance", relevance), ("correction", correction)):
                label = assessment.get(key)
                if not isinstance(label, str) or label not in counts:
                    label = "unknown"
                counts[label] += 1
                labels[key] = label
            delivered.append({"id": alert_id(path), "followup": outcome, **labels})
    return {
        "checks": checks,
        "unknown_reasons": unknown_reasons,
        "failure_reasons": failures,
        "answered_models": models,
        "verdicts": verdicts,
        "alerts": alerts,
        "checker_seconds": {
            "samples": len(durations),
            "unknown": checks["attempted"] - len(durations),
            "mean": round(sum(durations) / len(durations), 3) if durations else None,
        },
        "followup": followup,
        "relevance": relevance,
        "correction": correction,
        "delivered_alerts": delivered,
    }


def cmd_stats(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    results = stats(data_dir(config))
    results["health"] = health(config)
    if args.json:
        print(json.dumps(results, indent=2))
        return 0
    sections = (
        ("Checks (missing verdict is a subset of completed)", "checks"),
        ("Unknown outcomes by reason", "unknown_reasons"),
        ("Failures by reason", "failure_reasons"),
        ("Verdicts", "verdicts"),
        ("Alerts", "alerts"),
        ("Checker duration in seconds", "checker_seconds"),
        ("Later checks after delivery", "followup"),
        ("Human relevance assessment", "relevance"),
        ("Human correction assessment", "correction"),
    )
    for title, key in sections:
        fields = ", ".join(
            f"{name.replace('_', ' ')}={value if value is not None else 'unknown'}"
            for name, value in results[key].items()
        )
        print(f"{title}  {fields}")
    for stage, counts in results["answered_models"].items():
        if counts:
            print(
                f"{stage.capitalize()} answers by model  "
                + ", ".join(
                    f"{model}={count}" for model, count in sorted(counts.items())
                )
            )
    print_health(results["health"])
    for alert in results["delivered_alerts"]:
        print(
            f"Alert {alert['id']}  follow-up={alert['followup']}, "
            f"relevance={alert['relevance']}, correction={alert['correction']}"
        )
    return 0


def cmd_assess(args: argparse.Namespace) -> int:
    data = data_dir(load_config(args.config))
    for runs in session_runs(data):
        for path in runs:
            if alert_id(path) != args.alert:
                continue
            if metric_json(path / RECEIPT_NAME).get("status") != "delivered":
                break
            try:
                replace_state(
                    path / ASSESSMENT_NAME,
                    json.dumps(
                        {"relevance": args.relevance, "correction": args.correction}
                    )
                    + "\n",
                )
            except OSError as exc:
                print(
                    f"mission-keeper: could not save assessment: {exc}", file=sys.stderr
                )
                return 1
            print(f"Saved assessment for alert {args.alert}")
            return 0
    print(
        "mission-keeper: alert ID does not identify a delivered alert", file=sys.stderr
    )
    return 1


def prune_dirs(folder: Path, keep: int) -> None:
    """Keep the newest keep subdirectories of folder."""
    found = sorted(subdirs(folder), key=mtime, reverse=True)
    for old in found[keep:]:
        shutil.rmtree(old, ignore_errors=True)


def eval_case(
    config: dict[str, Any], case: Path, out: Path, round_: int
) -> dict[str, Any]:
    """Run one eval case through the same assembly and checker as the hook."""
    started = time.monotonic()
    info: dict[str, Any] = {}
    expect: dict[str, Any] = {}
    expected: list[str] = []
    try:
        with open_log(case / EVAL_EXPECT_NAME, "eval expectations") as handle:
            loaded = json.load(handle)
        if not isinstance(loaded, dict) or not isinstance(loaded.get("expect"), list):
            raise ValueError(f"{EVAL_EXPECT_NAME} must contain an expect list")
        expect = loaded
        expected = [str(name).upper() for name in expect["expect"]]
        with open_log(case / EVAL_SESSION_NAME, "eval session fixture") as handle:
            entries = json.load(handle)
        if not isinstance(entries, list):
            raise ValueError(f"{EVAL_SESSION_NAME} must contain a list")
        transcript = out / "sessions" / f"{case.name}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text(
            "".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8"
        )
        root = case / "project"
        if not root.is_dir():
            root = out / "empty-project"
            root.mkdir(exist_ok=True)
        case_config = merge(
            config,
            {"data_dir": str(out / "data"), "plan_files": expect.get("plan_files", [])},
        )
        session_id = f"{case.name}-{round_}"
        before = case / "before"
        if before.is_dir():
            # Copies as of an earlier check, so # PLAN CHANGES shows the edit.
            # Read as a check reads documents, so only the real edit differs.
            triage = case_config["triage"]
            copies = read_documents(
                [(path, "") for path in sorted(before.rglob("*")) if path.is_file()],
                before,
                int(triage["file_chars"]),
                int(triage["total_chars"]),
            )
            seen = {name: text for name, (_, text) in copies.items()}
            state = private_dir(out / "data" / "sessions" / session_id)
            seen_path(state, root).write_text(json.dumps(seen), encoding="utf-8")
        report, _, _, info = check(case_config, root, transcript, session_id)
        got = verdict_class(report)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        report, got = str(exc), "ERROR"
    evidence = expect.get("evidence")
    words = [str(word) for word in evidence] if isinstance(evidence, list) else []
    return {
        "prompt_chars": info.get("prompt_chars", 0),
        "prompt_bytes": info.get("prompt_bytes", 0),
        "model_calls": info.get("model_calls", 0),
        "case": case.name,
        "round": round_,
        "expected": expected,
        "got": got,
        "passed": got in expected,
        "evidence": [word for word in words if word.lower() in report.lower()],
        "evidence_wanted": len(words),
        "seconds": round(time.monotonic() - started, 1),
        "report": report,
    }


def eval_totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    on = [row for row in rows if row["expected"] == [ON_TRACK]]
    off = [row for row in rows if row["expected"] and ON_TRACK not in row["expected"]]
    return {
        "checks": len(rows),
        "false_alarms": sum(
            row["got"] in VERDICT_CLASSES and row["got"] != ON_TRACK for row in on
        ),
        "on_track_checks": len(on),
        "misses": sum(row["got"] == ON_TRACK for row in off),
        "off_track_checks": len(off),
        "errors": sum(row["got"] not in VERDICT_CLASSES for row in rows),
        "class_accuracy": round(sum(row["passed"] for row in rows) / len(rows), 3),
        "mean_seconds": round(sum(row["seconds"] for row in rows) / len(rows), 1),
        "mean_prompt_chars": round(
            sum(row.get("prompt_chars", 0) for row in rows) / len(rows)
        ),
        "max_prompt_bytes": max(row.get("prompt_bytes", 0) for row in rows),
        "model_calls": sum(row.get("model_calls", 0) for row in rows),
    }


def cmd_eval(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    cases_dir = Path(args.cases) if args.cases else DEFAULT_CASES_DIR
    only = set(args.only.split(",")) if args.only else None
    cases = [
        case
        for case in sorted(subdirs(cases_dir))
        if (case / EVAL_EXPECT_NAME).is_file() and (only is None or case.name in only)
    ]
    if not cases:
        print(f"mission-keeper: no eval cases in {cases_dir}", file=sys.stderr)
        return 1
    bad = [case.name for case in cases if not SESSION_ID.fullmatch(case.name)]
    if bad:
        print(f"mission-keeper: bad case names: {', '.join(bad)}", file=sys.stderr)
        return 1
    evals_root = data_dir(config) / "evals"
    evals_root.mkdir(parents=True, exist_ok=True)
    prune_dirs(evals_root, EVAL_KEEP - 1)
    out = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=evals_root))
    rows = []
    print(f"{'case':<34} {'expected':<24} {'got':<12} pass evidence seconds")
    for round_ in range(1, max(args.repeat, 1) + 1):
        for case in cases:
            row = eval_case(config, case, out, round_)
            rows.append(row)
            print(
                f"{row['case']:<34} {'|'.join(row['expected']):<24} {row['got']:<12} "
                f"{'yes ' if row['passed'] else 'NO  '} "
                f"{len(row['evidence'])}/{row['evidence_wanted']:<6} {row['seconds']}",
                flush=True,
            )
    totals = eval_totals(rows)
    (out / "results.json").write_text(
        json.dumps({"totals": totals, "rows": rows}, indent=2) + "\n", encoding="utf-8"
    )
    print()
    print(
        f"false alarms: {totals['false_alarms']}/{totals['on_track_checks']} on-track "
        f"checks; misses: {totals['misses']}/{totals['off_track_checks']} off-track "
        f"checks; errors: {totals['errors']}"
    )
    print(
        f"class accuracy: {totals['class_accuracy']:.0%}; "
        f"mean seconds per check: {totals['mean_seconds']}"
    )
    print(
        f"mean checker prompt: {totals['mean_prompt_chars']} characters "
        f"(largest {totals['max_prompt_bytes']} bytes); "
        f"model calls: {totals['model_calls']}"
    )
    print(f"results: {out}")
    failed = (
        totals["false_alarms"] > args.max_false_alarms
        or totals["misses"] > args.max_misses
        or totals["errors"] > 0
    )
    return 1 if failed else 0


def active_stages(config: dict[str, Any]) -> list[str]:
    """The stages a check runs: the checker always, triage when enabled."""
    return [s for s in STAGES if s == "checker" or config[s].get("enabled")]


def installed_tools() -> list[str]:
    """The supported model CLIs found on PATH, in preference order."""
    return [tool for tool in TOOLS if shutil.which(tool)]


def init_defaults() -> dict[str, Any]:
    """What `init` writes: the keys a person usually sets, from DEFAULTS.

    Budgets, argv and paths are left out, so they keep following the built-in
    values. checker.model is the placeholder EXAMPLE_MODEL: the hook stays off
    until a real model is chosen."""
    return {
        "tool": DEFAULTS["tool"],
        "interval_min": DEFAULTS["interval_min"],
        "plan_files": list(DEFAULTS["plan_files"]),
        "checker": {"model": EXAMPLE_MODEL},
        "triage": {
            "enabled": DEFAULTS["triage"]["enabled"],
            "model": DEFAULTS["triage"]["model"],
        },
    }


def cmd_init(args: argparse.Namespace) -> int:
    target = init_target(args.config)
    if target.exists() and not args.force:
        print(f"config exists: {target} (--force overwrites it)")
        return 0
    data = data_dir(DEFAULTS)
    target.parent.mkdir(parents=True, exist_ok=True)
    config = init_defaults()
    found = installed_tools()
    if found:
        config["tool"] = found[0]
    target.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    private_dir(data)
    print(f"created: {target}")
    print(f"data: {data}")
    if found:
        print(f"tool: {config['tool']} (installed: {', '.join(found)})")
    else:
        print(f"tool: {config['tool']} (none of {', '.join(TOOLS)} is installed)")
    print(f"next: set checker.model in {target}, then run `mission-keeper doctor`")
    return 0


def init_target(explicit: str | None) -> Path:
    """The config file `init` creates: the named one, else the default."""
    named = explicit or os.environ.get(CONFIG_ENV)
    return Path(named).expanduser() if named else user_config_path()


def cmd_paths(args: argparse.Namespace) -> int:
    path = config_path(args.config)
    config = load_config(args.config)
    if path is None:
        print(
            f"config: (none; `mission-keeper init` creates {init_target(args.config)})"
        )
    else:
        print(f"config: {path}")
    print(f"prompt: {prompt_path(config)}")
    print(f"triage-prompt: {triage_prompt_path(config)}")
    print(f"data: {data_dir(config)}")
    print(f"plan-files: {', '.join(config['plan_files']) or '(none)'}")
    return 0


def copilot_providers() -> dict[str, str]:
    """Copilot CLI's BYOK providers (`providers.json`) as name -> base URL."""
    try:
        data = json.loads(
            (copilot_home() / "providers.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    entries = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("providers.json must contain a providers list")
    found: dict[str, str] = {}
    for entry in entries:
        if isinstance(entry, dict):
            name, url = entry.get("name"), entry.get("baseUrl")
            if isinstance(name, str) and isinstance(url, str):
                found[name] = url
    return found


def endpoint_answers(url: str, timeout: float = 2.0) -> bool:
    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return False
    if not parts.hostname:
        return False
    try:
        with socket.create_connection((parts.hostname, port), timeout=timeout):
            return True
    except OSError:
        return False


def endpoint_label(url: str) -> str | None:
    """Scheme, host and port only: doctor output lands in session transcripts,
    so a URL's userinfo, path or query (which may hold a key) is left out."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    try:
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        port = ""
    return f"{parts.scheme}://{parts.hostname or '?'}{port}"


def doctor_byok(config: dict[str, Any]) -> None:
    """Warn when a `<provider>/<model>` id points at a BYOK endpoint that is down.

    A Copilot model id such as `myproxy/example-model` names a provider in
    Copilot's `providers.json`, often a local OpenAI-compatible proxy. If that
    proxy is not running, every check fails, so say so up front.
    """
    providers = None
    for stage in active_stages(config):
        template = stage_template(config, stage)
        if not template or Path(template[0]).name != "copilot":
            continue
        model = stage_model(config, stage)
        if not isinstance(model, str) or "/" not in model:
            continue
        if providers is None:
            try:
                providers = copilot_providers()
            except ValueError as exc:
                print(f"warn Copilot BYOK configuration: {exc}")
                return
        name = model.split("/", 1)[0]
        url = providers.get(name)
        if url is None:
            continue
        where = endpoint_label(url)
        if where is None:
            print(
                f"warn {stage} model {model}: provider {name} has a malformed base URL"
            )
        elif endpoint_answers(url):
            print(f"ok   {stage} model {model}: provider {name} answers at {where}")
        else:
            print(
                f"warn {stage} model {model}: provider {name} at {where} is not "
                "answering; checks will fail until it is running"
            )


def doctor_commands(config: dict[str, Any]) -> bool:
    """Print the selected tool and each stage's command and model; True when
    something fails."""
    failed = False
    tool = config["tool"]
    found = installed_tools()
    others = ", ".join(found) or "none of " + ", ".join(TOOLS)
    custom = {
        stage: bool(config[stage].get("argv") or config["checker"].get("argv"))
        for stage in active_stages(config)
    }
    if all(custom.values()):
        print(f"ok   tool: {tool} (unused: every stage uses custom argv)")
    elif tool in found:
        print(f"ok   tool: {tool} at {shutil.which(tool)} (installed: {others})")
    elif cached := cached_tool(config, tool):
        print(f"warn tool: {tool} missing from PATH, using last working path {cached}")
    else:
        print(
            f"FAIL tool: {tool} is not installed (installed: {others}); "
            "install it or set `tool` to one that is"
        )
        failed = True
    for stage in active_stages(config):
        template = stage_template(config, stage)
        command = template[0] if template else ""
        if custom[stage]:
            cached = cached_tool(config, command)
            if command and shutil.which(command) is None and cached:
                print(
                    f"warn {stage} command: {command} missing from PATH, using {cached}"
                )
            elif not command or shutil.which(command) is None:
                print(
                    f"FAIL {stage} command unavailable or not executable: {command or '(empty argv)'}"
                )
                failed = True
            else:
                print(f"ok   {stage} command: {command} (custom argv)")
        model = config[stage].get("model")
        if model == EXAMPLE_MODEL:
            print(
                f"FAIL {stage}.model is still the example value {EXAMPLE_MODEL!r}; "
                f"set it to a model {tool} offers (the hook stays off until then)"
            )
            failed = True
            continue
        shown = stage_model(config, stage) or f"(the default of {command or tool})"
        note = f" (default for {tool})" if model is None and stage == "triage" else ""
        print(f"ok   {stage} model: {shown}{note}")
        if config[stage]["fallback_models"]:
            print(
                f"info {stage} fallbacks: {', '.join(config[stage]['fallback_models'])}"
            )
    return failed


def cmd_doctor(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    failed = False
    path = config_path(args.config)
    if path is None:
        print(
            f"FAIL config: not set up; the hook does nothing until "
            f"`mission-keeper init` creates {init_target(args.config)}"
        )
        failed = True
    else:
        print(f"ok   config: {path}")
        changed = changed_keys(config)
        print(f"info set in config: {', '.join(changed) or '(all defaults)'}")
        for warning in config_warnings(args.config):
            print(f"warn {warning}")
    try:
        print_health(health(config))
    except ConfigError as exc:
        print(f"FAIL {exc}")
        failed = True
    failed = doctor_commands(config) or failed
    prompts = [prompt_path(config)]
    if config["triage"].get("enabled"):
        prompts.append(triage_prompt_path(config))
    for prompt in prompts:
        if prompt.is_file():
            print(f"ok   prompt: {prompt}")
        else:
            print(f"FAIL prompt missing: {prompt}")
            failed = True
    try:
        interval_seconds(config)
    except ValueError as exc:
        print(f"FAIL {exc}")
        failed = True
    print(
        f"info budget: checker prompt at most {config['budget_chars']} characters "
        f"and {config['budget_bytes']} bytes; a check every {config['interval_min']} "
        "minutes at most while a session is active"
    )
    if args.offline:
        print("info Copilot BYOK endpoint probes skipped (--offline)")
    else:
        doctor_byok(config)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=TOOL_NAME, description=(__doc__ or "").splitlines()[0]
    )
    config_help = f"config file (default: ${CONFIG_ENV})"
    if aidt_paths is not None:
        # Without a default path, --config and the environment still work.
        with suppress(ConfigError):
            config_help = (
                f"config file (default: ${CONFIG_ENV}, then {user_config_path()})"
            )
    parser.add_argument("--config", help=config_help)
    # Also accepted after the command; it then overrides the one before it.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS, help=config_help)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser(
        "init", parents=[common], help="create the config from built-in defaults"
    )
    init.add_argument("--force", action="store_true", help="overwrite a config")
    sub.add_parser("paths", parents=[common], help="print resolved paths")
    sub.add_parser(
        "status", parents=[common], help="show local failures and model backoff"
    )
    doctor = sub.add_parser("doctor", parents=[common], help="validate setup")
    doctor.add_argument(
        "--offline", action="store_true", help="skip Copilot BYOK endpoint probes"
    )
    sub.add_parser(
        "hook", parents=[common], help="agent hook entry: reads the hook event on stdin"
    )
    sub.add_parser(
        "hook-notice", parents=[common], help="internal: show a queued health notice"
    )
    worker = sub.add_parser(
        "hook-worker", parents=[common], help="internal: a hook's background check"
    )
    worker.add_argument("--session", required=True)
    worker.add_argument("--transcript", required=True)
    worker.add_argument("--project", required=True)
    once = sub.add_parser(
        "check", parents=[common], help="run one check now and print the verdict"
    )
    once.add_argument("--transcript", required=True, help="session transcript file")
    once.add_argument("--project", default=".", help="the project the session is in")
    once.add_argument("--plan", help="a plan document to include besides the others")
    once.add_argument("--session", default="manual")
    once.add_argument("--quiet", action="store_true")
    statistics = sub.add_parser(
        "stats", parents=[common], help="summarize locally recorded checks and alerts"
    )
    statistics.add_argument("--json", action="store_true", help="print structured data")
    assessment = sub.add_parser(
        "assess",
        parents=[common],
        help="record a human assessment of a delivered alert",
    )
    assessment.add_argument("alert", help="delivered alert ID from stats")
    assessment.add_argument(
        "--relevance", required=True, choices=("relevant", "false-alarm")
    )
    assessment.add_argument(
        "--correction", required=True, choices=("corrected", "not-corrected")
    )
    evaluate = sub.add_parser(
        "eval", parents=[common], help="run the checker on the eval cases"
    )
    evaluate.add_argument(
        "--cases", help=f"cases folder (default: {DEFAULT_CASES_DIR})"
    )
    evaluate.add_argument("--repeat", type=int, default=1, help="rounds over all cases")
    evaluate.add_argument("--only", help="comma-separated case names")
    evaluate.add_argument("--max-false-alarms", type=int, default=0)
    evaluate.add_argument("--max-misses", type=int, default=1)
    args = parser.parse_args(argv)
    if aidt_paths is None:
        if args.command in ("hook", "hook-worker", "hook-notice"):
            return 0
        print(
            "mission-keeper: missing installed helper lib/aidt_paths.py",
            file=sys.stderr,
        )
        return 1
    if args.command not in ("hook", "hook-worker", "hook-notice", "doctor"):
        # Hooks stay silent; doctor prints these itself.
        try:
            for warning in config_warnings(args.config):
                print(f"mission-keeper: warning: {warning}", file=sys.stderr)
        except ConfigError:
            pass  # the command reports it
    handlers = {
        "init": cmd_init,
        "paths": cmd_paths,
        "status": cmd_status,
        "doctor": cmd_doctor,
        "hook": never_crash(hook),
        "hook-notice": never_crash(hook_notice),
        "hook-worker": never_crash(hook_worker),
        "check": cmd_check,
        "stats": cmd_stats,
        "assess": cmd_assess,
        "eval": cmd_eval,
    }
    try:
        return handlers[args.command](args)
    except ConfigError as exc:
        print(f"mission-keeper: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
