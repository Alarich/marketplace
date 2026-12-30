"""Which arguments keep failing, how agents react to a failure, and what it costs.

Works on the calls that `command_stats.CommandLog` collects. Arguments are kept
only when they fail again and again, never from a single call.
"""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import median
from typing import Iterable, NamedTuple

import command_stats as cs

BAD = (cs.FAILED, cs.TIMEOUT, cs.REFUSED)
MIN_FAILURES = 3
MIN_SESSIONS = 2  # one session can fail on its own temporary file
MIN_SHARE = 0.5
FIX_WINDOW = 20  # calls after a failure in which the same command may work again
LONG_LOSS = 10 * 60
WORKED = "worked in the end"

OPTION = re.compile(r"--?[A-Za-z][A-Za-z0-9-]{0,39}")
VALUE = re.compile(r"[A-Za-z0-9_.+:@,%-]{1,40}")
REDIRECT = re.compile(r"\d*[<>].*|&\d?")


class ArgumentRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    name: str
    argument: str
    reason: str  # "" for calls that worked
    runs: int
    named: int  # failures whose output names the argument


class ReactionRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    name: str
    reason: str
    reaction: str
    times: int
    fixed: int
    steps: str  # JSON list, one entry per fixed failure
    seconds: str


class RetryRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    name: str
    reason: str
    next_command: str
    started: float
    ended: float


class CaseRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    name: str
    session: str
    reason: str
    failures: int
    lost: float
    lasted: float
    ending: str


class RequestRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    session: str
    reason: str
    count: int


# --- arguments ----------------------------------------------------------------


def _safe(token: str) -> str | None:
    word = cs._word(token)
    if not word or any(sign in word for sign in "$`*?{}()<>|;&\\ "):
        return None
    name = "/".join([part for part in word.split("/") if part][-1:])
    if not VALUE.fullmatch(name) or cs.SECRET_LIKE.search(name) or "@" in name:
        return None
    return name


def arguments(text: str) -> list[tuple[str, str]]:
    """The (command, argument) pairs of a shell line: options, values and words."""
    script = cs.HEREDOC.sub(lambda m: f" {m['rest']}\n", text[: cs.MAX_TEXT])
    script = re.split(r"<<-?\s*['\"]?[A-Za-z_]\w*['\"]?", script)[0]
    found: list[tuple[str, str]] = []
    for words in cs._segments(script):
        names = cs._describe(words, 0)
        if len(names) != 1 or names[0] in cs.PLUMBING or "(inline)" in names[0]:
            continue
        name = names[0]
        known = name.split()
        at = next((i for i, w in enumerate(words) if cs._name(w) == known[0]), None)
        if at is None:
            continue
        rest = [w for w in words[at + 1 :] if not REDIRECT.fullmatch(w)][:30]
        for index, token in enumerate(rest):
            word = cs._word(token)
            if word.startswith("-"):
                option, _, value = word.partition("=")
                if not OPTION.fullmatch(option):
                    continue
                pairs = [option]
                following = rest[index + 1] if index + 1 < len(rest) else ""
                if not value and following and not cs._word(following).startswith("-"):
                    value = following
                shown = _safe(value) if value else None
                if shown:
                    pairs.append(f"{option} {shown}")
            else:
                shown = _safe(token)
                if shown is None or shown.isdigit() or shown in known:
                    continue
                pairs = [shown]
            found.extend((name, item) for item in pairs if (name, item) not in found)
    return found


def _names_it(output: str, argument: str) -> bool:
    shown = re.escape(argument.split()[-1])
    return bool(re.search(rf"(?<![\w-]){shown}(?![\w-])", output))


# --- what an agent does next --------------------------------------------------

STOPPED = "made no other call"
SAME = "ran it again unchanged"
CHANGED = "ran it another way"
HELP = "read its help"
EDITED = "edited a file"
LOOKED = "looked at files or output"
OTHER = "ran another command"
OTHER_TOOL = "used another tool"
EDITING = re.compile(r"edit|write|patch|replace|create", re.I)


