"""Requests sent per run: batching, per-run reuse and GraphQL back-off."""

from __future__ import annotations

import json
import time
from collections import Counter

import pytest

from test_github_report_flow import (
    load_github_report,
    rate_limited_provider,
    report_json,
    run_cli,
    state_cache_dir,
    write_config,
)

REPORT = ("report", "--user", "dev-one", "--days", "7", "--quality", "--no-cache")


def run_report(folder, **env):
    """One report against the fake; returns its results and the requests sent."""
    config = write_config(folder)
    log = folder / "gh.log"
    result = run_cli(config, *REPORT, env={"FAKE_GH_LOG": str(log), **env})
    assert result.returncode == 0, result.stderr
    report = report_json(config, "dev-one")
    for field in ("timings_ms", "elapsed_sec"):
        report.pop(field)
    report["metadata"].pop("generated_at")
    static = state_cache_dir(config) / "dev-one" / "static"
    cached = {
        path.name: json.loads(path.read_text())
        for pattern in ("reviews_*", "notes_*", "pull_*")
        for path in static.glob(pattern)
    }
    return (report, cached), log.read_text().splitlines()


def test_batched_results_equal_rest_results(tmp_path):
    env = {"FAKE_GH_MANY_PRS": "24"}
    batched, calls = run_report(tmp_path / "graphql", **env)
    rest, rest_calls = run_report(tmp_path / "rest", FAKE_GH_GRAPHQL_FAIL="1", **env)
    assert batched == rest
    assert batched[0]["quality"]["independent_review_rate_pct"] > 0
    assert batched[0]["totals"]["approvals_given"] > 1
    assert not batched[0]["metadata"]["incomplete"]

    def discussion(lines):
        return {
            line.split("?")[0]
            for line in lines
            if "/reviews?" in line or "/comments?" in line
        }

    # Only a deleted account (kind 5) and a second page (kind 6) need REST.
    assert {int(line.split("/")[4]) % 8 for line in discussion(calls)} == {5, 6}
    assert not any("/comments" in line for line in discussion(calls))
    assert len(discussion(calls)) < len(discussion(rest_calls)) / 4


def test_one_unreadable_pr_does_not_undo_its_batch(tmp_path):
    env = {"FAKE_GH_MANY_PRS": "5"}
    expected, _ = run_report(tmp_path / "all", **env)
    # 1000 is an approved PR with no comments.
    partial, calls = run_report(
        tmp_path / "missing", FAKE_GH_GRAPHQL_MISSING="1000", **env
    )
    assert partial == expected
    rest = [line for line in calls if "/reviews?" in line or "/comments?" in line]
    assert {line.split("?")[0].split("/")[4] for line in rest} == {"1000"}


def test_no_request_is_repeated_within_a_run(tmp_path):
    for name, env in (("graphql", {}), ("rest", {"FAKE_GH_GRAPHQL_FAIL": "1"})):
        _, calls = run_report(tmp_path / name, FAKE_GH_MANY_PRS="3", **env)
        repeated = {
            line: count
            for line, count in Counter(calls).items()
            if count > 1 and not line.startswith("api graphql")
        }
        assert not repeated


def test_reviews_are_read_again_when_the_pr_changed_during_the_run(tmp_path):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))

    class Provider(module.GhProvider):
        calls = 0

        def api_paginated(self, endpoint, **kwargs):
            self.calls += 1
            return []

    provider = Provider("gh", 5)
    builder = module.UserReportBuilder(config, provider)
    project = {"id": "1", "full_name": "example-org/project"}
    for updated in ("2026-02-10T01:00:00Z", "2026-02-10T01:00:00Z", "2026-02-10T02"):
        builder._fetch_pr_reviews(project, 1, updated, tmp_path, refresh=True)
    assert provider.calls == 2


@pytest.mark.parametrize(
    "connection",
    [
        None,
        {"pageInfo": {"hasNextPage": True}, "nodes": []},
        {"nodes": []},
        {"pageInfo": {"hasNextPage": False}, "nodes": None},
        {"pageInfo": {"hasNextPage": False}, "nodes": [None]},
        {"pageInfo": {"hasNextPage": False}, "nodes": [{"author": None}]},
        {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"author": {"__typename": "Mannequin", "login": "old-dev"}}],
        },
    ],
)
def test_uncertain_connections_are_left_to_rest(connection):
    module = load_github_report()
    assert module._compact_connection(connection, reviews=False) is None


def test_graphql_rate_limits_back_off_on_the_graphql_quota(tmp_path, monkeypatch):
    module = load_github_report()
    query = "query { viewer { login } }"

    provider, clock = rate_limited_provider(
        module, monkeypatch, tmp_path, "graphql-primary"
    )
    now = int(clock.time())
    monkeypatch.setenv("FAKE_GH_RATE_LIMIT_RESET", str(now + 500))
    monkeypatch.setenv("FAKE_GH_GRAPHQL_RESET", str(now + 2))
    assert provider.graphql(query) == {}
    assert clock.sleeps == [3]

    provider, clock = rate_limited_provider(
        module, monkeypatch, tmp_path, "graphql-secondary"
    )
    assert provider.graphql(query) == {}
    assert clock.sleeps == [module.RATE_LIMIT_BASE_WAIT_SECS]


def test_spent_graphql_quota_does_not_turn_into_rest_calls(tmp_path, monkeypatch):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))
    provider, _ = rate_limited_provider(
        module, monkeypatch, tmp_path, "graphql-secondary", once=False
    )
    builder = module.UserReportBuilder(config, provider)
    project = {"id": "1001", "full_name": "example-org/example-repo"}
    with pytest.raises(module.ProviderRateLimitError):
        builder._prefetch_discussion([(project, 1, None)], comments=True)


@pytest.mark.parametrize(
    ("message", "failures", "sleeps", "works"),
    [
        ("gh: Bad Gateway (HTTP 502)", 1, [2], True),
        ("read: connection reset by peer", 2, [2, 8], True),
        ("gh: Bad Gateway (HTTP 502)", 9, [2, 8], False),
        ("gh: Validation Failed (HTTP 422)", 1, [], False),
    ],
)
def test_transient_failures_are_retried(tmp_path, message, failures, sleeps, works):
    module = load_github_report()
    count = tmp_path / "count"
    gh = tmp_path / "gh"
    gh.write_text(
        f"#!/bin/sh\necho x >> '{count}'\n"
        f"[ $(wc -l < '{count}') -gt {failures} ] && echo '{{\"id\": 1}}' && exit 0\n"
        f"echo '{message}' >&2\nexit 1\n"
    )
    gh.chmod(0o755)
    provider = module.GhProvider(str(gh), 5)
    slept = []
    provider.sleep = slept.append
    if works:
        assert provider.api("user") == {"id": 1}
    else:
        with pytest.raises(module.ProviderError):
            provider.api("user")
    assert slept == sleeps


def test_cached_report_shows_when_it_was_collected(tmp_path):
    config = write_config(tmp_path)
    command = ("report", "--user", "dev-one", "--days", "7")
    assert run_cli(config, *command).returncode == 0
    collected = report_json(config, "dev-one")["metadata"]["generated_at"][:19]
    time.sleep(1.1)
    assert f"*Generated: {collected}Z*" in run_cli(config, *command).stdout
