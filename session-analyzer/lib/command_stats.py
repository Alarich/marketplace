"""Which commands agents run, how long they take, and why they fail or are refused.

Keeps names only: a program and its subcommand, never arguments, output or paths.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from statistics import median
from typing import Collection, Iterable, Iterator, NamedTuple, Sequence

OK, FAILED, TIMEOUT = "ok", "failed", "timeout"
REFUSED, CANCELLED, BACKGROUND, UNKNOWN = (
    "refused",
    "cancelled",
    "background",
    "unknown",
)
# Another command of a chain: it counts as used, without a time or outcome of its own.
PART = "part"
# A longer wait is a computer that was asleep, or a person who was away.
MAX_SECONDS = 2 * 60 * 60
MAX_TEXT = 20_000

HEREDOC = re.compile(
    r"<<-?\s*(?P<q>['\"]?)(?P<tag>[A-Za-z_]\w*)(?P=q)(?P<rest>[^\n]*)\n"
    r"(?:.*?\n)??[ \t]*(?P=tag)[ \t]*(?=\n|$)",
    re.S,
)
TOKEN = re.compile(
    r"(?P<op>\d*[<>]+&?\d*|&&|\|\|?|[;&()\n])"
    r"|(?P<comment>(?<!\S)#[^\n]*)"
    r"|(?P<word>(?:[^\s;&|()<>\"'\\]|\\[\s\S]|\"(?:\\[\s\S]|[^\"\\])*\"|'[^']*')+)"
)
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
SAFE_NAME = re.compile(r"[A-Za-z0-9_.+:@-]{1,40}(?:/[A-Za-z0-9_.+:@-]{1,40})?")
SECRET_LIKE = re.compile(r"(?=[^/]*\d)(?=[^/]*[A-Za-z])[A-Za-z0-9_]{20,}")
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time"}
NOT_COMMANDS = {"for", "case", "select", "function", "fi", "done", "esac", "}", "in"}
# Programs that run another command, with their options that take a value.
WRAPPERS = {
    "builtin": set(),
    "command": set(),
    "env": {"-u", "-C"},
    "exec": {"-a"},
    "nice": {"-n"},
    "nohup": set(),
    "setsid": set(),
    "stdbuf": set(),
    "sudo": {"-u", "-g", "-C"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "xargs": {"-n", "-P", "-I", "-L", "-d", "-s", "-a"},
}
# Shell plumbing, which says nothing unless it is all there is.
PLUMBING = {"(variable)", ".", ":", "cd", "echo", "exit", "export", "false", "local",
            "popd", "printf", "pushd", "pwd", "read", "return", "set", "shift", "source",
            "test", "trap", "true", "unset", "wait"}  # fmt: skip
SHELLS = {"bash", "dash", "sh", "zsh"}
# Their first operand is a script or module, which says more than the interpreter.
INTERPRETERS = {
    "bun",
    "deno",
    "node",
    "perl",
    "php",
    "python",
    "python3",
    "ruby",
    "tsx",
}
SUBCOMMANDS = {
    "apt", "apt-get", "aws", "brew", "cargo", "claude", "codex", "composer", "copilot",
    "docker", "docker-compose", "dotnet", "gh", "git", "glab", "go", "gradle", "helm",
    "jira", "just", "kubectl", "make", "mvn", "npm", "npx", "openspec", "pip", "pip3",
    "pipx", "pnpm", "pulumi", "rclone", "restic", "rustup", "systemctl", "terraform",
    "tmux", "uv", "uvx", "yarn",
}  # fmt: skip
# The word after these is needed to tell what runs.
NESTED = {
    ("docker", "compose"), ("npm", "run"), ("pnpm", "run"), ("yarn", "run"),
    ("uv", "run"), ("bun", "run"), ("pnpm", "exec"), ("npm", "exec"),
}  # fmt: skip
NESTED_ALL = {"gh", "glab", "aws"}
# Options that take a value before the subcommand.
VALUE_OPTIONS = {
    "-C", "-R", "-c", "-f", "-n", "-p", "--context", "--dir", "--file", "--git-dir",
    "--manifest-path", "--namespace", "--package", "--prefix", "--profile", "--project",
    "--python", "--repo", "--with", "--work-tree", "--workspace",
}  # fmt: skip
# Exit status 1 answers a question here instead of reporting a problem.
STATUS_ONE_IS_OK = {"cmp", "diff", "egrep", "git diff", "git grep", "grep",
                    "pgrep", "rg", "test", "which"}  # fmt: skip


FOLLOW = re.compile(r"-[a-zA-Z]*[fF]|--follow(=\w+)?")
# These only wait for something else.
WAITING = {"sleep", "tail -f"}


# Commands and tools that leave files alone. Any other call between a failure and
# the same call again may have changed the outcome, so that is no blind repeat.
READING = {
    "(variable)", "[", "awk", "cat", "cd", "cut", "date", "diff", "du", "echo", "find",
    "git diff", "git log", "git show", "git status", "grep", "head", "jq", "ls", "ps",
    "pwd", "rg", "sed", "sleep", "sort", "stat", "tail", "tail -f", "test", "tr",
    "uniq", "wc",
}  # fmt: skip
READING_TOOLS = {
    "bashoutput", "glob", "grep", "ls", "read", "taskoutput", "view", "view_image",
    "wait", "write_stdin",
}  # fmt: skip
WRITES = re.compile(
    r"\bsed\s+(-\S+\s+)*(-[a-zA-Z]*i|--in-place)|(?<![0-9&>])>(?!\s*/dev/null|&)"
)


def _may_change(tool: str, names: tuple[str, ...], text: str) -> bool:
    if not names:
        return tool.lower() not in READING_TOOLS
    return not READING.issuperset(names) or bool(WRITES.search(text))


def _word(token: str) -> str:
    return re.sub(r"\\(.)", r"\1", token.replace('"', "").replace("'", ""))


def _segments(text: str) -> Iterator[list[str]]:
    words: list[str] = []
    skip_target = False
    for match in TOKEN.finditer(text):
        if match["comment"]:
            continue
        operator = match["op"]
        if operator is None:
            if not skip_target:
                words.append(match["word"])
            skip_target = False
        elif operator.strip("0123456789&") in ("<", ">", ">>", "<>", "<<", "<<<"):
            skip_target = not operator[-1].isdigit()
        else:
            yield words
            words, skip_target = [], False
    yield words


def _name(token: str) -> str:
    """A program or script name without its folders; a relative one keeps its last."""
    word = _word(token)
    if word in ("[", "[["):
        return "test"
    if word in (".", ":"):
        return word
    if word.startswith("$") and "/" not in word:
        return "(variable)"
    parts = [part for part in word.split("/") if part not in ("", ".", "..")]
    absolute = word.startswith(("/", "~", "$"))
    name = "/".join(parts[-1:] if absolute else parts[-2:])
    if not SAFE_NAME.fullmatch(name) or SECRET_LIKE.search(name):
        return "(other)"
    return name


def _operands(
    words: list[str], value_options: Collection[str] = VALUE_OPTIONS
) -> list[str]:
    """The words from the first that is neither an option nor an option's value."""
    index = 0
    while index < len(words) and words[index].startswith("-"):
        index += 2 if words[index] in value_options else 1
    return words[index:]