def _asks_help(command: str, names: tuple[str, ...]) -> bool:
    # Bare "help" and "man" are ordinary operands in searches and file names.
    if any(name in {"man", "help"} or name.endswith(" help") for name in names):
        return True
    if "-h" not in command:
        return False
    for words in cs._segments(command[: cs.MAX_TEXT]):
        programs = cs._describe(words, 0)
        if not programs:
            continue
        program = programs[0].split()[0]
        if programs[0] == "git grep" and [cs._word(w) for w in words[-3:]] == [
            "git",
            "grep",
            "-h",
        ]:
            return True
        search = (
            program in {"rg", "grep", "egrep", "fgrep", "ripgrep"}
            or programs[0] == "git grep"
        )
        tokens = iter(words)
        for token in tokens:
            word = cs._word(token)
            if word == "--":
                break
            if search and word in ("-e", "--regexp", "-f", "--file"):
                next(tokens, None)
                continue
            if word == "--help" or (
                word == "-h"
                and program
                not in {"du", "df", "ls", "free", "sort", "grep", "egrep", "fgrep"}
                and programs[0] != "git grep"
            ):
                return True
    return False


class Call(NamedTuple):
    where: tuple[str, str, str, str]
    session: str
    stream: object
    begun: int  # position among the starts and ends of the whole log
    ended: int
    name: str
    names: tuple[str, ...]
    is_command: bool
    text: int
    asks_help: bool
    outcome: str
    reason: str
    seconds: float
    clock: float | None  # when it ended
    retry: bool = False


def reaction(call: Call, following: Call | None) -> str:
    if following is None:
        return STOPPED
    if following.is_command and call.is_command and following.text == call.text:
        return SAME
    programs = {name.split()[0] for name in following.names}
    if call.is_command and following.asks_help and call.name.split()[0] in programs:
        return HELP
    if call.is_command and call.name in following.names:
        return CHANGED
    if not call.is_command and following.name == call.name:
        return CHANGED
    if not following.is_command:
        if EDITING.search(following.name):
            return EDITED
        return LOOKED if following.name.lower() in cs.READING_TOOLS else OTHER_TOOL
    return LOOKED if cs.READING.issuperset(following.names) else OTHER


# Only concrete invocation errors. Network failures, tests, timeouts and
# permission decisions can legitimately require another attempt.
REPEAT_REASONS = {
    "command not found",
    "syntax error",
    "wrong option",
    "file not found",
    "missing module",
    "path is a folder",
    "wrong tool arguments",
}


def _failed_retry(
    call: Call, previous: Call | None, following: Call | None
) -> RetryRow | None:
    if (
        not call.retry
        or call.reason not in REPEAT_REASONS
        or call.outcome != cs.FAILED
        or len(call.names) != 1
        or previous is None
        or previous.ended >= call.begun
        or previous.reason != call.reason
        or previous.outcome != cs.FAILED
        or following is None
        or following.outcome != cs.OK
        or following.text == call.text
        or len(following.names) != 1
        or following.asks_help
        or following.session != call.session
        or following.where[1:] != call.where[1:]
        or following.name.split()[0] != call.name.split()[0]
        or call.seconds <= 0
        or call.clock is None
    ):
        return None
    return RetryRow(
        *call.where,
        call.name,
        call.reason,
        following.name,
        call.clock - call.seconds,
        call.clock,
    )


