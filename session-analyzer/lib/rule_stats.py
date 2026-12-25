"""How often agents break working rules that a log can prove.

To add a rule, write a function that takes a `Run` and add it to RULES. It
answers None when the rule does not apply to the call, and else whether the call
broke it. Keep only counts and names, never a command or a reply.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable, Iterable, NamedTuple

import command_stats as cs

BAD = (cs.FAILED, cs.TIMEOUT, cs.REFUSED)
RAN = (cs.OK, cs.FAILED, cs.TIMEOUT)
MIN_WAIT = 10  # seconds; a shorter sleep is settling time


class RuleRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    session: str
    rule: str
    name: str
    checked: int  # calls or replies that the rule applies to
    broken: int
    seconds: float  # time that this lost, where a log shows it


# --- reading a command --------------------------------------------------------

SHELL_SCRIPT = re.compile(r"-[a-z]*c")


def pipelines(text: str, depth: int = 0) -> list[list[list[str]]]:
    """The pipelines of a shell line, each as the words of its commands."""
    script = cs.HEREDOC.sub(lambda m: f" {m['rest']}\n", text[: cs.MAX_TEXT])
    # What follows an unclosed here-document is its text, not commands.
    script = re.split(r"<<-?\s*['\"]?[A-Za-z_]\w*['\"]?", script)[0]
    found: list[list[list[str]]] = [[[]]]
    skip_target = False
    before = ""
    for match in cs.TOKEN.finditer(script):
        if match["comment"]:
            continue
        operator = match["op"]
        if operator is None:
            if not skip_target:
                found[-1][-1].append(_tool(match["word"]))
            skip_target = False
        elif operator.strip("0123456789&") in ("<", ">", ">>", "<>", "<<", "<<<"):
            skip_target = not operator[-1].isdigit()
            continue
        elif operator == "|":
            if before == ")" and not found[-1][-1] and len(found) > 1:
                found.pop()  # a group hands its output on: its last pipeline goes on
            found[-1].append([])
        elif not (operator == "&" and before == "|"):
            found.append([[]])
        before = operator or ""
    result = []
    for pipeline in found:
        inner = _script(pipeline[0]) if depth < 3 else None
        if inner is None:
            result.append(pipeline)
            continue
        nested = pipelines(inner, depth + 1)
        result += [*nested[:-1], nested[-1] + pipeline[1:]] if nested else []
    return [pipeline for pipeline in result if pipeline[0]]


def _tool(word: str) -> str:
    """A tool of a virtual environment by its name: .venv/bin/pytest."""
    folder, _, name = word.rpartition("/")
    known = name in CHECKERS or name in cs.INTERPRETERS
    return name if known and folder.endswith("bin") else word


def _script(words: list[str]) -> str | None:
    """The quoted script that a shell runs with -c."""
    for at, word in enumerate(words[:-2]):
        if SHELL_SCRIPT.fullmatch(words[at + 1]) and cs._name(word) in cs.SHELLS:
            script = words[at + 2]
            return script[1:-1] if script[0] in "'\"" and len(script) > 2 else None
    return None


CHECKERS = {
    "actionlint", "bats", "biome", "clippy", "ctest", "eslint", "flake8", "golangci-lint",
    "jest", "markdownlint", "markdownlint-cli2", "mocha", "mypy", "nox", "oxlint", "phpunit", "pylint",
    "pyright", "pytest", "rspec", "ruff", "shellcheck", "stylelint", "svelte-check",
    "tox", "tsc", "unittest", "vitest", "vue-tsc", "yamllint",
}  # fmt: skip
CHECK_WORDS = {
    "check", "checks", "lint", "test", "tests", "typecheck", "validate", "verify",
}  # fmt: skip
# Their "checks" and "tests" are data to look at, not something that runs here.
NOT_CHECKS = {"aws", "docker", "gh", "git", "glab", "jira", "kubectl", "systemctl",
              "test"}  # fmt: skip
SCRIPT_KINDS = {"", "bash", "cjs", "js", "mjs", "pl", "ps1", "py", "rb", "sh", "ts"}
NO_RUN = re.compile(
    r"^command -[vV]|\bruff format(?!.* --(?:check|diff))|(^|\s)(--help|-h|--version|--list|--collect-only|--co)(\s|$)"
)
# In the names of a call; the tools of a virtual environment are named bin/<tool>.
CHECK_HINT = re.compile("|".join(["bin/", *sorted(CHECKERS | CHECK_WORDS)]))


def is_check(words: list[str]) -> bool:
    """Whether a command runs tests, a linter or another check."""
    names = cs._describe(words, 0)
    if len(names) != 1 or names[0].split()[0] in NOT_CHECKS:
        return False
    if NO_RUN.search(" ".join(words)) or words[0].startswith("}"):
        return False
    parts = names[0].split()
    if len(parts) > 1 and parts[0] in cs.INTERPRETERS and parts[1] != "-m":
        # A script: python3 check.py, but not every file that has "test" in its path.
        parts = parts[1:]
    if CHECKERS.intersection(parts):
        return True
    script, _, kind = parts[-1].rsplit("/", 1)[-1].partition(".")
    if kind not in SCRIPT_KINDS:
        return False
    if script == names[0] and script in CHECK_WORDS:
        return False  # a lone word is mostly text that looks like a command
    return bool(CHECK_WORDS.intersection(re.split(r"[:_-]", script)))


CUTTERS = {"awk", "egrep", "grep", "head", "rg", "sed", "tail"}
SHOWS = cs.READING | cs.PLUMBING
KEEPS_STATUS = re.compile(r"pipefail|pipestatus", re.I)


def _cuts(words: list[str]) -> bool:
    name = cs._name(words[0]) if words else ""
    if name in ("grep", "egrep", "rg"):
        # grep -q asks one question, and its own status is the answer.
        return not any(re.fullmatch(r"-[a-zA-Z]*q[a-zA-Z]*|--quiet", w) for w in words)
    return name in CUTTERS


@dataclass
class Run:
    """A finished call, as the rules see it."""

    command: str
    names: tuple[str, ...]
    outcome: str
    seconds: float | None
    retry: bool

    pipelines: list[list[list[str]]] = field(default_factory=list)
    checks: list[list[list[str]]] = field(default_factory=list)

    @property
    def slept(self) -> float:
        """Seconds of sleep before any work, outside a loop that can end early."""
        slept = 0.0
        for pipeline in self.pipelines:
            if pipeline[0][0] in ("for", "until", "while"):
                return 0.0
            names = [name for words in pipeline for name in cs._describe(words, 0)]
            if "tail -f" in names and len(pipeline) == 1:
                # Only a time limit ends it, unless it follows a process.
                follows = any(word.startswith("--pid") for word in pipeline[0])
                return 0.0 if follows else self.seconds or 0.0
            if "sleep" in names:
                slept += _sleep_seconds(pipeline[0])
            elif not SHOWS.issuperset(names):
                break
        return min(slept, self.seconds or 0.0)


# --- the rules ----------------------------------------------------------------


def cut_check(run: Run) -> bool | None:
    if run.outcome not in (*RAN, cs.BACKGROUND) or not run.checks:
        return None
    if KEEPS_STATUS.search(run.command):
        return False
    return any(_cuts(words) for pipeline in run.checks for words in pipeline[1:])


def clock_wait(run: Run) -> bool | None:
    if run.outcome not in RAN or cs.WAITING.isdisjoint(run.names):
        return None
    return run.slept >= MIN_WAIT


def _sleep_seconds(words: list[str]) -> float:
    match = re.search(r"(?:^|[\s/])sleep (\d+(?:\.\d+)?)([smh]?)$", " ".join(words))
    return float(match[1]) * {"m": 60, "h": 3600}.get(match[2], 1) if match else 0.0


def blind_repeat(run: Run) -> bool | None:
    return run.retry if run.names and run.outcome in BAD else None


class Rule(NamedTuple):
    key: str
    label: str
    applies_to: str
    broken: Callable[[Run], bool | None]
    lost: str = ""  # the field of `Run` that says how much time it lost


RULES = (
    Rule("piped check", "Check piped into tail, head or grep", "checks", cut_check),
    Rule("blind repeat", "Failed call repeated unchanged", "failed calls", blind_repeat, "seconds"),
    Rule("fixed sleep", "Slept a fixed time instead of waiting for the job", "waits", clock_wait, "slept"),
)  # fmt: skip
FLATTERY_RULE = ("flattery", "Reply opened with flattery", "replies")
LABELS = {rule[0]: rule[1:3] for rule in (*RULES, FLATTERY_RULE)}

FLATTERY = re.compile(
    r"\W*(?:(?:oh|ah|yes|yeah|yep|ok|okay|hm+|sorry)\b\W*)?(?:"
    r"you(?:['’]re| are) (?:\w+ly |so |quite |very )?(?:right|correct)\b(?! (?:now|at|on|in)\b|-)"
    r"|(?:(?:that|this|it)(?:['’]s| is) )?(?:an? )?(?:really |very |such an? )?"
    r"(?:good|great|excellent|nice|fair|sharp|smart|fantastic|brilliant|perfect) "
    r"(?:catch|point|question|call|idea|observation|instinct|thinking|eye|find)\b(?! (?:by|from)\b))",
    re.I,
)


# --- collecting ---------------------------------------------------------------


@dataclass
class RuleLog:
    _rows: dict[tuple, list] = field(
        default_factory=lambda: defaultdict(lambda: [0, 0, 0.0])
    )
    _parsed: dict[str, tuple[list, list]] = field(default_factory=dict)
    _hints: dict[tuple[str, ...], bool] = field(default_factory=dict)
    _waiting: set = field(default_factory=set)

    def finished(self, call, outcome: str, seconds: float | None, retry: bool) -> None:  # fmt: skip
        if not call.names:
            return
        check = self._hints.get(call.names)
        if check is None:
            check = bool(CHECK_HINT.search(" ".join(call.names)))
            self._hints[call.names] = check
        waits = not cs.WAITING.isdisjoint(call.names)
        if not check and not waits and outcome not in BAD:
            return
        text = call.command
        lines, checks = [], []
        if check or waits:
            if text not in self._parsed:
                lines = pipelines(text)
                self._parsed[text] = lines, [p for p in lines if is_check(p[0])]
            lines, checks = self._parsed[text]
        run = Run(text, call.names, outcome, seconds, retry, lines, checks)
        for rule in RULES:
            broken = rule.broken(run)
            if broken is None:
                continue
            name = self._name(run) if rule.applies_to == "checks" else max(call.names, key=lambda n: n not in cs.READING)  # fmt: skip
            lost = getattr(run, rule.lost) if broken and rule.lost else None
            self._count(call.where, call.session, rule.key, name, broken, lost)

    @staticmethod
    def _name(run: Run) -> str:
        cut = [p for p in run.checks if any(_cuts(words) for words in p[1:])]
        return cs._describe((cut or run.checks)[0][0], 0)[0]

    def _count(self, where, session, rule, name, broken, seconds) -> None:
        row = self._rows[(*where, session, rule, name)]
        row[0] += 1
        if broken:
            row[1] += 1
            row[2] += seconds or 0.0

    def prompted(self, stream: object) -> None:
        """The user wrote something; the next text in `stream` is the reply."""
        self._waiting.add(stream)

    def replied(self, stream, text: str, *, host, harness, session, day, cwd) -> None:
        if stream not in self._waiting or not text.strip():
            return
        self._waiting.discard(stream)
        where = (day, host, harness, cs.folder_label(cwd))
        broken = bool(FLATTERY.match(text[:200]))
        self._count(where, session, FLATTERY_RULE[0], "", broken, None)

    def rows(self) -> list[RuleRow]:
        return [
            RuleRow(*key, checked, broken, round(seconds, 1))
            for key, (checked, broken, seconds) in sorted(self._rows.items())
        ]


# --- report -------------------------------------------------------------------


def _sums(rows: Iterable[RuleRow], key) -> dict:
    groups: dict = defaultdict(lambda: [0, 0, 0.0])
    for row in rows:
        group = groups[key(row)]
        group[0] += row.checked
        group[1] += row.broken
        group[2] += row.seconds
    return groups


def _share(part: int, whole: int) -> str:
    return "<1%" if 0 < part * 200 < whole else cs._percent(part, whole)


def summary(rows: list[RuleRow]) -> list[str]:
    """One line for the weekly report."""
    groups = _sums(rows, lambda r: r.rule)
    parts = [
        f"{LABELS[key][0][0].lower()}{LABELS[key][0][1:]} {broken:,} "
        f"({_share(broken, checked)} of {LABELS[key][1]})"
        for key, (checked, broken, _) in sorted(groups.items(), key=lambda g: -g[1][1])
        if broken and key in LABELS
    ]
    return ["Rules broken: " + "; ".join(parts[:3]) + "."] if parts else []


def render(title: str, rows: list[RuleRow], before: list[RuleRow], limit: int) -> str:
    now, earlier = _sums(rows, lambda r: r.rule), _sums(before, lambda r: r.rule)
    lines = [title, ""]
    if not any(row.broken for row in rows):
        return "\n".join([*lines, "No broken rules in this window."]) + "\n"
    names: dict[str, Counter] = defaultdict(Counter)
    sessions: dict[str, set] = defaultdict(set)
    for row in rows:
        if row.broken:
            names[row.rule][row.name] += row.broken
            sessions[row.rule].add((row.host, row.harness, row.session))
    table = []
    for key in LABELS:
        checked, broken, seconds = now.get(key, (0, 0, 0.0))
        old_checked, old_broken, _ = earlier.get(key, (0, 0, 0.0))
        if not checked and not old_checked:
            continue
        label, applies_to = LABELS[key]
        table.append(
            (
                label, f"{broken:,}", f"{_share(broken, checked)} of {applies_to}",
                f"{old_broken:,}" if old_checked else "-", _share(old_broken, old_checked),
                f"{len(sessions[key]):,}", cs._duration(seconds) if seconds else "-",
                "" if key == FLATTERY_RULE[0] else cs._main_reason(names[key]),
            )
        )  # fmt: skip
    lines += cs._table(
        ("Rule", "Broken", "Share", "Before", "Share before", "Sessions", "Time lost", "Usually"),
        table,
        ("Share",),
    )  # fmt: skip
    for heading, column, key in (
        ("Where", "Folder and agent", lambda r: (f"{r.folder} ({r.harness})",)),
        (
            "Worst sessions",
            "Session",
            lambda r: (cs.session_label(r.session), r.folder, r.harness),
        ),
    ):
        places: dict[tuple, Counter] = defaultdict(Counter)
        days: dict[tuple, str] = {}
        for row in rows:
            if row.broken:
                places[key(row)][row.rule] += row.broken
                days[key(row)] = min(days.get(key(row), row.date), row.date)
        ranked = sorted(places.items(), key=lambda p: (-sum(p[1].values()), p[0]))
        extra = ("Folder", "Agent", "From") if heading == "Worst sessions" else ()
        lines += ["", heading]
        lines += cs._table(
            (column, *extra, "Broken", "Main reason"),
            [
                (*place, *([days[place]] if extra else []), f"{sum(found.values()):,}", cs._main_reason(found))
                for place, found in ranked[:limit]
            ],
            extra,
        )  # fmt: skip
    return "\n".join(lines) + "\n"
