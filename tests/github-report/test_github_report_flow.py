from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import tempfile
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GITHUB_REPORT = ROOT / "github-report" / "bin" / "github-report"
FAKE_GH = ROOT / "tests" / "fixtures" / "github-report" / "fake-gh"


def load_github_report():
    loader = importlib.machinery.SourceFileLoader(
        "github_report_cli", str(GITHUB_REPORT)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def write_config(tmp_path: Path, *, command: str | None = None) -> Path:
    config = {
        "provider": {
            "command": command or str(FAKE_GH),
            "timeout_sec": 5,
        },
        "quality": {
            "review_bot_usernames": ["example-review-bot"],
            "excluded_commits": {},
            "ticket_regex": r"\b[A-Z]{2,}-\d+\b",
            "release_title_patterns": ["^Release "],
            "release_branch_prefixes": ["release/", "hotfix/"],
        },
        "paths": {
            "data_dir": str(tmp_path / "data"),
            "cache_dir": str(tmp_path / "data" / "cache"),
            "reports_dir": str(tmp_path / "data" / "reports"),
            "log_dir": str(tmp_path / "logs"),
            "lastsync_path": str(tmp_path / "data" / ".lastsync"),
        },
        "logging": {"enabled": False},
    }
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def state_reports_dir(config: Path) -> Path:
    module = load_github_report()
    loaded = module.load_config(str(config))
    return loaded.paths.reports_dir / module._state_namespace(loaded)


def state_cache_dir(config: Path) -> Path:
    module = load_github_report()
    loaded = module.load_config(str(config))
    return module._cache_root(loaded)


def run_cli(config: Path | None, *args: str, env: dict[str, str] | None = None):
    cmd = [str(GITHUB_REPORT), *args]
    if config is not None:
        cmd.extend(["--config", str(config)])
    full_env = dict(os.environ)
    full_env["GITHUB_REPORT_TODAY"] = "2026-02-10"
    if env:
        full_env.update(env)
    return subprocess.run(
        cmd,
        cwd=ROOT,
        env=full_env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_init_rejects_public_scope_config_path():
    with tempfile.TemporaryDirectory(dir=ROOT) as directory:
        public_config = Path(directory) / "config.json"
        result = run_cli(public_config, "init")
        assert result.returncode == 2
        assert "init --config inside this repo" in result.stderr
        assert not public_config.exists()


def test_runtime_config_inside_repo_is_refused():
    with tempfile.TemporaryDirectory(dir=ROOT) as directory:
        public_config = Path(directory) / "config.json"
        public_config.write_text("{}", encoding="utf-8")
        result = run_cli(public_config, "doctor")
        assert result.returncode == 2
        assert "--config inside this repo is refused" in result.stderr


def test_init_preserves_and_force_overwrites_config(tmp_path):
    config = tmp_path / "private" / "config.json"
    data_home = tmp_path / "data-home"
    env = {**os.environ, "AI_DEV_TOOLS_DATA_HOME": str(data_home)}

    first = subprocess.run(
        [str(GITHUB_REPORT), "init", "--config", str(config)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "created config" in first.stdout
    original = config.read_text(encoding="utf-8")
    module = load_github_report()
    assert json.loads(original) == module.DEFAULT_CONFIG
    data_dir = data_home / "github-report"
    assert (data_dir / "cache").is_dir()
    assert data_dir.stat().st_mode & 0o777 == 0o700

    config.write_text('{"sentinel": true}\n', encoding="utf-8")
    preserved = subprocess.run(
        [str(GITHUB_REPORT), "init", "--config", str(config)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "config exists" in preserved.stdout
    assert config.read_text(encoding="utf-8") == '{"sentinel": true}\n'

    forced = subprocess.run(
        [str(GITHUB_REPORT), "init", "--config", str(config), "--force"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "created config" in forced.stdout
    assert config.read_text(encoding="utf-8") == original


def test_paths_doctor_and_invalid_config(tmp_path):
    config = write_config(tmp_path)

    paths = run_cli(config, "paths")
    assert paths.returncode == 0
    assert f"provider-command: {FAKE_GH}" in paths.stdout
    assert f"reports: {tmp_path / 'data' / 'reports'}" in paths.stdout

    doctor = run_cli(config, "doctor")
    assert doctor.returncode == 0
    assert "github-report doctor: ok" in doctor.stdout

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"unknown": {}}), encoding="utf-8")
    warned = run_cli(bad, "paths")
    assert warned.returncode == 0, warned.stderr
    assert "ignoring unknown config fields: unknown" in warned.stderr

    data = json.loads(config.read_text(encoding="utf-8"))
    data["paths"]["data_dir"] = 123
    config.write_text(json.dumps(data), encoding="utf-8")
    bad_path_type = run_cli(config, "doctor")
    assert bad_path_type.returncode == 2
    assert "paths.data_dir must be a string path" in bad_path_type.stderr


def test_doctor_rejects_non_executable_provider_and_bad_lastsync_path(tmp_path):
    provider_dir = tmp_path / "provider-dir"
    provider_dir.mkdir()
    config = write_config(tmp_path, command=str(provider_dir))
    result = run_cli(config, "doctor")
    assert result.returncode == 2
    assert "provider command not found" in result.stderr

    non_executable = tmp_path / "fake-gh-nonexec"
    non_executable.write_text(FAKE_GH.read_text(encoding="utf-8"), encoding="utf-8")
    config = write_config(tmp_path / "nonexec", command=str(non_executable))
    result = run_cli(config, "doctor")
    assert result.returncode == 2
    assert "provider command not found" in result.stderr

    config = write_config(tmp_path / "lastsync-file")
    data = json.loads(config.read_text(encoding="utf-8"))
    data["paths"]["lastsync_path"] = str(
        tmp_path / "lastsync-parent-file" / ".lastsync"
    )
    (tmp_path / "lastsync-parent-file").write_text("not a directory", encoding="utf-8")
    config.write_text(json.dumps(data), encoding="utf-8")
    result = run_cli(config, "doctor")
    assert result.returncode == 2
    assert "filesystem error" in result.stderr

    config = write_config(tmp_path / "lastsync-dir")
    data = json.loads(config.read_text(encoding="utf-8"))
    lastsync_dir = tmp_path / "lastsync-dir" / "data" / ".lastsync"
    lastsync_dir.mkdir(parents=True)
    data["paths"]["lastsync_path"] = str(lastsync_dir)
    config.write_text(json.dumps(data), encoding="utf-8")
    result = run_cli(config, "doctor")
    assert result.returncode == 2
    assert "paths.lastsync_path must be a writable file" in result.stderr


def test_provider_wrapper_handles_pagination_and_failures():
    module = load_github_report()
    provider = module.GhProvider(str(FAKE_GH), 5)

    pages = provider.api_paginated("multipage")
    assert len(pages) == 102
    assert pages[0]["page"] == 1
    assert pages[-1]["page"] == 2

    try:
        provider.api("fail")
    except module.ProviderError as exc:
        assert "provider failed for fail" in str(exc)
    else:
        raise AssertionError("provider failure did not raise")

    try:
        slow = module.GhProvider(str(FAKE_GH), 1)
        slow.sleep = lambda _seconds: None
        slow.api("slow")
    except module.ProviderError as exc:
        assert "timed out" in str(exc)
    else:
        raise AssertionError("timeout did not raise")

    try:
        provider.api("invalid-json")
    except module.ProviderError as exc:
        assert "invalid JSON" in str(exc)
    else:
        raise AssertionError("invalid JSON did not raise")


def test_provider_command_tilde_expands_for_doctor_and_subprocess(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    wrapper = home / "fake-gh"
    wrapper.write_text(FAKE_GH.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    config = write_config(tmp_path, command="~/fake-gh")

    doctor = run_cli(config, "doctor", env={"HOME": str(home)})
    report = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"HOME": str(home)},
    )

    assert doctor.returncode == 0, doctor.stderr
    assert report.returncode == 0, report.stderr


def test_missing_provider_fails_for_sync_and_report_without_cache(tmp_path):
    config = write_config(tmp_path, command=str(tmp_path / "missing-gh"))

    sync = run_cli(config, "sync", "--user", "dev-one", "--days", "7")
    assert sync.returncode == 2
    assert "provider command not found" in sync.stderr
    assert "provider.command" in sync.stderr

    report = run_cli(config, "report", "--user", "dev-one", "--days", "7")
    assert report.returncode == 1
    assert "sync failed and required local reports are absent" in report.stderr
    assert "sync failed for dev-one" in report.stderr


def test_report_renders_quality_and_exact_totals(tmp_path):
    config = write_config(tmp_path)
    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--quality",
        "--output",
    )

    assert result.returncode == 0, result.stderr
    assert "# dev-one — Productivity Report" in result.stdout
    assert "| Metric | dev-one |" in result.stdout
    assert "| Lines added | +18 |" in result.stdout
    assert "| Lines added | +4 |" in result.stdout
    assert "| Lines added | +14 |" in result.stdout
    assert "## Quality" in result.stdout
    assert "| **Revert rate** | 1/1 (100.0%) |" in result.stdout
    assert "| Self-merge rate | 100.0% |" in result.stdout
    assert "| **Independent-review rate** | 0.0% |" in result.stdout
    assert "| Human discussion rate | 100.0% |" in result.stdout
    assert "- #1 in example-org/example-repo — PROJ-101 PR" in result.stdout
    assert "## Per-Repository Breakdown — Dev One" in result.stdout
    assert "## Daily Lines of Code — Dev One" in result.stdout

    output_file = state_reports_dir(config) / "2026-02-10_dev-one_7d.md"
    assert output_file.read_text(encoding="utf-8") == result.stdout
    user_one = json.loads(
        (state_reports_dir(config) / "2026-02-10_dev-one_7d.json").read_text(
            encoding="utf-8"
        )
    )
    assert user_one["totals"]["unique_commits"] == 2
    assert user_one["totals"]["commit_lines_added"] == 18
    assert user_one["totals"]["reviews_given"] == 1
    assert user_one["quality"]["ticket_linkage_matched"] == 1
    assert user_one["daily_lines"]["2026-02-04"]["add"] == 8
    assert user_one["daily_lines"]["2026-02-10"]["add"] == 10

    other = run_cli(config, "report", "--user", "dev-two", "--days", "7", "--quality")
    assert other.returncode == 0, other.stderr
    assert "| **Revert rate** | 0/1 (0.0%) |" in other.stdout
    assert "| Self-merge rate | 0.0% |" in other.stdout
    assert "| **Independent-review rate** | 100.0% |" in other.stdout


def test_doctor_reports_login_and_host(tmp_path):
    config = write_config(tmp_path)

    doctor = run_cli(config, "doctor")

    assert doctor.returncode == 0, doctor.stderr
    assert f"github-report doctor: fake-gh found at {FAKE_GH}" in doctor.stdout
    assert (
        "github-report doctor: signed in as dev-one on github.example.invalid"
        in doctor.stdout
    )


def test_doctor_fails_with_next_step_when_signed_out(tmp_path):
    config = write_config(tmp_path)

    doctor = run_cli(config, "doctor", env={"FAKE_GH_UNAUTHENTICATED": "1"})

    assert doctor.returncode == 2
    assert "fake-gh is not signed in or cannot reach GitHub" in doctor.stderr
    assert "run `fake-gh auth login`" in doctor.stderr
    assert "doctor: ok" not in doctor.stdout


def test_unknown_and_legacy_fields_are_ignored_with_one_warning(tmp_path):
    config = write_config(tmp_path)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["provider"]["identity"] = "example-old-profile"
    data["teams"] = {"example-team": {"name": "Example", "members": []}}
    config.write_text(json.dumps(data), encoding="utf-8")

    paths = run_cli(config, "paths")

    assert paths.returncode == 0, paths.stderr
    assert paths.stderr.count("ignoring unknown config fields") == 1
    assert "teams, provider.identity" in paths.stderr
    assert "example-old-profile" not in paths.stderr
    assert "provider-identity" not in paths.stdout

    data["provider"]["unknown"] = True
    config.write_text(json.dumps(data), encoding="utf-8")
    warned = run_cli(config, "paths")
    assert warned.returncode == 0, warned.stderr
    assert "provider.identity, provider.unknown" in warned.stderr


def test_release_filters_default_to_empty(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"provider": {"command": str(FAKE_GH)}}))
    loaded = load_github_report().load_config(str(config))

    assert loaded.quality.release_patterns == []
    assert loaded.quality.release_branch_prefixes == ()


def test_single_user_path_filtering_default_and_no_filter(tmp_path):
    config = write_config(tmp_path)

    filtered = run_cli(config, "report", "--user", "dev-one", "--days", "7")

    assert filtered.returncode == 0, filtered.stderr
    assert "*Filtered LOC excludes:*" in filtered.stdout
    assert "*.md" in filtered.stdout
    assert "| Lines added | +18 |" in filtered.stdout
    assert "| Lines added (filtered) | +14 |" in filtered.stdout
    assert "| Lines deleted (filtered) | -2 |" in filtered.stdout
    assert "| **Net lines (filtered)** | 12 |" in filtered.stdout
    assert "Net (filtered)" in filtered.stdout
    assert "Net(flt)" in filtered.stdout

    report = json.loads(
        (state_reports_dir(config) / "2026-02-10_dev-one_7d.json").read_text(
            encoding="utf-8"
        )
    )
    assert report["totals"]["commit_filter_threshold"] == 0
    assert "*.md" in report["totals"]["commit_filter_globs"]
    detail_cache = (
        state_cache_dir(config) / "dev-one" / "static" / "commit_1001_101aaa0001.json"
    )
    assert detail_cache.is_file()

    raw = run_cli(config, "report", "--user", "dev-one", "--days", "7", "--no-filter")

    assert raw.returncode == 0, raw.stderr
    assert "Filtered LOC excludes" not in raw.stdout
    assert "Lines added (filtered)" not in raw.stdout
    raw_report = json.loads(
        (state_reports_dir(config) / "2026-02-10_dev-one_7d.json").read_text(
            encoding="utf-8"
        )
    )
    assert "commit_filter_globs" not in raw_report["totals"]

    custom = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--exclude-paths",
        "*.py",
    )
    assert custom.returncode == 0, custom.stderr
    assert "*Filtered LOC excludes:* `*.py`" in custom.stdout
    assert "| Lines added (filtered) | +4 |" in custom.stdout
    assert "| **Net lines (filtered)** | 4 |" in custom.stdout

    threshold = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--exclude-paths",
        "*.py",
        "--exclude-threshold",
        "100",
    )
    assert threshold.returncode == 0, threshold.stderr
    assert "| Lines added (filtered) | +18 |" in threshold.stdout


