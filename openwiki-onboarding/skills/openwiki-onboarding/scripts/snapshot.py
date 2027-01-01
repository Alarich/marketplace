"""Build or verify a lossless, searchable snapshot of explicitly selected docs."""

from __future__ import annotations

import argparse
import codecs
import hashlib
import json
import re
import shutil
import stat
from pathlib import Path, PurePosixPath

HEADING = re.compile(rb"^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
FENCE = re.compile(rb"^ {0,3}(`{3,}|~{3,})(.*)")
LIST_ITEM = re.compile(rb"^ {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?= |$)")
THEMATIC_BREAK = re.compile(rb" {0,3}([*_-])(?: *\1){2,} *")
SUFFIXES = {".md", ".markdown", ".txt"}


def sections(data: bytes) -> list[dict]:
    """Partition LF/CRLF text at ATX headings outside top-level fences."""
    rows = []
    offset = 0
    start, first = 0, 1
    stack: list[tuple[int, str]] = []
    fence = b""
    list_indent = 0
    lines = data.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    for number, line in enumerate(lines, 1):
        content = line.rstrip(b"\r")
        if number == 1:
            content = content.removeprefix(codecs.BOM_UTF8)
        # A blank line can separate blocks belonging to the same list item.
        if not fence and content.strip():
            expanded = content.expandtabs(4)
            if list_indent and expanded.startswith(b" " * list_indent):
                offset += len(line) + 1
                continue
            list_indent = 0
            if not THEMATIC_BREAK.fullmatch(expanded) and (
                item := LIST_ITEM.match(expanded)
            ):
                rest = expanded[item.end() :]
                spaces = len(rest) - len(rest.lstrip(b" "))
                list_indent = item.end() + (spaces if 1 <= spaces <= 4 else 1)
        marker = FENCE.match(content)
        if fence:
            if marker:
                run, rest = marker.groups()
                if run.startswith(fence) and not rest.strip():
                    fence = b""
        elif marker and (marker[1].startswith(b"~") or b"`" not in marker[2]):
            fence = marker[1]
        elif match := HEADING.match(content):
            if offset > start:
                rows.append(section(stack, first, number - 1, start, offset))
            level = len(match[1])
            while stack and stack[-1][0] >= level:
                stack.pop()
            title = re.sub(rb"[ \t]+#+[ \t]*$", b"", match[2] or b"")
            stack.append((level, title.strip().decode("utf-8")))
            start, first = offset, number
        offset += len(line) + 1
    if data:
        rows.append(section(stack, first, len(lines), start, len(data)))
    return rows


def section(
    stack: list[tuple[int, str]], first: int, last: int, start: int, end: int
) -> dict:
    return {
        "path": [title for _, title in stack],
        "lines": [first, last],
        "bytes": [start, end],
    }


def source_path(root: Path, name: str) -> Path:
    relative = PurePosixPath(name)
    if (
        relative.as_posix() != name
        or "\\" in name
        or ":" in name
        or relative.is_absolute()
        or not relative.parts
        or any(part.startswith(".") for part in relative.parts)
        or relative.suffix.lower() not in SUFFIXES
    ):
        raise ValueError(
            f"expected a canonical repository-relative document path: {name!r}"
        )
    path = root
    for part in relative.parts:
        path /= part
        if path.is_symlink():
            raise ValueError(f"symlink in selected path: {name!r}")
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"selected document is not a regular file: {name!r}")
    return path


def expected_files(root: Path, names: list[str]) -> dict[str, bytes]:
    if not names or len(names) != len(set(names)):
        raise ValueError("the selection must contain one or more distinct paths")
    documents = {}
    files = {}
    for name in sorted(names):
        data = source_path(root, name).read_bytes()
        data.decode("utf-8")
        if b"\0" in data or b"\r" in data.replace(b"\r\n", b""):
            raise ValueError(
                f"expected UTF-8 text with LF or CRLF line endings: {name!r}"
            )
        files[f"files/{name}"] = data
        documents[name] = {
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "sections": sections(data),
        }
    index = json.dumps(
        {"format": 1, "documents": documents}, ensure_ascii=False, indent=2
    )
    files["index.json"] = (index + "\n").encode("utf-8")
    return files


def build(output: Path, files: dict[str, bytes]) -> None:
    output.mkdir(mode=0o700)
    try:
        for name, data in files.items():
            dest = output / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    except BaseException:
        shutil.rmtree(output)
        raise


def verify(output: Path, files: dict[str, bytes]) -> None:
    if output.is_symlink() or not output.is_dir():
        raise ValueError(f"expected a snapshot directory: {output}")
    actual = set()
    for path in output.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"unexpected entry: {path}")
        if path.is_file():
            actual.add(path.relative_to(output).as_posix())
    if actual != files.keys():
        raise ValueError(
            f"snapshot paths differ: missing={sorted(files.keys() - actual)}, extra={sorted(actual - files.keys())}"
        )
    for name, data in files.items():
        if (output / name).read_bytes() != data:
            raise ValueError(
                f"snapshot differs from the selected sources or expected index: {name}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "verify"))
    parser.add_argument("root", type=Path, help="repository source directory")
    parser.add_argument(
        "selection", type=Path, help="UTF-8 file of approved paths, one per line"
    )
    parser.add_argument(
        "output", type=Path, help="snapshot directory outside the repository"
    )
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve(strict=True)
        output = args.output.resolve()
        if output.is_relative_to(root) or args.output.is_symlink():
            raise ValueError(
                "the snapshot must be outside the repository and cannot be a symlink"
            )
        names = args.selection.read_text(encoding="utf-8").splitlines()
        files = expected_files(root, names)
        if args.action == "build":
            build(output, files)
        else:
            verify(output, files)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"{args.action}: {len(names)} documents in {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
