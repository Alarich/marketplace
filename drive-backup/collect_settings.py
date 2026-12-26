#!/usr/bin/env python3
"""Copy the settings under recovery.settings, without keys, for setting up a new computer.

Usage: collect_settings.py FOLDER, where FOLDER holds the values written by config.py export.

Values that look like credentials are removed. gitleaks then checks the result, and a file
in which it still finds something is left out.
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

NAME = r"[\w-]*(?:token|secret|password|passwd|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|authorization)[\w-]*"
# "pass" and "pwd" only as a word of their own: not in "bypass" or "compass".
SHORT = r"(?:[\w-]*[_-])?(?:pass|pwd)|(?-i:[\w-]*[a-z0-9](?:Pass|Pwd))"
SECRET = rf"(?:{NAME}|_auth|(?<![\w-])(?:{SHORT}))"
KEY = re.compile(SECRET + r"$", re.I)
# The start of a fixed value. "$NAME" and $(command) are not one, but '$abc' is.
VALUE = r"(?:[\"']?[^\s\"'$({\[,;]|'\$(?![{(]|(?-i:[A-Z_][A-Z0-9_]*)'))"
# A credential inside any text: a header, a command line option, or a URL with a login.
INLINE = re.compile(
    r"\b(?:bearer|basic)\s+[\w.~+/=-]{8,}"
    rf"|--?{NAME}[\s=]+[^\s-]"
    rf"|(?<![\w-])--?(?:{SHORT})[\s=]+[^\s-]"
    r"|://[^/@\s:]+:[^/@\s]+@"
    # Match curl login options and config entries, excluding numeric user and group IDs.
    # Other programs have a -u too, so only after "curl" or at the start of a line.
    r"|(?:\bcurl\b.*?\s|(?:^|\n)\s*)(?:-[a-z]*u\s*|(?:--)?(?:proxy-)?user[\s=:]+)"
    r"[\"']?(?!\d+:\d+\b)[^\s:\"'$/]+:[^\s:\"'$/]"
    # .netrc: login ann password key
    r"|^\s*(?:(?:machine|login|user|account|port)\s+\S+\s+|default\s+)*"
    r"(?:password|passwd)\s+[^\s=:]"
    # fish and csh: set -gx NAME key
    rf"|^\s*(?:set|setenv)\s+(?:-\S+\s+)*{SECRET}\s+{VALUE}"
    # XML: <password>key</password> and <add key="password" value="key"/>
    rf"|<{SECRET}(?:\s[^>]*)?>[^<]*[^\s<][^<]*</"
    rf"|\b(?:key|name)=[\"']{SECRET}[\"'][^>]*\bvalue=[\"'][^\"']"
    # {name: PASSWORD, value: key}
    rf"|\b(?:key|name)[\"']?\s*:\s*[\"']?{SECRET}[\"']?\s*,\s*[\"']?value[\"']?\s*:",
    re.I,
)
# NAME = value. Numbers, booleans and values computed by a script are not credentials.
ASSIGNMENT = re.compile(
    rf"{SECRET}[\"']?\s*[=:]\s*"
    # The whole value must be a number or a constant: "2024 summer" is a password.
    r"(?!([\"']?)(?:\d+(?:\.\d+)?|true|false|null|none)\1\s*[)}\]]*"
    r"(?:[,;](?:\s|$)|\s*(?:#|$)))"
    rf"{VALUE}",
    re.I,
)
# A secret name whose value is a list, a table or a text on the lines below it.
OPENING = re.compile(
    rf"{SECRET}[\"']?\s*(?:[=:]\s*([\[{{(]|\"\"\"|\'\'\')|:\s*([|>&!].*)?$)",
    re.I,
)
# A list of names and values: "name: PASSWORD", and "value: key" on a line below it.
NAMED = re.compile(
    rf"\s*(?:-\s+)*[\"']?(?:key|name)[\"']?\s*[=:]\s*[\"']?{SECRET}[\"']?\s*,?\s*$",
    re.I,
)
ITS_VALUE = re.compile(r"\s*(?:-\s+)*[\"']?value[\"']?\s*[=:]", re.I)
XML_OPENING = re.compile(rf"<({SECRET})(?:\s[^>]*)?>$", re.I)  # or "<your-token>"
SECTION = re.compile(r"\s*\[+([^\[\]$]+)\]+\s*(?:[#;].*)?$")
# In code only a quoted text, also in a list, or a shell-style NAME=value, is a fixed value.
FIXED_IN_CODE = re.compile(
    rf"{SECRET}[\"']?\s*(?::\s*[\w.\[\], |]+=|[=:])\s*[\[(]?\s*"
    r"(?:[rbu]{0,2}(?:\"[^\"$]+\"|'[^']+')|[rf]{1,2}(?:\"[^\"{]|'[^'{]))"
    rf"|^\s*(?:export\s+)?{SECRET}=[^\s\"'$(]"
    rf"|^\s*(?:set|setenv)\s+(?:-\S+\s+)*{SECRET}\s+{VALUE}",
    re.I | re.M,
)
CODE = {".py", ".sh", ".js", ".mjs", ".ts"}


def say(text: str) -> None:
    print(text, file=sys.stderr)


def is_secret(text: str) -> bool:
    return bool(INLINE.search(text) or ASSIGNMENT.search(text))


def clean_json(value, removed: list[str], secret: bool = False):
    """Drop texts that look like credentials, and every text below a key named like one."""
    if isinstance(value, dict):
        kept = {}
        # {"name": "PASSWORD", "value": "key"}
        pair = any(
            isinstance(value.get(name), str) and KEY.search(value[name])
            for name in ("name", "key")
        )
        for key, item in value.items():
            named = secret or bool(KEY.search(key)) or (pair and key == "value")
            if isinstance(item, str) and item and (named or is_secret(item)):
                removed.append(key)
            else:
                kept[key] = clean_json(item, removed, named)
        return kept
    if isinstance(value, list):
        kept_items = []
        hide_next = False
        for item in value:
            text = item if isinstance(item, str) else ""
            if hide_next or (secret and text) or is_secret(text):
                removed.append("list item")
                hide_next = False
                continue
            # ["--password", "value"]
            hide_next = bool(re.match(rf"--?{NAME}$", text, re.I))
            kept_items.append(clean_json(item, removed, secret))
        return kept_items
    return value


def clean_lines(lines: list[str]) -> list[str]:
    """Drop lines that set a credential, and whole blocks below a name like one."""
    kept = []
    section = False  # inside [secrets]
    depth = 0  # open brackets of a list or table
    quote = ""  # the closing quotes of a text over several lines
    indent = -1  # of the YAML key that the block belongs to
    named = False  # after "name: PASSWORD"
    for number, line in enumerate(lines):
        text = line.strip()
        bare = re.sub(r"\"[^\"]*\"|'[^']*'", "", text)
        balance = sum(bare.count(c) for c in "[{(") - sum(bare.count(c) for c in ")}]")
        if quote:
            quote = "" if quote in text else quote
            continue
        if depth > 0:
            depth += balance
            continue
        if indent >= 0 and text:
            start = len(line) - len(line.lstrip())
            if start > indent or (start == indent and text.startswith("- ")):
                continue
            indent = -1
        prefix = re.match(r"\s*(?:-\s+)*", line)
        start = prefix.end() if prefix else 0
        if named and ITS_VALUE.match(line):
            named = False
            indent = start
            continue
        named = bool(NAMED.match(line)) or (
            named and text != "" and not text.startswith("-")
        )
        tag = XML_OPENING.match(text)
        if tag and any(f"</{tag[1]}" in later for later in lines[number + 1 :]):
            quote = f"</{tag[1]}"
            continue
        header = SECTION.match(line)
        if header:
            section = any(
                KEY.search(part.strip(" \"'")) for part in re.split(r"[.\s]", header[1])
            )
        if section and text:
            continue
        opening = None if text.startswith(("#", ";")) else OPENING.search(line.rstrip())
        if opening:
            if opening[1] in ('"""', "'''"):
                quote = "" if text.count(opening[1]) > 1 else opening[1]
            elif opening[1]:
                depth = max(0, balance)
            else:
                indent = start
            continue
        if not is_secret(line):
            kept.append(line)
    return kept