def test_raw_and_filtered_reports_share_one_commit_detail_fetch(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-gh.log"
    env = {"FAKE_GH_LOG": str(log)}

    raw = run_cli(
        config, "report", "--user", "dev-one", "--days", "7", "--no-filter", env=env
    )
    assert raw.returncode == 0, raw.stderr
    detail = (
        state_cache_dir(config) / "dev-one" / "static" / "commit_1001_101ccc0003.json"
    )
    assert json.loads(detail.read_text(encoding="utf-8"))["files"] == {
        "src/misc.py": [8, 0]
    }

    filtered = run_cli(config, "report", "--user", "dev-one", "--days", "7", env=env)

    assert filtered.returncode == 0, filtered.stderr
    assert "| Lines added (filtered) | +14 |" in filtered.stdout
    calls = log.read_text(encoding="utf-8").splitlines()
    assert (
        sum(line.partition("?")[0].endswith("/commits/101ccc0003") for line in calls)
        == 1
    )


def test_default_user_is_the_signed_in_login(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(config, "report", "--days", "7", env={"FAKE_GH_USER": "dev-two"})

    assert result.returncode == 0, result.stderr
    assert "# dev-two — Productivity Report" in result.stdout


def test_search_splits_date_ranges_past_the_result_cap():
    module = load_github_report()

    class StubProvider(module.GhProvider):
        def __init__(self):
            super().__init__(str(FAKE_GH), 5)
            self.queries = []

        def api(self, endpoint):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(endpoint).query)
            span = query["q"][0].rsplit(":", 1)[1]
            self.queries.append(span)
            since, until = span.split("..")
            total = 1500 if since != until else 1
            return {"total_count": total, "items": [{"span": span}]}

    provider = StubProvider()
    items, incomplete = provider.search(
        "commits", "author:dev-one", "committer-date", "2026-02-01", "2026-02-02"
    )

    assert incomplete is False
    assert [item["span"] for item in items] == [
        "2026-02-01..2026-02-01",
        "2026-02-02..2026-02-02",
    ]

    class CappedProvider(StubProvider):
        def api(self, endpoint):
            return {"total_count": 1500, "items": []}

    try:
        CappedProvider().search(
            "commits", "q", "committer-date", "2026-02-01", "2026-02-01"
        )
    except module.ProviderSafetyError as exc:
        assert "exceeded 1000 results" in str(exc)
    else:
        raise AssertionError("an unsplittable search past the cap did not raise")


def test_revert_patterns_cover_github_revert_messages():
    module = load_github_report()

    match = module.REVERT_PR_RE.search("Reverts example-org/example-repo#12")
    assert match.group("number") == "12"
    assert match.group("repo") == "example-org/example-repo"
    assert module.REVERT_PR_RE.search("reverts #7").group("number") == "7"
    assert (
        module.REVERT_BRANCH_RE.search(
            "Merge pull request #13 from example_org/revert-12-feature"
        ).group("number")
        == "12"
    )


def test_full_names_accept_underscore_owners_and_cache_keys_do_not_collide():
    module = load_github_report()

    assert module._safe_full_name("example_org/repo", "f") == "example_org/repo"
    assert module._full_name_key("a/_b") != module._full_name_key("a_/b")
    for bad in ("example-org/..", "../x", "a/b/c", "a b/c"):
        try:
            module._safe_full_name(bad, "f")
        except module.ProviderError:
            pass
        else:
            raise AssertionError(f"{bad!r} was accepted")


def test_single_user_quality_and_excluded_commit_lines(tmp_path):
    config = write_config(tmp_path)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["quality"]["excluded_commits"] = {"101aaa0": "synthetic generated file"}
    config.write_text(json.dumps(data), encoding="utf-8")

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--quality",
    )

    assert result.returncode == 0, result.stderr
    assert "## Quality" in result.stdout
    assert "| Lines added | +8 |" in result.stdout
    assert "| Unique commits | 2 |" in result.stdout
    assert "| Commit→ticket linkage | 50.0% (1/2) |" in result.stdout
    assert "| Stale open PRs (>14d) | — |" in result.stdout


