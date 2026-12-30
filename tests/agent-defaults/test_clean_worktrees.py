"""Only finished worktrees go, and everything that may be the only copy stays."""

import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "agent-defaults"
TOOL = PLUGIN / "bin" / "clean-worktrees"
DAY = 86400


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

    def add(self, name, folder=None):
        path = self.folder / (folder or name)
        self.git(self.repo, "worktree", "add", "-q", "-b", name, str(path))
        return path

    def record(self, path):
        """Git's own folder for a worktree."""
        return Path(path, self.git(path, "rev-parse", "--absolute-git-dir").strip())

    def age(self, path, days=10.0):
        own, then = self.record(path), time.time() - days * DAY
        for item in [*path.iterdir(), own / "HEAD", own / "logs" / "HEAD", path]:
            os.utime(item, (then, then))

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


def _reasons(result):
    """The kept worktrees by folder name, each with its reason."""
    rows = [line.split(None, 1)[1] for line in result.stdout.splitlines()]
    pairs = [row.split(": ", 1) for row in rows if ": " in row]
    return {Path(path).name: reason for path, reason in pairs}


UNMERGED = "commits that are not in the default branch"


def _detached(box, path):
    box.git(path, "checkout", "-q", "--detach")
    _commit(box, path)


def _unrelated(box, path):
    box.git(path, "checkout", "-q", "--orphan", "unrelated")
    box.git(path, "commit", "-qm", "a history of its own")


def _staged(box, path):
    (path / "new.txt").write_text("x")
    box.git(path, "add", ".")


def _deleted(box, path):
    (path / ".gitignore").unlink()


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_detached, UNMERGED),
        (_unrelated, UNMERGED),
        (_staged, "uncommitted changes"),
        (_deleted, "uncommitted changes"),
    ],
)
def test_less_common_work_is_kept(box, change, reason):
    path = box.add("work")
    change(box, path)
    box.age(path)
    result = box.run("--delete")
    assert (result.returncode, _reasons(result)) == (0, {"work": reason})
    assert path.is_dir() and "work" in box.branches()


@pytest.mark.parametrize(
    ("names", "reason"),
    [
        (["c", "a", "b"], "ignored files: a, b, c"),
        (["d", "c", "b", "a"], "ignored files: a, b, c and 1 more"),
    ],
)
def test_ignored_files_are_named(box, names, reason):
    path = box.add("work")
    (box.repo / ".git" / "info" / "exclude").write_text("/?\n__pycache__/\n")
    for name in names:
        (path / name).write_text("x")
    # A cache deeper in the tree is still only a cache.
    (path / "pkg" / "__pycache__").mkdir(parents=True)
    (path / "pkg" / "__pycache__" / "m.pyc").write_text("x")
    (path / "pkg" / "a.txt").write_text("x")
    box.git(path, "add", "pkg/a.txt")
    box.git(path, "commit", "-qm", "work")
    box.git(box.repo, "merge", "-q", "work")
    box.age(path)
    assert _reasons(box.run("--delete")) == {"work": reason}
    assert path.is_dir()


def test_without_a_known_default_branch_everything_stays(box):
    path = box.add("work")
    box.age(path)
    box.git(box.repo, "branch", "-m", "main", "trunk")
    assert _reasons(box.run("--delete")) == {"work": UNMERGED}
    assert path.is_dir()


def test_a_merge_that_is_not_pushed_counts(box):
    box.git(box.repo, "update-ref", "refs/remotes/origin/trunk", "main")
    box.git(
        box.repo,
        "symbolic-ref",
        "refs/remotes/origin/HEAD",
        "refs/remotes/origin/trunk",
    )
    box.git(box.repo, "branch", "-m", "main", "trunk")
    merged, other = box.add("merged"), box.add("other")
    for path in (merged, other):
        (path / path.name).write_text("x")
        box.git(path, "add", ".")
        box.git(path, "commit", "-qm", path.name)
        box.age(path)
    box.git(box.repo, "merge", "-q", "merged")
    # "main" is an ordinary branch here, because origin's default is another one.
    box.git(box.repo, "branch", "main", "other")
    assert _reasons(box.run("--delete")) == {"other": UNMERGED}
    assert not merged.exists() and other.is_dir()
    assert box.branches() == ["main", "other", "trunk"]


