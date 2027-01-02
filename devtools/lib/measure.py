#!/usr/bin/env python3
"""Run the pytest tests and count which lines and branches of the Python code they run.

measure.py check         run the tests that this run of devtools/validate needs and compare the counts with
                         devtools/lib/coverage.toml: always the changed lines, and the share of each part that was
                         tested in full
measure.py gaps [PATH]   run the tests of these paths and list what no test runs, the worst file last

The counts are made and used in one go, so code is never judged by counts of an older version. Python code that only
a shell suite or a smoke item runs counts as not tested. Development commands have no tests and are not counted.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "devtools/lib"
LIMITS = "devtools/lib/coverage.toml"
SETTINGS = f"--rcfile={LIB / 'coveragerc'}"
COVERAGE = [sys.executable, "-m", "coverage"]
SHARED = "tests/test_*.py"
NOT_PRODUCT = ("devtools/", "tests/", "conftest.py")
NOTHING = 77
# Programs without which the tests of a part are skipped, so that its share would fall.
PROGRAMS = {"drive-backup": ("restic", "rclone")}


def output(*command: str) -> str:
    return subprocess.run(
        command, cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True
    ).stdout


def git(*args: str) -> str:
    return output("git", *args)


def file_at(commit: str, name: str) -> str:
    """The text of a file in a commit, or nothing if it was not there."""
    command = ["git", "show", f"{commit}:{name}"]
    done = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, check=False
    )
    return done.stdout if done.returncode == 0 else ""


def search_path() -> str:
    """The PATH with the programs of devtools/install first, if they are there."""
    folder = output(str(LIB / "tool"), "--bin-folder").strip()
    path = os.environ["PATH"]
    return f"{folder}:{path}" if Path(folder, "ready").is_file() else path


def workers() -> int:
    """Cap workers at six because the tests also launch their own processes."""
    return max(2, min(6, (os.cpu_count() or 2) * 3 // 4))


def copies() -> dict[str, str]:
    """Each copy of a shared file, and its original. Both count as one file."""
    found = {}
    for line in (LIB / "shared-helpers.txt").read_text(encoding="utf-8").splitlines():
        if match := re.fullmatch(r"(lib/\S+) -> (\S+)", line.strip()):
            found[match[2]] = match[1]
    return found


def product() -> list[str]:
    """The Python files that have to be tested: no tests, development commands or copies."""
    left = copies()
    names = output(sys.executable, "devtools/lib/python-files").split("\0")
    return [
        name
        for name in names
        if name and not name.startswith(NOT_PRODUCT) and name not in left
    ]


def plugin_folders() -> list[str]:
    return output(sys.executable, "devtools/lib/plugin-folders.py").split()


def part_of(name: str, folders: list[str]) -> str:
    """The plugin that a file belongs to, or else what all plugins share."""
    folder = name.split("/")[0]
    return folder if folder in folders else "shared"


def tests_for(parts: set[str]) -> list[str]:
    """Test files and folders of these parts."""
    found: list[str] = []
    for part in sorted(parts):
        if part == "shared":
            found += sorted(str(p.relative_to(ROOT)) for p in ROOT.glob(SHARED))
            continue
        files = (ROOT / "tests" / part).glob("test_*.py")
        found += sorted(str(path.relative_to(ROOT)) for path in files)
    return found


def run_tests(tests: list[str], data: Path) -> int:
    """Run the tests, several at the same time, and leave the counts in data/counts."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("COVERAGE")}
    copies_of_kit = data / "kit-copies"
    copies_of_kit.mkdir()
    env = {
        **clean,
        "COVERAGE_FILE": str(data / "counts"),
        "DEVTOOLS_KIT_COPIES": str(copies_of_kit),
        "PATH": f"{Path(sys.executable).parent}:{search_path()}",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    pytest = [
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-n",
        str(workers()),
        "--dist",
        "worksteal",
    ]
    done = subprocess.run(
        [*COVERAGE, "run", SETTINGS, "-m", *pytest, *tests],
        cwd=ROOT,
        env=env,
        check=False,
    )
    if done.returncode == 0:
        subprocess.run(
            [*COVERAGE, "combine", "--quiet", SETTINGS], cwd=ROOT, env=env, check=True
        )
    return done.returncode


class Counts:
    """What ran in one file, taken together from all its copies."""

    def __init__(self) -> None:
        self.ran: set[int] = set()
        self.lines: set[int] = set()
        self.taken: set[tuple[int, int]] = set()
        self.branches: set[tuple[int, int]] = set()

    def add(self, row: dict) -> None:
        self.ran |= set(row["executed_lines"])
        self.lines |= set(row["executed_lines"]) | set(row["missing_lines"])
        taken = {(start, end) for start, end in row["executed_branches"]}
        self.taken |= taken
        self.branches |= taken | {(a, b) for a, b in row["missing_branches"]}

    @property
    def missed(self) -> set[int]:
        return self.lines - self.ran


def read_counts(data: Path) -> dict[str, Counts]:
    report = data / "report.json"
    env = {**os.environ, "COVERAGE_FILE": str(data / "counts")}
    subprocess.run(
        [*COVERAGE, "json", "--quiet", "--ignore-errors", SETTINGS, "-o", str(report)],
        cwd=ROOT,
        env=env,
        check=True,
        stderr=subprocess.DEVNULL,
    )
    original = copies()
    found: dict[str, Counts] = {}
    for name, row in json.loads(report.read_text(encoding="utf-8"))["files"].items():
        found.setdefault(original.get(name, name), Counts()).add(row)
    return found


def share(rows: list[Counts]) -> float:
    """Percent of the lines and branches that ran, rounded down to a tenth."""
    ran = sum(len(row.ran) + len(row.taken) for row in rows)
    total = sum(len(row.lines) + len(row.branches) for row in rows)
    return int(1000 * ran / total) / 10 if total else 100.0


def ranges(lines: set[int]) -> str:
    """{1, 2, 3, 7} as "1-3, 7"."""
    parts: list[list[int]] = []
    for line in sorted(lines):
        if parts and parts[-1][1] == line - 1:
            parts[-1][1] = line
        else:
            parts.append([line, line])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in parts)


