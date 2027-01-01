#!/usr/bin/env python3
"""Shared session archive mirror layout helpers.

These helpers encode the public-safe archive mirror contract between
`session-archive` and read-only consumers. They intentionally do not parse
session domain semantics, own counters, or decide warning/report policy.

Copied by devtools/build from the marketplace's root lib/ into each plugin
that uses it; edit lib/session_archive_layout.py there, not a plugin's copy.
"""

from __future__ import annotations

import errno
import gzip
import io
import json
import os
import stat
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, BinaryIO, Callable, Generator, Iterator

CLAUDE_HARNESS = "claude-code"
PI_HARNESS = "pi"
CODEX_HARNESS = "codex"
COPILOT_HARNESS = "copilot"
OPENCODE_HARNESS = "opencode"


class ArchiveSafetyError(Exception):
    """Unsafe archive path detected before reading private session data."""


def _entry_label(_path: Path) -> str:
    # Do not echo raw archive/project/session path segments. Hostnames,
    # cwd-derived slugs, and session ids can all be private.
    return "<archive-entry>"


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def resolved_under_root(path: Path, archive_root: Path) -> bool:
    """Return true when the resolved path stays inside the resolved archive root."""
    return _is_relative_to(path.resolve(), archive_root.resolve())


def _has_symlink_component(path: Path, archive_root: Path) -> bool:
    try:
        relative = path.relative_to(archive_root)
    except ValueError:
        relative = Path(path.name)
    current = archive_root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _safe_iterdir(path: Path, archive_root: Path, label: str) -> list[Path]:
    if _has_symlink_component(path, archive_root):
        raise ArchiveSafetyError(f"unsafe symlinked {label}: {_entry_label(path)}")
    try:
        return sorted(path.iterdir())
    except OSError as exc:
        raise ArchiveSafetyError(
            f"unsafe unreadable {label}: {_entry_label(path)}"
        ) from exc


def require_safe_dir(path: Path, archive_root: Path, label: str) -> bool:
    """Validate an optional directory under the archive root.

    Missing directories return false so callers can preserve existing
    absent-harness/no-data behavior. Symlinks and outside-root paths fail closed.
    """
    if _has_symlink_component(path, archive_root):
        raise ArchiveSafetyError(f"unsafe symlinked {label}: {_entry_label(path)}")
    if not path.exists():
        return False
    if not path.is_dir():
        return False
    if not resolved_under_root(path, archive_root):
        raise ArchiveSafetyError(
            f"unsafe {label} outside archive root: {_entry_label(path)}"
        )
    return True


def require_safe_file(
    path: Path,
    archive_root: Path,
    label: str,
    *,
    on_nonregular: Callable[[Path], None] | None = None,
) -> bool:
    """Validate an optional file under the archive root.

    Missing and nonregular entries return false. The callback reports existing
    nonregular entries to callers that need to distinguish them from absence.
    Symlinks and outside-root paths fail closed before any file is opened.
    """
    if _has_symlink_component(path, archive_root):
        raise ArchiveSafetyError(f"unsafe symlinked {label}: {_entry_label(path)}")
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise ArchiveSafetyError(
            f"unsafe unreadable {label}: {_entry_label(path)}"
        ) from exc
    if not stat.S_ISREG(mode):
        if on_nonregular is not None:
            on_nonregular(path)
        return False
    if not resolved_under_root(path, archive_root):
        raise ArchiveSafetyError(
            f"unsafe {label} outside archive root: {_entry_label(path)}"
        )
    return True


def iter_host_dirs(archive_root: Path) -> Iterator[Path]:
    """Yield safe host directories from `<archive_root>/hosts`, sorted by name."""
    hosts_dir = archive_root / "hosts"
    if not require_safe_dir(hosts_dir, archive_root, "hosts directory"):
        return
    for host_dir in _safe_iterdir(hosts_dir, archive_root, "hosts directory"):
        if host_dir.is_symlink():
            raise ArchiveSafetyError(
                f"unsafe symlinked host directory: {_entry_label(host_dir)}"
            )
        if not host_dir.is_dir():
            continue
        if not resolved_under_root(host_dir, archive_root):
            raise ArchiveSafetyError(
                f"unsafe host directory outside archive root: {_entry_label(host_dir)}"
            )
        yield host_dir