def test_the_main_checkout_and_the_default_branch_are_never_removed(box):
    """Even when the main checkout is on a finished branch and main is in a worktree."""
    box.git(box.repo, "checkout", "-q", "-b", "side")
    linked = box.folder / "linked"
    box.git(box.repo, "worktree", "add", "-q", str(linked), "main")
    detached = box.folder / "detached"
    box.git(box.repo, "worktree", "add", "-q", "--detach", str(detached), "main")
    for path in (box.repo, linked, detached):
        box.age(path)
    result = box.run("--delete")
    assert result.stdout.splitlines() == [f"removed  {detached}", f"removed  {linked}"]
    assert (box.repo / ".gitignore").is_file()
    assert box.branches() == ["main", "side"]


def test_a_folder_name_with_spaces(box):
    # Without its second word, the name would be the one of another folder.
    box.add("short", "two")
    path = box.add("long", "two words")
    box.age(path)
    result = box.run("--delete")
    assert _reasons(result) == {"two": "used recently"}
    assert not path.exists() and (box.folder / "two").is_dir()


@pytest.mark.parametrize(
    ("hours", "options", "stays"),
    [
        (47.5, [], True),
        (48.5, [], False),
        (48.5, ["--idle-hours", "49"], True),
        (2.5, ["--idle-hours", "2"], False),
    ],
)
def test_idle_time(box, hours, options, stays):
    path = box.add("work")
    box.age(path, hours / 24)
    result = box.run("--delete", *options)
    assert path.is_dir() is stays
    assert _reasons(result) == ({"work": "used recently"} if stays else {})


@pytest.mark.parametrize("mark", ["HEAD", "logs/HEAD", "top file", "folder"])
def test_each_sign_of_use_is_enough(box, mark):
    path = box.add("work")
    box.age(path)
    signs = {"top file": path / ".gitignore", "folder": path}
    os.utime(signs.get(mark) or box.record(path) / mark)
    assert _reasons(box.run("--delete")) == {"work": "used recently"}
    assert path.is_dir()


def test_a_process_counts_in_a_subfolder_but_not_in_a_neighbour(box):
    busy, free = box.add("work-2"), box.add("work")
    (busy / "node_modules" / "deep").mkdir(parents=True)
    box.age(busy)
    box.age(free)
    process = subprocess.Popen(["sleep", "60"], cwd=str(busy / "node_modules/deep"))
    try:
        result = box.run("--delete")
    finally:
        process.kill()
        process.wait()
    assert _reasons(result) == {"work-2": "a process runs in it"}
    assert busy.is_dir() and not free.exists()


def load_tool():
    loader = importlib.machinery.SourceFileLoader("clean_worktrees", str(TOOL))
    spec = importlib.util.spec_from_loader("clean_worktrees", loader)
    assert spec
    tool = importlib.util.module_from_spec(spec)
    loader.exec_module(tool)
    return tool


def test_processes_are_found_without_proc(tmp_path, monkeypatch):
    """macOS has no /proc. Nobody may lose the folder of a process there."""
    tool = load_tool()
    lsof = tmp_path / "lsof"
    lsof.write_text(
        "#!/bin/sh\nprintf 'p12\\nfcwd\\nn/work/one\\np7\\nfcwd\\nn/a b\\n'\n"
    )
    lsof.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(tool, "Path", lambda path: tmp_path / "missing")
    assert tool.working_folders() == {"/work/one", "/a b"}