def follow(
    calls: Iterable[Call], retries: list[RetryRow] | None = None
) -> tuple[list[ReactionRow], list[CaseRow]]:
    streams: dict[object, list[Call]] = defaultdict(list)
    for call in calls:
        streams[call.stream].append(call)
    groups: dict[tuple, list] = defaultdict(lambda: [0, [], []])
    cases: list[CaseRow] = []
    for stream in streams.values():
        stream.sort(key=lambda c: c.begun)
        begun = [call.begun for call in stream]
        commands = [c for c in stream if c.is_command]
        starts = [c.begun for c in commands]
        last: dict[tuple, Call] = {}
        for call in stream:
            key = (call.session, call.where[1:], call.text)
            previous = last.get(key)
            last[key] = call
            if call.outcome not in BAD:
                continue
            # A parallel call that had already started is no reaction.
            at = bisect_right(begun, call.ended)
            following = stream[at] if at < len(stream) else None
            if retries is not None and call.retry:
                # A series of identical failed retries can share one correction.
                # A file read or edit is still the immediate reaction, not the next command.
                next_at = bisect_right(starts, call.ended)
                correction = commands[next_at] if next_at < len(commands) else None
                for _ in range(FIX_WINDOW - 1):
                    if (
                        correction is None
                        or not correction.retry
                        or correction.text != call.text
                        or correction.reason != call.reason
                        or correction.where[1:] != call.where[1:]
                        or correction.session != call.session
                    ):
                        break
                    later_at = bisect_right(starts, correction.ended)
                    correction = (
                        commands[later_at] if later_at < len(commands) else None
                    )
                if retry := _failed_retry(call, previous, correction):
                    retries.append(retry)
            group = groups[
                (*call.where, call.name, call.reason, reaction(call, following))
            ]
            group[0] += 1
            for step, later in enumerate(stream[at : at + FIX_WINDOW], 1):
                if later.name == call.name and later.outcome == cs.OK:
                    group[1].append(step)
                    if call.clock is not None and later.clock is not None:
                        group[2].append(round(max(0.0, later.clock - call.clock), 1))
                    break
        cases.extend(_cases(stream))
    reactions = [
        ReactionRow(*key, times, len(steps), json.dumps(steps), json.dumps(seconds))
        for key, (times, steps, seconds) in sorted(groups.items())
    ]
    return reactions, cases


def _cases(stream: list[Call]) -> list[CaseRow]:
    """Runs of failures of one command, up to its first success."""
    open_runs: dict[str, tuple[int, list[Call]]] = {}
    found: list[CaseRow] = []

    def close(name: str, ending: str) -> None:
        _, bad = open_runs.pop(name)
        lost = sum(call.seconds for call in bad)
        if len(bad) < MIN_FAILURES and lost < LONG_LOSS:
            return
        first, last = bad[0], bad[-1]
        lasted = 0.0
        if first.clock is not None and last.clock is not None:
            lasted = max(0.0, last.clock - first.clock + first.seconds)
        reason = Counter(call.reason for call in bad).most_common(1)[0][0]
        found.append(
            CaseRow(
                *first.where, name, first.session, reason, len(bad),
                round(lost, 1), round(lasted, 1), ending,
            )
        )  # fmt: skip

    for position, call in enumerate(stream):
        known = open_runs.get(call.name)
        if known and position - known[0] > FIX_WINDOW:
            close(call.name, "left it")
            known = None
        if call.outcome in BAD:
            open_runs[call.name] = (position, [*(known[1] if known else []), call])
        elif known and call.outcome == cs.OK:
            close(call.name, WORKED)
    for name in list(open_runs):
        close(name, "left it")
    return found


# --- failed model requests ----------------------------------------------------

REQUEST_REASONS = (
    (re.compile(r"weekly limit|usage.?limit|hit your .*limit|quota", re.I), "usage limit reached"),
    (re.compile(r"\b429\b|rate.?limit|too many requests", re.I), "rate limit"),
    (re.compile(r"\b529\b|overloaded|at capacity", re.I), "model overloaded"),
    (re.compile(r"not supported|does not exist|model_not_found|unknown model", re.I), "model not available"),
    (re.compile(r"\b40[13]\b|authenticat|api key|login|oauth", re.I), "not signed in"),
    (re.compile(r"too long|context.?(length|window)|maximum.*tokens", re.I), "context too long"),
    (re.compile(r"connection|websocket|network|timed? ?out|socket|fetch failed", re.I), "connection lost"),
    (re.compile(r"\b400\b|invalid.request", re.I), "invalid request"),
    (re.compile(r"\b5\d\d\b|server.?error|model_error", re.I), "server error"),
)  # fmt: skip


