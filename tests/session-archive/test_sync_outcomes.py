"""What sync counts, reports and leaves behind, also when a part of it fails."""

from __future__ import annotations

import gzip
import json
import os
import shlex
import sys
from pathlib import Path

import pytest

from test_complete_coverage import (  # noqa: F401  (side is a fixture)
    SESSION,
    Side,
    entries,
    side,
)
from test_compressed_and_prune import (  # noqa: F401  (box is a fixture)
    ROLLOUT,
    SID,
    Sandbox,
    box,
    codex_entry,
    log,
    zstd_frame,
)
from test_session_archive_flow import (
    fake_remote,
    load_archive,
    make_sqlite,
    snapshot_sessions,
)


def last_sync(box: Sandbox, host: str = "box") -> dict:  # noqa: F811
    path = box.root / "hosts" / host / ".meta" / "last-sync.json"
    return json.loads(path.read_text())


def counts(box: Sandbox, host: str = "box") -> dict[str, tuple]:  # noqa: F811
    """Status, files seen, downloaded and kept longer of each harness."""
    return {
        name: (
            stats["status"],
            stats["files_seen"],
            stats["files_downloaded"],
            stats["files_kept_longer"],
        )
        for name, stats in last_sync(box, host)["harnesses"].items()
    }


def errors(box: Sandbox, host: str = "box") -> list[tuple]:  # noqa: F811
    return [
        (error["harness"], error["phase"], error["path"])
        for error in last_sync(box, host)["errors"]
    ]


def entry(box: Sandbox, name: str) -> Path:  # noqa: F811
    (path,) = (box.root / "hosts").rglob(name)
    return path


def leftovers(box: Sandbox) -> list[Path]:  # noqa: F811
    """Temporary files that a sync should have removed."""
    hosts = box.root / "hosts"
    return [*hosts.rglob("*.tmp.*"), *hosts.rglob(".opencode-snapshot.*")]


def refusing_ssh(tmp_path: Path, pattern: str, action: str) -> str:
    """A fake host that does `action` for commands that match a shell pattern."""
    ssh = tmp_path / "ssh"
    ssh.write_text(
        f'#!/bin/sh\nshift\ncase "$1" in {pattern}) {action} ;; esac\nexec sh -c "$1"\n'
    )
    ssh.chmod(0o755)
    return f"{ssh} example-host"


# --- Counts and the summary


def test_sync_counts_each_file_once_and_says_so(box, capsys):  # noqa: F811
    for name in ("a", "b"):
        box.write(box.claude / "p" / f"{name}.jsonl", log({"n": 1}))
    shrinking = box.write(box.pi / "p" / "s.jsonl", log({"n": 1}, {"n": 2}))
    box.codex.mkdir(parents=True)
    assert box.run("sync") == 0
    assert "✓ box:\n    seen=3 downloaded=3\n" in capsys.readouterr().err
    first = last_sync(box)
    assert first["completed"] is not None
    assert (first["files_seen"], first["files_downloaded"]) == (3, 3)
    assert counts(box) == {
        "claude-code": ("ok", 2, 2, 0),
        "pi": ("ok", 1, 1, 0),
        "codex": ("empty", 0, 0, 0),
        "copilot": ("absent", 0, 0, 0),
        "opencode": ("disabled", 0, 0, 0),
        "antigravity": ("absent", 0, 0, 0),
    }

    box.write(shrinking, log({"n": 1}), 5)
    box.write(box.claude / "p" / "b.jsonl", log({"n": 1}, {"n": 2}), 5)
    assert box.run("sync") == 0
    err = capsys.readouterr().err
    assert counts(box)["claude-code"] == ("ok", 2, 1, 0)
    assert counts(box)["pi"] == ("ok", 1, 0, 1)
    assert last_sync(box)["files_downloaded"] == 1
    assert "    claude-code: status=ok seen=2 downloaded=1\n" in err
    assert "    pi: status=ok seen=1 downloaded=0\n" in err
    assert err.endswith("total: downloaded=1\n")


