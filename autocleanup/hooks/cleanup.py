#!/usr/bin/env python3
"""Manage session temporary directories and Claude scratchpads on Linux."""

from __future__ import annotations

import json
import os
import re
import stat
import shutil
import sys
import tempfile
from pathlib import Path

TEMP = Path(f"/tmp/autocleanup-{os.getuid()}")
ROOT = Path(f"/tmp/claude-{os.getuid()}")
PROC = Path("/proc")
SESSION = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")


def busy(session: str, pad: Path) -> bool:
    """Leave inherited background jobs and mounted data alone."""
    for line in (PROC / "self/mountinfo").read_bytes().splitlines():
        target = line.split()[4]
        if target == bytes(pad) or target.startswith(bytes(pad) + b"/"):
            return True

    markers = {b"TMPDIR=" + bytes(pad), b"CLAUDE_CODE_SESSION_ID=" + session.encode()}
    for process in PROC.iterdir():
        if not process.name.isdecimal() or int(process.name) == os.getpid():
            continue
        try:
            if process.stat().st_uid != os.getuid():
                continue
            if markers.intersection((process / "environ").read_bytes().split(b"\0")):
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


def safe(folder: Path) -> bool:
    info = folder.lstat()
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and not info.st_mode & 0o022
    )


def scratchpad(session: str, transcript: object) -> Path | None:
    if not isinstance(transcript, str):
        return None
    path = Path(transcript)
    project = path.parent.name
    if path.name != session + ".jsonl" or not re.fullmatch(r"[-a-zA-Z0-9_]+", project):
        return None
    folder = ROOT
    for part in ("", project, session, "scratchpad"):
        folder /= part
        if not safe(folder):
            return None
    return folder


def start(folder: Path, client: str) -> None:
    TEMP.mkdir(mode=0o700, exist_ok=True)
    if not safe(TEMP):
        return
    folder.mkdir(mode=0o700, exist_ok=True)
    if not safe(folder):
        return
    # Refresh the lease when a conversation resumes during an exit scan.
    os.utime(folder, follow_symlinks=False)
    if client == "pi":
        print(folder)
    elif client == "claude" and os.environ.get("CLAUDE_ENV_FILE"):
        with open(os.environ["CLAUDE_ENV_FILE"], "a", encoding="utf-8") as env:
            print(f"export TMPDIR={folder}", file=env)


def cleanup(event: dict) -> None:
    session = event.get("session_id")
    if not isinstance(session, str) or not SESSION.fullmatch(session):
        return
    client = "claude"
    if event.get("client") == "pi":
        client = "pi"
    elif os.environ.get("COPILOT_PLUGIN_ROOT"):
        client = "copilot"
    elif os.environ.get("PLUGIN_ROOT"):
        client = "codex"
    folder = TEMP / f"{client}-{session}"
    if event.get("hook_event_name") == "SessionStart":
        start(folder, client)
        return
    if client == "copilot" and event.get("hook_event_name") == "PreToolUse":
        args = event.get("tool_input")
        if (
            isinstance(args, dict)
            and isinstance(args.get("command"), str)
            and safe(TEMP)
            and safe(folder)
        ):
            # Leave permission decisions and all other arguments to Copilot.
            print(
                json.dumps(
                    {
                        "modifiedArgs": {
                            **args,
                            "command": f"export TMPDIR={folder}\n" + args["command"],
                        }
                    }
                )
            )
        return
    if event.get("hook_event_name") != "SessionEnd":
        return
    targets = []
    if TEMP.exists() and safe(TEMP) and folder.exists() and safe(folder):
        targets.append(folder)
    if client == "claude":
        try:
            pad = scratchpad(session, event.get("transcript_path"))
            if pad:
                targets.append(pad)
        except FileNotFoundError:
            pass
    if not targets:
        return
    snapshots = [(target, target.lstat()) for target in targets]
    if not detach():
        return
    for target, before in snapshots:
        if not busy(session, target):
            remove(target, before)


def remove(folder: Path, before: os.stat_result) -> None:
    current = folder.lstat()
    if (
        not os.path.samestat(before, current)
        or current.st_ctime_ns != before.st_ctime_ns
    ):
        return
    home = TEMP if folder.parent == TEMP else ROOT
    # The next session can reuse the original name while deletion runs.
    trash = Path(tempfile.mkdtemp(prefix=".autocleanup-", dir=home))
    folder.rename(trash / "contents")
    shutil.rmtree(trash)


if __name__ == "__main__" and sys.platform == "linux":
    try:
        payload = json.load(sys.stdin)
        if isinstance(payload, dict):
            cleanup(payload)
    except (OSError, ValueError):
        # No scratchpad, unavailable procfs or interrupted exit. Leave it to the OS.
        pass