def request_reason(*details: object) -> str:
    text = " ".join(str(part) for part in details if part is not None)[:2000]
    for pattern, reason in REQUEST_REASONS:
        if pattern.search(text):
            return reason
    return "other error"


# --- collecting ---------------------------------------------------------------


@dataclass
class FailureRows:
    arguments: list[ArgumentRow] = field(default_factory=list)
    reactions: list[ReactionRow] = field(default_factory=list)
    cases: list[CaseRow] = field(default_factory=list)
    requests: list[RequestRow] = field(default_factory=list)
    retries: list[RetryRow] = field(default_factory=list)

    def extend(self, other: FailureRows) -> None:
        self.arguments.extend(other.arguments)
        self.reactions.extend(other.reactions)
        self.cases.extend(other.cases)
        self.requests.extend(other.requests)
        self.retries.extend(other.retries)


@dataclass
class CallLog(cs.CommandLog):
    """A command log that also follows each failure."""

    _calls: list[Call] = field(default_factory=list)
    _arguments: dict[tuple, list[int]] = field(default_factory=dict)
    _pairs: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    _failed_in: dict[tuple[str, str], set] = field(default_factory=dict)
    _requests: Counter = field(default_factory=Counter)

    def _finished(self, call, text, outcome, reason, seconds, ended) -> None:
        self._calls.append(
            Call(
                call.where, call.session, call.stream, call.begun, self._clock - 1,
                call.tool, call.names, bool(call.names), call.text,
                _asks_help(call.command, call.names), outcome, reason, seconds or 0.0,
                ended.timestamp() if ended else None, bool(self._runs[-1][-1]),
            )
        )  # fmt: skip
        # A failed test says nothing about the arguments.
        if (
            not call.command
            or outcome not in (*BAD, cs.OK)
            or reason == "tests or checks failed"
        ):
            return
        pairs = self._pairs.get(call.command)
        if pairs is None:
            pairs = self._pairs[call.command] = arguments(call.command)
        bad = outcome in BAD
        output = text[:3000] + text[-3000:] if bad else ""
        for name, argument in pairs:
            named = bad and _names_it(output, argument)
            # Which part of a chain failed is only known when the error says so.
            if bad and not named and len(call.names) > 1:
                continue
            # A refusal is about the whole call, unless it names an option.
            if outcome == cs.REFUSED and not (named and argument.startswith("-")):
                continue
            if bad:
                self._failed_in.setdefault((name, argument), set()).add(call.stream)
            key = (*call.where, name, argument, reason if bad else "")
            known = self._arguments.setdefault(key, [0, 0])
            known[0] += 1
            known[1] += named

    def request_failed(
        self,
        *details: object,
        host: str,
        harness: str,
        session: str,
        day: str,
        cwd: str | None,
    ) -> None:
        where = (day, host, harness, cs.folder_label(cwd))
        self._requests[(*where, session, request_reason(*details))] += 1

    @property
    def finished(self) -> list[Call]:
        return self._calls

    def usual(self) -> dict[str, float]:
        return self._usual()

    def failures(self) -> FailureRows:
        usual = self._usual()
        retries: list[RetryRow] = []
        reactions, cases = follow(
            (
                call._replace(name=max(call.names, key=lambda n: usual.get(n, 0.0)))
                if call.names
                else call
                for call in self._calls
            ),
            retries,
        )
        totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
        for (*_, name, argument, reason), (runs, _) in self._arguments.items():
            totals[name, argument][0] += runs
            totals[name, argument][1] += runs * bool(reason)
        kept = {
            key
            for key, (runs, failed) in totals.items()
            if len(self._failed_in.get(key, ())) >= MIN_SESSIONS
            and failed >= MIN_FAILURES
            and failed >= runs * MIN_SHARE / 2
        }
        return FailureRows(
            [
                ArgumentRow(*key, *numbers)
                for key, numbers in sorted(self._arguments.items())
                if (key[4], key[5]) in kept
            ],
            reactions,
            cases,
            [RequestRow(*key, count) for key, count in sorted(self._requests.items())],
            retries,
        )