def session_id_from_jsonl_path(path: Path) -> str:
    """Return the session id encoded by a `.jsonl` or `.jsonl.gz` filename."""
    if path.name.endswith(".jsonl.gz"):
        return path.name[: -len(".jsonl.gz")]
    if path.name.endswith(".jsonl"):
        return path.name[: -len(".jsonl")]
    return path.stem


def is_jsonl_file_name(name: str) -> bool:
    return name.endswith(".jsonl") or name.endswith(".jsonl.gz")


def _pi_parent_matches(folder: Path, name: str, sessions: Path) -> list[Path]:
    if not require_safe_dir(folder, sessions, "Pi parent directory"):
        return []
    return [
        path
        for path in (folder / name, folder / (name + ".gz"))
        if require_safe_file(path, sessions, "Pi parent file")
    ]


def pi_parent_path(child: Path, parent: object) -> Path | None:
    """Map a producer's parent reference into the enumerated child's Pi mirror.

    Never open a path from the transcript. Resolve only beneath the same host,
    retaining nested project directories and allowing archive compression.
    """
    if not isinstance(parent, str) or "\0" in parent or not is_jsonl_file_name(parent):
        return None
    sessions = next(
        (
            p
            for p in child.parents
            if p.parts[-3:] == ("harnesses", PI_HARNESS, "sessions")
        ),
        None,
    )
    reference = Path(parent)
    if sessions is None:
        return None
    name = reference.name[:-3] if reference.name.endswith(".gz") else reference.name
    if name == ".jsonl":
        return None
    parts = reference.parent.parts
    if reference.is_absolute():
        if ".." in parts:
            return None
        # A project may itself contain a directory named sessions.
        marker = next(
            (
                i
                for i in range(2, len(parts))
                if parts[i - 2 : i + 1]
                in ((".pi", "agent", "sessions"), ("harnesses", "pi", "sessions"))
            ),
            None,
        )
        if marker is None and "sessions" in parts:
            marker = parts.index("sessions")
        if marker is not None:
            folders = [sessions.joinpath(*parts[marker + 1 :])]
        else:
            # A custom source root has no marker, so any suffix may be the
            # project path. The empty one is a file directly in the source
            # root. parts[0] is "/".
            folders = [
                sessions.joinpath(*parts[start:]) for start in range(1, len(parts) + 1)
            ]
    elif not parts or parts[0] == "..":
        # Walk only leading parent steps, never crossing the host's mirror root.
        folder = child.parent
        while parts and parts[0] == "..":
            if folder == sessions:
                return None
            folder = folder.parent
            parts = parts[1:]
        if ".." in parts:
            return None
        folders = [folder.joinpath(*parts)]
    else:
        if ".." in parts:
            return None
        folders = [child.parent / reference.parent]
        # A bare "project/p.jsonl" can also be relative to the store root.
        if not parent.startswith("./") and not _pi_parent_matches(
            folders[0], name, sessions
        ):
            folders = [sessions / reference.parent]
    matches = [
        path
        for folder in folders
        for path in _pi_parent_matches(folder, name, sessions)
    ]
    if len(matches) != 1 or matches[0] == child:
        return None
    return matches[0]


def slug_to_cwd(slug: str) -> str | None:
    """Convert a Claude legacy project slug to a cwd-like path."""
    if not slug:
        return None
    if slug.startswith("-"):
        return "/" + slug[1:].replace("-", "/")
    return slug.replace("-", "/")


def is_claude_subagent_path(path: Path) -> bool:
    """Whether a Claude log is a subagent's, including those a workflow started."""
    return path.parent.name == "subagents" or (
        path.parts[-4:-2] == ("subagents", "workflows")
    )


