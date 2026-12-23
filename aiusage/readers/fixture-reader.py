#!/usr/bin/env python3
"""Emit built-in smoke data in the requested window or pass through an override file."""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--since", required=True)
    parser.add_argument("--until", required=True)
    args = parser.parse_args()
    try:
        bounds = (args.since, args.until)
        if any(
            len(value) != 8 or not value.isascii() or not value.isdecimal()
            for value in bounds
        ):
            raise ValueError("expected date bounds in YYYYMMDD format")
        since, until = (datetime.strptime(value, "%Y%m%d").date() for value in bounds)
        if since > until:
            raise ValueError("since is after until")
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    fixture_path = os.environ.get("AIUSAGE_FIXTURE_READER_JSON")
    if fixture_path:
        try:
            print(Path(fixture_path).read_text(encoding="utf-8"))
            return 0
        except (OSError, UnicodeDecodeError) as exc:
            print(json.dumps({"error": f"fixture read failed: {exc}"}))
            return 2
    fixture_date = min(until, max(since, datetime.now(timezone.utc).date())).isoformat()
    fixture = {
        "daily": [
            {
                "date": fixture_date,
                "provider": "openai",
                "model": "gpt-5",
                "input_tokens": 1000,
                "output_tokens": 500,
                "cache_creation_tokens": 0,
                "cache_read_tokens": 0,
                "messages": 3,
            }
        ],
        "shape": [
            {
                "date": fixture_date,
                "provider": "openai",
                "model": "gpt-5",
                "sessions": 1,
                "assistant_turns": 2,
                "user_prompts": 1,
                "tool_uses": 1,
                "tool_results": 1,
                "tool_errors": 0,
                "hook_blocks": 0,
                "read_calls": 1,
                "edit_calls": 0,
                "write_calls": 0,
                "bash_calls": 0,
                "agent_calls": 0,
                "search_calls": 0,
                "other_tool_calls": 0,
            }
        ],
    }
    print(json.dumps(fixture, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
