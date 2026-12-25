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
KEY = re.compile(NAME + r"$|_auth$", re.I)
# A credential inside any text: a header, a command line option, or a URL with a login.
INLINE = re.compile(
    r"\b(?:bearer|basic)\s+[\w.~+/=-]{8,}"
    rf"|--?{NAME}[\s=]+[^\s-]"
    r"|://[^/@\s:]+:[^/@\s]+@",
    re.I,
)
# NAME = value. Numbers, booleans and values computed by a script are not credentials.
ASSIGNMENT = re.compile(
    rf"(?:{NAME}|_auth)[\"']?\s*[=:]\s*"
    # The whole value must be a number or a constant: "2024 summer" is a password.
    r"(?!([\"']?)(?:\d+(?:\.\d+)?|true|false|null|none)\1\s*[)}\]]*"
    r"(?:[,;](?:\s|$)|\s*(?:#|$)))"
    r"[\"']?[^\s\"'$({\[,;]",
    re.I,
)
# A secret name whose value is a list, a table or a text on the lines below it.
OPENING = re.compile(
    rf"(?:{NAME}|_auth)[\"']?\s*(?:[=:]\s*([\[{{(]|\"\"\"|\'\'\')|:\s*([|>&!].*)?$)",
    re.I,
)
SECTION = re.compile(r"\s*\[+([^\[\]$]+)\]+\s*(?:[#;].*)?$")
# In code only a quoted text, or a shell-style NAME=value, is a fixed value.
FIXED_IN_CODE = re.compile(
    rf"{NAME}[\"']?\s*[=:]\s*(?:\"[^\"$]+\"|'[^']+')|^\s*(?:export\s+)?{NAME}=[^\s\"'$(]",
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
        for key, item in value.items():
            named = secret or bool(KEY.search(key))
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
    for line in lines:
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
                prefix = re.match(r"\s*(?:-\s+)*", line)
                indent = prefix.end() if prefix else 0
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
