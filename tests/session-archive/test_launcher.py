import os
import subprocess
from pathlib import Path

import pytest


LAUNCHER = (
    Path(__file__).resolve().parents[2] / "session-archive" / "bin" / "session-archive"
)


@pytest.mark.parametrize("linked", [False, True])
def test_launcher_works_without_gnu_readlink(tmp_path, linked):
    bin_dir = tmp_path / "external bin"
    bin_dir.mkdir()
    readlink = bin_dir / "readlink"
    readlink.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    readlink.chmod(0o755)
    launcher = LAUNCHER
    if linked:
        target = bin_dir / "target"
        target.symlink_to(LAUNCHER)
        launcher = bin_dir / "session-archive"
        launcher.symlink_to(target.name)

    result = subprocess.run(
        [launcher, "--help"],
        cwd=tmp_path,
        env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"),
        capture_output=True,
        text=True,
        check=True,
    )

    assert "usage: session-archive" in result.stdout