def iter_claude_subagent_files(
    session_dir: Path,
    archive_root: Path,
    *,
    on_nonregular: Callable[[Path], None] | None = None,
) -> Iterator[Path]:
    """Yield a session's subagent logs, then those of its workflow runs.

    They live in `<sid>/subagents/` and `<sid>/subagents/workflows/<run>/`. The
    `journal.jsonl` beside the latter lists the run's steps and holds no messages.
    """
    label = "subagents directory"
    subagents = session_dir / "subagents"
    if not require_safe_dir(subagents, archive_root, label):
        return
    folders = [subagents]
    workflows = subagents / "workflows"
    if require_safe_dir(workflows, archive_root, label):
        folders += [
            run
            for run in _safe_iterdir(workflows, archive_root, label)
            if require_safe_dir(run, archive_root, label)
        ]
    for folder in folders:
        for path in _safe_iterdir(folder, archive_root, label):
            if (
                path.name.startswith("agent-")
                and is_jsonl_file_name(path.name)
                and require_safe_file(
                    path, archive_root, "subagent file", on_nonregular=on_nonregular
                )
            ):
                yield path


def iter_legacy_claude_jsonl_files(
    archive_root: Path,
    *,
    on_nonregular: Callable[[Path], None] | None = None,
) -> Iterator[tuple[str, str, str, Path]]:
    """Yield `(host, cwd_slug, sid, path)` for legacy Claude mirror JSONL files.

    Parent session files live under
    `hosts/<host>/projects/<cwd-slug>/<sid>.jsonl[.gz]`.
    Subagent files live under
    `hosts/<host>/projects/<cwd-slug>/<sid>/subagents/`, see
    `iter_claude_subagent_files`, and inherit the session directory's id.
    """
    for host_dir in iter_host_dirs(archive_root):
        projects_dir = host_dir / "projects"
        if not require_safe_dir(projects_dir, archive_root, "projects directory"):
            continue
        for project_dir in _safe_iterdir(
            projects_dir, archive_root, "projects directory"
        ):
            if not require_safe_dir(project_dir, archive_root, "project directory"):
                continue
            slug = project_dir.name
            entries = _safe_iterdir(project_dir, archive_root, "project directory")
            for entry in entries:
                if entry.is_dir():
                    continue
                if not is_jsonl_file_name(entry.name):
                    continue
                if require_safe_file(
                    entry, archive_root, "session file", on_nonregular=on_nonregular
                ):
                    yield host_dir.name, slug, session_id_from_jsonl_path(entry), entry
            for entry in entries:
                if _has_symlink_component(entry, archive_root):
                    raise ArchiveSafetyError(
                        f"unsafe symlinked session entry: {_entry_label(entry)}"
                    )
                if not entry.is_dir():
                    continue
                for path in iter_claude_subagent_files(
                    entry, archive_root, on_nonregular=on_nonregular
                ):
                    yield host_dir.name, slug, entry.name, path


def _raise_walk_error(exc: OSError) -> None:
    raise ArchiveSafetyError(
        "unsafe unreadable harness directory: <archive-entry>"
    ) from exc


def iter_harness_jsonl_files(
    archive_root: Path,
    harness: str,
    *,
    recursive: bool = True,
    on_nonregular: Callable[[Path], None] | None = None,
) -> Iterator[tuple[str, str, str, Path]]:
    """Yield `(host, session_dir, sid, path)` for harness JSONL mirrors.

    JSONL harnesses live under
    `hosts/<host>/harnesses/<harness>/sessions/...`.
    Codex and Pi use recursive traversal. Copilot uses one directory per session.
    Copilot names every log `events.jsonl`, so its session id is `session_dir`,
    not the id derived from the file name.
    """
    for host_dir in iter_host_dirs(archive_root):
        sessions_root = host_dir / "harnesses" / harness / "sessions"
        if not require_safe_dir(sessions_root, archive_root, "harness sessions"):
            continue
        if recursive:
            for dirpath, dirnames, filenames in os.walk(
                sessions_root, followlinks=False, onerror=_raise_walk_error
            ):
                current = Path(dirpath)
                if not resolved_under_root(current, archive_root):
                    raise ArchiveSafetyError(
                        f"unsafe harness directory outside archive root: {_entry_label(current)}"
                    )
                for name in list(dirnames):
                    child = current / name
                    if child.is_symlink():
                        raise ArchiveSafetyError(
                            f"unsafe symlinked harness entry: {_entry_label(child)}"
                        )
                dirnames.sort()
                for name in sorted(filenames):
                    path = current / name
                    if path.is_symlink():
                        raise ArchiveSafetyError(
                            f"unsafe symlinked harness entry: {_entry_label(path)}"
                        )
                    if not is_jsonl_file_name(path.name):
                        continue
                    if not require_safe_file(
                        path,
                        archive_root,
                        "harness session file",
                        on_nonregular=on_nonregular,
                    ):
                        continue
                    rel = path.relative_to(sessions_root)
                    session_dir = rel.parts[0] if len(rel.parts) > 1 else ""
                    if harness == PI_HARNESS:
                        session_dir = "/".join(rel.parts[:-1])
                    yield (
                        host_dir.name,
                        session_dir,
                        session_id_from_jsonl_path(path),
                        path,
                    )
            continue
        for session_dir in _safe_iterdir(
            sessions_root, archive_root, "harness sessions"
        ):
            if not require_safe_dir(
                session_dir, archive_root, "harness session directory"
            ):
                continue
            for path in _safe_iterdir(
                session_dir, archive_root, "harness session directory"
            ):
                if not is_jsonl_file_name(path.name):
                    continue
                if not require_safe_file(
                    path,
                    archive_root,
                    "harness session file",
                    on_nonregular=on_nonregular,
                ):
                    continue
                yield (
                    host_dir.name,
                    session_dir.name,
                    session_dir.name
                    if harness == COPILOT_HARNESS
                    else session_id_from_jsonl_path(path),
                    path,
                )


