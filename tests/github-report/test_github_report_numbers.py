"""Every number of a report, worked out by hand from a small set of activity.

The current window is 2026-01-26..2026-02-10 and the one before it is
2026-01-10..2026-01-25. Activity sits on the first and last second of both.
"""

from __future__ import annotations

import json

import pytest

from test_github_report_flow import (
    FAKE_GH,
    load_github_report,
    run_cli,
    state_reports_dir,
    write_config,
)

ALPHA = "example-org/alpha"
BETA = "example-org/beta"
FORK = "dev-one/alpha"
REPORT = ("report", "--user", "dev-one", "--days", "16", "--quality")


def commit(repo, sha, date, message, files=(), *, parents=1, author="dev-one"):
    return {
        "repo": repo,
        "sha": sha,
        "date": date,
        "message": message,
        "files": files,
        "parents": parents,
        "author": author,
    }


def pull(repo, number, created, merged=None, *, author="dev-one", **extra):
    title = extra.pop("title", f"PROJ-{number} change")
    row = {"repo": repo, "number": number, "created": created, "merged": merged}
    return {**row, "author": author, "title": title, **extra}


def by_two(message, sha, date="2026-02-05T10:00:00Z"):
    return commit(ALPHA, sha, date, message, author="dev-two")


WORLD = {
    "repos": {
        ALPHA: {"id": 11, "fork": False},
        BETA: {"id": 12, "fork": False},
        FORK: {"id": 13, "fork": True},
    },
    "commits": [
        # Current window: 5 commits, a merge commit and a copy in the fork.
        commit(
            ALPHA,
            "a000001",
            "2026-01-26T00:00:00Z",
            "PROJ-1 first second",
            [["src/a.py", 10, 3]],
        ),
        commit(
            ALPHA,
            "a000002",
            "2026-02-10T23:59:59Z",
            "PROJ-2 last second",
            [["src/a.py", 20, 5], ["README.md", 7, 2]],
        ),
        commit(
            ALPHA,
            "a000003",
            "2026-02-01T08:00:00Z",
            "Merge branch",
            [["src/a.py", 50, 50]],
            parents=2,
        ),
        commit(
            ALPHA,
            "a000004",
            "2026-02-01T09:00:00Z",
            'Revert "old change"\n\nReverts #9',
            [["src/b.py", 1, 40]],
        ),
        commit(
            BETA,
            "b000001",
            "2026-02-01T10:00:00Z",
            "no ticket here",
            [["src/c.py", 1500, 100], ["data.json", 500, 200]],
        ),
        commit(
            FORK,
            "a000001",
            "2026-01-26T00:00:00Z",
            "PROJ-1 first second",
            [["src/a.py", 10, 3]],
        ),
        commit(
            FORK,
            "f000001",
            "2026-02-02T10:00:00Z",
            "PROJ-3 only in the fork",
            [["src/d.py", 1000, 170]],
        ),
        # Previous window: 2 commits. The last one is a second too old for it.
        commit(
            ALPHA,
            "a000005",
            "2026-01-25T23:59:59Z",
            "PROJ-5 cleanup",
            [["src/a.py", 100, 200]],
        ),
        commit(
            ALPHA,
            "a000006",
            "2026-01-10T00:00:00Z",
            "PROJ-6 start",
            [["src/a.py", 8, 1]],
        ),
        commit(
            ALPHA,
            "a000007",
            "2026-01-09T23:59:59Z",
            "PROJ-7 older",
            [["src/a.py", 9999, 9999]],
        ),
        # Reverts by someone else: by number, by merge commit and by branch name.
        by_two('Revert "PROJ-1 change"\n\nReverts example-org/alpha#1', "d000001"),
        by_two('Revert "PROJ-2 change"\n\nThis reverts commit abcdef1.', "d000002"),
        by_two("Merge pull request #30 from example-org/revert-3-fix", "d000003"),
        by_two('Revert "something without a reference"', "d000004"),
        # No revert of alpha#4: another repository's number, and one too old.
        by_two("Reverts example-org/other#4", "d000005"),
        by_two("Reverts #4", "d000006", "2026-01-25T23:59:59Z"),
    ],
    "pulls": [
        # Merged after 2, 10, 4, 30 and 20 hours. 1 to 3 were reverted.
        pull(
            ALPHA,
            1,
            "2026-01-26T00:00:00Z",
            "2026-01-26T02:00:00Z",
            merged_by="dev-one",
            sha="1111111111",
            reviews=[["dev-two", "APPROVED", "2026-01-26T01:00:00Z"]],
        ),
        pull(
            ALPHA,
            2,
            "2026-02-01T00:00:00Z",
            "2026-02-01T10:00:00Z",
            merged_by="dev-maintainer",
            sha="ABCDEF1234",
            # A review of one's own is not an independent one.
            reviews=[["dev-one", "COMMENTED", "2026-02-01T01:00:00Z"]],
            comments=["dev-one"],
        ),
        pull(
            ALPHA,
            3,
            "2026-02-10T10:00:00Z",
            "2026-02-10T14:00:00Z",
            merged_by="dev-maintainer",
            sha="3333333333",
            reviews=[["example-review-bot", "APPROVED", "2026-02-10T11:00:00Z"]],
            comments=["example-actions[bot]"],
        ),
        pull(
            ALPHA,
            4,
            "2026-02-05T00:00:00Z",
            "2026-02-06T06:00:00Z",
            sha="4444444444",
            reviews=[
                ["dev-one", "COMMENTED", "2026-02-05T01:00:00Z"],
                ["dev-two", "COMMENTED", "2026-02-05T02:00:00Z"],
            ],
        ),
        pull(
            BETA,
            1,
            "2026-02-03T00:00:00Z",
            "2026-02-03T20:00:00Z",
            merged_by="dev-one",
            sha="5555555555",
        ),
        # Open: one 15 days old, one exactly 14 days old and not stale yet.
        pull(ALPHA, 5, "2026-01-26T09:00:00Z"),
        pull(ALPHA, 6, "2026-01-27T09:00:00Z"),
        # Left out: closed without a merge, and release pull requests.
        pull(ALPHA, 7, "2026-02-03T09:00:00Z", state="closed"),
        pull(
            ALPHA,
            8,
            "2026-02-03T09:00:00Z",
            "2026-02-03T10:00:00Z",
            title="Release 2.0",
        ),
        pull(ALPHA, 12, "2026-01-26T09:00:00Z", head="release/2.1"),
        # Previous window. A pull request belongs to the day it was created.
        pull(
            ALPHA,
            9,
            "2026-01-25T23:59:59Z",
            "2026-02-02T09:00:00Z",
            merged_by="dev-maintainer",
        ),
        pull(ALPHA, 10, "2026-01-10T00:00:00Z"),
        pull(ALPHA, 11, "2026-01-09T23:59:59Z", "2026-01-10T09:00:00Z"),
        # Other people's pull requests that dev-one reviewed.
        pull(
            BETA,
            20,
            "2026-01-05T09:00:00Z",
            author="dev-two",
            updated="2026-02-10T23:59:59Z",
            reviews=[
                ["dev-one", "APPROVED", "2026-02-10T23:59:59Z"],
                ["dev-one", "CHANGES_REQUESTED", "2026-02-02T09:00:00Z"],
                ["dev-one", "DISMISSED", "2026-02-01T09:00:00Z"],
                ["Dev-One", "COMMENTED", "2026-01-26T00:00:00Z"],
                ["dev-one", "PENDING", None],
                ["dev-maintainer", "APPROVED", "2026-02-02T09:00:00Z"],
                ["dev-one", "COMMENTED", "2026-01-25T23:59:59Z"],
                ["dev-one", "APPROVED", "2026-01-10T00:00:00Z"],
                ["dev-one", "COMMENTED", "2026-01-09T23:59:59Z"],
            ],
        ),
        pull(
            BETA,
            21,
            "2026-02-03T09:00:00Z",
            author="dev-two",
            reviews=[["dev-one", "APPROVED", "2026-02-03T10:00:00Z"]],
        ),
    ],
}

