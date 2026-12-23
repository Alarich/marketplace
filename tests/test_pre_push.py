from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / ".githooks" / "pre-push"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    scratch = tmp_path / "snapshots"
    scratch.mkdir()
    temp_alias = tmp_path / "temp alias"
    temp_alias.symlink_to(scratch, target_is_directory=True)
    monkeypatch.setenv("TMPDIR", str(temp_alias))
    git_dir = tmp_path / "source repo"
    git_dir.mkdir()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("PUBLIC_AUDIT_FORBIDDEN_CONFIG", raising=False)
    git(git_dir, "init", "--template=")
    git(git_dir, "symbolic-ref", "HEAD", "refs/heads/main")
    git(git_dir, "config", "user.name", "Synthetic Contributor")
    git(git_dir, "config", "user.email", "dev@example.com")
    (git_dir / "devtools").mkdir()
    validator = git_dir / "devtools" / "validate"
    validator.write_text(
        """#!/usr/bin/env bash
set -eu
[[ -z "${GIT_DIR+x}${GIT_WORK_TREE+x}${GIT_INDEX_FILE+x}${GIT_CONFIG_COUNT+x}" ]]
[[ ! "$PWD" -ef "$SOURCE_REPO" ]]
[[ "$(git rev-parse --show-toplevel)" == "$(pwd -P)" ]]
[[ -z "$(git status --porcelain)" ]]
printf 'validated %s\n' "$(git rev-parse HEAD)"
if [[ -n "${PUBLIC_AUDIT_FORBIDDEN_CONFIG:-}" ]]; then
  [[ "$(cat "$PUBLIC_AUDIT_FORBIDDEN_CONFIG")" == "synthetic config" ]]
  printf 'validated with private rules\n'
fi
[[ ! -e invalid ]]
""",
        encoding="utf-8",
    )
    validator.chmod(0o755)
    git(git_dir, "add", "devtools/validate")
    git(git_dir, "commit", "-m", "Base")
    monkeypatch.setenv("SOURCE_REPO", str(git_dir))
    yield git_dir
    assert list(scratch.iterdir()) == []


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        text=True,
        capture_output=True,
        timeout=10,
    ).stdout.strip()


def update(ref, oid, old=None):
    return f"{ref} {oid} {ref} {old or '0' * len(oid)}\n"


def push(repo, updates, **overrides):
    return subprocess.run(
        [str(HOOK), "origin", "synthetic-remote"],
        cwd=repo,
        input=updates,
        text=True,
        capture_output=True,
        env={**os.environ, **overrides},
        timeout=15,
    )


def test_push_validates_other_branch_and_preserves_current_checkout(repo):
    main = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-b", "invalid-branch")
    (repo / "invalid").touch()
    git(repo, "add", "invalid")
    git(repo, "commit", "-m", "Invalid branch")
    invalid = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "main")
    (repo / "untracked").write_text("local-only", encoding="utf-8")
    before = git(repo, "status", "--porcelain")

    result = push(repo, update("refs/heads/invalid-branch", invalid))

    assert result.returncode == 1, result.stderr
    assert f"validated {invalid}\n" in result.stdout
    assert f"validated {main}\n" not in result.stdout
    assert git(repo, "symbolic-ref", "--short", "HEAD") == "main"
    assert git(repo, "rev-parse", "HEAD") == main
    assert git(repo, "status", "--porcelain") == before
    assert (repo / "untracked").read_text(encoding="utf-8") == "local-only"


def test_push_deduplicates_tags_and_branches_and_clears_git_local_env(repo):
    first = git(repo, "rev-parse", "HEAD")
    git(repo, "tag", "lightweight")
    git(repo, "tag", "-a", "annotated", "-m", "Synthetic tag")
    annotated = git(repo, "rev-parse", "refs/tags/annotated")
    git(repo, "commit", "--allow-empty", "-m", "Second snapshot")
    second = git(repo, "rev-parse", "HEAD")
    rules = repo / ".private/public-audit-forbidden.json"
    rules.parent.mkdir()
    rules.write_text("synthetic config", encoding="utf-8")
    rules.chmod(0o600)
    result = push(
        repo,
        update("refs/heads/main", second)
        + update("refs/heads/base", first)
        + update("refs/tags/lightweight", first)
        + update("refs/tags/annotated", annotated),
        GIT_DIR=str(repo / ".git"),
        GIT_WORK_TREE=str(repo),
        GIT_INDEX_FILE=str(repo / ".git/index"),
        GIT_CONFIG_COUNT="0",
        PUBLIC_AUDIT_FORBIDDEN_CONFIG=str(rules.relative_to(repo)),
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.count(f"validated {first}\n") == 1
    assert result.stdout.count(f"validated {second}\n") == 1
    assert result.stdout.count("validated with private rules\n") == 2


def test_push_from_a_bare_repository_validates_the_commit(repo, tmp_path):
    head = git(repo, "rev-parse", "HEAD")
    bare = tmp_path / "mirror.git"
    git(repo, "clone", "--bare", "--template=", str(repo), str(bare))

    result = push(bare, update("refs/heads/main", head), GIT_DIR=".")

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert f"validated {head}\n" in result.stdout


def test_push_uses_default_private_rules(repo):
    head = git(repo, "rev-parse", "HEAD")
    rules = repo / ".private/public-audit-forbidden.json"
    rules.parent.mkdir()
    rules.write_text("synthetic config", encoding="utf-8")
    rules.chmod(0o600)

    result = push(repo, update("refs/heads/main", head))

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "validated with private rules\n" in result.stdout


def test_push_does_not_validate_deletion_or_noop(repo):
    head = git(repo, "rev-parse", "HEAD")
    for updates in (
        "",
        f"(delete) {'0' * len(head)} refs/heads/old {head}\n",
        update("refs/heads/main", head, head),
    ):
        result = push(repo, updates)
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""


@pytest.mark.parametrize("target", ["HEAD^{tree}", "HEAD:devtools/validate"])
def test_noncommit_tags_are_privacy_checked(repo, target):
    git(repo, "tag", "-a", "data", "-m", "Synthetic data", target)
    tag = git(repo, "rev-parse", "refs/tags/data")
    result = push(repo, update("refs/tags/data", tag))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "==> public-audit" in result.stdout
    assert "==> gitleaks" in result.stdout
    assert push(repo, update("refs/heads/data", tag)).returncode != 0


def test_private_blob_tag_and_missing_object_fail_closed(repo):
    (repo / "private").write_text("private" + "-host-01\n")
    oid = git(repo, "hash-object", "-w", "private")
    result = push(repo, update("refs/tags/data", oid))
    assert result.returncode != 0
    assert "synthetic-hostname" in result.stderr
    assert push(repo, update("refs/tags/data", "a" * len(oid))).returncode != 0