def _subcommand(words: list[str]) -> tuple[str, list[str]]:
    rest = _operands(words)
    if rest and re.fullmatch(r"[a-z][a-z0-9:._-]{0,30}", rest[0]):
        if not SECRET_LIKE.search(rest[0]):
            return rest[0], rest[1:]
    return "", []


def _describe(words: list[str], depth: int) -> list[str]:
    while words and (ASSIGNMENT.match(words[0]) or words[0] in KEYWORDS):
        words = words[1:]
    if not words or words[0] in NOT_COMMANDS:
        return []
    name, rest = _name(words[0]), words[1:]
    if name.startswith("-"):  # an option after an unescaped bracket
        return []
    if name in WRAPPERS and rest:
        inner = _operands(rest, WRAPPERS[name])
        if name == "timeout":
            inner = inner[1:]
        return _describe(inner, depth) or [name]
    if name in SHELLS or name in INTERPRETERS:
        for index, word in enumerate(rest):
            if name in SHELLS and re.fullmatch(r"-[a-z]*c", word):
                script = rest[index + 1] if index + 1 < len(rest) else ""
                if depth < 3 and len(script) > 1 and script[0] in "'\"":
                    return command_names(script[1:-1], depth + 1) or [name]
                return [name]
            if word == "-m" and index + 1 < len(rest):
                return [f"{name} -m {_name(rest[index + 1])}"]
            if word in ("-", "-c", "-e", "-p", "--eval"):
                return [f"{name} (inline)"]
            if word == "run" and name in ("bun", "deno"):
                continue
            if not word.startswith("-"):
                return [f"{name} {_name(word)}"]
        return [f"{name} (inline)" if name in INTERPRETERS and not rest else name]
    if name in SUBCOMMANDS:
        first, after = _subcommand(rest)
        if not first:
            return [name]
        if (name, first) in NESTED or name in NESTED_ALL:
            if (name, first) in (("uv", "run"), ("npm", "exec"), ("pnpm", "exec")):
                inner = _describe(_operands(after), depth)
                return [f"{name} {first} {inner[0]}"] if inner else [f"{name} {first}"]
            second, _ = _subcommand(after)
            if second:
                return [f"{name} {first} {second}"]
        return [f"{name} {first}"]
    if name == "tail" and any(FOLLOW.fullmatch(word) for word in rest):
        return ["tail -f"]
    return [name]