def clean(path: Path, name: str) -> None:
    """Remove credentials from one copied file, or the whole file if that would break it."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return  # gitleaks still checks it
    if path.suffix == ".md":
        return  # instructions, which talk about keys; gitleaks still checks them
    if path.suffix == ".json":
        try:
            data = json.loads(text)
        except ValueError:
            pass
        else:
            removed: list[str] = []
            data = clean_json(data, removed)
            if removed:
                path.write_text(
                    json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
                say(f"Removed from {name}: {', '.join(sorted(set(removed)))}")
            return
    if path.suffix in CODE or (text.startswith("#!") and path.name != "crontab"):
        if FIXED_IN_CODE.search(text) or INLINE.search(text):
            path.unlink()
            say(f"Left out, may hold a key: {name}")
        return
    lines = text.splitlines(keepends=True)
    kept = clean_lines(lines)
    if len(kept) != len(lines):
        path.write_text("".join(kept), encoding="utf-8")
        say(f"Removed {len(lines) - len(kept)} lines that may hold a key from {name}")


def copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True)
    else:
        shutil.copy2(
            source, target
        )  # follows a link, such as one into a dotfiles folder
    # The copy of a read-only folder or file must still change.
    for path in (target, *target.rglob("*")):
        if not path.is_symlink():
            path.chmod(path.stat().st_mode | (0o700 if path.is_dir() else 0o600))


def main() -> int:
    values = Path(sys.argv[1])
    wanted = (values / "settings").read_text(encoding="utf-8").splitlines()
    with_crontab = bool((values / "crontab").read_text(encoding="utf-8"))
    target = Path((values / "data").read_text(encoding="utf-8")) / "recovery-settings"
    if not wanted and not with_crontab:
        return 0
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".recovery-") as temp:
        new = Path(temp) / "new"
        new.mkdir()
        for item in wanted:
            relative = Path(item[2:] if item.startswith("~/") else item)
            if relative.is_absolute() or ".." in relative.parts:
                raise SystemExit(
                    f"recovery.settings must be inside the home folder: {item}"
                )
            source = Path.home() / relative
            if source.exists():
                copy(source, new / relative)
            else:
                say(f"Not found: {item}")
        if with_crontab:
            listed = subprocess.run(
                ["crontab", "-l"], capture_output=True, text=True, check=False
            )
            if listed.returncode == 0:
                (new / "crontab").write_text(listed.stdout, encoding="utf-8")
            elif (target / "crontab").exists():
                shutil.copy2(target / "crontab", new / "crontab")
        # Drive and browser downloads do not keep links.
        files = []
        for folder, folders, names in os.walk(new):
            for name in folders + names:
                path = Path(folder) / name
                if path.is_symlink():
                    path.unlink()
                elif path.is_file():
                    files.append(path)
        if not files:
            raise SystemExit(
                "none of the listed settings exist; the previous copies are kept"
            )
        for path in files:
            clean(path, str(path.relative_to(new)))
        report = Path(temp) / "gitleaks.json"
        subprocess.run(
            ["gitleaks", "detect", "--no-git", "--source", str(new), "--no-banner"]
            + ["--log-level", "error", "--redact", "--exit-code", "0"]
            + ["--report-format", "json", "--report-path", str(report)],
            check=True,
        )
        for name in {finding["File"] for finding in json.loads(report.read_text())}:
            path = Path(name)
            say(f"Left out, may hold a key: {path.relative_to(new)}")
            path.unlink()
        if target.exists():
            target.rename(Path(temp) / "old")
        new.rename(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
