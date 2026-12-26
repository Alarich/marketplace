"""Keep the prompt cache of a waiting Claude Code subagent alive.

A subagent's cache expires after 5 minutes without a request. So the commands of
one reply hold its turn for 4 minutes at most, together, and an agent that stops
while its background command runs is asked every 4 minutes whether it still waits.
All state comes from the agent's own transcript. Nothing is stored.
"""

import json
import os
import re
import shlex
import sys
import time
from datetime import datetime
from glob import escape, glob

HOLD = 240  # seconds, safely under the 5 minutes that the cache lives
POLL = 1
SHORTEST = 60  # seconds: with less left, a command waits for the next reply
DEFAULT = 120  # seconds that a command gets without a timeout
TAIL = 4_000_000  # bytes: more than one reply and the results of its commands
LIMIT = 10  # rebuilding the cache once costs about as much as 20 checks
REPORT = 50  # words: agents that wait say so briefly, a longer text is a report
OFF = re.compile(r"\bcache-timer off\b")
ENDED = ("[exited with code", "[killed]")
ASK = (
    "Cache check: your background command is still running. If you are waiting for it "
    "and it should end within %d minutes, reply only WAITING. If it needs longer, run "
    "`echo cache-timer off` first, then reply WAITING. You are told when it ends either "
    "way. If you no longer need it, stop it. If your work is done, give your full report."
)
LATER = (
    "Not run yet, only because of timing: the commands of this reply already took %d "
    "minutes, and your prompt cache expires after 5. The command itself is allowed. If "
    "you still need it, send it again now, in a new reply. Commands of one reply run one "
    "after another, so put only one wait in each."
)
STAY = (
    "Cache check: your background command is still running and is killed if you finish "
    "now. If you no longer need it, give your report. Otherwise wait for it with this "
    "Bash command, repeated until the command has ended, and report then: "
    "for i in $(seq 110); do tail -n 1 %s | grep -Eq '^.(exited with code|killed)' && break; "
    "sleep 2; done; tail -n 5 %s"
)


def cap(tool_input, used=0):
    """The input with a shorter timeout. At the timeout, a command moves to the background."""
    left = int(HOLD - used) * 1000
    timeout = tool_input.get("timeout")
    waits = "exited with code" in str(tool_input.get("command"))
    if tool_input.get("run_in_background") or not (waits or timeout):
        return None
    if not waits and timeout <= left:
        return None
    return {**tool_input, "timeout": left}


def reply_age(payload):
    """Seconds since the agent's newest reply was written, or 0 for its first command.

    The cache lives from then on, so the time that the writing took does not count.
    The transcript is written late: a command that is not in it starts a new reply,
    and the newest result is still missing.
    """
    try:
        folder = escape(os.path.splitext(payload["transcript_path"])[0])
        name = f"agent-{escape(payload['agent_id'])}.jsonl"
        path = glob(f"{folder}/subagents/**/{name}", recursive=True)[0]
        with open(path, "rb") as transcript:
            transcript.seek(max(0, os.path.getsize(path) - TAIL))
            lines = transcript.read().splitlines()
        reply, written, commands = None, "", []
        for line in reversed(lines):
            if b'"assistant"' not in line:
                continue
            entry = json.loads(line)
            if entry.get("type") != "assistant":
                continue
            if reply not in (None, entry["message"]["id"]):
                break
            reply = entry["message"]["id"]
            written = written or entry["timestamp"]
            for block in reversed(entry["message"]["content"]):
                if block["type"] == "tool_use":
                    commands.append(block["id"])
        if payload["tool_use_id"] not in commands[:-1]:
            return 0
        start = datetime.fromisoformat(written.replace("Z", "+00:00")).timestamp()
        return max(0, time.time() - start)
    except (OSError, LookupError, ValueError, TypeError, AttributeError):
        return 0