def command_names(text: str, depth: int = 0) -> list[str]:
    """The commands in a shell line, each as a program and its subcommand."""
    names: list[str] = []
    script = HEREDOC.sub(lambda m: f" {m['rest']}\n", text[:MAX_TEXT])
    # What follows an unclosed here-document is its text, not commands.
    script = re.split(r"<<-?\s*['\"]?[A-Za-z_]\w*['\"]?", script)[0]
    for words in _segments(script):
        for name in _describe(words, depth):
            if name not in names:
                names.append(name)
    return [name for name in names if name not in PLUMBING] or names[:1]


# In a Codex script a command is an argument named cmd, perhaps after a stored
# prefix, or it is given to a stored helper: eval(load("run"))(`git status`).
CODE_MODE_COMMAND = re.compile(
    r"(?:\bcmd[\"']?\s*:\s*(?:load\([^()]*\)\s*\+\s*)?"
    r"|\beval\(\s*load\([^()]*\)\s*\)\s*\(\s*)"
    r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)",
    re.S,
)
CODE_MODE_TOOL = re.compile(r"\btools\.(\w+)\s*\(")


def codex_command(name: object, arguments: object) -> tuple[str, str | None]:
    """The tool and shell text of a Codex call, also from inside its scripts."""
    raw = arguments if isinstance(arguments, str) else ""
    if name == "exec":
        found = []
        for literal in CODE_MODE_COMMAND.findall(raw):
            try:
                found.append(
                    json.loads(literal) if literal[0] == '"' else literal[1:-1]
                )
            except ValueError:
                found.append(literal[1:-1])
        if found:
            return "Bash", "\n".join(found)
        tool = CODE_MODE_TOOL.search(raw)
        return (tool[1] if tool else "exec"), None
    try:
        fields = json.loads(raw)
    except (ValueError, RecursionError):
        fields = None
    if isinstance(fields, dict):
        command = fields.get("cmd") or fields.get("command")
        if isinstance(command, list):
            words = [word for word in command if isinstance(word, str)]
            command = words[-1] if len(words) == 3 else " ".join(words)
        if isinstance(command, str):
            return "Bash", command
    return str(name or "unknown"), None


CODEX_CODE = re.compile(r'exit_code\\?":\s*(-?\d+)')
CODEX_WALL = re.compile(r"Wall time:? ([\d.]+) seconds")
CODEX_RUNNING = re.compile(
    r"Script running with cell ID|Process running with session ID"
)


def codex_result(text: str, failed: bool) -> dict:
    """The outcome of a Codex call; a script reports its commands' exit codes inside."""
    head = text[:400]
    # A header with the exit code is right; codes below it can be printed text.
    header = failed and EXIT_CODE.search(head)
    codes = [] if header else [int(code) for code in CODEX_CODE.findall(text)]
    wrong = next((code for code in codes if code), None)
    wall = CODEX_WALL.search(head)
    return {
        "text": text,
        "failed": failed or wrong is not None,
        "code": wrong,
        "seconds": float(wall[1]) if wall else None,
        "background": bool(CODEX_RUNNING.search(head)),
    }


