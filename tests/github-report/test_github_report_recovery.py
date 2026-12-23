from __future__ import annotations

import argparse
import json

import pytest

from test_github_report_flow import (
    FAKE_GH,
    load_github_report,
    report_json,
    run_cli,
    state_reports_dir,
    write_config,
)


def test_unavailable_repository_marks_report_partial_and_leaves_retry_due(tmp_path):
    path = write_config(tmp_path)
    result = run_cli(
        path,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_GONE_STATUS": "403"},
    )
    assert result.returncode == 0, result.stderr
    assert "activity results are incomplete" in result.stdout
    assert report_json(path, "dev-one")["metadata"]["incomplete"]
    module = load_github_report()
    config = module.load_config(str(path))
    assert not module._is_fresh(config, "dev-one", 7, False, run_date="2026-02-10")


@pytest.fixture
def builder_fixture(tmp_path, monkeypatch):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))
    monkeypatch.setenv("GITHUB_REPORT_TODAY", "2026-02-10")
    return module, config


def test_unavailable_authored_pr_keeps_other_activity(builder_fixture):
    module, config = builder_fixture

    class Provider(module.GhProvider):
        def api(self, endpoint):
            if endpoint.endswith("/pulls/1"):
                raise module.ProviderUnavailableError("synthetic 404", 404)
            return super().api(endpoint)

    builder = module.UserReportBuilder(config, Provider(str(FAKE_GH), 5))
    report = json.loads(builder.build("dev-one", 7).read_text())
    assert report["metadata"]["incomplete"]
    assert report["totals"]["unique_commits"] > 0


def test_raw_stats_do_not_fetch_the_next_file_page(builder_fixture, tmp_path):
    module, config = builder_fixture
    calls = []

    class Provider(module.GhProvider):
        def api(self, endpoint):
            calls.append(endpoint)
            if endpoint.endswith("&page=2"):
                raise module.ProviderError("synthetic file page timeout")
            return {
                "sha": "abc123",
                "stats": {"additions": 101, "deletions": 4},
                "files": [
                    {"filename": f"src/file-{i}", "additions": 1}
                    for i in range(module.COMMIT_FILES_PER_PAGE)
                ],
            }

    builder = module.UserReportBuilder(config, Provider(str(FAKE_GH), 5))
    project = {"id": 1001, "full_name": "example-org/project"}
    assert builder._fetch_commit_stats(project, "abc123", tmp_path) == (101, 4, None)
    assert len(calls) == 1
    assert builder._fetch_commit_stats(project, "abc123", tmp_path) == (101, 4, None)
    assert len(calls) == 1
    with pytest.raises(module.ProviderError, match="file page timeout"):
        builder._commit_lines_filtered(project, {"id": "abc123"}, tmp_path, ["*.md"], 0)


@pytest.mark.parametrize("fail_reviews", [False, True])
def test_comments_count_as_discussion_even_without_readable_independent_reviews(
    builder_fixture,
    fail_reviews,
):
    module, config = builder_fixture

    class Provider(module.GhProvider):
        def graphql(self, query):
            raise module.ProviderError("synthetic GraphQL failure")

        def api_paginated(self, endpoint, **kwargs):
            if endpoint.endswith("/pulls/1/reviews"):
                if fail_reviews:
                    raise module.ProviderUnavailableError("synthetic 404", 404)
                return []
            if endpoint.endswith("/issues/1/comments"):
                return [{"user": {"login": "dev-two", "type": "User"}}]
            return super().api_paginated(endpoint, **kwargs)

    builder = module.UserReportBuilder(config, Provider(str(FAKE_GH), 5))
    report = json.loads(builder.build("dev-one", 7, quality=True).read_text())
    assert report["metadata"]["incomplete"] is fail_reviews
    assert report["quality"]["human_discussion_rate_pct"] == 100.0
    assert report["quality"]["independent_review_rate_pct"] == 0.0