def test_git_has_the_last_word(box):
    """Git refuses to remove a worktree with a submodule, and nothing is forced."""
    module = box.folder / "module"
    box.git(box.folder, "clone", "-q", str(box.repo), str(module))
    allow = ("-c", "protocol.file.allow=always")
    box.git(box.repo, *allow, "submodule", "--quiet", "add", str(module), "sub")
    box.git(box.repo, "commit", "-qm", "submodule")
    path, after = box.add("work"), box.add("zz-after")
    box.git(path, *allow, "submodule", "--quiet", "update", "--init")
    box.age(path)
    box.age(after)
    note = box.folder / "note"
    result = box.run("--delete", "--report", str(note))
    assert _reasons(result)["work"].startswith("could not be checked or removed: ")
    assert f"- {path}: could not be" in note.read_text()
    assert (path / "sub" / ".gitignore").is_file() and "work" in box.branches()
    assert not after.exists()  # one refusal does not stop the others


def test_a_branch_that_cannot_be_deleted_does_not_stop_the_rest(box):
    first, second = box.add("a"), box.add("b")
    box.age(first)
    box.age(second)
    (box.repo / ".git" / "refs" / "heads" / "a.lock").write_text("")
    result = box.run("--delete")
    assert result.returncode == 0
    assert not first.exists() and not second.exists()
    assert box.branches() == ["a", "main"]


@pytest.mark.parametrize(("days", "dropped"), [(6.5, False), (7.5, True)])
def test_the_record_of_a_missing_folder(box, days, dropped):
    path = box.add("gone")
    record, then = box.record(path), time.time() - days * DAY
    shutil.rmtree(str(path))
    for item in record.rglob("*"):
        os.utime(item, (then, then))
    missing = {"gone": "folder is missing, git drops the record after a week"}
    assert _reasons(box.run()) == missing
    assert record.is_dir()  # without --delete nothing changes
    note = box.folder / "note"
    result = box.run("--delete", "--report", str(note))
    assert _reasons(result) == ({} if dropped else missing)
    assert record.is_dir() is not dropped
    assert "gone" in box.branches() and not note.exists()


def test_the_note_lists_only_old_work_that_nobody_uses(box):
    ages = {"edited": 7.5, "secret": 8.5, "unmerged": 30.5, "young": 6.5}
    ages.update({"done": 20, "locked": 20, "busy": 20})
    paths = {name: box.add(name) for name in ages}
    _edited(box, paths["edited"])
    _secret(box, paths["secret"])
    _commit(box, paths["unmerged"])
    for name in ("young", "locked", "busy"):
        _untracked(box, paths[name])
    for name, days in ages.items():
        box.age(paths[name], days)
    box.git(box.repo, "worktree", "lock", str(paths["locked"]))
    note = box.folder / "note"
    process = subprocess.Popen(["sleep", "60"], cwd=str(paths["busy"]))
    try:
        box.run("--delete", "--report", str(note))
        # In use for the caller, however long ago the last change was.
        recent = box.folder / "recent"
        box.run("--idle-hours", "9999", "--report", str(recent))
    finally:
        process.kill()
        process.wait()
    assert note.read_text().splitlines()[1:] == [
        f"- {paths['edited']}: uncommitted changes, idle 7 days",
        f"- {paths['secret']}: ignored files: .env, idle 8 days",
        f"- {paths['unmerged']}: {UNMERGED}, idle 30 days",
    ]
    assert not recent.exists()


@pytest.mark.parametrize(("count", "last"), [(10, None), (11, "- and 1 more")])
def test_a_long_note_is_cut(box, count, last):
    for number in range(count):
        path = box.add(f"w{number:02}")
        _untracked(box, path)
        box.age(path)
    note = box.folder / "note"
    box.run("--report", str(note))
    lines = note.read_text().splitlines()[1:]
    listed = [Path(x[2:].split(": ")[0]).name for x in lines[:10]]
    assert listed == [f"w{number:02}" for number in range(10)]
    assert lines[10:] == ([last] if last else [])