def test_configurable_ticket_regex_and_release_title_filters(tmp_path):
    config = write_config(tmp_path)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["quality"]["ticket_regex"] = r"\bNEVERMATCH-\d+\b"
    config.write_text(json.dumps(data), encoding="utf-8")

    ticket_result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--quality",
    )
    assert ticket_result.returncode == 0, ticket_result.stderr
    assert "| Commit→ticket linkage | 0.0% (0/2) |" in ticket_result.stdout

    config2 = write_config(tmp_path / "release-filter")
    release_result = run_cli(
        config2,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_TITLE_ONLY_RELEASE": "1"},
    )
    assert release_result.returncode == 0, release_result.stderr
    assert "| Merged PRs | 1 |" in release_result.stdout

    config3 = write_config(tmp_path / "branch-filter")
    branch_data = json.loads(config3.read_text(encoding="utf-8"))
    branch_data["quality"]["release_title_patterns"] = []
    branch_data["quality"]["release_branch_prefixes"] = []
    config3.write_text(json.dumps(branch_data), encoding="utf-8")
    branch_result = run_cli(config3, "report", "--user", "dev-one", "--days", "7")
    assert branch_result.returncode == 0, branch_result.stderr
    assert "| Merged PRs | 2 |" in branch_result.stdout


def test_provider_command_partitions_state_namespace(tmp_path):
    config = write_config(tmp_path)
    module = load_github_report()
    loaded = module.load_config(str(config))
    first_namespace = module._state_namespace(loaded)
    loaded.provider_command = "another-gh"
    assert module._state_namespace(loaded) != first_namespace


def test_cache_fresh_skip_and_no_cache_refresh(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-gh.log"
    env = {"FAKE_GH_LOG": str(log)}

    first = run_cli(config, "report", "--user", "dev-one", "--days", "7", env=env)
    assert first.returncode == 0, first.stderr
    first_calls = log.read_text(encoding="utf-8").splitlines()
    assert first_calls

    second = run_cli(config, "report", "--user", "dev-one", "--days", "7", env=env)
    assert second.returncode == 0, second.stderr
    second_calls = log.read_text(encoding="utf-8").splitlines()
    assert second_calls == [*first_calls, "api user"]

    refreshed = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--no-cache",
        env=env,
    )
    assert refreshed.returncode == 0, refreshed.stderr
    refreshed_calls = log.read_text(encoding="utf-8").splitlines()
    assert len(refreshed_calls) > len(first_calls)
    assert sum("search/issues" in line for line in refreshed_calls) > sum(
        "search/issues" in line for line in first_calls
    )


