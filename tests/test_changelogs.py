import importlib.machinery
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOADER = importlib.machinery.SourceFileLoader(
    "changelogs_check", str(ROOT / "devtools" / "validate.d" / "16-plugin-changelogs")
)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC
CHECK = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(CHECK)


@pytest.mark.parametrize(
    ("version", "changelog", "diagnostic"),
    [
        ("1.2.0", "## 1.2.0\n\n- Ship the feature.\n", ""),
        (
            "1.2.0",
            "## 1.2.0\n\n- Use `run. Test!` with v2.4, e.g. JSON and\n"
            "  Markdown.\n\n## 1.1.0\n- One. Two.\n- Three.\n",
            "",
        ),
        ("1.2.0", "## 1.2.0\nUse the API.\n", ""),
        (
            "1.2.0",
            "## 1.2.0\n- Adds sync. `aiusage` now reports totals.\n",
            "must contain a single sentence",
        ),
        (
            "1.2.0",
            "## 1.2.0\n- Add a fix.\n- Add a feature.\n",
            "must contain a single sentence",
        ),
        (
            "1.2.0",
            "## 1.2.0\n- Add a fix.\n\n  Then add a feature.\n",
            "must contain a single sentence",
        ),
        (
            "1.2.0",
            "## 1.2.0\n- Add a fix.\n  Then add a feature.\n",
            "must contain a single sentence",
        ),
        (
            "1.2.0",
            "## 1.2.0\n- Fixes caching. aiusage retries failed requests.\n",
            "must contain a single sentence",
        ),
        (
            "1.2.0",
            "## 1.2.0\n- Fixes cache reads, retries, etc. It logs failures.\n",
            "must contain a single sentence",
        ),
        ("1.2.0", "## 1.2.0\n- Support GitHub, GitLab, etc. in reports.\n", ""),
        ("1.2.0", "## 1.2.0\n```\n```\n", "no description"),
        (
            "1.2.0",
            "## 1.2.0\n- Fixes startup. [See the guide](guide.md) for details.\n",
            "must contain a single sentence",
        ),
        ("1.2.0", None, "missing example/CHANGELOG.md"),
        (
            "1.2.0",
            "## 1.1.0\n- Add a fix.\n## 1.2.0\n- Add a feature.\n",
            "newest entry",
        ),
        ("1.2.0", "## 1.2.0 draft\n- Add a feature.\n", "newest entry"),
        (
            "1.2.0",
            "## 1.2.0\n<!-- TODO -->\n\n## 1.1.0\n- Old fix.\n",
            "no description",
        ),
        (None, "# Changelog\n", "plugin.json version is None"),
        (
            "1.2.0",
            "```md\n## 1.2.0\n- Example.\n```\n## 1.1.0\n- Old fix.\n",
            "newest entry",
        ),
    ],
)
def test_plugin_changelog(
    monkeypatch, tmp_path, capsys, version, changelog, diagnostic
):
    plugin = tmp_path / "example"
    manifest = plugin / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"version": version}), encoding="utf-8")
    if changelog is not None:
        (plugin / "CHANGELOG.md").write_text(changelog, encoding="utf-8")

    monkeypatch.setattr(CHECK, "ROOT", tmp_path)
    monkeypatch.setattr(CHECK, "plugin_dirs", lambda errors: [("example", plugin)])

    assert CHECK.main() == bool(diagnostic)
    stderr = capsys.readouterr().err
    if diagnostic:
        assert diagnostic in stderr
    else:
        assert not stderr
