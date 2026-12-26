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


def test_a_snapshot_holds_links_as_text_and_refuses_what_it_cannot_copy(tmp_path):
    snapshot = run_path(str(ROOT / "devtools/lib/git_snapshot.py"))
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init")
    (root / "text").write_bytes(b"a\r\nb")
    (root / "link").symlink_to("/outside/place")
    git(root, "add", ".")
    commit = "1" * 40
    git(root, "update-index", "--add", "--cacheinfo", f"160000,{commit},module")
    (root / "text").write_text("not staged")
    copied = snapshot["copy_index"](root, tmp_path / "out")
    # The path of a submodule is scanned too, although its content is not here.
    assert {path.name: path.read_bytes() for path in copied} == {
        "text": b"a\r\nb",
        "link": b"/outside/place",
        "module": b"",
    }
    assert not (tmp_path / "out/link").is_symlink()

    copy = snapshot["copy_blobs"]
    with pytest.raises(ValueError, match="cannot read Git blob for x"):
        copy(root, [(b"100644", b"2" * 40, b"x")], tmp_path / "missing")
    for name in (b"../x", b"/x"):
        with pytest.raises(ValueError, match="unsafe path"):
            copy(root, [(b"100644", b"2" * 40, name)], tmp_path / "unsafe")
    with pytest.raises(ValueError, match="no commit read"):
        snapshot["copy_commits"](root, [commit], tmp_path / "commits")


def test_a_snapshot_of_an_unfinished_merge_is_refused(tmp_path):
    snapshot = run_path(str(ROOT / "devtools/lib/git_snapshot.py"))["copy_index"]
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init")
    (root / "text").write_text("one")
    git(root, "add", ".")
    listed = subprocess.check_output(["git", "ls-files", "--stage"], cwd=root)
    oid = listed.split()[1].decode()
    stages = "".join(f"100644 {oid} {stage}\ttext\n" for stage in (1, 2, 3))
    git(root, "rm", "-q", "--cached", "text")
    subprocess.run(
        ["git", "update-index", "--index-info"],
        cwd=root,
        input=stages.encode(),
        check=True,
    )
    with pytest.raises(ValueError, match="unmerged"):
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


def test_gitleaks_names_the_file_and_line_but_not_the_value(tmp_path):
    git(tmp_path, "init")
    value = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder/notes.txt").write_text(f"first line\n{value}\n")
    git(tmp_path, "add", ".")
    result = subprocess.run(
        [ROOT / "devtools/validate.d/12-gitleaks", "--root", tmp_path],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=30,
    )
    assert result.returncode == 1
    assert result.stderr.count("path: folder/notes.txt:2\n") == 1
    assert value not in result.stdout + result.stderr


@pytest.fixture
def history(tmp_path):
    """A repository whose first commit is empty and whose second adds a file."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "--template=")
    git(root, "config", "user.name", "Example")
    git(root, "config", "user.email", "dev@example.com")
    git(root, "commit", "--allow-empty", "-m", "Empty")
    (root / "notes.txt").write_text("safe\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "Notes")
    return root


def revision(root, name):
    return subprocess.check_output(
        ["git", "rev-parse", name], cwd=root, text=True
    ).strip()


def scan_commits(root, check, commits, **env):
    listed = root.parent / "commits"
    listed.write_text("".join(f"{commit}\n" for commit in commits))
    return subprocess.run(
        [ROOT / "devtools/validate.d" / check, "--root", root, "--commits", listed],
        capture_output=True,
        text=True,
        cwd=root,
        env={**os.environ, **env},
        timeout=30,
    )


@pytest.mark.parametrize("check", ["10-public-audit", "12-gitleaks"])
def test_commit_scan_fails_unless_it_reads_every_commit(history, check):
    git(history, "tag", "-a", "sample", "-m", "Sample")
    full = [revision(history, "HEAD^"), revision(history, "HEAD")]
    assert scan_commits(history, check, full).returncode == 0
    tag, missing = revision(history, "sample"), "a" * len(full[0])
    for bad in (full[1][:9], "HEAD", tag, missing):
        for commits in ([bad], [full[0], bad], [bad, full[1]]):
            result = scan_commits(history, check, commits)
            assert result.returncode == 1, commits
            assert f"cannot scan commits: no commit read for {bad}" in result.stderr
            assert "Traceback" not in result.stderr
            assert "named above" not in result.stderr


@pytest.mark.parametrize(
    ("path", "rule"),
    [
        ("private/tool", "tracked-private-config"),
        ("secrets/tool", "tracked-or-public-secrets-dir"),
        ("private" + "-host-01", "synthetic-hostname"),
    ],
)
def test_audit_checks_submodule_paths(history, path, rule):
    audit = ROOT / "devtools/validate.d/10-public-audit"
    oid = revision(history, "HEAD")
    git(history, "update-index", "--add", "--cacheinfo", f"160000,{oid},{path}")
    staged = subprocess.run(
        [audit, "--root", history], capture_output=True, text=True, cwd=history
    )
    git(history, "commit", "-m", "Submodule")
    tip = revision(history, "HEAD")
    committed = scan_commits(history, audit.name, [tip])
    for result in (staged, committed):
        assert result.returncode == 1
        assert f"rule: {rule}; path: {path}" in result.stderr
    assert "rewrite the commits named above" in committed.stderr


def test_gitleaks_without_a_readable_report_does_not_mention_named_commits(
    history, tmp_path
):
    scanner = tmp_path / "gitleaks"
    scanner.write_text(
        '#!/bin/sh\nif [ "$1" = version ]; then echo 8.30.0; else exit 23; fi\n'
    )
    scanner.chmod(0o755)
    result = scan_commits(
        history,
        "12-gitleaks",
        [revision(history, "HEAD")],
        PATH=f"{tmp_path}:{os.environ['PATH']}",
    )
    assert result.returncode == 1
    assert "its place is unknown" in result.stderr
    assert "above" not in result.stderr
