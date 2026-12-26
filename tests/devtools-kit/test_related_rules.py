"""related_tests.py called directly: a test that a change can affect must not be left out.

test_related.py starts the program and has the other languages and test systems.
"""

import importlib.util
import os
import sys

import pytest

TESTS = "tests/**/test_*.py"


@pytest.fixture
def select(repo, monkeypatch, capsys):
    """Run it for changed files and return the chosen tests and what it said."""
    # The installed copy: devtools/lib/coverage.toml lists the original as not measured.
    source = repo.root / "devtools/lib/related_tests.py"
    spec = importlib.util.spec_from_file_location("kit_related_tests", source)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in set(os.environ) - set(repo.env):
        monkeypatch.delenv(name)
    for name, value in repo.env.items():
        monkeypatch.setenv(name, value)

    def run(*changed, options=(), patterns=(TESTS,)):
        words = [*options, *patterns]
        if changed:
            listed = repo.root.parent / "changed"
            listed.write_text("".join(f"{name}\n" for name in changed))
            words = ["--changed", str(listed), *words]
        monkeypatch.setattr(sys, "argv", ["related_tests.py", *words])
        assert module.main() == 0
        said = capsys.readouterr()
        return said.out.split(), said.err

    return run


def project(repo, **files):
    """Tests one and two, which say nothing, and the given files: a__b stands for a/b.py."""
    for name in ("tests__test_one", "tests__test_two"):
        files.setdefault(name, "x = 1\n")
    for name, text in files.items():
        repo.write(name.replace("__", "/") + ".py", text)


def test_use_through_several_files(repo, select):
    project(
        repo,
        engine__deep="x = 1\n",
        engine__middle="from engine import deep\n",
        engine__top="import engine.middle\n",
        tests__test_one="from engine.top import run\n",
    )
    tests, why = select("engine/deep.py")
    assert tests == ["tests/test_one.py"] and "through engine/top.py" in why


def test_files_that_use_each_other_do_not_go_on_for_ever(repo, select):
    project(
        repo,
        engine__first="from engine import second\n",
        engine__second="from engine import first\n",
        tests__test_one="from engine import second\n",
    )
    assert select("engine/first.py")[0] == ["tests/test_one.py"]


def test_the_tests_of_all_changed_files_are_joined(repo, select):
    project(repo, engine__one="x = 1\n", engine__two="x = 1\n", tests__test_three="")
    assert select("engine/one.py", "engine/two.py")[0] == [
        "tests/test_one.py",
        "tests/test_two.py",
    ]
    assert select("engine/two.py", "tests/test_three.py")[0] == [
        "tests/test_three.py",
        "tests/test_two.py",
    ]


def test_one_change_without_a_test_selects_all_whatever_its_place(repo, select):
    project(repo, engine__one="x = 1\n", engine__zebra="x = 1\n")
    for changed in (
        ["engine/one.py", "engine/zebra.py"],
        ["engine/zebra.py", "engine/one.py"],
    ):
        tests, why = select(*changed)
        assert tests == ["tests/test_one.py", "tests/test_two.py"]
        assert "no test is related to engine/zebra.py" in why


def test_a_changed_test_does_not_select_those_with_a_similar_name(repo, select):
    project(repo, tests__test_one_more="x = 1\n")
    assert select("tests/test_one.py")[0] == ["tests/test_one.py"]


def test_a_new_and_a_deleted_test(repo, select):
    project(repo)
    repo.commit()
    repo.write("tests/test_new.py")
    assert select("tests/test_new.py")[0] == ["tests/test_new.py"]
    (repo.root / "tests/test_one.py").unlink()
    # A test that is gone can't be run, and nothing says what it stood for.
    assert select("tests/test_one.py")[0] == ["tests/test_new.py", "tests/test_two.py"]


def test_a_setup_file_selects_its_folder(repo, select):
    project(repo, tests__deep__test_three="x = 1\n")
    every = ["tests/deep/test_three.py", "tests/test_one.py", "tests/test_two.py"]
    assert select("tests/deep/conftest.py")[0] == every[:1]
    assert select("tests/conftest.py")[0] == every
    assert select("conftest.py")[0] == every


