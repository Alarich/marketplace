"""Usage in the session-archive mirror: which files to read, and how to combine them.

The mirror is a second copy of session logs, so its requests are compared with
those of the live logs before anything is counted. See docs/accounting.md,
Session archive. This module reads no transcript and never writes to the mirror.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date as date_type
from pathlib import Path
from typing import Iterator

import aidt_paths
import zstd_stream

ARCHIVE_TOOL = "session-archive"
# Each tool's folder below hosts/<host>/, and the live folder it mirrors.
SESSION_FOLDERS = {
    "claude": ("projects", "~/.claude/projects"),
    "codex": ("harnesses/codex/sessions", "~/.codex/sessions"),
    "copilot": ("harnesses/copilot/sessions", "~/.copilot/session-state"),
    "opencode": ("harnesses/opencode/latest", ""),
    "pi": ("harnesses/pi/sessions", "~/.pi/agent/sessions"),
    "pi-codex": ("harnesses/pi/sessions", "~/.pi/agent/sessions"),
}
SNAPSHOT = "opencode.db.gz"
KEPT_SNAPSHOT = re.compile(r"opencode-kept-[0-9a-f]{16}\.db\.gz")
# The Claude desktop app keeps copies of its SSH sessions in such projects.
COPY_PROJECT = "ssh-"
# Logs written this recently are still on the host that wrote them.
RECENT_SECS = 14 * 86400
JOB_BYTES = 48_000_000
JOB_FILES = 400


@dataclass(frozen=True)
class ArchivedFile:
    host: str  # the mirror's folder name for the host
    relative: str  # path below the session folder, without .gz
    path: str
    size: int
    mtime_ns: int
    copy: bool = False

    @property
    def key(self) -> str:
        """A file's name in the database, without its private path."""
        text = f"{self.host}\n{self.relative}"
        return hashlib.sha256(os.fsencode(text)).hexdigest()[:24]

    def written_at(self) -> float:
        """When the session was last written, or archived if that is unknown."""
        archived = self.mtime_ns / 1e9
        try:
            return min(archived, int(_sidecar(self.path, "source-mtime")) / 1e9)
        except (OSError, ValueError):
            return archived

    def has_live_original(self, tool: str) -> bool:
        """Whether this machine still has this log, at least as long."""
        folder = SESSION_FOLDERS[tool][1]
        if tool == "copilot" and os.environ.get("COPILOT_HOME"):
            folder = os.path.join(os.environ["COPILOT_HOME"], "session-state")
        if not folder:
            return False
        live = os.path.join(os.path.expanduser(folder), self.relative)
        try:
            size = int(_sidecar(self.path, "size"))
        except (OSError, ValueError):
            return False
        for path in (live, f"{live}.zst") if tool == "codex" else (live,):
            try:
                info = os.lstat(path)
                if not stat.S_ISREG(info.st_mode):
                    continue
                length: int | None = info.st_size
                if path.endswith(".zst"):
                    with open(path, "rb") as handle:
                        header = handle.read(zstd_stream.HEADER_BYTES)
                    length = zstd_stream.content_size(header)
            except OSError:
                continue
            return length is not None and length >= size
        return False


def _sidecar(path: str, suffix: str) -> str:
    with open(f"{path}.{suffix}", encoding="ascii") as handle:
        return handle.read(64).strip()


def host_slug(name: str) -> str:
    """The folder name session-archive gives a host."""
    slug = re.sub(r"[^a-z0-9-]+", "-", name.strip().lower()).strip("-")
    return slug or "unknown"


def archive_root() -> Path:
    """The mirror's folder, from session-archive's own config if it names one."""
    config = aidt_paths.default_config(ARCHIVE_TOOL)
    try:
        sinks = json.loads(config.read_text(encoding="utf-8")).get("sinks")
    except (OSError, ValueError, AttributeError):
        sinks = None
    for sink in sinks if isinstance(sinks, list) else ():
        if (
            isinstance(sink, dict)
            and sink.get("type") == "local"
            and sink.get("enabled", True) is not False
        ):
            path = sink.get("path")
            if isinstance(path, str) and path.strip():
                return aidt_paths.resolve_in(config.parent, path)
            break
    return aidt_paths.data_dir(ARCHIVE_TOOL)