def test_recent_event_and_commit_buckets_are_refetched(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--user", "dev-one", "--days", "7")
    assert first.returncode == 0, first.stderr

    cache_base = state_cache_dir(config) / "dev-one"
    event_file = cache_base / "events" / "2026-02-10.json"
    commit_file = cache_base / "commits" / "1001" / "2026-02-10.json"
    event_file.write_text("[]", encoding="utf-8")
    commit_file.write_text("[]", encoding="utf-8")

    refreshed = run_cli(
        config, "report", "--user", "dev-one", "--days", "7", "--no-cache"
    )
    assert refreshed.returncode == 0, refreshed.stderr
    assert any(
        event.get("type") == "PushEvent"
        for event in json.loads(event_file.read_text(encoding="utf-8"))
    )
    assert json.loads(commit_file.read_text(encoding="utf-8"))[0]["id"] == "101aaa0001"


def test_late_merged_commit_lands_in_its_old_day_on_the_next_sync(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--user", "dev-one", "--days", "7")
    assert first.returncode == 0, first.stderr
    old_bucket = state_cache_dir(config) / "dev-one" / "commits" / "1001"
    old_bucket = old_bucket / "2026-02-04.json"
    assert [c["id"] for c in json.loads(old_bucket.read_text("utf-8"))] == [
        "101ccc0003"
    ]

    # The 24h sync gate expires; the commit dated 2026-02-04 now reached main.
    (tmp_path / "data" / ".lastsync").unlink()
    later = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_LATE_COMMIT": "1"},
    )

    assert later.returncode == 0, later.stderr
    assert "| Unique commits | 3 |" in later.stdout
    assert sorted(c["id"] for c in json.loads(old_bucket.read_text("utf-8"))) == [
        "101ccc0003",
        "101late0004",
    ]


def test_one_ranged_commit_call_per_repo_per_sync(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-gh.log"

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_LOG": str(log)},
    )

    assert result.returncode == 0, result.stderr
    calls = [
        line
        for line in log.read_text(encoding="utf-8").splitlines()
        if "/commits?author=" in line
    ]
    # One call covers both the 14-day and the 7-day window.
    assert len(calls) == 1
    assert all("since=2026-01-28T00:00:00Z" in line for line in calls)
    assert all("until=2026-02-10T23:59:59Z" in line for line in calls)


def test_corrupt_event_cache_is_refetched(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-gh.log"
    env = {"FAKE_GH_LOG": str(log)}

    first = run_cli(config, "report", "--user", "dev-one", "--days", "7", env=env)
    assert first.returncode == 0, first.stderr
    event_file = state_cache_dir(config) / "dev-one" / "events" / "2026-02-04.json"
    event_file.write_text("not-json", encoding="utf-8")
    before = log.read_text(encoding="utf-8").splitlines()

    refreshed = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--no-cache",
        env=env,
    )
    assert refreshed.returncode == 0, refreshed.stderr
    assert json.loads(event_file.read_text(encoding="utf-8")) == []
    assert len(log.read_text(encoding="utf-8").splitlines()) > len(before)


def test_malformed_lastsync_resets_to_stale(tmp_path):
    config = write_config(tmp_path)
    lastsync = tmp_path / "data" / ".lastsync"
    lastsync.parent.mkdir(parents=True, exist_ok=True)
    lastsync.write_text('{"entries": []}', encoding="utf-8")

    result = run_cli(config, "report", "--user", "dev-one", "--days", "7")

    assert result.returncode == 0, result.stderr
    assert isinstance(json.loads(lastsync.read_text(encoding="utf-8"))["entries"], dict)


def test_cached_named_report_renders_without_provider_binary(tmp_path):
    wrapper = tmp_path / "fake-gh-copy"
    wrapper.write_text(FAKE_GH.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    config = write_config(tmp_path, command=str(wrapper))
    first = run_cli(config, "report", "--user", "dev-one", "--days", "7")
    assert first.returncode == 0, first.stderr
    wrapper.unlink()

    cached = run_cli(config, "report", "--user", "dev-one", "--days", "7")

    assert cached.returncode == 0, cached.stderr
    assert "dev-one — Productivity Report" in cached.stdout


def test_output_write_error_is_concise(tmp_path):
    config = write_config(tmp_path)
    bad_output = tmp_path / "already-a-directory"
    bad_output.mkdir()

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--output",
        str(bad_output),
    )

    assert result.returncode == 2
    assert "could not write output" in result.stderr
    assert "Traceback" not in result.stderr


def test_report_resyncs_when_prior_window_json_missing(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-gh.log"
    env = {"FAKE_GH_LOG": str(log)}

    first = run_cli(config, "report", "--user", "dev-one", "--days", "7", env=env)
    assert first.returncode == 0, first.stderr
    before = log.read_text(encoding="utf-8").splitlines()
    (state_reports_dir(config) / "2026-02-10_dev-one_7d_previous.json").unlink()

    second = run_cli(config, "report", "--user", "dev-one", "--days", "7", env=env)
    assert second.returncode == 0, second.stderr
    after = log.read_text(encoding="utf-8").splitlines()
    assert len(after) > len(before)
    assert "| Lines added | +4 |" in second.stdout


def test_sync_failure_falls_back_only_when_local_reports_exist(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--user", "dev-one", "--days", "7")
    assert first.returncode == 0, first.stderr

    fallback = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--no-cache",
        env={"FAKE_GH_FAIL_ALL": "1"},
    )
    assert fallback.returncode == 0
    assert "sync failed; rendering existing local reports" in fallback.stderr
    assert "dev-one — Productivity Report" in fallback.stdout

    empty_config = write_config(tmp_path / "empty")
    missing = run_cli(
        empty_config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_FAIL_ALL": "1"},
    )
    assert missing.returncode == 1
    assert "sync failed and required local reports are absent" in missing.stderr


def test_invalid_static_provider_cache_is_refetched_before_reuse(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--user", "dev-one", "--days", "7")
    assert first.returncode == 0, first.stderr

    static_dir = state_cache_dir(config) / "dev-one" / "static"
    (static_dir / "user.json").write_text("[]", encoding="utf-8")
    (static_dir / "repo_example-org~example-repo.json").write_text(
        '{"id": "../bad", "name": "bad"}', encoding="utf-8"
    )

    healed = run_cli(config, "report", "--user", "dev-one", "--days", "7", "--no-cache")

    assert healed.returncode == 0, healed.stderr
    assert (
        json.loads((static_dir / "user.json").read_text(encoding="utf-8"))["id"] == 501
    )
    assert (
        json.loads(
            (static_dir / "repo_example-org~example-repo.json").read_text(
                encoding="utf-8"
            )
        )["id"]
        == 1001
    )


def test_provider_user_ids_are_validated(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_BAD_USER_ID": "1"},
    )

    assert result.returncode == 1
    assert "provider field user.id must be a numeric id" in result.stderr


def test_provider_ids_cannot_escape_cache_paths(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_BAD_REPO_ID": "1"},
    )

    assert result.returncode == 1
    assert "provider field events[].repo.id must be a numeric id" in result.stderr
    assert not (tmp_path / "data" / "cache" / "escape").exists()


def test_provider_commit_ids_are_validated_before_cache_write(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_BAD_COMMIT_ID": "1"},
    )

    assert result.returncode == 1
    assert "provider field commit.id must be a safe path component" in result.stderr
    commit_cache = state_cache_dir(config) / "dev-one" / "commits" / "1001"
    assert all(
        "../bad" not in path.read_text(encoding="utf-8")
        for path in commit_cache.glob("*.json")
    )


def test_configured_repo_paths_must_stay_outside_repo(tmp_path):
    config = write_config(tmp_path)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["paths"]["reports_dir"] = str(ROOT / "public-reports")
    config.write_text(json.dumps(data), encoding="utf-8")

    result = run_cli(config, "doctor")

    assert result.returncode == 2
    assert "paths.reports_dir" in result.stderr
    assert "must not resolve inside this repo" in result.stderr


def test_invalid_days_and_public_scope_output_rejected(tmp_path):
    config = write_config(tmp_path)

    bad_days = run_cli(config, "report", "--user", "dev-one", "--days", "0")
    assert bad_days.returncode == 2
    assert "--days must be a positive integer" in bad_days.stderr

    too_many_days = run_cli(config, "report", "--user", "dev-one", "--days", "184")
    assert too_many_days.returncode == 2
    assert "--days must be <= 183" in too_many_days.stderr

    bad_sync_days = run_cli(config, "sync", "--user", "dev-one", "--days", "0")
    assert bad_sync_days.returncode == 2
    assert "--days must be a positive integer" in bad_sync_days.stderr

    too_many_sync_days = run_cli(config, "sync", "--user", "dev-one", "--days", "184")
    assert too_many_sync_days.returncode == 2
    assert "--days must be <= 183" in too_many_sync_days.stderr

    with tempfile.TemporaryDirectory(dir=ROOT) as directory:
        public_output = Path(directory) / "report.md"
        result = run_cli(
            config,
            "report",
            "--user",
            "dev-one",
            "--days",
            "7",
            "--output",
            str(public_output),
        )
        assert result.returncode == 2
        assert "--output inside this repo" in result.stderr
        assert "dev-one — Productivity Report" not in result.stdout
        assert not public_output.exists()


def report_json(config: Path, username: str, days: int = 7) -> dict:
    path = state_reports_dir(config) / f"2026-02-10_{username}_{days}d.json"
    return json.loads(path.read_text(encoding="utf-8"))


def files_outside(root: Path, allowed: set[str]) -> list[Path]:
    return [
        path
        for path in root.rglob("*")
        if path.relative_to(root).parts[0] not in allowed
    ]


def test_same_title_commits_are_distinct_commits(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--quality",
        env={"FAKE_GH_SAME_TITLE": "1"},
    )

    assert result.returncode == 0, result.stderr
    report = report_json(config, "dev-one")
    assert report["totals"]["unique_commits"] == 3
    assert report["quality"]["ticket_linkage_total"] == 3
    assert "rebase_amend_dupes" not in report["quality"]
    assert "Rebase/amend rework" not in result.stdout


def test_fork_and_upstream_count_a_commit_once(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--no-filter",
        env={"FAKE_GH_FORK": "1"},
    )

    assert result.returncode == 0, result.stderr
    totals = report_json(config, "dev-one")["totals"]
    assert totals["active_repos"] == 2
    assert totals["unique_commits"] == 2
    assert totals["commit_lines_added"] == 18
    assert totals["duplicate_commits_excluded"] == 3


def test_event_type_filter_keeps_non_activity_repos_out(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-gh.log"

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_LOG": str(log)},
    )

    assert result.returncode == 0, result.stderr
    assert "starred-repo" not in log.read_text(encoding="utf-8")
    assert "skipping unavailable repository" not in result.stderr
    assert report_json(config, "dev-one")["totals"]["active_repos"] == 1


def test_unavailable_repositories_are_skipped_with_a_note(tmp_path):
    for status in ("403", "404", "451"):
        config = write_config(tmp_path / status)
        result = run_cli(
            config,
            "report",
            "--user",
            "dev-one",
            "--days",
            "7",
            env={"FAKE_GH_GONE_STATUS": status},
        )
        assert result.returncode == 0, result.stderr
        assert (
            "skipping unavailable repository example-org/gone-repo "
            f"(HTTP {status})" in result.stderr
        )
        assert report_json(config, "dev-one")["totals"]["active_repos"] == 1
        # A deleted repository is final, so the next run can use the cache.
        final = status != "403"
        assert ("no longer see are left out" in result.stdout) is final
        again = run_cli(
            config,
            "report",
            "--user",
            "dev-one",
            "--days",
            "7",
            env={"FAKE_GH_GONE_STATUS": status},
        )
        assert ("skipping unavailable" not in again.stderr) is final

    config = write_config(tmp_path / "empty")
    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_EMPTY_REPO": "1"},
    )
    assert result.returncode == 0, result.stderr
    assert (
        "skipping unavailable repository example-org/empty-repo (HTTP 409)"
        in result.stderr
    )
    totals = report_json(config, "dev-one")["totals"]
    assert totals["active_repos"] == 1
    assert totals["unique_commits"] == 2


def test_server_error_on_a_repository_fails_the_sync(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_GONE_STATUS": "500"},
    )

    assert result.returncode == 1
    assert "sync failed for dev-one" in result.stderr
    assert "HTTP 500" in result.stderr


def test_malicious_repository_names_are_rejected_before_any_write(tmp_path):
    for toggle in ("FAKE_GH_EVIL_EVENT_REPO", "FAKE_GH_EVIL_SEARCH_URL"):
        root = tmp_path / toggle
        config = write_config(root)
        result = run_cli(
            config,
            "report",
            "--user",
            "dev-one",
            "--days",
            "7",
            env={toggle: "1"},
        )
        assert result.returncode == 1, toggle
        assert "must be an owner/name repository name" in result.stderr
        assert files_outside(root, {"config.json", "data", "logs"}) == []
        assert not any(".." in path.name for path in root.rglob("*"))


def test_search_reads_every_page():
    module = load_github_report()

    class PagedProvider(module.GhProvider):
        def __init__(self):
            super().__init__(str(FAKE_GH), 5)
            self.pages = []

        def api(self, endpoint):
            number = int(urllib.parse.parse_qs(endpoint.split("?", 1)[1])["page"][0])
            self.pages.append(number)
            size = 100 if number == 1 else 50
            return {
                "total_count": 150,
                "items": [{"page": number, "index": i} for i in range(size)],
            }

    provider = PagedProvider()
    items, incomplete = provider.search(
        "issues", "type:pr", "created", "2026-02-01", "2026-02-10"
    )

    assert provider.pages == [1, 2]
    assert len(items) == 150
    assert items[-1] == {"page": 2, "index": 49}
    assert incomplete is False


def test_incomplete_search_results_are_not_cached(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_SEARCH_INCOMPLETE": "1"},
    )

    assert result.returncode == 0, result.stderr
    assert "authored search returned incomplete results" in result.stderr
    assert "GitHub activity results are incomplete" in result.stdout
    assert "| Merged PRs | 0 |" in result.stdout
    static_dir = state_cache_dir(config) / "dev-one" / "static"
    assert not list(static_dir.glob("search_authored_*"))
    assert list(static_dir.glob("search_commits_*"))

    # The short result is not kept for the day: the next run searches again.
    again = run_cli(config, "report", "--user", "dev-one", "--days", "7")
    assert again.returncode == 0, again.stderr
    assert "| Merged PRs | 1 |" in again.stdout


def test_review_approval_and_open_pr_counts(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(config, "report", "--user", "dev-one", "--days", "7")
    assert result.returncode == 0, result.stderr
    other = run_cli(config, "report", "--user", "dev-two", "--days", "7")
    assert other.returncode == 0, other.stderr

    one = report_json(config, "dev-one")
    # PR 2 also carries another reviewer's reviews, a pending draft and an
    # out-of-window review; only dev-one's two in-window reviews count.
    assert one["totals"]["reviews_given"] == 1
    assert one["totals"]["approvals_given"] == 1
    assert [r["state"] for r in one["reviews"]] == ["COMMENTED"]
    assert (
        json.loads(
            (
                state_reports_dir(config) / "2026-02-10_dev-one_7d_previous.json"
            ).read_text()
        )["totals"]["reviews_given"]
        == 1
    )
    two = report_json(config, "dev-two")
    assert two["totals"]["open_prs"] == 1
    assert two["totals"]["approvals_given"] == 1
    assert one["totals"]["open_prs"] == 0
    assert "| Open PRs | 0 |" in result.stdout
    assert "| Approvals | 1 |" in result.stdout


def test_revert_detection_by_merge_sha_and_repo_scope(tmp_path):
    config = write_config(tmp_path)
    by_sha = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--quality",
        env={"FAKE_GH_REVERT_BY_SHA": "1"},
    )
    assert by_sha.returncode == 0, by_sha.stderr
    assert "| **Revert rate** | 1/1 (100.0%) |" in by_sha.stdout

    config = write_config(tmp_path / "foreign")
    foreign = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--quality",
        env={"FAKE_GH_FOREIGN_REVERT": "1"},
    )
    assert foreign.returncode == 0, foreign.stderr
    assert "| **Revert rate** | 0/1 (0.0%) |" in foreign.stdout


def test_self_authored_reverts_and_line_volume(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--quality",
        env={"FAKE_GH_SELF_REVERT": "1"},
    )

    assert result.returncode == 0, result.stderr
    assert "| Reverts self-authored | 1 |" in result.stdout
    quality = report_json(config, "dev-one")["quality"]
    assert quality["self_authored_reverts"] == 1
    assert quality["revert_line_volume"] == 8


def test_stale_open_prs_over_a_30_day_window(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(config, "report", "--user", "dev-one", "--days", "30", "--quality")

    assert result.returncode == 0, result.stderr
    assert "| Stale open PRs (>14d) | 1 of 1 |" in result.stdout


def test_revert_scan_overflow_degrades_quality_without_aborting(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-gh.log"

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        "--quality",
        env={"FAKE_GH_DEFAULT_BRANCH_FLOOD": "1", "FAKE_GH_LOG": str(log)},
    )

    assert result.returncode == 0, result.stderr
    assert "revert scan skipped for example-org/example-repo" in result.stderr
    assert "Revert scan skipped" in result.stdout
    assert "example-org/example-repo" in result.stdout
    assert report_json(config, "dev-one")["quality"]["revert_scan_skipped"] == [
        "example-org/example-repo"
    ]
    scans = [
        line
        for line in log.read_text(encoding="utf-8").splitlines()
        if "/commits?since=" in line
    ]
    # One bounded scan per repository per run.
    assert len(scans) == 21
    assert "| **Revert rate** | — |" in result.stdout


def test_pull_cache_is_reused_until_updated_at_changes(tmp_path, monkeypatch):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))
    log = tmp_path / "fake-gh.log"
    monkeypatch.setenv("FAKE_GH_LOG", str(log))
    builder = module.UserReportBuilder(
        config, module.GhProvider(str(FAKE_GH), 5), quiet=True
    )
    project = {
        "id": "1001",
        "name": "example-org/example-repo",
        "full_name": "example-org/example-repo",
    }
    cache_base = tmp_path / "cache-base"

    def calls() -> int:
        return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0

    first = builder._fetch_pull(project, 1, "2026-02-10T11:00:00Z", cache_base)
    assert first["number"] == 1
    assert calls() == 1
    builder._fetch_pull(project, 1, "2026-02-10T11:00:00Z", cache_base)
    assert calls() == 1
    builder._fetch_pull(project, 1, "2026-02-12T08:00:00Z", cache_base)
    assert calls() == 2


