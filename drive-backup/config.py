#!/usr/bin/env python3
"""Settings for drive-backup: init, paths, doctor, and values for bin/drive-backup."""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "lib"))
import aidt_paths  # noqa: E402

PLUGIN = "drive-backup"
DEFAULTS = {
    "remote": "gdrive:drive-backup",
    "password_file": "",  # empty: <data folder>/password
    "sources": [],
    "exclude": [],
    "private": {"sources": [], "exclude": [], "sqlite": []},
    "recovery": {"settings": [], "crontab": False},
}
# Only things a package manager or build recreates. bin/drive-backup also skips tagged
# caches such as Rust target/ (CACHEDIR.TAG).
REINSTALLABLE = [
    "node_modules",
    "site-packages",
    ".pnpm-store",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".gradle",
    ".next",
    ".turbo",
    "models--*--*",  # Hugging Face downloads
]


class ConfigError(Exception):
    pass


def check(value, default, name, warnings):
    """Return value merged over default, after checking types against the default."""
    if isinstance(default, dict):
        if not isinstance(value, dict):
            raise ConfigError(f"{name or 'config'} must be an object")
        merged = copy.deepcopy(default)
        for key, item in value.items():
            label = f"{name}.{key}" if name else key
            if key in default:
                merged[key] = check(item, default[key], label, warnings)
            else:
                warnings.append(f"unknown key ignored: {label}")
        return merged
    if isinstance(default, list):
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item and "\n" not in item for item in value
        ):
            raise ConfigError(f"{name} must be a list of nonempty single-line strings")
        return value
    if type(value) is not type(default):
        raise ConfigError(f"{name} must be a {type(default).__name__}")
    return value


def load(path: Path):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"no config at {path}; run: drive-backup init") from None
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path}: {exc}") from None
    warnings: list[str] = []
    config = check(raw, DEFAULTS, "", warnings)
    if not config["remote"] or config["remote"].startswith("-"):
        raise ConfigError("remote must be an rclone path such as gdrive:my-backup")
    return config, warnings


def expand(value: str) -> str:
    return os.path.expanduser(value)


def password_file(config, path: Path) -> Path:
    if config["password_file"]:
        return aidt_paths.resolve_in(path.parent, config["password_file"])
    return aidt_paths.data_dir(PLUGIN) / "password"


def literal(path: Path) -> str:
    """Escape what restic reads as a pattern or a variable in an exclude file."""
    escaped = "".join("\\" + c if c in "[]*?\\" else c for c in str(path))
    return escaped.replace("$", "$$")


def pattern(value: str) -> str:
    """An exclude pattern of the user. restic would replace $RECYCLE by nothing."""

    def keep(match):
        return (
            match[0] if (match[1] or match[2] or "") in os.environ else "$" + match[0]
        )

    return re.sub(r"\$(?:(\w+)|\{(\w+)\})?", keep, expand(value))


def databases(config, path, stage):
    sources = [Path(expand(item)) for item in config["private"]["sqlite"]]
    if not sources:
        return []
    public = [path.parent / "recovery", stage.parent / "recovery-settings"]
    public.extend(
        Path.home() / item.removeprefix("~/") for item in config["recovery"]["settings"]
    )
    if any(
        not file.is_absolute()
        or file.resolve() != file
        or str(file).splitlines() != [str(file)]
        or str(file).strip() != str(file)
        or file.is_relative_to(folder.resolve())
        or folder.resolve().is_relative_to(stage)
        for file in [stage, *sources]
        for folder in public
    ):
        raise ConfigError(
            "private.sqlite needs absolute paths outside recovery without symlinks"
        )
    if len({file.name for file in sources}) != len(sources) or any(
        file.name.endswith(("-wal", "-shm", "-journal")) or file.is_relative_to(stage)
        for file in sources
    ):
        raise ConfigError(
            "private.sqlite needs distinct filenames outside staging. Keep auxiliary files separate."
        )
    # Older timers ignore private.sqlite. Their ordinary excludes must already protect the data.
    if config["sources"]:
        # A later negation can restore an excluded file. Count only the final literal rules.
        exclusions = set()
        for value in config["exclude"]:
            rule = pattern(value)
            if rule.lstrip().startswith(("!", "$")) or rule.splitlines() != [rule]:
                exclusions.clear()
            else:
                exclusions.add(rule)
        for file in [stage, *sources]:
            if any(
                literal(parent) in exclusions
                for parent in file.parents
                if parent != Path("/")
            ):
                continue
            suffixes = ("",) if file == stage else ("", "-wal", "-shm", "-journal")
            if any(literal(file) + suffix not in exclusions for suffix in suffixes):
                raise ConfigError(
                    "protect private.sqlite files, sidecars and staging in exclude before enabling backup"
                )
    return [str(file) for file in sources]


