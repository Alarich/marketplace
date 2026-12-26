"""How one day of archived requests is compared with the stored rows."""

from __future__ import annotations

import pytest

from test_aiusage_accounting import load_aiusage

DAY = "2026-04-20"
M = ("anthropic", "claude-m")


@pytest.fixture(scope="module")
def source():
    return load_aiusage().archive_source


def request(key, tokens, model="claude-m", *, session="s", date=DAY, extra=()):
    """One request with `tokens` input tokens, and more parts for other models."""
    parts = [["anthropic", model, tokens, 0, 0, 0, 0]]
    parts += [["anthropic", name, count, 0, 0, 0, 0] for name, count in extra]
    return [key, None, date, session, parts, {"assistant_turns": 1}]


def plan(source, held, stored, moved=(), names=()):
    """`held` lists (host, live, request); `stored` maps a name to its tokens."""
    requests = source.Requests()
    for host, live, item in held:
        requests.add((host, False), live, item)
    items = requests.by_date().get(DAY, [])
    day = source.tally(items, requests.sources)
    old = {name: {M: tokens} for name, tokens in stored.items()}
    return source.plan_day(
        DAY, items, requests.sources, day, old, dict(moved), dict(names)
    )


def tokens(rows):
    return {host: row.tokens for (host, *_model), row in rows.items()}


def test_requests_no_row_counts_are_added_under_their_host(source):
    shared = request("r1", 100)
    result = plan(
        source,
        [
            ("a", True, shared),
            ("a", False, shared),
            ("b", False, shared),
            ("b", False, request("r2", 7)),
        ],
        {},
        names={"b": "Host B"},
    )
    assert tokens(result.rows) == {"a": 100, "Host B": 7}
    assert (result.withheld, result.unclear, result.repeated) == ({}, 0, 0)
    assert result.unclear_hosts == []


def test_a_lower_row_is_raised_to_all_the_host_has(source):
    held = [("a", False, request("r1", 100)), ("a", False, request("r2", 40))]
    assert tokens(plan(source, held, {"A": 100}).rows) == {"A": 140}
    assert plan(source, held, {"A": 140}).rows == {}


@pytest.mark.parametrize(
    ("other", "unclear", "hosts"),
    [
        (100, 0, []),  # the same usage under another name
        (130, 100, ["other"]),
        (30, 100, ["other"]),
    ],
)
def test_usage_that_another_host_may_count_is_withheld(source, other, unclear, hosts):
    result = plan(source, [("a", False, request("r1", 100))], {"other": other})
    assert result.rows == {}
    assert tokens(result.withheld) == {"a": 100}
    assert (result.unclear, result.unclear_hosts) == (unclear, hosts)


def test_two_spellings_of_a_host_are_not_raised(source):
    result = plan(
        source, [("my-host", False, request("r1", 100))], {"My host": 10, "my-host": 5}
    )
    assert result.rows == {}
    assert result.unclear == 85
    assert result.unclear_hosts == ["My host", "my-host"]


def test_a_request_counted_under_two_hosts_is_repeated(source):
    shared = request("r1", 100)
    held = [("a", False, shared), ("b", False, shared), ("c", False, shared)]
    result = plan(source, held, {"a": 100, "b": 100, "c": 100})
    assert (result.rows, result.withheld) == ({}, {})
    assert (result.repeated, result.unclear) == (200, 0)


def test_a_request_that_either_host_may_count_is_unclear(source):
    shared = request("r1", 100)
    held = [("a", False, shared), ("b", False, shared)]
    held += [(host, False, request(f"own-{host}", 10)) for host in "ab"]
    # 120 tokens in all, 30 of them stored, and neither total explains itself.
    result = plan(source, held, {"a": 15, "b": 15})
    assert result.rows == {}
    assert (result.unclear, result.unclear_hosts) == (90, ["a", "b"])


def test_a_row_that_equals_the_live_logs_counts_only_those(source):
    held = [("a", True, request("r1", 100)), ("a", False, request("r2", 40))]
    pruned = request("r3", 9)
    held += [("a", False, pruned), ("b", False, pruned)]
    # Host b has the pruned request alone, so its row of 9 is that request.
    result = plan(source, held, {"a": 100, "b": 9})
    assert tokens(result.rows) == {"a": 140}
    assert (result.repeated, result.unclear) == (0, 0)


def test_usage_filed_on_the_next_day_is_not_added(source):
    held = [("a", False, request("r1", 100))]
    for elsewhere, unclear in ((100, 0), (120, 0), (30, 70)):
        moved = {(DAY, "a", M): elsewhere}
        result = plan(source, held, {}, moved=moved)
        assert result.rows == {}
        assert result.unclear == unclear


def test_sessions_and_counters_belong_to_the_first_model(source):
    held = [
        ("a", False, request("r1", 100, extra=[("advisor", 5)])),
        ("a", False, request("r2", 10)),
        ("a", False, request("r3", 1, session="t")),
        ("a", False, request("r4", 1, session=None)),
    ]
    rows = {key[2]: row for key, row in plan(source, held, {}).rows.items()}
    assert rows["claude-m"].counts == [112, 0, 0, 0, 0]
    assert rows["claude-m"].shape == {"assistant_turns": 4, "sessions": 2}
    assert rows["advisor"].counts == [5, 0, 0, 0, 0]
    assert not rows["advisor"].shape


def test_copies_of_a_request_become_one(source):
    requests = source.Requests()
    first = ["k1", "alias", "2026-04-21", "s", [[*M, 1, 2, 3, 1, 4]], {"tool_uses": 2}]
    fuller = ["k2", "alias", DAY, "s", [[*M, 1, 9, 3, 1, 4]], {"tool_uses": 1}]
    requests.add(("a", False), False, first)
    requests.add(("b", False), False, fuller)
    requests.add(("b", False), False, first)
    ((date, (request_,)),) = requests.by_date().items()
    assert date == DAY  # the earlier one, as long as no live log has it
    assert request_["parts"] == [[*M, 1, 9, 3, 1, 4]]
    assert request_["shape"] == {"tool_uses": 2}
    assert request_["sources"] == 0b11
    # 1-hour writes are part of the writes: 1 + 9 + 3 + 4
    total = source.tally([request_], requests.sources)
    assert total.total == {M: 17}
    assert total.everything == {"a": {M: 17}, "b": {M: 17}}
    assert total.live == {}


@pytest.mark.parametrize(
    ("stored", "found", "moved"),
    [
        # 30 tokens of the 20th were filed one day early, or one day late.
        ({"19": 130, "20": 50}, {"19": 100, "20": 80}, {"20": 30}),
        ({"19": 70, "20": 110}, {"19": 100, "20": 80}, {"19": 30}),
        # A day too far away, or one that explains its tokens, moves nothing.
        ({"18": 130, "20": 50}, {"18": 100, "20": 80}, {}),
        ({"19": 100, "20": 50}, {"19": 100, "20": 80}, {}),
        # No more than the day has.
        ({"19": 500}, {"19": 100, "20": 80}, {"20": 80}),
    ],
)
def test_tokens_next_to_midnight_are_matched(source, stored, found, moved):
    def by_day(counts):
        return {
            f"2026-04-{day}": source.Counter({M: count})
            for day, count in counts.items()
        }

    result = source.moved_across_midnight(
        {"a": by_day(stored)}, {"a": by_day(found)}, "2026-04-01"
    )
    assert result == {(f"2026-04-{day}", "a", M): n for day, n in moved.items()}
