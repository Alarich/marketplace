"""Check one stable restic pack group, advancing only after a successful read."""

import fcntl
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

GROUPS = 20


def rotate(folder, restic):
    config = json.loads(subprocess.check_output([*restic, "cat", "config"]))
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
        print(f"Checking pack group {part}", flush=True)
        subprocess.run([*restic, "check", "--read-data-subset", part], check=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as pending:
            pending.write(f"{group % GROUPS + 1}\n")
        Path(pending.name).replace(state)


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