def _walk(folder: str, failures: Counter) -> Iterator[os.DirEntry]:
    """Regular files below a folder, in a fixed order, without following links."""
    try:
        with os.scandir(folder) as scan:
            entries = sorted(scan, key=lambda entry: entry.name)
    except FileNotFoundError:
        return
    except OSError:
        failures["unreadable archive folders"] += 1
        return
    for entry in entries:
        if entry.is_dir(follow_symlinks=False):
            yield from _walk(entry.path, failures)
        elif entry.is_file(follow_symlinks=False):
            yield entry


def list_files(root: Path, tool: str, failures: Counter) -> list[ArchivedFile]:
    """Every archived session file of one tool."""
    files = []
    try:
        with os.scandir(root / "hosts") as scan:
            hosts = sorted(e.name for e in scan if e.is_dir(follow_symlinks=False))
    except FileNotFoundError:
        return []
    except OSError:
        failures["unreadable archive folders"] += 1
        return []
    for host in hosts:
        base = str(root / "hosts" / host)
        parts = SESSION_FOLDERS[tool][0].split("/")
        linked = False
        for part in parts:
            base = os.path.join(base, part)
            linked = linked or os.path.islink(base)
        if linked:
            failures["unreadable archive folders"] += 1
            continue
        for entry in _walk(base, failures):
            if tool == "opencode":
                if entry.name != SNAPSHOT and not KEPT_SNAPSHOT.fullmatch(entry.name):
                    continue
            elif not entry.name.endswith(".jsonl.gz"):
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                failures["unreadable archived files"] += 1
                continue
            relative = os.path.relpath(entry.path, base)[: -len(".gz")]
            files.append(
                ArchivedFile(
                    host=host,
                    relative=relative,
                    path=entry.path,
                    size=info.st_size,
                    mtime_ns=info.st_mtime_ns,
                    copy=tool == "claude" and relative.startswith(COPY_PROJECT),
                )
            )
    # The latest OpenCode snapshot has the most complete copy of a message.
    files.sort(key=lambda f: (f.host, f.copy, KEPT_SNAPSHOT.search(f.path) is not None))
    return files


def split_jobs(files: list[ArchivedFile]) -> list[list[ArchivedFile]]:
    """Batches that one reader handles, each from one host and kind of project."""
    jobs: list[list[ArchivedFile]] = []
    size = 0
    for file in files:
        previous = jobs[-1][-1] if jobs else None
        if (
            previous is None
            or (previous.host, previous.copy) != (file.host, file.copy)
            or size + file.size > JOB_BYTES
            or len(jobs[-1]) >= JOB_FILES
        ):
            jobs.append([])
            size = 0
        jobs[-1].append(file)
        size += file.size
    return jobs


class Requests:
    """The requests of all sources, each once, with the sources that hold it."""

    def __init__(self) -> None:
        self.sources: list[tuple[str, bool]] = []  # host slug, copied project
        self.supported: set[str] = set()
        self._requests: dict[str, dict] = {}
        self._keys: dict[str, str] = {}  # second key -> first key

    def add(self, source: tuple[str, bool], live: bool, item: list) -> None:
        key, alias, date, session, parts, shape = item
        if source not in self.sources:
            self.sources.append(source)
        bit = 1 << self.sources.index(source)
        key = self._keys.get(key, key)
        if alias is not None:
            if key not in self._requests and alias in self._keys:
                self._keys[key] = key = self._keys[alias]
            self._keys.setdefault(alias, key)
        known = self._requests.get(key)
        if known is None:
            self._requests[key] = {
                "date": date,
                "live": bit if live else 0,  # the sources whose live logs have it
                "session": session,
                "parts": parts,
                "shape": shape,
                "sources": bit,
            }
            return
        known["sources"] |= bit
        known["live"] |= bit if live else 0
        # A copy can stop before the response was complete.
        if _tokens(parts) > _tokens(known["parts"]):
            known["parts"] = parts
        if not known["live"] and date < known["date"]:
            known["date"] = date
        for counter, count in shape.items():
            known["shape"][counter] = max(known["shape"].get(counter, 0), count)

    def by_date(self) -> dict[str, list[dict]]:
        dates: dict[str, list[dict]] = defaultdict(list)
        for request in self._requests.values():
            dates[request["date"]].append(request)
        return dates


