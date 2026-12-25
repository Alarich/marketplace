"""Print marketplace plugin folders, one per line.

Usage: plugin-folders.py                 every plugin folder
       plugin-folders.py --named NAME    the folder of one plugin, by marketplace name or source folder
       plugin-folders.py --to-test [slow | other]
                                         the folders whose tests this run of devtools/validate needs

--to-test prints the folder that `validate --plugin` chose (VALIDATE_PLUGIN_FOLDER),
or with `validate --changed` the folders that the files listed in DEVTOOLS_CHANGED can
affect, or else all. A changed plugin also selects the plugins that use it. Any other file
can affect all of them, so it selects all. slow and other are two halves that take about
as long, so that they can run at the same time. Exit 77 means that there is nothing to test.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from plugin_checks import ROOT, plugin_dirs, report

# Plugin folder -> folders whose code or tests use it: they run its programs,
# import it, or read what it writes.
USED_BY = {
    "aiusage": {"session-analyzer", "topic-time"},
    "session-archive": {"aiusage", "session-analyzer", "topic-time"},
    "topic-time": {"aiusage"},
}
# The first half. Every plugin that is not named here is in the other one.
SLOW = {"aiusage", "github-report"}
# Documentation, shared tests, which always run, and the tests with real clients, which
# devtools/smoke runs. No plugin test uses these.
NO_PLUGIN = re.compile(r"docs/.*|[^/]*\.md|tests/test_[^/]*\.py|tests/harness/.*")
NOTHING = 77


def select(changed: list[str], folders: list[str]) -> set[str]:
    """Return the folders whose tests the changed files can affect."""
    chosen: set[str] = set()
    for name in changed:
        owner = next(
            (f for f in folders if name.startswith((f"{f}/", f"tests/{f}/"))), None
        )
        if owner is not None:
            chosen |= {owner} | USED_BY.get(owner, set())
        elif not NO_PLUGIN.fullmatch(name):
            print(f"{name} can affect every plugin", file=sys.stderr)
            return set(folders)
    return chosen & set(folders)


def to_test(folders: list[str]) -> set[str]:
    if one := os.environ.get("VALIDATE_PLUGIN_FOLDER"):
        return {one}
    if listed := os.environ.get("DEVTOOLS_CHANGED"):
        return select(Path(listed).read_text(encoding="utf-8").splitlines(), folders)
    return set(folders)


def main(args: list[str]) -> int:
    errors: list[str] = []
    plugins = [(n, d.relative_to(ROOT).as_posix()) for n, d in plugin_dirs(errors)]
    if errors:
        return report(errors)
    folders = [folder for _, folder in plugins]
    if args[:1] == ["--named"] and len(args) == 2:
        names = {f for n, f in plugins if args[1] in {n, f, f.rsplit("/", 1)[-1]}}
        if len(names) != 1:
            return 2
        folders = [names.pop()]
    elif args in (["--to-test"], ["--to-test", "slow"], ["--to-test", "other"]):
        wanted = to_test(folders)
        if len(args) == 2:
            wanted = wanted & SLOW if args[1] == "slow" else wanted - SLOW
        folders = [folder for folder in folders if folder in wanted]
        if not folders:
            print("nothing to test here for these changes", file=sys.stderr)
            return NOTHING
    elif args:
        print(__doc__, file=sys.stderr)
        return 2
    print(*folders, sep="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