def test_sync_reports_progress_at_each_quarter(box, capsys):  # noqa: F811
    for index in range(8):
        box.write(box.pi / "p" / f"{index}.jsonl", log({"n": index}))
    assert box.run("sync") == 0
    lines = capsys.readouterr().err.splitlines()
    assert [line for line in lines if " pi mirror " in line] == [
        f"box: pi mirror {done}/8 downloaded={done} errors=0"
        for done in (0, 2, 4, 6, 8)
    ]
    assert box.run("sync") == 0
    lines = capsys.readouterr().err.splitlines()
    assert [line for line in lines if " pi mirror " in line] == [
        f"box: pi mirror {done}/8 downloaded=0 errors=0" for done in (0, 2, 4, 6, 8)
    ]


def test_debug_explains_every_decision(box, capsys):  # noqa: F811
    same = box.write(box.pi / "p" / "same.jsonl", log({"n": 1}))
    shrinking = box.write(box.pi / "p" / "short.jsonl", log({"n": 1}, {"n": 2}))
    history = box.write(box.home / ".codex/history.jsonl", log({"prompt": 1}))
    box.codex.mkdir(parents=True)
    assert box.run("sync", "--debug") == 0
    err = capsys.readouterr().err
    size = same.stat().st_size
    assert f"box: pi download p/same.jsonl ({size} bytes)" in err
    assert f"box: codex archived ../{history.name}" in err
    box.write(shrinking, log({"n": 1}), 5)
    assert box.run("sync", "--debug") == 0
    err = capsys.readouterr().err
    assert f"box: pi skip p/same.jsonl ({size} bytes)" in err
    assert "box: pi keep longer archive p/short.jsonl" in err
    assert f"box: codex unchanged ../{history.name}" in err


def test_quiet_sync_prints_only_warnings(box, capsys):  # noqa: F811
    box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    assert box.run("sync", "--quiet") == 0
    assert capsys.readouterr() == ("", "")
    # --debug wins, and says that it does.
    assert box.run("sync", "--quiet", "--debug") == 0
    err = capsys.readouterr().err
    assert err.startswith("note: --debug overrides --quiet\n")
    assert "sync summary" in err


@pytest.mark.parametrize(("number", "truncated"), [(50, False), (51, True)])
def test_last_sync_keeps_the_newest_fifty_errors(number, truncated):
    archive = load_archive()
    stats = archive.HostStats("2026-01-01T00:00:00Z")
    for index in range(number):
        stats.add_error("download", str(index), harness="pi")
    for body in (stats.to_json(), stats.to_json()["harnesses"]["pi"]):
        messages = [error["msg"] for error in body["errors"]]
        assert messages == [str(index) for index in range(number)][-50:]
        assert body.get("truncated", False) is truncated


# --- --limit


def test_limit_is_shared_by_all_harnesses(box):  # noqa: F811
    # Claude Code is absent, so nothing of the limit is used up there.
    for index in range(2):
        box.write(box.pi / "p" / f"{index}.jsonl", log({"n": index}))
        box.write(box.codex / f"{index}.jsonl", log({"n": index}))
    box.settings["harnesses"]["copilot"]["enabled"] = False
    assert box.run("sync", "--limit", "3") == 0
    assert len(box.archived()) == 3
    assert counts(box) == {
        "claude-code": ("absent", 0, 0, 0),
        "pi": ("ok", 2, 2, 0),
        "codex": ("ok", 1, 1, 0),
        "copilot": ("disabled", 0, 0, 0),
        "opencode": ("disabled", 0, 0, 0),
    }
    assert last_sync(box)["completed"] is None


@pytest.mark.parametrize("disabled", [True, False])
def test_limit_holds_after_a_harness_that_is_off_or_fails(
    box,  # noqa: F811
    tmp_path,
    monkeypatch,
    disabled,
):
    for index in range(3):
        box.write(box.pi / "p" / f"{index}.jsonl", log({"n": index}))
    if disabled:
        box.settings["harnesses"]["claude-code"]["enabled"] = False
    ssh = refusing_ssh(tmp_path, "*.claude/projects*", "exit 9")
    box.settings.update(local=False, hosts=[{"name": "far", "ssh": ssh}])
    assert box.run("sync", "--limit", "2") == 0
    assert len(box.archived()) == 2
    status = "disabled" if disabled else "error"
    assert counts(box, "far")["claude-code"][0] == status


