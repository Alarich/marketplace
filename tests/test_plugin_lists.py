"""devtools/lib: which plugins and Python files the checks look at. What is not listed is not checked."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[1] / "devtools/lib"
sys.path.insert(0, str(LIB))
import plugin_checks  # noqa: E402


@pytest.fixture
def market(tmp_path, monkeypatch):
    """A repository, and a function that writes its marketplace and returns the plugins and errors."""
    root = tmp_path / "repo"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / "good").mkdir()
    monkeypatch.setattr(plugin_checks, "ROOT", root)

    def read(content):
        text = content if isinstance(content, str) else json.dumps(content)
        (root / ".claude-plugin/marketplace.json").write_text(text)
        errors: list[str] = []
        found = plugin_checks.plugin_dirs(errors)
        return found, errors

    return root, read


GOOD = {"name": "good", "source": "./good"}


def test_a_valid_marketplace_has_no_errors(market, capsys):
    root, read = market
    found, errors = read({"plugins": [GOOD]})
    assert found == [("good", root / "good")] and errors == []
    assert plugin_checks.report(errors) == 0
    assert plugin_checks.report(["x is wrong"]) == 1
    assert "x is wrong" in capsys.readouterr().err


@pytest.mark.parametrize("content", ["", "{", "[]", {}, {"plugins": {}}])
def test_a_broken_marketplace_is_an_error_and_not_an_empty_one(market, content):
    _, read = market
    found, errors = read(content)
    assert found == [] and errors


@pytest.mark.parametrize(
    "entry",
    [
        "good",
        {"source": "./good"},
        {"name": " ", "source": "./good"},
        {"name": "x"},
        {"name": "x", "source": ["./good"]},
        {"name": "x", "source": "./gone"},
        {"name": "x", "source": "./file"},
        {"name": "x", "source": "."},
        {"name": "x", "source": "../outside"},
        {"name": "x", "source": "./linked"},
        {"name": "x", "source": "a\0b"},
    ],
)
def test_one_wrong_entry_is_named_and_the_others_stay(market, entry):
    root, read = market
    (root / "file").write_text("")
    (root.parent / "outside").mkdir()
    (root / "linked").symlink_to(root.parent / "outside")
    found, errors = read({"plugins": [entry, GOOD]})
    assert found == [("good", root / "good")]
    assert len(errors) == 1


def load(name):
    loader = importlib.machinery.SourceFileLoader(
        name.replace("-", "_"), str(LIB / name)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture
def folders(monkeypatch):
    for name in ("VALIDATE_PLUGIN_FOLDER", "DEVTOOLS_CHANGED"):
        monkeypatch.delenv(name, raising=False)
    return load("plugin-folders.py")


def test_the_plugins_to_test(folders, monkeypatch, tmp_path, capsys):
    def to_test(*changed):
        listed = tmp_path / "changed"
        listed.write_text("".join(f"{name}\n" for name in changed))
        monkeypatch.setenv("DEVTOOLS_CHANGED", str(listed))
        status = folders.main(["--to-test"])
        return status, capsys.readouterr().out.split()

    assert folders.main([]) == 0
    every = capsys.readouterr().out.split()
    assert "aiusage" in every and "html-report" in every
    assert folders.main(["--to-test"]) == 0
    assert capsys.readouterr().out.split() == every
    assert to_test("review/README.md") == (0, ["review"])
    # A deleted or new file outside the plugins can matter to all of them.
    assert to_test("review/README.md", "tests/fixtures/gone.json") == (0, every)
    # Exit 77 is a skip, which has to be allowed. Exit 0 would claim that tests ran.
    assert to_test("docs/guide.md") == (77, [])
    monkeypatch.setenv("VALIDATE_PLUGIN_FOLDER", "ccc")
    assert to_test("review/README.md") == (0, ["ccc"])


def test_a_plugin_by_its_name(folders, capsys):
    for name in ("report", "html-report"):
        assert folders.main(["--named", name]) == 0
        assert capsys.readouterr().out == "html-report\n"
    for args in (["--named", "nothing"], ["--named"], ["--nope"]):
        assert folders.main(args) == 2
        assert capsys.readouterr().out == ""


def test_python_files_are_found_by_name_and_first_line(monkeypatch, tmp_path, capsys):
    files = load("python-files")
    monkeypatch.chdir(tmp_path)
    for name, text in {
        "good/a.py": "",
        "good/bin/tool": "#!/usr/bin/env python3\n",
        "good/bin/shell": "#!/bin/sh\n# python\n",
        "good/notes": "python\n",
        "good/node_modules/x.py": "",
        "good/data/x.py": "",
        "alone.py": "",
        "other/x.py": "",
        "roots": "# comment\nalone.py\n\ngood\nmissing\n",
    }.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    (tmp_path / "good/link.py").symlink_to("a.py")
    monkeypatch.setattr(files, "ROOTS_FILE", tmp_path / "roots")
    monkeypatch.setattr(files, "ROOT", tmp_path)
    monkeypatch.setattr(
        files, "plugin_dirs", lambda errors: [("good", tmp_path / "good")]
    )
    assert files.main() == 0
    assert capsys.readouterr().out.split("\0") == [
        "alone.py",
        "good/a.py",
        "good/bin/tool",
        "",
    ]
    monkeypatch.setattr(files, "plugin_dirs", lambda errors: errors.append("broken"))
    assert files.main() == 1
    assert capsys.readouterr().out == ""
