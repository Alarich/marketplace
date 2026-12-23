"""Cached days, shared commits and gaps: totals stay right at few requests."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from test_gitlab_report_flow import (
    FAKE_GLAB,
    load_gitlab_report,
    run_cli,
    state_cache_dir,
    state_reports_dir,
    write_config,
)

REPORT = ("report", "--days", "7")


@pytest.fixture
def module():
    return load_gitlab_report()


@pytest.fixture
def config(module, tmp_path):
    return module.load_config(str(write_config(tmp_path)))


def read_at(root: Path, stamp: str) -> None:
    """Make every file below a folder look as if it was written at a UTC time."""
    moment = datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).timestamp()
    for path in [root, *root.rglob("*")]:
        os.utime(path, (moment, moment))


def totals(config_path: Path, today: str, suffix: str = "") -> dict:
    name = f"{today}_example.user1_7d{suffix}.json"
    return json.loads((state_reports_dir(config_path) / name).read_text())["totals"]


def commit(sha: str, **changes) -> dict:
    return {
        "id": sha,
        "message": f"change {sha}",
        "author_email": "dev@example.invalid",
        "authored_date": f"2026-02-09T10:00:00.{int(sha, 16) % 1000:03}Z",
        "committed_date": "2026-02-09T10:00:00Z",
        "stats": {"additions": 5, "deletions": 1},
    } | changes


@pytest.mark.parametrize(
    ("read", "added"),
    [
        ("2026-02-10T09:00:00", 10),
        ("2026-02-11T00:30:00", 10),
        ("2026-02-11T01:30:00", 0),
    ],
)
def test_only_days_read_after_they_ended_are_final(tmp_path, read, added):
    path = write_config(tmp_path)
    assert run_cli(path, *REPORT).returncode == 0
    cache = state_cache_dir(path) / "example.user1"
    for bucket in (cache / "events", cache / "commits" / "1001"):
        (bucket / "2026-02-10.json").write_text("[]")
    read_at(state_cache_dir(path), read)

    log = tmp_path / "glab.log"
    env = {"GITLAB_REPORT_TODAY": "2026-02-14", "FAKE_GLAB_LOG": str(log)}
    later = run_cli(path, *REPORT, env=env)
    assert later.returncode == 0, later.stderr
    assert totals(path, "2026-02-14")["commit_lines_added"] == added
    # Settled or not, the day joins the query for the days after it.
    calls = log.read_text().splitlines()
    assert sum("/events?" in line for line in calls) == 1
    assert sum("/commits?" in line for line in calls) <= 2


def test_previous_window_lists_merge_requests_as_of_now(tmp_path):
    path = write_config(tmp_path)
    assert run_cli(path, *REPORT).returncode == 0
    for saved in state_cache_dir(path).rglob("mrs_*_2026-02-10_7d.json"):
        saved.write_text("[]")
    later = run_cli(path, *REPORT, env={"GITLAB_REPORT_TODAY": "2026-02-17"})
    assert later.returncode == 0, later.stderr
    assert totals(path, "2026-02-17", "_previous")["merged_mrs"] == 1


def test_a_push_after_the_last_read_rereads_older_days_once(module, config, tmp_path):
    queries = []

    class Commits(module.GlabProvider):
        def api_page(self, endpoint):
            queries.append(endpoint)
            return []

    builder = module.UserReportBuilder(config, Commits(str(FAKE_GLAB), 5), quiet=True)
    dates = module._generate_dates("2025-08-01", "2026-01-31")

    def fetch(pushed):
        event = {"project_id": 1, "created_at": pushed, "action_name": "pushed to"}
        return builder._fetch_commits(
            [{"id": "1"}],
            dates,
            "2026-02-08",
            "author=dev",
            tmp_path,
            latest_pushes=builder._latest_pushes([event]),
        )

    fetch("2026-02-03T12:00:00Z")
    first = len(queries)
    read_at(tmp_path / "commits", "2026-02-02T09:00:00")
    fetch("2026-02-02T08:55:00Z")  # Read minutes after a push: it holds its commits.
    assert len(queries) == first
    # The earlier counts are known, so a quiet half year needs one query.
    fetch("2026-02-03T12:00:00Z")
    assert len(queries) == first + 1
    fetch("2026-02-03T12:00:00Z")
    assert len(queries) == first + 1


def test_busy_days_keep_short_commit_spans(module):
    days = module._generate_dates("2026-01-01", "2026-02-09")
    assert len(module._commit_spans(days, dict.fromkeys(days, 3))) == 2
    assert len(module._commit_spans(days, dict.fromkeys(days, 1))) == 1


@pytest.mark.parametrize("status", ["403 Forbidden", "404 Repository Not Found"])
def test_project_without_repository_access_keeps_the_report(
    module, config, tmp_path, status, monkeypatch
):
    class NoRepository(module.GlabProvider):
        def _run(self, args, *, endpoint):
            if "/repository/commits" in endpoint:
                raise module.ProviderUnavailableError(
                    f"provider failed: glab: {status}"
                )
            return super()._run(args, endpoint=endpoint)

    monkeypatch.setenv("GITLAB_REPORT_TODAY", "2026-02-10")
    builder = module.UserReportBuilder(
        config, NoRepository(str(FAKE_GLAB), 5), quiet=True
    )
    report = json.loads(builder.build("example.user1", 7, quality=True).read_text())
    assert report["totals"]["unique_commits"] == 0
    assert report["totals"]["merged_mrs"] == 1
    assert report["metadata"]["missing_projects"] == 1
    # Lasting, so later runs may use the cache.
    assert not report["metadata"]["incomplete"]


@pytest.mark.parametrize(
    ("status", "partial"), [("404 Not found", False), ("403 Forbidden", True)]
)
def test_deleted_merge_request_notes_do_not_keep_a_report_partial(
    module, config, tmp_path, status, partial
):
    class Gone(module.GlabProvider):
        def graphql(self, query):
            return {"projects": {"nodes": []}}

        def api_paginated(self, endpoint):
            if endpoint.endswith("/notes"):
                raise module.ProviderUnavailableError(
                    f"provider failed: glab: {status}"
                )
            return []

    event = {
        "project_id": 1,
        "target_type": "MergeRequest",
        "target_iid": 6,
        "action_name": "approved",
        "created_at": "2026-02-09T08:00:00Z",
    }
    builder = module.UserReportBuilder(config, Gone(str(FAKE_GLAB), 5), quiet=True)
    window = ("2026-01-28", "2026-02-04", "2026-02-10")
    assert builder._review_notes("1", *window, tmp_path, [event]) == []
    assert builder.incomplete is partial


def test_short_page_is_not_the_last_when_the_header_names_another(module, tmp_path):
    """The output format is that of `glab api --include`."""
    script = tmp_path / "glab.py"
    script.write_text(
        "import sys\n"
        "page = int(sys.argv[2].rsplit('=', 1)[1])\n"
        "print('HTTP/2.0 200 OK')\n"
        "print('X-Next-Page: ' + ('2' if page == 1 else ''), end='\\r\\n')\n"
        "print(end='\\r\\n')\n"
        "print('[' + ','.join(['{}'] * (3 if page == 1 else 100)) + ']')\n"
    )
    command = module.shlex.join([sys.executable, str(script)])
    assert len(module.GlabProvider(command, 5).api_paginated("x")) == 103


def test_forced_sync_reads_each_project_again_once(tmp_path):
    path = write_config(tmp_path)
    log = tmp_path / "glab.log"
    assert run_cli(path, *REPORT).returncode == 0
    forced = run_cli(path, *REPORT, "--no-cache", env={"FAKE_GLAB_LOG": str(log)})
    assert forced.returncode == 0, forced.stderr
    assert log.read_text().splitlines().count("api projects/1001") == 1


def test_approval_event_and_note_pair_up_despite_different_times(
    module, config, tmp_path
):
    event = {
        "project_id": 1,
        "target_type": "MergeRequest",
        "target_iid": 6,
        "action_name": "approved",
        "created_at": "2026-02-03T23:59:59.900Z",
    }

    class Notes(module.GlabProvider):
        def graphql(self, query):
            return {}

        def api_paginated(self, endpoint):
            if not endpoint.endswith("/notes"):
                return []
            return [
                {
                    "id": number,
                    "author": {"id": 1},
                    "created_at": stamp,
                    "system": True,
                    "body": "approved this merge request",
                }
                for number, stamp in enumerate(
                    ["2026-02-04T00:00:01Z", "2026-02-04T00:02:00Z"]
                )
            ]

    builder = module.UserReportBuilder(config, Notes(str(FAKE_GLAB), 5), quiet=True)
    window = ("2026-01-28", "2026-02-04", "2026-02-10")
    found = builder._review_notes("1", *window, tmp_path, [event])
    # One event accounts for one note; a second approval still counts.
    assert [row["id"] for row in found] == [1]


def test_fork_and_upstream_count_a_commit_once(module, config, tmp_path):
    day = "2026-02-09"
    merge = commit("ffff003", parent_ids=["a", "b"])
    rebased = commit("aaaa009", authored_date=commit("aaaa001")["authored_date"])
    rebased |= {"message": "change aaaa001", "committed_date": f"{day}T12:00:00Z"}
    upstream = [commit("aaaa002"), rebased, merge]
    fork = [commit("aaaa001"), commit("aaaa002"), commit("aaaa004"), merge]
    for project_id, commits in (("1", fork), ("2", upstream)):
        module._dump_json(tmp_path / "commits" / project_id / f"{day}.json", commits)
    projects = [
        {"id": "1", "name": "fork", "upstream_id": "2"},
        {"id": "2", "name": "upstream"},
    ]
    module._link_forks(projects)
    builder = module.UserReportBuilder(config, None)
    found = builder._unique_commits(projects, [day], tmp_path)
    assert found["total_unique"] == found["daily_lines"][day]["commits"] == 3
    assert found["total_lines_added"] == 15
    assert found["total_merge_excluded"] == 1
    assert {row["project_name"]: row["non_merge_commits"] for row in found["data"]} == {
        "upstream": 2,
        "fork": 1,
    }

    # Without the fork relation only the shared SHA is one commit.
    projects[0].pop("upstream_id")
    module._link_forks(projects)
    assert builder._unique_commits(projects, [day], tmp_path)["total_unique"] == 4


def test_fork_of_a_fork_shares_rebased_commits(module, config, tmp_path):
    """Project 3 is the root, 2 its fork and 1 a fork of 2."""
    day = "2026-02-09"
    module._dump_json(
        tmp_path / "events" / f"{day}.json",
        [{"project_id": number} for number in (1, 2, 3)],
    )
    for number, upstream in ((1, 2), (2, 3), (3, None)):
        fork = {"forked_from_project": {"id": upstream}} if upstream else {}
        path = tmp_path / "static" / f"project_{number}.json"
        module._dump_json(path, {"id": number, "name": f"p{number}", **fork})
    original = commit("aaaa001")
    rebased = {**original, "id": "aaaa009"}
    for number, commits in ((1, [original]), (2, [rebased]), (3, [])):
        path = tmp_path / "commits" / str(number) / f"{day}.json"
        module._dump_json(path, commits)
    builder = module.UserReportBuilder(config, None)
    _, projects = builder._aggregate_events([day], tmp_path)
    found = builder._unique_commits(projects, [day], tmp_path)
    counted = [(row["project_name"], row["non_merge_commits"]) for row in found["data"]]
    assert counted == [("p3", 0), ("p2", 1), ("p1", 0)]


def test_settings_keep_the_cache_and_an_earlier_one_is_adopted(tmp_path):
    path = write_config(tmp_path)
    module = load_gitlab_report()
    assert run_cli(path, *REPORT).returncode == 0
    cache = state_cache_dir(path)
    loaded = module.load_config(str(path))
    earlier = loaded.paths.cache_dir / module._state_namespace(loaded)
    (earlier / "default-login.json").unlink()
    earlier.rmdir()
    cache.rename(earlier)  # as earlier versions stored it
    before = {p.name: p.stat().st_mtime for p in earlier.rglob("*.json")}
    assert state_cache_dir(path) == cache
    assert {p.name: p.stat().st_mtime for p in cache.rglob("*.json")} == before
    assert earlier.is_dir()

    raw = json.loads(path.read_text())
    raw["logging"]["enabled"] = True
    raw["quality"]["review_bot_usernames"] = ["Example-Review-Bot"]
    path.write_text(json.dumps(raw))
    log = tmp_path / "glab.log"
    result = run_cli(path, *REPORT, "--quality", env={"FAKE_GLAB_LOG": str(log)})
    assert result.returncode == 0, result.stderr
    assert state_cache_dir(path) == cache
    assert "/diff" not in log.read_text()


def test_bot_names_ignore_case(tmp_path):
    path = write_config(tmp_path)
    raw = json.loads(path.read_text())
    raw["quality"]["review_bot_usernames"] = ["Example-Review-Bot"]
    path.write_text(json.dumps(raw))
    result = run_cli(path, *REPORT, "--quality", "--user", "example.user2")
    assert "| Human discussion rate | 0.0% |" in result.stdout


@pytest.mark.parametrize(("days", "shown"), [("15", "—"), ("16", "1 of 1")])
def test_stale_count_needs_a_window_that_can_hold_stale_requests(tmp_path, days, shown):
    path = write_config(tmp_path)
    result = run_cli(path, "report", "--days", days, "--quality")
    assert f"| Stale open MRs (>14d) | {shown} |" in result.stdout
