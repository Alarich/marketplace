import json
import os
import subprocess
from pathlib import Path
from runpy import run_path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VALIDATORS = ROOT / "devtools/validate.d"


@pytest.mark.parametrize(
    ("rows", "diagnostic"),
    [
        ("bad row", "bad line"),
        ("lib/source -> plugin/stale", "differs from lib/source"),
    ],
)
def test_shared_helper_manifest_errors_after_matching_copy(tmp_path, rows, diagnostic):
    for path in ("lib", "plugin"):
        (tmp_path / path).mkdir()
    for path in ("lib/source", "plugin/copy"):
        (tmp_path / path).write_text("current")
    (tmp_path / "plugin/stale").write_text("old")
    (tmp_path / "manifest").write_text("lib/source -> plugin/copy\n" + rows)
    result = subprocess.run(
        [
            "bash",
            "-ec",
            'source "$1"; SHARED_HELPERS_LIST=manifest; build_helper lib/source --check',
            "bash",
            ROOT / "devtools/lib/shared-helpers.sh",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert diagnostic in result.stderr


@pytest.mark.parametrize(
    ("event_groups", "diagnostic"),
    [
        ({"hooks": []}, "hook groups must be an array"),
        ([{"hooks": {}}], "must be an object with a hooks array"),
        (
            [{"hooks": [{"type": "command", "command": None}]}],
            "command must be a non-empty string",
        ),
    ],
)
def test_invalid_hook_shapes_report_path(tmp_path, event_groups, diagnostic):
    check = run_path(str(VALIDATORS / "16-plugin-hooks"))["check_hooks"]
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": event_groups}})
    )
    errors = []
    check("sample", tmp_path, errors)
    assert len(errors) == 1
    assert errors[0].startswith("sample: PreToolUse hook group")
    assert diagnostic in errors[0]


def test_marketplace_source_must_be_a_string():
    plugin_dirs = run_path(str(ROOT / "devtools/lib/plugin_checks.py"))["plugin_dirs"]
    errors = []
    assert plugin_dirs(errors, [{"name": "sample", "source": None}]) == []
    assert errors == ["sample: source None is not a folder in this repo"]


def test_marketplace_source_link_loop_does_not_stop_other_entries(
    tmp_path, monkeypatch
):
    plugin_dirs = run_path(str(ROOT / "devtools/lib/plugin_checks.py"))["plugin_dirs"]
    root = tmp_path.resolve()
    monkeypatch.setitem(plugin_dirs.__globals__, "ROOT", root)
    (root / "loop").symlink_to("loop")
    (root / "good").mkdir()
    errors = []
    entries = [{"name": name, "source": f"./{name}"} for name in ("loop", "good")]
    assert plugin_dirs(errors, entries) == [("good", root / "good")]
    assert errors == ["loop: source './loop' is not a folder in this repo"]


@pytest.mark.parametrize(
    ("validator", "program", "body", "diagnostic"),
    [
        ("12-gitleaks", "gitleaks", "echo unknown", "could not determine version"),
        (
            "12-gitleaks",
            "gitleaks",
            "echo 8.20.0; exit 1",
            "could not determine version",
        ),
        ("40-shellcheck", "find", "exit 1", ""),
        ("51-node-check", "find", "exit 1", ""),
    ],
)
def test_validator_fails_on_discovery_error(
    tmp_path, validator, program, body, diagnostic
):
    if validator == "40-shellcheck":
        shellcheck = tmp_path / "shellcheck"
        shellcheck.write_text("#!/bin/bash\nexit 0\n")
        shellcheck.chmod(0o755)
    executable = tmp_path / program
    executable.write_text(f"#!/bin/bash\n{body}\n")
    executable.chmod(0o755)
    result = subprocess.run(
        [VALIDATORS / validator],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        text=True,
        capture_output=True,
    )
    assert result.returncode == 1
    assert diagnostic in result.stderr