def _tokens(parts: list) -> tuple[int, int]:
    return (
        sum(_part_tokens(part) for part in parts),
        sum(part[5] for part in parts),
    )


@dataclass
class DayRow:
    """Usage of one host, provider and model on one day."""

    counts: list[int]
    shape: Counter

    @property
    def tokens(self) -> int:
        return sum(self.counts[:3]) + self.counts[4]


@dataclass
class DayPlan:
    # Rows above the stored ones: (host name, provider, model) -> row
    rows: dict[tuple[str, str, str], DayRow]
    # Such rows that may repeat usage stored under a host in `unclear_hosts`.
    withheld: dict[tuple[str, str, str], DayRow]
    unclear: int  # tokens left out for that reason
    unclear_hosts: list[str]
    repeated: int  # tokens that the stored rows already count more than once


def _part_tokens(part: list) -> int:
    return sum(part[2:5]) + part[6]


@dataclass
class DayTotals:
    """Tokens per provider and model that the sources have for one day."""

    everything: dict[str, Counter]  # by host slug
    live: dict[str, Counter]  # by host slug, live logs only
    total: Counter  # each request once


def tally(requests: list[dict], sources: list[tuple[str, bool]]) -> DayTotals:
    totals = DayTotals(defaultdict(Counter), defaultdict(Counter), Counter())
    slugs: dict[int, set[str]] = {}
    for request in requests:
        for part in request["parts"]:
            model, tokens = (part[0], part[1]), _part_tokens(part)
            totals.total[model] += tokens
            for mask, target in (
                (request["sources"], totals.everything),
                (request["live"], totals.live),
            ):
                if mask not in slugs:
                    slugs[mask] = {
                        slug for i, (slug, _) in enumerate(sources) if mask >> i & 1
                    }
                for slug in slugs[mask]:
                    target[slug][model] += tokens
    return totals


def moved_across_midnight(
    stored: dict[str, dict[str, Counter]],
    found: dict[str, dict[str, Counter]],
    first_day: str,
) -> dict[tuple[str, str, tuple[str, str]], int]:
    """Tokens of a day that its host's rows may count on a day next to it.

    Rows collected on a host in another time zone use that zone's dates, while
    the archive is read with this machine's. A day then has too few tokens and
    the one before or after it too many. `stored` and `found` map a host slug
    and date to tokens per provider and model.
    """
    moved: Counter = Counter()
    for slug, old_days in stored.items():
        new_days = found.get(slug, {})
        days = sorted(set(old_days) | set(new_days))
        if not days:
            continue
        models = {
            m for table in (old_days, new_days) for c in table.values() for m in c
        }
        for step in (1, -1):
            for model in models:
                surplus, previous = 0, None
                for day in days[::step]:
                    has = new_days.get(day, {}).get(model, 0)
                    number = date_type.fromisoformat(day).toordinal()
                    if previous is None:
                        # Nothing is known about the day before the first one.
                        surplus = has if step > 0 and day <= first_day else 0
                    elif abs(number - previous) != 1:
                        surplus = 0
                    previous = number
                    surplus = min(surplus, has)
                    if surplus:
                        moved[day, slug, model] += surplus
                    counts = old_days.get(day, {}).get(model, 0)
                    surplus = max(0, surplus + counts - has)
    return moved