ROW_TYPES = {
    "arguments": ArgumentRow,
    "reactions": ReactionRow,
    "cases": CaseRow,
    "retries": RetryRow,
    "requests": RequestRow,
}


# --- report -------------------------------------------------------------------


def _middle(values: list[float]) -> str:
    return f"{median(values):.0f}" if values else "-"


def reaction_tables(rows: list[ReactionRow], limit: int) -> list[tuple[str, list[str]]]:
    def summary(key) -> dict[str, list]:
        """Runs, those that worked later, the calls until then and the reactions."""
        groups: dict[str, list] = defaultdict(lambda: [0, 0, [], Counter()])
        for row in rows:
            group = groups[key(row)]
            group[0] += row.times
            group[1] += row.fixed
            group[2].extend(json.loads(row.steps))
            group[3][row.reaction] += row.times
        return dict(sorted(groups.items(), key=lambda item: (-item[1][0], item[0])))

    total = sum(row.times for row in rows)
    by_reaction = [
        (name, f"{times:,}", cs._percent(times, total), cs._percent(fixed, times), _middle(steps))
        for name, (times, fixed, steps, _) in summary(lambda r: r.reaction).items()
    ]  # fmt: skip
    by_reason = [
        (name, f"{times:,}", cs._percent(fixed, times), _middle(steps), cs._main_reason(what))
        for name, (times, fixed, steps, what) in summary(lambda r: r.reason).items()
    ]  # fmt: skip
    return [
        (
            "What the agent did next",
            cs._table(("Next step", "Times", "Share", "Then worked", "Calls until it worked"), by_reaction),
        ),
        (
            "By reason",
            cs._table(("Why it went wrong", "Times", "Then worked", "Calls until it worked", "Usually"), by_reason[:limit]),
        ),
    ]  # fmt: skip


def argument_table(
    rows: list[ArgumentRow], commands: list[cs.RunRow], limit: int
) -> list[str]:
    """Arguments that go wrong far more often than their command does."""
    usual: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for run in commands:
        if run.outcome in (*BAD, cs.OK):
            usual[run.name][0] += run.runs
            usual[run.name][1] += run.runs * (run.outcome in BAD)
    groups: dict[tuple[str, str], list] = defaultdict(lambda: [0, 0, 0, Counter()])
    for row in rows:
        group = groups[row.name, row.argument]
        group[0] += row.runs
        if row.reason:
            group[1] += row.runs
            group[2] += row.named
            group[3][row.reason] += row.runs
    kept = {}
    for (name, argument), (runs, failed, named, reasons) in groups.items():
        share = failed / runs
        all_runs, all_failed = usual[name]
        normal = all_failed / all_runs if all_runs else 0.0
        if failed >= MIN_FAILURES and share >= max(MIN_SHARE, min(1.0, 1.5 * normal)):
            kept[name, argument] = (runs, failed, named, reasons)
    # The option or the value alone says more than the two together.
    for name, argument in list(kept):
        option, _, value = argument.partition(" ")
        if value and ((name, option) in kept or (name, value) in kept):
            del kept[name, argument]
    ranked = sorted(kept.items(), key=lambda item: (-item[1][1], item[0]))[:limit]
    return cs._table(
        ("Command", "Argument", "Went wrong", "Of uses", "Named in the error", "Main reason"),
        [
            (name, argument, f"{failed:,}", cs._percent(failed, runs), f"{named:,}", cs._main_reason(reasons))
            for (name, argument), (runs, failed, named, reasons) in ranked
        ],
        ("Argument",),
    )  # fmt: skip