def test_a_plain_file_name_stands_for_its_folder(repo, select):
    project(
        repo,
        engine__one____init__="x = 1\n",
        engine__two__main="x = 1\n",
        tests__test_init="x = 1\n",
    )
    repo.write("engine/one/__init__.py")
    assert select("engine/one/__init__.py")[0] == ["tests/test_one.py"]
    assert select("engine/two/main.py")[0] == ["tests/test_two.py"]


@pytest.mark.parametrize(
    "before, after",
    [
        ("def open_session():\n    return 1\n", ""),
        ("", "def open_session():\n    return 1\n"),
        ("class open_session:\n    size = 1\n", "class open_session:\n    size = 2\n"),
        (
            "def open_session():\n    a = 1\n    b = 1\n    c = 1\n    d = 1\n    return 1\n",
            "def open_session():\n    a = 1\n    b = 1\n    c = 1\n    d = 1\n    return 2\n",
        ),
    ],
    ids=["deleted", "new", "class", "far below its first line"],
)
def test_a_test_that_names_what_changed(repo, select, before, after):
    project(
        repo,
        engine__one=before + "\n\nOTHER = 1\n",
        tests__test_two="call('open_session')\n",
    )
    repo.commit()
    repo.write("engine/one.py", after + "\n\nOTHER = 1\n")
    tests, why = select("engine/one.py")
    assert tests == ["tests/test_one.py", "tests/test_two.py"]
    assert "names open_session, which changed in engine/one.py" in why


def test_a_changed_constant_counts_and_an_unchanged_one_does_not(repo, select):
    project(
        repo,
        engine__one="LIMIT = 1\n\n\n\n\nOTHER = 1\n",
        tests__test_two="call('LIMIT')\n",
        tests__test_three="call('OTHER')\n",
    )
    repo.commit()
    repo.write("engine/one.py", "LIMIT = 2\n\n\n\n\nOTHER = 1\n")
    assert select("engine/one.py")[0] == ["tests/test_one.py", "tests/test_two.py"]


@pytest.mark.parametrize("setting", ["diff.noprefix", "diff.mnemonicPrefix"])
def test_git_settings_do_not_hide_what_changed(repo, select, setting):
    project(
        repo,
        engine__one="def open_session():\n    return 1\n",
        tests__test_one="from engine import one\n",
        tests__test_two="call('open_session')\n",
    )
    repo.commit()
    repo.git("config", setting, "true")
    repo.write("engine/one.py", "def open_session():\n    return 2\n")
    assert select("engine/one.py")[0] == ["tests/test_one.py", "tests/test_two.py"]


def test_a_committed_change_is_compared_with_the_base_of_the_run(
    repo, select, monkeypatch
):
    project(
        repo,
        engine__one="def open_session():\n    return 1\n",
        tests__test_two="call('open_session')\n",
    )
    repo.commit()
    repo.write("engine/one.py", "def open_session():\n    return 2\n")
    repo.commit()
    monkeypatch.setenv("DEVTOOLS_BASE", "HEAD~1")
    assert len(select("engine/one.py")[0]) == 2


def test_options_and_an_empty_list(repo, select):
    project(repo, engine__one="x = 1\n")
    every = ["tests/test_one.py", "tests/test_two.py"]
    assert select("engine/one.py", options=["--all"])[0] == every
    tests, why = select("engine/one.py", options=["--explain"])
    assert tests == [] and "tests/test_one.py: named like engine/one.py" in why
    assert select()[0] == every


def test_without_git_installed_packages_are_no_tests(repo, select):
    project(repo)
    repo.write("node_modules/x/tests/test_theirs.py")
    repo.write(".venv/tests/test_theirs.py")
    assert select(patterns=["*test_*.py"])[0] == [
        "tests/test_one.py",
        "tests/test_two.py",
    ]


def test_ignored_files_are_no_tests(repo, select):
    project(repo)
    repo.write(".gitignore", "tests/made/\n")
    repo.write("tests/made/test_made.py")
    repo.commit()
    assert "tests/made/test_made.py" not in select()[0]
