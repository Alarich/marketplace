"""Check that partial staging cannot substitute working files for staged ones."""

import os
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / ".githooks" / "pre-commit"


@pytest.mark.parametrize("unborn", [True, False])
def test_pre_commit_validates_staged_contents(tmp_path, monkeypatch, unborn):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PI_PII_REVIEW", "0")
    monkeypatch.delenv("PUBLIC_AUDIT_FORBIDDEN_CONFIG", raising=False)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True)

    git("init", "--quiet", "--template=")
    if not unborn:
        git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=t@example.com",
            "commit",
            "--allow-empty",
            "-m",
            "Base",
        )
    rules = tmp_path / ".private/public-audit-forbidden.json"
    rules.parent.mkdir()
    rules.write_text("synthetic rules")
    validator = tmp_path / "devtools/validate"
    validator.parent.mkdir()
    scans = validator.parent / "validate.d"
    scans.mkdir()
    for name in ("10-public-audit", "12-gitleaks"):
        script = scans / name
        script.write_text("""#!/usr/bin/env bash
set -eu
[[ "$1" == --root && -e "$2/untracked" ]] || exit 1
echo "privacy ${0##*/}"
""")
        script.chmod(0o755)
    validator.write_text("""#!/usr/bin/env bash
set -eu
[[ $# == 0 ]] || exit 1
[[ -z "${GIT_INDEX_FILE+x}" ]] || exit 1
[[ "$(cat "$PUBLIC_AUDIT_FORBIDDEN_CONFIG")" == "synthetic rules" ]] || exit 1
[[ ! -e untracked ]] || exit 1
echo "checked $(cat sample)"
[[ "$(cat sample)" == valid ]]
""")
    validator.chmod(0o755)
    sample = tmp_path / "sample"
    (tmp_path / "untracked").touch()
    for staged, current, expected in (("broken", "valid", 1), ("valid", "broken", 0)):
        sample.write_text(staged)
        git("add", "devtools", "sample")
        if expected == 0:
            validator.unlink()
            (scans / "10-public-audit").unlink()
        sample.write_text(current)
        before = git("status", "--porcelain")
        result = subprocess.run(
            [HOOK],
            cwd=tmp_path,
            text=True,
            capture_output=True,
            timeout=15,
            env={**os.environ, "GIT_INDEX_FILE": str(tmp_path / ".git/index")},
        )
        assert result.stdout.splitlines() == [
            "privacy 10-public-audit",
            "privacy 12-gitleaks",
            f"checked {staged}",
        ], result.stderr
        assert result.returncode == expected, result.stderr
        assert sample.read_text() == current
        assert git("show", ":sample") == staged
        assert git("status", "--porcelain") == before


def test_opt_in_pii_uses_staged_reviewer_on_original_index(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PI_PII_REVIEW", "1")
    subprocess.run(["git", "init", "--template="], cwd=tmp_path, check=True)
    tools = tmp_path / "devtools"
    (tools / "validate.d").mkdir(parents=True)
    for name in ("validate", "validate.d/10-public-audit", "validate.d/12-gitleaks"):
        path = tools / name
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
    reviewer = tools / "pi-pii-review"
    reviewer.write_text("#!/bin/sh\ntest -f local-only && git show :example\n")
    reviewer.chmod(0o755)
    (tmp_path / "example").write_text("staged")
    subprocess.run(["git", "add", "devtools", "example"], cwd=tmp_path, check=True)
    reviewer.unlink()
    (tmp_path / "local-only").touch()
    (tmp_path / "example").write_text("unstaged")
    result = subprocess.run(
        [HOOK], cwd=tmp_path, capture_output=True, text=True, timeout=15
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "staged"


def test_pre_commit_works_in_a_shallow_clone(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PI_PII_REVIEW", "0")
    source, shallow = tmp_path / "source", tmp_path / "shallow"

    def git(*args, cwd=source):
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    tools = source / "devtools"
    (tools / "validate.d").mkdir(parents=True)
    for name in ("validate", "validate.d/10-public-audit", "validate.d/12-gitleaks"):
        (tools / name).write_text("#!/bin/sh\n[ ! -e sample ] || cat sample\n")
        (tools / name).chmod(0o755)
    git("init", "--template=")
    git("add", ".")
    identity = ("-c", "user.name=Test", "-c", "user.email=t@example.com")
    for message in ("Base", "Second"):
        git(*identity, "commit", "--allow-empty", "-m", message)
    git("clone", "--depth=1", "--template=", f"file://{source}", str(shallow))
    (shallow / "sample").write_text("staged in a shallow clone")
    git("add", "sample", cwd=shallow)
    result = subprocess.run(
        [HOOK], cwd=shallow, capture_output=True, text=True, timeout=15
    )
    assert result.returncode == 0, result.stderr
    assert "staged in a shallow clone" in result.stdout
