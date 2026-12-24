"""Print the plugin folders whose tests a change can affect, for validate --changed.

Changed files are those since the merge base with main (on main itself, since
the last push), uncommitted and new files included. A changed plugin also
selects the plugins that use it. Repository documentation selects no plugin.
Any other file outside the plugins can affect all of them, so it selects all.
"""

from __future__ import annotations

import subprocess
import sys

from plugin_checks import ROOT, plugin_dirs, report

# Plugin folder -> folders whose code or tests use it: they run its programs,
# import it, or read what it writes.
USED_BY = {
    "aiusage": {"session-analyzer", "topic-time"},
    "session-archive": {"aiusage", "session-analyzer", "topic-time"},
    "topic-time": {"aiusage"},
}


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


def changed_files() -> list[str]:
    """Files that differ from the base. A renamed file counts under both names."""
    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
    base = git("merge-base", "origin/main" if branch == "main" else "main", "HEAD")
    different = git("diff", "--name-only", "--no-renames", "-z", base.strip())
    new = git("ls-files", "--others", "--exclude-standard", "-z")
    return sorted({name for name in (different + new).split("\0") if name})


def is_documentation(name: str) -> bool:
    return name.startswith("docs/") or ("/" not in name and name.endswith(".md"))


def select(changed: list[str], folders: list[str]) -> tuple[set[str], str | None]:
    """Return the affected folders, and the file that affects all if there is one."""
    chosen: set[str] = set()
    for name in changed:
        owner = next(
            (f for f in folders if name.startswith((f"{f}/", f"tests/{f}/"))), None
        )
        if owner is not None:
            chosen |= {owner} | USED_BY.get(owner, set())
        elif not is_documentation(name):
            return set(folders), name
    return chosen & set(folders), None


def main() -> int:
    errors: list[str] = []
    folders = [f.relative_to(ROOT).as_posix() for _, f in plugin_dirs(errors)]
    if errors:
        return report(errors)
    try:
        changed = changed_files()
    except subprocess.CalledProcessError as exc:
        print(
            f"validate --changed: git found no base to compare with, so every "
            f"plugin is tested: {exc.stderr.strip()}",
            file=sys.stderr,
        )
        print(*sorted(folders), sep="\n")
        return 0
    chosen, shared = select(changed, folders)
    reason = f" ({shared} can affect every plugin)" if shared else ""
    listed = ", ".join(sorted(chosen)) or "none"
    print(
        f"validate --changed: {len(changed)} changed files; "
        f"plugin tests to run: {listed}{reason}",
        file=sys.stderr,
    )
    if chosen:
        print(*sorted(chosen), sep="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
