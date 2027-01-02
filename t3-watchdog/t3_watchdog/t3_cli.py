"""Hardened wrapper around the local T3 Code CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

NO_SERVER = "No running T3 Code server"
NO_PROJECT = "No T3 Code project matches"
NO_THREAD = "not found"
ACTIVE_RUN_STATUSES = frozenset({"preparing", "queued", "starting", "running"})


class Unavailable(Exception):
    """T3 CLI missing, server offline, or unexpected output."""


class Refused(Exception):
    """T3 server explicitly rejected the request."""


class Gone(Refused):
    """Target thread does not exist."""


class Unsure(Exception):
    """Outcome unknown (e.g., timeout); caller must reconcile before retrying."""


def program(configured: str | None = None) -> str:
    if configured:
        path = Path(configured).expanduser()
        if path.is_file():
            return str(path.resolve())
        raise Unavailable(f"Configured T3 Code CLI not found: {path}")
    found = shutil.which("t3")
    if found:
        return found
    candidate = Path.home() / ".t3" / "wsl-runtime" / "current" / "t3"
    if candidate.is_file():
        return str(candidate)
    raise Unavailable("T3 Code CLI not found")


def _tail(done: subprocess.CompletedProcess[str]) -> str:
    lines = (done.stderr.strip() or done.stdout.strip()).splitlines()
    return lines[-1][:300] if lines else "no output"


def _run(
    args: list[str],
    *,
    text: str = "",
    timeout: int = 30,
    mutating: bool = False,
    t3_bin: str | None = None,
    t3_home: str | Path | None = None,
) -> str:
    exe = program(t3_bin)
    env = None
    if t3_home is not None:
        env = {**os.environ, "T3CODE_HOME": str(Path(t3_home).expanduser())}
    try:
        done = subprocess.run(
            [exe, *args],
            input=text,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        if mutating:
            raise Unsure(f"t3 {args[0]} timed out after {timeout}s") from None
        raise Unavailable(f"t3 {args[0]} timed out after {timeout}s") from None
    except OSError as exc:
        if mutating:
            raise Refused(f"t3 could not start: {exc.strerror}") from None
        raise Unavailable(f"t3 could not start: {exc.strerror}") from None
    if done.returncode < 0:
        if mutating:
            raise Unsure("t3 process was terminated by signal")
        raise Unavailable("t3 process was terminated by signal")
    if done.returncode != 0:
        msg = _tail(done)
        combined = f"{done.stderr}\n{done.stdout}"
        if NO_SERVER in combined:
            raise Unavailable("T3 Code server is not running")
        if mutating:
            if NO_THREAD in msg.lower():
                raise Gone(msg)
            raise Refused(msg)
        if NO_PROJECT in combined or NO_THREAD in msg.lower():
            raise Gone(msg)
        raise Unavailable(msg)
    return done.stdout


def list_threads(
    project_path: str,
    timeout: int = 30,
    t3_bin: str | None = None,
    t3_home: str | Path | None = None,
) -> list[dict[str, Any]]:
    raw = _run(
        ["thread", "list", "--project", project_path, "--json"],
        timeout=timeout,
        t3_bin=t3_bin,
        t3_home=t3_home,
    )
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise Unavailable("t3 thread list returned invalid JSON") from None
    if not isinstance(parsed, list):
        raise Unavailable("t3 thread list returned unexpected shape")
    return [row for row in parsed if isinstance(row, dict)]


def show_thread(
    thread_id: str,
    messages: int = 20,
    timeout: int = 30,
    t3_bin: str | None = None,
    t3_home: str | Path | None = None,
) -> dict[str, Any]:
    raw = _run(
        ["thread", "show", "--messages", str(messages), "--json", thread_id],
        timeout=timeout,
        t3_bin=t3_bin,
        t3_home=t3_home,
    )
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise Unavailable("t3 thread show returned invalid JSON") from None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("thread"), dict):
        raise Unavailable("t3 thread show returned unexpected shape")
    return parsed


def configure_thread(
    thread_id: str,
    provider: str,
    model: str,
    options: list[str] | None = None,
    timeout: int = 30,
    t3_bin: str | None = None,
    t3_home: str | Path | None = None,
) -> dict[str, Any]:
    args = ["thread", "configure", "--provider", provider, "--model", model]
    for opt in options or []:
        args.extend(["--option", opt])
    args.extend(["--json", thread_id])
    raw = _run(args, timeout=timeout, mutating=True, t3_bin=t3_bin, t3_home=t3_home)
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {"ok": True}
    return parsed if isinstance(parsed, dict) else {"ok": True}


def start_driver_thread(
    project_path: str,
    title: str,
    message: str,
    *,
    provider: str,
    model: str,
    options: list[str] | None = None,
    timeout: int = 45,
    t3_bin: str | None = None,
    t3_home: str | Path | None = None,
) -> dict[str, Any]:
    args = [
        "thread",
        "start",
        "--local",
        "--provider",
        provider,
        "--model",
        model,
    ]
    for opt in options or []:
        args.extend(["--option", opt])
    args.extend(["--title", title, "--json", project_path, "-"])
    raw = _run(
        args,
        text=message,
        timeout=timeout,
        mutating=True,
        t3_bin=t3_bin,
        t3_home=t3_home,
    )
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise Unsure("t3 thread start returned invalid JSON") from None
    if not isinstance(parsed, dict) or not parsed.get("threadId"):
        raise Unsure("t3 thread start returned no threadId")
    return parsed


def send_message(
    thread_id: str,
    message: str,
    timeout: int = 45,
    t3_bin: str | None = None,
    t3_home: str | Path | None = None,
) -> dict[str, Any]:
    try:
        raw = _run(
            ["thread", "send", "--json", thread_id, "-"],
            text=message,
            timeout=timeout,
            mutating=True,
            t3_bin=t3_bin,
            t3_home=t3_home,
        )
    except Refused as exc:
        if isinstance(exc, Gone):
            raise
        raise Unsure(str(exc)) from None
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise Unsure("t3 thread send returned invalid JSON") from None
    if not isinstance(parsed, dict):
        raise Unsure("t3 thread send returned unexpected shape")
    return parsed


def is_busy(shown: dict[str, Any]) -> bool:
    thread = shown.get("thread") if isinstance(shown, dict) else None
    if not isinstance(thread, dict):
        return False
    status = str(thread.get("status") or "")
    return status in ACTIVE_RUN_STATUSES or bool(thread.get("activeRunId"))
