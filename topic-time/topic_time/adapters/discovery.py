"""List mirror files without revalidating a directory for each of its leaves."""

from __future__ import annotations

import os
from pathlib import Path

from session_archive_layout import (
    ArchiveSafetyError,
    is_jsonl_file_name,
    iter_host_dirs,
    require_safe_dir,
    session_id_from_jsonl_path,
)


def _entries(path: Path, label: str):
    try:
        # Open the directory itself without following a replacement symlink.
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with os.scandir(fd) as entries:
                # Read classifications before closing the directory descriptor.
                return sorted(
                    (
                        entry.name,
                        entry.is_symlink(),
                        entry.is_dir(follow_symlinks=False),
                        entry.is_file(follow_symlinks=False),
                    )
                    for entry in entries
                )
        finally:
            os.close(fd)
    except OSError as exc:
        raise ArchiveSafetyError(f"unsafe unreadable {label}: <archive-entry>") from exc


def _reject_link(link: bool, label: str) -> None:
    if link:
        raise ArchiveSafetyError(f"unsafe symlinked {label}: <archive-entry>")


def _claude_subagent_files(session: Path, root: Path):
    """The shared `iter_claude_subagent_files`, with one listing per folder."""
    label = "subagents directory"
    subagents = session / "subagents"
    if not require_safe_dir(subagents, root, label):
        return
    entries = _entries(subagents, label)
    folders = [(subagents, entries)]
    if any(name == "workflows" for name, *_ in entries):
        workflows = subagents / "workflows"
        if require_safe_dir(workflows, root, label):
            for name, link, directory, _ in _entries(workflows, label):
                _reject_link(link, label)
                run = workflows / name
                if directory and require_safe_dir(run, root, label):
                    folders.append((run, _entries(run, label)))
    for folder, entries in folders:
        for name, link, _, regular in entries:
            if name.startswith("agent-") and is_jsonl_file_name(name):
                _reject_link(link, "subagent file")
                if regular:
                    yield folder / name


def iter_legacy_claude_jsonl_files(archive_root: Path):
    for host in iter_host_dirs(archive_root):
        projects = host / "projects"
        if not require_safe_dir(projects, archive_root, "projects directory"):
            continue
        for project, link, directory, _ in _entries(projects, "projects directory"):
            _reject_link(link, "project directory")
            if not directory:
                continue
            project_path = projects / project
            if not require_safe_dir(project_path, archive_root, "project directory"):
                continue
            entries = _entries(project_path, "project directory")
            for name, link, _, regular in entries:
                _reject_link(link, "session entry")
                if regular and is_jsonl_file_name(name):
                    yield (
                        host.name,
                        project,
                        session_id_from_jsonl_path(Path(name)),
                        project_path / name,
                    )
            for sid, _, directory, _ in entries:
                if not directory:
                    continue
                for path in _claude_subagent_files(project_path / sid, archive_root):
                    yield host.name, project, sid, path


def _recursive_logs(
    folder: Path, root: Path, harness: str, parts: tuple[str, ...] = ()
):
    entries = _entries(folder, "harness directory")
    for name, link, _, regular in entries:
        _reject_link(link, "harness entry")
        if regular and is_jsonl_file_name(name):
            session = (
                "/".join(parts) if harness == "pi" else (parts[0] if parts else "")
            )
            yield session, folder / name
    for name, _, directory, _ in entries:
        if directory:
            child = folder / name
            if require_safe_dir(child, root, "harness directory"):
                yield from _recursive_logs(child, root, harness, (*parts, name))


def iter_harness_jsonl_files(
    archive_root: Path, harness: str, *, recursive: bool = True
):
    for host in iter_host_dirs(archive_root):
        sessions = host / "harnesses" / harness / "sessions"
        if not require_safe_dir(sessions, archive_root, "harness sessions"):
            continue
        if recursive:
            for session, path in _recursive_logs(sessions, archive_root, harness):
                yield host.name, session, session_id_from_jsonl_path(path), path
            continue
        for session, link, directory, _ in _entries(sessions, "harness sessions"):
            _reject_link(link, "harness session directory")
            if not directory:
                continue
            if not require_safe_dir(
                sessions / session, archive_root, "harness session directory"
            ):
                continue
            for name, link, _, regular in _entries(
                sessions / session, "harness session directory"
            ):
                if is_jsonl_file_name(name):
                    _reject_link(link, "harness session file")
                    if regular:
                        path = sessions / session / name
                        sid = (
                            session
                            if harness == "copilot"
                            else session_id_from_jsonl_path(path)
                        )
                        yield host.name, session, sid, path