def test_stale_repository_lookup_is_refetched(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-gh.log"
    env = {"FAKE_GH_LOG": str(log)}
    first = run_cli(config, "report", "--user", "dev-one", "--days", "7", env=env)
    assert first.returncode == 0, first.stderr
    lookup = "api repos/example-org/example-repo"

    def lookups() -> int:
        return log.read_text(encoding="utf-8").splitlines().count(lookup)

    assert lookups() == 1
    cached = state_cache_dir(config) / "dev-one" / "static"
    cached = cached / "repo_example-org~example-repo.json"
    old = cached.stat().st_mtime - 8 * 24 * 3600
    os.utime(cached, (old, old))
    (tmp_path / "data" / ".lastsync").unlink()

    second = run_cli(config, "report", "--user", "dev-one", "--days", "7", env=env)

    assert second.returncode == 0, second.stderr
    assert lookups() == 2


def test_safety_cap_aborts_the_cli_with_exit_2(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "dev-one",
        "--days",
        "7",
        env={"FAKE_GH_SEARCH_OVERCAP": "1"},
    )

    assert result.returncode == 2
    assert "exceeded 1000 results" in result.stderr
    assert "Productivity Report" not in result.stdout


def test_gh_host_partitions_state_only_when_set(tmp_path, monkeypatch):
    module = load_github_report()
    loaded = module.load_config(str(write_config(tmp_path)))
    monkeypatch.delenv("GH_HOST", raising=False)
    default = module._state_namespace(loaded)
    monkeypatch.setenv("GH_HOST", "github.example.invalid")
    assert module._state_namespace(loaded) != default
    assert "github.example.invalid" in module._sync_key(loaded, "dev-one", 7, False)


class FakeClock:
    def __init__(self):
        self.now = 1_000_000.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def rate_limited_provider(module, monkeypatch, tmp_path, kind, *, once=True):
    monkeypatch.setenv("FAKE_GH_RATE_LIMIT", kind)
    if once:
        monkeypatch.setenv("FAKE_GH_RATE_LIMIT_STATE", str(tmp_path / f"{kind}.state"))
    else:
        monkeypatch.delenv("FAKE_GH_RATE_LIMIT_STATE", raising=False)
    provider = module.GhProvider(str(FAKE_GH), 5)
    provider.quiet = True
    clock = FakeClock()
    provider.clock = clock.time
    provider.sleep = clock.sleep
    return provider, clock


def test_rate_limited_calls_back_off_and_retry(tmp_path, monkeypatch):
    module = load_github_report()

    provider, clock = rate_limited_provider(module, monkeypatch, tmp_path, "secondary")
    assert provider.api("users/dev-one")["id"] == 501
    assert clock.sleeps == [module.RATE_LIMIT_BASE_WAIT_SECS]

    provider, clock = rate_limited_provider(module, monkeypatch, tmp_path, "429")
    assert provider.api("users/dev-one")["id"] == 501
    assert clock.sleeps == [module.RATE_LIMIT_BASE_WAIT_SECS]

    provider, clock = rate_limited_provider(module, monkeypatch, tmp_path, "primary")
    monkeypatch.setenv("FAKE_GH_RATE_LIMIT_RESET", str(int(clock.time()) + 2))
    assert provider.api("users/dev-one")["id"] == 501
    assert clock.sleeps == [3]


def test_rate_limit_retries_stop_at_the_wait_budget(tmp_path, monkeypatch):
    module = load_github_report()
    provider, clock = rate_limited_provider(
        module, monkeypatch, tmp_path, "secondary", once=False
    )

    try:
        provider.api("repos/example-org/example-repo")
    except module.ProviderRateLimitError as exc:
        assert not isinstance(exc, module.ProviderUnavailableError)
        assert exc.status == 403
    else:
        raise AssertionError("an endless rate limit did not raise")
    assert sum(clock.sleeps) <= module.RATE_LIMIT_MAX_TOTAL_WAIT_SECS
    assert clock.sleeps == [60, 120, 240]


def _worked_example() -> dict:
    reference = (
        ROOT
        / "github-report"
        / "skills"
        / "github-report"
        / "references"
        / "configuration.md"
    ).read_text(encoding="utf-8")
    block = reference.split("## Worked example", 1)[1].split("```json\n", 1)[1]
    return json.loads(block.split("```", 1)[0])


def test_reference_worked_example_loads_without_warnings(tmp_path, capsys):
    example = _worked_example()
    assert set(example) <= {"provider", "quality", "paths", "logging"}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(example), encoding="utf-8")
    module = load_github_report()
    loaded = module.load_config(str(path))
    assert capsys.readouterr().err == ""
    assert loaded.logging_enabled is True
    assert "quality.review_bot_usernames" in loaded.overrides


