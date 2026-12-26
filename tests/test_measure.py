"""devtools/lib/measure.py and mutate.py, tried on a small repository of its own."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "devtools/lib"))
import measure  # noqa: E402
import mutate  # noqa: E402

SIZES = """\
def size(count):
    if count > 9:
        return "many"
    return "few"


def unused():
    return 1
"""
TEST = """\
import sys

sys.path.insert(0, "tool")
import sizes


def test_size():
    assert sizes.size(20) == "many"
    assert sizes.size(9) == "few"
"""
LIMITS = """\
changed = 90
unmeasured = []

[floors]
tool = 50
"""


def git(root: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    who = ["-c", "user.name=Example", "-c", "user.email=dev@example.com"]
    subprocess.run(["git", *who, *args], cwd=root, env=env, check=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository with one plugin, whose only file has a line that no test runs."""
    for name, text in {
        "tool/sizes.py": SIZES,
        "tests/tool/test_sizes.py": TEST,
        measure.LIMITS: LIMITS,
        "devtools/lib/shared-helpers.txt": "",
        "devtools/lib/kit.json": '{"files": {}}',
    }.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    shutil.copy2(ROOT / "devtools/lib/coveragerc", tmp_path / "devtools/lib")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "start")
    monkeypatch.setattr(measure, "ROOT", tmp_path)
    monkeypatch.setattr(measure, "LIB", tmp_path / "devtools/lib")
    monkeypatch.setattr(mutate, "ROOT", tmp_path)
    monkeypatch.setattr(measure, "workers", lambda: 1)
    monkeypatch.setattr(measure, "product", lambda: ["tool/sizes.py"])
    monkeypatch.setattr(measure, "plugin_folders", lambda: ["tool"])
    monkeypatch.setattr(measure, "wanted_parts", lambda _folders: {"tool"})
    monkeypatch.setenv("DEVTOOLS_BASE", "HEAD")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_check_passes_above_the_floor_and_names_open_lines(repo, capfd):
    assert measure.main(["check"]) == 0
    assert "note: the floor of tool" in capfd.readouterr().out
    assert measure.main(["gaps", "tool"]) == 0
    assert "tool/sizes.py  8" in capfd.readouterr().out
    assert measure.main(["gaps", "nothing"]) == 2
    assert measure.main([]) == 2


def test_check_refuses_changed_lines_without_a_test(repo, capfd):
    (repo / "tool/sizes.py").write_text(SIZES + "\n\ndef new():\n    return 2\n")
    assert measure.main(["check"]) == 1
    assert "tool/sizes.py: 12" in capfd.readouterr().err


def test_check_refuses_a_lower_share_and_a_lowered_floor(repo, capfd):
    limits = repo / measure.LIMITS
    limits.write_text(LIMITS.replace("50", "99"))
    assert measure.main(["check"]) == 1
    assert "below its floor of 99%" in capfd.readouterr().err
    limits.write_text(LIMITS.replace("50", "40").replace("90", "10"))
    assert measure.main(["check"]) == 1
    errors = capfd.readouterr().err
    assert "its floor went down from 50% to 40%" in errors
    assert "went down from 90%" in errors
    limits.write_text(LIMITS.replace("tool = 50", ""))
    assert measure.main(["check"]) == 1
    assert "tool has no floor" in capfd.readouterr().err


def test_a_part_exactly_at_its_floor_passes(repo, capfd):
    limits = repo / measure.LIMITS
    assert measure.main(["gaps", "tool"]) == 0
    together = capfd.readouterr().out.rsplit("together: ", 1)[1].split("%")[0]
    limits.write_text(LIMITS.replace("tool = 50", f"tool = {together}"))
    assert measure.main(["check"]) == 0
    assert f"tool: {together}% (floor {together}%)" in capfd.readouterr().out