def _hook_itself(folder):
    """The program behind the hook, without the shell script that asks Git first."""
    result = subprocess.run(
        [str(TOOL), "--hook"],
        cwd=str(folder),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_a_repository_can_be_left_out(box):
    assert _hook_itself(box.repo) == ""  # off without any setting
    box.git(box.repo, "config", "--global", "agentDefaults.cleanWorktrees", "true")
    box.git(box.repo, "config", "agentDefaults.cleanWorktrees", "false")
    done = box.add("done")
    box.age(done)
    report = box.repo / ".git" / "agent-defaults-worktrees"
    report.write_text("old note")
    assert _hook_itself(box.repo) == ""
    assert report.read_text() == "old note" and done.is_dir()
    assert not (box.repo / ".git" / "agent-defaults-day").exists()


@pytest.mark.parametrize(("hours", "again"), [(19.5, False), (20.5, True)])
def test_the_hook_cleans_once_a_day(box, hours, again):
    box.git(box.repo, "config", "agentDefaults.cleanWorktrees", "true")
    # A session in a worktree cleans the whole repository, with one stamp for all.
    session, done = box.add("session"), box.add("done")
    box.age(done)
    stamp = box.repo / ".git" / "agent-defaults-day"
    stamp.touch()
    then = time.time() - hours * 3600
    os.utime(stamp, (then, then))
    report = box.repo / ".git" / "agent-defaults-worktrees"
    report.write_text("from yesterday")
    note = json.loads(_hook_itself(session))["hookSpecificOutput"]
    assert note["additionalContext"] == "from yesterday"
    assert not report.exists()
    # The stamp is written before the cleaning starts, so its age tells at once.
    assert (time.time() - stamp.stat().st_mtime < 60) is again
    if again:
        _wait(lambda: box.branches() == ["main", "session"])
    assert done.exists() is not again and session.is_dir()


def test_what_the_command_prints(box):
    done, work = box.add("done"), box.add("work")
    _untracked(box, work)
    box.age(done)
    box.age(work)
    kept = f"kept      {work}: uncommitted changes"
    hint = "Nothing was removed. Add --delete to remove the finished ones."
    result = box.run()
    assert result.stdout.splitlines() == [f"finished  {done}", kept, hint]
    assert result.returncode == 0 and done.is_dir()
    assert box.run("--delete").stdout.splitlines() == [f"removed  {done}", kept]
    assert box.run().stdout.splitlines() == [kept]


def test_one_wrong_folder_does_not_hide_the_next(box):
    done = box.add("done")
    box.age(done)
    result = box.run("--delete", str(box.folder))
    assert result.returncode == 1
    assert result.stderr.startswith(f"{box.folder}: fatal: not a git repository")
    assert result.stdout == f"removed  {done}\n" and not done.exists()


# Work that git itself does not show by default


def _hidden_by_a_setting(box, path):
    box.git(box.repo, "config", "status.showUntrackedFiles", "no")
    _untracked(box, path)


def _in_a_rebase(box, path):
    _commit(box, path)
    (path / "new.txt").write_text("not committed")
    editor = box.folder / "editor"
    editor.write_text('#!/bin/sh\necho break > "$1"\n')
    editor.chmod(0o755)
    setting = f"sequence.editor={editor}"
    box.git(path, "-c", setting, "rebase", "-q", "-i", "--autostash", "main")
    assert not box.git(path, "status", "--porcelain")


def _in_a_bisect(box, path):
    box.git(path, "bisect", "start")


def _skipped(box, path):
    box.git(path, "update-index", "--skip-worktree", ".gitignore")
    _edited(box, path)


def _assumed_unchanged(box, path):
    box.git(path, "update-index", "--assume-unchanged", ".gitignore")
    _edited(box, path)


def _secret_in_a_cache_name(box, path):
    (path / "target").mkdir()
    (path / "target" / ".env").write_text("x")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_hidden_by_a_setting, "uncommitted changes"),
        (_in_a_rebase, "an unfinished rebase, merge or bisect"),
        (_in_a_bisect, "an unfinished rebase, merge or bisect"),
        (_skipped, "files whose changes git was told to overlook"),
        (_assumed_unchanged, "files whose changes git was told to overlook"),
        (_secret_in_a_cache_name, "ignored files: target"),
    ],
)
def test_work_that_git_does_not_show_is_kept(box, change, reason):
    path = box.add("work")
    change(box, path)
    box.age(path)
    assert _reasons(box.run("--delete")) == {"work": reason}
    assert path.is_dir()