QUALITY = {
    "merged_pr_cohort": 5,
    "reverted_prs": 3,
    "revert_scanned_prs": 5,
    "revert_rate_pct": 60.0,
    "reverted_detail": [
        {"repo": ALPHA, "number": 1, "title": "PROJ-1 change"},
        {"repo": ALPHA, "number": 2, "title": "PROJ-2 change"},
        {"repo": ALPHA, "number": 3, "title": "PROJ-3 change"},
    ],
    "self_authored_reverts": 1,
    # d000001 to d000004 and dev-one's own a000004.
    "revert_commits_on_default": 5,
    "revert_line_volume": 40,
    "revert_scan_skipped": [],
    "ticket_linkage_pct": 60.0,
    "ticket_linkage_matched": 3,
    "ticket_linkage_total": 5,
    "stale_open_prs": 1,
    "total_open_prs": 2,
    # alpha#1 and beta#1 of the four whose merger is known.
    "self_merge_rate_pct": 50.0,
    # Of 2, 4, 10, 20, 30: the third, and 0.6 of the way from 20 to 30.
    "cycle_time_p50_h": 10.0,
    "cycle_time_p90_h": 26.0,
    # alpha#1, #2 and #4 have a person in them, #1 and #4 one besides the author.
    "human_discussion_rate_pct": 60.0,
    "independent_review_rate_pct": 40.0,
}


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = tmp_path / "world.json"
    path.write_text(json.dumps(WORLD), encoding="utf-8")
    monkeypatch.setenv("FAKE_GH_WORLD", str(path))
    monkeypatch.setenv("GITHUB_REPORT_TODAY", "2026-02-10")
    monkeypatch.delenv("GH_HOST", raising=False)
    return write_config(tmp_path)


