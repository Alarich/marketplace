"""How much context Claude Code sent again because its prompt cache was gone.

A request reads what the previous one of the same agent left in the cache. When
it reads much less, that context was written, and paid for, a second time.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, NamedTuple

import command_stats as cs

MIN_LOST = 5_000  # tokens; smaller drops are changed reminders and tool lists
MIN_SHARE = 0.2
COMPACTED = 0.7  # a context this much smaller was compacted, not lost
SHORT, LONG = 300, 3600  # seconds that Claude's two kinds of cache last

EXPIRED = "expired"
KEPT = "kept"  # a pause that only the 1-hour cache survived
UPDATED = "Claude Code was updated"
MODEL = "the model changed"
EARLY = "gone before it expired"
IDLE = "nothing, or a background job"
MAIN, SUBAGENT = "main", "subagent"


class LossRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    agent: str
    model: str
    lifetime: int
    reason: str
    waited: str  # the command or tool that ran during the pause
    pause: str  # "short" up to an hour, else "long"
    times: int
    tokens: int


class UseRow(NamedTuple):
    date: str
    host: str
    harness: str
    folder: str
    agent: str
    model: str
    lifetime: int
    requests: int
    written: int


class _Last(NamedTuple):
    clock: float
    model: str
    version: object
    lifetime: int
    cached: int
    total: int


@dataclass
class CacheRows:
    losses: list[LossRow] = field(default_factory=list)
    use: list[UseRow] = field(default_factory=list)

    def extend(self, other: CacheRows) -> None:
        self.losses.extend(other.losses)
        self.use.extend(other.use)


def _count(value: object) -> int:
    return value if type(value) is int and 0 < value < 1 << 40 else 0


@dataclass
class CacheLog:
    _last: dict[object, _Last] = field(default_factory=dict)
    _seen: set = field(default_factory=set)
    _use: dict[tuple, list[int]] = field(default_factory=lambda: defaultdict(lambda: [0, 0]))  # fmt: skip
    _pauses: list[tuple] = field(default_factory=list)

    def request(
        self,
        response: tuple,
        usage: dict,
        *,
        stream: object,
        where: tuple[str, str, str, str],
        agent: str,
        model: object,
        version: object,
        clock: float,
    ) -> None:
        """Count one response. A copy in a fork only says what was cached."""
        if (stream, response) in self._seen:
            return
        self._seen.add((stream, response))
        read = _count(usage.get("cache_read_input_tokens"))
        written = _count(usage.get("cache_creation_input_tokens"))
        total = read + written + _count(usage.get("input_tokens"))
        if not read + written:
            return
        name = cs.tool_name(model)
        split = usage.get("cache_creation")
        long = isinstance(split, dict) and _count(
            split.get("ephemeral_1h_input_tokens")
        )
        last = self._last.get(stream)
        lifetime = LONG if long else SHORT if written or not last else last.lifetime
        self._last[stream] = _Last(clock, name, version, lifetime, read + written, total)  # fmt: skip
        if response in self._seen:
            return
        self._seen.add(response)
        use = self._use[(*where, agent, name, lifetime)]
        use[0] += 1
        use[1] += written
        if last is None or total < last.total * COMPACTED:
            return
        pause = clock - last.clock
        lost = min(last.cached - read, written)
        if lost < max(MIN_LOST, last.cached * MIN_SHARE):
            if last.lifetime == LONG and SHORT <= pause < LONG:
                self._pause(where, agent, name, last, KEPT, stream, clock, min(read, last.cached))  # fmt: skip
            return
        if pause >= last.lifetime:
            reason = EXPIRED
        elif name != last.model:
            reason = MODEL
        elif version != last.version:
            reason = UPDATED
        else:
            reason = EARLY
        self._pause(where, agent, name, last, reason, stream, clock, lost)

    def _pause(self, where, agent, model, last, reason, stream, clock, tokens) -> None:
        self._pauses.append(
            (where, agent, model, last.lifetime, reason, stream, last.clock, clock, tokens)
        )  # fmt: skip

    def rows(self, calls: Iterable, usual: dict[str, float]) -> CacheRows:
        """`calls` are the finished calls of `failure_stats.CallLog`."""
        expired = {pause[5] for pause in self._pauses if pause[4] == EXPIRED}
        running: dict[object, list[tuple[float, float, str]]] = defaultdict(list)
        for call in calls:
            if call.stream in expired and call.clock is not None and call.seconds:
                name = max(call.names, key=lambda n: usual.get(n, 0.0), default=call.name)  # fmt: skip
                running[call.stream].append(
                    (call.clock - call.seconds, call.clock, name)
                )
        losses: dict[tuple, list[int]] = defaultdict(lambda: [0, 0])
        for where, agent, model, lifetime, reason, stream, start, end, tokens in self._pauses:  # fmt: skip
            waited = ""
            if reason == EXPIRED:
                during = max(
                    ((min(end, b) - max(start, a), name) for a, b, name in running[stream]),
                    default=(0.0, ""),
                )  # fmt: skip
                waited = during[1] if during[0] >= (end - start) / 2 else IDLE
            pause = "short" if end - start < LONG else "long"
            group = losses[(*where, agent, model, lifetime, reason, waited, pause)]
            group[0] += 1
            group[1] += tokens
        return CacheRows(
            [LossRow(*key, *numbers) for key, numbers in sorted(losses.items())],
            [UseRow(*key, *numbers) for key, numbers in sorted(self._use.items())],
        )


# --- prices -------------------------------------------------------------------


class Price(NamedTuple):
    short: float  # dollars per token written for 5 minutes
    long: float
    read: float


def load_prices(path: Path) -> dict[str, Price]:
    """Claude prices from aiusage's saved price list, empty without one."""
    try:
        models = json.loads(path.read_text(encoding="utf-8"))["models"]
        entries = list(models.items())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {}
    prices = {}
    for name, entry in entries:
        if not isinstance(entry, dict):
            continue
        rates = [
            entry.get(key)
            for key in (
                "cache_creation_input_token_cost",
                "cache_creation_input_token_cost_above_1hr",
                "cache_read_input_token_cost",
            )
        ]
        if all(isinstance(rate, (int, float)) and rate > 0 for rate in rates):
            prices[name] = Price(*rates)
    return prices


