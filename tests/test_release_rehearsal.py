import errno
import json
import os
import pty
import select
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(
    sys.platform != "linux", reason="exercises Linux ancestor discovery"
)
@pytest.mark.parametrize("client", ["claude", "copilot"])
def test_installed_tab_hook_finds_tty_from_detached_child(tmp_path, client):
    plugin = tmp_path / "installed" / "tab-status"
    shutil.copytree(ROOT / "tab-status" / "scripts", plugin / "scripts")
    home = tmp_path / "home"
    project = tmp_path / "example-project"
    for path in (home, project):
        path.mkdir()

    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "TERM": "xterm-256color",
        "CLAUDE_PROJECT_DIR": str(project),
    }
    if client == "copilot":
        state = home / "plugin-data" / "ai-dev-tools" / "tab-status"
        env.update(
            COPILOT_CLI="1",
            COPILOT_PLUGIN_DATA=str(state),
            COPILOT_PROJECT_DIR=str(project),
        )
        payload = {
            "hookName": "preToolUse",
            "sessionId": "example-session",
            "toolName": "bash",
            "toolInput": {"command": "synthetic-command"},
        }
    else:
        state = home / "plugins" / "data" / "tab-status-ai-dev-tools"
        payload = {
            "hook_event_name": "PreToolUse",
            "session_id": "example-session",
            "tool_name": "Bash",
            "tool_input": {"command": "synthetic-command"},
        }
    state.mkdir(parents=True)
    env["CLAUDE_PLUGIN_DATA"] = str(state)

    try:
        pid, terminal = pty.fork()
    except OSError as exc:
        if os.environ.get("CI") == "true":
            raise
        pytest.skip(f"cannot allocate PTY: {exc}")

    if pid == 0:
        try:
            result = subprocess.run(
                [str(plugin / "scripts" / "tab-title.sh")],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                env=env,
                cwd=project,
                start_new_session=True,
                timeout=5,
                check=True,
            )
            device, process = (state / ".tty.example-session").read_text().splitlines()
            assert device == os.ttyname(0)
            assert process.split()[1] == str(os.getpid())
            assert not (result.stdout or result.stderr)
        except Exception as exc:
            os.write(2, f"{type(exc).__name__}: {exc}\n".encode())
            os._exit(1)
        os._exit(0)

    frames = bytearray()
    deadline = time.monotonic() + 10
    try:
        while select.select([terminal], [], [], max(0, deadline - time.monotonic()))[0]:
            try:
                data = os.read(terminal, 4096)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                break
            if not data:
                break
            frames.extend(data)
        else:
            pytest.fail("timed out waiting for the detached hook")
    finally:
        os.close(terminal)
        child, status = os.waitpid(pid, os.WNOHANG)
        if not child:
            # Closing the PTY can race the child's final exit. Only kill on timeout.
            if time.monotonic() >= deadline:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            _, status = os.waitpid(pid, 0)

    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, bytes(frames)
    assert frames.startswith(b"\x1b]0;")
    assert frames.endswith(" · Bash\x07".encode())
    assert b"synthetic-command" not in frames
