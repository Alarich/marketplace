#!/usr/bin/env python3
"""Print the test files that the changed files can affect, one per line, for a test item of devtools/validate.

Usage: related_tests.py [--explain] [--all] [--changed FILE] PATTERN...
       related_tests.py --audit SELECTED FAILED
  --audit         compare two lists of repository-relative test files, one path per line.
                  Use the saved selection and the failures from the full run at the same revision.
                  Any failed test returns 1, including a failure the selection caught.
  PATTERN         which files are tests, such as 'tests/**/test_*.py' or 'src/**/*.test.ts'
  --changed FILE  a list of changed files. Default: $DEVTOOLS_CHANGED, which `devtools/validate --changed` sets.
                  Without either, every test is printed
  --all           print every test
  --explain       only say why each test was chosen

A test is related to a changed file when:
  1. it is that file
  2. its name contains the file's name: test_farm_retry.py for engine/farm.py
  3. it imports the file or names its path, itself or through other files that do
  4. it uses a function, class or constant whose lines changed
  5. it is in a group that is named like the file or its folder
  6. it says so in a comment `inputs: src/ *.toml`, for a test that searches folders or reads files by pattern
Then every test that shares a group with a chosen one is added. Groups are what the test system calls a group, marker,
tag, label or category, or a comment `group: NAME`. A changed file that leads to no test selects them all, because
nothing then says which ones are safe to leave out. The reasons go to stderr.
"""

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP_FOLDERS = {
    ".git",
    "node_modules",
    "vendor",
    "target",
    "dist",
    "build",
    "__pycache__",
    ".venv",
    "venv",
}
CODE = tuple(
    ".py .pyi .js .jsx .ts .tsx .mjs .cjs .mts .cts .vue .svelte .php .go .rs .java .kt .cs .rb .sh .bash .bats .swift "
    ".scala .c .h .cc .cpp .hpp .lua .ex .exs .dart".split()
)
BIGGEST = 1_000_000
# File names that say nothing on their own. The folder's name counts instead.
PLAIN = {"index", "main", "mod", "lib", "init", "__init__", "__main__", "app"}
TEST_WORDS = {"test", "tests", "spec", "specs", "unit", "it", "e2e", "integration"}
# Pytest's own markers, and those that describe how a test runs instead of what it is about.
NOT_GROUPS = {
    "parametrize",
    "skip",
    "skipif",
    "xfail",
    "usefixtures",
    "filterwarnings",
    "asyncio",
    "anyio",
    "timeout",
    "flaky",
    "django_db",
    "slow",
    "fast",
    "unit",
    "integration",
    "e2e",
    "smoke",
    "serial",
}
GROUPS = [
    re.compile(pattern, re.M)
    for pattern in (
        r"pytest\.mark\.(\w+)",
        r"@group[ \t]+([\w.-]+)",
        r"#\[Group\(\s*['\"]([\w.-]+)",
        r"@Tag\(\s*\"([\w.-]+)",
        r"\[(?:Test)?Category\(\s*\"([\w.-]+)",
        r"\[Trait\(\s*\"[Cc]ategory\"\s*,\s*\"([\w.-]+)",
        r"\btag:\s*\[?\s*['\"]@?([\w.-]+)",
        r"(?:test|it|describe)(?:\.\w+)*\(\s*['\"`][^'\"`\n]*?@([\w-]+)",
        r"^//go:build[ \t]+(\w+)[ \t]*$",
    )
]
GROUP_LISTS = re.compile(
    r"^\s*(?:#|//|\*|--)\s*(?:group|groups|bats test_tags|bats file_tags)\s*[:=]\s*(.+)$",
    re.M,
)
INPUTS = re.compile(r"^\s*(?:#|//|\*|--)\s*inputs:[ \t]*(.+)$", re.M)
IMPORT = re.compile(
    r"^\s*from\s+\S+\s+import\s+\([^)]*\)"
    r"|^\s*(?:from|import|use|using|require|include|mod|source|\.|export|pub|extern|library|load|package)\b.*$"
    r"|\b(?:require|import|include|require_once|include_once|import_module|require_relative)\s*\(?\s*['\"][^'\"]+['\"]"
    r"|\bfrom\s+['\"][^'\"]+['\"]",
    re.M,
)
WORD = re.compile(r"\w+")
PATHLIKE = re.compile(r"[\w@./-]*\w\.\w+|[\w.-]+(?:/[\w.-]+)+")
# ROOT / "tools" / "bin" / "run", and join("tools", "run") of Python and Node
JOINED = re.compile(
    r"(?:/\s*['\"][\w@./-]+['\"]\s*)+|\bjoin\((?:[^()'\"]*['\"][\w@./-]+['\"])+"
)
QUOTED = re.compile(r"['\"]([\w@./-]+)['\"]")
DEFINED = re.compile(
    r"^\s*(?:export\s+|default\s+|public\s+|private\s+|protected\s+|static\s+|abstract\s+|final\s+|async\s+|pub(?:\([^)]*\))?\s+|unsafe\s+)*"
    r"(?:def|class|function|fn|func|struct|enum|trait|interface|type|record|module|const|let|var)\s+(?:\([^)]*\)\s*)?(\w+)"
    r"|^([A-Z][A-Z0-9_]{3,})\s*=",
)


