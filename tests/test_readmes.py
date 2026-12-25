import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_checker():
    loader = importlib.machinery.SourceFileLoader(
        "readmes_check", str(ROOT / "devtools" / "validate.d" / "17-readmes")
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


CHECK = load_checker()
GOOD = """# tool

A tool.

## Why

Reason.

## How it works

Mechanism.

## Install

```sh
# not a heading
## not a section
```

## Usage

Run it.

## Configuration

Defaults apply.

## Data

Stored here.

## Limits

Local only.

## Development

Run the tests.
"""


def test_passes_fixed_structure():
    assert CHECK.check_readme(GOOD) == []


def test_missing_required_section():
    errors = CHECK.check_readme(GOOD.replace("## Usage\n", ""))
    assert any("missing required section '## Usage'" in e for e in errors)


def test_wrong_order():
    text = GOOD.replace("## Why", "## TMP").replace("## Install", "## Why")
    text = text.replace("## TMP", "## Install")
    errors = CHECK.check_readme(text)
    assert any("out of order" in e for e in errors)


def test_unknown_section():
    errors = CHECK.check_readme(GOOD + "\n## Extras\n\nMore.\n")
    assert any("unknown section '## Extras'" in e for e in errors)


def test_missing_h1():
    errors = CHECK.check_readme(GOOD.replace("# tool\n", ""))
    assert "missing the H1 title" in errors


def test_over_word_limit():
    errors = CHECK.check_readme(GOOD + "word " * CHECK.MAX_WORDS)
    assert any("over the 1000-word limit" in e for e in errors)


def test_formerly_optional_section_is_required():
    errors = CHECK.check_readme(GOOD.replace("## Limits\n", ""))
    assert "missing required section '## Limits'" in errors


def test_repeated_section():
    assert "repeats a section" in CHECK.check_readme(GOOD + "\n  ## Data #\n")


def test_title_must_come_first():
    assert "must start with a nonempty H1 title" in CHECK.check_readme("Intro\n" + GOOD)


def test_code_fence_with_shorter_and_different_markers():
    text = GOOD.replace(
        "```sh\n# not a heading\n## not a section\n```",
        "  ````sh\n```\n~~~\n## not a section\n  ````",
    )
    assert CHECK.check_readme(text) == []


def test_html_comment_headings_do_not_count():
    text = GOOD.replace("## Usage", "<!--\n## Usage\n-->")
    assert any(
        "missing required section '## Usage'" in e for e in CHECK.check_readme(text)
    )
    assert CHECK.check_readme(GOOD + "\n<!--\n## Hidden\n-->\n") == []


def test_inline_code_comment_marker_does_not_hide_headers():
    assert CHECK.check_readme(GOOD.replace("Reason.", "Writes `<!--` literally.")) == []


def test_nested_list_heading_is_not_top_level():
    assert CHECK.check_readme(GOOD + "\n- Item\n  ## Nested\n") == []


@pytest.mark.parametrize(
    "block",
    [
        "- Item\n  ```sh\n  run\n",
        "- ```sh\n  run\n  ```\n",
        "1. Item\n\n   ~~~\n\ttabbed\n   ~~~\n",
        "~~~ sh <!--\nrun\n~~~\n",
    ],
)
def test_fence_does_not_hide_later_headings(block):
    assert CHECK.check_readme(GOOD.replace("Run it.\n", block)) == []


@pytest.mark.parametrize("prefix", ["<!-- note -->", "<!--\n## Old --> "])
def test_heading_after_a_comment_does_not_count(prefix):
    text = GOOD.replace("## Usage", f"{prefix}## Usage")
    assert "missing required section '## Usage'" in CHECK.check_readme(text)


FENCE = "```sh\n# not a heading\n## not a section\n```"
URL = "https://github.com/alarich/marketplace"
CLAUDE = f"/plugin marketplace add {URL}\n/plugin install report@ai-dev-tools"
COPILOT = (
    f"copilot plugin marketplace add {URL}\ncopilot plugin install report@ai-dev-tools"
)
CODEX = f"codex plugin marketplace add {URL}\ncodex plugin add report@ai-dev-tools"
ALL = {"Claude Code", "Copilot CLI", "Codex"}


def with_commands(*blocks):
    return GOOD.replace(FENCE, "\n\n".join(blocks))


def test_install_commands_inside_a_comment_do_not_count():
    hidden = with_commands(f"<!--\n{CLAUDE}\n-->")
    assert CHECK.check_install(hidden, "report", {"Claude Code"})
    assert CHECK.check_install(with_commands(CLAUDE), "report", {"Claude Code"}) == []


@pytest.mark.parametrize(
    "blocks, supported",
    [
        ((CLAUDE,), {"Claude Code"}),
        ((CLAUDE, COPILOT), {"Claude Code", "Copilot CLI"}),
        ((CLAUDE, CODEX), {"Claude Code", "Codex"}),
        ((CLAUDE, COPILOT, CODEX), ALL),
    ],
)
def test_install_matches_the_support_matrix(blocks, supported):
    text = with_commands(*blocks)
    assert CHECK.check_install(text, "report", supported) == []
    assert CHECK.check_install(text, "html-report", supported)
    for client in ALL:
        assert CHECK.check_install(text, "report", supported ^ {client}), client


@pytest.mark.parametrize(
    "blocks",
    [
        (CLAUDE, CODEX, COPILOT),
        (CLAUDE, COPILOT, "\n".join(reversed(CODEX.splitlines()))),
        (CLAUDE, COPILOT, CODEX.splitlines()[1]),
        (CLAUDE, COPILOT, CODEX.replace("plugin add", "plugin install")),
        (CLAUDE, COPILOT, CODEX, CODEX),
    ],
    ids=["client order", "command order", "no marketplace", "wrong verb", "repeated"],
)
def test_wrong_install_commands_fail(blocks):
    assert CHECK.check_install(with_commands(*blocks), "report", ALL)


def test_commands_outside_the_install_section_do_not_count():
    text = with_commands(CLAUDE).replace("Run it.", CODEX)
    assert CHECK.check_install(text, "report", {"Claude Code"}) == []
    assert CHECK.check_install(text, "report", {"Claude Code", "Codex"})


@pytest.mark.parametrize(
    "cells, supported",
    [
        ("| yes | yes | yes |", ALL),
        ("| yes | no | yes |", {"Claude Code", "Codex"}),
        ("| yes | no | no |", {"Claude Code"}),
        ("| yes | yes |", None),
        ("| yes | yes | |", None),
        ("| yes | yes | maybe |", None),
    ],
)
def test_client_support_cells(cells, supported):
    row = f"| [report](html-report/README.md) | Reports. {cells}"
    assert CHECK.supported_clients(row) == supported


@pytest.mark.parametrize(
    "old, new, problem",
    [
        ("| Copilot CLI | Codex |", "| Copilot CLI |", "plugin table header"),
        ("| yes | yes | no |", "| yes | yes |", "client support row for report"),
        ("| yes | yes | no |", "| yes | yes | yes |", "html-report/README.md"),
    ],
)
def test_main_checks_the_table_against_the_readmes(
    tmp_path, monkeypatch, capsys, old, new, problem
):
    table = f"""{CHECK.TABLE_HEADER}
| --- | --- | --- | --- | --- |
| [report](html-report/README.md) | Reports. | yes | yes | no |
"""
    plugin = tmp_path / "html-report"
    plugin.mkdir()
    (plugin / "README.md").write_text(with_commands(CLAUDE, COPILOT))
    monkeypatch.setattr(CHECK, "ROOT", tmp_path)
    monkeypatch.setattr(CHECK, "plugin_dirs", lambda errors: [("report", plugin)])
    (tmp_path / "README.md").write_text(table)
    assert CHECK.main() == 0
    assert old in table
    (tmp_path / "README.md").write_text(table.replace(old, new))
    capsys.readouterr()
    assert CHECK.main() == 1
    output = capsys.readouterr()
    assert problem in output.out + output.err
