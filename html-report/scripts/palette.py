#!/usr/bin/env python3
"""Resolve the report palette and write it into a generated report or deck.

Stdlib only, Python 3.12+. Linux and macOS; Windows is not supported.

The palette is a CSS file holding one :root block of colour tokens. The plugin ships
the default at theme/palette.css. A user palette overrides it, looked up in order:

  $AI_DEV_TOOLS_CONFIG_HOME/report/palette.css
  ${XDG_CONFIG_HOME:-$HOME/.config}/ai-dev-tools/report/palette.css

A user palette may set only some tokens: `apply` writes the default block first and
the user block after it, so every token the user leaves out keeps its default.
"""

import os
import stat
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path

START = "/* palette.css start */"
END = "/* palette.css end */"
DEFAULT = Path(__file__).resolve().parent.parent / "theme" / "palette.css"

USAGE = """Usage: palette.py apply FILE.html   write the resolved palette between the palette markers in FILE
       palette.py path              print the palette file in effect
       palette.py init              copy the default palette to the user location (if absent) and print its path
       palette.py -h | --help

User palette: $AI_DEV_TOOLS_CONFIG_HOME/report/palette.css, else
${XDG_CONFIG_HOME:-$HOME/.config}/ai-dev-tools/report/palette.css. It may set only the
tokens it changes; the rest fall back to the plugin default.
"""


class PaletteError(Exception):
    pass


def candidates():
    """User palette locations, in lookup order."""
    paths = []
    base = os.environ.get("AI_DEV_TOOLS_CONFIG_HOME")
    if base:
        override = Path(base)
        if base == "~" or base.startswith("~/"):
            override = override.expanduser()
        if override.is_absolute():
            paths.append(override / "report" / "palette.css")
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not xdg.is_absolute():
        xdg = Path.home() / ".config"
    paths.append(xdg / "ai-dev-tools" / "report" / "palette.css")
    return paths


def user_palette():
    """The first user palette that exists, or None."""
    return next((p for p in candidates() if p.is_file()), None)


def in_effect():
    return user_palette() or DEFAULT


def _open_regular(path, flags):
    fd = os.open(path, flags | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PaletteError("%s must be a regular file" % path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read_user(path):
    with open(path, encoding="utf-8", opener=_open_regular) as source:
        text = source.read()
    if "<" in text:
        raise PaletteError(
            "%s contains '<'; a palette is plain CSS and may not hold markup" % path
        )
    if START in text or END in text:
        raise PaletteError("%s contains a palette marker comment; remove it" % path)
    return text


def resolved():
    """The CSS that goes between the markers: the default, then the user palette if there is one."""
    css = DEFAULT.read_text(encoding="utf-8").rstrip("\n")
    user = user_palette()
    if user:
        css += "\n/* user palette */\n" + _read_user(user).strip("\n")
    return css


class _FirstStyle(HTMLParser):
    def __init__(self):
        super().__init__()
        self.content = None
        self.style_position = None
        self.in_first_style = False

    def handle_starttag(self, tag, attrs):
        if tag == "style" and self.style_position is None:
            self.style_position = (*self.getpos(), len(self.get_starttag_text() or ""))
            self.in_first_style = True

    def handle_data(self, data):
        if self.in_first_style:
            self.content = data

    def handle_endtag(self, tag):
        if tag == "style":
            self.in_first_style = False


def apply(target):
    try:
        path = Path(target).resolve()
    except RuntimeError as exc:
        # Python before 3.13 raises RuntimeError for a symlink loop.
        raise PaletteError(str(exc)) from exc
    with open(path, encoding="utf-8", newline="", opener=_open_regular) as source:
        text = source.read()
        mode = stat.S_IMODE(os.fstat(source.fileno()).st_mode)
    style = _FirstStyle()
    style.feed(text)
    css = style.content or ""
    if (
        style.style_position is None
        or css.count(START) != 1
        or css.count(END) != 1
        or css.index(START) > css.index(END)
    ):
        raise PaletteError(
            "%s has no single '%s' ... '%s' block" % (target, START, END)
        )
    line, column, tag_length = style.style_position
    offset = sum(len(part) + 1 for part in text.split("\n")[: line - 1])
    offset += column + tag_length
    head = offset + css.index(START) + len(START)
    tail = offset + css.index(END)
    newline = "\r\n" if text.startswith("\r\n", head) else "\n"
    new = (
        text[:head]
        + newline
        + resolved().replace("\n", newline)
        + newline
        + text[tail:]
    )
    if new != text:
        fd, tmp = tempfile.mkstemp(prefix=".palette-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as replacement:
                replacement.write(new)
                replacement.flush()
                os.fchmod(replacement.fileno(), mode)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)


def init():
    user = user_palette() or candidates()[0]
    if user.is_file():
        sys.stderr.write("palette.py: %s already exists; left unchanged\n" % user)
    else:
        css = DEFAULT.read_text(encoding="utf-8")
        user.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=".palette-",
            dir=user.parent,
        ) as staged:
            staged.write(css)
            staged.flush()
            try:
                os.link(staged.name, user)
            except FileExistsError:
                if not user.is_file():
                    raise
    print(user)


def main(argv):
    if not argv:
        sys.stderr.write(USAGE)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd in ("-h", "--help"):
        sys.stdout.write(USAGE)
        return 0
    try:
        if cmd == "apply" and len(rest) == 1:
            apply(rest[0])
        elif cmd == "path" and not rest:
            print(in_effect())
        elif cmd == "init" and not rest:
            init()
        else:
            sys.stderr.write(USAGE)
            return 2
    except PaletteError as exc:
        sys.stderr.write("palette.py: %s\n" % exc)
        return 2
    except (OSError, UnicodeDecodeError) as exc:
        sys.stderr.write("palette.py: %s\n" % exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
