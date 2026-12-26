#!/usr/bin/env python3
"""Discard one Claude Code scratchpad on Linux, without waiting for large builds."""

from __future__ import annotations

import json
import os
import re
import stat
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(f"/tmp/claude-{os.getuid()}")
PROC = Path("/proc")
SESSION = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")


def busy(session: str, pad: Path) -> bool:
    """Leave inherited background jobs and mounted data alone."""
    for line in (PROC / "self/mountinfo").read_bytes().splitlines():
        target = line.split()[4]
        if target == bytes(pad) or target.startswith(bytes(pad) + b"/"):
            return True

    marker = b"CLAUDE_CODE_SESSION_ID=" + session.encode()
    for process in PROC.iterdir():
        if not process.name.isdecimal() or int(process.name) == os.getpid():
            continue
        try:
            if process.stat().st_uid != os.getuid():
                continue
            if marker in (process / "environ").read_bytes().split(b"\0"):
                return True
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            # Processes can exit during the scan or disable access to environ.
            continue
    return False


def detach() -> bool:
    """The client allows only 1.5 seconds, including startup and sibling hooks."""
    if os.fork():
        return False
    os.setsid()
    with open(os.devnull, "r+b") as null:
        for fd in range(3):
            os.dup2(null.fileno(), fd)
    return True


def cleanup(event: dict) -> None:
    if event.get("hook_event_name") != "SessionEnd":
        return
    session = event.get("session_id")
    transcript = event.get("transcript_path")
    if not isinstance(session, str) or not SESSION.fullmatch(session):
        return
    if not isinstance(transcript, str):
        return
    path = Path(transcript)
    project = path.parent.name
    if path.name != session + ".jsonl" or not re.fullmatch(r"[-a-zA-Z0-9_]+", project):
        return

    folder = ROOT
    for part in ("", project, session, "scratchpad"):
        folder /= part
        info = folder.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
        ):
            return

    before = folder.lstat()
    if not detach() or busy(session, folder):
        return
    if not os.path.samestat(before, folder.lstat()):
        return
    # Rename before deletion. A resumed session may immediately
    # create a fresh scratchpad. Never pass its reusable name to the worker.
    trash = Path(tempfile.mkdtemp(prefix=".autocleanup-", dir=ROOT))
    folder.rename(trash / "scratchpad")
    shutil.rmtree(trash)


if __name__ == "__main__" and sys.platform == "linux":
    try:
        payload = json.load(sys.stdin)
        if isinstance(payload, dict):
            cleanup(payload)
    except (OSError, ValueError):
        # No scratchpad, unavailable procfs or interrupted exit. Leave it to the OS.
        pass
