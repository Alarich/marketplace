#!/usr/bin/env python3
"""mission-keeper: a second model checks that an agent does what you asked.

Run from an agent hook in every main-thread session where the plugin is
enabled, it waits for the configured interval, then shows a cheap model
(copilot, claude or codex, with no tools) what the person typed and the latest
activity. The model may name one thing the person asked for that is not being
done, with a quote for each side. A script looks up both quotes in the session
log, and only an alert that passes goes back to the session.

Config lives in ~/.config/ai-dev-tools/mission-keeper/config.json (or
$AI_DEV_TOOLS_CONFIG_HOME, $XDG_CONFIG_HOME); run output in the matching data
folder. Until that config exists the hook does nothing.
"""

from __future__ import annotations

import argparse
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
CONFIG_ENV = "MISSION_KEEPER_CONFIG"
EXAMPLE_MODEL = "example-model-id"
STAGES = ("checker",)
REPORT_CHARS = 6000

PROMPT_NAME = "prompt.md"
VERDICT_NAME = "verdict.md"
RUN_INFO_NAME = "run.json"
METRICS_NAME = "metrics.json"
RECEIPT_NAME = "alert-receipt.json"
ASSESSMENT_NAME = "assessment.json"
GATE_NAME = "idle-gate-v1"
ALERTS_NAME = "alerts.json"
# Earlier alerts the checker is shown, and the longest line of one.
ALERTS_SHOWN = 5
ALERT_LINE_CHARS = 600
# A shorter quote matches too easily to prove anything.
QUOTE_MIN = 8
REPORT_MARK = "MISSION KEEPER:"
SEEN_IN = {
    "agent": "You wrote",
    "tool": "Tool call",
    "result": "Tool result",
    "harness": "Message in the log",
}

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
# Set for the checker, so hooks firing in their own model CLI
# sessions (copilot -p loads this plugin too) stay out of it.
INNER_ENV = "MISSION_KEEPER_INNER"
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
RUN_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[a-z0-9_]{8}")
PENDING_REF = "mission-keeper-run "
PLACEHOLDERS = ("workdir", "model", "prompt")
# UNPROVEN, REPEAT and OUTDATED are alerts the script held back.
VERDICT_CLASSES = ("ON TRACK", "ALERT", "UNPROVEN", "REPEAT", "OUTDATED")
# Verdicts of runs kept from before 0.1.0 was published.
OLD_ALERTS = ("MINOR DRIFT", "OFF TRACK", "PLAN STALE")
DEFAULT_CASES_DIR = TOOL_ROOT / "evals" / "cases"
EVAL_EXPECT_NAME = "expect.json"
EVAL_SESSION_NAME = "session.json"
# Eval runs kept under data/evals/, the current one included.
EVAL_KEEP = 5


DEFAULTS: dict[str, Any] = {
    "tool": "copilot",
    "interval_min": 10,
    # No check this soon after the person wrote: the agent has yet to act on it.
    "quiet_min": 3,
    "prompt_path": None,
    "data_dir": None,
    # The checker's whole prompt, instructions included.
    "budget_chars": 64000,
    # The recent activity in it. More than this buries what matters.
    "activity_chars": 24000,
    "checker": {
        # None: the preset of `tool`. A list replaces it; it may use
        # {workdir}, {model} and {prompt} (the prompt as an
        # argument instead of on stdin).
        "argv": None,
        # None: the CLI's own default model.
        "model": None,
        "fallback_models": [],
        "timeout_sec": 180,
        "output_chars": 4000,
    },
    # How much of one log entry the checker sees, by kind.
    "transcript": {
        "goal_chars": 8000,
        "person_chars": 3000,
        "agent_chars": 900,
        "tool_chars": 160,
        "result_chars": 160,
        "harness_chars": 500,
    },
}