CANCELLATIONS = (
    "This call has not run, because a message",
    "Cancelled: parallel tool call",
    "Sibling tool call errored",
    "aborted before dispatch",
    "aborted by user",
)
REFUSALS = (
    (re.compile(r"The user doesn't want to |Permission for this tool use was denied"), "you said no"),
    (re.compile(r"gave no verdict|did not run yet\. The server-side auto mode|auto mode cannot determine"), "auto mode had no answer"),
    (re.compile(r"denied by the Claude Code auto mode classifier|Permission for this action "), "auto mode"),
    (re.compile(r"Permission for this command .{0,40}built-in"), "Claude Code safety check"),
    (re.compile(r"Blocked: (?:standalone )?sleep"), "Claude Code: sleep"),
    (re.compile(r"(?:agent|session) is isolated in the worktree"), "outside its worktree"),
    (re.compile(r"Auto-denied:|requires? approval|needs approval|no interactive user response|can't be checked before it runs|count as wildcard"), "needed approval"),
    (re.compile(r"Permission to (?:use|run) |Permission for this command |denied by your permission setting"), "permission rule"),
    (re.compile(r"Sandbox\(Denied|rejected by user approval settings"), "sandbox"),
)  # fmt: skip
# Codex reports a hook denial directly or in a failed script's error header.
# Pi records only the extension's reason, so match known guards explicitly.
HOOK_BLOCK = re.compile(
    r"(?:Script failed\n(?:Wall time:? [\d.]+ seconds\n)?Output:\n\n?Script error:\n)?"
    r"Command blocked by PreToolUse hook:"
    r"|Blocked: this command only waits out a clock\."
    r'|Guard "[^"\n]+" blocked transition:'
)
HOOK = re.compile(
    r"(?:PreToolUse|PostToolUse):[^\n]{0,60}?hook error:\s*(?:\[[^\]]*\]:\s*)?"
)
HOOK_RULE = re.compile(
    r"Do not (?:use|invoke) ((?:\$\(\))?[^.;,(\n'\"/]{0,40}?)(?= in | with | for | to |[.;,(\n'\"/]|$)"
)


def refusal(text: str) -> str | None:
    """Who or what refused a call, or None when it was allowed to run."""
    head = text.lstrip().replace("<tool_use_error>", "", 1)[:400]
    if HOOK_BLOCK.match(head):
        return "hook"
    hook = HOOK.match(head)
    if hook:
        head = head[hook.end() :]
    rule = HOOK_RULE.match(head)
    if rule:
        return f"hook: no {rule[1].strip()}"
    if hook or head.startswith(
        ("PreToolUse:", "PostToolUse:", "Hook PreToolUse", "Do not ")
    ):
        return "hook"
    # The first line only: a command's own output can mention permissions.
    first = head.split("\n", 1)[0]
    if first.startswith("Exit code"):
        return None
    return next((why for pattern, why in REFUSALS if pattern.search(first)), None)


EXIT_CODE = re.compile(
    r"(?:Exit code:?|Process exited with code|exited with exit code) (-?\d+)"
)
TIMED_OUT = re.compile(
    r"(?:Command )?timed out after|Timeout (?:of|after) \d|TimeoutError", re.I
)
FAILURES = (
    (re.compile(r"File has not been read yet"), "file not read first"),
    (re.compile(r"File has been modified since read|unexpectedly modified"), "file changed since it was read"),
    (re.compile(r"String to replace not found|Failed to find expected lines|apply_patch verification failed"), "text to replace not found"),
    (re.compile(r"matches of the string to replace|Multiple matches found"), "text to replace not unique"),
    (re.compile(r"InputValidationError|validation errors? for|Invalid arguments|does not match required schema|failed to parse function arguments"), "wrong tool arguments"),
    (re.compile(r"No such tool available|Unknown skill|Skill not found|Agent not found"), "unknown tool or skill"),
    (re.compile(r"exceeds maximum allowed|File too large|cannot read binary"), "file too large or binary"),
    (re.compile(r"EISDIR|Is a directory"), "path is a folder"),
    (re.compile(r"command not found|: not found\b|is not recognized as"), "command not found"),
    (re.compile(r"syntax error|unexpected EOF|unexpected token|SyntaxError|parse error"), "syntax error"),
    (re.compile(r"No such file or directory|does not exist|cannot find the (?:file|path)|FileNotFoundError|ENOENT"), "file not found"),
    (re.compile(r"Permission denied|EACCES|Operation not permitted"), "no permission on file"),
    (re.compile(r"unrecognized arguments|unknown (?:option|flag|command|shorthand)|invalid option|unexpected argument", re.I), "wrong option"),
    (re.compile(r"No module named|Cannot find module|ModuleNotFoundError"), "missing module"),
    (re.compile(r"Could not resolve host|Connection (?:refused|reset|timed out)|Unable to connect|ECONNREFUSED|HTTP [45]\d\d|status code [45N]"), "network or server"),
    (re.compile(r"rate limit|quota", re.I), "rate limit"),
    (re.compile(r"\b[1-9]\d* (?:failed|failing|failures?)\b|^FAILED|\bFAIL\b|AssertionError", re.M), "tests or checks failed"),
    (re.compile(r"\berror(?:\[\w+\]|:| CS\d| TS\d)", re.I), "error reported"),
    (re.compile(r"Traceback \(most recent call last\)"), "Python error"),
)  # fmt: skip


