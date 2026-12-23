"""Public scans include the bytes that will actually be committed."""

import gzip
import os
import shutil
import subprocess
from pathlib import Path
from runpy import run_path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.mark.parametrize("remove", [False, True])
def test_audit_checks_index_even_after_worktree_cleanup(tmp_path, remove):
    git(tmp_path, "init")
    name = "staged file.txt"
    path = tmp_path / name
    path.write_text("private" + "-host-01\n")
    git(tmp_path, "add", name)
    if remove:
        path.unlink()
    else:
        path.write_text("safe\n")
    audit = ROOT / "devtools/validate.d/10-public-audit"
    result = subprocess.run(
        [audit, "--root", tmp_path], capture_output=True, text=True, cwd=tmp_path
    )
    assert result.returncode == 1
    assert "synthetic-hostname" in result.stderr
    assert name in result.stderr


def test_audit_reports_truncation_and_other_findings(tmp_path):
    git(tmp_path, "init")
    fixtures = tmp_path / "tests/fixtures"
    fixtures.mkdir(parents=True)
    (fixtures / "a.jsonl.gz").write_bytes(gzip.compress(b"{}")[:-4])
    (fixtures / "b.txt").write_text("private" + "-host-01\n")
    audit = ROOT / "devtools/validate.d/10-public-audit"
    result = subprocess.run(
        [audit, "--root", tmp_path], capture_output=True, text=True, cwd=tmp_path
    )
    assert result.returncode == 1
    assert "invalid-gzip" in result.stderr
    assert "synthetic-hostname" in result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
@pytest.mark.parametrize("locked", ["locked.txt", "folder"])
def test_audit_reports_unreadable_files_and_other_findings(tmp_path, locked):
    git(tmp_path, "init")
    (tmp_path / "folder").mkdir()
    for name in ("locked.txt", "folder/inner.txt"):
        (tmp_path / name).write_text("safe\n")
    git(tmp_path, "add", ".")
    (tmp_path / "other.txt").write_text("private" + "-host-01\n")
    path = tmp_path / locked
    path.chmod(0)
    try:
        result = subprocess.run(
            [ROOT / "devtools/validate.d/10-public-audit", "--root", tmp_path],
            capture_output=True,
            text=True,
            cwd=tmp_path,
        )
    finally:
        path.chmod(0o755)
    assert result.returncode == 1
    assert f"rule: unreadable-file; path: {locked}" in result.stderr
    assert "rule: synthetic-hostname; path: other.txt" in result.stderr
    assert "Traceback" not in result.stderr


def test_index_paths_that_collide_on_disk_fail_with_an_explanation(
    tmp_path, monkeypatch
):
    snapshot = run_path(str(ROOT / "devtools/lib/git_snapshot.py"))["copy_index"]
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init")
    for name in ("Sample", "sample"):
        (root / name).write_text(name)
        git(root, "add", name)
    if len(list(root.glob("[Ss]ample"))) == 1:
        pytest.skip("the filesystem folds case, so the index holds one name")

    # Behave like a case-folding volume for the snapshot only.
    real_open = Path.open
    monkeypatch.setattr(
        Path,
        "open",
        lambda path, *args: real_open(path.with_name(path.name.lower()), *args),
    )
    with pytest.raises(ValueError, match="sample collides with another index path"):
        snapshot(root, tmp_path / "out")


@pytest.mark.parametrize("linked", [False, True])
def test_gitleaks_receives_index_and_worktree(tmp_path, linked):
    root = tmp_path / "repo"
    if linked:
        main = tmp_path / "main"
        main.mkdir()
        git(main, "init")
        git(
            main,
            "-c",
            "user.name=Example",
            "-c",
            "user.email=dev@example.com",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "--allow-empty",
            "-m",
            "Base",
        )
        git(main, "worktree", "add", str(root))
    else:
        root.mkdir()
        git(root, "init")
    for rel in ("devtools/lib/git_snapshot.py", "devtools/validate.d/12-gitleaks"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, root / rel)
    example = root / "example.txt"
    example.write_text("staged")
    git(root, "add", example.name)
    example.write_text("unstaged")
    scanner = tmp_path / "gitleaks"
    scanner.write_text(
        """#!/bin/sh
if [ "$1" = version ]; then echo 8.30.0; exit 0; fi
while [ "$1" != --source ]; do shift; done
test "$(cat "$2/index/example.txt")" = staged &&
test "$(cat "$2/checkout/example.txt")" = unstaged
"""
    )
    scanner.chmod(0o755)
    subprocess.run(
        [root / "devtools/validate.d/12-gitleaks", "--root", root],
        cwd=root,
        env=dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}"),
        check=True,
        timeout=15,
    )
