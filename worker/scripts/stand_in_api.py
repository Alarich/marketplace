"""A stand-in for the Claude API that starts one subagent and records what it is sent.

It needs no login, calls no model and costs nothing. `record` runs Claude Code with settings
of its own against it and returns the request bodies.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

START = "START-THE-PROBE"
PROBE = "PROBE-TASK"


def _events(blocks: list[dict], model: str, number: int) -> str:
    message = {
        "id": f"msg_{number}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    events: list[dict] = [{"type": "message_start", "message": message}]
    for index, block in enumerate(blocks):
        if block["type"] == "text":
            empty = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": block["text"]}
        else:
            empty = {**block, "id": f"toolu_{number}_{index}", "input": {}}
            delta = {
                "type": "input_json_delta",
                "partial_json": json.dumps(block["input"]),
            }
        events += [
            {"type": "content_block_start", "index": index, "content_block": empty},
            {"type": "content_block_delta", "index": index, "delta": delta},
            {"type": "content_block_stop", "index": index},
        ]
    reason = "end_turn" if blocks[0]["type"] == "text" else "tool_use"
    events += [
        {
            "type": "message_delta",
            "delta": {"stop_reason": reason, "stop_sequence": None},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def answer(body: dict, agent: str) -> list[dict]:
    """Return what the stand-in model says: the main agent starts the probe, all else ends."""
    tools = {tool.get("name") for tool in body.get("tools", [])}
    text = json.dumps(body.get("messages", []))
    if START in text and "Agent" in tools and "tool_result" not in text:
        call = {
            "description": "Probe",
            "prompt": PROBE,
            "subagent_type": agent,
            "run_in_background": False,
        }
        return [{"type": "tool_use", "name": "Agent", "input": call}]
    if START not in text and "SubagentHandback" in tools:
        call = {"message": "done"}
        return [{"type": "tool_use", "name": "SubagentHandback", "input": call}]
    return [{"type": "text", "text": "done"}]


def record(plugin: Path, folder: Path, agent: str, limit: int = 60) -> list[dict]:
    """Run Claude Code in folder/repo and return every request body it sent."""
    bodies: list[dict] = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            pass

        def reply(self, kind: str, text: str, status: int = 200) -> None:
            data = text.encode()
            self.send_response(status)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self.reply("application/json", "{}", 404)

        do_HEAD = do_GET

        def do_POST(self) -> None:
            size = int(self.headers.get("content-length", 0))
            body = json.loads(self.rfile.read(size) or b"{}")
            if "count_tokens" in self.path:
                self.reply("application/json", '{"input_tokens": 1}')
            elif "/messages" not in self.path:
                self.reply("application/json", "{}", 404)
            else:
                with lock:
                    bodies.append(body)
                    number = len(bodies)
                blocks = answer(body, agent)
                self.reply(
                    "text/event-stream", _events(blocks, body.get("model", ""), number)
                )

    config, repo = folder / "config", folder / "repo"
    config.mkdir(parents=True)
    repo.mkdir()
    (repo / "CLAUDE.md").write_text("PROJECT-RULE-PROBE\n", encoding="utf-8")
    # A personal skill, to see that its description stays out.
    skill = config / "skills" / "probe-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: probe-skill\ndescription: SKILL-LIST-PROBE\n---\n\nText.\n",
        encoding="utf-8",
    )
    (config / "settings.json").write_text(
        json.dumps({"permissions": {"defaultMode": "default", "allow": ["Agent"]}}),
        encoding="utf-8",
    )
    client_state = {"hasCompletedOnboarding": True}
    client_state["projects"] = {str(repo): {"hasTrustDialogAccepted": True}}
    (config / ".claude.json").write_text(json.dumps(client_state), encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        subprocess.run(
            ["claude", "-p", START, "--model", "opus", "--plugin-dir", str(plugin)],
            cwd=repo,
            env={
                "HOME": str(folder),
                "PATH": os.environ["PATH"],
                "TERM": "dumb",
                "LANG": "C.UTF-8",
                "CLAUDE_CONFIG_DIR": str(config),
                "ANTHROPIC_API_KEY": "not-a-real-key",
                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "DISABLE_AUTOUPDATER": "1",
                "ENABLE_TOOL_SEARCH": "true",
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=limit,
            check=False,
        )
    finally:
        server.shutdown()
        server.server_close()
    return bodies