def settings(config, path: Path, *, reading=False):
    """Every value bin/drive-backup needs; lists become one file each, one item per line."""
    secret = password_file(config, path)
    # The key to the encrypted backup must never be in a backup, whatever the sources are.
    # The default place counts even when password_file names another one.
    default = aidt_paths.data_dir(PLUGIN) / "password"
    never = [
        literal(file) + end
        for file in {default, default.resolve(), secret, secret.resolve()}
        for end in ("", ".new")
    ]
    stage = aidt_paths.data_dir(PLUGIN) / "sqlite-exports"
    sqlite = [] if reading else databases(config, path, stage)
    never.extend(
        literal(Path(file)) + suffix
        for file in sqlite
        for suffix in ("", "-wal", "-shm", "-journal")
    )
    return {
        "sqlite": sqlite,
        "remote": config["remote"],
        "password_file": str(secret),
        "data": str(aidt_paths.data_dir(PLUGIN)),
        "recovery": str(path.parent / "recovery"),
        "crontab": "1" if config["recovery"]["crontab"] else "",
        "settings": config["recovery"]["settings"],
        "sources.repo": [expand(s) for s in config["sources"]],
        "exclude.repo": REINSTALLABLE
        + [pattern(s) for s in config["exclude"]]
        + never
        + [literal(stage)],
        "sources.private": [expand(s) for s in config["private"]["sources"]],
        "exclude.private": REINSTALLABLE
        + [pattern(s) for s in config["private"]["exclude"]]
        + never,
    }


def export(config, path: Path, target: Path, *, reading=False) -> None:
    for name, value in settings(config, path, reading=reading).items():
        text = (
            value if isinstance(value, str) else "".join(item + "\n" for item in value)
        )
        (target / name).write_text(text, encoding="utf-8")
    (target / "CONTENTS.md").write_text(contents(config), encoding="utf-8")


def tool_architecture(name: str) -> str:
    """Read the binary's ELF machine type without executing it or exposing its path."""
    found = shutil.which(name)
    if found:
        try:
            with Path(found).open("rb") as program:
                header = program.read(20)
        except OSError:
            return "unknown"
        if len(header) == 20 and header[:6] == b"\x7fELF\x02\x01":
            machine = int.from_bytes(header[18:20], "little")
            return {62: "x86_64", 183: "aarch64"}.get(machine, "unknown")
    return "unknown"


def contents(config) -> str:
    def block(items):
        return "".join(f"    {item}\n" for item in items) or "    (nothing)\n"

    return (
        "# What this backup contains\n\n`~` is the home folder of the computer that made it.\n\n"
        "## Bundled tools\n\n"
        f"restic: {tool_architecture('restic')}, rclone: {tool_architecture('rclone')}\n\n"
        "## repo (no password)\n\n" + block(config["sources"]) + "\n"
        "## private (encrypted)\n\n" + block(config["private"]["sources"]) + "\n"
        "## Left out\n\nBoth leave out files that can be installed or built again:\n\n"
        + block(REINSTALLABLE)
        + "\n"
        "Left out of repo:\n\n" + block(config["exclude"]) + "\n"
        "Left out of private:\n\n" + block(config["private"]["exclude"])
    )