def retry_table(rows: list[RetryRow], limit: int) -> list[str]:
    """Assign overlapping time to the earliest starting retry, once per report."""
    totals: dict[tuple[str, str, str], float] = defaultdict(float)
    covered = float("-inf")
    for row in sorted(rows, key=lambda r: (r.started, r.ended, r)):
        seconds = row.ended - max(covered, row.started)
        if seconds > 0:
            totals[row.name, row.reason, row.next_command] += seconds
            covered = row.ended
    ranked = sorted(totals.items(), key=lambda x: (-x[1], x[0]))
    return cs._table(
        ("Command", "Repeat min", "Reason", "Next successful command"),
        [
            (name, f"{seconds / 60:.2f}", reason, changed)
            for (name, reason, changed), seconds in ranked[:limit]
        ],
        ("Reason",),
    )


def case_table(rows: list[CaseRow], limit: int) -> list[str]:
    groups: dict[tuple[str, str, str], list[CaseRow]] = defaultdict(list)
    for row in rows:
        groups[row.name, row.folder, row.session].append(row)

    def weight(cases: list[CaseRow]) -> float:
        # Lost time first; a streak that costs seconds still counts by its length.
        return sum(case.lost + 30 * case.failures for case in cases)

    ranked = sorted(groups.items(), key=lambda item: (-weight(item[1]), item[0]))
    table = []
    for (name, folder, session), cases in ranked[:limit]:
        reasons: Counter = Counter()
        for case in cases:
            reasons[case.reason] += case.failures
        worked = sum(case.ending == WORKED for case in cases)
        table.append(
            (
                name, folder, min(case.date for case in cases), cs.session_label(session),
                f"{sum(case.failures for case in cases):,}",
                cs._duration(sum(case.lost for case in cases)),
                f"{worked} of {len(cases)}",
                cs._main_reason(reasons),
            )
        )  # fmt: skip
    return cs._table(
        ("Command", "Folder", "From", "Session", "Failures", "Lost", "Worked in the end", "Main reason"),
        table,
        ("Folder", "From", "Session"),
    )  # fmt: skip


def request_table(rows: list[RequestRow], limit: int) -> list[str]:
    groups: dict[tuple[str, str], Counter] = defaultdict(Counter)
    days: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for row in rows:
        groups[row.reason, row.harness][row.session] += row.count
        days[row.reason, row.harness][row.date] += row.count
    ranked = sorted(groups.items(), key=lambda item: -sum(item[1].values()))[:limit]
    return cs._table(
        ("Reason", "Agent", "Failed", "Sessions", "Most in one", "Worst day"),
        [
            (key[0], key[1], f"{sum(sessions.values()):,}", f"{len(sessions):,}", f"{max(sessions.values()):,}", days[key].most_common(1)[0][0])
            for key, sessions in ranked
        ],
        ("Agent",),
    )  # fmt: skip


def render(
    title: str, commands: list[cs.RunRow], found: FailureRows, limit: int
) -> str:
    argument_rows, reactions = found.arguments, found.reactions
    cases, requests = found.cases, found.requests
    bad = sum(row.times for row in reactions)
    fixed = sum(row.fixed for row in reactions)
    lines = [title, ""]
    if bad:
        lines.append(
            f"{bad:,} calls failed, timed out or were refused. The same command or tool "
            f"worked within {FIX_WINDOW} calls in {cs._percent(fixed, bad)} of them."
        )
    else:
        lines.append("No failed calls in this window.")
    if requests:
        lines.append(f"{sum(r.count for r in requests):,} model requests failed.")
    sections = [
        ("Potential time saved by avoiding failed repeats", retry_table(found.retries, limit)),
        ("Worst cases", case_table(cases, limit)),
        ("Arguments that keep going wrong", argument_table(argument_rows, commands, limit)),
        *reaction_tables(reactions, limit),
        ("Failed model requests", request_table(requests, limit)),
    ]  # fmt: skip
    for heading, table in sections:
        if len(table) > 1:
            lines.extend(["", heading, *table])
    return "\n".join(lines) + "\n"