def test_reference_documents_every_config_key():
    module = load_github_report()
    reference = (
        ROOT
        / "github-report"
        / "skills"
        / "github-report"
        / "references"
        / "configuration.md"
    ).read_text(encoding="utf-8")
    for section, keys in module.CONFIG_SECTIONS.items():
        for key in keys:
            assert f"`{section}.{key}`" in reference


def test_empty_config_uses_defaults_and_doctor_lists_changed_keys(tmp_path):
    module = load_github_report()
    empty = tmp_path / "empty.json"
    empty.write_text("{}", encoding="utf-8")
    loaded = module.load_config(str(empty))
    assert loaded.provider_command == module.DEFAULT_CONFIG["provider"]["command"]
    assert loaded.overrides == []

    config = write_config(tmp_path)
    doctor = run_cli(config, "doctor")
    assert doctor.returncode == 0, doctor.stderr
    assert f"github-report doctor: config {config}" in doctor.stdout
    assert (
        "keys changed from defaults: provider.command, provider.timeout_sec"
        in doctor.stdout
    )


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (b"\xff", "invalid UTF-8"),
        (b"null", "non-list page"),
        (b"[{}, false]", "non-object records"),
        (b'[{"created_at": "2026-02-30"}]', "provider timestamp"),
    ],
)
def test_malformed_provider_pages_are_not_treated_as_complete(
    tmp_path, payload, message
):
    module = load_github_report()
    script = tmp_path / "provider.py"
    script.write_text(
        f"import sys\nsys.stdout.buffer.write({payload!r})\n", encoding="utf-8"
    )
    command = module.shlex.join([sys.executable, str(script)])
    with pytest.raises(module.ProviderError, match=message):
        module.GhProvider(command, 5).api_paginated("example-endpoint")