def base() -> str:
    """The commit to compare with, as devtools/validate --changed chooses it."""
    if named := os.environ.get("DEVTOOLS_BASE"):
        return named
    sys.path.insert(0, str(LIB))
    import run_parts

    try:
        return run_parts.comparison()[0]
    except run_parts.MergeBaseError as error:
        sys.exit(f"Cannot determine changed lines. {error}")
    except LookupError:
        return "HEAD"


def changed_lines(since: str, names: list[str]) -> dict[str, set[int]]:
    """Lines that differ from a commit. All lines of a file that Git does not know yet."""
    found: dict[str, set[int]] = {}
    name = ""
    command = ["-c", "core.quotePath=false", "diff", "--unified=0", "--no-ext-diff"]
    command += ["--no-color", "--src-prefix=a/", "--dst-prefix=b/", since]
    for line in git(*command).splitlines():
        if line.startswith("+++ "):
            # Git ends a name that holds a space with a tab.
            name = line.removeprefix("+++ ").removeprefix("b/").rstrip("\t")
        elif match := re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line):
            start = int(match[1])
            lines = range(start, start + int(match[2] or 1))
            found.setdefault(name, set()).update(lines)
    for name in git("ls-files", "--others", "--exclude-standard", "-z").split("\0"):
        if name in names:
            text = (ROOT / name).read_text(encoding="utf-8")
            found[name] = set(range(1, len(text.splitlines()) + 1))
    return {name: lines for name, lines in found.items() if name in names and lines}


