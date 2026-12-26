from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / ".githooks" / "pre-push"
PRIVATE_RULES = '{"patterns": [{"name": "codename", "pattern": "synthetic-codename"}]}'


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
[[ -z "${GIT_DIR+x}${GIT_WORK_TREE+x}${GIT_INDEX_FILE+x}${GIT_CONFIG_COUNT+x}" ]] || exit 1
[[ ! "$PWD" -ef "$SOURCE_REPO" ]] || exit 1
[[ "$(git rev-parse --show-toplevel)" == "$(pwd -P)" ]] || exit 1
[[ -z "$(git status --porcelain)" ]] || exit 1
printf 'validated %s\n' "$(git rev-parse HEAD)"
if [[ -n "${PUBLIC_AUDIT_FORBIDDEN_CONFIG:-}" ]]; then
  grep -q '"patterns"' "$PUBLIC_AUDIT_FORBIDDEN_CONFIG"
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


@pytest.mark.parametrize("branch", ["main", "feature"])
def test_push_compares_with_the_published_default_branch(repo, branch):
    published = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/main", published)
    lib = repo / "devtools/lib"
    lib.mkdir()
    shutil.copy2(HOOK.parents[1] / "devtools/lib/run_parts.py", lib)
    with (repo / "devtools/validate").open("a", encoding="utf-8") as validator:
        validator.write(
            "cd devtools/lib\n"
            "python3 -Bc 'import run_parts; print(*run_parts.comparison())'\n"
        )
    git(repo, "checkout", "-B", branch)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "Change")
    result = push(repo, update(f"refs/heads/{branch}", git(repo, "rev-parse", "HEAD")))
    assert result.returncode == 0, result.stderr
    assert f"{published} the merge base with main\n" in result.stdout


def test_push_deduplicates_tags_and_branches_and_clears_git_local_env(repo):
    first = git(repo, "rev-parse", "HEAD")
    git(repo, "tag", "lightweight")
    git(repo, "tag", "-a", "annotated", "-m", "Synthetic tag")
    annotated = git(repo, "rev-parse", "refs/tags/annotated")
    git(repo, "commit", "--allow-empty", "-m", "Second snapshot")
    second = git(repo, "rev-parse", "HEAD")
    rules = repo / ".private/public-audit-forbidden.json"
    rules.parent.mkdir()
    rules.write_text(PRIVATE_RULES, encoding="utf-8")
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
    rules.write_text(PRIVATE_RULES, encoding="utf-8")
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


def commit_file(repo, name, text, message="Change"):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(repo, "add", "-f", name)
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize(
    ("name", "text", "rule"),
    [
        ("notes.txt", "private" + "-host-01\n", "synthetic-hostname"),
        ("notes.txt", "synthetic-codename\n", "codename"),
        ("private/notes.txt", "safe\n", "tracked-private-config"),
    ],
)
def test_push_rejects_private_data_that_a_later_commit_removes(repo, name, text, rule):
    rules = repo / ".private/public-audit-forbidden.json"
    rules.parent.mkdir()
    rules.write_text(PRIVATE_RULES, encoding="utf-8")
    base = git(repo, "rev-parse", "HEAD")
    leak = commit_file(repo, name, text)
    git(repo, "rm", "-q", name)
    git(repo, "commit", "-m", "Remove it")
    tip = git(repo, "rev-parse", "HEAD")

    result = push(repo, update("refs/heads/main", tip, base))

    assert result.returncode == 1
    assert f"rule: {rule}; path: {name} (commit {leak[:12]})" in result.stderr
    assert "validated" not in result.stdout


def test_push_names_the_commit_and_file_of_a_removed_secret(repo):
    value = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    leak = commit_file(repo, "folder/notes.txt", f"first line\n{value}\n")
    tip = commit_file(repo, "folder/notes.txt", "clean\n")
    result = push(repo, update("refs/heads/main", tip))
    assert result.returncode == 1
    assert f"path: folder/notes.txt:2 (commit {leak[:12]})" in result.stderr
    assert value not in result.stdout + result.stderr


def test_push_rejects_private_data_added_while_merging(repo):
    git(repo, "checkout", "-b", "side")
    commit_file(repo, "side.txt", "side\n")
    git(repo, "checkout", "main")
    commit_file(repo, "main.txt", "main\n")
    git(repo, "merge", "--no-ff", "--no-commit", "side")
    leak = commit_file(repo, "merged.txt", "private" + "-host-01\n")
    assert len(git(repo, "rev-list", "--parents", "-n1", leak).split()) == 3
    git(repo, "rm", "-q", "merged.txt")
    git(repo, "commit", "-m", "Remove it")
    result = push(repo, update("refs/heads/main", git(repo, "rev-parse", "HEAD")))
    assert result.returncode == 1
    assert f"path: merged.txt (commit {leak[:12]})" in result.stderr


def test_push_skips_history_the_destination_already_has(repo):
    commit_file(repo, "notes.txt", "private" + "-host-01\n")
    published = commit_file(repo, "notes.txt", "clean\n")
    tip = commit_file(repo, "notes.txt", "still clean\n")
    result = push(repo, update("refs/heads/main", tip, published))
    assert result.returncode == 0, result.stderr
    assert f"validated {tip}\n" in result.stdout


