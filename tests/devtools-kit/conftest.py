"""A small repository with the kit in it."""

import os
import subprocess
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
            GIT_CONFIG_GLOBAL="/dev/null",
        )

    def write(self, name, text="x\n", mode=0o644):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)
        return path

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

    def install(self):
        return subprocess.run(
            [str(PLUGIN / "bin/devtools-kit"), "install", str(self.root)],
            capture_output=True,
            text=True,
            check=False,
        )


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    made = Repo(root, tmp_path / "state")
    assert made.install().returncode == 0
    return made
