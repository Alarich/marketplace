"""Materialize raw Git index blobs for scanners, without filters or live links."""

import os
import subprocess
from pathlib import Path


def copy_index(root: Path, destination: Path) -> list:
    entries = subprocess.check_output(
        ["git", "ls-files", "--stage", "-z"], cwd=root
    ).split(b"\0")
    copied = []
    with subprocess.Popen(
        ["git", "cat-file", "--batch"],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as reader:
        for entry in entries:
            if not entry:
                continue
            meta, name = entry.split(b"\t", 1)
            mode, oid, stage = meta.split()
            if stage != b"0":
                raise ValueError("unmerged entries in Git index")
            if mode == b"160000":  # A submodule commit has no file contents.
                continue
            relative = Path(os.fsdecode(name))
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("unsafe index path")
            reader.stdin.write(oid + b"\n")
            reader.stdin.flush()
            header = reader.stdout.readline().split()
            if len(header) != 3 or header[:2] != [oid, b"blob"]:
                raise ValueError(f"cannot read Git blob for {relative}")
            size = int(header[2])
            target = destination / relative
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                # Symlinks store the link text. Never follow them out of the snapshot.
                handle = target.open("xb")
            except (FileExistsError, NotADirectoryError):
                # Fail closed: a checkout here would lose one of the files too.
                raise ValueError(
                    f"{relative} collides with another index path on this filesystem "
                    "(names differing only in case or Unicode form); rename one"
                ) from None
            with handle:
                remaining = size
                while remaining:
                    data = reader.stdout.read(min(remaining, 1024 * 1024))
                    if not data:
                        raise ValueError(f"incomplete Git blob for {relative}")
                    handle.write(data)
                    remaining -= len(data)
            if reader.stdout.read(1) != b"\n":
                raise ValueError(f"incomplete Git blob for {relative}")
            copied.append(target)
        reader.stdin.close()
        if reader.wait():
            raise ValueError("Git index read failed")
    return copied