class Money:
    """A sum that remembers whether some of it had no price."""

    def __init__(self) -> None:
        self.dollars = 0.0
        self.unpriced = False

    def add(self, tokens: float, price: Price | None, rate) -> None:
        if price is None:
            self.unpriced = self.unpriced or bool(tokens)
        else:
            self.dollars += tokens * rate(price)

    def __str__(self) -> str:
        if self.unpriced:
            return f"≥${self.dollars:,.2f}" if self.dollars else "?"
        return f"${self.dollars:,.2f}"


def _written(lifetime: int):
    return lambda price: price.long if lifetime == LONG else price.short


def _wasted(lifetime: int):
    return lambda price: _written(lifetime)(price) - price.read


# --- report -------------------------------------------------------------------


def _tokens(count: int) -> str:
    return f"{count / 1e6:,.1f}M" if count >= 1e5 else f"{count / 1e3:,.1f}k"


def _waste(rows: list[LossRow]) -> list[LossRow]:
    return [row for row in rows if row.reason != KEPT]


def headline(found: CacheRows, prices: dict[str, Price]) -> list[str]:
    if not found.use:
        return ["No Claude Code requests in this window."]
    wasted, written = Money(), Money()
    lost = _waste(found.losses)
    for row in lost:
        wasted.add(row.tokens, prices.get(row.model), _wasted(row.lifetime))
    for row in found.use:
        written.add(row.written, prices.get(row.model), _written(row.lifetime))
    tokens = sum(row.tokens for row in lost)
    share = cs._percent(tokens, sum(row.written for row in found.use))
    return [
        (
            f"The cache was lost {sum(row.times for row in lost):,} times. {_tokens(tokens)} "
            f"tokens were sent again, {share} of all that was written to it."
        ),
        (
            f"That cost {wasted} more than reading them from the cache. All cache writes "
            f"cost {written}."
        ),
    ]