def wanted_parts(folders: list[str]) -> set[str]:
    """What this run of devtools/validate tests: everything, one plugin, or what the changes can affect."""
    if one := os.environ.get("VALIDATE_PLUGIN_FOLDER"):
        return {part_of(f"{one}/", folders)}
    chosen = subprocess.run(
        [sys.executable, "devtools/lib/plugin-folders.py", "--to-test"],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    if chosen.returncode not in (0, NOTHING):
        sys.exit(chosen.returncode)
    selected = set(chosen.stdout.split())
    # The shared tests always count, because they start programs of the plugins too.
    return {part_of(f"{folder}/", folders) for folder in selected} | {"shared"}


def check(data: Path) -> int:
    folders = plugin_folders()
    names = product()
    parts = wanted_parts(folders)
    everything = parts >= {part_of(name, folders) for name in names}
    since = base()
    changed = changed_lines(since, names)
    tests = tests_for(parts)
    if not tests:
        print("this plugin has no pytest tests")
        return NOTHING
    tool_path = search_path()
    for part in sorted(parts):
        for program in PROGRAMS.get(part, ()):
            if not shutil.which(program, path=tool_path):
                print(
                    f"the tests of {part} need {program} (run devtools/install, or apt/brew install {program})",
                    file=sys.stderr,
                )
                return 1
    if run_tests(tests, data):
        return 1
    found = read_counts(data)
    limits = tomllib.loads((ROOT / LIMITS).read_text(encoding="utf-8"))
    problems = []

    ran = missed = 0
    open_lines = []
    for name, lines in sorted(changed.items()):
        if part_of(name, folders) not in parts:
            continue
        if name not in found:
            if name not in limits["unmeasured"]:
                problems.append(f"{name}: no test runs this changed file")
            continue
        ran += len(lines & found[name].ran)
        missed += len(lines & found[name].missed)
        if lines & found[name].missed:
            open_lines.append(f"  {name}: {ranges(lines & found[name].missed)}")
    if ran + missed:
        percent = 100 * ran / (ran + missed)
        print(
            f"changed lines: {percent:.1f}% of {ran + missed} (needed: {limits['changed']}%)"
        )
        if percent < limits["changed"]:
            problems.append(
                f"tests run only {percent:.1f}% of the changed lines. Not run:"
            )
            problems += open_lines

    if everything:
        floors = limits["floors"]
        rows: dict[str, list[Counts]] = {}
        for name in names:
            if name in found:
                rows.setdefault(part_of(name, folders), []).append(found[name])
            elif name not in limits["unmeasured"]:
                problems.append(
                    f"{name}: no test runs it. Add a test, or a line in unmeasured in {LIMITS}"
                )
        for name in limits["unmeasured"]:
            if name in found or name not in names:
                problems.append(
                    f"{LIMITS}: {name} is measured now or gone, so take it out of unmeasured"
                )
        for part, counts in sorted(rows.items()):
            percent = share(counts)
            floor = floors.get(part)
            print(f"{part}: {percent}% (floor {floor}%)")
            if floor is None:
                problems.append(f"{part} has no floor in {LIMITS}. It is at {percent}%")
            elif percent < floor:
                problems.append(
                    f"{part}: tests run {percent}% of it, below its floor of {floor}%"
                )
            elif percent >= floor + 2:
                print(
                    f"note: the floor of {part} in {LIMITS} can go up to {int(percent)}"
                )
        before = tomllib.loads(file_at(since, LIMITS))
        for part, floor in before.get("floors", {}).items():
            if part in rows and floors.get(part, 0) < floor:
                problems.append(
                    f"{part}: its floor went down from {floor}% to {floors.get(part, 0)}%"
                )
        if limits["changed"] < before.get("changed", 0):
            problems.append(
                f"the share for changed lines went down from {before['changed']}%"
            )
    if problems:
        print("coverage:", *problems, sep="\n", file=sys.stderr)
        print(
            "coverage: add tests. devtools/coverage PATH lists the lines that no test runs",
            file=sys.stderr,
        )
    return 1 if problems else 0


def gaps(paths: list[str], data: Path) -> int:
    folders = plugin_folders()
    chosen = []
    for name in product():
        if not paths or any(name == p or name.startswith(f"{p}/") for p in paths):
            chosen.append(name)
    if not chosen:
        print(f"coverage: no Python file to test in {' '.join(paths)}", file=sys.stderr)
        return 2
    parts = {part_of(name, folders) for name in chosen}
    if run_tests(tests_for(parts), data):
        return 1
    found = read_counts(data)
    rows = [(share([found[n]]) if n in found else 0.0, n) for n in chosen]
    for percent, name in sorted(rows, reverse=True):
        lines = ranges(found[name].missed) if name in found else "no test runs it"
        print(f"{percent:5}%  {name}  {lines}")
    print(f"together: {share([found[n] for n in chosen if n in found])}%")
    return 0


def main(args: list[str]) -> int:
    with tempfile.TemporaryDirectory(prefix="aidt-coverage-") as folder:
        if args == ["check"]:
            return check(Path(folder))
        if args[:1] == ["gaps"]:
            return gaps(args[1:], Path(folder))
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
