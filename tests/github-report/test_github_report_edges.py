"""Limits, windows, caches and errors at their exact edges."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from test_github_report_flow import (
    FAKE_GH,
    FakeClock,
    load_github_report,
    report_json,
    run_cli,
    state_reports_dir,
    write_config,
)

REPO = "example-org/example-repo"
PROJECT = {"id": "1001", "name": REPO, "full_name": REPO}
REPORT = ("report", "--user", "dev-one", "--days", "7")


@pytest.fixture
def module():
    return load_github_report()


@pytest.fixture
def config(module, tmp_path, monkeypatch):
    monkeypatch.delenv("GH_HOST", raising=False)
    monkeypatch.setenv("GITHUB_REPORT_TODAY", "2026-02-10")
    return module.load_config(str(write_config(tmp_path)))


def answering(module, answer):
    """A provider whose `api` calls go to `answer`, and the endpoints it was asked."""
    asked = []

    class Provider(module.GhProvider):
        def api(self, endpoint):
            asked.append(endpoint)
            reply = answer(endpoint)
            if isinstance(reply, Exception):
                raise reply
            return reply

    return Provider(str(FAKE_GH), 5), asked


def param(endpoint, name):
    return urllib.parse.parse_qs(endpoint.split("?", 1)[1])[name][0]


# Arithmetic


@pytest.mark.parametrize(
    ("values", "pct", "expected"),
    [
        ([7.0], 90, 7.0),
        ([2.0, 1.0], 50, 1.5),
        ([30.0, 0.0, 20.0, 10.0], 25, 7.5),
        ([30.0, 0.0, 20.0, 10.0], 90, 27.0),
        ([1.0, 2.0, 4.0], 0, 1.0),
        ([1.0, 2.0, 4.0], 100, 4.0),
    ],
)
def test_percentiles_interpolate_between_neighbours(module, values, pct, expected):
    assert module._percentile(values, pct) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("created", "merged", "hours"),
    [
        ("2026-02-01T10:00:00Z", "2026-02-01T10:00:00Z", 0.0),
        ("2026-02-01T10:00:00Z", "2026-02-02T11:30:00Z", 25.5),
        ("2026-02-01T10:00:00+02:00", "2026-02-01T10:00:00Z", 2.0),
        ("2026-02-01T10:00:00Z", "2026-02-01T09:59:59Z", None),
        ("2026-02-01T10:00:00Z", None, None),
        (None, "2026-02-01T10:00:00Z", None),
        ("yesterday", "2026-02-01T10:00:00Z", None),
    ],
)
def test_cycle_time_in_hours(module, created, merged, hours):
    assert module._cycle_hours(created, merged) == hours


@pytest.mark.parametrize(
    ("value", "prefix", "shown"),
    [
        (0, "+", "0"),
        (0, "-", "0"),
        (1, "+", "+1"),
        (1, "-", "-1"),
        (1, "", "1"),
        (-1234567, "+", "-1,234,567"),
        (-5, "", "-5"),
    ],
)
def test_signs_of_shown_numbers(module, value, prefix, shown):
    assert module._fmt_num(value, prefix) == shown


def test_day_ranges_include_both_ends(module):
    assert module._generate_dates("2028-02-28", "2028-03-01") == [
        "2028-02-28",
        "2028-02-29",
        "2028-03-01",
    ]
    assert module._generate_dates("2026-02-02", "2026-02-01") == []
    assert module._shift_day("2026-03-01", -1) == "2026-02-28"


# Search and paging


def search_reply(total, count, incomplete=False):
    return {
        "total_count": total,
        "items": [{}] * count,
        "incomplete_results": incomplete,
    }


def test_search_splits_only_past_the_cap_and_leaves_no_gap(module):
    def answer(endpoint):
        span = param(endpoint, "q").rsplit(":", 1)[1]
        since, until = span.split("..")
        if (since, until) == ("2026-02-01", "2026-02-10"):
            return search_reply(1001, 100)
        # The later half is flagged by GitHub, which taints the whole result.
        return search_reply(1, 1, incomplete=since == "2026-02-06")

    provider, asked = answering(module, answer)
    found = provider.search("issues", "type:pr", "created", "2026-02-01", "2026-02-10")
    assert found == ([{}, {}], True)
    assert [param(e, "q").rsplit(":", 1)[1] for e in asked] == [
        "2026-02-01..2026-02-10",
        "2026-02-01..2026-02-05",
        "2026-02-06..2026-02-10",
    ]


def test_search_reads_exactly_the_cap_without_splitting(module):
    provider, asked = answering(module, lambda _: search_reply(1000, 100))
    items, incomplete = provider.search(
        "issues", "q", "created", "2026-02-01", "2026-02-10"
    )
    assert (len(items), incomplete) == (1000, False)
    assert [param(e, "page") for e in asked] == [str(n) for n in range(1, 11)]
    assert {param(e, "per_page") for e in asked} == {"100"}


def test_search_stops_at_ten_short_pages_and_says_so(module):
    provider, asked = answering(module, lambda _: search_reply(1000, 99))
    items, incomplete = provider.search(
        "issues", "q", "created", "2026-02-01", "2026-02-10"
    )
    assert (len(items), incomplete, len(asked)) == (990, True, 10)


@pytest.mark.parametrize("flagged", ["1", "2"])
def test_one_flagged_search_page_makes_the_result_incomplete(module, flagged):
    provider, _ = answering(
        module, lambda e: search_reply(200, 100, param(e, "page") == flagged)
    )
    items, incomplete = provider.search(
        "issues", "q", "created", "2026-02-01", "2026-02-10"
    )
    assert (len(items), incomplete) == (200, True)


@pytest.mark.parametrize(
    "reply",
    [
        [],
        {"total_count": 1},
        {"items": []},
        {"items": [], "total_count": -1},
        {"items": [], "total_count": True},
        {"items": [1], "total_count": 1},
    ],
)
def test_malformed_search_replies_are_errors_and_not_zero_results(module, reply):
    provider, _ = answering(module, lambda _: reply)
    with pytest.raises(module.ProviderError):
        provider.search("issues", "q", "created", "2026-02-01", "2026-02-10")


def test_a_full_last_page_is_followed_by_another_request(module):
    provider, asked = answering(
        module, lambda e: [{}] * (100 if param(e, "page") == "1" else 0)
    )
    assert len(provider.api_paginated("items?state=all")) == 100
    assert asked == [
        "items?state=all&per_page=100&page=1",
        "items?state=all&per_page=100&page=2",
    ]


def test_the_page_limit_fails_unless_a_partial_read_is_allowed(module):
    provider, asked = answering(module, lambda _: [{}] * 100)
    with pytest.raises(module.ProviderSafetyError):
        provider.api_paginated("items", max_pages=2)
    assert len(asked) == 2
    assert len(provider.api_paginated("items", max_pages=2, strict=False)) == 200
    assert len(asked) == 4
    with pytest.raises(module.ProviderSafetyError):
        provider.api_paginated("items", max_pages=2, probe_limit=True)
    assert len(asked) == 7


# Provider errors


def script(tmp_path, stdout="", stderr="", code=0):
    (tmp_path / "out").write_text(stdout, encoding="utf-8")
    (tmp_path / "err").write_text(stderr, encoding="utf-8")
    gh = tmp_path / "gh"
    gh.write_text(
        f"#!/bin/sh\ncat '{tmp_path}/out'\ncat '{tmp_path}/err' >&2\nexit {code}\n"
    )
    gh.chmod(0o755)
    return str(gh)


@pytest.mark.parametrize(
    ("stderr", "kind", "status"),
    [
        ("gh: Forbidden (HTTP 403)", "ProviderUnavailableError", 403),
        ("gh: Not Found (HTTP 404)", "ProviderUnavailableError", 404),
        ("gh: Git Repository is empty. (HTTP 409)", "ProviderUnavailableError", 409),
        ("gh: Unavailable (HTTP 451)", "ProviderUnavailableError", 451),
        ("gh: Bad credentials (HTTP 401)", "ProviderError", 401),
        ("gh: odd (HTTP 499)", "ProviderError", 499),
        ("gh: Server Error (HTTP 500)", "ProviderTransientError", 500),
        ("error connecting to example.invalid", "ProviderTransientError", None),
        ("gh: stream error (HTTP 422)", "ProviderError", 422),
        ("something else", "ProviderError", None),
        ("gh: Too Many Requests (HTTP 429)", "ProviderRateLimitError", 429),
        # A pull request title can hold these words. Only a 403 counts.
        ("gh: rate limit (HTTP 404)", "ProviderUnavailableError", 404),
    ],
)
def test_failed_calls_are_classified_by_status(module, tmp_path, stderr, kind, status):
    provider = module.GhProvider(script(tmp_path, stderr=stderr, code=1), 5)
    with pytest.raises(module.ProviderError) as caught:
        provider._run_once(["api", "x"], endpoint="x")
    assert type(caught.value).__name__ == kind
    assert caught.value.status == status
    assert str(caught.value) == f"provider failed for x: {stderr}"


@pytest.mark.parametrize(
    ("message", "primary"),
    [
        ("API rate limit exceeded for user ID 1.", True),
        ("You have exceeded a secondary rate limit.", False),
    ],
)
def test_only_the_primary_limit_waits_for_its_reset(module, tmp_path, message, primary):
    gh = script(tmp_path, stderr=f"gh: {message} (HTTP 403)", code=1)
    with pytest.raises(module.ProviderRateLimitError) as caught:
        module.GhProvider(gh, 5)._run_once(["api", "x"], endpoint="x")
    assert caught.value.primary is primary


def test_graphql_keeps_what_no_error_touched(module, tmp_path):
    reply = {
        "data": {"p0": {"n": 1}, "p1": None},
        "errors": [{"path": ["p1", "pullRequest"], "message": "Could not resolve"}],
    }
    gh = script(tmp_path, json.dumps(reply), "gh: Could not resolve", 1)
    assert module.GhProvider(gh, 5).graphql("query {}") == {"p0": {"n": 1}}

    for errors in ([{"message": "bad query"}], "broken", [{"path": []}]):
        gh = script(tmp_path, json.dumps({"data": {"p0": 1}, "errors": errors}))
        with pytest.raises(module.ProviderError, match="GraphQL error"):
            module.GhProvider(gh, 5).graphql("query {}")
    with pytest.raises(module.ProviderError, match="no GraphQL data"):
        module.GhProvider(script(tmp_path, '{"data": null}'), 5).graphql("query {}")


@pytest.mark.parametrize(
    ("error", "primary"),
    [
        ({"type": "RATE_LIMITED", "message": "slow down"}, True),
        ({"type": "RATE_LIMIT"}, True),
        ({"message": "API rate limit exceeded"}, True),
        ({"message": "secondary rate limit"}, False),
        ({"type": "RATE_LIMITED", "message": "secondary rate limit"}, False),
        ({"type": "NOT_FOUND", "message": "no such pull request"}, None),
    ],
)
def test_graphql_limits_in_a_successful_reply(module, error, primary):
    limited = module._graphql_rate_limit({"data": {}, "errors": [{}, error]})
    assert (limited and limited.primary) is primary


def test_missing_program_and_empty_reply(module, tmp_path):
    with pytest.raises(module.ProviderError, match="provider command failed for user"):
        module.GhProvider(str(tmp_path / "none"), 5).api("user")
    assert module.GhProvider(script(tmp_path), 5).api("user") is None


def test_retries_after_server_errors_are_limited_per_run(module, tmp_path):
    provider = module.GhProvider(script(tmp_path, stderr="(HTTP 502)", code=1), 5)
    sleeps = []
    provider.sleep = sleeps.append
    for _ in range(6):
        with pytest.raises(module.ProviderTransientError):
            provider.api("x")
    assert sleeps == [2, 8] * 5


def test_graphql_server_errors_are_not_retried(module, tmp_path):
    provider = module.GhProvider(script(tmp_path, stderr="(HTTP 502)", code=1), 5)
    sleeps = []
    provider.sleep = sleeps.append
    with pytest.raises(module.ProviderTransientError):
        provider.graphql("query {}")
    assert sleeps == []


def limited_provider(module, resets):
    provider = module.GhProvider(str(FAKE_GH), 5)
    clock = FakeClock()
    provider.clock, provider.sleep = clock.time, clock.sleep
    provider._run_once = lambda args, endpoint: {
        "resources": {name: {"reset": clock.now + at} for name, at in resets.items()}
    }
    return provider, clock


def test_wait_for_the_reset_of_the_limit_that_was_hit(module):
    provider, _ = limited_provider(module, {"core": 10, "search": 20, "graphql": -50})
    waits = [
        provider._rate_limit_reset_wait(endpoint)
        for endpoint in ("repos/a/b", "search/issues?q=x", "graphql")
    ]
    assert waits == [11, 21, 1]
    provider, _ = limited_provider(module, {})
    assert provider._rate_limit_reset_wait("repos/a/b") is None


def test_waits_that_overlap_use_the_budget_once(module):
    provider, clock = limited_provider(module, {})
    error = module.ProviderRateLimitError("limited", 403, False)
    assert provider._rate_limit_pause("x", error, 0) == 60
    assert provider._rate_limit_pause("x", error, 0) == 60  # Another thread, same time.
    clock.now += 30
    assert provider._rate_limit_pause("x", error, 0) == 60  # 30 seconds longer.
    assert provider._rate_limit_pause("x", error, 4) is None
    # 90 of 600 seconds are used. A wait of 480 ends 420 after the running pause.
    assert provider._rate_limit_pause("x", error, 3) == 480
    clock.now += 480
    assert provider._rate_limit_pause("x", error, 1) is None
    assert provider._rate_limit_pause("x", error, 0) == 60


def test_the_wait_budget_can_be_used_to_the_last_second(module):
    provider, _ = limited_provider(module, {"core": 599})
    error = module.ProviderRateLimitError("limited", 403, True)
    assert provider._rate_limit_pause("x", error, 0) == 600
    provider, _ = limited_provider(module, {"core": 600})
    assert provider._rate_limit_pause("x", error, 0) is None


def test_values_are_computed_once_per_run_unless_they_failed(module):
    provider = module.GhProvider(str(FAKE_GH), 5)
    barrier = threading.Barrier(4)
    calls = []

    def compute():
        time.sleep(0.05)  # long enough for the other threads to ask too
        calls.append(1)

    def ask(_):
        barrier.wait(10)
        return provider.memoized("key", compute)

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(ask, range(4))) == [None] * 4
    assert calls == [1]

    def fail():
        raise module.ProviderError("synthetic")

    with pytest.raises(module.ProviderError):
        provider.memoized("other", fail)
    assert provider.memoized("other", lambda: 5) == 5


# Events, repositories and commits


def test_a_day_is_final_six_hours_after_its_end(module, tmp_path):
    path = tmp_path / "2026-02-10.json"
    path.write_text("[]")
    settled = datetime(2026, 2, 11, 6, tzinfo=timezone.utc).timestamp()
    for read, final in ((settled - 1, False), (settled, True)):
        os.utime(path, (read, read))
        assert module._day_is_final(path, "2026-02-10") is final


def test_events_are_read_once_and_only_for_days_that_can_change(
    module, config, tmp_path
):
    folder = tmp_path / "events"
    for day in ("2026-02-07", "2026-02-08"):
        module._dump_json(folder / f"{day}.json", [])
    feed = [
        {"id": 1, "created_at": "2026-02-08T23:59:59Z"},
        {"id": 2, "created_at": "2026-02-09T00:00:00Z"},
        {"id": 3, "created_at": "2026-02-07T10:00:00Z"},
    ]
    provider, asked = answering(module, lambda _: feed + [{}] * 97)
    builder = module.UserReportBuilder(config, provider, quiet=True)
    dates = ["2026-02-07", "2026-02-08", "2026-02-09"]
    # The first refreshed day is read again although its file is final.
    assert builder._fetch_events(dates, "2026-02-08", "dev-one", tmp_path) == (2, 1)
    saved = [json.loads((folder / f"{day}.json").read_text()) for day in dates]
    assert saved == [[], [feed[0]], [feed[1]]]
    assert len(asked) == 3
    assert builder._fetch_events(dates[:1], "2026-02-08", "dev-one", tmp_path) == (0, 1)
    assert len(asked) == 3


def test_recent_days_are_read_again_in_a_real_run(
    module, tmp_path, monkeypatch, config
):
    floors = []
    builder = module.UserReportBuilder(config, module.GhProvider(str(FAKE_GH), 5), True)
    fetch = builder._fetch_events

    def note(dates, floor, *args):
        floors.append((dates[0], dates[-1], floor))
        return fetch(dates, floor, *args)

    monkeypatch.setattr(builder, "_fetch_events", note)
    builder.build("dev-one", 7)
    builder.build("dev-one", 7, previous=True)
    assert floors == [
        ("2026-02-04", "2026-02-10", "2026-02-08"),
        ("2026-01-28", "2026-02-03", "2026-02-08"),
    ]


def test_cached_lookup_expires_at_its_age(module, tmp_path, monkeypatch):
    path = tmp_path / "x.json"
    module._dump_json(path, {"n": 1})
    os.utime(path, (1000, 1000))
    provider, asked = answering(module, lambda _: {"n": 2})
    for now, expected in ((1099.0, 1), (1100.0, 2)):
        monkeypatch.setattr(module.time, "time", lambda now=now: now)
        assert module._static_fetch(provider, path, "x", max_age=100) == {"n": expected}
    assert asked == ["x"]


def test_two_names_of_one_repository_are_one_project(module, config, tmp_path):
    def answer(endpoint):
        name = endpoint.split("/", 1)[1]
        if name == "example-org/closed":
            return module.ProviderUnavailableError("synthetic", 403)
        if name == "example-org/gone":
            return module.ProviderUnavailableError("synthetic", 404)
        if name == "example-org/old-name":
            name = "Example-Org/New-Name"
        return {"id": len(name), "full_name": name, "fork": name.startswith("dev-one")}

    provider, _ = answering(module, answer)
    builder = module.UserReportBuilder(config, provider, quiet=True)
    events = [
        {"type": "PullRequestReviewEvent", "repo": {"name": "Example-Org/New-Name"}},
        {"type": "WatchEvent", "repo": {"name": "example-org/starred"}},
        {"type": "PushEvent", "repo": None},
    ]
    module._dump_json(tmp_path / "events" / "2026-02-09.json", events)
    (tmp_path / "events" / "2026-02-10.json").write_text("broken")
    dates = ["2026-02-08", "2026-02-10", "2026-02-09"]
    found = builder._aggregate_events(
        dates, tmp_path, {"example-org/old-name", "dev-one/x", "example-org/gone"}
    )
    assert found == [
        {
            "id": "20",
            "name": "Example-Org/New-Name",
            "full_name": "Example-Org/New-Name",
            "fork": False,
            "aliases": {"example-org/new-name", "example-org/old-name"},
        },
        {
            "id": "9",
            "name": "dev-one/x",
            "full_name": "dev-one/x",
            "fork": True,
            "aliases": {"dev-one/x"},
        },
    ]
    assert builder.missing_repos == {"example-org/gone"}
    assert not builder.incomplete
    builder._aggregate_events([], tmp_path, {"example-org/closed"})
    assert builder.incomplete


def raw_commit(sha, committed=None, authored="2026-02-01T10:00:00Z"):
    committer = {"date": committed} if committed else None
    return {
        "sha": sha,
        "commit": {"author": {"date": authored}, "committer": committer},
    }


def test_commits_land_on_the_day_they_were_committed(module, config, tmp_path):
    commits = [
        raw_commit("aaaaaaa", "2026-02-02T00:00:00Z"),
        raw_commit("bbbbbbb"),
        raw_commit("ccccccc", "2026-02-02T23:59:59Z"),
    ]
    provider, asked = answering(module, lambda _: commits)
    builder = module.UserReportBuilder(config, provider, quiet=True)
    dates = ["2026-02-01", "2026-02-02", "2026-02-03"]
    assert builder._fetch_commits([PROJECT], dates, "dev-one", tmp_path) == [PROJECT]
    folder = tmp_path / "commits" / "1001"
    saved = {
        day: [c["id"] for c in json.loads((folder / f"{day}.json").read_text())]
        for day in dates
    }
    assert saved == {
        "2026-02-01": ["bbbbbbb"],
        "2026-02-02": ["aaaaaaa", "ccccccc"],
        "2026-02-03": [],
    }
    # A window inside the one already read needs no request, a wider one does.
    for wanted, requests in ((dates[1:], 1), (dates, 1), (["2026-01-31", *dates], 2)):
        builder._fetch_commits([PROJECT], wanted, "dev-one", tmp_path)
        assert len(asked) == requests
    builder._fetch_commits([PROJECT], [*dates, "2026-02-04"], "dev-one", tmp_path)
    assert len(asked) == 3


def test_a_copied_commit_belongs_to_the_repository_that_is_no_fork(
    module, config, tmp_path
):
    fork = {"id": "1", "full_name": "a-first/copy", "fork": True}
    source = {"id": "2", "full_name": "z-last/source", "fork": False}
    for number, shas in (("1", ["aaa", "bbb"]), ("2", ["aaa", "aaa"])):
        module._dump_json(
            tmp_path / "commits" / number / "2026-02-01.json", [{"id": x} for x in shas]
        )
    builder = module.UserReportBuilder(config, module.GhProvider("gh", 5), quiet=True)
    rows = builder._window_commits(
        [fork, source], ["2026-02-01", "2026-02-02"], tmp_path
    )
    assert [(p["id"], len(raw), [c["id"] for c in own]) for p, raw, own in rows] == [
        ("2", 2, ["aaa"]),
        ("1", 2, ["bbb"]),
    ]


# Lines of a commit


def lines_of(module, config, tmp_path, files, stats, **limits):
    reply = {
        "sha": "abc1234",
        "stats": {"additions": stats[0], "deletions": stats[1]},
        "files": [
            {"filename": name, "additions": add, "deletions": delete}
            for name, add, delete in files
        ],
    }
    provider, _ = answering(module, lambda _: reply)
    builder = module.UserReportBuilder(config, provider, quiet=True)
    found = builder._commit_lines_filtered(
        PROJECT,
        {"id": "abc1234"},
        tmp_path,
        ["*.md", "dist/*"],
        limits.get("threshold", 0),
    )
    return found, builder.filtered_lines_incomplete


FILES = [("a.py", 5, 1), ("b.md", 3, 2), ("dist/x/y.js", 1, 4)]


@pytest.mark.parametrize(
    ("threshold", "filtered"), [(0, (5, 1)), (15, (5, 1)), (16, (9, 7)), (17, (9, 7))]
)
def test_commits_up_to_the_threshold_are_not_filtered(
    module, config, tmp_path, threshold, filtered
):
    found = lines_of(module, config, tmp_path, FILES, (9, 7), threshold=threshold)
    assert found == ((9, 7, *filtered, None), False)


@pytest.mark.parametrize("stats", [(10, 7), (9, 8)])
def test_files_that_do_not_add_up_are_reported(module, config, tmp_path, stats):
    found, short = lines_of(module, config, tmp_path, FILES, stats)
    assert found == (*stats, stats[0] - 4, stats[1] - 6, None)
    assert short


def test_filtered_lines_never_fall_below_zero(module, config, tmp_path):
    found, _ = lines_of(module, config, tmp_path, [("a.md", 5, 6)], (4, 5))
    assert found == (4, 5, 0, 0, None)


def test_excluded_commits_count_no_lines_and_need_no_request(module, config, tmp_path):
    config.quality.excluded_commits = {"abc1234": "generated"}
    provider, asked = answering(module, lambda _: None)
    builder = module.UserReportBuilder(config, provider, quiet=True)
    sha = "ABC1234def"
    assert builder._fetch_commit_stats(PROJECT, sha, tmp_path) == (0, 0, "generated")
    filtered = builder._commit_lines_filtered(PROJECT, {"id": sha}, tmp_path, [], 0)
    assert filtered == (0, 0, 0, 0, "generated")
    assert asked == []
    assert builder._excluded_reason("abc1235") is None


def test_file_pages_stop_at_githubs_limit(module, config, tmp_path):
    def answer(endpoint):
        page = param(endpoint, "page")
        files = [{"filename": f"{page}/{n}", "additions": 1} for n in range(100)]
        return {"sha": "abc1234", "stats": {"additions": 3500}, "files": files}

    provider, asked = answering(module, answer)
    builder = module.UserReportBuilder(config, provider, quiet=True)
    detail = builder._commit_detail(PROJECT, "abc1234", tmp_path)
    assert len(detail["files"]) == 3000
    assert [param(e, "page") for e in asked] == [str(n) for n in range(1, 31)]


# Reviews and discussion


def test_graphql_reviews_equal_their_rest_form(module):
    def connection(*nodes):
        return {"pageInfo": {"hasNextPage": False}, "nodes": list(nodes)}

    def node(kind, login, **more):
        return {"author": {"__typename": kind, "login": login}, **more}

    at = "2026-02-10T09:00:00Z"
    found = module._compact_connection(
        connection(
            node("User", "dev-two", state="APPROVED", submittedAt=at),
            node("Bot", "helper", state="COMMENTED", submittedAt=at),
            node("Bot", "other[bot]", state="PENDING", submittedAt=None),
        ),
        reviews=True,
    )
    assert found == [
        {"login": "dev-two", "type": "User", "state": "APPROVED", "submitted_at": at},
        {
            "login": "helper[bot]",
            "type": "Bot",
            "state": "COMMENTED",
            "submitted_at": at,
        },
        {"login": "other[bot]", "type": "Bot", "state": "PENDING", "submitted_at": ""},
    ]
    for state, submitted in ((None, at), ("APPROVED", None)):
        broken = node("User", "dev-two", state=state, submittedAt=submitted)
        assert module._compact_connection(connection(broken), reviews=True) is None


@pytest.mark.parametrize(
    ("count", "comments", "sizes"),
    [
        (1, False, []),
        (1, True, [1]),
        (2, False, [2]),
        (21, False, [20]),
        (41, True, [20, 20, 1]),
    ],
)
def test_pull_requests_are_asked_for_in_batches(module, config, count, comments, sizes):
    queries = []

    class Provider(module.GhProvider):
        def graphql(self, query):
            queries.append(query)
            return {}

    builder = module.UserReportBuilder(config, Provider("gh", 5), quiet=True)
    builder._prefetch_discussion(
        [(PROJECT, n + 1, None) for n in range(count)], comments=comments
    )
    assert [query.count("pullRequest(") for query in queries] == sizes


def test_the_newest_state_of_a_pull_request_found_twice_is_used(
    module, config, tmp_path
):
    def item(updated, state, repo=REPO):
        return {
            "number": 1,
            "repository_url": f"https://api.example.invalid/repos/{repo}",
            "state": state,
            "created_at": "2026-02-01T00:00:00Z",
            "updated_at": updated,
        }

    items = [
        item("2026-02-03T00:00:00Z", "closed", REPO.upper()),
        item("2026-02-02T00:00:00Z", "open"),
        item("2026-02-02T00:00:00Z", "open", "example-org/second"),
    ]
    provider, _ = answering(module, lambda _: {"total_count": 3, "items": items})
    builder = module.UserReportBuilder(config, provider, quiet=True)
    found = builder._search_activity(
        tmp_path, "authored", "issues", "q", "created", "2026-02-01", "2026-02-10", 10
    )
    assert [(row["repo"], row["state"]) for row in found] == [
        (REPO.upper(), "closed"),
        ("example-org/second", "open"),
    ]


@pytest.mark.parametrize("kind", ["ProviderSafetyError", "ProviderRateLimitError"])
def test_limits_while_reading_discussion_end_the_run(module, config, tmp_path, kind):
    error = module.ProviderSafetyError("synthetic")
    if kind == "ProviderRateLimitError":
        error = module.ProviderRateLimitError("synthetic", 429, False)
    provider, _ = answering(module, lambda _: error)
    builder = module.UserReportBuilder(config, provider, quiet=True)
    with pytest.raises(type(error)):
        builder._fetch_pr_notes(PROJECT, 1, tmp_path)


def test_partial_discussion_is_not_saved(module, config, tmp_path):
    def answer(endpoint):
        if "/comments" in endpoint:
            return module.ProviderError("synthetic")
        return [
            {"user": {"login": "dev-two"}, "state": state}
            for state in ("PENDING", "COMMENTED")
        ]

    provider, _ = answering(module, answer)
    builder = module.UserReportBuilder(config, provider, quiet=True)
    assert builder._fetch_pr_notes(PROJECT, 1, tmp_path) == [
        {"login": "dev-two", "type": "", "kind": "review"}
    ]
    assert builder.incomplete
    assert not list(tmp_path.glob("static/notes_*"))


# Freshness and saved reports


@pytest.mark.parametrize(
    ("age", "fresh"), [(0, True), (86399, True), (86400, False), (-1, False)]
)
def test_a_sync_is_fresh_for_a_day(module, config, monkeypatch, age, fresh):
    now = datetime(2026, 2, 10, 12, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(module, "datetime", Clock)
    key = module._sync_key(config, "dev-one", 7, False)
    stamp = (now - timedelta(seconds=age)).replace(tzinfo=None)
    # A stamp without a zone is UTC.
    for text in (stamp.isoformat(), f"{stamp.isoformat()}Z"):
        module._dump_json(config.paths.lastsync, {"entries": {key: text}})
        assert module._is_fresh(config, "dev-one", 7, False) is fresh
    for other in (("dev-two", 7, False), ("dev-one", 8, False), ("dev-one", 7, True)):
        assert not module._is_fresh(config, *other)
    assert not module._is_fresh(config, "dev-one", 7, False, previous=True)
    assert not module._is_fresh(config, "dev-one", 7, False, run_date="2026-02-11")
    module._dump_json(config.paths.lastsync, {"entries": {key: "soon"}})
    assert not module._is_fresh(config, "dev-one", 7, False)


def save_report(module, config, *, previous=False, quality=None, **changes):
    report = {
        "metadata": {"until": "2026-02-03" if previous else "2026-02-10"},
        "totals": {},
    }
    report["metadata"].update(changes.pop("metadata", {}))
    report["totals"].update(changes.pop("totals", {}))
    if quality is not None:
        report["quality"] = quality
    path = module._report_path(config, "dev-one", 7, previous=previous)
    module._dump_json(path, report)


FILTERED = {"commit_filter_globs": "*.md,dist/*", "commit_filter_threshold": 5}
SCANNED = {"revert_scanned_prs": 0}


@pytest.mark.parametrize(
    ("saved", "asked", "ready"),
    [
        ({}, {}, True),
        ({"metadata": {"incomplete": True}}, {}, False),
        ({"metadata": {"incomplete": True}}, {"allow_incomplete": True}, True),
        ({"metadata": {"until": "2026-02-09"}}, {}, False),
        ({}, {"quality": True}, False),
        ({"quality": {}}, {"quality": True}, False),
        ({"quality": SCANNED}, {"quality": True}, True),
        ({"quality": SCANNED}, {}, True),
        ({"totals": FILTERED}, {}, False),
        ({}, {"exclude_globs": ["*.md"]}, False),
        (
            {"totals": FILTERED},
            {"exclude_globs": ["dist/*", "*.md"], "exclude_threshold": 5},
            True,
        ),
        (
            {"totals": FILTERED},
            {"exclude_globs": ["*.md", "dist/*"], "exclude_threshold": 6},
            False,
        ),
        (
            {"totals": FILTERED},
            {"exclude_globs": ["*.md"], "exclude_threshold": 5},
            False,
        ),
        (
            {"totals": {"commit_filter_globs": "*.md"}},
            {"exclude_globs": ["*.md"]},
            True,
        ),
        (
            {"totals": {**FILTERED, "commit_filter_threshold": "5"}},
            {"exclude_globs": ["*.md", "dist/*"], "exclude_threshold": 5},
            True,
        ),
        (
            {"totals": {**FILTERED, "commit_filter_threshold": 5.0}},
            {"exclude_globs": ["*.md", "dist/*"], "exclude_threshold": 5},
            False,
        ),
    ],
)
def test_saved_reports_are_reused_only_for_the_same_question(
    module, config, saved, asked, ready
):
    save_report(module, config, **saved)
    question = {"quality": False, **asked}
    assert module._report_ready(config, "dev-one", 7, **question) is ready
    # A report needs both windows.
    assert not module._reports_ready(config, "dev-one", 7, **question)
    save_report(module, config, previous=True)
    assert module._reports_ready(config, "dev-one", 7, **question) is ready
    save_report(module, config, previous=True, metadata={"incomplete": True})
    both = module._reports_ready(config, "dev-one", 7, **question)
    assert both is (ready and "allow_incomplete" in asked)


@pytest.mark.parametrize("broken", ["previous", "current"])
def test_sync_fails_when_one_window_fails(
    module, config, tmp_path, monkeypatch, broken, capsys
):
    build = module.UserReportBuilder.build
    built = []

    def one_fails(self, *args, previous=False, **kwargs):
        built.append("previous" if previous else "current")
        if built[-1] == broken:
            raise module.ProviderError("synthetic failure")
        return build(self, *args, previous=previous, **kwargs)

    monkeypatch.setattr(module.UserReportBuilder, "build", one_fails)
    command = [
        "sync",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--config",
        str(config.source),
    ]
    assert module.main(command) == 1
    # The other window is still updated, and only it counts as fresh.
    assert built == ["previous", "current"]
    assert "sync failed for dev-one: synthetic failure" in capsys.readouterr().err
    module._resolve_host(config, module.GhProvider(str(FAKE_GH), 5))
    fresh = {
        "previous": module._is_fresh(config, "dev-one", 7, False, previous=True),
        "current": module._is_fresh(config, "dev-one", 7, False),
    }
    assert fresh == {"previous": True, "current": True, broken: False}


def test_second_sync_uses_the_saved_windows(tmp_path):
    path = write_config(tmp_path)
    log = tmp_path / "gh.log"
    env = {"FAKE_GH_LOG": str(log)}
    command = ("sync", "--user", "dev-one", "--days", "7")
    first = run_cli(path, *command, env=env)
    assert (first.returncode, first.stdout) == (0, "")
    log.unlink()
    second = run_cli(path, *command, env=env)
    assert second.returncode == 0
    assert second.stderr.count("local sync state is fresh") == 2
    assert log.read_text().splitlines() == ["api user"]
    quiet = run_cli(path, *command, "--quiet", env=env)
    assert (quiet.returncode, quiet.stderr) == (0, "")


def test_threshold_and_quality_are_kept_in_the_saved_report(tmp_path):
    path = write_config(tmp_path)
    result = run_cli(path, *REPORT, "--exclude-threshold", "10")
    assert result.returncode == 0, result.stderr
    totals = report_json(path, "dev-one")["totals"]
    assert totals["commit_filter_threshold"] == 10
    # 101aaa0001 changes 12 lines and is filtered, 101ccc0003 changes 8.
    assert totals["commit_lines_added_filtered"] == 14
    raised = run_cli(path, *REPORT, "--exclude-threshold", "12")
    assert "| Lines added (filtered) | +18 |" in raised.stdout


# Rendering


def test_missing_windows_show_a_dash_and_not_zero(module, config):
    text = module.render_report(config, "dev-one", 7, True, run_date="2026-02-10")
    values = [
        line.rsplit("|", 2)[1].strip()
        for line in text.splitlines()
        if line.startswith("| ") and "---" not in line and "Metric" not in line
    ]
    # 9 current, 8 previous, 8 changes and 10 quality rows.
    assert values == ["—"] * 35
    save_report(module, config, totals={"merged_prs": 3})
    text = module.render_report(config, "dev-one", 7, False, run_date="2026-02-10")
    assert text.count("| Merged PRs | 3 |") == 1
    assert text.count("| Merged PRs | — |") == 2


@pytest.mark.parametrize("previous", [False, True])
def test_partial_data_is_announced_for_either_window(module, config, previous):
    marks = {"incomplete": True, "missing_repos": 1, "filtered_lines_incomplete": True}
    save_report(module, config, previous=not previous)
    save_report(module, config, previous=previous, metadata=marks)
    text = module.render_report(config, "dev-one", 7, False, run_date="2026-02-10")
    assert "activity results are incomplete" in text
    assert "no longer see are left out" in text
    # Only the current window is filtered.
    assert ("omitted some file stats" in text) is not previous


def churn(added, deleted):
    return {
        "totals": {
            "commit_lines_added": added,
            "commit_lines_deleted": deleted,
            "commit_net_lines": added - deleted,
        }
    }


@pytest.mark.parametrize(
    ("current", "prior", "ratio", "survival"),
    [
        (None, churn(10, 5), "—", "—"),
        (churn(0, 5), churn(10, 5), "—", "—"),
        (churn(1, 0), None, "0.00", "100%"),
        (churn(100, 25), churn(0, 5), "0.25", "75%"),
        (
            churn(100, 25),
            churn(1, 1),
            "0.25 (prev 1.00, -0.75)",
            "75% (prev 0%, +75pp)",
        ),
        (
            churn(100, 150),
            churn(10, 5),
            "1.50 (prev 0.50, +1.00)",
            "-50% (prev 50%, -100pp)",
        ),
    ],
)
def test_churn_and_survival(module, current, prior, ratio, survival):
    assert module._churn_cell(current, prior, "ratio") == ratio
    assert module._churn_cell(current, prior, "survival") == survival


def test_repository_table_without_filter(module):
    rows = [
        {
            "repo_name": "b/two",
            "non_merge_commits": 1,
            "lines_added": 5,
            "lines_deleted": 9,
        },
        {
            "repo_name": "a/one",
            "non_merge_commits": 2,
            "lines_added": 5,
            "lines_deleted": 1,
        },
        {"repo_name": "c/three", "non_merge_commits": 1200, "lines_added": 6},
    ]
    table = module.render_project_table({"commits": rows})
    assert table[3:] == [
        "| # | Repository | Commits | +Adds | -Dels | Net |",
        "| ---: | --- | ---: | ---: | ---: | ---: |",
        "| 1 | c/three | 1,200 | +6 | 0 | +6 |",
        "| 2 | a/one | 2 | +5 | -1 | +4 |",
        "| 3 | b/two | 1 | +5 | -9 | -4 |",
        "| — | **TOTAL** | **1,203** | **+16** | **-10** | **+6** |",
    ]


def test_daily_chart_without_filter(module):
    daily = {
        "2026-02-02": {"add": 3, "del": 1, "commits": 1},
        "2026-02-01": {"add": 6, "del": 2, "commits": 2},
        "2026-02-03": {"add": 0, "del": 0, "commits": 0},
    }
    chart = module.render_loc_chart({"daily_lines": daily}, width=10)
    assert [line.split() for line in chart[6:-1]] == [
        ["2026-02-01", "2", "+6", "-2", "+4", "█" * 10],
        ["2026-02-02", "1", "+3", "-1", "+2", "█" * 5],
        ["2026-02-03", "0", "0", "0", "0", "·"],
    ]
    assert chart[4].split() == ["Date", "Commits", "+Adds", "-Dels", "Net", "Trend"]
    idle = module.render_loc_chart({"daily_lines": {"2026-02-03": daily["2026-02-03"]}})
    assert idle[6].split() == ["2026-02-03", "0", "0", "0", "0", "·"]


# Settings, commands and exit codes


@pytest.mark.parametrize(
    ("section", "value", "message"),
    [
        ("provider", [], "provider must be an object"),
        ("provider", {"command": ""}, "provider.command must be a non-empty string"),
        ("provider", {"timeout_sec": 0}, "provider.timeout_sec must be a positive"),
        ("provider", {"timeout_sec": "5"}, "provider.timeout_sec must be a positive"),
        ("quality", {"excluded_commits": {"abc123": "x"}}, "commit SHA prefixes"),
        ("quality", {"excluded_commits": {"f" * 41: "x"}}, "commit SHA prefixes"),
        ("quality", {"excluded_commits": {"abc1234": 1}}, "values must be strings"),
        ("quality", {"ticket_regex": 5}, "quality.ticket_regex must be a string"),
        ("quality", {"ticket_regex": "("}, "quality.ticket_regex is not a valid regex"),
        ("quality", {"release_title_patterns": "x"}, "must be a string array"),
        ("quality", {"release_title_patterns": ["("]}, "is not a valid regex"),
        ("quality", {"review_bot_usernames": [1]}, "must be a string array"),
        ("logging", {"enabled": 1}, "logging.enabled must be a boolean"),
    ],
)
def test_invalid_settings_name_the_key(module, tmp_path, section, value, message):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({section: value}))
    with pytest.raises(module.ConfigError, match=message):
        module.load_config(str(path))


def test_valid_settings_at_their_limits(module, tmp_path):
    path = tmp_path / "config.json"
    excluded = {"ABCDEF1": "short", "f" * 40: "full"}
    raw = {
        "provider": {"timeout_sec": 1},
        "quality": {"excluded_commits": excluded, "review_bot_usernames": None},
        "paths": {"data_dir": "state", "log_dir": ""},
    }
    path.write_text(json.dumps(raw))
    config = module.load_config(str(path))
    assert config.provider_timeout == 1
    assert config.quality.excluded_commits == {"abcdef1": "short", "f" * 40: "full"}
    assert config.quality.review_bot_usernames == set()
    assert config.logging_enabled is False
    assert config.paths.cache_dir == tmp_path / "state" / "cache"
    assert config.paths.reports_dir == tmp_path / "state" / "reports"
    assert config.paths.log_dir == tmp_path / "state" / "logs"
    assert config.paths.lastsync == tmp_path / "state" / ".lastsync"
    assert config.overrides == [
        "provider.timeout_sec",
        "quality.excluded_commits",
        "paths.data_dir",
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (None, "run `github-report init --config"),
        ("{", "invalid JSON"),
        ("[]", "root must be"),
    ],
)
def test_unusable_config_file_ends_with_exit_2(tmp_path, text, message):
    path = tmp_path / "config.json"
    if text is not None:
        path.write_text(text)
    for command in ("doctor", "sync", "report"):
        result = run_cli(path, command)
        assert result.returncode == 2
        assert message in result.stderr
        assert result.stdout == ""


def test_paths_prints_every_location(module, tmp_path):
    path = write_config(tmp_path)
    result = run_cli(path, "paths")
    data = tmp_path / "data"
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        f"config: {path}",
        f"data: {data}",
        f"cache: {data / 'cache'}",
        f"reports: {data / 'reports'}",
        f"logs: {tmp_path / 'logs'}",
        f"lastsync: {data / '.lastsync'}",
        f"provider-command: {FAKE_GH}",
        f"state-namespace: {state_reports_dir(path).name}",
    ]


def test_init_creates_private_folders_and_keeps_an_existing_config(tmp_path):
    env = {
        "AI_DEV_TOOLS_CONFIG_HOME": str(tmp_path / "config"),
        "AI_DEV_TOOLS_DATA_HOME": str(tmp_path / "share"),
    }
    path = tmp_path / "config" / "github-report" / "config.json"
    data = tmp_path / "share" / "github-report"
    data.mkdir(parents=True)
    data.chmod(0o755)
    first = run_cli(None, "init", env=env)
    assert first.returncode == 0, first.stderr
    assert first.stdout == f"created config: {path}\ncreated data dir: {data}\n"
    modes = {
        folder.name: folder.stat().st_mode & 0o777 for folder in [data, *data.iterdir()]
    }
    assert modes == dict.fromkeys(("github-report", "cache", "reports", "logs"), 0o700)
    again = run_cli(None, "init", env=env)
    assert again.returncode == 0
    assert again.stdout == f"config exists: {path} (use --force to overwrite)\n"


def test_log_gets_one_line_per_run_when_enabled(tmp_path):
    path = write_config(tmp_path)
    assert run_cli(path, *REPORT).returncode == 0
    log = tmp_path / "logs" / "github-report.log"
    assert not log.exists()
    raw = json.loads(path.read_text())
    raw["logging"]["enabled"] = True
    path.write_text(json.dumps(raw))
    # Options without a command mean a report.
    assert "Productivity Report" in run_cli(path, *REPORT[1:]).stdout
    assert run_cli(path, "sync", *REPORT[1:]).returncode == 0
    lines = log.read_text().splitlines()
    assert [line.split(" ", 1)[1] for line in lines] == ["cmd=report", "cmd=sync"]


def test_longest_window_is_accepted_and_older_days_are_not(module, config):
    module._check_days(1)
    module._check_days(183)
    for days in (0, 184):
        with pytest.raises(module.ConfigError):
            module._check_days(days)


def test_output_goes_to_the_path_given(tmp_path):
    path = write_config(tmp_path)
    target = tmp_path / "out" / "report.md"
    result = run_cli(path, *REPORT, "--output", str(target))
    assert result.returncode == 0, result.stderr
    assert target.read_text(encoding="utf-8") == result.stdout
    assert not list(state_reports_dir(path).glob("*.md"))


def test_signed_out_report_without_saved_login_ends_with_exit_2(tmp_path):
    path = write_config(tmp_path)
    result = run_cli(path, "report", env={"FAKE_GH_UNAUTHENTICATED": "1"})
    assert result.returncode == 2
    assert "Bad credentials" in result.stderr
    assert result.stdout == ""


def test_debug_lists_the_provider_calls(tmp_path):
    result = run_cli(write_config(tmp_path), *REPORT, "--debug")
    assert result.returncode == 0
    assert f"github-report debug: provider {FAKE_GH} api user\n" in result.stderr


def test_a_slow_provider_is_stopped_at_the_timeout(module, monkeypatch):
    def never_done(command, **options):
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(module.subprocess, "run", never_done)
    provider = module.GhProvider("gh", 7)
    sleeps = []
    provider.sleep = sleeps.append
    with pytest.raises(module.ProviderTransientError, match="timed out for user"):
        provider.api("user")
    assert sleeps == [2, 8]


@pytest.mark.parametrize(("spare", "requests"), [(60, 0), (-60, 1)])
def test_profile_and_repository_are_kept_for_seven_days(
    module, config, tmp_path, spare, requests
):
    static = tmp_path / "dev-one" / "static"
    replies = {
        "users/dev-one": {"id": 501, "login": "dev-one"},
        f"repos/{REPO}": {"id": 1001, "full_name": REPO},
    }
    names = ("user.json", "repo_example-org~example-repo.json")
    for name, reply in zip(names, replies.values(), strict=False):
        module._dump_json(static / name, reply)
        read = (static / name).stat().st_mtime - 7 * 24 * 3600 + spare
        os.utime(static / name, (read, read))
    provider, asked = answering(module, replies.get)
    builder = module.UserReportBuilder(config, provider, quiet=True)
    builder._resolve_user("dev-one", tmp_path)
    assert len(asked) == requests
    builder._aggregate_events([], tmp_path / "dev-one", {REPO})
    assert len(asked) == 2 * requests


def test_a_report_covers_30_days_by_default(tmp_path):
    result = run_cli(write_config(tmp_path), "--user", "dev-one")
    assert result.returncode == 0, result.stderr
    assert "**Current 30 Days (2026-01-12 → 2026-02-10)**" in result.stdout
    assert "**Previous 30 Days (2025-12-13 → 2026-01-11)**" in result.stdout


def test_an_explicit_host_needs_no_lookup_and_ignores_case(module, config, monkeypatch):
    provider, asked = answering(
        module,
        lambda _: {"login": "dev-one", "html_url": "https://One.Example/dev-one"},
    )
    monkeypatch.setenv("GH_HOST", "Two.Example")
    module._resolve_host(config, provider)
    assert (module._state_host(config), asked) == ("two.example", [])
    monkeypatch.delenv("GH_HOST")
    assert module._state_host(config) == ""
    module._resolve_host(config, provider)
    assert (module._state_host(config), asked) == ("one.example", ["user"])


# A 0 in GitHub's reply is a count, not a gap to fill.
@pytest.mark.parametrize(
    ("files", "stats", "filtered"),
    [
        ([("a.md", 0, 5), ("b.py", 4, 0)], (4, 5), (4, 0)),
        ([("a.md", 2, 0), ("b.py", 4, 5)], (6, 5), (4, 5)),
        ([("b.py", 0, 3)], (0, 3), (0, 3)),
        ([("b.py", 3, 0)], (3, 0), (3, 0)),
    ],
)
def test_files_with_no_added_or_deleted_lines(
    module, config, tmp_path, files, stats, filtered
):
    found = lines_of(module, config, tmp_path, files, stats)
    assert found == ((*stats, *filtered, None), False)


def test_saved_reviews_are_used_until_the_pull_request_changes(
    module, config, tmp_path
):
    state = ["COMMENTED"]
    asked = []

    def read(updated, **options):
        """One run: nothing is remembered between runs except the files."""

        def answer(endpoint):
            asked.append(endpoint)
            return [{"user": {"login": "dev-one"}, "state": state[0]}]

        provider, _ = answering(module, answer)
        builder = module.UserReportBuilder(config, provider, quiet=True)
        rows = builder._fetch_pr_reviews(PROJECT, 1, updated, tmp_path, **options)
        return [row["state"] for row in rows], len(asked)

    assert read("2026-02-10T01:00:00Z") == (["COMMENTED"], 1)
    state[0] = "APPROVED"
    assert read("2026-02-10T01:00:00Z") == (["COMMENTED"], 1)
    assert read("2026-02-10T02:00:00Z") == (["APPROVED"], 2)
    assert read("2026-02-10T02:00:00Z", refresh=True) == (["APPROVED"], 3)


def test_gh_is_found_on_the_path(tmp_path):
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "gh").symlink_to(FAKE_GH)
    path = write_config(tmp_path, command="gh")
    env = {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"}
    doctor = run_cli(path, "doctor", env=env)
    assert doctor.returncode == 0, doctor.stderr
    assert f"doctor: gh found at {folder / 'gh'}\n" in doctor.stdout
    synced = run_cli(path, "sync", *REPORT[1:], env=env)
    assert synced.returncode == 0, synced.stderr


@pytest.mark.parametrize("key", ["data_dir", "cache_dir", "log_dir", "lastsync_path"])
def test_no_state_path_may_be_inside_the_checkout(tmp_path, key):
    path = write_config(tmp_path)
    raw = json.loads(path.read_text())
    raw["paths"][key] = str(FAKE_GH.parent / "state")
    path.write_text(json.dumps(raw))
    result = run_cli(path, "paths")
    assert result.returncode == 2
    assert f"paths.{key} must not resolve inside this repo" in result.stderr