def plan_day(
    date: str,
    requests: list[dict],
    sources: list[tuple[str, bool]],
    totals: DayTotals,
    stored: dict[str, dict[tuple[str, str], int]],
    moved: dict[tuple[str, str, tuple[str, str]], int],
    names: dict[str, str],
) -> DayPlan:
    """Compare one day of one tool with its stored rows.

    `stored` maps a host name to its tokens per provider and model, and `names`
    a host slug to the name its new rows get. A stored row does not say which
    requests it counts. Its total does when it equals that of everything the
    host has, or of its live logs. Any other total leaves it open.
    """
    aliases: dict[str, list[str]] = defaultdict(list)
    old: dict[str, Counter] = defaultdict(Counter)
    for name, models in sorted(stored.items()):
        aliases[host_slug(name)].append(name)
        old[host_slug(name)].update(models)
    everything, live, total = totals.everything, totals.live, totals.total
    order = sorted(
        range(len(sources)),
        key=lambda i: (sources[i][0] not in aliases, sources[i][1], i),
    )
    counted: dict[tuple[str, str, str], DayRow] = {}
    sessions = set()
    repeated: Counter = Counter()  # stored under several hosts already
    unclear: Counter = Counter()
    unclear_hosts: set[str] = set()
    for request in requests:
        main = (request["parts"][0][0], request["parts"][0][1])
        having, perhaps, holders = [], [], []
        for i in order:
            slug = sources[i][0]
            if not request["sources"] >> i & 1 or slug in holders:
                continue
            holders.append(slug)
            tokens = old[slug][main]
            if not tokens:
                continue
            if tokens == everything[slug][main]:
                having.append(slug)
            elif tokens != live[slug][main]:
                perhaps.append(slug)
            elif any(request["live"] >> k & 1 and sources[k][0] == slug for k in order):
                having.append(slug)
        if not having and len(perhaps) > 1:
            unclear_hosts.update(perhaps)
            for part in request["parts"]:
                unclear[part[0], part[1]] += _part_tokens(part)
            continue
        slug = (having or perhaps or holders)[0]
        for index, part in enumerate(request["parts"]):
            provider, model, *counts = part
            repeated[provider, model] += _part_tokens(part) * max(0, len(having) - 1)
            row = counted.setdefault(
                (slug, provider, model), DayRow([0] * 5, Counter())
            )
            row.counts = [a + b for a, b in zip(row.counts, counts, strict=False)]
            if index:
                continue
            row.shape.update(request["shape"])
            session = (slug, provider, model, request["session"])
            if request["session"] and session not in sessions:
                sessions.add(session)
                row.shape["sessions"] += 1

    def display(slug: str) -> str:
        return aliases[slug][0] if aliases[slug] else names.get(slug, slug)

    left_out = 0
    raised: dict[tuple[str, str], dict] = defaultdict(dict)
    for (slug, provider, model), row in counted.items():
        missing = row.tokens - old[slug][provider, model]
        elsewhere = moved.get((date, slug, (provider, model)), 0)
        if missing > 0 and not elsewhere:
            raised[provider, model][slug] = row
        elif missing > elsewhere:
            left_out += missing - elsewhere
            unclear_hosts.add(slug)
    blockers = {
        slug
        for slug, models in old.items()
        if any(tokens > everything[slug][model] for model, tokens in models.items())
        # Two spellings of one host: no telling which row to raise.
        or (len(aliases[slug]) > 1 and any(slug in rows for rows in raised.values()))
    }
    rows, withheld = {}, {}
    for key in set(raised) | set(unclear):
        stored_tokens = sum(models[key] for models in old.values())
        # Whatever the stored rows count, no more than this can be missing.
        missing = total[key] + repeated[key] - stored_tokens
        added = 0
        for slug, row in raised[key].items():
            added += row.tokens - old[slug][key]
            rows[(display(slug), *key)] = row
        if added > missing or (added and blockers):
            for slug in raised[key]:
                name = (display(slug), *key)
                withheld[name] = rows.pop(name)
            if missing:  # otherwise the stored rows add up to the same usage
                left_out += added
                unclear_hosts |= blockers or {s for s in old if old[s][key]}
        elif missing > added:
            left_out += min(unclear[key], missing - added)
    if not left_out:
        unclear_hosts.clear()
    return DayPlan(
        rows,
        withheld,
        left_out,
        sorted(n for slug in unclear_hosts for n in aliases[slug] or [display(slug)]),
        sum(repeated.values()),
    )


def read_items(path: str) -> Iterator:
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            yield json.loads(line)
