"""Print a note for the agent from a SessionStart hook."""

import json
import os


def print_note(note):
    output = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": note,
        }
    }
    # Only Copilot CLI reads the top-level field. Codex rejects output that has it.
    root = os.environ.get("COPILOT_PLUGIN_ROOT")
    if root and root == os.environ.get("CLAUDE_PLUGIN_ROOT"):
        output["additionalContext"] = note
    print(json.dumps(output))
