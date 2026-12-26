"""The rules of run_parts.py, called directly: what an item says, what a change selects, and what counts as a pass.

test_runner.py and test_changed.py try the commands as a person starts them.
"""

import importlib.util
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "devtools-kit/kit/lib/run_parts.py"


@pytest.fixture
def parts(repo, monkeypatch):
    """The runner, working on the repository of the fixture inside this process."""
    spec = importlib.util.spec_from_file_location("kit_run_parts", SOURCE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", repo.root)
    monkeypatch.setattr(module, "DEVTOOLS", repo.root / "devtools")
    monkeypatch.setattr(module, "LIB", repo.root / "devtools/lib")
    # Git and the items must see the repository's environment, not that of this test run.
    for name in set(os.environ) - set(repo.env):
        monkeypatch.delenv(name)
    for name, value in repo.env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(module.signal, "signal", lambda *_: None)
    (repo.root / "devtools/validate.d/05-devtools").unlink()
    return module


@pytest.fixture
def validate(parts, repo, capsys, monkeypatch):
    runs = []

    def run(*words):
        # A log is named by second and process, and here all runs are one process.
        runs.append(words)
        state = repo.root.parent / f"state-{len(runs)}"
        monkeypatch.setenv("DEVTOOLS_STATE", str(state))
        try:
            status = parts.main("validate", list(words))
        except SystemExit as end:
            status = end.code
        return status, capsys.readouterr().out

    return run


def passed(out):
    lines = [line.split() for line in out.splitlines()]
    return [line[1] for line in lines if line[:1] == ["ok"]]


# ---------------------------------------------------------------- what an item says


@pytest.mark.parametrize(
    "text",
    [
        "#!/bin/sh\n# Check it.\n# inputs: a/ b.txt\n# inputs: c\n# time limit: 2m\n\n# after: x\n",
        '#!/usr/bin/env python3\n"""Check it.\n\ninputs: a/ b.txt\ninputs: c\ntime limit: 2m\n"""\nimport x\n# after: x\n',
        "#!/usr/bin/env node\n// Check it.\n// inputs: a/ b.txt\n// inputs: c\n// time limit: 2m\ncode()\n// after: x\n",
        '#!/usr/bin/env python3\n"""Check it."""\n# inputs: a/ b.txt\n# inputs: c\n# time limit: 2m\nimport x\n# after: x\n',
    ],
    ids=["shell", "python", "node", "one line"],
)
def test_the_lines_of_an_item(parts, repo, text):
    item = parts.Item(repo.write("devtools/validate.d/10-x", text, 0o755))
    assert item.about == "Check it."
    assert item.inputs == ["a/", "b.txt", "c"]
    assert item.seconds() == 120
    # Below the first comment is code.
    assert item.after == [] and not item.together


def test_time_limits(parts, repo):
    def seconds(**lines):
        return parts.Item(repo.item("10-x", **lines)).seconds()

    assert seconds() == 600
    limits = {"45": 45, "45s": 45, "20m": 1200, "2h": 7200}
    assert {text: seconds(time_limit=text) for text in limits} == limits
    for wrong in ("soon", "1d", "-5", "1.5m"):
        with pytest.raises(SystemExit) as end:
            seconds(time_limit=wrong)
        assert end.value.code == 1


def test_only_numbered_programs_are_items(parts, repo):
    repo.item("10-one")
    for name in ("10-one~", "11-old.bak", "12-old.orig", ".13-x.swp", "README", "1-x"):
        repo.write(f"devtools/validate.d/{name}")
    (repo.root / "devtools/validate.d/14-folder").mkdir()
    assert [item.name for item in parts.load_items("validate")] == ["10-one"]


@pytest.mark.parametrize(
    "name, pattern, hit",
    [
        ("src/a/b.py", "src/", True),
        ("src2/a.py", "src/", False),
        ("a/src/b.py", "src/", False),
        ("a/skills/x/b.md", "*/skills/", True),
        ("skills/x/b.md", "*/skills/", False),
        ("a/b.toml", "*.toml", True),
        ("a/b.toml.txt", "*.toml", False),
        ("Makefile", "Makefile", True),
        ("a/Makefile", "Makefile", False),
        ("README.md", "readme.md", False),
        ("a[1].md", "a[1].md", True),
    ],
)
def test_patterns(parts, name, pattern, hit):
    assert parts.matches(name, [pattern]) is hit
    assert parts.matches(name, ["other", pattern]) is hit
    assert not parts.matches(name, [])


def test_groups_of_patterns_can_hold_groups(parts, repo):
    repo.write(
        "devtools/lib/inputs.txt",
        "# @no: x/\nshared: pins.txt # a comment\n@a: a/ @b\n@b: b/\n@b: c/\n",
    )
    config = parts.settings()
    assert parts.expand(["@a", "d/"], config) == ["a/", "b/", "c/", "d/"]
    assert config["shared"] == ["pins.txt"] and "@no" not in config
    (repo.root / "devtools/lib/inputs.txt").unlink()
    assert parts.settings()["unchecked"] == []


# ---------------------------------------------------------------- what a change selects


def on_a_branch(repo):
    repo.item("10-src", inputs="src/")
    repo.item("20-docs", inputs="docs/")
    for name in ("src/a.py", "docs/a.md", "docs/b.md"):
        repo.write(name)
    repo.commit()
    repo.git("switch", "-q", "-c", "work")


def test_a_deleted_file_counts(repo, validate):
    on_a_branch(repo)
    (repo.root / "src/a.py").unlink()
    assert passed(validate("--changed")[1]) == ["10-src"]
    repo.commit()
    assert passed(validate("--changed")[1]) == ["10-src"]


def test_a_file_that_moved_counts_in_both_places(repo, validate):
    on_a_branch(repo)
    repo.write("src/long.py", "".join(f"line {n}\n" for n in range(50)))
    repo.commit()
    repo.git("branch", "-f", "main")
    repo.git("mv", "src/long.py", "docs/long.md")
    assert passed(validate("--changed")[1]) == ["10-src", "20-docs"]


def test_names_with_spaces_and_other_letters(repo, validate):
    on_a_branch(repo)
    repo.item("10-src", 'cat "$DEVTOOLS_CHANGED" >"$PWD/../seen"', inputs="src/")
    repo.commit()
    repo.git("branch", "-f", "main")
    names = ["src/b c.py", "src/d\u00e4.py", 'src/e"f.py']
    for name in names:
        repo.write(name)
    assert passed(validate("--changed")[1]) == ["10-src"]
    seen = (repo.root.parent / "seen").read_text(encoding="utf-8")
    assert seen.splitlines() == sorted(names)


def test_a_changed_item_runs_itself(repo, validate):
    on_a_branch(repo)
    repo.item("20-docs", "exit 3", inputs="docs/")
    status, out = validate("--changed")
    assert status == 1 and "FAIL  20-docs (exit 3" in out
    assert "not affected: 10-src" in out


def test_a_deleted_item_runs_everything(repo, validate):
    on_a_branch(repo)
    (repo.root / "devtools/validate.d/20-docs").unlink()
    status, out = validate("--changed")
    assert "everything runs: no item names devtools/validate.d/20-docs" in out
    assert (status, passed(out)) == (0, ["10-src"])


def test_a_detached_head_is_compared_with_main(repo, validate):
    on_a_branch(repo)
    repo.write("src/a.py", "y\n")
    repo.commit()
    repo.git("switch", "-q", "--detach")
    status, out = validate("--changed")
    assert "the merge base with main" in out and passed(out) == ["10-src"]


def test_a_clone_without_a_local_main_uses_the_remote_one(repo, validate):
    on_a_branch(repo)
    origin = repo.root.parent / "origin"
    repo.git("init", "-q", "--bare", str(origin))
    repo.git("remote", "add", "origin", str(origin))
    repo.git("push", "-q", "origin", "main")
    repo.git("branch", "-q", "-D", "main")
    repo.write("docs/a.md", "y\n")
    status, out = validate("--changed")
    assert "the merge base with origin/main" in out and passed(out) == ["20-docs"]


def test_the_default_branch_can_have_another_name(repo, validate):
    on_a_branch(repo)
    repo.git("branch", "-m", "main", "trunk")
    repo.write("docs/a.md", "y\n")
    status, out = validate("--changed")
    assert "the merge base with trunk" in out and passed(out) == ["20-docs"]
    repo.git("branch", "-m", "trunk", "strange")
    status, out = validate("--changed")
    # Nothing to compare with must never mean that nothing is checked.
    assert "everything runs" in out and passed(out) == ["10-src", "20-docs"]


def test_a_folder_inside_another_repository_runs_everything(repo, validate):
    repo.item("10-src", inputs="src/")
    repo.write("src/a.py")
    subprocess.run(
        ["git", "init", "-q", str(repo.root.parent)], env=repo.env, check=True
    )
    status, out = validate("--changed")
    assert "everything runs" in out and passed(out) == ["10-src"]


def test_only_a_partial_run_tells_items_what_changed(repo, validate, monkeypatch):
    monkeypatch.setenv("DEVTOOLS_CHANGED", "of-an-outer-run")
    body = 'echo "${DEVTOOLS_CHANGED:-all}" >>"$PWD/../told"'
    repo.item("10-src", body, inputs="src/")
    repo.write("src/a.py")
    repo.commit()
    repo.git("switch", "-q", "-c", "work")
    validate()
    validate("--only", "src")
    repo.write("strange")
    validate("--changed")  # nobody reads that file, so everything runs in full
    (repo.root / "strange").unlink()
    repo.write("src/a.py", "y\n")
    validate("--changed")
    *full, part = (repo.root.parent / "told").read_text().splitlines()
    assert full == ["all"] * 3 and part.endswith("10-src.changed")


# ---------------------------------------------------------------- what counts as a pass


@pytest.mark.parametrize(
    "body, shown",
    [
        ("exit 1", "exit 1"),
        ("exit 77", "it cannot run here"),
        ("exit 124", "exit 124"),
        ("kill -KILL $$", "exit 137"),
        ("kill -SEGV $$", "exit 139"),
    ],
)
def test_every_other_end_is_a_failure(repo, validate, body, shown):
    repo.item("10-bad", body)
    repo.item("20-good")
    status, out = validate()
    assert status == 1
    assert f"FAIL  10-bad ({shown}" in out and passed(out) == ["20-good"]
    assert "FAILED, 1 of 2" in out and "validate: ok" not in out


def test_an_item_that_cannot_start_is_a_failure(repo, validate):
    text = "#!/no/such/interpreter\n# Check.\n"
    repo.write("devtools/validate.d/10-bad", text, 0o755)
    status, out = validate()
    assert status == 1 and "could not be started" in out


def test_a_wrong_time_limit_ends_the_run_before_any_item(repo, validate):
    repo.item("10-first", "touch started")
    repo.item("20-wrong", "touch started", time_limit="soon")
    assert validate()[0] not in (0, None)
    assert not (repo.root / "started").exists()


def test_an_item_waits_for_a_neighbour_that_it_needs(repo, validate):
    repo.item("10-build", "sleep 0.3; exit 1", side_by_side="yes")
    repo.item("20-other", "true", side_by_side="yes")
    repo.item("30-use", "touch used", side_by_side="yes", after="10-build")
    status, out = validate()
    assert status == 1 and passed(out) == ["20-other"]
    assert "not run  30-use, because 10-build failed" in out
    assert not (repo.root / "used").exists()


def test_an_item_that_ignores_its_time_limit_is_killed(repo, validate):
    pid = repo.root.parent / "pid"
    body = f"trap '' TERM; echo $$ >{pid}; while :; do sleep 0.1; done"
    repo.item("10-slow", body, time_limit="1s")
    status, out = validate()
    assert status == 1 and "FAIL  10-slow (exit 124" in out
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


def test_what_a_passed_item_leaves_behind_is_stopped(repo, validate):
    pid = repo.root.parent / "pid"
    repo.item("10-one", f"sleep 60 & echo $! >{pid}")
    assert validate()[0] == 0
    end = time.monotonic() + 10
    while time.monotonic() < end:
        # The end of a process that nobody waits for can show with a delay.
        listed = subprocess.run(
            ["ps", "-o", "stat=", "-p", pid.read_text().strip()],
            stdout=subprocess.PIPE,
            text=True,
            check=False,
        ).stdout.strip()
        if not listed or listed.startswith("Z"):
            return
        time.sleep(0.05)
    os.kill(int(pid.read_text()), signal.SIGKILL)
    pytest.fail("the item's process still runs")


def test_arguments_reach_the_items(repo, validate):
    repo.item("10-one", '[ "$*" = "--fast a b" ]')
    assert validate("--", "--fast", "a b")[0] == 0
    assert validate()[0] == 1


def test_fail_fast_starts_nothing_after_a_failure(repo, validate, monkeypatch):
    monkeypatch.setenv("DEVTOOLS_JOBS", "1")
    repo.item("10-bad", "exit 1", side_by_side="yes")
    repo.item("20-next", "touch ran", side_by_side="yes")
    repo.item("30-later", "touch ran")
    status, out = validate("--fail-fast")
    assert status == 1 and "2 not started" in out
    assert not (repo.root / "ran").exists()


def test_allowed_skips(parts, repo):
    repo.write(
        "devtools/lib/allowed-skips.txt",
        "# 10-no: a comment\n10-any: here: too\nsmoke/20-other: x\nvalidate/30-own: y\n",
    )
    assert parts.allowed_skips("validate") == {"10-any": "here: too", "30-own": "y"}


def test_timings_hold_only_passed_items_and_tell_full_runs_apart(parts, repo, validate):
    on_a_branch(repo)
    repo.item("20-docs", "exit 1", inputs="docs/")
    validate()
    repo.write("src/a.py", "y\n")
    repo.item("20-docs", inputs="docs/")
    repo.commit()
    repo.git("branch", "-f", "main")
    repo.write("src/a.py", "z\n")
    validate("--changed")
    files = sorted(repo.root.parent.glob("state-*/*/validate/timings.jsonl"))
    rows = [
        json.loads(line) for path in files for line in path.read_text().splitlines()
    ]
    # A run on a few files says nothing about how long the item takes.
    assert [(row["item"], row["selected"]) for row in rows] == [
        ("10-src", False),
        ("10-src", True),
    ]


@pytest.mark.parametrize("wish, jobs", [("3", 3), ("1", 1)])
def test_the_number_of_jobs_can_be_set(parts, monkeypatch, wish, jobs):
    monkeypatch.setenv("DEVTOOLS_JOBS", wish)
    assert parts.side_by_side() == jobs
    for wrong in ("0", "many", "-1", ""):
        monkeypatch.setenv("DEVTOOLS_JOBS", wrong)
        assert 1 <= parts.side_by_side() <= 4


def test_an_old_log_does_not_count_as_live(parts, tmp_path):
    def folder(name, age=0):
        path = tmp_path / name
        path.mkdir()
        os.utime(path, (time.time() - age, time.time() - age))
        return path

    own = os.getpid()
    assert parts.is_live(folder(f"20260101-000000-{own}"))
    # By now the number can belong to another program.
    assert not parts.is_live(folder(f"20260102-000000-{own}", 2 * 86400))
    assert not parts.is_live(folder(f"20260101-000000-{2**22 + 1}"))
    assert not parts.is_live(tmp_path / f"20260103-000000-{own}")


def test_two_checkouts_with_one_name_have_their_own_logs(parts, monkeypatch, tmp_path):
    folders = set()
    for parent in ("one", "two"):
        monkeypatch.setattr(parts, "ROOT", tmp_path / parent / "repo")
        folders.add(parts.state_folder("validate"))
    assert len(folders) == 2


def test_only_an_item_of_the_same_checkout_may_pass_the_lock(
    parts, monkeypatch, tmp_path
):
    monkeypatch.setenv("DEVTOOLS_RUN", str(parts.ROOT))
    assert parts.take_turn("validate", tmp_path) is None
    # A run of one checkout can start validate in another one, which has its own lock.
    monkeypatch.setenv("DEVTOOLS_RUN", str(tmp_path / "other"))
    with parts.take_turn("validate", tmp_path) as held:
        with open(tmp_path / "lock") as second, pytest.raises(OSError):
            parts.fcntl.flock(second, parts.fcntl.LOCK_EX | parts.fcntl.LOCK_NB)
        assert held is not None
    with open(tmp_path / "lock") as second:
        parts.fcntl.flock(second, parts.fcntl.LOCK_EX | parts.fcntl.LOCK_NB)


# ---------------------------------------------------------------- wrong use and odd machines


def test_a_command_without_items_fails(parts, repo, validate, capsys):
    items = repo.root / "devtools/validate.d"
    with pytest.raises(SystemExit) as end:
        parts.load_items("validate")
    assert end.value.code == 1 and "no items named NN-name" in capsys.readouterr().err
    items.rmdir()
    with pytest.raises(SystemExit) as end:
        parts.load_items("validate")
    assert end.value.code == 1 and "is missing" in capsys.readouterr().err


def test_folders_and_hidden_files_are_no_items(parts, repo):
    repo.item("10-a")
    (repo.root / "devtools/validate.d/20-folder").mkdir()
    repo.item(".30-hidden")
    assert [item.name for item in parts.load_items("validate")] == ["10-a"]


def test_without_a_folder_for_logs_it_says_what_to_set(
    parts, monkeypatch, tmp_path, capsys
):
    blocked = tmp_path / "file"
    blocked.write_text("")
    monkeypatch.setenv("DEVTOOLS_STATE", str(blocked))
    monkeypatch.setenv("XDG_STATE_HOME", str(blocked))
    monkeypatch.setenv("HOME", str(blocked))
    monkeypatch.setattr(parts.tempfile, "gettempdir", lambda: str(blocked))
    with pytest.raises(SystemExit):
        parts.state_folder("validate")
    assert "set DEVTOOLS_STATE" in capsys.readouterr().err


def test_a_log_whose_owner_is_unknown_counts_as_live(parts, tmp_path, monkeypatch):
    run = tmp_path / "20260101-000000-nobody"
    run.mkdir()
    assert parts.is_live(run)


def test_the_number_of_jobs_without_a_view_of_the_memory(parts, monkeypatch):
    def unreadable(*_args, **_options):
        raise OSError

    monkeypatch.delenv("DEVTOOLS_JOBS", raising=False)
    monkeypatch.setattr(parts.os, "cpu_count", lambda: 6)
    monkeypatch.setattr(parts.Path, "read_text", unreadable)
    assert parts.side_by_side() == 3


def test_steps_have_their_own_help(repo):
    text = '#!/usr/bin/env bash\n# Ship it.\n# kind: steps\nexec devtools/lib/run_parts.py ship "$@"\n'
    repo.write("devtools/ship", text, 0o755)
    repo.write("devtools/ship.d/10-pack", "#!/bin/sh\n# Pack.\n", 0o755)
    shown = repo.run("devtools/lib/run_parts.py", "ship", "--help").stdout
    assert "--from ITEM" in shown and "--changed" not in shown
    repo.write("devtools/ship", text.replace("steps", "jumps"), 0o755)
    result = repo.run("devtools/lib/run_parts.py", "ship")
    assert result.returncode == 1 and "kind must be checks or steps" in result.stderr


def test_the_runner_alone_says_how_to_call_it(repo):
    result = repo.run("devtools/lib/run_parts.py")
    assert result.returncode == 2 and "call devtools/COMMAND instead" in result.stderr


def test_timings_take_one_item(repo):
    repo.item("10-a")
    result = repo.validate("--timings", "a", "b")
    assert result.returncode == 2 and "at most one item" in result.stderr