def test_caches_that_mark_themselves_still_go(box):
    path = box.add("work")
    (path / ".gitignore").write_text("*.pyc\n")
    box.git(path, "commit", "-qam", "ignore less")
    box.git(box.repo, "merge", "-q", "work")
    for name, file in ((".venv", ".gitignore"), ("__pycache__", "a.pyc")):
        (path / name).mkdir()
        (path / name / file).write_text("*\n")
    (path / ".venv" / "python").write_text("x")
    box.age(path)
    assert _reasons(box.run("--delete")) == {}
    assert not path.exists()


def test_files_left_out_by_a_sparse_checkout_hide_nothing(box):
    (box.repo / "big").mkdir()
    (box.repo / "big" / "file").write_text("x")
    box.git(box.repo, "add", ".")
    box.git(box.repo, "commit", "-qm", "big")
    path = box.add("sparse")
    box.git(path, "sparse-checkout", "set", "--no-cone", "/.gitignore")
    assert not (path / "big").exists()
    box.age(path)
    assert _reasons(box.run("--delete")) == {}
    assert not path.exists()


def test_a_default_branch_with_a_slash(box):
    box.git(box.repo, "branch", "team/main")
    box.git(box.repo, "update-ref", "refs/remotes/origin/team/main", "main")
    box.git(
        box.repo,
        "symbolic-ref",
        "refs/remotes/origin/HEAD",
        "refs/remotes/origin/team/main",
    )
    path = box.add("work")
    _commit(box, path)
    box.git(box.repo, "merge", "-q", "work")
    box.age(path)
    reason = "commits that are not in the default branch"
    assert _reasons(box.run("--delete")) == {"work": reason}
    box.git(box.repo, "branch", "-f", "team/main", "main")
    assert _reasons(box.run("--delete")) == {}
    assert not path.exists()


