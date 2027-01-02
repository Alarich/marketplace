"""The separate checkpoint files of wiki pages, and the combined manifest that OpenWiki itself expects."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).parents[2]
    / "openwiki-onboarding/skills/openwiki-onboarding/scripts/wiki.mjs"
)


def entry(version):
    return {
        "gitHead": "c0",
        "sourceFingerprint": "s",
        "pageVersion": version,
        "completedBy": "x",
        "completedRunId": "r",
    }


def node_is_new_enough():
    if not shutil.which("node"):
        return False
    found = subprocess.run(
        ["node", "--version"], capture_output=True, text=True, check=True
    )
    major, minor = found.stdout.strip().lstrip("v").split(".")[:2]
    return (int(major), int(minor)) >= (22, 22)


@unittest.skipUnless(node_is_new_enough(), "needs Node.js 22.22 or later")
class Checkpoints(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.wiki = self.root / "openwiki"
        self.manifest = self.wiki / ".page-manifest.json"
        for page in ("quickstart", "operations/import"):
            self.put(f"{page}.md", "Text.\n")
            self.put(f".claims/{page}.json", json.dumps({"pageVersion": "new"}))

    def put(self, name, text):
        path = self.wiki / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def combined(self, **pages):
        rows = {
            f"/openwiki/{name.replace('__', '/')}.md": entry(version)
            for name, version in pages.items()
        }
        self.put(".page-manifest.json", json.dumps({"schemaVersion": 1, "pages": rows}))

    def run_wiki(self, command):
        subprocess.run(["node", str(SCRIPT), command], cwd=self.root, check=True)

    def saved(self, page):
        return json.loads(
            (self.wiki / f".pages/{page}.json").read_text(encoding="utf-8")
        )["pageVersion"]

    def test_an_old_wiki_is_converted_and_can_go_back(self):
        self.combined(quickstart="new", operations__import="new")
        before = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.run_wiki("split")
        self.assertFalse(self.manifest.exists())
        self.assertEqual(
            [self.saved("quickstart"), self.saved("operations/import")], ["new", "new"]
        )
        self.run_wiki("join")
        self.assertEqual(json.loads(self.manifest.read_text(encoding="utf-8")), before)

    def test_the_entry_that_matches_the_claims_wins(self):
        self.put(".pages/quickstart.json", json.dumps(entry("old")))
        self.put(".pages/operations/import.json", json.dumps(entry("new")))
        self.combined(quickstart="new", operations__import="old")
        self.run_wiki("split")
        self.assertEqual(
            [self.saved("quickstart"), self.saved("operations/import")], ["new", "new"]
        )

    def test_a_newer_manifest_wins_when_the_page_text_stayed_the_same(self):
        self.put(".pages/quickstart.json", json.dumps(entry("new")))
        newer = {**entry("new"), "gitHead": "c1", "completedRunId": "r1"}
        rows = {"/openwiki/quickstart.md": newer}
        self.put(".page-manifest.json", json.dumps({"schemaVersion": 1, "pages": rows}))
        self.run_wiki("split")
        saved = (self.wiki / ".pages/quickstart.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(saved), newer)

    def test_a_page_that_nobody_checked_keeps_its_commit(self):
        old = entry("new")
        self.put(".pages/quickstart.json", json.dumps(old))
        moved = {**old, "gitHead": "c1", "sourceFingerprint": "s1"}
        rows = {"/openwiki/quickstart.md": moved}
        self.put(".page-manifest.json", json.dumps({"schemaVersion": 1, "pages": rows}))
        self.run_wiki("split")
        saved = (self.wiki / ".pages/quickstart.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(saved), old)

    def test_a_deleted_page_loses_its_checkpoint(self):
        self.put(".pages/quickstart.json", json.dumps(entry("new")))
        self.put(".pages/gone.json", json.dumps(entry("new")))
        self.run_wiki("split")
        self.assertEqual(
            [path.name for path in (self.wiki / ".pages").rglob("*.json")],
            ["quickstart.json"],
        )


if __name__ == "__main__":
    unittest.main()