def test_date_boundaries_and_malformed_timestamps(monkeypatch):
    module = load_github_report()
    monkeypatch.setenv("GITHUB_REPORT_TODAY", "2026-2-01")
    with pytest.raises(module.ConfigError, match="YYYY-MM-DD"):
        module._today()
    monkeypatch.setenv("GITHUB_REPORT_TODAY", "0001-01-01")
    with pytest.raises(module.ConfigError, match="supported date range"):
        module._check_days(7)
    assert module._generate_dates("9999-12-31", "9999-12-31") == ["9999-12-31"]
    with pytest.raises(module.ProviderError, match="timestamp"):
        module._timestamp_day({"date": "2026-02-01"})
    assert module._cycle_hours("2026-02-01T10:00:00", "2026-02-01T11:00:00Z") is None
    assert module._cycle_hours("2026-02-01T10:00:00Z", "2026-02-01T11:00:00Z") == 1


def test_concurrent_freshness_writes_preserve_distinct_entries(tmp_path):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(
            pool.map(
                lambda days: module._mark_fresh(config, "dev-one", days, False),
                range(1, 25),
            )
        )
    assert len(module._load_lastsync(config)["entries"]) == 24


def test_failed_atomic_publication_keeps_previous_report(tmp_path, monkeypatch):
    module = load_github_report()
    path = tmp_path / "output.json"
    module._dump_json(path, {"complete": True})

    def fail_replace(source, destination):
        assert destination == path
        assert source != path
        assert json.loads(path.read_text(encoding="utf-8")) == {"complete": True}
        raise OSError("synthetic write failure")

    monkeypatch.setattr(module.os, "replace", fail_replace)
    with pytest.raises(OSError, match="synthetic write failure"):
        module._dump_json(path, {"complete": False})
    assert list(tmp_path.iterdir()) == [path]
    assert json.loads(path.read_text(encoding="utf-8")) == {"complete": True}


def test_search_marks_unflagged_truncated_results_incomplete():
    module = load_github_report()

    class ShortProvider(module.GhProvider):
        def api(self, endpoint):
            return {
                "total_count": 2,
                "items": [{}] if endpoint.endswith("&page=1") else [],
                "incomplete_results": False,
            }

    provider = ShortProvider(str(FAKE_GH), 5)
    items, incomplete = provider.search(
        "issues", "type:pr", "created", "2026-02-01", "2026-02-10"
    )
    assert items == [{}]
    assert incomplete


def test_rebuilds_invalid_saved_report_and_recovers_default_login(tmp_path):
    config = write_config(tmp_path)
    initial = run_cli(config, "report", "--days", "7")
    assert initial.returncode == 0, initial.stderr
    path = state_reports_dir(config) / "2026-02-10_dev-one_7d.json"
    path.write_text("[]", encoding="utf-8")
    rebuilt = run_cli(config, "report", "--days", "7")
    assert rebuilt.returncode == 0, rebuilt.stderr
    assert (
        json.loads(path.read_text(encoding="utf-8"))["metadata"]["username"]
        == "dev-one"
    )

    offline = run_cli(config, "report", "--days", "7", env={"FAKE_GH_FAIL_ALL": "1"})
    assert offline.returncode == 0, offline.stderr
    assert "using saved login dev-one" in offline.stderr
    assert "# dev-one — Productivity Report" in offline.stdout


def test_zero_p90_is_rendered_as_a_measured_cycle_time(monkeypatch):
    module = load_github_report()
    report = {"quality": {"cycle_time_p50_h": 0.0, "cycle_time_p90_h": 0.0}}
    monkeypatch.setattr(module, "_load_report", lambda *args, **kwargs: report)
    assert any(
        "p50 0.0h / p90 0.0h" in line
        for line in module._render_quality(None, "dev-one", 7)
    )


def test_relative_provider_command_keeps_explicit_local_path(tmp_path, monkeypatch):
    module = load_github_report()
    launcher = tmp_path / "my-gh"
    launcher.symlink_to(FAKE_GH)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.defpath)
    assert module._provider_command_exists("./my-gh")
    assert module.GhProvider("./my-gh", 5).current_login() == "dev-one"


def test_rebuild_fetches_activity_even_with_same_day_search_cache(tmp_path):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))

    class ChangingProvider(module.GhProvider):
        results: list = []

        def search(self, *args):
            return self.results, False

    provider = ChangingProvider(str(FAKE_GH), 5)
    builder = module.UserReportBuilder(config, provider)
    args = (
        tmp_path,
        "commits",
        "commits",
        "author:dev-one",
        "committer-date",
        "2026-02-04",
        "2026-02-10",
        7,
    )
    assert builder._search_activity(*args) == []
    provider.results = [{"repository": {"full_name": "example-org/project"}}]
    assert builder._search_activity(*args) == [{"repo": "example-org/project"}]


def test_prs_and_reviews_survive_alias_resolution_and_unreadable_commits(
    tmp_path, monkeypatch
):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))
    monkeypatch.setenv("GITHUB_REPORT_TODAY", "2026-02-10")

    class RepositoryProvider(module.GhProvider):
        def api(self, endpoint):
            if endpoint == "repos/example-org/project":
                return {"id": 1001, "full_name": "Example-Org/Canonical"}
            if endpoint == "repos/Example-Org/Canonical/pulls/1":
                return {
                    "number": 1,
                    "created_at": "2026-02-10T09:00:00Z",
                    "merged_at": "2026-02-10T11:00:00Z",
                }
            return super().api(endpoint)

        def api_paginated(self, endpoint, **kwargs):
            if endpoint.startswith("repos/Example-Org/Canonical/commits?"):
                raise module.ProviderUnavailableError("contents unavailable", 403)
            if endpoint == "repos/Example-Org/Canonical/pulls/2/reviews":
                return [
                    {
                        "user": {"login": "dev-one"},
                        "state": "APPROVED",
                        "submitted_at": "2026-02-10T10:00:00Z",
                    }
                ]
            return super().api_paginated(endpoint, **kwargs)

    provider = RepositoryProvider(str(FAKE_GH), 5)
    builder = module.UserReportBuilder(config, provider)
    monkeypatch.setattr(builder, "_fetch_events", lambda *args, **kwargs: (0, 0))

    def search(cache, name, *args):
        return {
            "commits": [],
            "authored": [
                {
                    "repo": "example-org/project",
                    "number": 1,
                    "merged_at": "2026-02-10T11:00:00Z",
                }
            ],
            "reviewed": [{"repo": "example-org/project", "number": 2}],
        }[name]

    monkeypatch.setattr(builder, "_search_activity", search)
    path = builder.build("dev-one", 7)
    totals = json.loads(path.read_text(encoding="utf-8"))["totals"]
    assert totals["active_repos"] == 1
    assert totals["merged_prs"] == totals["approvals_given"] == 1
    assert totals["unique_commits"] == 0