def test_check_names_files_that_no_test_runs(repo, monkeypatch, capfd):
    names = ["tool/sizes.py", "tool/other.py"]
    monkeypatch.setattr(measure, "product", lambda: names)
    (repo / "tool/other.py").write_text("VALUE = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "other")
    # coverage lists the file with nothing run, or not at all without a .py name.
    (repo / "tool/other.py").rename(repo / "tool/other")
    names[1] = "tool/other"
    assert measure.main(["check"]) == 1
    assert "tool/other: no test runs it" in capfd.readouterr().err
    limits = LIMITS.replace("[]", '["tool/other", "tool/gone"]')
    (repo / measure.LIMITS).write_text(limits)
    assert measure.main(["check"]) == 1
    errors = capfd.readouterr().err
    assert "tool/gone is measured now or gone" in errors
    assert "tool/other" not in errors


def test_check_fails_when_a_test_fails(repo, capfd):
    (repo / "tests/tool/test_sizes.py").write_text("def test_no():\n    assert 0\n")
    assert measure.main(["check"]) == 1
    assert "1 failed" in capfd.readouterr().out
    assert measure.main(["gaps"]) == 1


def test_check_names_a_missing_program_only_for_the_part_that_needs_it(
    repo, monkeypatch, capfd
):
    monkeypatch.setattr(measure, "PROGRAMS", {"other": ("no-such-program",)})
    assert measure.main(["check"]) == 0
    monkeypatch.setattr(measure, "PROGRAMS", {"tool": ("no-such-program",)})
    assert measure.main(["check"]) == 1
    assert "tests of tool need no-such-program" in capfd.readouterr().err


def test_check_of_a_plugin_without_tests_runs_nothing(repo, capfd):
    (repo / "tests/tool/test_sizes.py").unlink()
    assert measure.main(["check"]) == measure.NOTHING
    assert "no pytest tests" in capfd.readouterr().out


def test_a_part_that_was_not_tested_in_full_has_no_floor_to_reach(
    repo, monkeypatch, capfd
):
    # One of two parts ran, so only the changed lines can be judged.
    names = ["tool/sizes.py", "other/more.py"]
    (repo / "other").mkdir()
    (repo / "other/more.py").write_text("VALUE = 1\n")
    (repo / measure.LIMITS).write_text(LIMITS.replace("50", "99"))
    monkeypatch.setattr(measure, "product", lambda: names)
    monkeypatch.setattr(measure, "plugin_folders", lambda: ["tool", "other"])
    (repo / "tool/sizes.py").write_text(SIZES.replace("many", "lots"))
    (repo / "tests/tool/test_sizes.py").write_text(TEST.replace("many", "lots"))
    assert measure.main(["check"]) == 0
    printed = capfd.readouterr()
    assert "changed lines: 100.0% of 1" in printed.out and "floor" not in printed.out
    # A changed file that no test runs is no line less to count.
    (repo / "tool/hidden").write_text("VALUE = 1\n")
    names.append("tool/hidden")
    assert measure.main(["check"]) == 1
    assert "tool/hidden: no test runs this changed file" in capfd.readouterr().err


def test_the_share_of_changed_lines_must_reach_the_limit(repo, capfd):
    lines = "".join(f"        a{n} = {n}\n" for n in range(8))
    new = f"\n\ndef new(some):\n    if some:\n{lines}        return 1\n    return 2\n"
    (repo / "tool/sizes.py").write_text(SIZES + new)
    (repo / "tests/tool/test_sizes.py").write_text(
        TEST + "\n\ndef test_new():\n    assert sizes.new(True) == 1\n"
    )
    # 11 of 12 changed lines run.
    limits = repo / measure.LIMITS
    limits.write_text(LIMITS.replace("90", "91"))
    assert measure.main(["check"]) == 0
    assert "changed lines: 91.7% of 12" in capfd.readouterr().out
    limits.write_text(LIMITS.replace("90", "92"))
    assert measure.main(["check"]) == 1
    assert "tool/sizes.py: 22" in capfd.readouterr().err


def test_changed_lines(repo):
    names = ["tool/sizes.py", "tool/new.py", "tool/gone.py", "tool/moved.py"]
    text = "".join(f"a{n} = {n}\n" for n in range(1, 11))
    for name in ("tool/sizes.py", "tool/gone.py", "tool/old.py"):
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "more")
    changed = text.replace("a2 = 2\n", "").replace("a5 = 5\n", "b = 1\nc = 1\n")
    (repo / "tool/sizes.py").write_text(changed + "end = 1\n")
    (repo / "tool/gone.py").unlink()
    (repo / "tool/new.py").write_text("x = 1\ny = 1\n")
    (repo / "tool/ignored.py").write_text("x = 1\n")
    git(repo, "mv", "tool/old.py", "tool/moved.py")
    (repo / "tool/moved.py").write_text(text + "end = 1\n")
    found = measure.changed_lines("HEAD", names)
    assert found.pop("tool/moved.py") >= {11}
    assert found == {"tool/sizes.py": {4, 5, 11}, "tool/new.py": {1, 2}}


