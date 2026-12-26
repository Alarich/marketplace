#!/usr/bin/env python3
"""Exercise the real detached hook with a live session child, then after it exits."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

if sys.platform != "linux":
    print("Claude scratchpad cleanup requires Linux")
    sys.exit(77)

hook = Path(__file__).resolve().parents[2] / "autocleanup/hooks/cleanup.py"
root = Path(f"/tmp/claude-{os.getuid()}")
root.mkdir(mode=0o700, exist_ok=True)
if root.is_symlink() or root.stat().st_uid != os.getuid():
    sys.exit("Unexpected Claude temporary directory")
with tempfile.TemporaryDirectory(dir=root, prefix="-smoke-") as tmp:
    project = Path(tmp)
    session = str(uuid4())
    pad = project / session / "scratchpad"
    pad.parent.mkdir(mode=0o700)
    pad.mkdir(parents=True, mode=0o700)
    probe = pad / "probe"
    probe.touch()
    event = json.dumps(
        dict(
            hook_event_name="SessionEnd",
            session_id=session,
            transcript_path=f"/projects/{project.name}/{session}.jsonl",
        )
    )

    def trigger():
        subprocess.run(
            [sys.executable, "-I", str(hook)],
            input=event.replace("SessionEnd", "SessionStart"),
            text=True,
            check=True,
        )
        subprocess.run(
            [sys.executable, "-I", str(hook)], input=event, text=True, check=True
        )

    with subprocess.Popen(
        ["cat"],
        stdin=subprocess.PIPE,
        env=dict(os.environ, CLAUDE_CODE_SESSION_ID=session),
    ) as child:
        trigger()
        time.sleep(2)
        assert probe.exists(), "Deleted a live session's file"
    trigger()
    deadline = time.monotonic() + 15
    while pad.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not pad.exists(), "Ended session kept its scratchpad"