def section(text: str, title: str) -> list[list[str]]:
    """The cells of the table rows under a heading, without the table's head."""
    body = text.split(title, 1)[1].split("\n\n", 2)[1]
    rows = [line for line in body.splitlines() if line.startswith("|")]
    return [[cell.strip() for cell in row.strip("|").split("|")] for row in rows][2:]


def test_every_number_of_a_report(world):
    result = run_cli(world, *REPORT)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    text = result.stdout
    assert "results are incomplete" not in text

    assert section(text, "**Current 16 Days (2026-01-26 → 2026-02-10)**") == [
        ["Repositories", "3"],
        ["Merged PRs", "5"],
        ["Open PRs", "2"],
        ["Unique commits", "5"],
        ["Reviews", "3"],
        ["Approvals", "2"],
        ["Lines added", "+3,038"],
        ["Lines deleted", "-520"],
        ["**Net lines**", "2,518"],
        ["Lines added (filtered)", "+2,531"],
        ["Lines deleted (filtered)", "-318"],
        ["**Net lines (filtered)**", "2,213"],
    ]
    assert section(text, "**Previous 16 Days (2026-01-10 → 2026-01-25)**") == [
        ["Merged PRs", "1"],
        ["Open PRs", "1"],
        ["Unique commits", "2"],
        ["Reviews", "1"],
        ["Approvals", "1"],
        ["Lines added", "+108"],
        ["Lines deleted", "-201"],
        ["**Net lines**", "-93"],
    ]
    assert section(text, "**Change (current 16d vs previous 16d)**") == [
        ["Merged PRs", "+4"],
        ["Open PRs", "+1"],
        ["Unique commits", "+3"],
        ["Reviews", "+2"],
        ["Approvals", "+1"],
        ["Lines added", "+2,930"],
        ["Lines deleted", "+319"],
        ["**Net lines**", "+2,611"],
    ]
    assert section(text, "## Quality") == [
        ["**Revert rate**", "3/5 (60.0%)"],
        ["Reverts self-authored", "1"],
        ["Self-merge rate", "50.0%"],
        ["PR cycle time", "p50 10.0h / p90 26.0h"],
        ["**Independent-review rate**", "40.0%"],
        ["Human discussion rate", "60.0%"],
        # 520/3038 now and 201/108 before; 2518/3038 now and -93/108 before.
        ["Churn ratio (gross)", "0.17 (prev 1.86, -1.69)"],
        ["Survival rate", "83% (prev -86%, +169pp)"],
        ["Stale open PRs (>14d)", "1 of 2"],
        ["Commit→ticket linkage", "60.0% (3/5)"],
    ]
    # The most added lines first.
    title = "## Per-Repository Breakdown — Dev One (2026-01-26 → 2026-02-10)"
    assert section(text, title) == [
        ["1", BETA, "1", "+2,000", "-300", "+1,700", "+1,400"],
        ["2", FORK, "1", "+1,000", "-170", "+830", "+830"],
        ["3", ALPHA, "3", "+38", "-50", "-12", "-17"],
        [
            "—",
            "**TOTAL**",
            "**5**",
            "**+3,038**",
            "**-520**",
            "**+2,518**",
            "**+2,213**",
        ],
    ]

    chart = text.split("## Daily Lines of Code — Dev One", 1)[1].splitlines()
    days = {line.split()[0]: line.split()[1:] for line in chart if line[:4] == "2026"}
    assert list(days) == [f"2026-01-{day}" for day in range(26, 32)] + [
        f"2026-02-{day:02d}" for day in range(1, 11)
    ]
    # Bars are relative to the busiest day, and a small day still shows one block.
    active = {
        "2026-01-26": ["1", "+10", "-3", "+7", "+7", "█"],
        "2026-02-01": ["2", "+2,001", "-340", "+1,661", "+1,361", "█" * 40],
        "2026-02-02": ["1", "+1,000", "-170", "+830", "+830", "█" * 20],
        "2026-02-10": ["1", "+27", "-7", "+20", "+15", "█"],
    }
    idle = ["0", "0", "0", "0", "0", "·"]
    assert days == {day: active.get(day, idle) for day in days}