def test_limit_counts_the_opencode_snapshot(box):  # noqa: F811
    database = box.home / "opencode.db"
    box.home.mkdir()
    make_sqlite(database)
    box.settings["harnesses"]["opencode"] = {"db_path": str(database)}
    root = box.home / ".gemini/conversations"
    box.settings["harnesses"]["antigravity"] = {"root": str(root)}
    box.write(root.parent / "history.jsonl", log({"prompt": 1}))
    assert box.run("sync", "--limit", "1") == 0
    assert list(box.archived()) == ["box/harnesses/opencode/latest/opencode.db.gz"]
    assert box.run("sync", "--limit", "2") == 0
    assert len(box.archived()) == 2


def test_limit_takes_session_logs_first(box):  # noqa: F811
    for index in range(8):
        box.write(box.copilot / SESSION / f"note-{index}.md", b"x\n")
    box.write(box.copilot / SESSION / "events.jsonl", log({"n": 1}))
    assert box.run("sync", "--limit", "1") == 0
    assert list(box.archived()) == [
        f"box/harnesses/copilot/sessions/{SESSION}/events.jsonl.gz"
    ]


def test_limit_below_one_is_refused(box, capsys):  # noqa: F811
    box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    assert box.run("sync", "--limit", "0") == 2
    assert "--limit must be >= 1" in capsys.readouterr().err
    assert not (box.root / "hosts").exists()


# --- Failures


def test_unreachable_host_is_named_and_stops_no_other_host(
    box,  # noqa: F811
    tmp_path,
    capsys,
):
    box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    ssh = refusing_ssh(tmp_path, "*", "echo synthetic refusal >&2; exit 255")
    box.settings["hosts"] = [{"name": "far", "ssh": ssh}]
    assert box.run("sync") == 0  # a host that is offline is no failure
    assert list(box.archived()) == ["box/harnesses/pi/sessions/p/a.jsonl.gz"]
    assert last_sync(box)["completed"] is not None
    assert last_sync(box, "far")["completed"] is None
    failed = ["claude-code", "pi", "codex", "copilot", "antigravity"]
    assert errors(box, "far") == [(name, "enumerate", "") for name in failed]
    assert counts(box, "far")["pi"] == ("error", 0, 0, 0)
    err = capsys.readouterr().err
    assert "✓ box:" in err and "✗ far:" in err
    assert "pi enumerate FAILED: remote dir probe failed" in err
    assert "synthetic refusal\n    + 4 more error(s)\n" in err
    assert "completed with 5 per-file/provider warning(s)" in err


@pytest.mark.parametrize("code", [3, 4])
def test_incomplete_remote_listing_is_reported(box, tmp_path, code):  # noqa: F811
    box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    action = f'sh -c "$1"; echo "synthetic gap" >&2; exit {code}'
    ssh = refusing_ssh(tmp_path, "*'python3 -I - '*", action)
    box.settings.update(local=False, hosts=[{"name": "far", "ssh": ssh}])
    assert box.run("sync") == 0
    # Status 4 means that the other entries of the listing are good.
    assert len(box.archived()) == (code == 4)
    messages = {
        error["msg"]
        for error in last_sync(box, "far")["errors"]
        if error["harness"] == "pi"
    }
    text = "is incomplete" if code == 4 else "failed"
    assert messages == {f"remote enumeration {text}: synthetic gap"}
    assert counts(box, "far")["pi"][0] == "error"
    assert last_sync(box, "far")["completed"] is None


@pytest.fixture
def locked(box, monkeypatch):  # noqa: F811
    """Folders named `locked` can't be listed, whoever runs the test."""
    scandir = os.scandir

    def refuse(path):
        if not isinstance(path, int) and Path(path).name == "locked":
            raise PermissionError("synthetic lock")
        return scandir(path)

    monkeypatch.setattr(box.archive.os, "scandir", refuse)


def test_unreadable_local_folder_fails_the_sync_but_not_the_rest(
    box,  # noqa: F811
    locked,
    capsys,
):
    box.write(box.pi / "good" / "a.jsonl", log({"n": 1}))
    box.write(box.pi / "locked" / "b.jsonl", log({"n": 1}))
    assert box.run("sync") == 1
    assert list(box.archived()) == ["box/harnesses/pi/sessions/good/a.jsonl.gz"]
    assert errors(box) == [("pi", "enumerate", "")]
    assert "⚠ box:\n    seen=1 downloaded=1\n" in capsys.readouterr().err


