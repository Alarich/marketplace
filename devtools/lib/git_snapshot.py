"""Materialize raw Git index or commit blobs for scanners, without filters or live links."""

import os
import subprocess
from pathlib import Path


def copy_index(root: Path, destination: Path) -> list:
    listed = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=root)
    entries = []
    for entry in filter(None, listed.split(b"\0")):
        meta, name = entry.split(b"\t", 1)
        mode, oid, stage = meta.split()
        if stage != b"0":
            raise ValueError("unmerged entries in Git index")
        entries.append((mode, oid, name))
    return copy_blobs(root, entries, destination)


def copy_commits(root: Path, commits: list, destination: Path) -> dict:
    """Copy each file version the commits add, once, to destination/<commit>/<path>,
    and each commit's message to destination/<commit>.message/commit message.

    Returns {folder: [copied files]}. Files a merge takes unchanged from
    one parent are left out: they belong to the commit that wrote them. Raises
    ValueError unless Git read every commit, each given as a full object ID.
    """
    listed = subprocess.run(
        ["git", "--no-replace-objects", "diff-tree", "--stdin", "--root", "-r", "-c"]
        + ["--raw", "-z", "--no-renames", "--no-abbrev", "--always"],
        cwd=root,
        input="".join(f"{commit}\n" for commit in commits).encode(),
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    added = {}
    seen = set()
    fields = iter(listed.split(b"\0"))
    for field in fields:
        if not field.startswith(b":"):
            entries = added.setdefault(field.decode(), []) if field else []
            continue
        # One colon, mode and blob per parent, then the commit's own: a merge has
        # "::<mode> <mode> <mode> <oid> <oid> <oid> <status>".
        parents = len(field) - len(field.lstrip(b":"))
        meta = field[parents:].split()
        mode, oid, name = meta[parents], meta[2 * parents + 1], next(fields)
        if mode != b"000000" and (oid, name) not in seen:
            seen.add((oid, name))
            entries.append((mode, oid, name))
    # diff-tree exits 0 for a line it cannot use. With --always it names every
    # commit it did read, empty ones too.
    unread = [commit for commit in commits if commit not in added]
    if unread:
        raise ValueError(f"no commit read for {', '.join(unread)}")
    copied = {
        commit: copy_blobs(root, entries, destination / commit)
        for commit, entries in added.items()
        if entries
    }
    copied.update(copy_messages(root, commits, destination))
    return copied


def copy_messages(root: Path, commits: list, destination: Path) -> dict:
    output = subprocess.run(
        ["git", "--no-replace-objects", "cat-file", "--batch"],
        cwd=root,
        input="".join(f"{commit}\n" for commit in commits).encode(),
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    copied = {}
    start = 0
    for commit in commits:
        end = output.index(b"\n", start)
        header = output[start:end].split()
        if len(header) != 3 or header[:2] != [commit.encode(), b"commit"]:
            raise ValueError(f"cannot read commit {commit}")
        start = end + 1
        end = start + int(header[2])
        # The author and committer lines, with their addresses, are not scanned.
        message = output[start:end].partition(b"\n\n")[2]
        start = end + 1
        folder = f"{commit}.message"
        target = destination / folder / "commit message"
        target.parent.mkdir(parents=True)
        target.write_bytes(message)
        copied[folder] = [target]
    return copied


def copy_blobs(root: Path, entries: list, destination: Path) -> list:
    """Copy (mode, blob, path) entries to destination and return the files."""
    copied = []
    with subprocess.Popen(
        ["git", "--no-replace-objects", "cat-file", "--batch"],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as reader:
        requests, blobs = reader.stdin, reader.stdout
        assert requests is not None and blobs is not None
        for mode, oid, name in entries:
            relative = Path(os.fsdecode(name))
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("unsafe path in Git tree or index")
            # A submodule has a path to check but no contents: copy an empty file.
            submodule = mode == b"160000"
            size = 0
            if not submodule:
                requests.write(oid + b"\n")
                requests.flush()
                header = blobs.readline().split()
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
                    data = blobs.read(min(remaining, 1024 * 1024))
                    if not data:
                        raise ValueError(f"incomplete Git blob for {relative}")
                    handle.write(data)
                    remaining -= len(data)
            if not submodule and blobs.read(1) != b"\n":
                raise ValueError(f"incomplete Git blob for {relative}")
            copied.append(target)
        requests.close()
        if reader.wait():
            raise ValueError("Git blob read failed")
    return copied