def test_every_number_of_the_saved_reports(world):
    assert run_cli(world, *REPORT).returncode == 0
    folder = state_reports_dir(world)
    current = json.loads((folder / "2026-02-10_dev-one_16d.json").read_text())
    previous = json.loads((folder / "2026-02-10_dev-one_16d_previous.json").read_text())

    assert current["quality"] == QUALITY
    totals = current["totals"]
    assert totals["merge_commits_excluded"] == 1
    assert totals["duplicate_commits_excluded"] == 1
    assert [row["created_at"] for row in current["reviews"]] == [
        "2026-01-26T00:00:00Z",
        "2026-02-01T09:00:00Z",
        "2026-02-02T09:00:00Z",
    ]
    assert [(row["repo"], row["number"]) for row in current["approvals"]] == [
        (BETA, 21),
        (BETA, 20),
    ]
    assert {row["repo_name"]: row for row in current["commits"]}[ALPHA] == {
        "repo_id": "11",
        "repo_name": ALPHA,
        "raw_commits": 4,
        "unique_total": 4,
        "merge_commits": 1,
        "non_merge_commits": 3,
        "lines_added": 38,
        "lines_deleted": 50,
        "lines_added_filtered": 31,
        "lines_deleted_filtered": 48,
    }
    assert [
        (row["repo_name"], row["merged_count"], row["open_count"])
        for row in current["prs"]
    ] == [(ALPHA, 4, 2), (BETA, 1, 0)]

    meta = previous["metadata"]
    assert (meta["since"], meta["until"]) == ("2026-01-10", "2026-01-25")
    # Commits in alpha, and beta through the reviews.
    assert previous["totals"]["active_repos"] == 2
    assert previous["totals"]["merge_commits_excluded"] == 0
    assert "quality" not in previous
    assert "commit_filter_globs" not in previous["totals"]

    assert (folder / "2026-02-10_dev-one_16d.txt").read_text() == (
        "GitHub Productivity Report — Dev One\n"
        "Period: 2026-01-26 → 2026-02-10 (16 days)\n"
        "Repositories: 3\n"
        "Merged PRs: 5\n"
        "Open PRs: 2\n"
        "Unique commits: 5\n"
        "Reviews: 3\n"
        "Approvals: 2\n"
        "Lines: +3038/-520\n"
        "Quality: 3/5 reverted\n"
    )


