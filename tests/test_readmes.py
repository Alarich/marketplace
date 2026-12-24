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


def test_install_commands_inside_a_comment_do_not_count():
    commands = "/plugin marketplace add https://github.com/alarich/marketplace\n/plugin install report@ai-dev-tools"
    fence = "```sh\n# not a heading\n## not a section\n```"
    text = GOOD.replace(fence, f"<!--\n{commands}\n-->")
    assert CHECK.check_install(text, "report", False)
    assert CHECK.check_install(GOOD.replace(fence, commands), "report", False) == []


def test_install_uses_public_name_and_support_matrix():
    claude = "/plugin marketplace add https://github.com/alarich/marketplace\n/plugin install report@ai-dev-tools"
    copilot = "copilot plugin marketplace add https://github.com/alarich/marketplace\ncopilot plugin install report@ai-dev-tools"
    example = GOOD.replace("# not a heading", claude)
    assert CHECK.check_install(example, "report", False) == []
    assert CHECK.check_install(example, "html-report", False)
    assert CHECK.check_install(example, "report", True)
    both = example.replace(claude, claude + "\n" + copilot)
    assert CHECK.check_install(both, "report", True) == []
    assert CHECK.check_install(both, "report", False)
    assert CHECK.check_install(example + "\n" + copilot, "report", True)
