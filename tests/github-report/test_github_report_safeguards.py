from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import pytest

from test_github_report_flow import (
    FAKE_GH,
    load_github_report,
    report_json,
    run_cli,
    state_reports_dir,
    write_config,
)


@pytest.mark.parametrize("saved", [5, 0, ["*.md", 5]], ids=["int", "zero", "mixed"])
def test_malformed_cached_filter_globs_are_rebuilt(tmp_path, saved):
    path = write_config(tmp_path)
    args = ("report", "--user", "dev-one", "--days", "7", "--no-filter")
    first = run_cli(path, *args)
    assert first.returncode == 0, first.stderr
    report_path = state_reports_dir(path) / "2026-02-10_dev-one_7d.json"
    old = json.loads(report_path.read_text())
    old["totals"]["commit_filter_globs"] = saved
    report_path.write_text(json.dumps(old))
    result = run_cli(path, *args)
    assert result.returncode == 0, result.stderr
    assert "commit_filter_globs" not in report_json(path, "dev-one")["totals"]


def test_today_is_the_utc_date(monkeypatch):
    module = load_github_report()
    monkeypatch.delenv("GITHUB_REPORT_TODAY", raising=False)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return cls(2026, 2, 11, 1, 30)
            return cls(2026, 2, 10, 23, 30, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(module, "datetime", Clock)
    assert module._today() == "2026-02-10"


@pytest.mark.parametrize(
    "pattern",
    ["(?:" * 5000 + "a" + ")" * 5000, "a{99999999999999999999}"],
    ids=["nested", "repeat"],
)
def test_uncompilable_config_regex_names_the_setting(tmp_path, pattern):
    path = write_config(tmp_path)
    raw = json.loads(path.read_text())
    raw["quality"]["ticket_regex"] = pattern
    path.write_text(json.dumps(raw))
    result = run_cli(path, "paths")
    assert result.returncode == 2
    assert "quality.ticket_regex is not a valid regex" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("symlink", [False, True], ids=["direct", "symlink"])
def test_output_cannot_replace_the_active_config(tmp_path, symlink):
    path = write_config(tmp_path)
    before = path.read_bytes()
    output = path
    if symlink:
        output = tmp_path / "link.md"
        output.symlink_to(path)
    result = run_cli(
        path, "report", "--user", "dev-one", "--days", "7", "--output", str(output)
    )
    assert result.returncode == 2
    assert "--output is the active config file" in result.stderr
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("report", "--days", "0"), "--days must be a positive integer"),
        (("sync", "--days", "184"), "--days must be <= 183"),
        (("report", "--exclude-threshold", "-1"), "--exclude-threshold must be >= 0"),
        (("sync", "--user", "../x"), "--user"),
        (("report", "--output", "CONFIG"), "--output is the active config file"),
    ],
    ids=["days-low", "days-high", "threshold", "user", "output"],
)
def test_invalid_arguments_fail_before_any_provider_call(
    tmp_path, monkeypatch, args, message
):
    path = write_config(tmp_path)
    monkeypatch.delenv("GH_HOST", raising=False)
    log = tmp_path / "gh.log"
    args = [str(path) if arg == "CONFIG" else arg for arg in args]
    result = run_cli(path, *args, env={"FAKE_GH_LOG": str(log)})
    assert result.returncode == 2
    assert message in result.stderr
    assert not log.exists()


@pytest.fixture
def common_umask():
    previous = os.umask(0o022)
    yield
    os.umask(previous)


def mode(path):
    return path.stat().st_mode & 0o777


def test_default_data_folder_is_private_and_existing_one_is_tightened(
    tmp_path, common_umask
):
    config_dir = tmp_path / "config" / "github-report"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text(
        json.dumps({"provider": {"command": str(FAKE_GH)}})
    )
    env = {
        "AI_DEV_TOOLS_CONFIG_HOME": str(tmp_path / "config"),
        "AI_DEV_TOOLS_DATA_HOME": str(tmp_path / "share"),
    }
    args = ("report", "--user", "dev-one", "--days", "7")
    first = run_cli(None, *args, env=env)
    assert first.returncode == 0, first.stderr
    data = tmp_path / "share" / "github-report"
    (saved,) = data.glob("reports/*/2026-02-10_dev-one_7d.json")
    (cached,) = data.glob("cache/*/dev-one")
    private = [data, data / "cache", data / "reports", data / "logs"]
    private += [saved.parent, cached.parent]
    assert [mode(path) for path in private] == [0o700] * len(private)

    for path in private:
        path.chmod(0o755)
    before = saved.read_bytes()
    second = run_cli(None, *args, env=env)
    assert second.returncode == 0, second.stderr
    assert saved.read_bytes() == before
    assert [mode(path) for path in (data, saved.parent, cached.parent)] == [0o700] * 3
    assert mode(config_dir) == 0o755


def test_configured_folders_keep_their_mode_but_state_inside_is_private(
    tmp_path, common_umask
):
    path = write_config(tmp_path)
    data = tmp_path / "data"
    legacy = data / "cache" / "0123456789abcdef"
    unrelated = data / "cache" / "shared-notes"
    for folder in (legacy, unrelated, data / "reports"):
        folder.mkdir(parents=True)
    result = run_cli(path, "report", "--user", "dev-one", "--days", "7")
    assert result.returncode == 0, result.stderr
    states = [legacy, *data.glob("reports/*")]
    states += [item for item in data.glob("cache/*") if (item / "dev-one").exists()]
    assert len(states) == 3
    assert [mode(item) for item in states] == [0o700] * 3
    untouched = [data, data / "cache", data / "reports", unrelated]
    assert [mode(item) for item in untouched] == [0o755] * 4


def test_folder_that_cannot_be_tightened_only_warns(
    tmp_path, monkeypatch, capsys, common_umask
):
    module = load_github_report()
    config = module.load_config(str(write_config(tmp_path)))
    folder = config.paths.cache_dir / "0123456789abcdef"
    folder.mkdir(parents=True)

    def refuse(self, mode):
        raise PermissionError("synthetic")

    monkeypatch.setattr(module.Path, "chmod", refuse)
    module._ensure_dirs(config)
    assert f"could not make {folder} private" in capsys.readouterr().err
