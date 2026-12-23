"""Recognize top-level ATX headings in repository documentation."""

from __future__ import annotations

import re
from collections.abc import Iterator

_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_CODE_OR_COMMENT = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)|<!--")
_LIST_ITEM = re.compile(r"^ {0,3}(?:[-+*]|[0-9]{1,9}[.)])[ \t]+")
_ITEM_PREFIX = re.compile(r"^[ \t]*(?:(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)*")
_CLOSING_HASHES = re.compile(r"(?:^|[ \t]+)#+[ \t]*$")


def _scan(text: str) -> Iterator[tuple[int, str, str]]:
    """Yield numbered lines with their kind, omitting comments and closing fences.

    Kinds: "fence" (the info string of an opening fence), "code" (a line inside
    the fence), "text" (visible prose) and "top" (prose that starts its line
    outside any list, so it can be a top-level heading).
    """
    fence = ""
    comment = False
    list_indent = 0
    for line_number, line in enumerate(text.splitlines()):
        columns = line.expandtabs(4)
        indent = len(columns) - len(columns.lstrip(" "))
        if fence:
            # Text left of a list item's content ends the item and its fence.
            if not line.strip() or indent >= list_indent:
                fenced = _FENCE.match(line.lstrip() if list_indent else line)
                if fenced:
                    marker, rest = fenced.groups()
                    if marker.startswith(fence) and not rest.strip():
                        fence = ""
                        continue
                yield line_number, "code", line
                continue
            fence = ""
        kind = "text"
        if not comment:
            if line.strip() and (not list_indent or indent < list_indent):
                item = _LIST_ITEM.match(line)
                list_indent = item.end() if item else 0
            fenced = _FENCE.match(_ITEM_PREFIX.sub("", line) if list_indent else line)
            if fenced:
                marker, rest = fenced.groups()
                if marker[0] == "~" or "`" not in rest:
                    fence = marker
                    yield line_number, "fence", rest.strip()
                    continue
            # A line that starts with a comment is an HTML block, not a heading.
            if not list_indent and not line.lstrip().startswith("<!--"):
                kind = "top"
        visible = ""
        while line:
            if comment:
                _, close, line = line.partition("-->")
                if not close:
                    break
                comment = False
            else:
                token = _CODE_OR_COMMENT.search(line)
                if token is None:
                    visible += line
                    break
                visible += line[: token.start()]
                if token.group(1):
                    visible += token[0]
                else:
                    comment = True
                line = line[token.end() :]
        yield line_number, kind, visible


def visible_lines(text: str) -> Iterator[tuple[int, str]]:
    """Yield numbered lines a reader sees: prose and fenced code, not comments."""
    for line_number, kind, line in _scan(text):
        if kind != "fence":
            yield line_number, line


def prose_lines(text: str) -> Iterator[tuple[int, str]]:
    """Yield numbered Markdown lines outside fenced code, omitting comments."""
    for line_number, kind, line in _scan(text):
        if kind in ("text", "top"):
            yield line_number, line


def code_blocks(text: str) -> list[tuple[str, str]]:
    """Return the info string and contents of each fenced code block."""
    blocks: list[tuple[str, list[str]]] = []
    for _, kind, line in _scan(text):
        if kind == "fence":
            blocks.append((line, []))
        elif kind == "code":
            blocks[-1][1].append(line)
    return [(info, "\n".join(lines)) for info, lines in blocks]


def atx_headings(text: str) -> Iterator[tuple[int, int, str]]:
    """Yield zero-based line numbers, levels and visible titles."""
    for line_number, kind, line in _scan(text):
        match = _ATX.match(line) if kind == "top" else None
        if match:
            hashes, title = match.groups()
            yield line_number, len(hashes), _CLOSING_HASHES.sub("", title or "").strip()
