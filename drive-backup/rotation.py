"""Check one stable restic pack group, advancing only after a successful read."""

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

GROUPS = 20


def rotate(folder, restic):
    config = json.loads(
        subprocess.check_output([*restic, "--no-lock", "cat", "config"])
    )
    identity = config["id"]
    if not re.fullmatch("[0-9a-f]{64}", identity):
        raise ValueError("Invalid repository identity")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = folder / identity
    with state.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            group = int(state.read_text())
        except FileNotFoundError:
            group = 1
        if not 1 <= group <= GROUPS:
            raise ValueError("Invalid check position")
        part = f"{group}/{GROUPS}"
        with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as pending:
            path = Path(pending.name)
            try:
                pending.write(f"{group % GROUPS + 1}\n")
                pending.flush()
                os.fsync(pending.fileno())
                print(f"Checking pack group {part}", flush=True)
                subprocess.run(
                    [*restic, "check", "--read-data-subset", part], check=True
                )
                path.replace(state)
            finally:
                path.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        rotate(Path(sys.argv[1]), sys.argv[2:])
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
    except BlockingIOError:
        sys.exit("A rotating check is already running for this repository.")
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit(
            "Cannot read the repository identity or save the rotation position. Check the local data folder."
        )
