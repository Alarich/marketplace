from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import tempfile
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GITLAB_REPORT = ROOT / "gitlab-report" / "bin" / "gitlab-report"
FAKE_GLAB = ROOT / "tests" / "fixtures" / "gitlab-report" / "fake-glab"


def load_gitlab_report():
    loader = importlib.machinery.SourceFileLoader(
        "gitlab_report_cli", str(GITLAB_REPORT)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def write_config(tmp_path: Path, *, command: str | None = None) -> Path:
    config = {
        "provider": {
            "command": command or str(FAKE_GLAB),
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
    module = load_gitlab_report()
    loaded = module.load_config(str(config))
    return loaded.paths.reports_dir / module._state_namespace(loaded)


def state_cache_dir(config: Path) -> Path:
    module = load_gitlab_report()
    loaded = module.load_config(str(config))
    return loaded.paths.cache_dir / module._state_namespace(loaded)


def run_cli(config: Path | None, *args: str, env: dict[str, str] | None = None):
    cmd = [str(GITLAB_REPORT), *args]
    if config is not None:
        cmd.extend(["--config", str(config)])
    full_env = dict(os.environ)
    full_env["GITLAB_REPORT_TODAY"] = "2026-02-10"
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
        [str(GITLAB_REPORT), "init", "--config", str(config)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "created config" in first.stdout
    original = config.read_text(encoding="utf-8")
    module = load_gitlab_report()
    assert json.loads(original) == module.DEFAULT_CONFIG
    data_dir = data_home / "gitlab-report"
    assert (data_dir / "cache").is_dir()
    assert data_dir.stat().st_mode & 0o777 == 0o700

    config.write_text('{"sentinel": true}\n', encoding="utf-8")
    preserved = subprocess.run(
        [str(GITLAB_REPORT), "init", "--config", str(config)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "config exists" in preserved.stdout
    assert config.read_text(encoding="utf-8") == '{"sentinel": true}\n'

    forced = subprocess.run(
        [str(GITLAB_REPORT), "init", "--config", str(config), "--force"],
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
    assert f"provider-command: {FAKE_GLAB}" in paths.stdout
    assert f"reports: {tmp_path / 'data' / 'reports'}" in paths.stdout

    doctor = run_cli(config, "doctor")
    assert doctor.returncode == 0
    assert "gitlab-report doctor: ok" in doctor.stdout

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

    non_executable = tmp_path / "fake-glab-nonexec"
    non_executable.write_text(FAKE_GLAB.read_text(encoding="utf-8"), encoding="utf-8")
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
    module = load_gitlab_report()
    provider = module.GlabProvider(str(FAKE_GLAB), 5)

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
        module.GlabProvider(str(FAKE_GLAB), 1).api("slow")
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
    wrapper = home / "fake-glab"
    wrapper.write_text(FAKE_GLAB.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    config = write_config(tmp_path, command="~/fake-glab")

    doctor = run_cli(config, "doctor", env={"HOME": str(home)})
    report = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        env={"HOME": str(home)},
    )

    assert doctor.returncode == 0, doctor.stderr
    assert report.returncode == 0, report.stderr


def test_missing_provider_fails_for_sync_and_report_without_cache(tmp_path):
    config = write_config(tmp_path, command=str(tmp_path / "missing-glab"))

    sync = run_cli(config, "sync", "--user", "example.user1", "--days", "7")
    assert sync.returncode == 2
    assert "provider command not found" in sync.stderr
    assert "provider.command" in sync.stderr

    report = run_cli(config, "report", "--user", "example.user1", "--days", "7")
    assert report.returncode == 1
    assert "sync failed and required local reports are absent" in report.stderr
    assert "sync failed for example.user1" in report.stderr


def test_report_renders_quality_and_exact_totals(tmp_path):
    config = write_config(tmp_path)
    result = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        "--quality",
        "--output",
    )

    assert result.returncode == 0, result.stderr
    assert "# example.user1 — Productivity Report" in result.stdout
    assert "| Metric | example.user1 |" in result.stdout
    assert "| Lines added | +18 |" in result.stdout
    assert "| Lines added | +4 |" in result.stdout
    assert "| Lines added | +14 |" in result.stdout
    assert "## Quality" in result.stdout
    assert "| **Revert rate** | 1/1 (100.0%) |" in result.stdout
    assert "| Self-merge rate | 100.0% |" in result.stdout
    assert "| **Independent-review rate** | 100.0% |" in result.stdout
    assert "| Human discussion rate | 100.0% |" in result.stdout
    assert "| Rebase/amend rework | 0 |" in result.stdout
    assert "- !1 in Synthetic App — PROJ-101 MR" in result.stdout
    assert "## Per-Project Breakdown — User One" in result.stdout
    assert "## Daily Lines of Code — User One" in result.stdout

    output_file = state_reports_dir(config) / "2026-02-10_example.user1_7d.md"
    assert output_file.read_text(encoding="utf-8") == result.stdout
    user_one = json.loads(
        (state_reports_dir(config) / "2026-02-10_example.user1_7d.json").read_text(
            encoding="utf-8"
        )
    )
    assert user_one["totals"]["unique_commits"] == 2
    assert user_one["totals"]["commit_lines_added"] == 18
    assert user_one["totals"]["reviews_given"] == 1
    assert user_one["quality"]["ticket_linkage_matched"] == 1
    assert user_one["daily_lines"]["2026-02-04"]["add"] == 8
    assert user_one["daily_lines"]["2026-02-10"]["add"] == 10

    other = run_cli(
        config, "report", "--user", "example.user2", "--days", "7", "--quality"
    )
    assert other.returncode == 0, other.stderr
    assert "| **Revert rate** | 0/1 (0.0%) |" in other.stdout
    assert "| **Independent-review rate** | 0.0% |" in other.stdout


def test_default_user_is_the_signed_in_glab_user(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-glab.log"

    result = run_cli(
        config,
        "report",
        "--days",
        "7",
        env={"FAKE_GLAB_LOG": str(log), "FAKE_GLAB_USER": "example.user2"},
    )

    assert result.returncode == 0, result.stderr
    assert "# example.user2 — Productivity Report" in result.stdout
    assert "api user" in log.read_text(encoding="utf-8").splitlines()
    assert not any("auth status" in line for line in log.read_text().splitlines())


def test_doctor_reports_login_and_host(tmp_path):
    config = write_config(tmp_path)

    doctor = run_cli(config, "doctor")

    assert doctor.returncode == 0, doctor.stderr
    assert f"gitlab-report doctor: fake-glab found at {FAKE_GLAB}" in doctor.stdout
    assert (
        "gitlab-report doctor: signed in as example.user1 on gitlab.example.invalid"
        in doctor.stdout
    )


def test_doctor_fails_with_next_step_when_signed_out(tmp_path):
    config = write_config(tmp_path)

    doctor = run_cli(config, "doctor", env={"FAKE_GLAB_UNAUTHENTICATED": "1"})

    assert doctor.returncode == 2
    assert "fake-glab is not signed in or cannot reach GitLab" in doctor.stderr
    assert "run `fake-glab auth login`" in doctor.stderr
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
    config.write_text(json.dumps({"provider": {"command": str(FAKE_GLAB)}}))
    loaded = load_gitlab_report().load_config(str(config))

    assert loaded.quality.release_patterns == []
    assert loaded.quality.release_branch_prefixes == ()


def test_single_user_path_filtering_default_and_no_filter(tmp_path):
    config = write_config(tmp_path)

    filtered = run_cli(config, "report", "--user", "example.user1", "--days", "7")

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
        (state_reports_dir(config) / "2026-02-10_example.user1_7d.json").read_text(
            encoding="utf-8"
        )
    )
    assert report["totals"]["commit_filter_threshold"] == 0
    assert "*.md" in report["totals"]["commit_filter_globs"]
    diff_cache = (
        state_cache_dir(config)
        / "example.user1"
        / "static"
        / "commit_diff_v3_1001_101aaa0001.json"
    )
    assert diff_cache.is_file()

    raw = run_cli(
        config, "report", "--user", "example.user1", "--days", "7", "--no-filter"
    )

    assert raw.returncode == 0, raw.stderr
    assert "Filtered LOC excludes" not in raw.stdout
    assert "Lines added (filtered)" not in raw.stdout
    raw_report = json.loads(
        (state_reports_dir(config) / "2026-02-10_example.user1_7d.json").read_text(
            encoding="utf-8"
        )
    )
    assert "commit_filter_globs" not in raw_report["totals"]

    custom = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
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
        "example.user1",
        "--days",
        "7",
        "--exclude-paths",
        "*.py",
        "--exclude-threshold",
        "100",
    )
    assert threshold.returncode == 0, threshold.stderr
    assert "| Lines added (filtered) | +18 |" in threshold.stdout


def test_filtered_sync_upgrades_raw_commit_buckets_to_with_stats(tmp_path):
    config = write_config(tmp_path)

    raw = run_cli(
        config, "report", "--user", "example.user1", "--days", "7", "--no-filter"
    )
    assert raw.returncode == 0, raw.stderr
    old_bucket = (
        state_cache_dir(config)
        / "example.user1"
        / "commits"
        / "1001"
        / "2026-02-04.json"
    )
    bucket = json.loads(old_bucket.read_text(encoding="utf-8"))
    del bucket[0]["stats"]
    old_bucket.write_text(json.dumps(bucket), encoding="utf-8")

    filtered = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        "--exclude-threshold",
        "100",
    )

    assert filtered.returncode == 0, filtered.stderr
    upgraded = json.loads(old_bucket.read_text(encoding="utf-8"))
    assert upgraded[0]["stats"] == {"additions": 8, "deletions": 0}
    assert "| Lines added (filtered) | +18 |" in filtered.stdout


def test_single_user_quality_and_excluded_commit_lines(tmp_path):
    config = write_config(tmp_path)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["quality"]["excluded_commits"] = {"101aaa0": "synthetic generated file"}
    config.write_text(json.dumps(data), encoding="utf-8")

    result = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        "--quality",
    )

    assert result.returncode == 0, result.stderr
    assert "## Quality" in result.stdout
    assert "| Lines added | +8 |" in result.stdout
    assert "| Unique commits | 2 |" in result.stdout
    assert "| Commit→ticket linkage | 50.0% (1/2) |" in result.stdout
    assert "| Stale open MRs (>14d) | — |" in result.stdout


def test_configurable_ticket_regex_and_release_title_filters(tmp_path):
    config = write_config(tmp_path)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["quality"]["ticket_regex"] = r"\bNEVERMATCH-\d+\b"
    config.write_text(json.dumps(data), encoding="utf-8")

    ticket_result = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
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
        "example.user1",
        "--days",
        "7",
        env={"FAKE_GLAB_TITLE_ONLY_RELEASE": "1"},
    )
    assert release_result.returncode == 0, release_result.stderr
    assert "| Merged MRs | 1 |" in release_result.stdout

    config3 = write_config(tmp_path / "branch-filter")
    branch_data = json.loads(config3.read_text(encoding="utf-8"))
    branch_data["quality"]["release_title_patterns"] = []
    branch_data["quality"]["release_branch_prefixes"] = []
    config3.write_text(json.dumps(branch_data), encoding="utf-8")
    branch_result = run_cli(config3, "report", "--user", "example.user1", "--days", "7")
    assert branch_result.returncode == 0, branch_result.stderr
    assert "| Merged MRs | 2 |" in branch_result.stdout


def test_provider_command_partitions_state_namespace(tmp_path):
    config = write_config(tmp_path)
    module = load_gitlab_report()
    loaded = module.load_config(str(config))
    first_namespace = module._state_namespace(loaded)
    loaded.provider_command = "another-glab"
    assert module._state_namespace(loaded) != first_namespace


def test_cache_fresh_skip_and_no_cache_refresh(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-glab.log"
    env = {"FAKE_GLAB_LOG": str(log)}

    first = run_cli(config, "report", "--user", "example.user1", "--days", "7", env=env)
    assert first.returncode == 0, first.stderr
    first_calls = log.read_text(encoding="utf-8").splitlines()
    assert first_calls

    second = run_cli(
        config, "report", "--user", "example.user1", "--days", "7", env=env
    )
    assert second.returncode == 0, second.stderr
    second_calls = log.read_text(encoding="utf-8").splitlines()
    assert second_calls == [*first_calls, "api user"]

    refreshed = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        "--no-cache",
        env=env,
    )
    assert refreshed.returncode == 0, refreshed.stderr
    refreshed_calls = log.read_text(encoding="utf-8").splitlines()
    assert len(refreshed_calls) > len(first_calls)
    assert sum("merge_requests" in line for line in refreshed_calls) > sum(
        "merge_requests" in line for line in first_calls
    )


def test_recent_event_and_commit_buckets_are_refetched(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--user", "example.user1", "--days", "7")
    assert first.returncode == 0, first.stderr

    cache_base = state_cache_dir(config) / "example.user1"
    event_file = cache_base / "events" / "2026-02-10.json"
    commit_file = cache_base / "commits" / "1001" / "2026-02-10.json"
    event_file.write_text("[]", encoding="utf-8")
    commit_file.write_text("[]", encoding="utf-8")

    refreshed = run_cli(
        config, "report", "--user", "example.user1", "--days", "7", "--no-cache"
    )
    assert refreshed.returncode == 0, refreshed.stderr
    assert any(
        event.get("action_name") == "pushed to"
        for event in json.loads(event_file.read_text(encoding="utf-8"))
    )
    assert json.loads(commit_file.read_text(encoding="utf-8"))[0]["id"] == "101aaa0001"


def test_backfilled_commit_cache_self_heals_on_new_push_watermark(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--user", "example.user1", "--days", "7")
    assert first.returncode == 0, first.stderr

    cache_base = state_cache_dir(config) / "example.user1"
    old_bucket = cache_base / "commits" / "1001" / "2026-02-04.json"
    old_bucket.write_text("[]", encoding="utf-8")
    watermark = cache_base / "static" / "push_watermark.json"
    watermark.write_text('{"1001": "2026-02-01T00:00:00Z"}', encoding="utf-8")

    healed = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        "--no-cache",
    )

    assert healed.returncode == 0, healed.stderr
    assert "| Lines added | +18 |" in healed.stdout
    assert json.loads(old_bucket.read_text(encoding="utf-8"))[0]["id"] == "101ccc0003"
    assert (
        json.loads(watermark.read_text(encoding="utf-8"))["1001"]["latest"]
        == "2026-02-10T08:00:00Z"
    )


def test_corrupt_event_cache_is_refetched(tmp_path):
    config = write_config(tmp_path)
    log = tmp_path / "fake-glab.log"
    env = {"FAKE_GLAB_LOG": str(log)}

    first = run_cli(config, "report", "--user", "example.user1", "--days", "7", env=env)
    assert first.returncode == 0, first.stderr
    event_file = (
        state_cache_dir(config) / "example.user1" / "events" / "2026-02-04.json"
    )
    event_file.write_text("not-json", encoding="utf-8")
    before = log.read_text(encoding="utf-8").splitlines()

    refreshed = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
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

    result = run_cli(config, "report", "--user", "example.user1", "--days", "7")

    assert result.returncode == 0, result.stderr
    assert isinstance(json.loads(lastsync.read_text(encoding="utf-8"))["entries"], dict)


def test_cached_named_report_renders_without_provider_binary(tmp_path):
    wrapper = tmp_path / "fake-glab-copy"
    wrapper.write_text(FAKE_GLAB.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    config = write_config(tmp_path, command=str(wrapper))
    first = run_cli(config, "report", "--user", "example.user1", "--days", "7")
    assert first.returncode == 0, first.stderr
    wrapper.unlink()

    cached = run_cli(config, "report", "--user", "example.user1", "--days", "7")

    assert cached.returncode == 0, cached.stderr
    assert "example.user1 — Productivity Report" in cached.stdout


def test_output_write_error_is_concise(tmp_path):
    config = write_config(tmp_path)
    bad_output = tmp_path / "already-a-directory"
    bad_output.mkdir()

    result = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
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
    log = tmp_path / "fake-glab.log"
    env = {"FAKE_GLAB_LOG": str(log)}

    first = run_cli(config, "report", "--user", "example.user1", "--days", "7", env=env)
    assert first.returncode == 0, first.stderr
    before = log.read_text(encoding="utf-8").splitlines()
    (state_reports_dir(config) / "2026-02-10_example.user1_7d_previous.json").unlink()

    second = run_cli(
        config, "report", "--user", "example.user1", "--days", "7", env=env
    )
    assert second.returncode == 0, second.stderr
    after = log.read_text(encoding="utf-8").splitlines()
    assert len(after) > len(before)
    assert "| Lines added | +4 |" in second.stdout


def test_sync_failure_falls_back_only_when_local_reports_exist(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--user", "example.user1", "--days", "7")
    assert first.returncode == 0, first.stderr

    fallback = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        "--no-cache",
        env={"FAKE_GLAB_FAIL_ALL": "1"},
    )
    assert fallback.returncode == 0
    assert "sync failed; rendering existing local reports" in fallback.stderr
    assert "example.user1 — Productivity Report" in fallback.stdout

    empty_config = write_config(tmp_path / "empty")
    missing = run_cli(
        empty_config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        env={"FAKE_GLAB_FAIL_ALL": "1"},
    )
    assert missing.returncode == 1
    assert "sync failed and required local reports are absent" in missing.stderr


def test_invalid_static_provider_cache_is_refetched_before_reuse(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--user", "example.user1", "--days", "7")
    assert first.returncode == 0, first.stderr

    static_dir = state_cache_dir(config) / "example.user1" / "static"
    (static_dir / "user.json").write_text("[]", encoding="utf-8")
    (static_dir / "project_1001.json").write_text(
        '{"id": "../bad", "name": "bad"}', encoding="utf-8"
    )

    healed = run_cli(
        config, "report", "--user", "example.user1", "--days", "7", "--no-cache"
    )

    assert healed.returncode == 0, healed.stderr
    assert (
        json.loads((static_dir / "user.json").read_text(encoding="utf-8"))[0]["id"]
        == 101
    )
    assert (
        json.loads((static_dir / "project_1001.json").read_text(encoding="utf-8"))["id"]
        == 1001
    )


def test_provider_user_ids_are_validated(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        env={"FAKE_GLAB_BAD_USER_ID": "1"},
    )

    assert result.returncode == 1
    assert "provider field user.id must be a numeric id" in result.stderr


def test_provider_ids_cannot_escape_cache_paths(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        env={"FAKE_GLAB_BAD_PROJECT_ID": "1"},
    )

    assert result.returncode == 1
    assert "provider field events[].project_id must be a numeric id" in result.stderr
    assert not (tmp_path / "data" / "cache" / "escape").exists()


def test_provider_commit_ids_are_validated_before_cache_write(tmp_path):
    config = write_config(tmp_path)

    result = run_cli(
        config,
        "report",
        "--user",
        "example.user1",
        "--days",
        "7",
        env={"FAKE_GLAB_BAD_COMMIT_ID": "1"},
    )

    assert result.returncode == 1
    assert "provider field commit.id must be a safe path component" in result.stderr
    commit_cache = state_cache_dir(config) / "example.user1" / "commits" / "1001"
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

    bad_days = run_cli(config, "report", "--user", "example.user1", "--days", "0")
    assert bad_days.returncode == 2
    assert "--days must be a positive integer" in bad_days.stderr

    too_many_days = run_cli(
        config, "report", "--user", "example.user1", "--days", "184"
    )
    assert too_many_days.returncode == 2
    assert "--days must be <= 183" in too_many_days.stderr

    bad_sync_days = run_cli(config, "sync", "--user", "example.user1", "--days", "0")
    assert bad_sync_days.returncode == 2
    assert "--days must be a positive integer" in bad_sync_days.stderr

    too_many_sync_days = run_cli(
        config, "sync", "--user", "example.user1", "--days", "184"
    )
    assert too_many_sync_days.returncode == 2
    assert "--days must be <= 183" in too_many_sync_days.stderr

    with tempfile.TemporaryDirectory(dir=ROOT) as directory:
        public_output = Path(directory) / "report.md"
        result = run_cli(
            config,
            "report",
            "--user",
            "example.user1",
            "--days",
            "7",
            "--output",
            str(public_output),
        )
        assert result.returncode == 2
        assert "--output inside this repo" in result.stderr
        assert "example.user1 — Productivity Report" not in result.stdout
        assert not public_output.exists()


def _worked_example() -> dict:
    reference = (
        ROOT
        / "gitlab-report"
        / "skills"
        / "gitlab-report"
        / "references"
        / "configuration.md"
    ).read_text(encoding="utf-8")
    block = reference.split("## Worked example", 1)[1].split("```json\n", 1)[1]
    return json.loads(block.split("```", 1)[0])


def test_reference_worked_example_loads_without_warnings(tmp_path, capsys):
    example = _worked_example()
    assert set(example) <= {"provider", "quality", "paths", "logging", "commit_authors"}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(example), encoding="utf-8")
    module = load_gitlab_report()
    loaded = module.load_config(str(path))
    assert capsys.readouterr().err == ""
    assert loaded.logging_enabled is True
    assert "quality.review_bot_usernames" in loaded.overrides


def test_reference_documents_every_config_key():
    module = load_gitlab_report()
    reference = (
        ROOT
        / "gitlab-report"
        / "skills"
        / "gitlab-report"
        / "references"
        / "configuration.md"
    ).read_text(encoding="utf-8")
    for section, keys in module.CONFIG_SECTIONS.items():
        for key in keys:
            assert f"`{section}.{key}`" in reference


def test_empty_config_uses_defaults_and_doctor_lists_changed_keys(tmp_path):
    module = load_gitlab_report()
    empty = tmp_path / "empty.json"
    empty.write_text("{}", encoding="utf-8")
    loaded = module.load_config(str(empty))
    assert loaded.provider_command == module.DEFAULT_CONFIG["provider"]["command"]
    assert loaded.overrides == []

    config = write_config(tmp_path)
    doctor = run_cli(config, "doctor")
    assert doctor.returncode == 0, doctor.stderr
    assert f"gitlab-report doctor: config {config}" in doctor.stdout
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
    module = load_gitlab_report()
    script = tmp_path / "provider.py"
    script.write_text(
        f"import sys\nsys.stdout.buffer.write({payload!r})\n", encoding="utf-8"
    )
    command = module.shlex.join([sys.executable, str(script)])
    with pytest.raises(module.ProviderError, match=message):
        module.GlabProvider(command, 5).api_paginated("example-endpoint")


def rate_limited_provider(
    module, tmp_path, refusals, message="glab: HTTP 429", **options
):
    """A provider whose first calls get HTTP 429, on a clock that never sleeps."""
    calls = tmp_path / "calls"
    script = tmp_path / "provider.py"
    script.write_text(
        "import pathlib, sys\n"
        f"calls = pathlib.Path({str(calls)!r})\n"
        "n = len(calls.read_text()) if calls.exists() else 0\n"
        "calls.write_text('x' * (n + 1))\n"
        f"if n < {refusals}:\n"
        f"    sys.exit({message!r})\n"
        "print('[]')\n",
        encoding="utf-8",
    )
    provider = module.GlabProvider(
        module.shlex.join([sys.executable, str(script)]), 5, **options
    )
    now = [0.0]
    sleeps: list[float] = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    provider.clock = lambda: now[0]
    provider.sleep = sleep
    return provider, sleeps


@pytest.mark.parametrize(
    "message",
    [
        "glab: HTTP 429",
        "glab: map[error:This endpoint has been requested too many times.]",
        "glab: rate limited by project_repository_commits_api, retry after 1m0s",
    ],
)
def test_rate_limited_calls_wait_and_retry(tmp_path, capsys, message):
    module = load_gitlab_report()
    provider, sleeps = rate_limited_provider(module, tmp_path, 2, message)
    assert provider.api("example") == []
    assert sleeps == [module.RATE_LIMIT_WAIT_SECS] * 2
    assert "request limit reached" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("options", "waits"), [({}, 5), ({"max_wait": 60}, 1), ({"max_wait": 0}, 0)]
)
def test_rate_limit_retries_stop(tmp_path, options, waits):
    module = load_gitlab_report()
    provider, sleeps = rate_limited_provider(
        module, tmp_path, 99, quiet=True, **options
    )
    with pytest.raises(module.ProviderRateLimitError):
        provider.api("example")
    assert len(sleeps) == waits


def test_file_counts_are_fetched_in_batches_with_rest_as_fallback(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    shas = [f"{i:040x}" for i in range(12)]
    calls = []

    class Provider:
        fail = False

        def graphql(self, query):
            calls.append(query)
            if self.fail:
                raise module.ProviderError("no such field")
            refs = module.re.findall(r'(c\d+): commit\(ref: "(\w+)"\)', query)
            return {
                "project": {
                    "repository": {
                        alias: {
                            "sha": sha,
                            "diffStats": [
                                {"path": "src/a.py", "additions": 5, "deletions": 1},
                                {"path": "a.md", "additions": 7, "deletions": 0},
                            ],
                        }
                        for alias, sha in refs
                        if sha != shas[3]
                    }
                }
            }

        def api_paginated(self, endpoint):
            calls.append(endpoint)
            return [{"new_path": "src/a.py", "diff": "@@ -0,0 +1 @@\n+one"}]

    provider = Provider()
    builder = module.UserReportBuilder(config, provider, quiet=True)
    day = "2026-02-10"
    commits = [
        {"id": sha, "message": sha, "committed_date": day}
        | {"stats": {"additions": 12, "deletions": 1}}
        for sha in shas
    ]
    commits[3]["stats"] = {"additions": 1, "deletions": 0}
    project = {"id": 1, "name": "app", "path": "group/app"}

    def lines(cache):
        module._dump_json(cache / "commits" / "1" / f"{day}.json", commits)
        found = builder._unique_commits([project], [day], cache, ["*.md"])
        return found["total_lines_added"], found["total_lines_added_filtered"]

    assert lines(tmp_path / "a") == (11 * 12 + 1, 11 * 5 + 1)
    batches = [call for call in calls if "fullPath" in call]
    assert sorted(batch.count("commit(ref") for batch in batches) == [2, 10]
    assert calls[2:] == [f"projects/1/repository/commits/{shas[3]}/diff"]
    assert lines(tmp_path / "a") == (133, 56)
    assert len(calls) == 3

    calls.clear()
    provider.fail = True
    lines(tmp_path / "b")
    assert len([call for call in calls if call.endswith("/diff")]) == 12


def test_consecutive_uncached_days_share_one_event_query(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    queries = []

    class Provider:
        refreshed_event_days: set = set()

        def api_paginated(self, endpoint):
            queries.append(endpoint)
            return [
                {"created_at": "2026-01-31T10:00:00Z"},
                {"created_at": "2026-02-02T10:00:00Z"},
            ]

    builder = module.UserReportBuilder(config, Provider(), quiet=True)
    dates = module._generate_dates("2026-02-01", "2026-02-10")
    assert builder._fetch_events(dates, "2026-02-10", "7", tmp_path) == (10, 0)
    assert queries == ["users/7/events?after=2026-01-30&before=2026-02-12"]
    stored = {
        path.stem: len(json.loads(path.read_text()))
        for path in (tmp_path / "events").iterdir()
    }
    assert len(stored) == 10
    assert {day for day, count in stored.items() if count} == {"2026-02-02"}


def test_consecutive_uncached_days_share_one_commit_query(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    dates = module._generate_dates("2026-01-01", "2026-02-10")
    queries = []

    class Provider:
        def api_page(self, endpoint):
            queries.append(endpoint)
            assert "all=true" in endpoint
            return [
                {"id": "aaa1", "committed_date": "2026-01-02T23:30:00-02:00"},
                {"id": "bbb2", "committed_date": "2026-02-10T10:00:00Z"},
            ]

    builder = module.UserReportBuilder(config, Provider(), quiet=True)
    cache = tmp_path / "cache"
    cached_day = cache / "commits" / "1001" / "2026-01-05.json"
    cached_day.parent.mkdir(parents=True)
    cached_day.write_text("[]", encoding="utf-8")

    def fetch():
        return builder._fetch_commits_for_project(
            1001, dates, "9999-12-31", "author=dev", cache
        )

    assert fetch() == (40, 1)
    assert [query.split("&since=")[1] for query in queries] == [
        "2026-01-01T00:00:00Z&until=2026-01-05T00:00:00Z",
        "2026-01-06T00:00:00Z&until=2026-02-06T00:00:00Z",
        "2026-02-06T00:00:00Z&until=2026-02-11T00:00:00Z",
    ]
    stored = {
        path.stem: [commit["id"] for commit in json.loads(path.read_text())]
        for path in cached_day.parent.iterdir()
    }
    assert len(stored) == 41
    assert {day: ids for day, ids in stored.items() if ids} == {
        "2026-01-03": ["aaa1"],
        "2026-02-10": ["bbb2"],
    }
    assert fetch() == (0, 41)
    assert len(queries) == 3


def test_full_commit_pages_are_split_by_time(tmp_path):
    """GitLab repeats page 1 for `all=true`, so page 2 must never be needed."""
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    commits = [
        {
            "id": f"c{i}",
            "committed_date": f"2026-02-{1 + i // 150:02}T10:{i % 60:02}:00Z",
        }
        for i in range(450)
    ]
    # Two neighbouring seconds that fit a page each, but not together.
    commits += [
        {"id": f"r{i}", "committed_date": f"2026-02-05T10:00:0{i % 2}Z"}
        for i in range(140)
    ]

    class Provider:
        def api_page(self, endpoint):
            since, until = endpoint.split("&since=")[1].split("&until=")
            return [c for c in commits if since <= c["committed_date"] <= until][:100]

    builder = module.UserReportBuilder(config, Provider(), quiet=True)
    dates = module._generate_dates("2026-02-01", "2026-02-10")
    builder._fetch_commits_for_project(1, dates, "9999-12-31", "author=dev", tmp_path)
    stored = [
        len(json.loads((tmp_path / f"commits/1/2026-02-{day:02}.json").read_text()))
        for day in range(1, 7)
    ]
    assert stored == [150, 150, 150, 0, 140, 0]


def test_date_boundaries_and_malformed_timestamps(monkeypatch):
    module = load_gitlab_report()
    monkeypatch.setenv("GITLAB_REPORT_TODAY", "2026-2-01")
    with pytest.raises(module.ConfigError, match="YYYY-MM-DD"):
        module._today()
    monkeypatch.setenv("GITLAB_REPORT_TODAY", "0001-01-01")
    with pytest.raises(module.ConfigError, match="supported date range"):
        module._check_days(7)
    assert module._generate_dates("9999-12-31", "9999-12-31") == ["9999-12-31"]
    with pytest.raises(module.ProviderError, match="timestamp"):
        module._timestamp_day({"date": "2026-02-01"})
    assert module._cycle_hours("2026-02-01T10:00:00", "2026-02-01T11:00:00Z") is None
    assert module._cycle_hours("2026-02-01T10:00:00Z", "2026-02-01T11:00:00Z") == 1


def test_concurrent_freshness_writes_preserve_distinct_entries(tmp_path):
    module = load_gitlab_report()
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
    module = load_gitlab_report()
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


def test_rebuilds_invalid_saved_report_and_recovers_default_login(tmp_path):
    config = write_config(tmp_path)
    initial = run_cli(config, "report", "--days", "7")
    assert initial.returncode == 0, initial.stderr
    path = state_reports_dir(config) / "2026-02-10_example.user1_7d.json"
    path.write_text("[]", encoding="utf-8")
    rebuilt = run_cli(config, "report", "--days", "7")
    assert rebuilt.returncode == 0, rebuilt.stderr
    assert (
        json.loads(path.read_text(encoding="utf-8"))["metadata"]["username"]
        == "example.user1"
    )

    offline = run_cli(config, "report", "--days", "7", env={"FAKE_GLAB_FAIL_ALL": "1"})
    assert offline.returncode == 0, offline.stderr
    assert "using saved login example.user1" in offline.stderr
    assert "# example.user1 — Productivity Report" in offline.stdout


def test_zero_p90_is_rendered_as_a_measured_cycle_time(monkeypatch):
    module = load_gitlab_report()
    report = {"quality": {"cycle_time_p50_h": 0.0, "cycle_time_p90_h": 0.0}}
    monkeypatch.setattr(module, "_load_report", lambda *args, **kwargs: report)
    assert any(
        "p50 0.0h / p90 0.0h" in line
        for line in module._render_quality(None, "example.user1", 7)
    )


def test_report_uses_defaults_when_optional_config_is_missing(tmp_path):
    (tmp_path / "glab").symlink_to(FAKE_GLAB)
    result = run_cli(
        None, "report", "--days", "7", env={"PATH": f"{tmp_path}:{os.environ['PATH']}"}
    )
    assert result.returncode == 0, result.stderr
    assert "# example.user1 — Productivity Report" in result.stdout


def test_author_lookup_does_not_infer_author_from_a_push(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))

    class SampleProvider(module.GlabProvider):
        def api(self, endpoint):
            if endpoint.startswith("users?"):
                return [{"id": 1, "name": "Example User"}]
            if "/events?" in endpoint:
                return [
                    {"project_id": 1, "push_data": {"commit_to": "missing"}},
                    {"project_id": 2, "push_data": {"commit_to": "visible"}},
                ]
            if endpoint.endswith("/missing"):
                raise module.ProviderError("commit unavailable")
            assert endpoint.endswith("/visible")
            return {"id": "visible", "author_email": "author@example.invalid"}

    provider = SampleProvider(str(FAKE_GLAB), 5)
    report = module.UserReportBuilder(config, provider)
    assert (
        report._resolve_user("example.user1", tmp_path)["author_email"]
        == "Example User"
    )


def test_patch_prefixes_and_truncated_diff_gross_totals(tmp_path, monkeypatch):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    builder = module.UserReportBuilder(config, None)
    patch = "--- a/source\n+++ b/source\n@@ -1 +1 @@\n---count;\n+++count;"
    assert builder._count_patch(patch) == (1, 1)
    monkeypatch.setattr(
        builder, "_fetch_commit_filediff", lambda *args: ({"source": [1, 1]}, False)
    )
    commit = {"id": "abc1234", "stats": {"additions": 100, "deletions": 30}}
    assert builder._commit_lines_filtered(1, commit, tmp_path, ["*.md"], 0)[:4] == (
        100,
        30,
        1,
        1,
    )
    assert builder.filtered_lines_incomplete


def test_unrelated_commits_with_the_same_title_both_count(tmp_path, monkeypatch):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    builder = module.UserReportBuilder(config, None)
    monkeypatch.setattr(builder, "_fetch_commit_stats", lambda *args: (1, 0, None))
    day = "2026-02-10"
    commits = [
        {
            "id": f"commit-{i}",
            "author_email": "author@example.invalid",
            "title": "Fix issue",
            "message": f"Fix issue\n\nActivity {i}",
            "authored_date": f"{day}T08:00:00Z",
            "committed_date": day,
        }
        for i in range(2)
    ]
    module._dump_json(tmp_path / "commits" / "1" / f"{day}.json", commits)
    result = builder._unique_commits([{"id": 1, "name": "project"}], [day], tmp_path)
    assert result["total_unique"] == 2
    assert result["total_lines_added"] == 2


def test_removed_merge_request_notes_replace_cached_discussion(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))

    class NotesProvider(module.GlabProvider):
        notes = [{"id": 1}]

        def api_paginated(self, endpoint):
            return self.notes

    provider = NotesProvider(str(FAKE_GLAB), 5)
    builder = module.UserReportBuilder(config, provider)
    assert builder._fetch_mr_notes(1, 1, tmp_path) == [{"id": 1}]
    provider.notes = []
    assert builder._fetch_mr_notes(1, 1, tmp_path, refresh=True) == [{"id": 1}]
    provider.refreshed_mr_notes.clear()  # as in a later run
    assert builder._fetch_mr_notes(1, 1, tmp_path, refresh=True) == []
    provider.notes = [{"id": 2}]
    assert builder._fetch_mr_notes(1, 1, tmp_path) == []
    notes_path = tmp_path / "static" / "notes_1_1.json"
    expired = notes_path.stat().st_mtime - module.LASTSYNC_TTL_SECONDS - 1
    os.utime(notes_path, (expired, expired))
    assert builder._fetch_mr_notes(1, 1, tmp_path) == [{"id": 2}]


def test_merge_request_notes_are_batched_with_rest_as_fallback(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    batches, single = [], []

    def note(iid, **changes):
        return {
            "id": f"gid://gitlab/DiffNote/{iid}0",
            "system": False,
            "body": "looks good",
            "createdAt": "2026-02-10T08:00:00Z",
            "author": {"id": "gid://gitlab/User/7", "username": "reviewer"},
        } | changes

    class NotesProvider(module.GlabProvider):
        fail = False

        def graphql(self, query):
            iids = module.re.findall(r'"(\d+)"', query)
            batches.append(iids)
            if self.fail:
                raise module.ProviderError("no such field")
            rows = []
            for iid in iids:
                if iid == "4":  # not returned at all
                    continue
                notes = [note(iid, author=None)] if iid == "3" else [note(iid)]
                rows.append(
                    {
                        "iid": iid,
                        "notes": {
                            "pageInfo": {"hasNextPage": iid == "2"},
                            "nodes": notes,
                        },
                    }
                )
            return {"projects": {"nodes": [{"mergeRequests": {"nodes": rows}}]}}

        def api_paginated(self, endpoint):
            single.append(endpoint)
            return [{"id": 1}]

    provider = NotesProvider(str(FAKE_GLAB), 5)
    builder = module.UserReportBuilder(config, provider, quiet=True)
    refs = [("1", str(iid)) for iid in range(1, 31)]

    def read(refresh=False):
        builder._prefetch_mr_notes(refs, tmp_path, refresh=refresh)
        return [
            builder._fetch_mr_notes(*ref, tmp_path, refresh=refresh) for ref in refs
        ]

    notes = read()
    assert sorted(map(len, batches)) == [5, 25]
    # Too many notes, a deleted author and a missing merge request.
    assert single == [f"projects/1/merge_requests/{iid}/notes" for iid in (2, 3, 4)]
    assert notes[0] == [
        {
            "id": 10,
            "system": False,
            "body": "looks good",
            "created_at": "2026-02-10T08:00:00Z",
            "author": {"id": 7, "username": "reviewer"},
        }
    ]
    assert read() == notes
    assert read(refresh=True) == notes
    assert (len(batches), len(single)) == (2, 3)

    provider.refreshed_mr_notes.clear()
    provider.fail = True
    assert read(refresh=True) == [[{"id": 1}]] * 30
    assert (len(batches), len(single)) == (4, 33)


def test_gitlab_host_change_partitions_cache_and_freshness(tmp_path, monkeypatch):
    module = load_gitlab_report()
    config_path = write_config(tmp_path)

    class HostProvider(module.GlabProvider):
        host = "first.example.invalid"

        def current_user(self):
            return {
                "username": "example.user1",
                "web_url": f"https://{self.host}/example.user1",
            }

    monkeypatch.delenv("GITLAB_HOST", raising=False)
    first = module.load_config(str(config_path))
    provider = HostProvider(str(FAKE_GLAB), 5)
    assert module._resolve_host(first, provider) is None
    module._mark_fresh(first, "example.user1", 7, False)
    first_scope = module._state_namespace(first)

    provider.host = "second.example.invalid"
    second = module.load_config(str(config_path))
    assert module._resolve_host(second, provider) is None
    assert module._state_namespace(second) != first_scope
    assert not module._is_fresh(second, "example.user1", 7, False)
    assert module._is_fresh(first, "example.user1", 7, False)


def test_only_mr_comments_and_approvals_count_as_reviews():
    module = load_gitlab_report()
    issue = {"action_name": "commented on", "target_type": "Issue"}
    mr = {"action_name": "commented on", "note": {"noteable_type": "MergeRequest"}}
    approved = {"action_name": "approved", "target_type": "MergeRequest"}
    assert module.UserReportBuilder._reviews([issue, mr, approved]) == (
        [mr],
        [approved],
    )


def test_nested_regex_and_bool_timeout_fail_config_validation(tmp_path):
    config = write_config(tmp_path)
    raw = json.loads(config.read_text())
    raw.setdefault("quality", {})["ticket_regex"] = "(" * 1000 + "x" + ")" * 1000
    config.write_text(json.dumps(raw))
    result = run_cli(config, "paths")
    assert result.returncode == 2
    assert "quality.ticket_regex" in result.stderr
    raw["quality"].pop("ticket_regex")
    raw["provider"]["timeout_sec"] = True
    config.write_text(json.dumps(raw))
    result = run_cli(config, "paths")
    assert result.returncode == 2
    assert "provider.timeout_sec" in result.stderr


@pytest.mark.parametrize(
    ("error", "partial"), [("404 Project Not Found", False), ("403 Forbidden", True)]
)
def test_unavailable_project_does_not_block_others(tmp_path, error, partial):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    module._dump_json(
        tmp_path / "events" / "2026-02-10.json", [{"project_id": 1}, {"project_id": 2}]
    )

    class Projects(module.GlabProvider):
        def api(self, endpoint):
            if endpoint == "projects/1":
                raise module.ProviderUnavailableError(
                    f"provider failed for projects/1: glab: {error}"
                )
            return {"id": 2, "name": "Example"}

    builder = module.UserReportBuilder(config, Projects(str(FAKE_GLAB), 5))
    _, projects = builder._aggregate_events(["2026-02-10"], tmp_path)
    assert [row["id"] for row in projects] == ["2"]
    # A deleted project is final; it must not force every later run to refetch.
    assert builder.incomplete is partial
    assert builder.missing_projects == (set() if partial else {"1"})


def test_malformed_mr_cache_refetches_and_merge_uses_merged_date(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    bucket = tmp_path / "static" / "mrs_merged_by_date_1_2026-02-10_7d.json"
    module._dump_json(bucket, {"not": "an array"})
    mr = {
        "iid": 33,
        "project_id": 1,
        "state": "merged",
        "created_at": "2026-01-01T00:00:00Z",
        "merged_at": "2026-02-10T00:00:00Z",
    }

    class MergeRequests(module.GlabProvider):
        def api_paginated(self, endpoint):
            assert endpoint.startswith("merge_requests?scope=all&author_id=1&")
            assert "&updated_after=2026-01-28T00:00:00Z" in endpoint
            return [
                mr,
                {**mr, "project_id": 2},
                {**mr, "state": "closed"},
                {**mr, "merged_at": "2026-02-03T00:00:00Z"},
            ]

    builder = module.UserReportBuilder(config, MergeRequests(str(FAKE_GLAB), 5))
    report = builder._mr_stats(
        [{"id": 1, "name": "Example"}],
        "1",
        "2026-01-28",
        "2026-02-04",
        "2026-02-10",
        7,
        tmp_path,
    )
    assert report["totals"]["merged"] == 1
    assert json.loads(bucket.read_text()) == [mr]


def test_output_refuses_to_replace_state(tmp_path):
    config = write_config(tmp_path)
    original = config.read_text()
    result = run_cli(config, "report", "--output", str(config))
    assert result.returncode == 2
    assert "--output targets GitLab report state" in result.stderr
    assert config.read_text() == original


def test_init_uses_existing_data_dir_and_refuses_checkout(tmp_path):
    config = write_config(tmp_path)
    raw = json.loads(config.read_text())
    custom = tmp_path / "custom"
    default = tmp_path / "default"
    raw["paths"] = {"data_dir": str(custom)}
    config.write_text(json.dumps(raw))
    result = run_cli(config, "init", env={"AI_DEV_TOOLS_DATA_HOME": str(default)})
    assert result.returncode == 0, result.stderr
    assert (custom / "reports").is_dir()
    assert custom.stat().st_mode & 0o777 == 0o700
    assert not default.exists()
    with tempfile.TemporaryDirectory(dir=ROOT) as directory:
        missing = tmp_path / "new.json"
        result = run_cli(missing, "init", env={"AI_DEV_TOOLS_DATA_HOME": directory})
        assert result.returncode == 2
        assert "paths.data_dir" in result.stderr
        assert not missing.exists()
        assert not list(Path(directory).iterdir())


def test_push_watermark_uses_the_same_recent_days_for_short_windows(tmp_path):
    config = write_config(tmp_path)
    watermarks = []
    for days in ("1", "3", "1"):
        result = run_cli(
            config,
            "report",
            "--days",
            days,
            "--no-cache",
            env={"FAKE_GLAB_RECENT_PUSH": "1"},
        )
        assert result.returncode == 0, result.stderr
        cache = state_cache_dir(config) / "example.user1"
        watermark = (cache / "static" / "push_watermark.json").read_text()
        watermarks.append(watermark)
    assert len(set(watermarks)) == 1


def test_project_seen_only_in_prior_events_has_date_scoped_commits(tmp_path):
    config = write_config(tmp_path)
    result = run_cli(
        config,
        "report",
        "--days",
        "7",
        env={"FAKE_GLAB_PRIOR_PROJECT_ACTIVITY": "1"},
    )
    assert result.returncode == 0, result.stderr
    reports = state_reports_dir(config)
    current = json.loads((reports / "2026-02-10_example.user1_7d.json").read_text())
    previous = json.loads(
        (reports / "2026-02-10_example.user1_7d_previous.json").read_text()
    )
    assert current["totals"]["commit_lines_added"] == 18
    assert previous["totals"]["commit_lines_added"] == 4
    assert previous["totals"]["reviews_given"] == 1


def test_invalid_historical_commit_bucket_is_refetched(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    bucket = tmp_path / "commits" / "1" / "2026-02-01.json"
    module._dump_json(bucket, [{"committed_date": "2026-02-01T22:30:00Z"}])

    class Commits(module.GlabProvider):
        def api_page(self, endpoint):
            return [{"id": "abc1234", "committed_date": "2026-02-02T00:30:00+02:00"}]

    builder = module.UserReportBuilder(config, Commits(str(FAKE_GLAB), 5))
    assert builder._fetch_commits_for_project(
        1, ["2026-02-01"], "2026-02-08", ["author=dev"], tmp_path
    ) == (1, 0)
    assert json.loads(bucket.read_text())[0]["id"] == "abc1234"


def test_forced_profile_refresh_and_alternate_author_queries(tmp_path):
    module = load_gitlab_report()
    config_file = write_config(tmp_path)
    raw = json.loads(config_file.read_text())
    raw["commit_authors"] = {"example.user1": ["alias@example.invalid"]}
    config_file.write_text(json.dumps(raw))
    config = module.load_config(str(config_file))

    class Profile(module.GlabProvider):
        def __init__(self, email):
            super().__init__(str(FAKE_GLAB), 5)
            self.email = email

        def api(self, endpoint):
            return [{"id": 1, "public_email": self.email}]

        def api_page(self, endpoint):
            extra = (
                [{"id": "def1234", "committed_date": "2026-02-01T10:00:00Z"}]
                if "alias%40" in endpoint
                else []
            )
            return [{"id": "abc1234", "committed_date": "2026-02-01T11:00:00Z"}, *extra]

    first = module.UserReportBuilder(config, Profile("old@example.invalid"))
    old = first._resolve_user("example.user1", tmp_path)
    second = module.UserReportBuilder(config, Profile("new@example.invalid"))
    new = second._resolve_user("example.user1", tmp_path, refresh=True)
    assert old["cache_base"] != new["cache_base"]
    assert new["author_params"] == [
        "author=alias%40example.invalid",
        "author=new%40example.invalid",
    ]
    second._fetch_commits_for_project(
        1, ["2026-02-01"], "2026-02-08", new["author_params"], new["cache_base"]
    )
    commits = json.loads(
        (new["cache_base"] / "commits" / "1" / "2026-02-01.json").read_text()
    )
    assert {commit["id"] for commit in commits} == {"abc1234", "def1234"}


def test_missing_cached_stats_refetch_and_missing_patch_coverage(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    path = tmp_path / "static" / "commit_1_abc1234.json"
    module._dump_json(path, {"id": "abc1234", "stats": None})

    class Diffs(module.GlabProvider):
        def api(self, endpoint):
            return {
                "id": endpoint.rsplit("/", 1)[-1],
                "stats": {"additions": 8, "deletions": 4},
            }

        def api_paginated(self, endpoint):
            return [{"new_path": "source.py", "too_large": True, "diff": ""}]

    builder = module.UserReportBuilder(config, Diffs(str(FAKE_GLAB), 5))
    assert builder._fetch_commit_stats(1, "abc1234", tmp_path) == (8, 4, None)
    for _ in range(2):
        builder.filtered_lines_incomplete = False
        assert builder._commit_lines_filtered(
            1, {"id": "abc1234"}, tmp_path, [], 0
        ) == (8, 4, 0, 0, None)
        assert builder.filtered_lines_incomplete

    class MissingStats(Diffs):
        def api(self, endpoint):
            return {"id": "def1234", "stats": None}

    builder = module.UserReportBuilder(config, MissingStats(str(FAKE_GLAB), 5))
    assert builder._fetch_commit_stats(1, "def1234", tmp_path) == (0, 0, None)
    assert builder.raw_lines_incomplete
    assert not (tmp_path / "static" / "commit_1_def1234.json").exists()


def test_partial_report_invalidates_existing_freshness(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    path = module._report_path(config, "example.user1", 7, previous=True)
    module._dump_json(
        path, {"metadata": {"merged_by_date": True, "incomplete": True}, "totals": {}}
    )
    module._mark_fresh(config, "example.user1", 7, False, previous=True)
    assert module._is_fresh(config, "example.user1", 7, False, previous=True)
    assert not module._report_ready(
        config, "example.user1", 7, previous=True, quality=False
    )


def test_init_preserves_existing_directory_mode(tmp_path):
    config = write_config(tmp_path)
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o2770)
    raw = json.loads(config.read_text())
    raw.setdefault("paths", {})["data_dir"] = str(shared)
    config.write_text(json.dumps(raw))
    result = run_cli(config, "init")
    assert result.returncode == 0, result.stderr
    assert shared.stat().st_mode & 0o7777 == 0o2770


def test_today_uses_utc(monkeypatch):
    module = load_gitlab_report()
    actual_datetime = module.datetime

    class Clock(actual_datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is module.timezone.utc
            return cls(2026, 2, 10, 0, 30, tzinfo=tz)

    monkeypatch.delenv("GITLAB_REPORT_TODAY", raising=False)
    monkeypatch.setattr(module, "datetime", Clock)
    assert module._today() == "2026-02-10"


def test_fake_commit_listing_reads_every_day_in_range(tmp_path):
    module = load_gitlab_report()
    provider = module.GlabProvider(str(FAKE_GLAB), 5)
    commits = provider.api_paginated(
        "projects/1001/repository/commits?author=user1&since=2026-02-03T00:00:00Z&until=2026-02-10T23:59:59Z&all=true"
    )
    assert {"101aaa0001", "101bbb0002"} <= {commit["id"] for commit in commits}


def test_mr_discovery_counts_merge_and_review_activity_without_events(tmp_path):
    config = write_config(tmp_path)
    result = run_cli(
        config, "report", "--days", "7", env={"FAKE_GLAB_MR_DISCOVERY": "1"}
    )
    assert result.returncode == 0, result.stderr
    report_path = state_reports_dir(config) / "2026-02-10_example.user1_7d.json"
    totals = json.loads(report_path.read_text())["totals"]
    assert totals["merged_mrs"] == 1
    assert totals["reviews_given"] == 1
    assert totals["approvals_given"] == 1


def test_review_notes_discover_only_exact_merge_requests_in_user_events(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    endpoints = []

    class EventOnlyMR(module.GlabProvider):
        def api_paginated(self, endpoint, per_page=100):
            endpoints.append(endpoint)
            if endpoint.startswith("merge_requests?"):
                return []
            assert endpoint == "projects/1001/merge_requests/6/notes"
            return [
                {
                    "id": 31,
                    "author": {"id": 1},
                    "created_at": "2026-02-08T00:00:00Z",
                    "body": "synthetic comment",
                },
                {
                    "id": 32,
                    "author": {"id": 1},
                    "created_at": "2026-02-09T00:00:00Z",
                    "body": "approved this merge request",
                    "system": True,
                },
                {
                    "id": 33,
                    "author": {"id": 2},
                    "created_at": "2026-02-09T00:00:00Z",
                },
                {
                    "id": 34,
                    "author": {"id": 1},
                    "created_at": "2026-02-02T00:00:00Z",
                },
                {
                    "id": 35,
                    "author": {"id": 1},
                    "created_at": "2026-02-09T00:00:00Z",
                },
            ]

    scoped = {
        "project_id": 1001,
        "author_id": 1,
        "target_type": "MergeRequest",
        "target_iid": 6,
        "created_at": "2026-02-01T00:00:00Z",
        "action_name": "closed",
    }
    events = [
        scoped,
        {**scoped, "target_type": "Issue", "target_iid": 8},
        {
            **scoped,
            "target_type": "Note",
            "target_iid": 9,
            "note": {"noteable_type": "MergeRequest"},
        },
        {**scoped, "author_id": 2, "target_iid": 7},
        {**scoped, "target_iid": None, "target_id": 11},
        {**scoped, "target_iid": "../12"},
        {
            **scoped,
            "created_at": "2026-02-09T00:00:00Z",
            "action_name": "commented on",
            "note": {"id": 35},
        },
    ]
    builder = module.UserReportBuilder(config, EventOnlyMR(str(FAKE_GLAB), 5))
    result = builder._review_notes(
        "1", "2026-01-28", "2026-02-04", "2026-02-10", tmp_path, events
    )
    assert [(row["id"], row["action_name"]) for row in result] == [
        (31, "commented on"),
        (32, "approved"),
    ]
    assert len(endpoints) == 3


def test_historical_event_bucket_with_bad_timestamp_is_refetched(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    bucket = tmp_path / "events" / "2026-02-01.json"
    module._dump_json(bucket, [{"project_id": 1, "created_at": "not-a-date"}])
    event = {"project_id": 1, "created_at": "2026-02-01T10:00:00Z"}

    class Events(module.GlabProvider):
        def api_paginated(self, endpoint):
            return [event]

    builder = module.UserReportBuilder(config, Events(str(FAKE_GLAB), 5))
    assert builder._fetch_events(["2026-02-01"], "2026-02-08", 1, tmp_path) == (1, 0)
    assert json.loads(bucket.read_text()) == [event]


def test_historical_commit_bucket_with_bad_timestamp_is_refetched(tmp_path):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    bucket = tmp_path / "commits" / "1" / "2026-02-01.json"
    module._dump_json(bucket, [{"id": "abc1234", "committed_date": "not-a-date"}])
    commit = {"id": "abc1234", "committed_date": "2026-02-01T10:00:00Z"}

    class Commits(module.GlabProvider):
        def api_page(self, endpoint):
            return [commit]

    builder = module.UserReportBuilder(config, Commits(str(FAKE_GLAB), 5))
    assert builder._fetch_commits_for_project(
        1, ["2026-02-01"], "2026-02-08", ["author=dev"], tmp_path
    ) == (1, 0)
    assert json.loads(bucket.read_text()) == [commit]


def test_forced_sync_refetches_historical_event_buckets(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--days", "7")
    assert first.returncode == 0, first.stderr
    bucket = state_cache_dir(config) / "example.user1" / "events" / "2026-02-03.json"
    original = json.loads(bucket.read_text())
    assert original
    bucket.write_text("[]", encoding="utf-8")

    log = tmp_path / "fake-glab.log"
    forced = run_cli(
        config, "report", "--days", "7", "--no-cache", env={"FAKE_GLAB_LOG": str(log)}
    )
    assert forced.returncode == 0, forced.stderr
    assert json.loads(bucket.read_text()) == original
    event_calls = [line for line in log.read_text().splitlines() if "/events?" in line]
    # Both 7-day windows are consecutive, so one query refreshes all 14 days.
    assert len(event_calls) == 1


def test_forced_sync_refetches_only_incomplete_commit_diffs(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--days", "7")
    assert first.returncode == 0, first.stderr
    diff_cache = (
        state_cache_dir(config)
        / "example.user1"
        / "static"
        / "commit_diff_v3_1001_101aaa0001.json"
    )
    diff_cache.write_text('{"files": {}, "incomplete": true}', encoding="utf-8")

    log = tmp_path / "fake-glab.log"
    forced = run_cli(
        config, "report", "--days", "7", "--no-cache", env={"FAKE_GLAB_LOG": str(log)}
    )
    assert forced.returncode == 0, forced.stderr
    assert "| Lines added (filtered) | +14 |" in forced.stdout
    assert "GitLab omitted some patch lines" not in forced.stdout
    diff_calls = [line for line in log.read_text().splitlines() if "/diff?" in line]
    assert len(diff_calls) == 1
    assert "101aaa0001" in diff_calls[0]


def test_exclude_threshold_applies_when_commit_list_omits_stats(tmp_path, monkeypatch):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    builder = module.UserReportBuilder(config, None)

    def lines(filediff, threshold):
        monkeypatch.setattr(builder, "_fetch_commit_filediff", lambda *args: filediff)
        return builder._commit_lines_filtered(
            1, {"id": "abc1234"}, tmp_path, ["*.md"], threshold
        )

    complete = ({"README.md": [3, 1]}, False)
    assert lines(complete, 4) == (3, 1, 3, 1, None)
    assert lines(complete, 3) == (3, 1, 0, 0, None)

    omitted = ({"README.md": [0, 0]}, True)
    monkeypatch.setattr(
        builder,
        "_fetch_commit_totals",
        lambda *args: {"additions": 2, "deletions": 0},
    )
    assert lines(omitted, 4) == (2, 0, 2, 0, None)
    assert not builder.filtered_lines_incomplete

    def missing_totals(*args):
        raise module.MissingCommitStats("synthetic missing totals")

    # The commit's real size is unknown, so it cannot be exempted.
    monkeypatch.setattr(builder, "_fetch_commit_totals", missing_totals)
    assert lines(({"README.md": [3, 1]}, True), 4) == (3, 1, 0, 0, None)
    assert builder.filtered_lines_incomplete


def test_project_with_only_note_reviews_counts_as_active(tmp_path, monkeypatch):
    module = load_gitlab_report()
    config = module.load_config(str(write_config(tmp_path)))
    monkeypatch.setenv("GITLAB_REPORT_TODAY", "2026-02-10")

    class ReviewOnly(module.GlabProvider):
        def api(self, endpoint):
            assert endpoint.startswith("users?")
            return [{"id": 1, "name": "Example", "email": "dev@example.invalid"}]

        def api_paginated(self, endpoint, per_page=100):
            if "reviewer_id=1" in endpoint:
                return [{"project_id": 2002, "iid": 6}]
            if endpoint.endswith("/merge_requests/6/notes"):
                return [
                    {
                        "id": 31,
                        "author": {"id": 1},
                        "created_at": "2026-02-09T00:00:00Z",
                    }
                ]
            return []

    provider = ReviewOnly(str(FAKE_GLAB), 5)
    for previous, expected in ((False, 1), (True, 0)):
        builder = module.UserReportBuilder(config, provider)
        path = builder.build("example.user1", 7, previous=previous)
        totals = json.loads(path.read_text())["totals"]
        assert totals["reviews_given"] == expected
        assert totals["active_projects"] == expected


def test_report_keeps_its_run_date_when_sync_crosses_midnight(
    tmp_path, monkeypatch, capsys
):
    module = load_gitlab_report()
    config = write_config(tmp_path)
    monkeypatch.setenv("GITLAB_REPORT_TODAY", "2026-02-10")

    class MidnightProvider(module.GlabProvider):
        def api(self, endpoint):
            if "/events?" in endpoint:
                monkeypatch.setenv("GITLAB_REPORT_TODAY", "2026-02-11")
            return super().api(endpoint)

    monkeypatch.setattr(module, "GlabProvider", MidnightProvider)
    assert (
        module.main(
            ["report", "--days", "7", "--quality", "--output", "--config", str(config)]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert module._today() == "2026-02-11"
    assert "**Current 7 Days (2026-02-04 → 2026-02-10)**" in output
    assert "**Previous 7 Days (2026-01-28 → 2026-02-03)**" in output
    assert "| Lines added | +18 |" in output
    assert "| Lines added | +4 |" in output
    assert "| **Revert rate** | 1/1 (100.0%) |" in output
    assert {path.name for path in state_reports_dir(config).iterdir()} == {
        "2026-02-10_example.user1_7d.json",
        "2026-02-10_example.user1_7d.txt",
        "2026-02-10_example.user1_7d.md",
        "2026-02-10_example.user1_7d_previous.json",
        "2026-02-10_example.user1_7d_previous.txt",
    }


def test_saved_report_for_another_window_is_rebuilt(tmp_path):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--days", "7")
    assert first.returncode == 0, first.stderr
    for suffix, until in (("", "2026-02-10"), ("_previous", "2026-02-03")):
        path = state_reports_dir(config) / f"2026-02-10_example.user1_7d{suffix}.json"
        report = json.loads(path.read_text())
        report["metadata"]["until"] = "2026-02-09"
        path.write_text(json.dumps(report), encoding="utf-8")
        rebuilt = run_cli(config, "report", "--days", "7")
        assert rebuilt.returncode == 0, rebuilt.stderr
        assert json.loads(path.read_text())["metadata"]["until"] == until


def test_failed_sync_renders_partial_reports_with_warning(
    tmp_path, monkeypatch, capsys
):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--days", "7")
    assert first.returncode == 0, first.stderr
    for suffix in ("", "_previous"):
        path = state_reports_dir(config) / f"2026-02-10_example.user1_7d{suffix}.json"
        report = json.loads(path.read_text())
        report["metadata"]["incomplete"] = True
        path.write_text(json.dumps(report), encoding="utf-8")

    offline = run_cli(config, "report", "--days", "7", env={"FAKE_GLAB_FAIL_ALL": "1"})
    assert offline.returncode == 0, offline.stderr
    assert "sync failed; rendering existing local reports" in offline.stderr
    assert "*Some GitLab activity was unavailable." in offline.stdout
    assert "| Lines added | +18 |" in offline.stdout

    # Sign-in works here, so the failure comes from the sync itself.
    module = load_gitlab_report()
    monkeypatch.setenv("GITLAB_REPORT_TODAY", "2026-02-10")

    class FailingSync(module.GlabProvider):
        def api_paginated(self, endpoint, per_page=100):
            raise module.ProviderError("synthetic sync failure")

    monkeypatch.setattr(module, "GlabProvider", FailingSync)
    assert module.main(["report", "--days", "7", "--config", str(config)]) == 0
    captured = capsys.readouterr()
    assert "synthetic sync failure" in captured.err
    assert "sync failed; rendering existing local reports" in captured.err
    assert "*Some GitLab activity was unavailable." in captured.out


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("commit_filter_threshold", "invalid"),
        ("commit_filter_threshold", [1]),
        ("commit_filter_globs", 5),
        ("commit_filter_globs", [5]),
    ],
)
def test_malformed_saved_filter_metadata_is_rebuilt(tmp_path, field, value):
    config = write_config(tmp_path)
    first = run_cli(config, "report", "--days", "7")
    assert first.returncode == 0, first.stderr
    path = state_reports_dir(config) / "2026-02-10_example.user1_7d.json"
    report = json.loads(path.read_text())
    original = report["totals"][field]
    report["totals"][field] = value
    path.write_text(json.dumps(report), encoding="utf-8")

    rebuilt = run_cli(config, "report", "--days", "7")
    assert rebuilt.returncode == 0, rebuilt.stderr
    assert json.loads(path.read_text())["totals"][field] == original


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_doctor_rejects_unwritable_lastsync_directory(tmp_path):
    config = write_config(tmp_path)
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    (ledger / ".lastsync").write_text('{"entries": {}}', encoding="utf-8")
    raw = json.loads(config.read_text())
    raw["paths"]["lastsync_path"] = str(ledger / ".lastsync")
    config.write_text(json.dumps(raw))
    ledger.chmod(0o500)
    try:
        result = run_cli(config, "doctor")
    finally:
        ledger.chmod(0o700)
    assert result.returncode == 2
    assert "filesystem error" in result.stderr
    assert str(ledger) in result.stderr


def test_first_run_without_init_creates_private_directories(tmp_path):
    (tmp_path / "glab").symlink_to(FAKE_GLAB)
    data_home = tmp_path / "data-home"
    previous_umask = os.umask(0o022)
    try:
        result = run_cli(
            None,
            "report",
            "--days",
            "7",
            env={
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "AI_DEV_TOOLS_CONFIG_HOME": str(tmp_path / "config-home"),
                "AI_DEV_TOOLS_DATA_HOME": str(data_home),
            },
        )
    finally:
        os.umask(previous_umask)
    assert result.returncode == 0, result.stderr
    data_dir = data_home / "gitlab-report"
    assert any((data_dir / "cache").rglob("project_1001.json"))
    for path in (data_dir, *(data_dir / name for name in ("cache", "reports", "logs"))):
        assert path.stat().st_mode & 0o777 == 0o700
