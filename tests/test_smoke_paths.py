"""Regression coverage for fixture and live-smoke entry points."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ITEMS = (
    "64-smoke-topic-time",
    "65-smoke-gitlab-report",
    "66-smoke-github-report",
    "67-smoke-mission-keeper",
    "70-smoke-archive-pipeline",
)


def copy_file(checkout: Path, relative: str) -> Path:
    target = checkout / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / relative, target)
    return target


def copy_public_files(root: Path, checkout: Path, folder: str) -> None:
    """Copy a folder without Git-ignored local state such as archive mirrors."""
    listed = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z", "--", folder],
        cwd=root,
        capture_output=True,
        check=True,
    )
    for raw in filter(None, listed.stdout.split(b"\0")):
        relative = os.fsdecode(raw)
        if (root / relative).is_file():  # Skip files deleted since staging.
            target = checkout / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / relative, target)


def test_fixture_copy_leaves_ignored_local_state_behind(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    for name in ("example/bin/tool", "example/data/mirror.txt"):
        (root / name).parent.mkdir(parents=True)
        (root / name).write_text("sample", encoding="utf-8")
    (root / ".gitignore").write_text("example/data/\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    copy_public_files(root, tmp_path / "copy", "example")
    copied = [path.name for path in (tmp_path / "copy").rglob("*") if path.is_file()]
    assert copied == ["tool"]


def fake_command(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture(scope="module")
def quoted_checkout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    checkout = (
        tmp_path_factory.mktemp("smoke")
        / """checkout [1] with 'single' and "double" quotes"""
    )
    for plugin in (
        "topic-time",
        "gitlab-report",
        "github-report",
        "mission-keeper",
        "session-archive",
        "session-analyzer",
    ):
        copy_public_files(ROOT, checkout, plugin)
    copy_public_files(ROOT, checkout, "tests/fixtures")
    copy_file(checkout, "devtools/lib/smoke-env.sh")
    for item in FIXTURE_ITEMS:
        copy_file(checkout, f"devtools/validate.d/{item}")
    return checkout


def run_smoke(item: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(item)], capture_output=True, text=True, timeout=60, check=False
    )


@pytest.mark.parametrize("item", FIXTURE_ITEMS)
def test_fixture_smoke_accepts_checkout_path_punctuation(
    quoted_checkout: Path, item: str
) -> None:
    result = run_smoke(quoted_checkout / "devtools" / "validate.d" / item)
    assert result.returncode == 0, result.stdout + result.stderr


def test_github_smoke_defers_to_the_configured_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy_file(tmp_path, "devtools/lib/smoke-live.sh")
    item = copy_file(tmp_path, "devtools/smoke.d/51-github-report")
    fake_command(tmp_path / "bin" / "gh", "exit 1")
    fake_command(
        tmp_path / "github-report" / "bin" / "github-report",
        '[[ "$1" == doctor || "$*" == "report --days 7" ]]',
    )
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    result = run_smoke(item)
    assert result.returncode == 0
    assert "ok: report --days 7" in result.stdout


def test_mission_keeper_smoke_uses_config_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy_file(tmp_path, "devtools/lib/smoke-live.sh")
    item = copy_file(tmp_path, "devtools/smoke.d/60-mission-keeper")
    override = tmp_path / "override.json"
    override.touch()
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("MISSION_KEEPER_CONFIG", str(override))
    fake_command(
        tmp_path / "mission-keeper" / "bin" / "mission-keeper",
        '[[ "$1" == doctor && -f "$MISSION_KEEPER_CONFIG" ]]',
    )
    result = run_smoke(item)
    assert result.returncode == 0
    assert "ok: doctor" in result.stdout


def test_wrangler_smoke_reports_an_allow_hook_failure(tmp_path: Path) -> None:
    copy_file(tmp_path, "devtools/lib/smoke-live.sh")
    item = copy_file(tmp_path, "devtools/smoke.d/80-wrangler")
    fake_command(
        tmp_path / "wrangler" / "scripts" / "claude-wrangler.sh",
        'echo "hook failed" >&2\nexit 3',
    )
    result = run_smoke(item)
    assert result.returncode == 1
    assert "FAILED: allows ls (exit 3)" in result.stdout
    assert "hook failed" in result.stderr


def test_live_smoke_ignores_relative_config_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy_file(tmp_path, "devtools/lib/smoke-live.sh")
    copy_file(tmp_path, "lib/aidt_paths.py")
    xdg_home = tmp_path / "xdg"
    config = xdg_home / "ai-dev-tools" / "example" / "config.json"
    config.parent.mkdir(parents=True)
    config.touch()
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", "relative-unused")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_home))
    item = tmp_path / "devtools" / "smoke.d" / "probe"
    fake_command(
        item,
        'source "$(dirname "$0")/../lib/smoke-live.sh"\nneed_config example\necho configured',
    )
    result = run_smoke(item)
    assert result.returncode == 0
    assert "configured" in result.stdout


@pytest.mark.parametrize(
    ("plugin", "ready"), [("skill-guard", True), ("example", False)]
)
def test_live_smoke_accepts_only_skill_guard_legacy_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin: str, ready: bool
) -> None:
    copy_file(tmp_path, "devtools/lib/smoke-live.sh")
    copy_file(tmp_path, "lib/aidt_paths.py")
    rules = tmp_path / "config" / plugin / "guards.json"
    rules.parent.mkdir(parents=True)
    rules.touch()
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", str(tmp_path / "config"))
    item = tmp_path / "devtools" / "smoke.d" / "probe"
    fake_command(
        item,
        f'source "$(dirname "$0")/../lib/smoke-live.sh"\nneed_config {plugin}\necho ready',
    )
    result = run_smoke(item)
    assert result.returncode == 0
    assert ("ready" in result.stdout) == ready
    assert ("skipped" in result.stdout) != ready


def test_session_analyzer_smoke_accepts_brackets_in_tmpdir(
    quoted_checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temp_root = tmp_path / "staging[1]"
    temp_root.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp_root))
    item = copy_file(quoted_checkout, "devtools/validate.d/63-smoke-session-analyzer")
    result = run_smoke(item)
    assert result.returncode == 0, result.stdout + result.stderr


def test_smoke_cleans_first_temp_directory_if_second_creation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy_file(tmp_path, "devtools/lib/smoke-env.sh")
    first = tmp_path / "first"
    first.mkdir()
    counter = tmp_path / "called"
    monkeypatch.setenv("FIXTURE_FIRST", str(first))
    monkeypatch.setenv("FIXTURE_COUNTER", str(counter))
    fake_command(
        tmp_path / "bin/mktemp",
        '[[ ! -e "$FIXTURE_COUNTER" ]] || exit 1\ntouch "$FIXTURE_COUNTER"\nprintf "%s\\n" "$FIXTURE_FIRST"',
    )
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    item = tmp_path / "devtools/validate.d/probe"
    fake_command(item, 'set -e\nsource "$(dirname "$0")/../lib/smoke-env.sh"')
    result = run_smoke(item)
    assert result.returncode == 1
    assert not first.exists()


@pytest.mark.parametrize(
    ("diagnostic", "expected"),
    [
        (
            "echo 'WARNING: sync completed with 3 per-file/provider warning(s) private_detail' >&2",
            "archive sync",
        ),
        ("echo 'warn not available here: private_detail'", "guard requirements"),
        (
            "echo 'session-analyzer sync warning: private_detail' >&2",
            "returned diagnostics",
        ),
        ("echo 'warn legacy: private_detail'", "returned diagnostics"),
    ],
)
def test_successful_live_smoke_redacts_diagnostics(tmp_path, diagnostic, expected):
    copy_file(tmp_path, "devtools/lib/smoke-live.sh")
    item = copy_file(tmp_path, "devtools/smoke.d/51-github-report")
    fake_command(tmp_path / "github-report/bin/github-report", diagnostic)
    result = run_smoke(item)
    assert result.returncode == 0
    assert expected in result.stderr
    assert "private_detail" not in result.stderr + result.stdout