def broad_groups():
    path = ROOT / "devtools/lib/inputs.txt"
    found = set(NOT_GROUPS)
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("broad groups:"):
                found |= set(line.split("#")[0].split(":", 1)[1].split())
    return found


def all_files():
    try:
        listed = subprocess.run(
            [
                "git",
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
                "--full-name",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split("\0")
        return [name for name in listed if name and (ROOT / name).is_file()]
    except (OSError, subprocess.CalledProcessError):
        pass
    found = []
    for folder, folders, names in os.walk(ROOT):
        folders[:] = [
            name
            for name in folders
            if name not in SKIP_FOLDERS and not name.startswith(".")
        ]
        found += [
            (Path(folder) / name).relative_to(ROOT).as_posix()
            for name in names
            if not name.startswith(".")
        ]
    return found


def is_test(name, patterns):
    # fnmatch lets * span folders. '/**/' may also stand for no folder at all.
    return any(
        fnmatch.fnmatchcase(name, form)
        for pattern in patterns
        for form in (pattern, pattern.replace("**/", ""))
    )


def words(text):
    """The words of a name in lower case: splits snake_case, kebab-case, dots and camelCase."""
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [part.lower() for part in re.split(r"[^A-Za-z0-9]+", parts) if part]


def subject(name):
    """What a file is about, as words: its name, or its folder's if the name is a plain one like index."""
    path = Path(name)
    stem = path.name.split(".")[0] or path.name
    if stem in PLAIN and len(path.parts) > 1:
        stem = path.parts[-2]
    return [word for word in words(stem) if word not in TEST_WORDS]


def contains(outer, inner):
    size = len(inner)
    return size > 0 and any(
        outer[at : at + size] == inner for at in range(len(outer) - size + 1)
    )


def read(name):
    path = ROOT / name
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            return file.read(BIGGEST)
    except OSError:
        return ""  # a deleted file


def declared(text):
    return [name for line in INPUTS.findall(text) for name in line.split()]


def matches(name, patterns):
    return any(
        fnmatch.fnmatchcase(name, pattern + "*" if pattern.endswith("/") else pattern)
        for pattern in patterns
    )


def groups_of(text, broad):
    found = {
        match.group(1).lower() for pattern in GROUPS for match in pattern.finditer(text)
    }
    for match in GROUP_LISTS.finditer(text):
        found |= {name.lower() for name in re.split(r"[\s,]+", match.group(1)) if name}
    return found - broad


class Tree:
    """Which file uses which other file, by name. Two files with one name count as one: more tests, not fewer."""

    def __init__(self, names):
        self.text = {}
        self.importers, self.mentions, self.paths = {}, {}, {}
        for name in names:
            # Programs can have no ending, such as bin/tool.
            if name.endswith(CODE) or "." not in Path(name).name:
                text = read(name)
                if name.endswith(CODE) or text.startswith("#!"):
                    self.text[name] = text
        for name, text in self.text.items():
            lines = " ".join(match.group(0) for match in IMPORT.finditer(text))
            for word in set(WORD.findall(lines)):
                self.importers.setdefault(word, set()).add(name)
            for word in set(WORD.findall(text)):
                self.mentions.setdefault(word, set()).add(name)
            built = {
                "/".join(part.strip("/") for part in QUOTED.findall(match.group(0)))
                for match in JOINED.finditer(text)
            }
            for word in built | set(PATHLIKE.findall(text)):
                self.paths.setdefault(word.strip("./"), set()).add(name)
                self.paths.setdefault(word.rsplit("/", 1)[-1], set()).add(name)

    def users(self, name):
        path = Path(name)
        stem = path.name.split(".")[0]
        plain = stem in PLAIN
        if plain and len(path.parts) > 1:
            stem = path.parts[-2]
        found = self.importers.get(stem, set()) | self.paths.get(name, set())
        if not plain and len(path.name) > 4:
            found = found | self.paths.get(path.name, set())
        # A class file such as Invoice.php can be used without an import.
        if re.match(r"[A-Z][a-z]+", stem):
            found = found | self.mentions.get(stem, set())
        if name.endswith(".go"):  # one folder is one package
            folder = path.parent
            found = found | {
                other
                for other in self.text
                if other.endswith("_test.go") and Path(other).parent == folder
            }
        return sorted(found - {name})


def changed_symbols(names):
    """{name of a changed function, class or constant: file}. Needs Git; without it there are none."""
    found = {}
    base = os.environ.get("DEVTOOLS_BASE") or "HEAD"
    code = [name for name in names if name.endswith(CODE)]
    if not code:
        return found
    diff = subprocess.run(
        ["git", "-c", "core.quotePath=false", "diff", "-U0", "--no-renames"]
        + ["--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", base, "--", *code],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    ).stdout
    current = ""
    for line in diff.splitlines():
        if line.startswith(("+++ b/", "--- a/")):
            current = line[6:].rstrip(
                "\t"
            )  # Git ends a name that holds a space with one
            continue
        if line.startswith("@@"):
            line = "+" + line.split("@@", 2)[-1].strip()
        if line[:1] in "+-":
            match = DEFINED.match(line[1:])
            name = match and (match.group(1) or match.group(2))
            if name and len(name) > 4 and name.lower() not in TEST_WORDS:
                found.setdefault(name, current)
    return found


def related(changed, tests, tree, broad):
    """{test: reason}, and the changed file that leads to no test if there is one."""
    chosen = {}
    groups = {test: groups_of(read(test), broad) for test in tests}
    inputs = {test: declared(read(test)) for test in tests}
    symbols = changed_symbols([name for name in changed if name not in tests])
    test_words = {
        test: set(WORD.findall(tree.text.get(test) or read(test))) for test in tests
    }
    lost = None
    for name in changed:
        hits = {}
        if name in groups:
            hits[name] = "it changed"
        elif is_shared_by_folder(name):
            folder = Path(name).parent.as_posix()
            for test in tests:
                if folder == "." or test.startswith(folder + "/"):
                    hits[test] = f"{name} serves its folder"
        about = subject(name)
        reached, queue = {name: name}, [name]
        while queue:
            current = queue.pop(0)
            for user in tree.users(current):
                if user not in reached:
                    reached[user] = current
                    queue.append(user)
        for test in tests:
            if test in hits:
                continue
            if matches(name, inputs[test]):
                hits[test] = f"names {name} as input"
            elif name not in groups and contains(subject(test), about):
                hits[test] = f"named like {name}"
            elif test in reached:
                through = reached[test]
                hits[test] = f"uses {name}" + (
                    f" through {through}" if through != name else ""
                )
            elif name not in groups:
                near = {"-".join(about), "_".join(about)}
                near |= {part.lower() for part in Path(name).parts[:-1]}
                if groups[test] & near:
                    hits[test] = (
                        f"group {sorted(groups[test] & near)[0]} is named like {name}"
                    )
        for symbol, source in symbols.items():
            if source == name:
                for test in tests:
                    if test not in hits and symbol in test_words[test]:
                        hits[test] = f"names {symbol}, which changed in {name}"
        if not hits:
            lost = lost or name
        for test, reason in hits.items():
            chosen.setdefault(test, reason)
    wanted = {}
    for test in chosen:
        for group in groups[test]:
            wanted.setdefault(group, test)
    for test in tests:
        shared = sorted(groups[test] & set(wanted))
        if test not in chosen and shared:
            chosen[test] = f"group {shared[0]}, like {wanted[shared[0]]}"
    return chosen, lost


def is_shared_by_folder(name):
    base = Path(name).name
    return base == "conftest.py" or bool(
        re.match(
            r"(setup|global-setup|jest\.setup|vitest\.setup|bootstrap|test_helper)\.",
            base,
        )
    )


def audit(selected, failed):
    """Compare the actual lists without running selection again on a different tree."""

    def paths(path):
        files = set()
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if not line:
                continue
            if "::" in line:
                raise ValueError(
                    f"expected a test file in {path}, remove the :: test ID suffix"
                )
            name = Path(line)
            if name.is_absolute() or ".." in name.parts or not name.parts:
                raise ValueError(f"expected a repository-relative test path in {path}")
            files.add(name.as_posix())
        return files

    chosen, failures = paths(selected), paths(failed)
    missed = failures - chosen
    print(
        f"{len(chosen)} selected, {len(failures)} failed, {len(missed)} missed"
        f" (test files)",
        file=sys.stderr,
    )
    for test in sorted(missed):
        print(
            f"  missed {test}: declare the dependency with an inputs: comment or a shared group",
            file=sys.stderr,
        )
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("patterns", nargs="*", metavar="PATTERN")
    parser.add_argument("--audit", nargs=2, metavar=("SELECTED", "FAILED"))
    parser.add_argument("--changed")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--explain", action="store_true")
    args = parser.parse_args()
    if args.audit:
        if args.patterns or args.changed is not None or args.all or args.explain:
            parser.error(
                "--audit takes only the saved selection and the full-run failure list"
            )
        try:
            return audit(*args.audit)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    if not args.patterns:
        parser.error("at least one test pattern is required")
    if args.changed is None:
        args.changed = os.environ.get("DEVTOOLS_CHANGED")
    names = all_files()
    tests = sorted(name for name in names if is_test(name, args.patterns))
    if not tests:
        print(
            f"related_tests: no file matches {' '.join(args.patterns)}", file=sys.stderr
        )
        return 1
    if args.all or not args.changed:
        chosen = dict.fromkeys(tests, "no list of changed files")
    else:
        changed = Path(args.changed).read_text(encoding="utf-8").split("\n")
        changed = [name for name in changed if name]
        chosen, lost = related(changed, tests, Tree(names), broad_groups())
        if lost:
            print(
                f"all {len(tests)} test files: no test is related to {lost}",
                file=sys.stderr,
            )
            chosen = dict.fromkeys(tests, f"nothing is related to {lost}")
        else:
            print(
                f"{len(chosen)} of {len(tests)} test files are related to the changes",
                file=sys.stderr,
            )
            for test in sorted(chosen):
                print(f"  {test}: {chosen[test]}", file=sys.stderr)
    if not args.explain:
        print(*sorted(chosen), sep="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