def test_unscanned_repository_leaves_the_revert_rate(world):
    module = load_github_report()
    config = module.load_config(str(world))

    class Provider(module.GhProvider):
        def api_paginated(self, endpoint, **kwargs):
            if endpoint.startswith(f"repos/{ALPHA}/commits?since="):
                raise module.ProviderSafetyError("synthetic: too many commits")
            return super().api_paginated(endpoint, **kwargs)

    builder = module.UserReportBuilder(config, Provider(str(FAKE_GH), 30), quiet=True)
    quality = json.loads(builder.build("dev-one", 16, quality=True).read_text())[
        "quality"
    ]
    # Only beta#1 can be judged. The other rates still cover all five.
    assert quality == {
        **QUALITY,
        "reverted_prs": 0,
        "revert_scanned_prs": 1,
        "revert_rate_pct": 0.0,
        "reverted_detail": [],
        "revert_commits_on_default": 0,
        "revert_scan_skipped": [ALPHA],
    }
    text = module.render_report(config, "dev-one", 16, True, run_date="2026-02-10")
    assert "| **Revert rate** | 0/1 (0.0%) |" in text
    assert f"Their PRs are excluded from the rate: {ALPHA}" in text


def test_without_activity_rates_are_unknown_and_not_zero(world, tmp_path):
    empty = {"repos": WORLD["repos"], "commits": [], "pulls": []}
    (tmp_path / "world.json").write_text(json.dumps(empty), encoding="utf-8")
    result = run_cli(world, *REPORT, "--no-filter")
    assert result.returncode == 0, result.stderr
    rows = dict(section(result.stdout, "## Quality"))
    assert rows == {
        "**Revert rate**": "—",
        "Reverts self-authored": "0",
        "Self-merge rate": "—",
        "PR cycle time": "—",
        "**Independent-review rate**": "—",
        "Human discussion rate": "—",
        "Churn ratio (gross)": "—",
        "Survival rate": "—",
        "Stale open PRs (>14d)": "0 of 0",
        "Commit→ticket linkage": "—",
    }
    current = section(result.stdout, "**Current 16 Days")
    assert {value for _, value in current} == {"0"}
    assert len(current) == 9
    assert "(no commit activity in window)" in result.stdout
    chart = result.stdout.split("## Daily Lines of Code", 1)[1].splitlines()
    days = [line.split()[1:] for line in chart if line.startswith("2026")]
    assert days == [["0", "0", "0", "0", "·"]] * 16


def test_rates_and_hours_have_one_decimal(world, tmp_path):
    hours = ("02:00:00", "03:04:00", "05:04:00")
    reviews = [[["dev-two", "APPROVED", "2026-02-02T01:00:00Z"]], [], []]
    data = {
        "repos": WORLD["repos"],
        "commits": [
            commit(ALPHA, "a000001", "2026-02-02T09:00:00Z", "PROJ-1 one"),
            commit(ALPHA, "a000002", "2026-02-02T09:00:00Z", "two"),
            commit(ALPHA, "a000003", "2026-02-02T09:00:00Z", "three"),
            by_two("Reverts #1", "d000001"),
        ],
        "pulls": [
            pull(
                ALPHA,
                number,
                "2026-02-02T00:00:00Z",
                f"2026-02-02T{hours[number - 1]}Z",
                merged_by="dev-one" if number == 1 else "dev-maintainer",
                reviews=reviews[number - 1],
            )
            for number in (1, 2, 3)
        ],
    }
    (tmp_path / "world.json").write_text(json.dumps(data), encoding="utf-8")
    result = run_cli(world, *REPORT)
    assert result.returncode == 0, result.stderr
    rows = dict(section(result.stdout, "## Quality"))
    assert rows["**Revert rate**"] == "1/3 (33.3%)"
    assert rows["Commit→ticket linkage"] == "33.3% (1/3)"
    for rate in (
        "Self-merge rate",
        "**Independent-review rate**",
        "Human discussion rate",
    ):
        assert rows[rate] == "33.3%"
    # 2, 3.067 and 5.067 hours: 0.8 of the way from the second to the third is 4.667.
    assert rows["PR cycle time"] == "p50 3.1h / p90 4.7h"
