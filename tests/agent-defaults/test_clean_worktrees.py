"""Only finished worktrees go, and everything that may be the only copy stays."""

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "agent-defaults"
TOOL = PLUGIN / "bin" / "clean-worktrees"
OLD = time.time() - 10 * 86400


@pytest.fixture
def box(tmp_path, monkeypatch):
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    (tmp_path / ".gitconfig").write_text(
        "[user]\nname = Test\nemail = test@example.invalid\n[init]\ndefaultBranch = main\n"
    )
    return Box(tmp_path)


class Box:
    def __init__(self, folder):
        self.folder, self.repo = folder, folder / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q")
        (self.repo / ".gitignore").write_text("node_modules/\nnotes/\n.env\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "first")

    def git(self, folder, *args):
        return subprocess.run(
            ["git", "-C", str(folder), *args],
            check=True,
            stdout=subprocess.PIPE,
            universal_newlines=True,
        ).stdout

    def add(self, name):
        path = self.folder / name
        self.git(self.repo, "worktree", "add", "-q", "-b", name, str(path))
        return path

    def age(self, path):
        own = Path(path, self.git(path, "rev-parse", "--absolute-git-dir").strip())
        for item in [*path.iterdir(), own / "HEAD", own / "logs" / "HEAD", path]:
            os.utime(item, (OLD, OLD))

    def run(self, *args):
        return subprocess.run(
            [str(TOOL), *args, str(self.repo)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            check=False,
        )

    def branches(self):
        return self.git(self.repo, "branch", "--format=%(refname:short)").split()


def test_finished_goes_with_its_branch_and_caches(box):
    path = box.add("done")
    (path / "node_modules").mkdir()
    (path / "node_modules" / "x").write_text("x")
    box.age(path)
    assert f"finished  {path}" in box.run().stdout
    assert path.is_dir()
    assert f"removed  {path}" in box.run("--delete").stdout
    assert not path.exists()
    assert box.branches() == ["main"]


def _untracked(box, path):
    (path / "new.txt").write_text("x")


def _edited(box, path):
    (path / ".gitignore").write_text("changed\n")


def _commit(box, path):
    _untracked(box, path)
    box.git(path, "add", ".")
    box.git(path, "commit", "-qm", "work")


def _secret(box, path):
    (path / ".env").write_text("x")


def _notes(box, path):
    (path / "notes").mkdir()
    (path / "notes" / "a.md").write_text("x")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_untracked, "uncommitted changes"),
        (_edited, "uncommitted changes"),
        (_commit, "not in the default branch"),
        (_secret, "ignored files: .env"),
        (_notes, "ignored files: notes"),
    ],
)
def test_work_is_kept(box, change, reason):
    path = box.add("work")
    change(box, path)
    box.age(path)
    assert reason in box.run("--delete").stdout
    assert path.is_dir() and "work" in box.branches()


def test_recent_locked_and_occupied_are_kept(box):
    recent, locked, busy = box.add("recent"), box.add("locked"), box.add("busy")
    box.git(box.repo, "worktree", "lock", str(locked))
    box.age(locked)
    box.age(busy)
    process = subprocess.Popen(["sleep", "60"], cwd=str(busy))
    try:
        output = box.run("--delete").stdout
    finally:
        process.kill()
        process.wait()
    assert f"{recent}: used recently" in output
    assert f"{locked}: locked" in output
    assert f"{busy}: a process runs in it" in output
    assert recent.is_dir() and locked.is_dir() and busy.is_dir()


def test_merged_on_the_remote_only(box):
    path = box.add("remote")
    _commit(box, path)
    box.git(box.repo, "update-ref", "refs/remotes/origin/main", "remote")
    box.git(
        box.repo,
        "symbolic-ref",
        "refs/remotes/origin/HEAD",
        "refs/remotes/origin/main",
    )
    box.age(path)
    assert "removed" in box.run("--delete").stdout


def _hook(box):
    # Copilot CLI starts hooks in the plugin's folder and names the project's.
    return subprocess.run(
        [str(PLUGIN / "hooks" / "clean-worktrees")],
        cwd=str(PLUGIN),
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(box.repo)},
        input="{}",
        stdout=subprocess.PIPE,
        universal_newlines=True,
        check=True,
    ).stdout


def _wait(condition):
    limit = time.time() + 20
    while not condition() and time.time() < limit:
        time.sleep(0.05)
    assert condition()


def test_hook_is_off_until_enabled_then_cleans_and_reports(box):
    done, work = box.add("done"), box.add("work")
    _untracked(box, work)
    box.age(done)
    box.age(work)
    stamp = box.repo / ".git" / "agent-defaults-day"
    report = box.repo / ".git" / "agent-defaults-worktrees"
    assert _hook(box) == "" and not stamp.exists()

    box.git(box.repo, "config", "agentDefaults.cleanWorktrees", "true")
    assert _hook(box) == ""
    _wait(lambda: report.exists() and report.read_text())
    assert not done.exists() and work.is_dir()

    note = json.loads(_hook(box))["hookSpecificOutput"]["additionalContext"]
    assert str(work) in note and "uncommitted changes" in note
    assert _hook(box) == ""  # told once, and no second run on the same day


def test_outside_a_repository(box):
    result = subprocess.run(
        [str(TOOL), str(box.folder)], stderr=subprocess.PIPE, check=False
    )
    assert result.returncode == 1
