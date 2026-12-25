"""A scripted stand-in for a model. It speaks the Anthropic Messages API, for Claude Code
and Copilot CLI, and the OpenAI Responses API, for Codex. It needs no login and costs nothing.

A script is a list of steps. Each request of the main agent gets the next step: a text to
say, or ("shell", command) or ("skill", name) to call a tool. After the last step the model
only says "done".
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Union

Step = Union[str, "tuple[str, str]"]
# Codex has models that call the shell from inside a JavaScript tool, "exec".
SHELL_TOOLS = ("Bash", "bash", "exec_command", "exec")
SKILL_TOOLS = ("Skill", "skill")


def tool_call(step: tuple[str, str], tools: dict[str, dict]) -> tuple[str, dict]:
    """Return the tool of this client for a step, and its input."""
    kind, value = step
    names = SHELL_TOOLS if kind == "shell" else SKILL_TOOLS
    name = next((n for n in names if n in tools), None)
    if name is None:
        raise LookupError(f"no {kind} tool among {sorted(tools)}")
    if name == "exec":
        code = f"text(await tools.exec_command({json.dumps({'cmd': value})}))"
        return name, {"javascript": code}
    schema = tools[name].get("input_schema") or tools[name].get("parameters") or {}
    fields = schema.get("properties", {})
    if kind == "skill":
        return name, {"skill": value}
    call = {"cmd" if "cmd" in fields else "command": value}
    if "description" in fields:
        call["description"] = "probe"
    return name, call


def tools_of(body: dict) -> dict[str, dict]:
    """Return every tool that a request offers, by name."""
    found = list(body.get("tools") or [])
    for item in body.get("input") or []:
        if isinstance(item, dict) and item.get("type") == "additional_tools":
            for tool in item["tools"]:
                found += tool.get("tools", [tool])
    return {tool["name"]: tool for tool in found if tool.get("name")}


def messages_events(block: dict, model: str, number: int) -> list[dict]:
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
    if block["type"] == "text":
        empty = {"type": "text", "text": ""}
        delta = {"type": "text_delta", "text": block["text"]}
        reason = "end_turn"
    else:
        empty = {**block, "id": f"toolu_{number}", "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        reason = "tool_use"
    return [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": empty},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": reason, "stop_sequence": None},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    ]


def responses_events(block: dict, number: int) -> list[dict]:
    if block["type"] == "text":
        item = {
            "type": "message",
            "role": "assistant",
            "id": f"msg_{number}",
            "content": [{"type": "output_text", "text": block["text"]}],
        }
    else:
        item = {"id": f"call_{number}", "call_id": f"call_{number}"}
        item["name"] = block["name"]
        if "javascript" in block["input"]:
            item.update(type="custom_tool_call", input=block["input"]["javascript"])
        else:
            item.update(type="function_call", arguments=json.dumps(block["input"]))
    usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
    return [
        {"type": "response.created", "response": {"id": f"resp_{number}"}},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {
            "type": "response.completed",
            "response": {"id": f"resp_{number}", "usage": usage},
        },
    ]


class StandInModel:
    """Serve one script. `requests` holds the body of every request of the main agent."""

    def __init__(self, script: list[Step]) -> None:
        self.script = list(script)
        self.requests: list[dict] = []
        self.problems: list[str] = []
        self.lock = threading.Lock()
        model = self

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
                path = self.path.split("?")[0]
                if path.endswith("/count_tokens"):
                    self.reply("application/json", '{"input_tokens": 1}')
                elif path.endswith(("/messages", "/responses")):
                    events = model.answer(body, path.endswith("/messages"))
                    text = "".join(
                        f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events
                    )
                    self.reply("text/event-stream", text)
                else:
                    self.reply("application/json", "{}", 404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def answer(self, body: dict, messages_api: bool) -> list[dict]:
        tools = tools_of(body)
        block: dict = {"type": "text", "text": "done"}
        with self.lock:
            # Requests without a shell are side jobs, such as naming the session.
            if any(name in tools for name in SHELL_TOOLS):
                self.requests.append(body)
                step = self.script.pop(0) if self.script else "done"
                if isinstance(step, str):
                    block["text"] = step
                else:
                    try:
                        name, call = tool_call(step, tools)
                        block = {"type": "tool_use", "name": name, "input": call}
                    except LookupError as error:
                        self.problems.append(str(error))
            number = len(self.requests)
        if messages_api:
            return messages_events(block, body.get("model", ""), number)
        return responses_events(block, number)

    def __enter__(self) -> StandInModel:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self.server.shutdown()
        self.server.server_close()