def init(path: Path, force: bool) -> int:
    if (
        aidt_paths.source_checkout(ROOT)
        and aidt_paths.source_checkout(ROOT) in path.parents
    ):
        raise ConfigError("the config must stay outside the repository")
    if path.exists() and not force:
        raise ConfigError(f"{path} already exists; use --force to replace it")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(DEFAULTS, indent=2) + "\n", encoding="utf-8")
    data = aidt_paths.data_dir(PLUGIN)
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    print(
        f"wrote {path}\ndata folder: {data}\nAdd sources, then run: drive-backup doctor"
    )
    return 0


def paths(path: Path) -> int:
    print(f"config: {path}")
    print(f"data: {aidt_paths.data_dir(PLUGIN)}")
    print(f"recovery: {path.parent / 'recovery'}")
    if path.exists():
        config, _ = load(path)
        print(f"password: {password_file(config, path)}")
        print(f"remote: {config['remote']}")
    return 0


def doctor(path: Path) -> int:
    print(f"config: {path}")
    config, warnings = load(path)
    problems = []
    for key, default in DEFAULTS.items():
        if config[key] != default:
            print(f"changed from the default: {key}")
    for tool in ("restic", "rclone"):
        found = shutil.which(tool)
        print(f"{tool}: {found or 'missing'}")
        if not found:
            problems.append(f"install {tool}")
    if any(config["recovery"].values()) and not shutil.which("gitleaks"):
        problems.append("install gitleaks, or turn off both recovery settings")
    exports = settings(config, path)["sqlite"]
    if any(not Path(item).is_file() for item in exports):
        problems.append("check the files listed in private.sqlite")
    if not config["sources"] and not config["private"]["sources"] and not exports:
        problems.append("add at least one path to sources or private.sources")
    key_file = password_file(config, path)
    if (config["private"]["sources"] or exports) and not (
        key_file.is_file() and key_file.stat().st_size
    ):
        problems.append("run: drive-backup set-password")
    if key_file.exists() and key_file.stat().st_mode & 0o077:
        problems.append(
            f"others can read the password; run: chmod 600 {shlex.quote(str(key_file))}"
        )
    if shutil.which("rclone") and ":" in config["remote"]:
        name = config["remote"].split(":")[0]
        try:
            reply = subprocess.run(
                ["rclone", "lsf", "--max-depth", "1", f"{name}:"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            reached = reply.returncode == 0
        except subprocess.TimeoutExpired:
            reached = False
        print(f"{name}: {'reachable' if reached else 'not reachable'}")
        if not reached:
            problems.append(f"check the rclone remote with: rclone lsf {name}:")
    for text in warnings:
        print(f"warning: {text}")
    for text in problems:
        print(f"needed: {text}")
    print("not ready" if problems else "ok")
    return 1 if problems else 0


def main() -> int:
    aidt_paths.require_python()
    parser = argparse.ArgumentParser(prog="drive-backup")
    parser.add_argument("--config", type=Path)
    parser.add_argument(
        "command", choices=("init", "paths", "doctor", "export", "data")
    )
    parser.add_argument("target", nargs="?", type=Path)
    parser.add_argument("--read-only", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    path = (args.config or aidt_paths.default_config(PLUGIN)).expanduser().absolute()
    if args.command == "data":  # works without a config, for the failure alert
        print(aidt_paths.data_dir(PLUGIN))
        return 0
    if args.command == "init":
        return init(path, args.force)
    if args.command == "paths":
        return paths(path)
    if args.command == "doctor":
        return doctor(path)
    config, warnings = load(path)
    for text in warnings:
        print(f"drive-backup: {text}", file=sys.stderr)
    export(config, path, args.target, reading=args.read_only)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ConfigError, ValueError) as exc:
        print(f"drive-backup: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
