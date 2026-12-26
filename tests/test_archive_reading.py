"""lib/session_archive_layout.py: which files of an archive are sessions, and damaged ones.

test_session_archive_layout.py has the paths of each client and the checks against links that
lead out of an archive.
"""

from __future__ import annotations

import gzip
import os
import sys
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import session_archive_layout as layout


def write(path: Path, content: bytes = b"{}\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(content) if path.suffix == ".gz" else content)
    return path


def test_claude_sessions_of_all_hosts_in_order_and_nothing_else(tmp_path):
    for name in (
        "hosts/b/projects/-p/2.jsonl",
        "hosts/a/projects/-q/1.jsonl.gz",
        "hosts/a/projects/-p/2.jsonl",
        "hosts/a/projects/-p/1.jsonl.gz",
        "hosts/a/projects/-p/1/subagents/agent-x.jsonl",
        # None of these is a session.
        "hosts/notes.jsonl",
        "hosts/a/projects/loose.jsonl",
        "hosts/a/projects/-p/1.jsonl.gz.size",
        "hosts/a/projects/-p/1.jsonl.tmp",
        "hosts/a/projects/-p/1/tool-results/agent-x.jsonl",
        "hosts/a/projects/-p/1/subagents/agent-x.meta.json",
        "hosts/a/projects/-p/1/subagents/notes.jsonl",
        "hosts/a/projects/-p/folder.jsonl/x.jsonl",
        "hosts/c/other/-p/1.jsonl",
    ):
        write(tmp_path / name)
    found = [row[:3] for row in layout.iter_legacy_claude_jsonl_files(tmp_path)]
    assert found == [
        ("a", "-p", "1"),
        ("a", "-p", "2"),
        ("a", "-p", "1"),
        ("a", "-q", "1"),
        ("b", "-p", "2"),
    ]
    assert [path.name for path in layout.iter_host_dirs(tmp_path)] == ["a", "b", "c"]


def test_other_clients_in_order_and_nothing_else(tmp_path):
    for name in (
        "codex/sessions/2026/02/b.jsonl.gz",
        "codex/sessions/2026/01/c.jsonl",
        "codex/sessions/a.jsonl",
        "codex/sessions/2026/01/c.jsonl.size",
        "codex/a.jsonl",
        "copilot/sessions/two/events.jsonl.gz",
        "copilot/sessions/one/events.jsonl",
        "copilot/sessions/one/workspace.yaml",
        "copilot/sessions/one/deeper/events.jsonl",
        "copilot/sessions/loose.jsonl",
        "opencode/latest/opencode.db",
    ):
        write(tmp_path / "hosts/a/harnesses" / name)
    write(tmp_path / "hosts/b/harnesses/opencode/latest/opencode.db.gz")
    codex = layout.iter_harness_jsonl_files(tmp_path, "codex")
    assert [row[:3] for row in codex] == [
        ("a", "", "a"),
        ("a", "2026", "c"),
        ("a", "2026", "b"),
    ]
    copilot = layout.iter_harness_jsonl_files(tmp_path, "copilot", recursive=False)
    assert [row[:3] for row in copilot] == [("a", "one", "one"), ("a", "two", "two")]
    assert [host for host, _ in layout.iter_opencode_snapshots(tmp_path)] == ["b"]


@pytest.mark.parametrize(
    "client, link",
    [
        ("codex", "codex"),
        ("codex", "codex/sessions"),
        ("codex", "codex/sessions/2026"),
        ("codex", "codex/sessions/2026/x.jsonl"),
        ("codex", "codex/sessions/2026/x.txt"),
        ("copilot", "copilot/sessions/one"),
        ("copilot", "copilot/sessions/one/events.jsonl"),
    ],
)
def test_a_link_among_the_sessions_stops_the_reading(tmp_path, client, link):
    outside = write(tmp_path / "outside/events.jsonl")
    archive = tmp_path / "archive"
    path = archive / "hosts/a/harnesses" / link
    path.parent.mkdir(parents=True)
    path.symlink_to(outside if path.suffix else outside.parent)
    with pytest.raises(layout.ArchiveSafetyError) as error:
        list(layout.iter_harness_jsonl_files(archive, client, recursive=False))
        list(layout.iter_harness_jsonl_files(archive, client))
    # Names in an archive can be private.
    assert str(tmp_path) not in str(error.value) and "events" not in str(error.value)


def test_an_archive_may_itself_be_behind_a_link(tmp_path):
    write(tmp_path / "disk/hosts/a/projects/-p/1.jsonl")
    write(tmp_path / "disk/hosts/a/harnesses/pi/sessions/p/1.jsonl")
    (tmp_path / "archive").symlink_to(tmp_path / "disk")
    archive = tmp_path / "archive"
    assert len(list(layout.iter_legacy_claude_jsonl_files(archive))) == 1
    assert len(list(layout.iter_harness_jsonl_files(archive, "pi"))) == 1


def test_a_pipe_among_the_sessions_is_reported_and_left_out(tmp_path):
    names = (
        "hosts/a/projects/-p/1.jsonl",
        "hosts/a/harnesses/codex/sessions/2026/1.jsonl",
        "hosts/a/harnesses/copilot/sessions/one/events.jsonl",
    )
    for name in names:
        write((tmp_path / name).with_name("good.jsonl"))
        os.mkfifo(tmp_path / name)
    reported: list[Path] = []
    report = reported.append
    found = [
        *layout.iter_legacy_claude_jsonl_files(tmp_path, on_nonregular=report),
        *layout.iter_harness_jsonl_files(tmp_path, "codex", on_nonregular=report),
        *layout.iter_harness_jsonl_files(
            tmp_path, "copilot", recursive=False, on_nonregular=report
        ),
    ]
    assert [row[3].name for row in found] == ["good.jsonl"] * 3
    assert reported == [tmp_path / name for name in names]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every folder")
@pytest.mark.parametrize("locked", ["hosts", "hosts/a/harnesses/codex/sessions/2026"])
def test_a_folder_that_cannot_be_read_is_an_error_and_not_empty(tmp_path, locked):
    write(tmp_path / "hosts/a/harnesses/codex/sessions/2026/1.jsonl")
    (tmp_path / locked).chmod(0o300)
    try:
        with pytest.raises(layout.ArchiveSafetyError, match="unreadable"):
            list(layout.iter_harness_jsonl_files(tmp_path, "codex"))
    finally:
        (tmp_path / locked).chmod(0o700)


@pytest.mark.parametrize("opener", [layout.open_jsonl, layout.open_jsonl_binary])
def test_a_damaged_compressed_log_is_an_error_and_not_a_short_log(tmp_path, opener):
    path = write(tmp_path / "1.jsonl.gz", os.urandom(50_000).hex().encode())
    whole = path.read_bytes()
    for damaged in (whole[:-1], whole[:-9], whole[: len(whole) // 2], b"{}\n"):
        path.write_bytes(damaged)
        with pytest.raises((EOFError, OSError, zlib.error)):
            with opener(path) as handle:
                handle.read()
    flipped = bytearray(whole)
    flipped[len(whole) // 2] ^= 0xFF
    path.write_bytes(bytes(flipped))
    with pytest.raises((EOFError, OSError, zlib.error)):
        with opener(path) as handle:
            handle.read()


@pytest.mark.parametrize("opener", [layout.open_jsonl, layout.open_jsonl_binary])
def test_every_handle_is_closed_also_after_an_error(tmp_path, monkeypatch, opener):
    opened = []
    start = os.open

    def record(*args, **options):
        opened.append(start(*args, **options))
        return opened[-1]

    monkeypatch.setattr(layout.os, "open", record)
    for name in ("1.jsonl", "2.jsonl.gz"):
        path = write(tmp_path / name)
        with pytest.raises(RuntimeError):
            with opener(path) as handle:
                assert handle.read()
                raise RuntimeError
        with pytest.raises(OSError):
            os.fstat(opened[-1])
    assert len(opened) == 2


@pytest.mark.parametrize(
    "name, expected",
    [
        ("a.b.jsonl.gz", "a.b"),
        ("a.b.jsonl", "a.b"),
        ("a.jsonl.jsonl", "a.jsonl"),
        ("a.db", "a"),
    ],
)
def test_the_id_in_a_file_name(name, expected):
    assert layout.session_id_from_jsonl_path(Path("/x") / name) == expected


def test_the_folder_of_a_claude_project():
    assert layout.slug_to_cwd("") is None
    assert layout.slug_to_cwd("-srv-app") == "/srv/app"


def test_a_pi_parent_that_is_no_log_is_not_followed(tmp_path):
    sessions = tmp_path / "hosts/a/harnesses/pi/sessions"
    child = write(sessions / "p/child.jsonl")
    write(sessions / "p/.jsonl")
    (sessions / "p/folder.jsonl").mkdir()
    for reference in (
        "p.txt",
        "gone.jsonl",
        ".jsonl",
        "folder.jsonl",
        "a\0b.jsonl",
        "/x/.pi/agent/sessions/../p/child.jsonl",
        "../../../../b/p.jsonl",
        "../p/../p/child.jsonl",
    ):
        assert layout.pi_parent_path(child, reference) is None, reference
