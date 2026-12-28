#!/usr/bin/env python3
"""Change the code in small ways and list the changes that no test notices. devtools/mutate starts it.

A changed program can do anything: a `not in` instead of an `in` can end every process or delete the wrong folder.
So each test runs in a sandbox of bubblewrap that sees only its own processes, has no network and can write only to
its copy of the repository and to an empty /tmp.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import copy
import os
import random
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Iterator, NamedTuple

import coverage
import measure

ROOT = measure.ROOT
MEMORY = 3 * 1024**3
SKIPPED = "no valid Python"
SWAPS: dict[type, type] = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.And: ast.Or,
    ast.Or: ast.And,
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
    ast.Mult: ast.FloorDiv,
    ast.FloorDiv: ast.Mult,
    ast.Div: ast.Mult,
    ast.Mod: ast.Mult,
}


class Change(NamedTuple):
    line: int
    statement: int
    start: int
    end: int
    text: str
    about: str


def is_text(node: ast.AST) -> bool:
    return isinstance(node, ast.JoinedStr) or (
        isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes))
    )


def variants(node: ast.AST) -> Iterator[ast.AST]:
    """The node, changed in one way at a time."""
    if isinstance(node, ast.Compare):
        for index, operator in enumerate(node.ops):
            new = copy.deepcopy(node)
            new.ops[index] = SWAPS[type(operator)]()
            yield new
    elif isinstance(node, ast.BoolOp):
        new = copy.deepcopy(node)
        new.op = SWAPS[type(node.op)]()
        yield new
    elif isinstance(node, ast.BinOp) and type(node.op) in SWAPS:
        if not (is_text(node.left) or is_text(node.right)):
            new = copy.deepcopy(node)
            new.op = SWAPS[type(node.op)]()
            yield new
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        yield node.operand
    elif isinstance(node, ast.Constant) and isinstance(node.value, (bool, int)):
        flip = isinstance(node.value, bool)
        yield ast.Constant(not node.value if flip else node.value + 1)
    elif isinstance(node, ast.Return) and node.value is not None:
        if not (isinstance(node.value, ast.Constant) and node.value.value is None):
            yield ast.Return(ast.Constant(None))
    elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
        yield ast.Pass()


def changes(source: bytes) -> list[Change]:
    """All changes of one file. Annotations and the start of the program are left alone."""
    starts = [0]
    for row in source.splitlines(keepends=True):
        starts.append(starts[-1] + len(row))
    found = []

    def visit(node: ast.AST, statement: int) -> None:
        if isinstance(node, ast.If) and "__name__" in ast.unparse(node.test):
            return
        if isinstance(node, ast.stmt):
            statement = node.lineno
        if isinstance(node, (ast.expr, ast.stmt)):
            start = starts[node.lineno - 1] + node.col_offset
            end = starts[(node.end_lineno or 0) - 1] + (node.end_col_offset or 0)
            old = " ".join(source[start:end].decode().split())
            for new in variants(node):
                text = ast.unparse(new)
                about = f"{old[:90]}  ->  {text[:90]}"
                if isinstance(new, ast.expr):
                    text = f"({text})"
                found.append(Change(node.lineno, statement, start, end, text, about))
        for field, value in ast.iter_fields(node):
            if field in ("annotation", "returns", "decorator_list", "type_params"):
                continue
            for child in value if isinstance(value, list) else [value]:
                if isinstance(child, ast.AST):
                    visit(child, statement)

    visit(ast.parse(source), 1)
    return sorted(found)


def sandbox(place: Path, tests: list[str], limit: float) -> tuple[bool, str]:
    """Run tests in a copy. Whether they passed, and what they printed."""
    python = Path(sys.executable)
    command = ["bwrap", "--die-with-parent", "--new-session", "--unshare-all"]
    command += [
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
    ]
    command += ["--bind", str(place), str(place), "--chdir", str(place)]
    command += [
        str(python),
        "-m",
        "pytest",
        "-x",
        "-q",
        "-p",
        "no:cacheprovider",
        *tests,
    ]
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("COVERAGE")
    }
    env |= {
        "PATH": f"{python.parent}:{env['PATH']}",
        "TMPDIR": "/tmp",
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    try:
        done = subprocess.run(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=limit,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"not done after {limit:.0f} seconds"
    return done.returncode == 0, done.stdout


def make_copies(folder: Path, number: int) -> list[Path]:
    """Copies of what Git has or would add, each a repository, since some tests ask Git."""
    names = measure.git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    places = [folder / f"copy-{index}" for index in range(number)]
    first = places[0]
    for name in filter(None, names.split("\0")):
        source, target = ROOT / name, first / name
        if source.is_symlink() or source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target, follow_symlinks=False)
    git = ["git", "-c", "user.name=mutate", "-c", "user.email=mutate@example.com"]
    git += ["-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"]
    # Upkeep in the background would change the folder while it is copied.
    git += ["-c", "maintenance.auto=false", "-c", "gc.auto=0"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "copy"]):
        subprocess.run([*git, *command], cwd=first, check=True)
    for place in places[1:]:
        shutil.copytree(first, place, symlinks=True)
    return places


def tests_by_line(data: Path) -> dict[str, dict[int, set[str]]]:
    """For each file, copies included, the tests that ran a line, and "" for its import."""
    counts = coverage.CoverageData(str(data / "counts"))
    counts.read()
    original = measure.copies()
    found: dict[str, dict[int, set[str]]] = {}
    for path in counts.measured_files():
        name = os.path.relpath(path, ROOT)
        rows = found.setdefault(original.get(name, name), {})
        for line, tests in counts.contexts_by_lineno(path).items():
            rows.setdefault(line, set()).update(tests)
    return found


def tests_of(rows: dict[int, set[str]], change: Change) -> tuple[str, ...]:
    """The tests to run for a change. None if no test reaches it."""
    # Python doesn't report every line of a long statement, but always its first one.
    ran = [rows[n] for n in (change.line, change.statement) if n in rows]
    if not ran:
        return ()
    tests = ran[0]
    # What ran at import, such as a constant, matters to every test that uses the file.
    if "" in tests:
        tests = set().union(*rows.values())
    return tuple(sorted(tests - {""}))


def can_sandbox() -> bool:
    """Without a sandbox a changed program could end your processes or delete your files."""
    probe = ["bwrap", "--ro-bind", "/", "/", "--unshare-all", "true"]
    return (
        shutil.which("bwrap") is not None
        and subprocess.run(probe, stderr=subprocess.DEVNULL, check=False).returncode
        == 0
    )


def main() -> int:
    parser = argparse.ArgumentParser(prog="devtools/mutate")
    parser.add_argument("--all", action="store_true")
    parser.add_argument(
        "--jobs", type=int, default=max(2, min(8, (os.cpu_count() or 2) // 2))
    )
    parser.add_argument("--sample", type=int, default=0)
    parser.add_argument("paths", nargs="*")
    args, unknown = parser.parse_known_args()
    if unknown or args.jobs < 1 or args.sample < 0:
        wrong = " ".join(unknown) or "--jobs or --sample"
        help_text = subprocess.run(
            [ROOT / "devtools/mutate", "--help"],
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        )
        print(
            f"devtools/mutate: unknown argument: {wrong}\n\n{help_text.stdout}",
            file=sys.stderr,
        )
        return 2

    names = measure.product()
    lines: dict[str, set[int]] | None = None
    if args.paths:
        chosen = [os.path.relpath(Path(path).resolve(), ROOT) for path in args.paths]
        for path in chosen:
            if not any(name == path or name.startswith(f"{path}/") for name in names):
                parser.error(
                    f"{path} is no Python file to test, and no folder with one"
                )
        names = [
            n for n in names if any(n == p or n.startswith(f"{p}/") for p in chosen)
        ]
    elif not args.all:
        lines = measure.changed_lines(measure.base(), names)
        names = [name for name in names if name in lines]
    if not names:
        print(
            "mutate: no line of the Python code has changed. Name a file, or use --all"
        )
        return 0

    if not can_sandbox():
        print(
            "devtools/mutate: bubblewrap is missing or may not make a sandbox here. "
            "On Linux: apt install bubblewrap",
            file=sys.stderr,
        )
        return 1

    # Read once, so that someone can go on editing the files during a long run.
    sources = {name: (ROOT / name).read_bytes() for name in names}
    work = [
        (n, c)
        for n in names
        for c in changes(sources[n])
        if lines is None or c.line in lines[n]
    ]
    if args.sample and args.sample < len(work):
        # The same sample every time, so that two runs can be compared.
        work = sorted(random.Random(0).sample(work, args.sample))
    print(
        f"{len(work)} changes in {len(names)} files. First the tests run without a change.",
        flush=True,
    )

    targets: dict[str, list[str]] = {name: [name] for name in names}
    for duplicate, name in measure.copies().items():
        if name in targets:
            targets[name].append(duplicate)
    resource.setrlimit(resource.RLIMIT_DATA, (MEMORY, MEMORY))
    with tempfile.TemporaryDirectory(prefix="aidt-mutate-", dir=cache()) as folder:
        data = Path(folder) / "data"
        data.mkdir()
        folders = measure.plugin_folders()
        parts = {measure.part_of(name, folders) for name in names}
        os.environ["DEVTOOLS_MUTATE"] = (
            "1"  # conftest.py then notes which test ran a line
        )
        if measure.run_tests(measure.tests_for(parts), data):
            print("mutate: the tests fail without any change", file=sys.stderr)
            return 1
        by_line = tests_by_line(data)
        places = make_copies(Path(folder), args.jobs)
        free = list(places)
        lock = threading.Lock()
        times: dict[tuple[str, ...], float] = {}

        def control(place: Path, tests: tuple[str, ...]) -> float | None:
            """How long these tests take in the sandbox without a change. None if they fail there."""
            with lock:
                if tests in times:
                    return times[tests]
            start = time.monotonic()
            passed, _ = sandbox(place, list(tests), 600)
            took = time.monotonic() - start if passed else None
            if took is not None:
                with lock:
                    times[tests] = took
            return took

        def attempt(job: tuple[str, Change]) -> str:
            name, change = job
            tests = tests_of(by_line.get(name, {}), change)
            if not tests:
                return "no test runs this line"
            with lock:
                place = free.pop()
            source = sources[name]
            changed = (
                source[: change.start] + change.text.encode() + source[change.end :]
            )
            try:
                compile(changed, name, "exec", dont_inherit=True)
                took = control(place, tests)
                if took is None:
                    return "its tests fail in the sandbox without a change"
                for target in targets[name]:
                    (place / target).write_bytes(changed)
                passed, _ = sandbox(place, list(tests), 10 + 4 * took)
                return "no test notices" if passed else ""
            except SyntaxError:
                return SKIPPED
            finally:
                for target in targets[name]:
                    (place / target).write_bytes(source)
                with lock:
                    free.append(place)

        noticed = skipped = 0
        # Each survivor is printed at once. A run that is stopped then loses nothing.
        with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
            for (name, change), result in zip(
                work, pool.map(attempt, work), strict=False
            ):
                if result == SKIPPED:
                    skipped += 1
                elif result:
                    print(
                        f"{name}:{change.line}: {result}\n    {change.about}",
                        flush=True,
                    )
                else:
                    noticed += 1
    print(f"mutate: tests noticed {noticed} of {len(work) - skipped} changes")
    return 0


def cache() -> Path:
    """Beside the pinned tools. Not in /tmp, which is empty in the sandbox."""
    folder = Path(sys.prefix).parent / "mutate"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


if __name__ == "__main__":
    sys.exit(main())