def test_starting_in_a_worktree_that_goes(box):
    first, second = box.add("a"), box.add("b")
    box.age(first)
    box.age(second)
    result = subprocess.run(
        [str(TOOL), "--delete", str(first)],
        cwd=str(box.folder),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not first.exists() and not second.exists()
    assert box.branches() == ["main"]


@pytest.mark.parametrize("script", [None, "exit 1"])
def test_nothing_goes_if_processes_cannot_be_seen(tmp_path, monkeypatch, script):
    tool = load_tool()
    monkeypatch.setattr(tool, "Path", lambda *_: tmp_path / "no-proc")
    monkeypatch.setenv("PATH", str(tmp_path))
    if script:
        (tmp_path / "lsof").write_text(f"#!/bin/sh\n{script}\n")
        (tmp_path / "lsof").chmod(0o755)
    with pytest.raises(RuntimeError, match="which folders are in use"):
        tool.working_folders()


# Branches without a worktree


def _move(box, name, days, start="main"):
    """Create a branch that last moved some days ago."""
    then = f"@{int(time.time() - days * DAY)} +0000"
    subprocess.run(
        ["git", "-C", str(box.repo), "branch", name, start],
        env={**os.environ, "GIT_COMMITTER_DATE": then},
        check=True,
    )


def test_only_merged_and_idle_branches_go(box):
    path = box.add("work")
    _commit(box, path)
    _move(box, "team/old", 2.1)
    _move(box, "recent", 1.9)
    _move(box, "unmerged", 9, "work")
    hint = "Nothing was removed. Add --delete to remove the finished ones."
    kept = f"kept      {path}: used recently"
    shown = box.run().stdout.splitlines()
    assert shown == ["finished  branch team/old", kept, hint]
    assert "team/old" in box.branches()
    output = box.run("--delete").stdout.splitlines()
    assert output == ["removed  branch team/old", kept]
    assert box.branches() == ["main", "recent", "unmerged", "work"]


def test_a_checked_out_branch_stays(box):
    _move(box, "here", 9)
    _move(box, "linked", 9)
    box.git(box.repo, "symbolic-ref", "HEAD", "refs/heads/here")
    path = box.folder / "linked"
    box.git(box.repo, "worktree", "add", "-q", str(path), "linked")
    assert _reasons(box.run("--delete")) == {"linked": "used recently"}
    assert box.branches() == ["here", "linked", "main"]


@pytest.mark.parametrize(("days", "stays"), [(1.9, True), (2.1, False)])
def test_without_a_reflog_the_commit_date_counts(box, days, stays):
    then = f"@{int(time.time() - days * DAY)} +0000"
    subprocess.run(
        ["git", "-C", str(box.repo), "commit", "-q", "--amend", "--no-edit"],
        env={**os.environ, "GIT_COMMITTER_DATE": then},
        check=True,
    )
    box.git(box.repo, "branch", "old")
    (box.repo / ".git" / "logs" / "refs" / "heads" / "old").unlink()
    box.run("--delete")
    assert ("old" in box.branches()) is stays


def test_a_locked_branch_is_named_and_the_rest_goes(box):
    _move(box, "a", 9)
    _move(box, "b", 9)
    (box.repo / ".git" / "refs" / "heads" / "a.lock").write_text("")
    note = box.folder / "note"
    result = box.run("--delete", "--report", str(note))
    assert result.returncode == 0
    assert "kept      branch a: could not be removed: " in result.stdout
    assert "removed  branch b" in result.stdout
    assert box.branches() == ["a", "main"] and not note.exists()


def test_a_branch_that_a_bisect_returns_to_stays(box):
    _move(box, "side", 9)
    box.git(box.repo, "checkout", "-q", "side")
    box.git(box.repo, "bisect", "start")
    box.git(box.repo, "checkout", "-q", "--detach")
    # Only the switch above is recent, not the branch.
    assert "kept      branch side: could not be removed: " in box.run("--delete").stdout
    box.git(box.repo, "bisect", "reset")
    assert box.git(box.repo, "branch", "--show-current").strip() == "side"


@pytest.mark.parametrize("change", ["checked out", "moved"])
def test_a_branch_taken_into_use_meanwhile_stays(box, monkeypatch, change):
    _move(box, "side", 9)
    commit = box.git(box.repo, "rev-parse", "side").strip()
    box.git(box.repo, "checkout", "-q", "side")
    if change == "moved":
        box.git(box.repo, "commit", "-q", "--allow-empty", "-m", "more")
        box.git(box.repo, "checkout", "-q", "main")
    tool = load_tool()
    found = [("refs/heads/side", commit)]
    monkeypatch.setattr(tool, "finished_branches", lambda *_: found)
    removed, kept = tool.clean(box.repo, True, 48)
    assert removed == [] and [row["path"] for row in kept] == ["branch side"]
    assert "side" in box.branches()


def test_a_branch_goes_with_its_settings(box):
    path = box.add("linked")
    box.age(path)
    _move(box, "loose", 9)
    for name in ("linked", "loose"):
        box.git(box.repo, "config", f"branch.{name}.remote", "origin")
    box.run("--delete")
    assert box.branches() == ["main"]
    assert "[branch " not in (box.repo / ".git" / "config").read_text()
