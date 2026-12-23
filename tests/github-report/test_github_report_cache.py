"""Cached event days survive settings edits, and partial days are read again."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import pytest

from test_github_report_flow import (
    FAKE_GH,
    load_github_report,
    run_cli,
    state_cache_dir,
    write_config,
)

REPORT = ("report", "--days", "7")


@pytest.fixture
def module():
    return load_github_report()


def epoch(stamp: str) -> float:
    return datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).timestamp()


def event(number: int, day: str = "2026-02-10") -> dict:
    return {"id": str(number), "created_at": f"{day}T0{number}:00:00Z"}


@pytest.mark.parametrize(
    ("read", "kept"),
    [
        ("2026-02-10T12:00:00", 2),
        ("2026-02-11T05:00:00", 2),
        ("2026-02-11T07:00:00", 1),
    ],
)
def test_only_days_read_after_they_ended_are_final(module, tmp_path, read, kept):
    config = module.load_config(str(write_config(tmp_path)))
    bucket = tmp_path / "events" / "2026-02-10.json"
    module._dump_json(bucket, [event(1)])
    os.utime(bucket, (epoch(read), epoch(read)))

    class Feed(module.GhProvider):
        def api_paginated(self, *args, **kwargs):
            return [event(2)]

    builder = module.UserReportBuilder(config, Feed(str(FAKE_GH), 5))
    dates = ["2026-02-10", "2026-02-14"]
    builder._fetch_events(dates, "2026-02-12", "dev-one", tmp_path)
    assert len(json.loads(bucket.read_text())) == kept


def test_settings_edits_keep_the_event_history(module, tmp_path):
    path = write_config(tmp_path)
    first = run_cli(path, *REPORT)
    assert first.returncode == 0, first.stderr
    bucket = state_cache_dir(path) / "dev-one" / "events" / "2026-02-05.json"
    module._dump_json(bucket, [event(1, "2026-02-05")])

    raw = json.loads(path.read_text())
    raw["logging"]["enabled"] = True
    path.write_text(json.dumps(raw))
    log = tmp_path / "gh.log"
    second = run_cli(path, *REPORT, env={"FAKE_GH_LOG": str(log)})
    assert second.returncode == 0, second.stderr
    assert bucket == state_cache_dir(path) / "dev-one" / "events" / bucket.name
    assert json.loads(bucket.read_text()) == [event(1, "2026-02-05")]
    assert not any("/commits/" in line for line in log.read_text().splitlines())


def test_caches_abandoned_by_earlier_config_edits_are_merged_once(module, tmp_path):
    path = write_config(tmp_path)
    cache = tmp_path / "data" / "cache"
    day = "2026-02-05"

    def abandoned(name, number, host, read):
        base = cache / name / "dev-one"
        user = {"id": 501, "html_url": f"https://{host}/dev-one"}
        module._dump_json(base / "static" / "user.json", user)
        bucket = base / "events" / f"{day}.json"
        module._dump_json(bucket, [event(number, day)])
        os.utime(bucket, (epoch(read), epoch(read)))
        return bucket

    host = "github.example.invalid"
    sources = [
        abandoned("a" * 16, 1, host, "2026-02-05T09:00:00"),
        abandoned("b" * 16, 2, host, "2026-02-08T09:00:00"),
        abandoned("c" * 16, 3, "other.example.invalid", "2026-02-08T09:00:00"),
    ]
    kept = [source.read_bytes() for source in sources]
    for _ in range(2):
        result = run_cli(path, *REPORT, "--no-cache")
        assert result.returncode == 0, result.stderr
        merged = state_cache_dir(path) / "dev-one" / "events" / f"{day}.json"
        assert {row["id"] for row in json.loads(merged.read_text())} == {"1", "2"}
        assert merged.stat().st_mtime == epoch("2026-02-08T09:00:00")
    assert [source.read_bytes() for source in sources] == kept


def test_two_runs_can_adopt_the_same_day_at_once(module, tmp_path, monkeypatch):
    source, target = tmp_path / "old.json", tmp_path / "new" / "2026-02-05.json"
    events = [event(1, "2026-02-05")]
    module._dump_json(source, events)
    os.utime(source, (1000, 1000))
    utime = os.utime

    def other_run_first(*args):
        monkeypatch.setattr(module.os, "utime", utime)
        module._adopt_events(source, events, target)
        utime(*args)

    monkeypatch.setattr(module.os, "utime", other_run_first)
    module._adopt_events(source, events, target)
    assert json.loads(target.read_text()) == events
    assert target.stat().st_mtime == 1000
    assert list(target.parent.iterdir()) == [target]


def test_interrupted_adoption_leaves_the_cached_file_whole(
    module, tmp_path, monkeypatch
):
    config = module.load_config(str(write_config(tmp_path)))
    cache = config.paths.cache_dir
    source = cache / module._state_namespace(config) / "dev-one" / "static"
    target = module._cache_root(config) / "dev-one" / "static" / "pull_1_1.json"
    module._dump_json(source / target.name, {"title": "new"})
    module._dump_json(target, {"title": "old"})
    os.utime(target, (1000, 1000))

    def interrupted(*args):
        raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        patch.setattr(module.os, "replace", interrupted)
        with pytest.raises(OSError, match="synthetic interruption"):
            module._adopt_earlier_caches(config, "dev-one", module._cache_root(config))
    assert json.loads(target.read_text()) == {"title": "old"}
    assert list(target.parent.iterdir()) == [target]
    module._adopt_earlier_caches(config, "dev-one", module._cache_root(config))
    assert json.loads(target.read_text()) == {"title": "new"}
    assert target.stat().st_mtime == (source / target.name).stat().st_mtime


def test_duplicate_search_hits_count_reviews_once(module, tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPORT_TODAY", "2026-02-10")
    config = module.load_config(str(write_config(tmp_path)))

    class Duplicates(module.GhProvider):
        repeat = False

        def search(self, *args):
            items, incomplete = super().search(*args)
            return items * (2 if self.repeat else 1), incomplete

    def reviewed():
        builder = module.UserReportBuilder(config, provider, quiet=True)
        report = json.loads(builder.build("dev-one", 7).read_text())["totals"]
        return report["reviews_given"], report["approvals_given"]

    provider = Duplicates(str(FAKE_GH), 5)
    once = reviewed()
    assert sum(once) > 0
    provider.repeat = True
    assert reviewed() == once


def test_bot_names_ignore_case(module, tmp_path):
    path = write_config(tmp_path)
    raw = json.loads(path.read_text())
    raw["quality"]["review_bot_usernames"] = ["example-Review-bot"]
    path.write_text(json.dumps(raw))
    config = module.load_config(str(path))
    assert module._is_bot(config, "Example-review-Bot", "User")
    assert not module._is_bot(config, "dev-two", "User")


@pytest.mark.parametrize(("days", "shown"), [("15", "—"), ("16", "1 of 1")])
def test_stale_count_needs_a_window_that_can_hold_stale_requests(tmp_path, days, shown):
    path = write_config(tmp_path)
    result = run_cli(path, "report", "--days", days, "--quality")
    assert f"| Stale open PRs (>14d) | {shown} |" in result.stdout


def test_quality_leaves_out_commits_of_a_repository_that_became_unreadable(
    module, tmp_path, monkeypatch
):
    monkeypatch.setenv("GITHUB_REPORT_TODAY", "2026-02-10")
    config = module.load_config(str(write_config(tmp_path)))

    class Provider(module.GhProvider):
        closed = False

        def api_paginated(self, endpoint, **kwargs):
            if self.closed and "/commits?" in endpoint:
                raise module.ProviderUnavailableError("synthetic 403", 403)
            return super().api_paginated(endpoint, **kwargs)

    def counts(closed):
        provider = Provider(str(FAKE_GH), 5)
        provider.closed = closed
        builder = module.UserReportBuilder(config, provider, quiet=True)
        report = json.loads(builder.build("dev-one", 7, quality=True).read_text())
        quality = report["quality"]
        return (
            report["totals"]["unique_commits"],
            quality["ticket_linkage_total"],
            quality["merged_pr_cohort"],
        )

    assert counts(closed=False) == (2, 2, 1)
    assert counts(closed=True) == (0, 0, 1)


def test_profile_is_read_again_when_old_or_forced(module, tmp_path):
    config = module.load_config(str(write_config(tmp_path)))
    names = iter(["Old Name", "New Name", "Newest Name"])
    calls = []

    class Profile(module.GhProvider):
        def api(self, endpoint):
            calls.append(endpoint)
            return {"id": 1, "login": "dev-one", "name": next(names)}

    def shown(refresh=False):
        provider = Profile(str(FAKE_GH), 5)
        builder = module.UserReportBuilder(config, provider, quiet=True)
        users = [
            builder._resolve_user("dev-one", tmp_path, refresh=refresh)
            for _window in range(2)
        ]
        assert users[0] == users[1]
        return users[0]["display_name"]

    assert shown() == shown() == "Old Name"
    assert shown(refresh=True) == "New Name"
    path = tmp_path / "dev-one" / "static" / "user.json"
    old = path.stat().st_mtime - 8 * 24 * 3600
    os.utime(path, (old, old))
    assert shown() == "Newest Name"
    assert len(calls) == 3  # Both windows of a run share one request.


def test_forced_sync_reads_the_profile_again(tmp_path):
    path = write_config(tmp_path)
    assert run_cli(path, *REPORT).returncode == 0
    log = tmp_path / "gh.log"
    env = {"FAKE_GH_LOG": str(log)}
    forced = run_cli(path, "sync", "--days", "7", "--no-cache", env=env)
    assert forced.returncode == 0, forced.stderr
    assert (
        sum(
            "users/dev-one" in x and "/events" not in x
            for x in log.read_text().splitlines()
        )
        == 1
    )
