"""A small repository with the kit in it."""

import os
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "devtools-kit"


class Repo:
    def __init__(self, root, state):
        self.root = root
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("DEVTOOLS_", "GIT_"))
        }
        self.env.update(
            DEVTOOLS_STATE=str(state),
            GIT_AUTHOR_NAME="a",
            GIT_AUTHOR_EMAIL="a@example.com",
            GIT_COMMITTER_NAME="a",
            GIT_COMMITTER_EMAIL="a@example.com",
            GIT_CONFIG_GLOBAL="/dev/null",
        )

    def write(self, name, text="x\n", mode=0o644):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)
        return path

    def item(self, name, body="true", **lines):
        """An item in devtools/validate.d. Keyword 'side_by_side' becomes the line 'side by side:'."""
        head = "".join(f"# {k.replace('_', ' ')}: {v}\n" for k, v in lines.items())
        text = f"#!/usr/bin/env bash\n# Check {name}.\n{head}{body}\n"
        return self.write(f"devtools/validate.d/{name}", text, 0o755)

    def run(self, *args, **env):
        return subprocess.run(
            [str(self.root / args[0]), *args[1:]],
            cwd="/",
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def validate(self, *args, **env):
        return self.run("devtools/validate", *args, **env)

    def start(self, **env):
        """devtools/validate in the background."""
        return subprocess.Popen(
            [str(self.root / "devtools/validate")],
            env={**self.env, **env},
            stdout=subprocess.PIPE,
            text=True,
        )

    def wait_for(self, path, process):
        """What an item of the running process wrote to path."""
        end = time.monotonic() + 30
        while not (path.exists() and path.read_text().strip()):
            assert process.poll() is None, process.stdout.read()
            if time.monotonic() > end:
                process.terminate()
                raise AssertionError(f"no item wrote {path}")
            time.sleep(0.02)
        return path.read_text().strip()

    def wait_until_gone(self, pid):
        end = time.monotonic() + 30
        while self.running(pid):
            assert time.monotonic() < end, f"process {pid} still runs"
            time.sleep(0.02)

    def running(self, pid):
        """Whether the process runs. One that ended but was not collected yet does not."""
        state = subprocess.run(
            ["ps", "-o", "stat=", "-p", pid],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        return bool(state) and not state.startswith("Z")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.root), *args],
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def commit(self):
        if not (self.root / ".git").exists():
            self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")

    def install(self):
        return subprocess.run(
            [str(PLUGIN / "bin/devtools-kit"), "install", str(self.root)],
            capture_output=True,
            text=True,
            check=False,
        )


@pytest.fixture
def repo(tmp_path):
    # devtools/lib/measure.py names a folder in which it counts the lines that run.
    counted = os.environ.get("DEVTOOLS_KIT_COPIES", "")
    place = tmp_path
    if os.path.isdir(counted):
        place = Path(tempfile.mkdtemp(dir=counted))
    root = place / "repo"
    root.mkdir()
    made = Repo(root, place / "state")
    assert made.install().returncode == 0
    return made