def test_push_does_not_trust_tracking_refs(repo):
    """They can be stale, or come from a fetch URL other than the push URL."""
    leak = commit_file(repo, "notes.txt", "private" + "-host-01\n")
    published = commit_file(repo, "notes.txt", "clean\n")
    git(repo, "update-ref", "refs/remotes/origin/main", published)
    tip = commit_file(repo, "notes.txt", "still clean\n")
    result = push(repo, update("refs/heads/main", tip))
    assert result.returncode == 1
    assert f"path: notes.txt (commit {leak[:12]})" in result.stderr


def test_push_does_not_republish_history_another_ref_is_dropping(repo):
    base = git(repo, "rev-parse", "HEAD")
    leak = commit_file(repo, "notes.txt", "private" + "-host-01\n")
    old = commit_file(repo, "notes.txt", "clean\n")
    git(repo, "checkout", "-b", "rewritten", base)
    new = commit_file(repo, "other.txt", "clean\n")
    result = push(
        repo,
        update("refs/heads/main", new, old) + update("refs/heads/topic", old),
    )
    assert result.returncode == 1
    assert f"validated {new}\n" in result.stdout
    assert f"path: notes.txt (commit {leak[:12]})" in result.stderr


def test_push_scans_history_when_the_remote_tip_is_unknown_here(repo):
    commit_file(repo, "notes.txt", "private" + "-host-01\n")
    tip = commit_file(repo, "notes.txt", "clean\n")
    result = push(repo, update("refs/heads/main", tip, "a" * len(tip)))
    assert result.returncode == 1
    assert "synthetic-hostname" in result.stderr


def test_push_history_scan_runs_nothing_from_the_commits(repo):
    marker = repo / "ran"
    body = f"open({str(marker)!r}, 'w').close()\n"
    for name in ("shutil.py", "devtools/lib/git_snapshot.py"):
        commit_file(repo, name, body)
    result = push(repo, update("refs/heads/main", git(repo, "rev-parse", "HEAD")))
    assert result.returncode == 0, result.stderr
    assert not marker.exists()


def test_push_from_a_shallow_clone(repo, tmp_path, monkeypatch):
    commit_file(repo, "notes.txt", "clean\n")
    shallow = tmp_path / "shallow"
    git(repo, "clone", "--depth=1", "--template=", f"file://{repo}", str(shallow))
    monkeypatch.setenv("SOURCE_REPO", str(shallow))
    git(shallow, "config", "user.name", "Synthetic Contributor")
    git(shallow, "config", "user.email", "dev@example.com")
    git(shallow, "checkout", "--detach")
    tip = commit_file(shallow, "notes.txt", "still clean\n")
    git(shallow, "checkout", "--detach", "HEAD^")  # No ref reaches the tip now.
    result = push(shallow, update("refs/heads/main", tip))
    assert result.returncode == 0, result.stderr
    assert f"validated {tip}\n" in result.stdout


@pytest.mark.parametrize(
    ("message", "place"),
    [
        (
            "Move to private" + "-host-01",
            "rule: synthetic-hostname; path: commit message",
        ),
        ("Use synthetic" + "-codename", "rule: codename; path: commit message"),
        ("Add ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8", "path: commit message:1"),
        ("Subject\n\nAsk dev@fixture" + ".synthetic", "rule: real-email-address"),
    ],
)
def test_push_rejects_a_private_commit_message(repo, message, place):
    rules = repo / ".private/public-audit-forbidden.json"
    rules.parent.mkdir()
    rules.write_text(PRIVATE_RULES, encoding="utf-8")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "--allow-empty", "-m", message)
    leak = git(repo, "rev-parse", "HEAD")
    tip = commit_file(repo, "notes.txt", "clean\n")

    result = push(repo, update("refs/heads/main", tip, base))

    assert result.returncode == 1
    assert place in result.stderr
    assert f"(commit {leak[:12]})" in result.stderr
    assert "validated" not in result.stdout
    published = push(repo, update("refs/heads/main", tip, leak))
    assert published.returncode == 0, published.stderr


def test_push_accepts_ordinary_messages(repo):
    base = git(repo, "rev-parse", "HEAD")
    commit_file(
        repo,
        "notes.txt",
        "clean\n",
        "Fix the token key: caf\u00e9\n\nCloses #12, see https://example.com/a?b=1\n\n"
        "Co-Authored-By: Claude <noreply@anthropic.com>\n"
        "Co-authored-by: Someone <1+someone@users.noreply.github.com>",
    )
    git(repo, "revert", "--no-edit", "HEAD")
    tip = git(repo, "rev-parse", "HEAD")
    git(repo, "tag", "-a", "v1", "-m", "Release 1\n\nThanks <noreply@anthropic.com>")
    tag = git(repo, "rev-parse", "refs/tags/v1")
    result = push(
        repo, update("refs/heads/main", tip, base) + update("refs/tags/v1", tag)
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.count(f"validated {tip}\n") == 1


def test_push_rejects_a_private_tag_message_even_on_a_checked_commit(repo):
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "tag", "-a", "inner", "-m", "Runs on private" + "-host-01")
    git(repo, "tag", "-a", "outer", "-m", "Clean", "inner")
    for name in ("inner", "outer"):
        tag = git(repo, "rev-parse", f"refs/tags/{name}")
        result = push(
            repo, update("refs/heads/main", head) + update(f"refs/tags/{name}", tag)
        )
        assert result.returncode == 1
        assert f"validated {head}\n" in result.stdout
        assert "rule: synthetic-hostname; path: tag-message" in result.stderr
