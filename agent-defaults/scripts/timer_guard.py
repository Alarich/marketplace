"""Read a PreToolUse payload on stdin and print a denial if the command is a timer."""

import json
import sys

from timers import waits_on_clock

REASON = (
    "Blocked: this command only waits out a clock. If you are told when a background "
    "job ends, run it in the background and go on, or end your turn. Otherwise run it as: "
    'rc=0; cmd > "$log" 2>&1 || rc=$?; echo "exit $rc" >> "$log". '
    "Wait with a limit: "
    'timeout 240 bash -c \'until grep -q "^exit " "$1"; do sleep 2; done\' _ "$log". '
    "If you did not start the process, run in the background: "
    "while ps -p PID > /dev/null; do sleep 5; done "
    "(Windows program: while tasklist.exe | grep -q NAME). "
    "After a timeout, check that the job is alive, then wait again. To look now, leave out the wait."
)


def in_background(payload, tool_input):
    """Claude Code sets run_in_background or uses Monitor. Copilot CLI has a mode."""
    return (
        payload.get("tool_name") == "Monitor"
        or tool_input.get("run_in_background") is True
        or tool_input.get("mode") == "async"
    )


def main():
    payload = json.load(sys.stdin)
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