def test_commit_file_filter_reads_later_pages(tmp_path):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))

    class PagedProvider(module.GhProvider):
        pages: list = []

        def api(self, endpoint):
            self.pages.append(endpoint)
            files = [{"filename": f"src/file-{i}", "additions": 1} for i in range(100)]
            if endpoint.endswith("&page=2"):
                files = [{"filename": "README.md", "additions": 10}]
            return {"sha": "abc1234", "stats": {"additions": 110}, "files": files}

    provider = PagedProvider(str(FAKE_GH), 5)
    builder = module.UserReportBuilder(config, provider)
    project = {"id": "1", "full_name": "example-org/project"}
    result = builder._commit_lines_filtered(
        project, {"id": "abc1234"}, tmp_path, ["*.md"], 0
    )
    assert result[:4] == (110, 0, 100, 0)
    assert len(provider.pages) == 2
    assert provider.pages[-1].endswith("&page=2")
    assert (
        builder._commit_lines_filtered(
            project, {"id": "abc1234"}, tmp_path, ["*.md"], 0
        )
        == result
    )
    assert len(provider.pages) == 2


def test_pr_discussion_notes_refresh_after_an_earlier_nonempty_result(tmp_path):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))

    class NotesProvider(module.GhProvider):
        users: list = ["example-review-bot"]

        def api_paginated(self, endpoint, **kwargs):
            return (
                [{"user": {"login": user}} for user in self.users]
                if endpoint.endswith("/comments")
                else []
            )

    provider = NotesProvider(str(FAKE_GH), 5)
    project = {"id": "1", "full_name": "example-org/project"}
    builder = module.UserReportBuilder(config, provider)
    assert builder._fetch_pr_notes(project, 1, tmp_path) == [
        {"login": "example-review-bot", "type": "", "kind": "comment"}
    ]
    provider.users = ["example-review-bot", "dev-two"]
    assert [
        entry["login"] for entry in builder._fetch_pr_notes(project, 1, tmp_path)
    ] == provider.users


def test_pagination_probe_accepts_exact_quality_cap():
    module = load_github_report()

    class FullPages(module.GhProvider):
        def api(self, endpoint):
            return [{}] * 100 if int(endpoint.rsplit("=", 1)[1]) <= 20 else []

    provider = FullPages(str(FAKE_GH), 5)
    assert (
        len(provider.api_paginated("commits", max_pages=20, probe_limit=True)) == 2000
    )


def test_empty_release_prefix_is_rejected(tmp_path):
    config = write_config(tmp_path)
    raw = json.loads(config.read_text())
    raw.setdefault("quality", {})["release_branch_prefixes"] = [""]
    config.write_text(json.dumps(raw))
    result = run_cli(config, "paths")
    assert result.returncode == 2
    assert "quality.release_branch_prefixes" in result.stderr


def test_event_feed_refresh_preserves_earlier_observations(tmp_path):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))
    bucket = tmp_path / "events" / "2026-02-10.json"
    old = {"id": "1", "created_at": "2026-02-10T01:00:00Z"}
    current = {"id": "2", "created_at": "2026-02-10T02:00:00Z"}
    module._dump_json(bucket, [old])

    class RollingFeed(module.GhProvider):
        def api_paginated(self, *args, **kwargs):
            return [current]

    builder = module.UserReportBuilder(config, RollingFeed(str(FAKE_GH), 5))
    for _ in range(2):
        builder._fetch_events(["2026-02-10"], "2026-02-10", "dev-one", tmp_path)
    assert json.loads(bucket.read_text()) == [old, current]


def test_unavailable_review_marks_partial_result(tmp_path):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))
    builder = module.UserReportBuilder(config, module.GhProvider(str(FAKE_GH), 5))

    def fetch(project, number, *args, **kwargs):
        if number == 1:
            raise module.ProviderUnavailableError("missing pull request", 404)
        return [
            {
                "login": "dev-one",
                "state": "COMMENTED",
                "submitted_at": "2026-02-10T00:00:00Z",
            }
        ]

    builder._fetch_pr_reviews = fetch
    reviews, approvals = builder._reviews(
        "dev-one",
        [{"repo": "example-org/example-repo", "number": i} for i in (1, 2)],
        [{"full_name": "example-org/example-repo"}],
        "2026-02-10",
        "2026-02-10",
        tmp_path,
    )
    assert [row["number"] for row in reviews] == [2]
    assert not approvals
    assert builder.incomplete


def test_search_cap_renders_existing_windows(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--days", "7")
    assert first.returncode == 0, first.stderr
    fallback = run_cli(
        config,
        "report",
        "--days",
        "7",
        "--no-cache",
        env={"FAKE_GH_SEARCH_OVERCAP": "1"},
    )
    assert fallback.returncode == 0, fallback.stderr
    assert "rendering existing local reports" in fallback.stderr
    assert "Productivity Report" in fallback.stdout


def test_doctor_checks_existing_lastsync_parent(tmp_path, monkeypatch):
    module = load_github_report()
    config = write_config(tmp_path)
    loaded = module.load_config(str(config))
    module._dump_json(loaded.paths.lastsync, {})
    original = module.tempfile.TemporaryFile
    probed = []

    def probe(*args, **kwargs):
        probed.append(kwargs["dir"])
        return original(*args, **kwargs)

    monkeypatch.setattr(module.tempfile, "TemporaryFile", probe)
    assert module.main(["doctor", "--config", str(config)]) == 0
    assert probed.count(loaded.paths.lastsync.parent) == 2


def test_report_works_without_default_config(tmp_path):
    provider_bin = tmp_path / "bin"
    provider_bin.mkdir()
    (provider_bin / "gh").symlink_to(FAKE_GH)
    config_home = tmp_path / "config"
    result = run_cli(
        None,
        "report",
        "--days",
        "1",
        env={
            "PATH": f"{provider_bin}:{os.environ['PATH']}",
            "AI_DEV_TOOLS_CONFIG_HOME": str(config_home),
            "AI_DEV_TOOLS_DATA_HOME": str(tmp_path / "data"),
        },
    )
    assert result.returncode == 0, result.stderr
    assert "Productivity Report" in result.stdout
    assert not (config_home / "github-report" / "config.json").exists()


def test_implicit_gh_host_partitions_existing_reports(tmp_path, monkeypatch):
    monkeypatch.delenv("GH_HOST", raising=False)
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--days", "1")
    assert first.returncode == 0, first.stderr
    first_namespace = state_reports_dir(config)
    second = run_cli(
        config,
        "report",
        "--days",
        "1",
        env={"FAKE_GH_HOST": "enterprise.example.invalid"},
    )
    assert second.returncode == 0, second.stderr
    assert first_namespace != state_reports_dir(config)
    assert list(state_reports_dir(config).glob("*_1d.json"))


def test_changed_filter_does_not_subtract_new_commits_from_prior_window(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--days", "7")
    assert first.returncode == 0, first.stderr
    report_path = state_reports_dir(config) / "2026-02-10_dev-one_7d_previous.json"
    baseline = report_path.read_bytes()
    updated = run_cli(
        config,
        "report",
        "--days",
        "7",
        "--no-filter",
        env={"FAKE_GH_LATE_COMMIT": "1"},
    )
    assert updated.returncode == 0, updated.stderr
    assert report_json(config, "dev-one")["totals"]["unique_commits"] == 3
    assert report_path.read_bytes() == baseline
    assert json.loads(baseline)["totals"]["unique_commits"] == 1