def iter_opencode_snapshots(archive_root: Path) -> Iterator[tuple[str, Path]]:
    """Yield `(host, path)` for OpenCode snapshot mirrors."""
    for host_dir in iter_host_dirs(archive_root):
        path = host_dir / "harnesses" / OPENCODE_HARNESS / "latest" / "opencode.db.gz"
        if require_safe_file(path, archive_root, "opencode snapshot"):
            yield host_dir.name, path


@contextmanager
def open_regular_file(path: Path) -> Generator[BinaryIO, None, None]:
    """Recheck the file at open time, even if discovery already validated it."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENXIO, errno.EMLINK):
            raise ArchiveSafetyError("unsafe session file: <archive-entry>") from exc
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ArchiveSafetyError("unsafe session file: <archive-entry>")
        with os.fdopen(fd, "rb", closefd=False) as raw:
            yield raw
    finally:
        os.close(fd)


@contextmanager
def open_jsonl_binary(
    path: Path,
) -> Generator[BinaryIO | gzip.GzipFile, None, None]:
    """Stream a plain or gzip JSONL file as bytes."""
    with open_regular_file(path) as raw:
        if path.name.endswith(".gz"):
            # gzip does not close a caller-supplied file object.
            with gzip.GzipFile(fileobj=raw, mode="rb") as stream:
                yield stream
        else:
            yield raw


@contextmanager
def open_jsonl(path: Path) -> Generator[IO[str], None, None]:
    """Stream plain or gzip JSONL as text, replacing undecodable bytes."""
    with open_jsonl_binary(path) as raw:
        with io.TextIOWrapper(raw, encoding="utf-8", errors="replace") as stream:
            yield stream


def _sync_date(value: object) -> str | None:
    if isinstance(value, str):
        if value.endswith(("Z", "z")):
            value = value[:-1] + "+00:00"
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return (
                stamp.astimezone(timezone.utc)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z")
            )
        except (ValueError, OverflowError):
            return None
    return None


def host_syncs(archive_root: Path) -> list[dict[str, str]]:
    """Describe each mirrored host in directory order without exposing its name or errors."""
    rows = []
    for index, folder in enumerate(iter_host_dirs(archive_root), 1):
        path = folder / ".meta" / "last-sync.json"
        row = {"host": str(index), "status": "missing"}
        rows.append(row)
        row["status"] = "unreadable"
        try:
            if not require_safe_file(path, archive_root, "sync metadata"):
                row["status"] = "missing"
                continue
            with open_jsonl_binary(path) as source:
                data = json.load(source)
        except ArchiveSafetyError as exc:
            if not isinstance(exc.__cause__, OSError):
                raise
            continue
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(data, dict):
            continue
        completed = _sync_date(data.get("completed"))
        if completed and not data.get("errors"):
            row.update(status="complete", completed=completed)
        elif data.get("errors") or data.get("completed") is None:
            row["status"] = "incomplete"
            if started := _sync_date(data.get("started")):
                row["attempted"] = started
    return rows