def _group(rows: list[LossRow], key, prices) -> list[tuple]:
    groups: dict[tuple, list] = defaultdict(lambda: [0, 0, Money(), Counter()])
    for row in rows:
        group = groups[key(row)]
        group[0] += row.times
        group[1] += row.tokens
        group[2].add(row.tokens, prices.get(row.model), _wasted(row.lifetime))
        group[3][row.waited or row.reason] += row.tokens
    ranked = sorted(groups.items(), key=lambda item: (-item[1][1], item[0]))
    return [
        (*names, f"{times:,}", _tokens(tokens), str(money), why.most_common(1)[0][0])
        for names, (times, tokens, money, why) in ranked
    ]


def _lifetime(seconds: int) -> str:
    return "1 hour" if seconds == LONG else "5 minutes"


def lifetime_table(found: CacheRows, prices: dict[str, Price]) -> list[str]:
    """What each kind of agent paid, and would have paid with the other lifetime."""
    table = []
    for agent, lifetime in sorted({(row.agent, row.lifetime) for row in found.use}):
        use = [r for r in found.use if (r.agent, r.lifetime) == (agent, lifetime)]
        rows = [r for r in found.losses if (r.agent, r.lifetime) == (agent, lifetime)]
        now, other, wasted = Money(), Money(), Money()
        to = SHORT if lifetime == LONG else LONG
        for row in use:
            price = prices.get(row.model)
            now.add(row.written, price, _written(lifetime))
            other.add(row.written, price, _written(to))
        for row in rows:
            price = prices.get(row.model)
            if row.reason == KEPT:
                other.add(row.tokens, price, _wasted(to))
                continue
            wasted.add(row.tokens, price, _wasted(lifetime))
            if lifetime == SHORT and row.reason == EXPIRED and row.pause == "short":
                other.add(-row.tokens, price, _wasted(to))
        table.append(
            (
                agent, _lifetime(lifetime), f"{sum(r.requests for r in use):,}",
                f"{sum(r.times for r in _waste(rows)):,}", str(wasted), str(now), str(other),
            )
        )  # fmt: skip
    return cs._table(
        ("Agent", "Cache lasts", "Requests", "Lost", "Wasted", "Writes cost", "With the other one"),
        table,
        ("Cache lasts",),
    )  # fmt: skip


def render(title: str, found: CacheRows, prices: dict[str, Price], limit: int) -> str:
    lines = [title, "", *headline(found, prices)]
    lost = _waste(found.losses)
    expired = [row for row in lost if row.reason == EXPIRED]
    numbers = ("Times", "Sent again", "Wasted")
    sections = []
    if found.use:
        sections.append(("By agent and cache", lifetime_table(found, prices)))
    if lost:
        why = [row[:-1] for row in _group(lost, lambda r: (r.reason, r.agent), prices)]
        sections.append(("Why it was lost", cs._table(("Reason", "Agent", *numbers), why, ("Agent",))))  # fmt: skip
    if expired:
        waits = [row[:-1] for row in _group(expired, lambda r: (r.waited, r.agent), prices)]  # fmt: skip
        sections.append(("What ran while it expired", cs._table(("Command or tool", "Agent", *numbers), waits[:limit], ("Agent",))))  # fmt: skip
    if lost:
        folders = _group(lost, lambda r: (r.folder,), prices)
        sections.append(("Where", cs._table(("Folder", *numbers, "Main reason"), folders[:limit])))  # fmt: skip
    for heading, table in sections:
        lines.extend(["", heading, *table])
    return "\n".join(lines) + "\n"