def on_command(payload):
    """What to change about a command, so that its reply ends in time, or None."""
    tool_input = payload["tool_input"]
    if tool_input.get("run_in_background"):
        return None
    used = reply_age(payload)
    if HOLD - used < SHORTEST:
        return {
            "permissionDecision": "deny",
            "permissionDecisionReason": LATER % (used // 60),
        }
    if used > HOLD - DEFAULT and not tool_input.get("timeout"):
        tool_input = {**tool_input, "timeout": DEFAULT * 1000}
    changed = cap(tool_input, used)
    return changed and {"updatedInput": changed}


def read_transcript(path, jobs):
    """Output files of the jobs, checks since the newest started, and whether to let go."""
    files, checks, stays, done = {}, {}, 0, False
    started = re.compile(
        r"written to: (.+?/(%s)\.output)" % "|".join(re.escape(job) for job in jobs)
    )
    with open(path, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if not any(
                word in line for word in ("written to: ", "Cache check: ", '"tool_use"')
            ):
                continue
            entry = json.loads(line)
            kind = entry.get("type")
            content = (entry.get("message") or {}).get("content")
            blocks = content if isinstance(content, list) else []
            if kind == "assistant":
                for block in blocks:
                    if block.get("type") == "tool_use":
                        command = str((block.get("input") or {}).get("command"))
                        if block.get("name") == "SubagentHandback" or OFF.search(
                            command
                        ):
                            done = True
            elif kind == "user" and any(b.get("type") == "tool_result" for b in blocks):
                for match in started.finditer(json.dumps(blocks, ensure_ascii=False)):
                    if match[2] not in files:
                        files[match[2]] = match[1]
                        checks, done = {}, False
            # Each check is recorded as a message and as an attachment.
            elif kind in ("user", "attachment") and "Cache check: " in line:
                checks[kind] = checks.get(kind, 0) + 1
                stays += kind == "user"
    return list(files.values()), max(checks.values(), default=0), stays, done


def ended(path):
    try:
        with open(path, "rb") as output:
            output.seek(0, 2)
            output.seek(max(0, output.tell() - 200))
            last = output.read().decode("utf-8", "replace").rstrip().rpartition("\n")[2]
    except OSError:
        return False
    return last.startswith(ENDED)


def on_stop(payload):
    """The question that keeps the agent going, or None to let it stop."""
    tasks = payload.get("background_tasks") or []
    jobs = [
        t["id"]
        for t in tasks
        if t.get("type") == "shell" and t.get("status") == "running"
    ]
    if not jobs:
        return None
    files, checks, stays, done = read_transcript(payload["agent_transcript_path"], jobs)
    # An unknown transcript format would never reach the limit, so it ends here.
    if done or not files or (payload.get("stop_hook_active") and not checks):
        return None
    if not any(t.get("id") == payload["agent_id"] for t in tasks):
        # The parent waits in the foreground, so no later message can wake this agent.
        waiting = [shlex.quote(f) for f in files if not ended(f)]
        return STAY % (waiting[0], waiting[0]) if waiting and stays < LIMIT else None
    if (
        checks >= LIMIT
        or len((payload.get("last_assistant_message") or "").split()) > REPORT
    ):
        return None
    end = time.monotonic() + HOLD
    while time.monotonic() < end:
        if any(map(ended, files)):
            return None  # the usual notification wakes the agent
        time.sleep(POLL)
    return ASK % (LIMIT * HOLD // 60)


def main():
    payload = json.load(sys.stdin)
    answer = None
    if payload.get("agent_id") and payload.get("hook_event_name") == "PreToolUse":
        decision = on_command(payload)
        if decision:
            answer = {"hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}}
    elif payload.get("agent_id") and payload.get("hook_event_name") == "SubagentStop":
        reason = on_stop(payload)
        if reason:
            answer = {"decision": "block", "reason": reason}
    if answer:
        print(json.dumps(answer))


if __name__ == "__main__":
    main()
