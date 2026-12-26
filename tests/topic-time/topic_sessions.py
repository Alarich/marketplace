"""Synthetic sessions, told once and written the way each client logs them.

A step is (second, kind, text), counted from START:
prompt    the person types
call      the agent starts a shell command, which the next `result` ends
ask       the agent asks the person a question, which the next `answer` ends
reply     the agent answers with text
"""

from __future__ import annotations

import gzip
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "topic-time"))

import report  # noqa: E402

START = datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc)
HOST = "example-host"
MODEL = "demo-model"
CLIENTS = ("claude-code", "codex", "copilot", "opencode", "pi")
# Dollars per token, so one REQUEST costs 1 + 3 + 0.4 + 0.4 = 4.8.
PRICES = {
    MODEL: {
        "input_cost_per_token": 0.001,
        "output_cost_per_token": 0.01,
        "cache_read_input_token_cost": 0.0001,
        "cache_creation_input_token_cost": 0.002,
    }
}
REQUEST = {"input": 1000, "output": 300, "cache_read": 4000, "cache_creation": 200}


def stamp(second: float, start: datetime = START) -> str:
    return (start + timedelta(seconds=second)).isoformat().replace("+00:00", "Z")


def write_rows(path: Path, rows: list) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [row if isinstance(row, str) else json.dumps(row) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# --- Claude Code --------------------------------------------------------------


def typed(second: float, text: str, start: datetime = START, **extra) -> dict:
    return {
        "type": "user",
        "timestamp": stamp(second, start),
        "promptSource": "typed",
        "message": {"content": text},
        **extra,
    }


def reply(second: float, text: str, start: datetime = START, **extra) -> dict:
    message: dict = {"content": [{"type": "text", "text": text}]}
    message.update(extra.pop("message", {}))
    row = {"type": "assistant", "timestamp": stamp(second, start)}
    return {**row, "message": message, **extra}


def call(second: float, tool="Bash", tool_id="t", start=START, **tool_input) -> dict:
    block = {"type": "tool_use", "id": tool_id, "name": tool, "input": tool_input}
    row = reply(second, "", start)
    return {**row, "message": {"content": [block]}}


def result(second: float, text="ok", tool_id="t", start=START, **extra) -> dict:
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": text}
    return {
        "type": "user",
        "timestamp": stamp(second, start),
        "message": {"content": [block]},
        **extra,
    }


def claude_path(archive: Path, sid: str, host=HOST, slug="-synthetic-repo") -> Path:
    return archive / "hosts" / host / "projects" / slug / f"{sid}.jsonl"


def write_claude(archive: Path, sid: str, rows: list, host=HOST) -> Path:
    return write_rows(claude_path(archive, sid, host), rows)


def write_subagent(archive: Path, sid: str, name: str, rows: list) -> Path:
    folder = claude_path(archive, sid).with_suffix("") / "subagents"
    return write_rows(folder / f"agent-{name}.jsonl", rows)


def talk(text: str, minutes: int, start=START, usage=None, model=MODEL, **extra):
    """A prompt and, after a tool ran for `minutes`, a reply without the topic."""
    message = {"model": model, "usage": usage} if usage else {}
    return [
        typed(0, text, start, **extra),
        call(0, start=start),
        result(minutes * 60, start=start),
        reply(minutes * 60, "done", start, message=message),
    ]


def _claude(archive: Path, sid: str, steps: list, start: datetime) -> None:
    rows = []
    for number, (second, kind, text) in enumerate(steps):
        if kind == "prompt":
            rows.append(typed(second, text, start))
        elif kind == "reply":
            usage = {
                "input_tokens": REQUEST["input"],
                "output_tokens": REQUEST["output"],
                "cache_read_input_tokens": REQUEST["cache_read"],
                "cache_creation_input_tokens": REQUEST["cache_creation"],
            }
            message = {"id": f"m{number}", "model": MODEL, "usage": usage}
            rows.append(reply(second, text, start, message=message))
        elif kind in ("call", "ask"):
            tool = "Bash" if kind == "call" else "AskUserQuestion"
            rows.append(call(second, tool, f"t{number}", start, text=text))
        else:
            rows.append(result(second, text, f"t{number - 1}", start))
    write_claude(archive, sid, rows)


# --- Codex --------------------------------------------------------------------


def codex_row(second: float, rtype: str, payload: dict, start=START) -> dict:
    return {"timestamp": stamp(second, start), "type": rtype, "payload": payload}


def codex_meta(sid: str, second: float = 0, start=START, **extra) -> dict:
    payload = {"id": sid, "timestamp": stamp(second, start), "cwd": "/synthetic/repo"}
    payload.update({"source": "cli", "model": MODEL, **extra})
    return codex_row(second, "session_meta", payload, start)


def codex_rows(steps: list, start: datetime = START) -> list:
    rows = []
    requests = 0
    for number, (second, kind, text) in enumerate(steps):
        if kind == "prompt":
            payload = {"type": "user_message", "message": text}
            rows.append(codex_row(second, "event_msg", payload, start))
        elif kind == "reply":
            content = [{"type": "output_text", "text": text}]
            payload = {"type": "message", "role": "assistant", "content": content}
            rows.append(codex_row(second, "response_item", payload, start))
            requests += 1
            last = {
                # Codex counts cached and written tokens as input too.
                "input_tokens": sum(REQUEST.values()) - REQUEST["output"],
                "cached_input_tokens": REQUEST["cache_read"],
                "cache_write_input_tokens": REQUEST["cache_creation"],
                "output_tokens": REQUEST["output"],
            }
            info = {
                "last_token_usage": last,
                "total_token_usage": {
                    key: value * requests for key, value in last.items()
                },
            }
            payload = {"type": "token_count", "info": info}
            rows.append(codex_row(second, "event_msg", payload, start))
        elif kind in ("call", "ask"):
            payload = {
                "type": "function_call",
                "name": "shell" if kind == "call" else "request_user_input",
                "call_id": f"c{number}",
                "arguments": json.dumps({"text": text}),
            }
            rows.append(codex_row(second, "response_item", payload, start))
        else:
            payload = {
                "type": "function_call_output",
                "call_id": f"c{number - 1}",
                "output": text,
            }
            rows.append(codex_row(second, "response_item", payload, start))
    return rows


def write_codex(archive: Path, sid: str, rows: list) -> Path:
    folder = archive / "hosts" / HOST / "harnesses/codex/sessions/2026/03/10"
    return write_rows(folder / f"rollout-{sid}.jsonl", rows)


# --- Copilot ------------------------------------------------------------------


def _copilot(archive: Path, sid: str, steps: list, start: datetime) -> None:
    context = {"cwd": "/synthetic/repo"}
    data = {"sessionId": sid, "startTime": stamp(0, start), "context": context}
    rows = [{"type": "session.start", "timestamp": stamp(0, start), "data": data}]

    def add(second: float, rtype: str, body: dict) -> None:
        rows.append({"type": rtype, "timestamp": stamp(second, start), "data": body})

    for number, (second, kind, text) in enumerate(steps):
        if kind == "prompt":
            add(second, "user.message", {"content": text})
        elif kind == "reply":
            usage = {
                "model": MODEL,
                "inputTokens": sum(REQUEST.values()) - REQUEST["output"],
                "outputTokens": REQUEST["output"],
                "cacheReadTokens": REQUEST["cache_read"],
                "cacheWriteTokens": REQUEST["cache_creation"],
            }
            add(second, "session.usage_record", {"usage": usage})
            add(second, "assistant.message", {"content": text, "model": MODEL})
        elif kind in ("call", "ask"):
            request = {
                "toolCallId": f"c{number}",
                "name": "bash" if kind == "call" else "ask_user",
                "arguments": {"text": text},
            }
            add(second, "assistant.message", {"content": "", "toolRequests": [request]})
        else:
            done = {"toolCallId": f"c{number - 1}", "result": {"content": text}}
            add(second, "tool.execution_complete", done)
    folder = archive / "hosts" / HOST / "harnesses/copilot/sessions" / sid
    write_rows(folder / "events.jsonl", rows)


# --- OpenCode -----------------------------------------------------------------


def write_opencode(archive: Path, sessions: dict[str, tuple]) -> None:
    """One snapshot with every session: {id: (parent id or None, steps, start)}."""
    snapshot = archive / "hosts" / HOST / "harnesses/opencode/latest/opencode.db.gz"
    snapshot.parent.mkdir(parents=True)
    database = archive / "build.db"
    db = sqlite3.connect(database)
    db.executescript(
        "CREATE TABLE session (id, parent_id, directory, time_created);"
        "CREATE TABLE message (id, session_id, time_created, data);"
        "CREATE TABLE part (id, message_id, session_id, time_created, data);"
    )
    for sid, (parent, steps, start) in sessions.items():

        def ms(second: float, start=start) -> int:
            return round((start + timedelta(seconds=second)).timestamp() * 1000)

        db.execute(
            "INSERT INTO session VALUES (?, ?, '/synthetic/repo', ?)",
            (sid, parent, ms(0)),
        )
        for number, (second, kind, text) in enumerate(steps):
            if kind in ("result", "answer"):
                continue  # OpenCode keeps a call and its result in one part.
            message: dict = {"role": "assistant", "time": {"created": ms(second)}}
            part: dict = {"type": "text", "text": text}
            if kind == "prompt":
                message["role"] = "user"
            elif kind == "reply":
                message.update(providerID="demo", modelID=MODEL, cost=0)
                message["time"]["completed"] = part["time"] = ms(second)
                part["time"] = {"end": ms(second)}
                message["tokens"] = {
                    "input": REQUEST["input"],
                    # Reasoning is apart from output here, and billed like it.
                    "output": REQUEST["output"] - 100,
                    "reasoning": 100,
                    "cache": {
                        "read": REQUEST["cache_read"],
                        "write": REQUEST["cache_creation"],
                    },
                }
            else:
                end, _, output = steps[number + 1]
                state = {"status": "completed", "input": {"text": text}}
                state.update(output=output, time={"start": ms(second), "end": ms(end)})
                tool = "bash" if kind == "call" else "question"
                part = {"type": "tool", "tool": tool, "state": state}
                part["callID"] = f"c{number}"
            name = f"{sid}-{number:03}"
            db.execute(
                "INSERT INTO message VALUES (?, ?, ?, ?)",
                (name, sid, ms(second), json.dumps(message)),
            )
            db.execute(
                "INSERT INTO part VALUES (?, ?, ?, ?, ?)",
                (name, name, sid, ms(second), json.dumps(part)),
            )
    db.commit()
    db.close()
    snapshot.write_bytes(gzip.compress(database.read_bytes()))
    database.unlink()


# --- Pi -----------------------------------------------------------------------


def pi_header(sid: str, second: float = 0, start=START, **extra) -> dict:
    row = {"type": "session", "id": sid, "timestamp": stamp(second, start)}
    return {**row, "cwd": "/synthetic/repo", **extra}


def pi_entries(steps: list, start: datetime = START, prefix="e") -> list:
    rows = []
    for number, (second, kind, text) in enumerate(steps):
        tool = "AskUserQuestion" if kind in ("ask", "answer") else "bash"
        content = [{"type": "text", "text": text}]
        if kind == "prompt":
            message = {"role": "user", "content": text}
        elif kind == "reply":
            usage = {
                "input": REQUEST["input"],
                "output": REQUEST["output"],
                "cacheRead": REQUEST["cache_read"],
                "cacheWrite": REQUEST["cache_creation"],
            }
            message = {"role": "assistant", "content": content}
            message.update(model=MODEL, usage=usage)
        elif kind in ("call", "ask"):
            block = {"type": "toolCall", "id": f"c{number}", "name": tool}
            message = {"role": "assistant"}
            message["content"] = [{**block, "arguments": {"text": text}}]
        else:
            message = {"role": "toolResult", "toolName": tool, "content": content}
            message["toolCallId"] = f"c{number - 1}"
        row = {"type": "message", "id": f"{prefix}{number}"}
        rows.append({**row, "timestamp": stamp(second, start), "message": message})
    return rows


def write_pi(archive: Path, sid: str, rows: list) -> Path:
    folder = archive / "hosts" / HOST / "harnesses/pi/sessions/project"
    return write_rows(folder / f"{sid}.jsonl", rows)


# --- All ----------------------------------------------------------------------


def write_session(archive, client: str, sid: str, steps: list, start=START) -> None:
    if client == "claude-code":
        _claude(archive, sid, steps, start)
    elif client == "codex":
        rows = [codex_meta(sid, start=start), *codex_rows(steps, start)]
        write_codex(archive, sid, rows)
    elif client == "copilot":
        _copilot(archive, sid, steps, start)
    elif client == "opencode":
        write_opencode(archive, {sid: (None, steps, start)})
    else:
        write_pi(archive, sid, [pi_header(sid, start=start), *pi_entries(steps, start)])


def rows_by_sid(out: dict) -> dict:
    return {row["sid"]: row for row in out["per_session"]}


def times(row: dict) -> tuple:
    """Minutes the agent worked, waited on its model, and the session spanned."""
    return row["active_min"], row["api_min"], row["wall_min"]


def only_timeline() -> list:
    """The events of the one session in the archive, as every figure reads them."""
    (descriptor,) = report._discover_descriptors()
    session = report._parse_descriptor(descriptor)
    assert session is not None
    return report._event_tuples(session)
