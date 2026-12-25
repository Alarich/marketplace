"""Shared by the devtools/validate.d/16-plugin-* items: the marketplace and the
plugin lists they check against."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Every plugin.json names these, and the marketplace owner is AUTHOR.
AUTHOR = {"name": "alarich", "url": "https://github.com/alarich"}
REPO_URL = "https://github.com/alarich/marketplace"
LICENSE = "MIT"
# Plugins that need setup: each reads <config home>/<name>/config.json and does
# not have enough usable defaults to start. It ships an executable bin/<name>
# (with init and doctor), a skill whose references/configuration.md explains
# every key, and the setup-consent hook. Plugins that work from code defaults
# do not need setup or a setup-check hook even if they have optional config.
CONFIGURED_PLUGINS = {
    "drive-backup",
    "mission-keeper",
    "skill-guard",
}
# These CLIs have optional JSON settings and must run before init.
DEFAULT_CLI_PLUGINS = {
    "aiusage",
    "session-archive",
    "session-analyzer",
    "topic-time",
    "github-report",
}
JSON_PLUGINS = CONFIGURED_PLUGINS | DEFAULT_CLI_PLUGINS
CLI_PLUGINS = (
    CONFIGURED_PLUGINS
    | DEFAULT_CLI_PLUGINS
    | {"agent-defaults", "ccc", "devtools-kit", "wsl-setup"}
)
# Commands for people only, which an agent does not need explained.
NO_SKILL_PLUGINS = {"ccc"}

# Plugins whose tool also takes its config from an environment variable; the
# hook must name it, or it would ask people who configured that way to set up.
CONFIG_ENV = {"mission-keeper": "MISSION_KEEPER_CONFIG"}


def load_json(path: Path, errors: list[str]) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        errors.append(f"{path.relative_to(ROOT)}: {exc}")
        return None


def marketplace_entries(errors: list[str]) -> list[dict] | None:
    """Return the marketplace's plugin entries, or None if it is malformed."""
    market = load_json(ROOT / ".claude-plugin" / "marketplace.json", errors)
    if not isinstance(market, dict) or not isinstance(market.get("plugins"), list):
        errors.append(
            ".claude-plugin/marketplace.json must be an object with a plugins list"
        )
        return None
    entries = [e for e in market["plugins"] if isinstance(e, dict)]
    if len(entries) != len(market["plugins"]):
        errors.append("marketplace plugins must all be objects")
    valid = []
    for entry in entries:
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.append("marketplace plugin name must be a nonempty string")
            continue
        valid.append(entry)
    return valid


def plugin_dirs(
    errors: list[str], entries: list[dict] | None = None
) -> list[tuple[str, Path]]:
    """Return (name, folder) for each marketplace plugin whose source is valid."""
    if entries is None:
        entries = marketplace_entries(errors) or []
    found = []
    for entry in entries:
        name = entry.get("name")
        source = entry.get("source", "")
        if not isinstance(source, str) or not source or "\0" in source:
            errors.append(f"{name}: source {source!r} is not a folder in this repo")
            continue
        try:
            plugin_dir = (ROOT / source).resolve()
            valid = plugin_dir.is_dir() and ROOT in plugin_dir.parents
        except (OSError, RuntimeError):  # Python 3.12 and older raise on a link loop.
            valid = False
        if not valid:
            errors.append(f"{name}: source {source!r} is not a folder in this repo")
            continue
        found.append((name, plugin_dir))
    return found


def report(errors: list[str]) -> int:
    for error in errors:
        print(f"    {error}", file=sys.stderr)
    return 1 if errors else 0
