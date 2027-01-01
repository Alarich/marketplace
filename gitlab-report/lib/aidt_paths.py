"""Config and data locations shared by the ai-dev-tools plugins.

Copied by devtools/build from the marketplace's root lib/ into each plugin
that uses it; edit lib/aidt_paths.py there, not a plugin's copy.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR = "ai-dev-tools"


def require_python() -> None:
    if sys.version_info < (3, 12):
        raise SystemExit("Put Python 3.12 or newer on PATH as python3.")


def _absolute_env(name: str) -> Path | None:
    # The XDG spec says a relative value is invalid and must be ignored; the
    # overrides follow it, since a relative home would move with the cwd.
    raw = os.environ.get(name, "")
    if name.startswith("AI_DEV_TOOLS_") and (raw == "~" or raw.startswith("~/")):
        if not os.environ.get("HOME", "/").startswith("/"):
            return None
        raw = os.path.expanduser(raw)
    path = Path(raw)
    return path if path.is_absolute() else None


def _home() -> Path:
    home = Path.home()
    if not home.is_absolute() or os.environ.get("HOME") == "":
        raise ValueError(
            "Set HOME to an absolute directory or supply absolute storage homes"
        )
    return home


def config_home() -> Path:
    override = _absolute_env("AI_DEV_TOOLS_CONFIG_HOME")
    if override:
        return override
    xdg = _absolute_env("XDG_CONFIG_HOME")
    return (xdg or _home() / ".config") / APP_DIR


def data_home() -> Path:
    override = _absolute_env("AI_DEV_TOOLS_DATA_HOME")
    if override:
        return override
    xdg = _absolute_env("XDG_DATA_HOME")
    return (xdg or _home() / ".local" / "share") / APP_DIR


def config_dir(plugin: str) -> Path:
    return config_home() / plugin


def data_dir(plugin: str) -> Path:
    return data_home() / plugin


def default_config(plugin: str) -> Path:
    return config_dir(plugin) / "config.json"


def resolve_in(base: Path, value: str | os.PathLike[str]) -> Path:
    """Resolve a config path value; relative values are relative to ``base``."""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path(base) / path
    return path.resolve()


def source_checkout(tool_root: str | os.PathLike[str]) -> Path | None:
    """The marketplace checkout this plugin runs from, or None for an installed copy.

    Tools refuse to write config, data or reports inside the checkout so real
    local state can never end up in the public repo. An installed copy lives
    in a harness cache with no marketplace beside it, so there is nothing to
    protect.
    """
    parent = Path(tool_root).resolve().parent
    if (parent / ".claude-plugin" / "marketplace.json").is_file():
        return parent
    return None
