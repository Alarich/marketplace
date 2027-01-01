from __future__ import annotations

import gzip
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

import session_archive_layout as layout  # noqa: E402
from session_archive_layout import (  # noqa: E402
    ArchiveSafetyError,
    iter_harness_jsonl_files,
    iter_host_dirs,
    iter_legacy_claude_jsonl_files,
    iter_opencode_snapshots,
    open_jsonl,
    require_safe_file,
    slug_to_cwd,
)

ARCHIVE_PY = ROOT / "session-archive" / "archive.py"


def load_archive():
    sys.path.insert(0, str(ARCHIVE_PY.parent))
    loader = importlib.machinery.SourceFileLoader(
        "session_archive_layout_producer_mod", str(ARCHIVE_PY)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def write_gzip_jsonl(path: Path, body: str = '{"synthetic": true}\n') -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write(body)


def test_archive_layout_discovers_synthetic_supported_path_shapes(tmp_path):
    archive = tmp_path / "archive"
    claude = (
        archive / "hosts/example-host/projects/-synthetic-project/session-001.jsonl"
    )
    claude.parent.mkdir(parents=True, exist_ok=True)
    claude.write_text('{"type":"user"}\n', encoding="utf-8")
    subagent = (
        archive
        / "hosts/example-host/projects/-synthetic-project/session-001/subagents/agent-a.jsonl.gz"
    )
    write_gzip_jsonl(subagent)
    pi = archive / "hosts/example-host/harnesses/pi/sessions/pi-dir/pi-001.jsonl.gz"
    write_gzip_jsonl(pi)
    codex = (
        archive / "hosts/example-host/harnesses/codex/sessions/2026/01/codex-001.jsonl"
    )
    codex.parent.mkdir(parents=True, exist_ok=True)
    codex.write_text('{"type":"session_meta"}\n', encoding="utf-8")
    opencode = archive / "hosts/example-host/harnesses/opencode/latest/opencode.db.gz"
    opencode.parent.mkdir(parents=True, exist_ok=True)
    opencode.write_bytes(b"synthetic opencode placeholder")

    assert [path.name for path in iter_host_dirs(archive)] == ["example-host"]
    assert slug_to_cwd("-synthetic-project") == "/synthetic/project"
    assert slug_to_cwd("synthetic-project") == "synthetic/project"
    assert [
        (host, slug, sid, path.name)
        for host, slug, sid, path in iter_legacy_claude_jsonl_files(archive)
    ] == [
        ("example-host", "-synthetic-project", "session-001", "session-001.jsonl"),
        ("example-host", "-synthetic-project", "session-001", "agent-a.jsonl.gz"),
    ]
    assert [
        (host, session_dir, sid, path.name)
        for host, session_dir, sid, path in iter_harness_jsonl_files(
            archive, "pi", recursive=False
        )
    ] == [("example-host", "pi-dir", "pi-001", "pi-001.jsonl.gz")]
    assert [
        (host, session_dir, sid, path.name)
        for host, session_dir, sid, path in iter_harness_jsonl_files(archive, "codex")
    ] == [("example-host", "2026", "codex-001", "codex-001.jsonl")]
    assert [(host, path.name) for host, path in iter_opencode_snapshots(archive)] == [
        ("example-host", "opencode.db.gz")
    ]

    with open_jsonl(pi) as handle:
        assert handle.readline().strip() == '{"synthetic": true}'


def test_claude_workflow_agents_belong_to_the_parent_session(tmp_path):
    project = tmp_path / "hosts/example-host/projects/-synthetic-project"
    for name in (
        "workflows/run-a/agent-b.jsonl.gz",
        "workflows/run-a/journal.jsonl.gz",
        "workflows/run-a/agent-b.jsonl.gz.size",
        "workflows/agent-loose.jsonl.gz",
        "agent-a.jsonl.gz",
    ):
        write_gzip_jsonl(project / "session-001/subagents" / name)
    write_gzip_jsonl(project / "session-001.jsonl.gz")

    found = [
        (sid, path.name, layout.is_claude_subagent_path(path))
        for _, _, sid, path in iter_legacy_claude_jsonl_files(tmp_path)
    ]
    assert found == [
        ("session-001", "session-001.jsonl.gz", False),
        ("session-001", "agent-a.jsonl.gz", True),
        ("session-001", "agent-b.jsonl.gz", True),
    ]


@pytest.mark.parametrize("linked", ["workflows", "workflows/run", "workflows/run/file"])
def test_claude_workflow_symlinks_fail_closed(tmp_path, linked):
    outside = tmp_path / "outside"
    write_gzip_jsonl(outside / "run/agent-a.jsonl.gz")
    source = {
        "workflows": outside,
        "workflows/run": outside / "run",
        "workflows/run/file": outside / "run/agent-a.jsonl.gz",
    }[linked]
    archive = tmp_path / "archive"
    subagents = archive / "hosts/example-host/projects/-example/session/subagents"
    link = subagents / linked.replace("file", "agent-a.jsonl.gz")
    link.parent.mkdir(parents=True)
    link.symlink_to(source)

    with pytest.raises(ArchiveSafetyError, match="unsafe symlinked subagent"):
        list(iter_legacy_claude_jsonl_files(archive))


def test_claude_workflow_fifo_is_reported_and_not_yielded(tmp_path):
    run = (
        tmp_path / "hosts/example-host/projects/-example/session/subagents/workflows/r"
    )
    run.mkdir(parents=True)
    os.mkfifo(run / "agent-a.jsonl")
    reported = []
    assert not list(
        iter_legacy_claude_jsonl_files(tmp_path, on_nonregular=reported.append)
    )
    assert reported == [run / "agent-a.jsonl"]


def test_archive_layout_missing_roots_and_symlinks_are_safe(tmp_path):
    archive = tmp_path / "archive"
    assert list(iter_host_dirs(archive)) == []
    assert list(iter_legacy_claude_jsonl_files(archive)) == []
    assert list(iter_harness_jsonl_files(archive, "pi")) == []
    assert list(iter_opencode_snapshots(archive)) == []

    outside = tmp_path / "outside"
    outside.mkdir()
    hosts = archive / "hosts"
    hosts.mkdir(parents=True)
    (hosts / "example-host").symlink_to(outside, target_is_directory=True)

    try:
        list(iter_host_dirs(archive))
    except ArchiveSafetyError as exc:
        assert "unsafe symlinked host directory" in str(exc)
        assert str(outside) not in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected symlinked host directory to fail")

    intermediate_archive = tmp_path / "intermediate-archive"
    real_projects = tmp_path / "real-projects"
    real_projects.mkdir()
    host = intermediate_archive / "hosts" / "example-host"
    host.mkdir(parents=True)
    (host / "projects").symlink_to(real_projects, target_is_directory=True)
    try:
        list(iter_legacy_claude_jsonl_files(intermediate_archive))
    except ArchiveSafetyError as exc:
        assert "unsafe symlinked projects directory" in str(exc)
        assert str(real_projects) not in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected symlinked intermediate directory to fail")

    outside_file = tmp_path / "outside-file.jsonl"
    outside_file.write_text("{}\n", encoding="utf-8")
    try:
        require_safe_file(outside_file, archive, "session file")
    except ArchiveSafetyError as exc:
        assert "outside archive root" in str(exc)
        assert str(outside_file) not in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected outside-root file to fail")

    broken_archive = tmp_path / "broken-archive"
    broken_hosts = broken_archive / "hosts"
    broken_hosts.mkdir(parents=True)
    (broken_hosts / "broken-host").symlink_to(tmp_path / "missing-target")
    try:
        list(iter_host_dirs(broken_archive))
    except ArchiveSafetyError as exc:
        assert "unsafe symlinked host directory" in str(exc)
        assert "broken-host" not in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected broken symlinked host directory to fail")

    opencode_archive = tmp_path / "opencode-archive"
    broken_snapshot = (
        opencode_archive / "hosts/example-host/harnesses/opencode/latest/opencode.db.gz"
    )
    broken_snapshot.parent.mkdir(parents=True)
    broken_snapshot.symlink_to(tmp_path / "missing-opencode.db.gz")
    try:
        list(iter_opencode_snapshots(opencode_archive))
    except ArchiveSafetyError as exc:
        assert "unsafe symlinked opencode snapshot" in str(exc)
        assert "opencode.db.gz" not in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected broken symlinked opencode snapshot to fail")


def test_iterdir_errors_fail_closed_without_raw_paths(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    projects = archive / "hosts/example-host/projects"
    projects.mkdir(parents=True)
    real_iterdir = layout.Path.iterdir

    def fake_iterdir(self):
        if self == projects:
            raise PermissionError(str(projects))
        return real_iterdir(self)

    monkeypatch.setattr(layout.Path, "iterdir", fake_iterdir)
    try:
        list(iter_legacy_claude_jsonl_files(archive))
    except ArchiveSafetyError as exc:
        assert "unreadable projects directory" in str(exc)
        assert str(projects) not in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected raw iterdir error to fail closed")


def test_recursive_harness_walk_errors_fail_closed(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    sessions_root = archive / "hosts/example-host/harnesses/codex/sessions"
    sessions_root.mkdir(parents=True)

    def fake_walk(_root, *, followlinks, onerror):
        assert followlinks is False
        onerror(OSError("synthetic denied"))
        return iter(())

    monkeypatch.setattr(layout.os, "walk", fake_walk)
    try:
        list(iter_harness_jsonl_files(archive, "codex"))
    except ArchiveSafetyError as exc:
        assert "unreadable harness directory" in str(exc)
        assert "synthetic denied" not in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected os.walk error to fail closed")


def test_open_jsonl_exposes_lazy_text_handle(tmp_path):
    path = tmp_path / "large-session.jsonl.gz"
    write_gzip_jsonl(path, "".join('{"line": %d}\n' % i for i in range(10)))

    with open_jsonl(path) as handle:
        assert hasattr(handle, "readline")
        assert handle.readline().strip() == '{"line": 0}'
        assert handle.readline().strip() == '{"line": 1}'


@pytest.mark.parametrize("compressed", [False, True])
def test_open_jsonl_preserves_bytes_and_decodes_text_with_replacement(
    tmp_path, compressed
):
    path = tmp_path / ("session.jsonl.gz" if compressed else "session.jsonl")
    lines = [b'{"text":"\xff"}\r\n', b'{"line":2}']
    data = b"".join(lines)
    path.write_bytes(gzip.compress(data) if compressed else data)

    with layout.open_jsonl_binary(path) as handle:
        assert handle.readline() == lines[0]
        assert list(handle) == lines[1:]
    assert handle.closed

    with open_jsonl(path) as handle:
        assert list(handle) == ['{"text":"\ufffd"}\n', '{"line":2}']


@pytest.mark.parametrize("opener", ["open_jsonl_binary", "open_jsonl"])
@pytest.mark.parametrize(
    "replacement", ["fifo", "symlink", "broken_symlink", "directory"]
)
def test_open_jsonl_rejects_unsafe_replacements(tmp_path, opener, replacement):
    archive = tmp_path / "archive"
    session = archive / "hosts/example-host/projects/project/session.jsonl"
    session.parent.mkdir(parents=True)
    session.write_bytes(b"{}\n")
    [(_, _, _, discovered)] = iter_legacy_claude_jsonl_files(archive)
    discovered.unlink()
    target = tmp_path / "outside.jsonl"
    if replacement == "fifo":
        os.mkfifo(discovered)
    elif replacement == "directory":
        discovered.mkdir()
    else:
        if replacement == "symlink":
            target.write_bytes(b"{}\n")
        discovered.symlink_to(target)

    # A regression that blocks while opening a FIFO must fail within the timeout.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import session_archive_layout as layout

try:
    with getattr(layout, sys.argv[2])(Path(sys.argv[3])) as handle:
        handle.readline()
except layout.ArchiveSafetyError:
    sys.exit(0)
raise AssertionError("unsafe archive entry was opened")
""",
            str(ROOT / "lib"),
            opener,
            str(discovered),
        ],
        capture_output=True,
        text=True,
        timeout=60,  # opening the pipe would block for ever
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("opener", ["open_jsonl_binary", "open_jsonl"])
def test_open_jsonl_surfaces_missing_file_as_oserror(tmp_path, opener):
    with pytest.raises(FileNotFoundError):
        with getattr(layout, opener)(tmp_path / "lost.jsonl"):
            pytest.fail("missing archive entry was opened")


def test_session_archive_producer_paths_match_shared_reader_layout(tmp_path):
    producer = load_archive()
    root = tmp_path / "archive"
    host = "example-host"
    claude = producer.mirror_path_for_harness(
        host, producer.HARNESS_CLAUDE_CODE, "project-alpha/session-001.jsonl", root
    )
    pi = producer.mirror_path_for_harness(
        host, producer.HARNESS_PI, "pi-dir/session-002.jsonl", root
    )
    codex = producer.mirror_path_for_harness(
        host, producer.HARNESS_CODEX, "2026/01/session-003.jsonl", root
    )
    copilot = producer.mirror_path_for_harness(
        host, producer.HARNESS_COPILOT, "copilot-dir/events.jsonl", root
    )
    opencode = producer.opencode_mirror_path(host, root)
    for path in (claude, pi, codex, copilot):
        write_gzip_jsonl(path)
    opencode.parent.mkdir(parents=True, exist_ok=True)
    opencode.write_bytes(b"synthetic opencode placeholder")

    assert [
        (host, slug, sid)
        for host, slug, sid, _path in iter_legacy_claude_jsonl_files(root)
    ] == [("example-host", "project-alpha", "session-001")]
    assert [
        (host, session_dir, sid)
        for host, session_dir, sid, _path in iter_harness_jsonl_files(
            root, "pi", recursive=False
        )
    ] == [("example-host", "pi-dir", "session-002")]
    assert [
        (host, session_dir, sid)
        for host, session_dir, sid, _path in iter_harness_jsonl_files(root, "codex")
    ] == [("example-host", "2026", "session-003")]
    # Every Copilot log is named events.jsonl: the session is the directory.
    assert [
        (host, session_dir, sid)
        for host, session_dir, sid, _path in iter_harness_jsonl_files(
            root, "copilot", recursive=False
        )
    ] == [("example-host", "copilot-dir", "copilot-dir")]
    assert [(host, path.name) for host, path in iter_opencode_snapshots(root)] == [
        ("example-host", "opencode.db.gz")
    ]

    # Harness enablement lives in topic-time's adapter registry, not in the
    # shared layout module.
    sys.path.insert(0, str(ROOT / "topic-time"))
    from topic_time.adapters import SUPPORTED_HARNESSES

    assert SUPPORTED_HARNESSES == ("claude-code", "pi", "copilot", "codex", "opencode")


@pytest.fixture
def pi_child(tmp_path):
    archive = tmp_path / "archive"
    child = archive / "hosts/example-host/harnesses/pi/sessions/child-dir/c.jsonl.gz"
    write_gzip_jsonl(child)
    [(_, _, _, discovered)] = iter_harness_jsonl_files(archive, "pi", recursive=False)
    return discovered


@pytest.mark.parametrize(
    ("reference", "relative_mirror"),
    [
        ("p.jsonl", "child-dir/p.jsonl"),
        ("p.jsonl", "child-dir/p.jsonl.gz"),
        ("p.jsonl.gz", "child-dir/p.jsonl.gz"),
        ("parent-dir/p.jsonl", "parent-dir/p.jsonl"),
        ("../parent-dir/p.jsonl", "parent-dir/p.jsonl.gz"),
        ("../p.jsonl", "p.jsonl"),
        ("/synthetic/source/sessions/parent-dir/p.jsonl", "parent-dir/p.jsonl.gz"),
    ],
)
def test_pi_parent_path_maps_source_reference_to_same_host(
    pi_child, reference, relative_mirror
):
    parent = pi_child.parent.parent / relative_mirror
    parent.parent.mkdir(parents=True, exist_ok=True)
    data = b"{}\n"
    parent.write_bytes(gzip.compress(data) if parent.suffix == ".gz" else data)

    assert layout.pi_parent_path(pi_child, reference) == parent


@pytest.mark.parametrize(
    "reference",
    [
        None,
        42,
        {"path": "p.jsonl"},
        "c.jsonl",
        "child-dir/c.jsonl",
        "../../p.jsonl",
        "../../sessions/p.jsonl",
        "x/../child-dir/p.jsonl",
    ],
)
def test_pi_parent_path_ignores_invalid_or_self_reference(pi_child, reference):
    (pi_child.parent / "p.jsonl").write_text("{}\n", encoding="utf-8")
    (pi_child.parent.parent / "p.jsonl").write_text("{}\n", encoding="utf-8")
    assert layout.pi_parent_path(pi_child, reference) is None


def test_pi_parent_path_ignores_ambiguous_mirror(pi_child):
    (pi_child.parent / "p.jsonl").write_text("{}\n", encoding="utf-8")
    write_gzip_jsonl(pi_child.parent / "p.jsonl.gz")

    assert layout.pi_parent_path(pi_child, "p.jsonl") is None


def test_pi_parent_path_ignores_parent_outside_same_host_mirror(pi_child, tmp_path):
    outside = tmp_path / "outside" / "parent-dir" / "p.jsonl"
    outside.parent.mkdir(parents=True)
    outside.write_text("{}\n", encoding="utf-8")
    other_host = (
        tmp_path
        / "archive/hosts/other-host/harnesses/pi/sessions/parent-dir/p.jsonl.gz"
    )
    write_gzip_jsonl(other_host)

    assert layout.pi_parent_path(pi_child, str(outside)) is None


@pytest.mark.parametrize("linked_entry", ["file", "directory"])
def test_pi_parent_path_rejects_mapped_symlink(pi_child, tmp_path, linked_entry):
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "p.jsonl"
    target.write_text("{}\n", encoding="utf-8")
    parent_dir = pi_child.parent.parent / "parent-dir"
    if linked_entry == "directory":
        parent_dir.symlink_to(outside, target_is_directory=True)
    else:
        parent_dir.mkdir()
        (parent_dir / "p.jsonl").symlink_to(target)

    with pytest.raises(ArchiveSafetyError):
        layout.pi_parent_path(pi_child, "parent-dir/p.jsonl")


@pytest.mark.parametrize(
    "relative_child",
    [
        "hosts/example-host/harnesses/codex/sessions/child-dir/c.jsonl",
        "hosts/example-host/harnesses/pi/other/c.jsonl",
    ],
)
def test_pi_parent_path_ignores_child_outside_expected_layout(tmp_path, relative_child):
    child = tmp_path / "archive" / relative_child
    child.parent.mkdir(parents=True)
    child.write_text("{}\n", encoding="utf-8")
    (child.parent / "p.jsonl").write_text("{}\n", encoding="utf-8")

    assert layout.pi_parent_path(child, "p.jsonl") is None


def test_recursive_pi_mirror_distinguishes_nested_projects(tmp_path):
    root = tmp_path / "hosts/example-host/harnesses/pi/sessions"
    for folder in ("", "a/project", "b/project"):
        write_gzip_jsonl(root / folder / "p.jsonl.gz")
    found = list(layout.iter_harness_jsonl_files(tmp_path, "pi"))
    assert {item[1] for item in found} == {"", "a/project", "b/project"}
    child = root / "a/project/c.jsonl"
    assert layout.pi_parent_path(child, "p.jsonl") == child.parent / "p.jsonl.gz"
    assert (
        layout.pi_parent_path(child, "/src/sessions/b/project/p.jsonl")
        == root / "b/project/p.jsonl.gz"
    )
    assert layout.pi_parent_path(root / "c.jsonl", "p.jsonl") == root / "p.jsonl.gz"


@pytest.mark.parametrize(
    "prefix", ["/src", "/sessions/user/.pi/agent", "/mirror/harnesses/pi"]
)
def test_pi_parent_nested_sessions_preserves_project(pi_child, prefix):
    sessions = pi_child.parent.parent
    write_gzip_jsonl(sessions / "p.jsonl.gz")
    expected = sessions / "project/sessions/p.jsonl.gz"
    write_gzip_jsonl(expected)
    assert (
        layout.pi_parent_path(pi_child, prefix + "/sessions/project/sessions/p.jsonl")
        == expected
    )


def test_pi_parent_relative_reference_prefers_the_child_folder(pi_child):
    sessions = pi_child.parent.parent
    at_root = sessions / "sub/p.jsonl.gz"
    write_gzip_jsonl(at_root)
    # Explicitly child-relative, so the store root is not a fallback.
    assert layout.pi_parent_path(pi_child, "./sub/p.jsonl") is None
    assert layout.pi_parent_path(pi_child, "sub/p.jsonl") == at_root

    beside_child = pi_child.parent / "sub/p.jsonl.gz"
    write_gzip_jsonl(beside_child)
    for reference in ("./sub/p.jsonl", "sub/p.jsonl"):
        assert layout.pi_parent_path(pi_child, reference) == beside_child


def test_pi_parent_custom_root_keeps_nested_project(pi_child):
    sessions = pi_child.parent.parent
    reference = "/synthetic/custom/team/project/p.jsonl"
    nested = sessions / "team/project/p.jsonl.gz"
    write_gzip_jsonl(nested)
    assert layout.pi_parent_path(pi_child, reference) == nested

    # The root is unknown, so two possible mirrors are ambiguous.
    write_gzip_jsonl(sessions / "project/p.jsonl.gz")
    assert layout.pi_parent_path(pi_child, reference) is None


def test_pi_parent_sibling_symlink_rejected(pi_child, tmp_path):
    (pi_child.parent.parent / "sibling").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(layout.ArchiveSafetyError):
        layout.pi_parent_path(pi_child, "../sibling/p.jsonl")


def test_pi_parent_directly_in_a_custom_root(pi_child):
    sessions = pi_child.parent.parent
    write_gzip_jsonl(sessions / "p.jsonl.gz")
    child = sessions / "c.jsonl"
    child.write_text("{}\n", encoding="utf-8")
    for reference in ("/data/pi/p.jsonl", "/p.jsonl"):
        assert layout.pi_parent_path(child, reference) == sessions / "p.jsonl.gz"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        ("2026-01-01T00:00:00z", "2026-01-01T00:00:00Z"),
        ("2026-01-01T02:00:00+02:00", "2026-01-01T00:00:00Z"),
        ("2026-01-01T00:00:00", "2026-01-01T00:00:00Z"),
        ("not-a-date", None),
        ("Z", None),
        ("", None),
        (None, None),
        (123, None),
    ],
)
def test_sync_date_parses_z_offset_naive_and_invalid(raw, expected):
    assert layout._sync_date(raw) == expected