def test_unreadable_file_is_reported_and_not_hidden(box, monkeypatch):  # noqa: F811
    for digit in (1, 2):
        box.compress(box.write(box.codex / f"{ROLLOUT}{digit}.jsonl", log({"n": 1})))
    content_size = box.archive._zstd_content_size

    def refuse(path):
        if path.name.endswith("1.jsonl.zst"):
            raise PermissionError("synthetic lock")
        return content_size(path)

    monkeypatch.setattr(box.archive, "_zstd_content_size", refuse)
    assert box.run("sync") == 1
    assert list(box.archived()) == [codex_entry(2)]
    assert errors(box) == [("codex", "enumerate", "")]


@pytest.mark.parametrize("remote", [False, True])
def test_write_failure_is_an_error_for_that_file_only(
    box,  # noqa: F811
    tmp_path,
    capsys,
    remote,
):
    host = "far" if remote else "box"
    if remote:
        ssh = fake_remote(tmp_path)
        box.settings.update(local=False, hosts=[{"name": host, "ssh": ssh}])
    for name in ("a", "b"):
        box.write(box.pi / "p" / f"{name}.jsonl", log({"n": 1}))
    # A folder is in the way of the archived copy.
    blocked = box.root / "hosts" / host / "harnesses/pi/sessions/p/a.jsonl.gz"
    blocked.mkdir(parents=True)
    assert box.run("sync", "--debug") == 1  # also for a remote host
    assert errors(box, host) == [("pi", "local_write", "p/a.jsonl")]
    assert counts(box, host)["pi"] == ("error", 2, 1, 0)
    assert "pi local write error p/a.jsonl:" in capsys.readouterr().err
    assert (blocked.parent / "b.jsonl.gz").is_file()
    assert not leftovers(box)


def test_failed_transfer_leaves_the_archive_and_no_temporary_files(
    box,  # noqa: F811
    capsys,
):
    content = log({"n": 1})
    path = box.write(box.codex / f"{ROLLOUT}1.jsonl", content)
    assert box.run("sync") == 0
    before = {
        p.name: p.read_bytes() for p in entry(box, "*1.jsonl.gz").parent.iterdir()
    }
    packed = box.compress(box.write(path, log({"n": 1}, pad=40_000), 5))
    packed.write_bytes(packed.read_bytes()[:-10])
    assert box.run("sync", "--debug") == 1
    assert f"codex download error {ROLLOUT}1.jsonl.zst:" in capsys.readouterr().err
    folder = entry(box, "*1.jsonl.gz").parent
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    assert counts(box)["codex"] == ("error", 1, 0, 0)