def outcome_of(
    text: str, failed: bool, code: int | None = None, names: Iterable[str] = ()
) -> tuple[str, str]:
    """Outcome and reason of a finished call."""
    if not failed:
        return OK, ""
    head = text.lstrip().replace("<tool_use_error>", "", 1)
    if head.startswith(CANCELLATIONS):
        return CANCELLED, ""
    refused = refusal(text)
    if refused:
        return REFUSED, refused
    if code is None:
        match = EXIT_CODE.search(text[:400])
        code = int(match[1]) if match else None
    sample = text[:3000] + "\n" + text[-3000:]
    names = list(names)
    if code in (124, 137, 143) or TIMED_OUT.search(text[:300] + "\n" + text[-300:]):
        # A wait that reaches its limit did what it was for: nothing failed.
        if WAITING.intersection(names) and READING.issuperset(names):
            return OK, ""
        return TIMEOUT, "timed out or stopped"
    if code == 1 and names and names[-1] in STATUS_ONE_IS_OK:
        return OK, ""
    for pattern, reason in FAILURES:
        if pattern.search(sample):
            return FAILED, reason
    return FAILED, "failed without a reason" if code is None else f"exit code {code}"


GENERIC_FOLDERS = {"code", "dev", "git", "Documents", "home", "projects", "repos", "src",
                   "work", "workspace"}  # fmt: skip


def folder_label(cwd: str | None) -> str:
    """The project folder of a working directory: its name, never the path."""
    if not cwd:
        return "(unknown)"
    path = re.sub(r"^[A-Za-z]:", "", cwd.replace("\\", "/"))
    path = re.sub(r"^/mnt/[a-z](?=/)", "", path)
    worktree = re.search(r"/(?:\.claude/)?worktrees/([^/]+)", path)
    if worktree and "/.claude/worktrees/" in path:
        path = path.split("/.claude/worktrees/")[0]
    elif worktree:
        return _label(worktree[1])
    home = re.match(r"/(?:home|Users)/[^/]+(?:/|$)|/root(?:/|$)", path)
    parts = PurePosixPath(path[home.end() :] if home else path.lstrip("/")).parts
    if not parts:
        return "(home)" if home else "(root)"
    named = [part for part in parts if part not in GENERIC_FOLDERS]
    return _label(named[0] if named else parts[-1])


def _label(name: str) -> str:
    return name if SAFE_NAME.fullmatch(name) and "/" not in name else "(other)"


def session_label(session: str) -> str:
    """A short part of a session id that finds its log. Codex ids start with a date."""
    return session[-8:] if session.startswith("rollout-") else session[:8]


def tool_name(value: object) -> str:
    name = str(value or "unknown")
    return name if re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", name) else "(other)"


class RunRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    kind: str  # "command" or "tool"
    name: str
    outcome: str
    reason: str
    runs: int
    retries: int
    seconds: str  # JSON list, one entry per timed run


@dataclass
class _Open:
    where: tuple[str, str, str, str]
    tool: str
    names: tuple[str, ...]
    text: int
    started: datetime | None
    session: str
    changes: int
    stream: object
    begun: int
    command: str
    file: str


