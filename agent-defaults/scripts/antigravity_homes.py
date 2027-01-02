"""Find Antigravity (agy) home directories on this machine."""

import os
from pathlib import Path


def _is_under(path, root):
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def antigravity_homes(explicit=False):
    """Return Antigravity home folders (each holds config/ inside).

    Supports standalone ~/.gemini, an explicit GEMINI_HOME override, and
    T3 Code provider instances under $T3CODE_HOME/userdata/providers/antigravity.
    When GEMINI_HOME points inside T3 Code's provider folder, also discover
    ~/.gemini and any sibling provider folders.
    """
    default = Path.home() / ".gemini"
    t3_root = (
        Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3").expanduser()
        / "userdata"
        / "providers"
        / "antigravity"
    )
    env_home = os.environ.get("GEMINI_HOME")
    chosen = Path(env_home).expanduser() if env_home else None
    if chosen is not None and not _is_under(chosen, t3_root):
        return [chosen] if (explicit or chosen.is_dir()) else []

    candidates = []
    if default.is_dir():
        candidates.append(default)
    if chosen is not None and (explicit or chosen.is_dir()):
        candidates.append(chosen)
    if t3_root.is_dir():
        for entry in sorted(t3_root.iterdir()):
            if entry.is_dir() and (entry / "config").is_dir():
                candidates.append(entry)

    result = []
    seen = set()
    for path in candidates:
        key = str(path.resolve())
        if key not in seen:
            seen.add(key)
            result.append(path)
    if explicit and not result:
        return [default]
    return result