def test_stalled_download_is_stopped_and_keeps_the_archive(
    box,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    content = log({"n": 1})
    path = box.write(box.pi / "p" / "a.jsonl", content)
    ssh = fake_remote(tmp_path)
    box.settings.update(local=False, hosts=[{"name": "far", "ssh": ssh}])
    assert box.run("sync") == 0
    # A sync that waits for the download instead of ending it lets it finish.
    finished = tmp_path / "finished"
    stall = f"import pathlib, time; time.sleep(60); pathlib.Path('{finished}').touch()"
    refusing_ssh(
        tmp_path, "*a.jsonl*", f"exec {shlex.join([sys.executable, '-c', stall])}"
    )
    box.write(path, content * 2, 5)
    monkeypatch.setattr(box.archive, "SSH_DOWNLOAD_TIMEOUT", 0.3)
    assert box.run("sync") == 0
    assert not finished.exists()
    (error,) = last_sync(box, "far")["errors"]
    assert "timed out" in error["msg"]
    assert list(box.archived().values()) == [content]
    assert not leftovers(box)


def test_unusable_archive_root_is_an_error_for_each_harness(
    box,  # noqa: F811
    monkeypatch,
):
    box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    box.write(box.codex / "b.jsonl", log({"n": 1}))

    def full(_destinations):
        raise OSError("synthetic full disk")

    monkeypatch.setattr(box.archive, "_mirror_conflicts", full)
    assert box.run("sync") == 1
    assert errors(box) == [("pi", "local_io", ""), ("codex", "local_io", "")]
    assert box.archived() == {}


def test_sync_removes_temporary_files_of_an_interrupted_one(box):  # noqa: F811
    box.write(box.pi / "p" / "a.tmp.b.jsonl", log({"n": 1}))
    assert box.run("sync") == 0
    folder = entry(box, "a.tmp.b.jsonl.gz").parent
    kept = sorted(folder.iterdir())
    for name in ("a.jsonl.gz.tmp.x1", "a.jsonl.gz.tmp.x1.size"):
        (folder / name).write_bytes(b"partial")
    assert box.run("sync") == 0
    assert sorted(folder.iterdir()) == kept


def test_sync_refuses_a_linked_hosts_folder(box, capsys):  # noqa: F811
    box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    (box.root / "elsewhere").mkdir(parents=True)
    (box.root / "hosts").symlink_to("elsewhere")
    assert box.run("sync") == 1
    assert "unsafe hosts directory" in capsys.readouterr().err
    assert not list((box.root / "elsewhere").iterdir())


def test_sync_makes_an_existing_archive_private(box):  # noqa: F811
    box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    box.root.mkdir()
    box.root.chmod(0o755)
    assert box.run("sync") == 0
    folders = [box.root, *(p for p in box.root.rglob("*") if p.is_dir())]
    assert {folder.stat().st_mode & 0o777 for folder in folders} == {0o700}


def test_linked_source_file_is_never_read(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    (tmp_path / "source").mkdir()
    secret = tmp_path / "source" / "secret"
    secret.write_text("synthetic")
    (tmp_path / "source" / "a.jsonl").symlink_to(secret)
    target = archive.mirror_path("example-host", "a.jsonl")
    with pytest.raises(archive.HostError, match="unsafe local source"):
        archive.download_local("a.jsonl", target, tmp_path / "source")
    assert not target.exists()


@pytest.mark.parametrize("path", ["/etc/a.jsonl", "../a.jsonl", "p/../../a.jsonl"])
def test_remote_paths_outside_the_root_are_refused(path):
    archive = load_archive()
    with pytest.raises(archive.HostError, match="unsafe manifest path"):
        archive.parse_manifest(f"3\t1\t{path}\0")


# --- Which content the archive ends up with


def test_empty_files_and_names_with_spaces_are_archived(side):  # noqa: F811
    side.write(side.claude / "my project" / "a b.jsonl", b"")
    side.write(side.copilot / SESSION / "files" / "empty.txt", b"")
    for downloaded in (2, 0):
        assert side.run("sync") == 0
        assert side.archived() == {
            f"{side.host}/projects/my project/a b.jsonl.gz": b"",
            f"{side.host}/harnesses/copilot/session-files/{SESSION}/files/empty.txt.gz": b"",
        }
        assert last_sync(side, side.host)["files_downloaded"] == downloaded


def test_rewritten_compressed_log_of_the_same_length_is_archived(
    box,  # noqa: F811
    tmp_path,
):
    ssh = fake_remote(tmp_path)
    box.settings.update(local=False, hosts=[{"name": "far", "ssh": ssh}])
    path = box.codex / f"{ROLLOUT}1.jsonl"
    for days_old, content in ((30, log({"n": 1})), (5, log({"n": 2}))):
        box.compress(box.write(path, content, days_old))
        assert box.run("sync") == 0
        assert box.archived() == {codex_entry(1, "far"): content}


def test_compressing_a_session_repairs_its_missing_metadata(box):  # noqa: F811
    content = log({"n": 1})
    plain = box.write(box.codex / f"{ROLLOUT}1.jsonl", content)
    assert box.run("sync") == 0
    archived = entry(box, "*1.jsonl.gz")
    box.archive.size_sidecar(archived).unlink()
    box.archive.source_mtime_sidecar(archived).unlink()
    packed = box.compress(plain, sized=False)
    assert box.run("sync") == 0
    assert box.downloaded() == 0
    assert box.archive.read_sidecar_size(archived) == len(content)
    # Without a size and time that match, prune would never delete it.
    assert box.run("prune", "--delete") == 0
    assert not packed.exists()


def test_codex_log_with_two_old_entries_updates_its_own(box):  # noqa: F811
    content = log({"n": 1})
    name = f"{Path(ROLLOUT).name}1.jsonl"
    path = box.write(box.codex / "2026/01/01" / name, content)
    assert box.run("sync") == 0
    own = entry(box, f"{name}.gz")
    other = own.parents[1] / "09" / own.name
    other.parent.mkdir()
    other.write_bytes(gzip.compress(content))
    longer = content + log({"n": 2})
    box.write(path, longer, 5)
    assert box.run("sync") == 0
    assert gzip.decompress(own.read_bytes()) == longer
    assert gzip.decompress(other.read_bytes()) == content


def test_project_notes_stay_out_below_a_folder_named_like_a_session(
    box,  # noqa: F811
):
    root = box.home / f"{SID}1" / "projects"
    box.settings["harnesses"]["claude-code"] = {"root": str(root)}
    box.write(root / "p" / "a.jsonl", log({"n": 1}))
    box.write(root / "p" / "memory" / "note.md", b"private")
    assert box.run("sync") == 0
    assert list(box.archived()) == ["box/projects/p/a.jsonl.gz"]


def test_ssh_folder_that_is_no_desktop_copy_is_archived(box, tmp_path):  # noqa: F811
    box.write(box.claude / "p" / "tools.jsonl", log({"n": 1}, pad=9))
    other = tmp_path / "other"
    box.write(other / ".claude/projects/ssh-tools/tools.jsonl", log({"n": 1}))
    box.settings["hosts"] = [{"name": "win", "home": str(other)}]
    assert box.run("sync") == 0
    assert box.archived().keys() == {
        "box/projects/p/tools.jsonl.gz",
        "win/projects/ssh-tools/tools.jsonl.gz",
    }


# --- OpenCode


@pytest.fixture(params=["local", "remote"])
def opencode(request, box, tmp_path):  # noqa: F811
    """A sandbox whose only source is an OpenCode database."""
    box.home.mkdir()
    box.settings["harnesses"] = {
        name: {"enabled": False} for name in box.archive.HARNESS_ORDER
    }
    database = box.home / "opencode.db"
    box.settings["harnesses"]["opencode"] = {"db_path": str(database)}
    box.host = "box"
    if request.param == "remote":
        box.host = "far"
        ssh = fake_remote(tmp_path)
        box.settings.update(local=False, hosts=[{"name": "far", "ssh": ssh}])
    box.database = database
    return box


def test_opencode_snapshot_is_counted_only_when_it_changed(opencode, capsys):
    def sync() -> tuple:
        assert opencode.run("sync", "--debug") == 0
        return counts(opencode, opencode.host)["opencode"]

    assert sync() == ("absent", 0, 0, 0)
    assert "opencode absent" in capsys.readouterr().err
    make_sqlite(opencode.database, "one", ["s1"])
    assert sync() == ("ok", 1, 1, 0)
    assert "opencode snapshot updated" in capsys.readouterr().err
    assert sync() == ("ok", 1, 0, 0)
    assert "opencode snapshot unchanged" in capsys.readouterr().err
    make_sqlite(opencode.database, "two", ["s1", "s2"])
    assert sync() == ("ok", 1, 1, 0)
    assert last_sync(opencode, opencode.host)["files_downloaded"] == 1
    assert snapshot_sessions(entry(opencode, "opencode.db.gz")) == {"s1", "s2"}
    # A database that is gone leaves its snapshot alone.
    opencode.database.unlink()
    assert sync() == ("absent", 0, 0, 0)
    assert snapshot_sessions(entry(opencode, "opencode.db.gz")) == {"s1", "s2"}


def test_opencode_write_failure_fails_the_sync(opencode, capsys):
    make_sqlite(opencode.database)
    folder = opencode.root / "hosts" / opencode.host / "harnesses/opencode/latest"
    (folder / "opencode.db.gz").mkdir(parents=True)
    assert opencode.run("sync", "--debug") == 1
    assert errors(opencode, opencode.host) == [("opencode", "local_write", "")]
    assert counts(opencode, opencode.host)["opencode"] == ("error", 0, 0, 0)
    assert "opencode local snapshot write error" in capsys.readouterr().err
    assert not leftovers(opencode)


def test_unreadable_opencode_database_fails_only_a_local_sync(opencode, capsys):
    opencode.database.write_text("not a database")
    assert opencode.run("sync", "--debug") == (opencode.host == "box")
    assert errors(opencode, opencode.host) == [("opencode", "opencode_snapshot", "")]
    assert "opencode snapshot error" in capsys.readouterr().err
    assert opencode.archived() == {}
    assert not leftovers(opencode)


@pytest.mark.parametrize("confirmed", [True, False])
def test_opencode_database_that_vanishes_during_the_sync(
    box,  # noqa: F811
    tmp_path,
    confirmed,
):
    # Only the script's own message proves that the file is gone.
    message = "SESSION_ARCHIVE_OPENCODE_MISSING" if confirmed else "synthetic"
    ssh = refusing_ssh(tmp_path, "*'python3 -I - '*", f"echo {message} >&2; exit 3")
    box.home.mkdir()
    make_sqlite(box.home / "opencode.db")
    box.settings["harnesses"] = {
        name: {"enabled": False} for name in box.archive.HARNESS_ORDER
    }
    database = str(box.home / "opencode.db")
    box.settings["harnesses"]["opencode"] = {"db_path": database}
    box.settings.update(local=False, hosts=[{"name": "far", "ssh": ssh}])
    assert box.run("sync") == 0
    status = "absent" if confirmed else "error"
    assert counts(box, "far")["opencode"] == (status, 0, 0, 0)
    assert (last_sync(box, "far")["completed"] is None) != confirmed


def test_opencode_snapshot_without_a_session_table_is_kept(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    target = archive.opencode_mirror_path("example-host")
    other = tmp_path / "other.db"
    make_sqlite(other)
    with archive.contextlib.closing(archive.sqlite3.connect(other)) as conn:
        conn.execute("DROP TABLE session")
        conn.commit()
    archive.mirror_database_local(other, target)
    old = gzip.decompress(target.read_bytes())
    source = tmp_path / "opencode.db"
    make_sqlite(source)
    archive.mirror_database_local(source, target)
    (kept,) = target.parent.glob("opencode-kept-*.db.gz")
    assert gzip.decompress(kept.read_bytes()) == old
    # The copy can be checked like every other archived file.
    assert archive.read_sidecar_size(kept) == len(old)
    assert archive.read_hash_sidecar(kept) == archive.hashlib.sha256(old).hexdigest()


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("sized", [False, True])
def test_shortened_compressed_log_keeps_the_longer_archive(
    box,  # noqa: F811
    tmp_path,
    monkeypatch,
    capsys,
    remote,
    sized,
):
    host = "far" if remote else "box"
    if remote:
        monkeypatch.setenv("HOME", str(box.home))
        ssh = fake_remote(tmp_path)
        box.settings.update(local=False, hosts=[{"name": "far", "ssh": ssh}])
    content = log({"n": 1}, pad=50)
    packed = box.compress(box.write(box.codex / f"{ROLLOUT}1.jsonl", content))
    assert box.run("sync") == 0
    assert counts(box, host)["codex"] == ("ok", 1, 1, 0)
    capsys.readouterr()
    box.write(packed, zstd_frame(log({"n": 1}), sized=sized), 1)
    assert box.run("sync") == 0
    assert box.archived() == {codex_entry(1, host): content}
    assert counts(box, host)["codex"] == ("ok", 1, 0, 1)
    assert "1 shorter at the source, kept the longer archive" in capsys.readouterr().err
    assert leftovers(box) == []
    # Once it has grown past the archive, it counts again.
    longer = log({"n": 1}, pad=90)
    box.write(packed, zstd_frame(longer, sized=sized), 0)
    assert box.run("sync") == 0
    assert box.archived() == {codex_entry(1, host): longer}


@pytest.mark.parametrize("plain_is_longer", [False, True])
def test_the_longer_of_two_logs_wins_even_if_one_size_is_unknown(
    box,  # noqa: F811
    plain_is_longer,
):
    short, long = log({"n": 1}), log({"n": 1}, pad=50)
    plain, packed = (long, short) if plain_is_longer else (short, long)
    name = f"{ROLLOUT}1.jsonl"
    box.compress(box.write(box.codex / name, packed), sized=False)
    box.write(box.codex.parent / "archived_sessions" / Path(name).name, plain, 1)
    for _ in range(2):
        assert box.run("sync") == 0
        assert box.archived() == {codex_entry(1): long}


def test_prune_finds_archived_threads_without_a_sessions_folder(box):  # noqa: F811
    path = box.codex.parent / "archived_sessions" / f"{Path(ROLLOUT).name}1.jsonl"
    box.write(path, log({"n": 1}))
    assert box.run("sync") == 0
    assert not box.codex.exists()
    assert box.run("prune", "--delete") == 0
    assert not path.exists()
    assert list(box.archived().values()) == [log({"n": 1})]