@dataclass
class CommandLog:
    """Collects the calls of one harness, then names and groups them."""

    _open: dict[object, _Open] = field(default_factory=dict)
    _runs: list[tuple] = field(default_factory=list)
    # Failed calls, with how many calls that may change things had come by then.
    _failed: dict[tuple[str, int], int] = field(default_factory=dict)
    _changes: Counter = field(default_factory=Counter)
    _names: dict[str, tuple[str, ...]] = field(default_factory=dict)
    _clock: int = 0  # counts every start and end

    def start(
        self,
        key: object,
        *,
        host: str,
        harness: str,
        session: str,
        day: str,
        cwd: str | None,
        tool: object,
        command: object = None,
        started: datetime | None = None,
        stream: object = None,
        file: object = None,
        differs: bool = False,
    ) -> None:
        """`stream` tells apart agents that share a session; `file` is what a tool reads.

        `differs` when the call can end differently than the same command before: it
        also edits a file, or runs with other permissions.
        """
        name = tool_name(tool)
        names: tuple[str, ...] = ()
        text = command if isinstance(command, str) else ""
        if text:
            known = self._names.get(text)
            if known is None:
                known = tuple(command_names(text)) or ("(other)",)
                self._names[text] = known
            names = known
        self._changes[session] += differs
        self._open[key] = _Open(
            (day, host, harness, folder_label(cwd)),
            name,
            names,
            hash(text),
            started,
            session,
            self._changes[session],
            session if stream is None else stream,
            self._clock,
            text,
            file if isinstance(file, str) else "",
        )
        self._clock += 1
        self._changes[session] += _may_change(name, names, text)

    def finish(
        self,
        key: object,
        *,
        text: str = "",
        failed: bool = False,
        code: int | None = None,
        ended: datetime | None = None,
        seconds: float | None = None,
        background: bool = False,
        refused: bool = False,
    ) -> None:
        call = self._open.pop(key, None)
        if call is None:
            return
        self._clock += 1
        outcome, reason = outcome_of(text, failed, code, call.names)
        if refused and outcome != REFUSED:
            outcome, reason = REFUSED, "permission rule"
        if background and outcome == OK:
            outcome = BACKGROUND
        if seconds is None and ended and call.started:
            seconds = (ended - call.started).total_seconds()
        if (
            not call.names
            or outcome in (REFUSED, CANCELLED, BACKGROUND)
            or seconds is None
            or not 0 <= seconds <= MAX_SECONDS
        ):
            seconds = None
        retry = 0
        if call.names:
            same = (call.session, call.text)
            bad = outcome in (FAILED, TIMEOUT, REFUSED)
            retry = int(bad and self._failed.get(same) == call.changes)
            self._failed.pop(same, None)
            if bad:
                self._failed[same] = self._changes[call.session]
        self._runs.append(
            (call.where, call.tool, call.names, outcome, reason, seconds, retry)
        )
        self._finished(call, text, outcome, reason, seconds, ended)

    def _finished(self, call, text, outcome, reason, seconds, ended) -> None:
        """For a subclass that needs more than the grouped rows."""

    def _usual(self) -> dict[str, float]:
        """The typical time of each command that ran alone."""
        alone: dict[str, list[float]] = defaultdict(list)
        for _, _, names, _, _, seconds, _ in self._runs:
            if len(names) == 1 and seconds is not None:
                alone[names[0]].append(seconds)
        return {name: median(times) for name, times in alone.items()}

    def rows(self) -> list[RunRow]:
        for call in self._open.values():
            self._runs.append((call.where, call.tool, call.names, UNKNOWN, "", None, 0))
        self._open.clear()
        # A chain has one time, so give it to the command that is usually slowest.
        usual = self._usual()
        counts: Counter = Counter()
        retries: Counter = Counter()
        times: dict[tuple, list[float]] = defaultdict(list)
        for where, tool, names, outcome, reason, seconds, retry in self._runs:
            main = max(names, key=lambda n: usual.get(n, 0.0)) if names else tool
            kind = "command" if names else "tool"
            row = (*where, kind, main, outcome, reason)
            counts[row] += 1
            retries[row] += retry
            if seconds is not None:
                times[row].append(round(seconds, 1))
            for name in names:
                if name != main:
                    counts[(*where, kind, name, PART, "")] += 1
        return [
            RunRow(
                *row,
                count,
                retries[row],
                json.dumps(times.get(row, []), separators=(",", ":")),
            )
            for row, count in sorted(counts.items())
        ]


# --- report -------------------------------------------------------------------

LOST = (FAILED, TIMEOUT)


def _duration(seconds: float) -> str:
    if seconds >= 3600:
        return f"{int(seconds // 3600)}h {int(seconds % 3600 // 60):02d}m"
    if seconds >= 60:
        return f"{int(seconds // 60)}m {int(seconds % 60):02d}s"
    return f"{seconds:.0f}s" if seconds >= 10 else f"{seconds:.1f}s"


def _percent(part: int, whole: int) -> str:
    return f"{part / whole * 100:.0f}%" if whole else "-"


def _table(
    head: tuple[str, ...], rows: Sequence[tuple[str, ...]], text: tuple[str, ...] = ()
) -> list[str]:
    """A table of numbers, with a first column, a last one and `text` ones of text."""
    text_last = head[-1] in ("Main reason", "Usually")
    widths = [max(len(row[i]) for row in [head, *rows]) for i in range(len(head))]
    lines = []
    for row in [head, *rows]:
        cells = [row[0].ljust(widths[0])]
        for i, cell in enumerate(row[1:], 1):
            last = text_last and i == len(row) - 1
            left = head[i] in text
            cells.append(
                cell
                if last
                else cell.ljust(widths[i])
                if left
                else cell.rjust(widths[i])
            )
        lines.append("  " + "  ".join(cells).rstrip())
    return lines