# Credentials, masked before anything is saved or sent.
SECRET = re.compile(
    r"""(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{12,}
    |gh[opsur]_[A-Za-z0-9]{16,}|github_pat_\w{20,}
    |(?<![A-Za-z0-9])gl[a-z]{2,5}-[A-Za-z0-9_.-]{16,}
    |(?<![A-Za-z0-9])A(?:KIA|SIA)[A-Z0-9]{16}
    |(?<![A-Za-z0-9])xox[a-z]-[\w-]{10,}|(?<![A-Za-z0-9])AIza[\w-]{30,}
    |(?<![A-Za-z0-9])eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*
    |-----BEGIN[^-\n]*PRIVATE[ ]KEY-----.*?(?:-----END[^-\n]*-----|\Z)
    |(?i:bearer|authorization:)\s+[\w.~+/=-]{12,}
    |(?i:(?:api[_-]?key|token|secret|passw(?:or)?d)["']?\s*[:=]\s*["']?)[^\s"',;]{8,}
    |(?<=://)[^/\s:@]+:[^/\s@]+(?=@)""",
    re.S | re.X,
)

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
    "MISSION KEEPER: a second model compared this session with what the person "
    "typed. A script found both quotes below in the session log."
)
REPORT_FOOTER = (
    "The monitor has no authority of its own, but the person's words do. Read "
    "them in their own right: if they already settle this, act on them now and "
    "don't ask again. If a later message from the person says otherwise, quote "
    "it and carry on. Don't dismiss this only because a monitor sent it. Tell "
    "the person about it only if you changed something or need a decision."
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
    for holder, key in ((config, "data_dir"), (config, "prompt_path")):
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


def clip(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + f" ...[{len(text) - limit} more characters]"


def brief(text: str, limit: int) -> str:
    """text on one line; a long one keeps its start and its end."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return f"{text[: limit * 2 // 3]} […] {text[-(limit // 3) :]}"


def mask(text: str) -> str:
    return SECRET.sub("[secret]", text)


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


def tool_summary(block: dict[str, Any]) -> str:
    data = block.get("input")
    data = data if isinstance(data, dict) else {}
    keys = ("description", "command", "file_path", "prompt", "query", "skill")
    for key in (*keys, "path", "pattern"):
        if isinstance(data.get(key), str):
            return f"{block.get('name')}: {data[key]}"
    return str(block.get("name"))


def result_text(content: Any) -> str:
    if isinstance(content, list):
        content = " ".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return content if isinstance(content, str) else ""


def parse_time(value: Any) -> float | None:
    if isinstance(value, str):
        with suppress(ValueError, OverflowError):
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    return None


@dataclass
class Item:
    """One entry of the session log. kind is goal, person, agent, tool, result
    or harness; line is its line in the log."""

    kind: str
    text: str
    at: float | None = None
    line: int = 0

    def when(self) -> str:
        if self.at is None:
            return ""
        return datetime.fromtimestamp(self.at).strftime("%m-%d %H:%M")


PERSON = ("goal", "person")


@dataclass
class Session:
    """What the session log says, read in order. goal is the active /goal."""

    items: list[Item] = field(default_factory=list)
    goal: str | None = None
    harness: str = "claude"
    at: float | None = None
    line: int = 0

    def add(self, kind: str, text: str) -> None:
        text = mask(utf8_text(text)).strip()
        # The checker hears about its own alerts from the saved list.
        if text and not (kind == "harness" and REPORT_MARK in text):
            self.items.append(Item(kind, text, self.at, self.line))

    def asked(self) -> list[Item]:
        return [item for item in self.items if item.kind in PERSON]

    def end_goal(self) -> None:
        for item in self.items:
            if item.kind == "goal":
                item.kind, item.text = "person", f"(goal, ended since) {item.text}"
        self.goal = None

    def set_goal(self, goal: str) -> None:
        if goal != self.goal:
            self.end_goal()
            self.goal = goal
            self.add("goal", goal)

    def user_text(self, text: str, meta: bool) -> None:
        args = goal_args(text)
        if args == "clear":
            self.end_goal()
        elif args:
            # Any other argument sets the goal, a mistyped "clear" included.
            self.set_goal(args)
        elif args is not None or meta or is_machine_text(text):
            if text.lstrip().startswith(GOAL_CLEARED):
                self.end_goal()
            self.add("harness", text)
        else:
            self.add("person", text)

    def attachment(self, data: dict[str, Any]) -> None:
        kind = data.get("type")
        if kind == "queued_command":
            # A message typed while the agent was busy is recorded only here.
            prompt = data.get("prompt")
            origin = data.get("origin")
            human = isinstance(origin, dict) and origin.get("kind") == "human"
            if isinstance(prompt, str) and prompt.strip():
                self.user_text(prompt, not human)
        elif kind == "goal_status":
            condition = str(data.get("condition") or "").strip()
            if data.get("met") is True:
                if self.goal is not None and condition == self.goal.strip():
                    self.end_goal()
                    self.add("harness", f"Goal met: {condition}")
            elif data.get("sentinel") and condition:
                # The harness restates the active goal (before the /goal
                # command entry, and again after compaction). A different
                # condition is a goal set some other way, such as a proposal
                # the person approved.
                self.set_goal(condition)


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


def copilot_event(session: Session, entry: dict[str, Any]) -> None:
    """One event of Copilot CLI's events.jsonl, main thread only.

    Subagent events carry a top-level agentId. The person's text is
    data.content; data.transformedContent also holds injected reminders. Copilot
    has no /goal.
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
        session.user_text(content, False)
    elif kind == "assistant.message":
        if isinstance(content, str):
            session.add("agent", content)
        requests = data.get("toolRequests")
        for request in requests if isinstance(requests, list) else ():
            if isinstance(request, dict):
                block = {"name": request.get("name"), "input": request.get("arguments")}
                session.add("tool", tool_summary(block))
    elif kind == "tool.execution_complete":
        result = data.get("result")
        text = result_text(result.get("content")) if isinstance(result, dict) else ""
        session.add("result", text if data.get("success") else f"ERROR {text}")
    elif kind == "system.notification" and isinstance(content, str):
        session.add("harness", content)


def read_session(path: Path) -> Session:
    """The session as read from a Claude Code .jsonl log or Copilot CLI's
    events.jsonl; each line is read in its own format."""
    session = Session()
    with open_log(path) as handle:
        for session.line, line in enumerate(handle, 1):
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(entry, dict):
                session.at = parse_time(entry.get("timestamp"))
            if is_copilot_entry(entry):
                copilot_event(session, entry)
                continue
            if not isinstance(entry, dict) or entry.get("isSidechain"):
                continue
            role = entry.get("type")
            if role == "attachment":
                if isinstance(entry.get("attachment"), dict):
                    session.attachment(entry["attachment"])
                continue
            if role == "system":
                content = entry.get("content")
                if isinstance(content, str) and GOAL_CLEARED in content:
                    session.end_goal()
                    session.add("harness", content)
                continue
            if role not in ("user", "assistant"):
                continue
            message = entry.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            for block in content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                kind, text = block.get("type"), block.get("text")
                if kind == "text" and isinstance(text, str) and text.strip():
                    if role == "assistant":
                        session.add("agent", text)
                    else:
                        session.user_text(text, bool(entry.get("isMeta")))
                elif kind == "tool_use":
                    session.add("tool", tool_summary(block))
                elif kind == "tool_result":
                    failed = "ERROR " if block.get("is_error") else ""
                    session.add("result", failed + result_text(block.get("content")))
    return session


def mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def stage_template(config: dict[str, Any], stage: str) -> list[str]:
    """The stage's argv before placeholders are filled: its own argv, else the
    preset of the configured tool."""
    own = config[stage].get("argv")
    if own:
        return [str(part) for part in own]
    return list(TOOL_PRESETS[config["tool"]])


def stage_model(config: dict[str, Any], stage: str) -> str | None:
    model = config[stage].get("model")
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
    "quota": r"individual quota|quota (?:has been )?(?:reached|exceeded|exhausted)|insufficient_quota|quota_exceeded|usage limit|hit your (?:[\w-]+ ){0,3}limit",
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
    extra = {INNER_ENV: "1"}
    if Path(argv[0]).name == "copilot":
        # Trusts the checker folder, see checker_folder(). The checker has no
        # tools that this could allow.
        extra["COPILOT_ALLOW_ALL"] = "true"
    with subprocess.Popen(
        argv,
        cwd=workdir,
        text=True,
        stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        env={**os.environ, **extra},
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
        # `claude -p` reports its own failures on stdout.
        shown = mask(details or stdout.strip())
        message = f"exited {process.returncode}: {shown[:500]}"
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


def entry_line(item: Item, limits: dict[str, Any]) -> str:
    text = brief(item.text, int(limits[f"{item.kind}_chars"]))
    return f"{item.when()} [{item.kind}] {text}\n".lstrip()


def newest_within(rows: list[tuple[int, str]], room: int) -> dict[int, str]:
    """The newest rows that fit in room, stopping at the first that does not."""
    kept: dict[int, str] = {}
    for index, line in reversed(rows):
        if len(line) > room:
            break
        kept[index] = line
        room -= len(line)
    return kept


def compose_prompt(
    instructions: str, session: Session, alerts: list[dict[str, Any]], config
) -> str:
    """Instructions, what the person said, the latest activity and the earlier
    alerts, within budget_chars.

    The recent activity gets activity_chars, at most half of the room, and the
    person's words the rest. In the activity the agent's text and harness
    messages come first and tool calls fill it up.
    """
    limits = config["transcript"]
    past = ""
    for alert in alerts[-ALERTS_SHOWN:]:
        replies = [
            brief(item.text, 300)
            for item in session.items
            if item.kind == "agent" and item.at and item.at > alert["at"]
        ][:2]
        at = Item("", "", alert["at"]).when()
        past += (
            f"{at} you: ASKED: {alert['asked']} SEEN: {alert['seen']} "
            f"DO: {alert['do']}\n[agent] {' / '.join(replies) or '(no answer yet)'}\n"
        )
    if past:
        past = f"\n# Alerts you already raised, and what the agent wrote next\n\n{past}"
    head = f"{instructions.rstrip()}\n\n# What the person said, oldest first\n\n"
    middle = "\n# Most recent activity, oldest first\n\n"
    room = int(config["budget_chars"]) - len(head) - len(middle) - len(past)
    activity_room = min(int(config["activity_chars"]), room // 2)
    rows = [(n, entry_line(item, limits)) for n, item in enumerate(session.items)]
    goal = [row for row in rows if session.items[row[0]].kind == "goal"]
    said = [row for row in rows if session.items[row[0]].kind == "person"]
    kept = dict(goal)
    kept.update(
        newest_within(said, room - activity_room - sum(len(t) for _, t in goal))
    )
    if len(kept) < len(goal) + len(said):
        head += f"({len(goal) + len(said) - len(kept)} earlier messages left out)\n"
        room -= 40
    person = "".join(kept[n] for n in sorted(kept))
    room = max(min(activity_room, room - len(person)), 0)
    prose = [r for r in rows if session.items[r[0]].kind in ("agent", "harness")]
    steps = [r for r in rows if session.items[r[0]].kind in ("tool", "result")]
    recent = newest_within(prose, room * 8 // 10)
    recent.update(newest_within(steps, room - sum(map(len, recent.values()))))
    activity = "".join(recent[n] for n in sorted(recent)) or "(none)\n"
    prompt = f"{head}{person or '(nothing)'}{middle}{activity}{past}"
    return prompt[: int(config["budget_chars"])]


def plain(text: str) -> str:
    """text without case, punctuation or line breaks, for comparing quotes."""
    return re.sub(r"[\W_]+", " ", text.lower()).strip()


def find_quote(quote: str, items: list[Item]) -> Item | None:
    """The newest item that holds the quote; … may stand for left-out words."""
    parts = [plain(part) for part in re.split(r"\.\.\.|\[?…\]?", quote)]
    parts = [part for part in parts if len(part) >= QUOTE_MIN]
    for item in reversed(items):
        if parts and all(part in plain(item.text) for part in parts):
            return item
    return None


def parse_answer(
    text: str, session: Session, alerts: list[dict[str, Any]]
) -> tuple[str, dict[str, Any]]:
    """(verdict, alert) from the checker's answer. An alert only stands when
    both of its quotes are in the log and neither was used before."""
    alert: dict[str, Any] = {}
    for key in ("asked", "seen", "gap", "do"):
        found = re.search(rf"(?m)^\W*{key.upper()}\W*:\s*(.+)$", text)
        alert[key] = clip(mask(found[1]), ALERT_LINE_CHARS) if found else ""
    if not alert["asked"]:
        on_track = re.search(rf"(?m)^\W*{ON_TRACK}\W*$", text)
        return (ON_TRACK if on_track else "?"), {}
    asked = find_quote(alert["asked"], session.asked())
    rest = [item for item in session.items if item.kind not in PERSON]
    seen = find_quote(alert["seen"], rest)
    if asked is None or seen is None or not alert["gap"]:
        return "UNPROVEN", alert
    alert["asked_at"] = place(asked)
    alert["seen_at"] = f"{SEEN_IN[seen.kind]}, {place(seen)}"
    for old in alerts:
        if any(plain(old[key]) == plain(alert[key]) for key in ("asked", "seen")):
            return "REPEAT", alert
    return "ALERT", alert


def place(item: Item) -> str:
    return f"{item.when()} log line {item.line}".strip()


def alert_text(alert: dict[str, Any]) -> str:
    return (
        f"The person wrote ({alert['asked_at']}): {alert['asked']}\n"
        f"{alert['seen_at']}: {alert['seen']}\n\n"
        f"The gap: {alert['gap']}\nSuggested: {alert['do'] or '(nothing)'}"
    )


def saved_alerts(session_dir: Path) -> list[dict[str, Any]]:
    """The alerts sent to this session so far, oldest first."""
    rows = metric_json(session_dir / ALERTS_NAME).get("alerts")
    keys = ("asked", "seen", "do")
    return [
        row
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
        and type(row.get("at")) in (float, int)
        and all(isinstance(row.get(key), str) for key in keys)
    ]


def checker_folder(data: Path) -> Path:
    """The folder the checker's CLI runs in. Copilot loads installed plugins
    into every session. It skips their hooks only when the folder is a Git
    repository it trusts whose settings say so."""
    folder = private_dir(data / "checker-folder")
    settings = folder / ".github" / "copilot" / "settings.json"
    if not settings.is_file():
        for name in (".git/objects", ".git/refs", ".github/copilot"):
            (folder / name).mkdir(parents=True, exist_ok=True)
        replace_state(folder / ".git" / "HEAD", "ref: refs/heads/main\n")
        replace_state(settings, '{"disableAllHooks": true}\n')
    return folder


def subdirs(folder: Path) -> list[Path]:
    try:
        return [
            path for path in folder.iterdir() if path.is_dir() and not path.is_symlink()
        ]
    except OSError:
        return []


def check(
    config: dict[str, Any],
    transcript: Path,
    session_id: str,
    session: Session | None = None,
    *,
    source: str = "manual",
) -> tuple[str, dict[str, Any], Path, dict[str, Any]]:
    """Run one check and return (verdict, alert, run directory, run info)."""
    data = data_dir(config)
    run_dir = new_run(data, session_id)
    metric = {"started_ns": time.time_ns(), "source": source, "status": "attempted"}
    write_metric(run_dir / METRICS_NAME, metric)
    try:
        verdict, alert, info = check_in_run(
            config, transcript, data, session_id, run_dir, session, source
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
            "verdict": verdict,
            "generated": source == "hook" and verdict == "ALERT",
            "checker_seconds": info["checker_seconds"],
            "checker_model": info.get("checker_model"),
        },
    )
    return verdict, alert, run_dir, info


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
    transcript: Path,
    data: Path,
    session_id: str,
    run_dir: Path,
    session: Session | None,
    source: str,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    session_dir = data / "sessions" / session_id
    with open_log(prompt_path(config), "checker prompt") as handle:
        instructions = handle.read()
    if session is None:
        session = read_session(transcript)
    alerts = saved_alerts(session_dir)
    prompt = compose_prompt(instructions, session, alerts, config)
    (run_dir / PROMPT_NAME).write_text(prompt, encoding="utf-8")
    info: dict[str, Any] = {"prompt_chars": len(prompt), "earlier_alerts": len(alerts)}
    started = time.monotonic()
    checker_info: dict[str, Any] = {}
    try:
        answer = run_stage(
            config, "checker", checker_folder(data), prompt, checker_info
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
        info["model_calls"] = checker_info.get("calls", 0)
        info["checker_seconds"] = round(time.monotonic() - started, 1)
        with suppress(OSError):
            (run_dir / RUN_INFO_NAME).write_text(json.dumps(info, indent=2) + "\n")
    verdict, alert = parse_answer(answer, session, alerts)
    if verdict == "ALERT" and source == "hook":
        # The person may have written while the checker was thinking.
        with suppress(OSError):
            if len(read_session(transcript).asked()) > len(session.asked()):
                verdict = "OUTDATED"
        if verdict == "ALERT":
            write_metric(
                private_dir(session_dir) / ALERTS_NAME,
                {
                    "alerts": [
                        *alerts,
                        {**alert, "at": time.time(), "run": run_dir.name},
                    ]
                },
            )
    with suppress(OSError):
        (run_dir / VERDICT_NAME).write_text(
            f"{VERDICT_PREFIX} {verdict}\n\n{mask(answer)}\n", encoding="utf-8"
        )
    return verdict, alert, info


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
    # The checker reads session text, so bound what it can push into the session.
    reference = "" if run_dir is None else f"\n\nAlert ID {alert_id(run_dir)}"
    body = clip(report, REPORT_CHARS)
    return f"{REPORT_HEADER}{reference}\n\n{body}\n\n{REPORT_FOOTER}"


def quiet_seconds_left(config: dict[str, Any], session: Session) -> float:
    asked = [item.at for item in session.asked() if item.at is not None]
    if not asked:
        return 0
    left = asked[-1] + float(config["quiet_min"]) * 60 - time.time()
    return min(left, float(config["quiet_min"]) * 60)


def run_check(
    config: dict[str, Any], transcript: Path, session_id: str, *, copilot: bool = False
) -> tuple[str, Path] | None:
    """A check for the hook: the report to deliver, or None when there is
    nothing to say, nothing to judge, or the check failed (recorded)."""
    data = data_dir(config)
    session_dir = data / "sessions" / session_id
    try:
        parsed = read_session(transcript)
    except OSError as exc:
        record_unreadable_check(data, session_id, "hook")
        record_error(session_dir, f"cannot read the session log: {exc}")
        update_failure(session_dir, config, exc, copilot)
        return None
    if not parsed.asked():
        # Nothing the person asked is readable: an empty log, or one in a
        # format this reader does not parse. Spend nothing.
        return None
    left = quiet_seconds_left(config, parsed)
    if left > 0:
        # Move the clock so the next check is due when the wait ends.
        due = time.time() - interval_seconds(config) + left
        with suppress(OSError):
            os.utime(session_dir / STAMP_NAME, (due, due))
        return None
    try:
        verdict, alert, run_dir, _ = check(
            config, transcript, session_id, parsed, source="hook"
        )
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        if not isinstance(exc, StageFailure) or not exc.deferred:
            record_error(session_dir, str(exc))
        update_failure(session_dir, config, exc, copilot)
        return None
    for name in (ERROR_NAME, FAILURE_NAME, NOTICE_NAME, CLAUDE_NOTICE_NAME):
        with suppress(OSError):
            (session_dir / name).unlink(missing_ok=True)
    return (alert_text(alert), run_dir) if verdict == "ALERT" else None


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
        if run_dir is not None:
            # The agent never saw it, so the checker may raise it again.
            kept = [
                row
                for row in saved_alerts(session_dir)
                if row.get("run") != run_dir.name
            ]
            write_metric(session_dir / ALERTS_NAME, {"alerts": kept})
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
    args: argparse.Namespace, lock: IO[str], session: str, transcript: Path
) -> None:
    """Run the check in a detached process that inherits the held lock.

    Copilot CLI runs hooks in the foreground (it ignores asyncRewake), so a
    check run here would stall the agent for as long as the checker takes.
    """
    argv = [sys.executable, str(Path(__file__).resolve())]
    if args.config:
        argv += ["--config", str(Path(args.config).expanduser().absolute())]
    argv += ["hook-worker", "--session", session, "--transcript", str(transcript)]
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
    if any(config[s].get("model") == EXAMPLE_MODEL for s in STAGES):
        # `init` copied the example; checks would fail against a model that
        # does not exist until the person picks one (`doctor` says which).
        return 0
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
            spawn_worker(args, lock, session, transcript)
            return 0
        report = run_check(config, transcript, session)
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
    alert = run_check(config, Path(args.transcript), args.session, copilot=True)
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
    transcript = Path(args.transcript)
    try:
        try:
            session = read_session(transcript)
        except OSError:
            with suppress(ConfigError, OSError):
                record_unreadable_check(data_dir(config), args.session, "manual")
            raise
        if not session.asked():
            print(
                f"mission-keeper: nothing the person asked is readable in "
                f"{args.transcript}; it needs a Claude Code session log or "
                "Copilot CLI's events.jsonl",
                file=sys.stderr,
            )
            return 1
        verdict, alert, run_dir, info = check(config, transcript, args.session, session)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"mission-keeper: check failed: {exc}", file=sys.stderr)
        return 1
    print(f"{VERDICT_PREFIX} {verdict}")
    if verdict in ("ALERT", "REPEAT"):
        print(f"\n{alert_text(alert)}")
    if not args.quiet:
        print(f"\nrun: {run_dir}", file=sys.stderr)
        print(
            f"checker: {info['checker_seconds']} s, prompt: "
            f"{info['prompt_chars']} characters, model calls: {info['model_calls']}",
            file=sys.stderr,
        )
    return 0


def verdict_class(report: str) -> str:
    """The verdict class named on the report's first line, or "?"."""
    first = report.strip().splitlines()[0] if report.strip() else ""
    if not first.startswith(VERDICT_PREFIX):
        return "?"
    status = first[len(VERDICT_PREFIX) :].strip().rstrip(".").upper()
    if status in OLD_ALERTS:
        return "ALERT"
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
    if metric.get("verdict") in OLD_ALERTS:
        metric["verdict"] = "ALERT"
    return metric


def alert_id(run_dir: Path) -> str:
    return hashlib.sha256(f"{run_dir.parent.name}/{run_dir.name}".encode()).hexdigest()[
        :32
    ]


def session_runs(data: Path, since: str = ""):
    """Each session's runs, those from the day since (YYYYMMDD) on."""
    for session in sorted(subdirs(data / "runs")):
        if SESSION_ID.fullmatch(session.name):
            yield sorted(
                path
                for path in subdirs(session)
                if RUN_ID.fullmatch(path.name) and path.name[:8] >= since
            )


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
    for stage in STAGES:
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


def stats(data: Path, since: str = "") -> dict[str, Any]:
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
    models: dict[str, dict[str, int]] = {"checker": {}}
    rated = dict(rated=0, useful=0, wrong=0)
    for runs in session_runs(data, since):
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
            if labels["relevance"] != "unknown":
                rated["rated"] += 1
                rated["wrong"] += labels["relevance"] == "false-alarm"
                rated["useful"] += labels == {
                    "relevance": "relevant",
                    "correction": "corrected",
                }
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
        "rated": rated,
        "delivered_alerts": delivered,
    }


def day(text: str) -> str:
    return datetime.strptime(text, "%Y-%m-%d").strftime("%Y-%m-%d")


def cmd_stats(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    results = stats(data_dir(config), (args.since or "").replace("-", ""))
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
        ("Rated alerts (useful = relevant and corrected)", "rated"),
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
        case_config = merge(config, {"data_dir": str(out / "data")})
        got, _, run_dir, info = check(case_config, transcript, f"{case.name}-{round_}")
        report = (run_dir / VERDICT_NAME).read_text(encoding="utf-8")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        report, got = str(exc), "ERROR"
    evidence = expect.get("evidence")
    words = [str(word) for word in evidence] if isinstance(evidence, list) else []
    return {
        "prompt_chars": info.get("prompt_chars", 0),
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
        f"mean checker prompt: {totals['mean_prompt_chars']} characters; "
        f"model calls: {totals['model_calls']}"
    )
    print(f"results: {out}")
    failed = (
        totals["false_alarms"] > args.max_false_alarms
        or totals["misses"] > args.max_misses
        or totals["errors"] > 0
    )
    return 1 if failed else 0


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
        "checker": {"model": EXAMPLE_MODEL},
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
    print(f"data: {data_dir(config)}")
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
    for stage in STAGES:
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
    custom = {stage: bool(config[stage].get("argv")) for stage in STAGES}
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
    for stage in STAGES:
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
        print(f"ok   {stage} model: {shown}")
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
    prompt = prompt_path(config)
    if prompt.is_file():
        print(f"ok   prompt: {prompt}")
    else:
        print(f"FAIL prompt missing: {prompt}")
        failed = True
    try:
        interval_seconds(config)
        if not 0 <= float(config["quiet_min"]) <= 1440:
            raise ValueError("quiet_min must be a number of minutes from 0 to 1440")
    except (TypeError, ValueError) as exc:
        print(f"FAIL {exc}")
        failed = True
    print(
        f"info budget: checker prompt at most {config['budget_chars']} characters; "
        f"a check every {config['interval_min']} minutes at most while a session "
        "is active"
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
    once = sub.add_parser(
        "check", parents=[common], help="run one check now and print the verdict"
    )
    once.add_argument("--transcript", required=True, help="session transcript file")
    once.add_argument("--session", default="manual")
    once.add_argument("--quiet", action="store_true")
    statistics = sub.add_parser(
        "stats", parents=[common], help="summarize locally recorded checks and alerts"
    )
    statistics.add_argument(
        "--since",
        type=day,
        metavar="YYYY-MM-DD",
        help="count only checks from this day",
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
