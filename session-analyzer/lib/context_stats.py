"""What fills an agent's context: large results, repeated reads and compactions.

Keeps sizes and names only. A file is its last path part, never its folder.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from statistics import median
from typing import Iterable, NamedTuple

import command_stats as cs

LARGE = 20_000  # characters
MIN_BODY = 200  # a shorter text can be the same by chance
MANY_READS = 5  # of one file by one agent before the name of the file is kept


class SizeRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    kind: str  # "command" or "tool"
    name: str
    results: int
    chars: int
    large: int
    large_chars: int
    largest: int


class LoadRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    session: str
    results: int
    chars: int
    large: int
    large_chars: int
    again: int  # reads that returned what the agent had already read
    again_chars: int
    lost: int  # of those, the ones after a compaction


class ReadRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    session: str
    file: str
    reads: int
    chars: int  # of the reads of this file alone
    again: int
    lost: int


class CompactionRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    session: str
    before: int | None  # tokens
    after: int | None
    seconds: float | None


ROW_TYPES = {
    "sizes": SizeRow,
    "loads": LoadRow,
    "reads": ReadRow,
    "compactions": CompactionRow,
}


@dataclass
class ContextRows:
    sizes: list[SizeRow] = field(default_factory=list)
    loads: list[LoadRow] = field(default_factory=list)
    reads: list[ReadRow] = field(default_factory=list)
    compactions: list[CompactionRow] = field(default_factory=list)

    def extend(self, other: ContextRows) -> None:
        for part in ROW_TYPES:
            getattr(self, part).extend(getattr(other, part))


# --- collecting ---------------------------------------------------------------

READERS = {"bat", "cat", "head", "nl", "sed", "tail"}
READ_ONLY = cs.READING | cs.PLUMBING
READ_TOOLS = {"read", "view"}
UNCHANGED = "File unchanged since last read"
# What a harness wraps around the text of a file; it differs on every read.
CODEX_HEAD = re.compile(r"Script \w+\nWall time[^\n]*\n(?:Output:\n)?\s*")
CODEX_FIELDS = re.compile(
    r'"(?:chunk_id|wall_time_seconds|original_token_count)":\s*[^,}]*,?'
)
TAIL = re.compile(r"\s*(?:<shellId: [^>]*>|<system-reminder>.*)\s*\Z", re.S)


def _files(call) -> list[tuple[str, str]]:
    """The files that a call only reads: what tells each apart, and its safe name."""
    if not call.names:
        if call.tool.lower() not in READ_TOOLS or not call.file:
            return []
        return [(call.file, _file_name(call.file))]
    if READERS.isdisjoint(call.names) or not READ_ONLY.issuperset(call.names):
        return []
    if cs.WRITES.search(call.command):
        return []
    files: dict[str, str] = {}
    folder = ""
    for words in cs._segments(cs.HEREDOC.sub(" ", call.command[: cs.MAX_TEXT])):
        name = cs._name(words[0]) if words else ""
        if name == "cd":
            folder = words[-1]
        if name not in READERS:
            continue
        operands = [w for w in words[1:] if not w.startswith("-") and not w.isdigit()]
        for word in operands[1:] if name == "sed" else operands:
            path = cs._word(word)
            if path and not re.search(r"[$`*?{]", path):
                absolute = path.startswith(("/", "~"))
                files[path if absolute else f"{folder}/{path}"] = _file_name(path)
    return list(files.items())


@lru_cache(maxsize=4096)
def _file_name(path: str) -> str:
    return cs._name(path.replace("\\", "/")).rsplit("/", 1)[-1]


def _body(harness: str, text: str) -> str:
    if harness == "codex":
        return CODEX_FIELDS.sub("", CODEX_HEAD.sub("", text, count=1))
    return (TAIL.sub("", text) if "<s" in text[-2000:] else text).rstrip()


@dataclass
class ContextLog:
    _sizes: list[tuple] = field(default_factory=list)
    _loads: dict[tuple, list[int]] = field(
        default_factory=lambda: defaultdict(lambda: [0] * 7)
    )
    # By agent and file, then by day: reads, characters, repeats, repeats after
    # a compaction.
    _reads: dict[tuple, dict[tuple, list[int]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(lambda: [0] * 4))
    )
    _seen: dict[tuple, int] = field(default_factory=dict)
    _epochs: dict[object, int] = field(default_factory=lambda: defaultdict(int))
    _compactions: list[CompactionRow] = field(default_factory=list)
    _unmeasured: dict[object, int] = field(default_factory=dict)

    def finished(self, call, text: str, outcome: str) -> None:
        size = len(text)
        if not size:
            return
        self._sizes.append((call.where, call.tool, call.names, size))
        load = self._loads[(*call.where, call.session)]
        load[0] += 1
        load[1] += size
        if size > LARGE:
            load[2] += 1
            load[3] += size
        files = _files(call) if outcome == cs.OK else []
        if not files:
            return
        epoch = self._epochs[call.stream]
        earlier: int | None = None
        if text.startswith(UNCHANGED):
            earlier = epoch
        else:
            body = _body(call.where[2], text)
            if len(body) >= MIN_BODY:
                key = (call.stream, hash(body))
                earlier = self._seen.get(key)
                self._seen[key] = epoch
        again = int(earlier is not None)
        lost = int(again and earlier != epoch)
        load[4] += again
        load[5] += size * again
        load[6] += lost
        for path, name in files:
            read = self._reads[call.stream, path][(*call.where, call.session, name)]
            read[0] += 1
            read[1] += size if len(files) == 1 else 0
            read[2] += again
            read[3] += lost

    def compacted(
        self,
        stream: object,
        *,
        host: str,
        harness: str,
        session: str,
        day: str | None,
        cwd: str | None,
        before: object = None,
        after: object = None,
        seconds: float | None = None,
    ) -> None:
        self._epochs[stream] += 1
        if day is None:
            return
        tokens = [
            n if type(n) is int and 0 < n < 10**9 else None for n in (before, after)
        ]
        where = (day, host, harness, cs.folder_label(cwd))
        if tokens[1] is None:
            self._unmeasured[stream] = len(self._compactions)
        self._compactions.append(CompactionRow(*where, session, *tokens, seconds))

    def shrunk_to(self, stream: object, tokens: object) -> None:
        """The first size of the context that the log shows after a compaction."""
        at = self._unmeasured.pop(stream, None)
        if at is None or type(tokens) is not int or tokens <= 0:
            return
        row = self._compactions[at]
        if row.before is None or tokens < row.before:
            self._compactions[at] = row._replace(after=tokens)

    def rows(self) -> ContextRows:
        alone: dict[str, list[int]] = defaultdict(list)
        for _, _, names, size in self._sizes:
            if len(names) == 1:
                alone[names[0]].append(size)
        usual = {name: median(sizes) for name, sizes in alone.items()}
        groups: dict[tuple, list[int]] = defaultdict(lambda: [0] * 5)
        for where, tool, names, size in self._sizes:
            # A chain has one result, so give it to the command that prints most.
            main = max(names, key=lambda n: usual.get(n, 0)) if names else tool
            group = groups[(*where, "command" if names else "tool", main)]
            group[0] += 1
            group[1] += size
            if size > LARGE:
                group[2] += 1
                group[3] += size
            group[4] = max(group[4], size)
        reads: dict[tuple, list[int]] = defaultdict(lambda: [0] * 4)
        for days in self._reads.values():
            if sum(day[0] for day in days.values()) >= MANY_READS:
                for key, day in days.items():
                    _add(reads, key, day)
        return ContextRows(
            [SizeRow(*key, *group) for key, group in sorted(groups.items())],
            [LoadRow(*key, *load) for key, load in sorted(self._loads.items())],
            [ReadRow(*key, *read) for key, read in sorted(reads.items())],
            sorted(self._compactions, key=lambda row: row[:5]),
        )


# --- report -------------------------------------------------------------------


def _short(number: float | None) -> str:
    if number is None:
        return "-"
    if number >= 999_500:
        return f"{number / 1e6:.1f}M"
    return f"{number / 1000:.0f}k" if number >= 1000 else f"{number:.0f}"


def _middle(values: Iterable[int | None]) -> float | None:
    known = [value for value in values if value is not None]
    return median(known) if known else None


def _add(groups: dict, key: object, numbers: Iterable[int]) -> None:
    group = groups[key]
    for i, number in enumerate(numbers):
        group[i] += number


def headline(rows: ContextRows) -> list[str]:
    results = sum(row.results for row in rows.loads)
    if not results and not rows.compactions:
        return ["No tool results in this window."]
    chars = sum(row.chars for row in rows.loads)
    large = sum(row.large for row in rows.loads)
    large_chars = sum(row.large_chars for row in rows.loads)
    sessions = {row[1:3] + (row.session,) for row in rows.loads}
    shrunk = {row[1:3] + (row.session,) for row in rows.compactions}
    lines = [
        (
            f"{results:,} tool results put {_short(chars)} characters into context. "
            f"{large:,} were over {LARGE:,}"
        ),
        (
            f"characters: {cs._percent(large, results)} of the results, "
            f"{cs._percent(large_chars, chars)} of the text."
        ),
    ]
    if rows.compactions:
        lines.append(
            f"{len(rows.compactions):,} compactions in {len(shrunk):,} of "
            f"{len(sessions | shrunk):,} sessions."
        )
    again = sum(row.again for row in rows.loads)
    if again:
        lines.append(
            f"{again:,} reads returned what the agent had already read "
            f"({_short(sum(row.again_chars for row in rows.loads))} characters), "
            f"{sum(row.lost for row in rows.loads):,} of them after a compaction."
        )
    return lines


def size_table(rows: list[SizeRow], limit: int) -> list[str]:
    groups: dict[str, list[int]] = defaultdict(lambda: [0] * 4)
    largest: dict[str, int] = defaultdict(int)
    for row in rows:
        name = row.name if row.kind == "command" else f"{row.name} tool"
        _add(groups, name, row[6:10])
        largest[name] = max(largest[name], row.largest)
    total = sum(group[1] for group in groups.values())
    # By what the large results hold: many small ones leave nothing to change.
    ranked = sorted(groups.items(), key=lambda item: (-item[1][3], item[0]))
    return cs._table(
        ("Command or tool", "Large", "Of results", "Characters", "Of all text", "Largest"),
        [
            (name, f"{large:,}", cs._percent(large, results), _short(large_chars), cs._percent(large_chars, total), _short(largest[name]))
            for name, (results, _, large, large_chars) in ranked[:limit]
            if large
        ],
    )  # fmt: skip


def compaction_table(rows: list[CompactionRow]) -> list[str]:
    groups: dict[str, list[CompactionRow]] = defaultdict(list)
    for row in rows:
        groups[row.harness].append(row)
    table = []
    for harness, found in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0])):
        per_session: dict[tuple, int] = defaultdict(int)
        for row in found:
            per_session[row.host, row.session] += 1
        seconds = [row.seconds for row in found if row.seconds is not None]
        table.append(
            (
                harness, f"{len(found):,}", f"{len(per_session):,}", f"{max(per_session.values()):,}",
                _short(_middle(row.before for row in found)),
                _short(_middle(row.after for row in found)),
                cs._duration(sum(seconds)) if seconds else "-",
            )
        )  # fmt: skip
    return cs._table(
        ("Agent", "Compactions", "Sessions", "Most in one", "Tokens before", "Tokens after", "Time in all"),
        table,
    )  # fmt: skip


def read_table(rows: list[ReadRow], limit: int) -> list[str]:
    groups: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0] * 4)
    sessions: dict[tuple, dict[tuple, int]] = defaultdict(lambda: defaultdict(int))
    for row in rows:
        _add(groups, (row.file, row.folder), row[6:10])
        sessions[row.file, row.folder][row.host, row.session] += row.reads
    ranked = sorted(groups.items(), key=lambda item: (-item[1][1], item[0]))
    return cs._table(
        ("File", "Folder", "Reads", "Sessions", "Most in one", "Nothing new", "Characters"),
        [
            (*key, f"{reads:,}", f"{len(sessions[key]):,}", f"{max(sessions[key].values()):,}", f"{again:,}", _short(chars))
            for key, (reads, chars, again, _) in ranked[:limit]
        ],
        ("Folder",),
    )  # fmt: skip


def place_table(rows: ContextRows, limit: int, by_session: bool) -> list[str]:
    def key(row) -> tuple:
        if by_session:
            return cs.session_label(row.session), row.folder, row.harness
        return (f"{row.folder} ({row.harness})",)

    groups: dict[tuple, list[int]] = defaultdict(lambda: [0] * 5)
    days: dict[tuple, str] = {}
    for row in [*rows.loads, *rows.compactions]:
        days[key(row)] = min(days.get(key(row), row.date), row.date)
    for row in rows.loads:
        _add(groups, key(row), (row.chars, row.large_chars, row.again_chars, row.again))
    for row in rows.compactions:
        groups[key(row)][4] += 1
    ranked = sorted(
        groups.items(), key=lambda g: (-(g[1][1] + g[1][2]) if by_session else -g[1][0], g[0])
    )  # fmt: skip
    extra = ("Folder", "Agent", "From") if by_session else ()
    return cs._table(
        ("Session" if by_session else "Folder and agent", *extra, "Characters", "In large results", "Nothing new", "Compactions"),
        [
            (*place, *([days[place]] if extra else []), _short(chars), cs._percent(large, chars), f"{again:,}", f"{shrunk:,}")
            for place, (chars, large, _, again, shrunk) in ranked[:limit]
        ],
        extra,
    )  # fmt: skip


def gaps(rows: ContextRows) -> list[str]:
    """What the harnesses in this window do not log."""
    lines = []
    for label, column in (
        ("the size after a compaction", "after"),
        ("how long a compaction takes", "seconds"),
    ):
        known: dict[str, bool] = defaultdict(bool)
        for row in rows.compactions:
            known[row.harness] |= getattr(row, column) is not None
        silent = sorted(harness for harness, logged in known.items() if not logged)
        if silent:
            lines.append(f"Not logged by {', '.join(silent)}: {label}.")
    return lines


def summary(rows: ContextRows) -> list[str]:
    """Lines for the weekly report."""
    lines = []
    large = sum(row.large for row in rows.loads)
    if large:
        results = sum(row.results for row in rows.loads)
        share = cs._percent(
            sum(row.large_chars for row in rows.loads),
            sum(row.chars for row in rows.loads),
        )
        top = re.split(r"\s{2,}", size_table(rows.sizes, 1)[1].strip())[0]
        lines.append(
            f"Context: {large:,} of {results:,} tool results were over {LARGE:,} "
            f"characters and held {share} of the text, most of it from {top}."
        )
    if rows.compactions:
        sessions = {(row.host, row.harness, row.session) for row in rows.compactions}
        lines.append(
            f"{len(rows.compactions):,} compactions in {len(sessions):,} sessions."
        )
    return lines


def render(title: str, rows: ContextRows, limit: int, command: str | None) -> str:
    lines = [title, ""]
    if command:
        sections = [("Large results", size_table(rows.sizes, limit))]
    else:
        lines += headline(rows)
        sections = [
            (f"Results over {LARGE:,} characters", size_table(rows.sizes, limit)),
            ("Compactions", compaction_table(rows.compactions)),
            ("Files read again and again by one agent", read_table(rows.reads, limit)),
            ("Where", place_table(rows, limit, False)),
            ("Worst sessions, by large results and repeated reads", place_table(rows, limit, True)),
        ]  # fmt: skip
    for heading, table in sections:
        if len(table) > 1:
            lines.extend(["", heading, *table])
    notes = gaps(rows)
    return "\n".join([*lines, *([""] if notes else []), *notes]) + "\n"