@dataclass
class _Totals:
    runs: int = 0
    used: int = 0
    retries: int = 0
    outcomes: Counter = field(default_factory=Counter)
    reasons: Counter = field(default_factory=Counter)
    refusals: Counter = field(default_factory=Counter)
    seconds: list[float] = field(default_factory=list)
    lost: float = 0.0

    def add(self, row: RunRow) -> None:
        self.used += row.runs
        if row.outcome == PART:
            return
        self.runs += row.runs
        self.retries += row.retries
        self.outcomes[row.outcome] += row.runs
        times = json.loads(row.seconds)
        self.seconds += times
        if row.outcome in LOST:
            self.reasons[row.reason] += row.runs
            self.lost += sum(times)
        elif row.outcome == REFUSED:
            self.refusals[row.reason] += row.runs

    @property
    def failed(self) -> int:
        return sum(self.outcomes[outcome] for outcome in LOST)

    @property
    def refused(self) -> int:
        return self.outcomes[REFUSED]

    @property
    def time(self) -> float:
        return sum(self.seconds)

    def at(self, share: float) -> float:
        ordered = sorted(self.seconds)
        return (
            ordered[min(len(ordered) - 1, int(len(ordered) * share))]
            if ordered
            else 0.0
        )


def _main_reason(reasons: Counter) -> str:
    if not reasons:
        return ""
    reason, count = reasons.most_common(1)[0]
    return f"{reason} ({_percent(count, sum(reasons.values()))})"


def _group(rows: Iterable[RunRow], key) -> dict[str, _Totals]:
    groups: dict[str, _Totals] = defaultdict(_Totals)
    for row in rows:
        groups[key(row)].add(row)
    return groups


def _top(groups: dict[str, _Totals], size, limit: int) -> list[tuple[str, _Totals]]:
    ranked = sorted(groups.items(), key=lambda item: (-size(item[1]), item[0]))
    return [(name, total) for name, total in ranked if size(total) > 0][:limit]


def headline(rows: list[RunRow]) -> list[str]:
    total, waiting = _Totals(), _Totals()
    for row in rows:
        if row.kind == "command":
            total.add(row)
            if row.name in WAITING:
                waiting.add(row)
    if not total.runs:
        return ["No shell commands in this window."]
    waited = (
        f"{_duration(waiting.time)} was waiting in sleep or tail -f. "
        if waiting.time
        else ""
    )
    return [
        f"{total.runs:,} shell calls took {_duration(total.time)}. {waited}"
        f"{_duration(total.lost)} went to calls that failed or timed out.",
        f"{total.outcomes[FAILED]:,} failed, {total.outcomes[TIMEOUT]:,} timed out, "
        f"{total.refused:,} were refused, and {total.retries:,} repeated a call that "
        "had just gone wrong, with nothing changed in between, and it went wrong again.",
    ]


def lost_table(rows: list[RunRow], limit: int) -> list[str]:
    groups = _group((r for r in rows if r.kind == "command"), lambda r: r.name)
    return _table(
        ("Command", "Lost", "Failed", "Of runs", "Main reason"),
        [
            (
                name,
                _duration(t.lost),
                f"{t.failed:,}",
                _percent(t.failed, t.runs),
                _main_reason(t.reasons),
            )
            for name, t in _top(groups, lambda t: t.lost, limit)
        ],
    )


def refused_table(rows: list[RunRow], limit: int) -> list[str]:
    groups = _group(rows, _label_of)
    return _table(
        ("Command or tool", "Refused", "Of runs", "Main reason"),
        [
            (
                name,
                f"{t.refused:,}",
                _percent(t.refused, t.runs),
                _main_reason(t.refusals),
            )
            for name, t in _top(groups, lambda t: t.refused, limit)
        ],
    )


def _label_of(row: RunRow) -> str:
    return row.name if row.kind == "command" else f"{row.name} tool"