def test_empty_commit_repo_does_not_count_as_active(builder_fixture, monkeypatch):
    module, config = builder_fixture
    inactive = {
        "id": "2002",
        "name": "example-org/inactive",
        "full_name": "example-org/inactive",
        "aliases": {"example-org/inactive"},
    }

    class Provider(module.GhProvider):
        def api_paginated(self, endpoint, **kwargs):
            if endpoint.startswith("repos/example-org/inactive/"):
                return []
            return super().api_paginated(endpoint, **kwargs)

    builder = module.UserReportBuilder(config, Provider(str(FAKE_GH), 5))
    aggregate = builder._aggregate_events
    monkeypatch.setattr(
        builder,
        "_aggregate_events",
        lambda *args, **kwargs: [*aggregate(*args, **kwargs), inactive],
    )
    report = json.loads(builder.build("dev-one", 7).read_text())
    assert report["totals"]["active_repos"] == 1
    assert any(
        row["repo_id"] == inactive["id"] and not row["raw_commits"]
        for row in report["commits"]
    )


@pytest.mark.parametrize("quality", [False, True])
def test_report_uses_one_date_across_midnight_for_both_windows(
    builder_fixture, monkeypatch, capsys, quality
):
    module, config = builder_fixture
    dates = iter(["2026-02-10"])
    monkeypatch.setattr(module, "_today", lambda: next(dates, "2026-02-11"))
    provider = module.GhProvider(str(FAKE_GH), 5)
    args = argparse.Namespace(
        days=7,
        user="dev-one",
        quality=quality,
        no_filter=True,
        output=module._OUTPUT_NONE,
        no_cache=False,
        quiet=True,
    )
    assert module._run_report(args, config, provider) == 0
    reports = config.paths.reports_dir / module._state_namespace(config)
    assert sorted(path.name for path in reports.glob("*.json")) == [
        "2026-02-10_dev-one_7d.json",
        "2026-02-10_dev-one_7d_previous.json",
    ]
    out = capsys.readouterr().out
    assert "2026-02-10" in out
    assert ("| **Revert rate** | 1/1 (100.0%) |" in out) is quality
    assert module._is_fresh(
        config, "dev-one", 7, False, previous=True, run_date="2026-02-10"
    )
    assert not module._is_fresh(
        config, "dev-one", 7, False, previous=True, run_date="2026-02-11"
    )


def test_legacy_comparison_saved_under_wrong_date_is_not_reused(builder_fixture):
    module, config = builder_fixture
    path = module._report_path(config, "dev-one", 7, previous=True)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"metadata": {"until": "2026-02-02"}, "totals": {}}))

    assert module._load_report(config, "dev-one", 7, previous=True) is None


def test_offline_refresh_keeps_usable_partial_report_pair(tmp_path):
    path = write_config(tmp_path)
    args = ("report", "--user", "dev-one", "--days", "7", "--no-filter")
    partial = run_cli(path, *args, env={"FAKE_GH_SEARCH_INCOMPLETE": "1"})
    assert partial.returncode == 0, partial.stderr
    offline = run_cli(path, *args, env={"FAKE_GH_FAIL_ALL": "1"})
    assert offline.returncode == 0, offline.stderr
    assert "rendering existing local reports" in offline.stderr
    assert "activity results are incomplete" in offline.stdout


def test_boolean_provider_timeout_is_invalid(tmp_path):
    path = write_config(tmp_path)
    raw = json.loads(path.read_text())
    raw["provider"]["timeout_sec"] = True
    path.write_text(json.dumps(raw))
    result = run_cli(path, "doctor")
    assert result.returncode == 2
    assert "provider.timeout_sec must be a positive integer" in result.stderr


def test_malformed_cached_threshold_is_rebuilt(tmp_path):
    path = write_config(tmp_path)
    args = ("report", "--user", "dev-one", "--days", "7")
    first = run_cli(path, *args)
    assert first.returncode == 0, first.stderr
    report_path = state_reports_dir(path) / "2026-02-10_dev-one_7d.json"
    old = json.loads(report_path.read_text())
    old["totals"]["commit_filter_threshold"] = "broken"
    report_path.write_text(json.dumps(old))
    result = run_cli(path, *args)
    assert result.returncode == 0, result.stderr
    assert report_json(path, "dev-one")["totals"]["commit_filter_threshold"] == 0