def test_changed_lines_of_names_that_git_quotes_or_marks(repo):
    names = ["tool/a b.py", "tool/\u00e4.py"]
    for name in names:
        (repo / name).write_text("x = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "more")
    for name in names:
        (repo / name).write_text("x = 1\ny = 1\n")
    assert measure.changed_lines("HEAD", names) == {name: {2} for name in names}


def test_a_file_and_its_copy_are_counted_together():
    def row(ran, missing, taken, open_branches):
        return {
            "executed_lines": ran,
            "missing_lines": missing,
            "executed_branches": taken,
            "missing_branches": open_branches,
        }

    counts = measure.Counts()
    counts.add(row([1, 2], [3, 4, 9], [[1, 2]], [[1, 3]]))
    counts.add(row([1, 3], [2, 4, 9], [[1, 3]], [[1, 2]]))
    assert counts.missed == {4, 9}
    # 3 of 5 lines and 2 of 2 branches, and never rounded up to a floor.
    assert measure.share([counts]) == 71.4
    assert measure.share([]) == 100.0
    assert measure.ranges({9, 1, 2, 3, 7}) == "1-3, 7, 9"


def test_a_broken_list_of_plugins_ends_the_check(monkeypatch, tmp_path):
    helper = tmp_path / "devtools/lib/plugin-folders.py"
    helper.parent.mkdir(parents=True)
    monkeypatch.setattr(measure, "ROOT", tmp_path)
    helper.write_text("raise SystemExit(1)\n")
    with pytest.raises(SystemExit) as end:
        measure.wanted_parts(["tool"])
    assert end.value.code == 1
    # No plugin is affected, but the shared tests always count.
    helper.write_text(f"raise SystemExit({measure.NOTHING})\n")
    assert measure.wanted_parts(["tool"]) == {"shared"}


def test_copies_count_as_their_original():
    found = measure.copies()
    assert found["aiusage/lib/zstd_stream.py"] == "lib/zstd_stream.py"
    assert found["devtools/help"] == "devtools-kit/kit/help"
    names = measure.product()
    assert "lib/zstd_stream.py" in names and "aiusage/bin/aiusage" in names
    assert not set(names) & set(found)
    assert not [name for name in names if name.startswith("tests/")]


def test_parts_and_their_tests(monkeypatch, tmp_path):
    folders = measure.plugin_folders()
    assert measure.part_of("aiusage/bin/aiusage", folders) == "aiusage"
    assert measure.part_of("devtools-kit/kit/help", folders) == "shared"
    assert measure.part_of("lib/zstd_stream.py", folders) == "shared"
    tests = measure.tests_for({"drive-backup", "shared", "ccc"})
    assert "tests/drive-backup/test_drive_backup.py" in tests
    assert "tests/test_measure.py" in tests and "tests/devtools-kit" in tests
    changed = tmp_path / "changed"
    changed.write_text("review/skills/review/SKILL.md\n")
    monkeypatch.setenv("DEVTOOLS_CHANGED", str(changed))
    assert measure.wanted_parts(folders) == {"review", "shared"}
    monkeypatch.setenv("VALIDATE_PLUGIN_FOLDER", "review")
    assert measure.wanted_parts(folders) == {"review"}


def test_the_base_is_the_one_of_validate(monkeypatch):
    monkeypatch.setenv("DEVTOOLS_BASE", "abc")
    assert measure.base() == "abc"
    monkeypatch.delenv("DEVTOOLS_BASE")
    assert measure.base()


def abouts(source: str) -> list[str]:
    return [change.about for change in mutate.changes(source.encode())]


def test_changes_are_small_and_leave_annotations_and_text_alone():
    assert abouts("a = b < 1 and not c\n") == [
        "b < 1  ->  b <= 1",
        "b < 1 and not c  ->  b < 1 or not c",
        "1  ->  2",
        "not c  ->  c",
    ]
    assert abouts("def f(x: int = True) -> 'a':\n    return x\n") == [
        "True  ->  False",
        "return x  ->  return None",
    ]
    assert abouts("a = 'x' + b\nb = c - d\nrun()\n") == [
        "c - d  ->  c + d",
        "run()  ->  pass",
    ]
    assert abouts("if __name__ == '__main__':\n    main()\n") == []


def test_a_change_is_put_in_place_by_bytes():
    source = "name = 'é'; ok = a in b\n".encode()
    (change,) = mutate.changes(source)
    changed = source[: change.start] + change.text.encode() + source[change.end :]
    assert changed.decode() == "name = 'é'; ok = (a not in b)\n"


def test_each_change_gets_the_tests_that_can_notice_it():
    source = b"LIMIT = 5\ndef f(a):\n    return g(\n        a,\n        7,\n    )\n"
    by_text = {change.about: change for change in mutate.changes(source)}
    limit, seven = by_text["5  ->  6"], by_text["7  ->  8"]
    assert (seven.line, seven.statement) == (5, 3)
    # Line 1 ran at import only, and Python did not report line 5.
    rows: dict[int, set[str]] = {1: {"", "t::a"}, 3: {"t::b", "t::a"}, 9: {"t::c"}}
    assert mutate.tests_of(rows, limit) == ("t::a", "t::b", "t::c")
    assert mutate.tests_of(rows, seven) == ("t::a", "t::b")
    assert mutate.tests_of({1: {""}}, seven) == ()
    assert mutate.tests_of({}, limit) == ()


def test_only_a_run_that_tries_changes_needs_the_sandbox(tmp_path):
    blocked = tmp_path / "bwrap"
    blocked.write_text("#!/bin/sh\nexit 1\n")
    blocked.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}
    for word, code in (("--no-such-option", 2), ("devtools/lib/measure.py", 1)):
        result = subprocess.run(
            [ROOT / "devtools/mutate", word],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert result.returncode == code, result.stderr
        assert ("bubblewrap is missing" in result.stderr) == (code == 1)


needs_sandbox = pytest.mark.skipif(
    not mutate.can_sandbox(), reason="bubblewrap cannot make a sandbox here"
)


@pytest.fixture
def workplace():
    """A folder outside /tmp, which the sandbox replaces with an empty one."""
    place = mutate.cache() / f"test-{os.getpid()}"
    place.mkdir()
    yield place
    shutil.rmtree(place)


@needs_sandbox
def test_the_sandbox_keeps_a_changed_program_away_from_everything_else(workplace):
    outside = workplace / "outside"
    outside.write_text("safe")
    inside = workplace / "copy"
    inside.mkdir()
    (inside / "test_harm.py").write_text(
        "import os, signal, socket\nimport pytest\n\n"
        "def test_harm():\n"
        f"    with pytest.raises(ProcessLookupError):\n        os.kill({os.getpid()}, 0)\n"
        f"    with pytest.raises(OSError):\n        os.remove({str(outside)!r})\n"
        "    with pytest.raises(OSError):\n"
        "        socket.create_connection(('192.0.2.1', 80), timeout=2)\n"
        "    open('own', 'w').close()\n"
    )
    # bwrap takes a minute to start on a machine with thousands of mounts.
    passed, printed = mutate.sandbox(inside, ["test_harm.py"], 300)
    assert passed, printed
    assert outside.read_text() == "safe" and (inside / "own").exists()
    passed, printed = mutate.sandbox(inside, ["test_harm.py"], 0.01)
    assert not passed and "not done after" in printed


@needs_sandbox
def test_mutate_lists_what_no_test_notices(repo, workplace, monkeypatch, capfd):
    monkeypatch.setattr(mutate, "cache", lambda: workplace)
    # The settings of this repository tell which test ran a line.
    shutil.copy2(ROOT / "conftest.py", repo)
    (repo / "tests/tool/test_sizes.py").write_text(TEST.replace("size(9)", "size(1)"))
    monkeypatch.setattr(sys, "argv", ["mutate", "tool/sizes.py", "--jobs", "2"])
    # A limit that this process would keep.
    monkeypatch.setattr(mutate.resource, "setrlimit", lambda *_: None)
    copy_all = mutate.make_copies

    def edit_meanwhile(folder, number):
        places = copy_all(folder, number)
        (repo / "tool/sizes.py").write_text("# edited\n" + SIZES)
        return places

    monkeypatch.setattr(mutate, "make_copies", edit_meanwhile)
    assert mutate.main() == 0
    printed = capfd.readouterr().out
    assert "tool/sizes.py:2: no test notices\n    count > 9  ->  count >= 9" in printed
    assert "tool/sizes.py:8: no test runs this line" in printed
    assert "tests noticed 2 of 6 changes" in printed
    assert (repo / "tool/sizes.py").read_text() == "# edited\n" + SIZES

    monkeypatch.setattr(mutate, "make_copies", copy_all)
    (repo / "tool/sizes.py").write_text(SIZES)
    monkeypatch.setattr(sys, "argv", ["mutate"])
    assert mutate.main() == 0
    assert "no line of the Python code has changed" in capfd.readouterr().out
    (repo / "tests/tool/test_sizes.py").write_text("def test_no():\n    assert 0\n")
    monkeypatch.setattr(sys, "argv", ["mutate", "--all", "--sample", "1"])
    assert mutate.main() == 1
    assert "fail without any change" in capfd.readouterr().err


def test_copies_need_no_signature(repo, tmp_path_factory, monkeypatch):
    folder = tmp_path_factory.mktemp("copies")
    config = folder / "gitconfig"
    config.write_text("[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = false\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    places = mutate.make_copies(folder, 2)
    assert all((place / ".git/refs/heads").is_dir() for place in places)


def test_mutate_without_a_sandbox_changes_nothing(monkeypatch, capsys):
    monkeypatch.setenv("PATH", "/nowhere")
    monkeypatch.setattr(sys, "argv", ["mutate", "--all"])
    assert mutate.main() == 1
    assert "bubblewrap is missing" in capsys.readouterr().err


def test_sandbox_startup_failure_is_not_a_detected_mutation(
    repo, workplace, monkeypatch, capfd
):
    """A container can pass the namespace probe but refuse the proc mount."""
    shutil.copy2(ROOT / "conftest.py", repo)
    bwrap = workplace / "bwrap"
    bwrap.write_text('#!/bin/sh\nfor arg do [ "$arg" != --proc ] || exit 1; done\n')
    bwrap.chmod(0o755)
    monkeypatch.setenv("PATH", str(workplace), prepend=os.pathsep)
    monkeypatch.setenv("DEVTOOLS_MUTATE", "1")
    monkeypatch.setattr(mutate, "cache", lambda: workplace)
    monkeypatch.setattr(mutate.resource, "setrlimit", lambda *_: None)
    monkeypatch.setattr(sys, "argv", ["mutate", "tool/sizes.py", "--jobs", "1"])

    assert mutate.main() == 0
    printed = capfd.readouterr().out
    assert "its tests fail in the sandbox without a change" in printed
    assert "tests noticed 0 of 6 changes" in printed
    assert (repo / "tool/sizes.py").read_text() == SIZES
