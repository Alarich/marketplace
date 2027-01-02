"""Read a PreToolUse payload on stdin and print a denial if the command is a timer."""

import json
import sys

from timers import waits_on_clock

REASON = (
    "Blocked: this command only waits out a clock. Check once or run long jobs "
    "detached or in the background. Use delegate_task, Monitor or an event listener "
    "when available. End the turn or work on independent tasks until notified. "
    "A short readiness check can run inside `timeout 60 bash -c '...'`."
)


def in_background(payload, tool_input):
    """Claude Code sets run_in_background or uses Monitor. Copilot CLI has a mode."""
    return (
        payload.get("tool_name") == "Monitor"
        or tool_input.get("run_in_background") is True
        or tool_input.get("mode") == "async"
    )


def main():
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return
    if not isinstance(payload, dict):
        return
    call = payload.get("toolCall")
    if isinstance(call, dict) and call.get("name") == "run_command":
        args = call.get("args")
        command = args.get("CommandLine") if isinstance(args, dict) else None
        if isinstance(command, str) and waits_on_clock(command):
            print(json.dumps({"decision": "deny", "reason": REASON}))
        return
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict) or in_background(payload, tool_input):
        return
    command = tool_input.get("command")
    if isinstance(command, str) and waits_on_clock(command):
        decision = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": REASON,
        }
        print(json.dumps({"hookSpecificOutput": decision}))


if __name__ == "__main__":
    main()
