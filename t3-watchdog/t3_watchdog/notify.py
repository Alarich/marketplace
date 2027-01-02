"""Optional owner notification delivery through a configured argv command."""

from __future__ import annotations

import json
import re
import subprocess

MAX_TEXT_CHARS = 1500
VALID_THREAD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_-]*$")


def build_payload(
    text: str,
    *,
    thread_id: str = "",
    sender: str = "t3-watchdog",
    why: str = "problem",
) -> dict[str, str]:
    clean = str(text or "").strip()
    if len(clean) > MAX_TEXT_CHARS:
        clean = clean[: MAX_TEXT_CHARS - 16].rstrip() + " [...truncated]"
    if not clean:
        clean = "t3-watchdog notification"
    payload: dict[str, str] = {"from": sender, "why": why, "text": clean}
    tid = str(thread_id or "").strip()
    if tid and len(tid) <= 200 and VALID_THREAD_RE.fullmatch(tid):
        payload["thread"] = tid
    return payload


def send_notice(
    text: str,
    *,
    command: list[str] | None = None,
    thread_id: str = "",
    sender: str = "t3-watchdog",
    why: str = "problem",
    timeout: int = 120,
) -> tuple[bool, str]:
    if not command:
        return False, "no_notifier"
    payload = build_payload(text, thread_id=thread_id, sender=sender, why=why)
    try:
        proc = subprocess.run(
            list(command),
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "timeout"
    except OSError as exc:
        return False, f"os_error:{exc.errno}"
    if proc.returncode != 0:
        return False, f"exit:{proc.returncode}"
    try:
        parsed = json.loads(proc.stdout)
    except ValueError:
        return False, "invalid_json"
    if isinstance(parsed, dict) and parsed.get("status") == "ok":
        return True, "ok"
    status = parsed.get("status") if isinstance(parsed, dict) else "unknown"
    return False, f"status:{status}"