def render_commands(
    rows: list[RunRow], before: list[RunRow], title: str, limit: int
) -> str:
    shell = [row for row in rows if row.kind == "command"]
    by_name = _group(shell, lambda r: r.name)
    earlier = _group((r for r in before if r.kind == "command"), lambda r: r.name)

    def change(name: str, total: _Totals) -> str:
        old = earlier.get(name)
        if not old or len(old.seconds) < 5 or len(total.seconds) < 5:
            return "-"
        return _duration(old.at(0.5))

    lines = [title, "", *headline(rows)]

    def section(heading: str, table: list[str]) -> None:
        if len(table) > 1:
            lines.extend(["", heading, *table])

    section(
        "Most time",
        _table(
            ("Command", "Total", "Runs", "Typical", "Before", "Slowest 10%", "Longest"),
            [
                (
                    name,
                    _duration(t.time),
                    f"{t.runs:,}",
                    _duration(t.at(0.5)),
                    change(name, t),
                    _duration(t.at(0.9)),
                    _duration(max(t.seconds)),
                )
                for name, t in _top(by_name, lambda t: t.time, limit)
            ],
        ),
    )
    section("Most time lost to failures and timeouts", lost_table(rows, limit))
    failed = _group(rows, _label_of)
    section(
        "Most failures",
        _table(
            ("Command or tool", "Failed", "Of runs", "Main reason"),
            [
                (
                    name,
                    f"{t.failed:,}",
                    _percent(t.failed, t.runs),
                    _main_reason(t.reasons),
                )
                for name, t in _top(failed, lambda t: t.failed, limit)
            ],
        ),
    )
    section("Most refused", refused_table(rows, limit))
    refusals = Counter()
    for total in failed.values():
        refusals.update(total.refusals)
    section(
        "Why calls were refused",
        _table(
            ("Reason", "Calls"), [(r, f"{n:,}") for r, n in refusals.most_common(limit)]
        ),
    )
    section(
        "Repeated with nothing changed, and went wrong again",
        _table(
            ("Command", "Repeats", "Main reason"),
            [
                (name, f"{t.retries:,}", _main_reason(t.reasons + t.refusals))
                for name, t in _top(by_name, lambda t: t.retries, limit)
            ],
        ),
    )
    section(
        "Most used",
        _table(
            ("Command", "Uses"),
            [
                (name, f"{t.used:,}")
                for name, t in _top(by_name, lambda t: t.used, limit)
            ],
        ),
    )
    places = _group(rows, lambda r: f"{r.folder} ({r.harness})")
    section(
        "Where",
        _table(
            (
                "Folder and tool",
                "Runs",
                "Shell time",
                "Lost",
                "Failed",
                "Refused",
                "Main reason",
            ),
            [
                (
                    name,
                    f"{t.runs:,}",
                    _duration(t.time),
                    _duration(t.lost),
                    _percent(t.failed, t.runs),
                    _percent(t.refused, t.runs),
                    _main_reason(t.reasons + t.refusals),
                )
                for name, t in _top(places, lambda t: t.runs, limit)
            ],
        ),
    )
    return "\n".join(lines) + "\n"


def render_command(rows: list[RunRow], title: str, limit: int) -> str:
    """One command in detail: how it ends, where, and day by day."""
    total = _Totals()
    for row in rows:
        total.add(row)
    lines = [
        title,
        "",
        f"{total.used:,} uses, {total.runs:,} as the main command, {_duration(total.time)} in all.",
    ]
    if total.seconds:
        lines.append(
            f"Typical {_duration(total.at(0.5))}, slowest 10% over {_duration(total.at(0.9))}, "
            f"longest {_duration(max(total.seconds))}."
        )
    endings = Counter()
    for row in rows:
        if row.outcome != PART:
            endings[row.reason or row.outcome] += row.runs
    lines += ["", "How it ended"]
    lines += _table(
        ("Result", "Runs"), [(r, f"{n:,}") for r, n in endings.most_common(limit)]
    )
    for heading, key in (
        ("Where", lambda r: f"{r.folder} ({r.harness})"),
        ("By day", lambda r: r.date),
    ):
        groups = _group(rows, key)
        ranked = (
            sorted(groups.items())
            if heading == "By day"
            else _top(groups, lambda t: t.runs, limit)
        )
        lines += ["", heading]
        lines += _table(
            (
                heading.split()[-1].capitalize(),
                "Runs",
                "Total",
                "Typical",
                "Failed",
                "Refused",
            ),
            [
                (
                    name,
                    f"{t.runs:,}",
                    _duration(t.time),
                    _duration(t.at(0.5)),
                    f"{t.failed:,}",
                    f"{t.refused:,}",
                )
                for name, t in ranked
                if t.runs
            ],
        )
    return "\n".join(lines) + "\n"
