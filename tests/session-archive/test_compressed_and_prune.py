"""Compressed Codex sessions, Claude session folders and `prune`."""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_session_archive_flow import fake_remote, load_archive, shell_only_ssh

DAY = 86400
SID = "00000000-0000-4000-8000-00000000000"  # plus one digit
ROLLOUT = "2026/01/02/rollout-2026-01-02T03-04-05-" + SID


def zstd_frame(content: bytes, *, sized: bool = True) -> bytes:
    """A valid zstd frame of uncompressed blocks, so tests need no encoder."""
    if sized:
        header = b"\xe0" + len(content).to_bytes(8, "little")
    else:
        header = b"\x00\x58"  # no size, 2 MB window
    blocks = [content[i : i + 100_000] for i in range(0, len(content), 100_000)] or [
        b""
    ]
    out = b"\x28\xb5\x2f\xfd" + header
    for index, block in enumerate(blocks):
        last = index == len(blocks) - 1
        out += (len(block) << 3 | last).to_bytes(3, "little") + block
    return out


def log(*records: dict, pad: int = 0) -> bytes:
    lines = [json.dumps(record) for record in records] + ['{"pad":1}'] * pad
    return ("\n".join(lines) + "\n").encode()


class Sandbox:
    """One local host with synthetic session folders and an archive."""

    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.archive = load_archive()
        self.home = tmp_path / "home"
        self.claude = self.home / ".claude" / "projects"
        self.codex = self.home / ".codex" / "sessions"
        self.pi = self.home / ".pi" / "sessions"
        self.copilot = self.home / ".copilot" / "session-state"
        self.root = tmp_path / "archive"
        self.config = tmp_path / "config.json"
        roots = {
            "claude-code": self.claude,
            "codex": self.codex,
            "pi": self.pi,
            "copilot": self.copilot,
        }
        self.settings: dict = {
            "harnesses": {
                **{name: {"root": str(path)} for name, path in roots.items()},
                "opencode": {"enabled": False},
            }
        }
        monkeypatch.setattr(self.archive.socket, "gethostname", lambda: "box")

    def write(self, path: Path, content: bytes, days_old: float = 30) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return self.age(path, days_old)

    def age(self, path: Path, days_old: float) -> Path:
        # Whole seconds, so that a shell-only remote reports the same time.
        stamp = (int(time.time()) - int(days_old * DAY)) * 10**9
        os.utime(path, ns=(stamp, stamp))
        return path

    def compress(self, plain: Path, **options) -> Path:
        """Do what Codex does: same time, other name, other size."""
        packed = plain.with_name(plain.name + ".zst")
        packed.write_bytes(zstd_frame(plain.read_bytes(), **options))
        stamp = plain.stat().st_mtime_ns
        os.utime(packed, ns=(stamp, stamp))
        plain.unlink()
        return packed

    def run(self, *argv: str) -> int:
        self.config.write_text(json.dumps(self.settings))
        return self.archive.main(
            [*argv, "--config", str(self.config), "--archive-root", str(self.root)]
        )

    def downloaded(self) -> int:
        meta = self.root / "hosts" / "box" / ".meta" / "last-sync.json"
        return json.loads(meta.read_text())["files_downloaded"]

    def archived(self) -> dict[str, bytes]:
        base = self.root / "hosts"
        return {
            path.relative_to(base).as_posix(): gzip.decompress(path.read_bytes())
            for path in base.rglob("*.gz")
        }


@pytest.fixture
def box(tmp_path, monkeypatch) -> Sandbox:
    sandbox = Sandbox(tmp_path, monkeypatch)
    if sandbox.archive.zstd_stream.decoder() is None:
        pytest.skip("no zstd decoder on this machine")
    return sandbox


def codex_entry(digit: int, host: str = "box") -> str:
    return f"{host}/harnesses/codex/sessions/{ROLLOUT}{digit}.jsonl.gz"


# --- Compressed Codex sessions


@pytest.mark.parametrize("sized", [True, False])
def test_compressed_session_uses_the_plain_archive_name_once(box, sized):
    content = log({"n": 1}, pad=40_000)  # several blocks
    box.compress(box.write(box.codex / f"{ROLLOUT}1.jsonl", content), sized=sized)
    assert box.run("sync") == 0
    assert box.archived() == {codex_entry(1): content}
    entry = box.root / "hosts" / codex_entry(1)
    assert box.archive.read_sidecar_size(entry) == len(content)

    assert box.run("sync") == 0
    assert box.downloaded() == 0


@pytest.mark.parametrize("drop_time", [False, True])
def test_compressing_an_archived_session_downloads_nothing(box, drop_time):
    content = log({"n": 1})
    plain = box.write(box.codex / f"{ROLLOUT}1.jsonl", content)
    assert box.run("sync") == 0
    entry = box.root / "hosts" / codex_entry(1)
    before = entry.stat().st_ino
    if drop_time:  # archived by a version that kept no source time
        box.archive.source_mtime_sidecar(entry).unlink()
    packed = box.compress(plain)
    if drop_time:
        box.age(packed, 3)

    for _ in range(2):
        assert box.run("sync") == 0
        assert box.downloaded() == 0
    assert entry.stat().st_ino == before
    assert box.archived() == {codex_entry(1): content}


def test_plain_session_wins_while_both_forms_exist(box):
    plain = box.write(box.codex / f"{ROLLOUT}1.jsonl", log({"n": 1}))
    packed = box.compress(plain)
    longer = log({"n": 1}, {"n": 2})
    box.write(plain, longer, 1)
    assert packed.exists()
    assert box.run("sync") == 0
    assert box.archived() == {codex_entry(1): longer}
    assert box.downloaded() == 1
    listed = box.archive.enumerate_local(box.codex, patterns=("*.jsonl.zst",))
    assert len(listed) == 2
    for files in (listed, listed[::-1]):  # folder order must not matter
        kept = box.archive._one_source_per_session(files)
        assert [source.rel_path for source in kept] == [f"{ROLLOUT}1.jsonl"]


def test_changed_compressed_session_is_archived_again(box):
    plain = box.write(box.codex / f"{ROLLOUT}1.jsonl", log({"n": 1}))
    box.compress(plain)
    assert box.run("sync") == 0
    longer = log({"n": 1}, {"n": 2})
    box.compress(box.write(plain, longer, 1))
    assert box.run("sync") == 0
    assert box.archived() == {codex_entry(1): longer}


@pytest.mark.parametrize("damage", ["truncated", "garbage"])
def test_damaged_compressed_session_is_an_error(box, damage, capsys):
    packed = box.compress(
        box.write(box.codex / f"{ROLLOUT}1.jsonl", log({"n": 1}, pad=40_000))
    )
    good = packed.read_bytes()
    # A block of the reserved type 3 is invalid.
    bad = good[:-10] if damage == "truncated" else good[:13] + b"\x07\0\0" + good[16:]
    box.write(packed, bad)
    assert box.run("sync") == 1
    assert box.archived() == {}
    assert "cannot decompress" in capsys.readouterr().err


def test_missing_decoder_is_reported(box, monkeypatch, capsys):
    for digit in (1, 2):
        box.compress(box.write(box.codex / f"{ROLLOUT}{digit}.jsonl", log({"n": 1})))
    box.write(box.codex / f"{ROLLOUT}3.jsonl", log({"n": 3}))
    monkeypatch.setattr(box.archive.zstd_stream, "decoder", lambda: None)
    assert box.run("sync") == 1
    err = capsys.readouterr().err
    assert "2 compressed sessions could not be read: no zstd decoder" in err
    assert list(box.archived()) == [codex_entry(3)]
    assert (
        box.archive.cmd_doctor(box.archive.argparse.Namespace(config=str(box.config)))
        == 0
    )
    assert "warning compressed Codex sessions" in capsys.readouterr().out


@pytest.mark.parametrize("shell_only", [False, True])
def test_remote_compressed_sessions_and_claude_folders(
    box, tmp_path, monkeypatch, shell_only
):
    monkeypatch.setenv("HOME", str(box.home))
    ssh = shell_only_ssh(tmp_path) if shell_only else fake_remote(tmp_path)
    box.settings.update(local=False, hosts=[{"name": "far", "ssh": ssh}])
    content = log({"n": 1}, pad=40_000)
    plain = box.write(box.codex / f"{ROLLOUT}1.jsonl", content)
    box.write(box.claude / "p" / f"{SID}1.jsonl", log({"n": 1}))
    box.write(box.claude / "p" / f"{SID}1" / "tool-results" / "a.txt", b"out")
    box.write(box.claude / "p" / "memory" / "note.md", b"private")
    assert box.run("sync") == 0
    expected = {
        codex_entry(1, "far"): content,
        f"far/projects/p/{SID}1.jsonl.gz": log({"n": 1}),
        f"far/projects/p/{SID}1/tool-results/a.txt.gz": b"out",
    }
    assert box.archived() == expected

    packed = box.compress(plain)
    meta = box.root / "hosts" / "far" / ".meta" / "last-sync.json"
    assert box.run("sync") == 0
    assert json.loads(meta.read_text())["files_downloaded"] == 0

    # A shorter version must not replace the longer archive.
    box.write(packed, zstd_frame(log({"n": 1})), 1)
    assert box.run("sync") == 0
    assert box.archived() == expected

    # A previous installation stamped the shorter remote without comparing it.
    entry = box.root / "hosts" / codex_entry(1, "far")
    entry.with_name(entry.name + ".shorter").unlink(missing_ok=True)
    changed = log({"edited": 2})
    box.write(packed, zstd_frame(changed, sized=False), 1)
    box.archive.source_mtime_sidecar(entry).write_text(f"{packed.stat().st_mtime_ns}\n")
    assert box.run("sync") == 0
    (revision,) = entry.parent.glob("*.rewrite-*")
    assert gzip.decompress(revision.read_bytes()) == changed
    assert box.archived() == expected
    assert box.run("sync") == 0
    assert list(entry.parent.glob("*.rewrite-*")) == [revision]
    # The first fetch of a changed compressed file also saves the comparison.
    box.write(packed, zstd_frame(log({"edited": 3}), sized=False), 2)
    assert box.run("sync") == 0
    assert len(list(entry.parent.glob("*.rewrite-*"))) == 2
    # A shell-only manifest can report the same second for another edit.
    stamp = packed.stat().st_mtime_ns
    box.write(packed, zstd_frame(log({"edited": 456789}), sized=False), 2)
    os.utime(packed, ns=(stamp, stamp))
    assert box.run("sync") == 0
    assert len(list(entry.parent.glob("*.rewrite-*"))) == 3
    monkeypatch.setattr(
        box.archive, "_fetched_remote", lambda *a: pytest.fail("unnecessary transfer")
    )
    monkeypatch.setattr(box.archive.zstd_stream, "decoder", lambda: None)
    assert box.run("sync") == 0
    assert box.archived() == expected


def test_decoder_command_matches_the_library(box, tmp_path, monkeypatch):
    zstd = box.archive.zstd_stream
    if zstd.decoder() != "library":
        pytest.skip("needs the zstd library")
    tool = tmp_path / "bin" / "zstd"
    tool.parent.mkdir()
    tool.write_text(
        f"#!{sys.executable}\n"
        "import shutil, sys\n"
        f"sys.path.insert(0, {str(Path(zstd.__file__).parent)!r})\n"
        "import zstd_stream\n"
        "shutil.copyfileobj(zstd_stream.open_zstd(sys.stdin.buffer), sys.stdout.buffer)\n"
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(zstd, "decoder", lambda: "command")
    content = log({"n": 1}, pad=300_000)
    path = tmp_path / "x.zst"
    path.write_bytes(zstd_frame(content))
    with path.open("rb") as raw, zstd.open_zstd(raw) as stream:
        assert stream.read() == content
    path.write_bytes(zstd_frame(content)[:-5])
    with path.open("rb") as raw, zstd.open_zstd(raw) as stream:
        with pytest.raises(zstd.ZstdError):
            stream.read()


# --- Claude session folders


def test_claude_session_folder_is_archived_without_memory(box, capfd):
    folder = box.claude / "p" / f"{SID}1"
    box.write(box.claude / "p" / f"{SID}1.jsonl", log({"n": 1}))
    box.write(folder / "tool-results" / "a.txt", b"out")
    box.write(folder / "subagents" / "agent-1.jsonl", log({"n": 2}))
    box.write(folder / "subagents" / "agent-1.meta.json", b"{}")
    box.write(folder / "state.json", b"{}")
    box.write(box.claude / "p" / "memory" / "MEMORY.md", b"private")
    assert box.run("sync") == 0
    prefix = f"box/projects/p/{SID}1"
    assert set(box.archived()) == {
        f"{prefix}.jsonl.gz",
        f"{prefix}/tool-results/a.txt.gz",
        f"{prefix}/subagents/agent-1.jsonl.gz",
        f"{prefix}/subagents/agent-1.meta.json.gz",
        f"{prefix}/state.json.gz",
    }
    capfd.readouterr()
    assert box.run("report", "--days", "60") == 0
    assert "claude-code:1" in capfd.readouterr().out


# --- Prune


def sources(box: Sandbox) -> set[str]:
    return {
        path.relative_to(box.home).as_posix()
        for path in box.home.rglob("*")
        if path.is_file()
    }


def test_prune_is_a_dry_run_and_then_deletes_only_old_archived_sessions(box, capsys):
    old = box.write(box.codex / f"{ROLLOUT}1.jsonl", log({"n": 1}))
    box.compress(old)
    box.write(box.codex / f"{ROLLOUT}2.jsonl", log({"n": 2}), days_old=13)
    box.write(box.pi / "p" / "a.jsonl", log({"n": 3}))
    assert box.run("sync") == 0
    box.write(box.pi / "p" / "late.jsonl", log({"n": 4}))  # never synced
    before = sources(box)
    archived = box.archived()

    capsys.readouterr()
    assert box.run("prune") == 0
    out = capsys.readouterr().out
    assert "Dry run, nothing is deleted" in out
    assert "not archived" in out and "changed recently" in out
    assert sources(box) == before

    assert box.run("prune", "--delete") == 0
    assert sources(box) == {
        f".codex/sessions/{ROLLOUT}2.jsonl",
        ".pi/sessions/p/late.jsonl",
    }
    # Later syncs keep what is only in the archive now.
    assert box.run("sync") == 0
    after = box.archived()
    assert {name: after[name] for name in archived} == archived


def test_prune_days_come_from_the_config_or_the_command(box):
    box.write(box.pi / "p" / "a.jsonl", log({"n": 1}), days_old=5)
    assert box.run("sync") == 0
    assert box.run("prune", "--delete") == 0
    assert sources(box)
    box.settings["prune"] = {"days": 4}
    assert box.run("prune", "--delete", "--days", "6") == 0
    assert sources(box)
    assert box.run("prune", "--delete") == 0
    assert not sources(box)
    for bad in (0, True, "7"):
        box.settings["prune"] = {"days": bad}
        assert box.run("prune") == 2


def test_prune_compares_content_and_not_only_size_and_time(box, capsys):
    path = box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    assert box.run("sync") == 0
    box.write(path, log({"n": 2}))  # same size, same age
    entry = next((box.root / "hosts").rglob("a.jsonl.gz"))
    box.archive.source_mtime_sidecar(entry).write_text(f"{path.stat().st_mtime_ns}\n")
    assert box.run("prune", "--delete") == 1
    assert path.exists()
    assert "differs from the archive" in capsys.readouterr().out


def test_prune_keeps_a_session_whose_archive_is_damaged(box):
    path = box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    assert box.run("sync") == 0
    entry = next((box.root / "hosts").rglob("a.jsonl.gz"))
    entry.write_bytes(entry.read_bytes()[:-6])
    assert box.run("prune", "--delete") == 1
    assert path.exists()


def test_prune_keeps_a_session_that_changes_during_the_comparison(
    box, monkeypatch, capsys
):
    path = box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    assert box.run("sync") == 0
    compare = box.archive._archive_holds

    def compare_then_write(source, archived, **options):
        result = compare(source, archived, **options)
        with source.open("ab") as handle:
            handle.write(b"{}\n")
        return result

    monkeypatch.setattr(box.archive, "_archive_holds", compare_then_write)
    capsys.readouterr()
    assert box.run("prune", "--delete") == 0
    assert path.read_bytes().endswith(b"{}\n")
    assert prune_table(capsys.readouterr().out) == [
        "pi 0 sessions 0 files 0B deleted",
        "1 sessions 9B kept: changed recently",
        "total 0 files 0B",
    ]


def test_prune_checks_again_whether_a_session_is_in_use(box, monkeypatch, capsys):
    path = box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    assert box.run("sync") == 0
    looks = iter([set(), {os.path.realpath(path)}])  # opened after the first look
    monkeypatch.setattr(box.archive, "_open_paths", lambda: next(looks))
    capsys.readouterr()
    assert box.run("prune", "--delete") == 0
    assert path.exists()
    assert prune_table(capsys.readouterr().out) == [
        "pi 0 sessions 0 files 0B deleted",
        "1 sessions 9B kept: in use",
        "total 0 files 0B",
    ]


def test_prune_treats_a_claude_session_as_one_unit(box):
    project = box.claude / "p"
    for digit, newest in ((1, 30), (2, 1)):
        box.write(project / f"{SID}{digit}.jsonl", log({"n": digit}))
        folder = project / f"{SID}{digit}"
        box.write(folder / "tool-results" / "a.txt", b"out")
        box.write(folder / "subagents" / "agent-1.jsonl", log({"n": 3}), newest)
    box.write(project / "memory" / "MEMORY.md", b"private")
    box.write(project / "memory" / f"{SID}9.jsonl", b"{}\n")
    assert box.run("sync") == 0
    kept = {name for name in sources(box) if f"/{SID}1" not in name}
    assert box.run("prune", "--delete") == 0
    assert sources(box) == kept
    assert not (project / f"{SID}1").exists()


def test_prune_keeps_a_claude_session_with_an_unarchived_file(box):
    project = box.claude / "p"
    box.write(project / f"{SID}1.jsonl", log({"n": 1}))
    assert box.run("sync") == 0
    box.write(project / f"{SID}1" / "tool-results" / "late.txt", b"out")
    before = sources(box)
    assert box.run("prune", "--delete") == 0
    assert sources(box) == before


def test_prune_leaves_other_copilot_files(box):
    session = box.copilot / "s1"
    box.write(session / "events.jsonl", log({"n": 1}))
    box.write(session / "checkpoints" / "1.md", b"summary")
    box.write(box.copilot / "s2" / "events.jsonl", log({"n": 2}))
    box.write(box.copilot / "s2" / "session.db", b"db", days_old=1)
    assert box.run("sync") == 0
    assert box.run("prune", "--delete") == 0
    assert sources(box) == {
        ".copilot/session-state/s1/checkpoints/1.md",
        ".copilot/session-state/s2/events.jsonl",
        ".copilot/session-state/s2/session.db",
    }


def test_prune_keeps_sessions_in_use(box):
    held = box.write(box.pi / "p" / "held.jsonl", log({"n": 1}))
    box.write(box.claude / "p" / f"{SID}1.jsonl", log({"n": 1}))
    box.write(box.claude / "p" / f"{SID}2.jsonl", log({"n": 2}))
    box.write(box.copilot / "s1" / "events.jsonl", log({"n": 1}))
    gone = subprocess.Popen(["true"])
    gone.wait()
    markers = box.claude.parent / "sessions"
    for digit, pid in ((1, os.getpid()), (2, gone.pid)):
        body = json.dumps({"sessionId": f"{SID}{digit}", "pid": pid}).encode()
        box.write(markers / f"{pid}.json", body)
    box.write(box.copilot / "s1" / f"inuse.{os.getpid()}.lock", b"")
    assert box.run("sync") == 0
    with held.open("rb"):
        assert box.run("prune", "--delete") == 0
    left = {name for name in sources(box) if name.endswith(".jsonl")}
    assert left == {
        ".pi/sessions/p/held.jsonl",
        f".claude/projects/p/{SID}1.jsonl",
        ".copilot/session-state/s1/events.jsonl",
    }


def test_prune_keeps_parents_of_kept_sessions(box, capsys):
    # Codex: 3 is recent and forked from 2, which came from 1. 4 stands alone.
    parents = {1: None, 2: 1, 3: 2, 4: None}
    for digit, parent in parents.items():
        payload = {"id": f"{SID}{digit}"}
        if parent:
            payload["forked_from_id"] = f"{SID}{parent}"
        body = log({"type": "session_meta", "payload": payload})
        path = box.write(
            box.codex / f"{ROLLOUT}{digit}.jsonl", body, 1 if digit == 3 else 30
        )
        if digit != 3:
            box.compress(path)
    # Claude: a recent fork still points into its parent's folder.
    text = f"/x/{SID}5/tool-results/a.txt"
    box.write(box.claude / "p" / f"{SID}5.jsonl", log({"n": 5}))
    box.write(box.claude / "p" / f"{SID}5" / "tool-results" / "a.txt", b"out")
    box.write(box.claude / "p" / f"{SID}6.jsonl", log({"text": text}), 1)
    # Pi names the parent's path.
    box.write(box.pi / "p" / "a.jsonl", log({"type": "session"}))
    child = {"type": "session", "parentSession": "/y/sessions/p/a.jsonl"}
    box.write(box.pi / "p" / "b.jsonl", log(child), 1)

    assert box.run("sync") == 0
    before = sources(box)
    capsys.readouterr()
    assert box.run("prune", "--delete") == 0
    assert before - sources(box) == {f".codex/sessions/{ROLLOUT}4.jsonl.zst"}
    assert "needed by a kept session" in capsys.readouterr().out


def test_sync_never_replaces_a_pruned_log_with_a_new_one(box, capsys):
    path = box.copilot / "s1" / "events.jsonl"
    content = log({"n": 1})
    box.write(path, content)
    assert box.run("sync") == 0
    assert box.run("prune", "--delete") == 0
    assert not path.exists()

    box.write(path, log({"fresh": 1}, {"fresh": 2}), 1)
    assert box.run("sync") == 1
    assert "started again after its log was pruned" in capsys.readouterr().err
    assert list(box.archived().values()) == [content]

    # A log that continues the pruned one is archived as usual.
    box.write(path, content + b"{}\n", 1)
    assert box.run("sync") == 0
    assert list(box.archived().values()) == [content + b"{}\n"]


def prune_table(out: str) -> list[str]:
    """The indented lines of the list, without their column widths."""
    return [" ".join(line.split()) for line in out.splitlines() if line[:2] == "  "]


def test_prune_lists_and_deletes_the_same_exact_totals(box, capsys):
    def sized(size: int) -> bytes:
        return b'{"n":1}\n'.ljust(size - 1) + b"\n"

    project = box.claude / "p"
    box.write(project / f"{SID}1.jsonl", sized(1024))
    box.write(project / f"{SID}1" / "tool-results" / "a.txt", sized(512))
    for name, size, days_old in (("a", 2048, 30), ("b", 1024, 30), ("c", 100, 1)):
        box.write(box.pi / "p" / f"{name}.jsonl", sized(size), days_old)
    assert box.run("sync") == 0
    box.write(box.pi / "p" / "d.jsonl", sized(200))

    def table(state: str) -> list[str]:
        return [
            f"claude-code 1 sessions 2 files 1.5KB {state}",
            f"pi 2 sessions 2 files 3.0KB {state}",
            "1 sessions 100B kept: changed recently",
            "1 sessions 200B kept: not archived",
            "total 4 files 4.5KB",
        ]

    capsys.readouterr()
    assert box.run("prune", "--debug") == 0
    out, err = capsys.readouterr()
    assert prune_table(out) == table("can be deleted")
    assert out.endswith("Run it again with --delete to remove them.\n")
    assert sorted(err.splitlines()) == [
        f"claude-code: delete {SID}1",
        "pi: delete a",
        "pi: delete b",
        "pi: recent c",
        "pi: unarchived d",
    ]
    assert len(sources(box)) == 6

    assert box.run("prune", "--delete") == 0
    out = capsys.readouterr().out
    assert prune_table(out) == table("deleted")
    assert "Dry run" not in out and "Run it again" not in out
    assert sources(box) == {f".pi/sessions/p/{name}.jsonl" for name in "cd"}


def test_prune_leaves_harnesses_that_are_off_or_not_asked_for(box):
    old = {
        name: box.write(folder / "p" / "a.jsonl", log({"n": 1}))
        for name, folder in (("pi", box.pi), ("codex", box.codex))
    }
    assert box.run("sync") == 0
    box.settings["harnesses"]["pi"]["enabled"] = False
    assert box.run("prune", "--delete", "--harness", "pi") == 0
    assert box.run("prune", "--delete", "--harness", "copilot") == 0
    assert all(path.exists() for path in old.values())
    assert box.run("prune", "--delete") == 0
    assert old["pi"].exists() and not old["codex"].exists()
    with pytest.raises(SystemExit):  # databases are never pruned
        box.run("prune", "--harness", "opencode")


def test_prune_refuses_days_below_one(box, capsys):
    path = box.write(box.pi / "p" / "a.jsonl", log({"n": 1}), days_old=2)
    assert box.run("sync") == 0
    assert box.run("prune", "--delete", "--days", "0") == 2
    assert "--days must be >= 1" in capsys.readouterr().err
    assert path.exists()
    assert box.run("prune", "--delete", "--days", "1") == 0
    assert not path.exists()


@pytest.mark.parametrize("other", ["home", "fixture"])
def test_prune_needs_this_machine_in_the_config(box, tmp_path, capsys, other):
    path = box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    box.settings["local_name"] = "other"
    assert box.run("sync") == 0
    del box.settings["local_name"]
    box.settings["local"] = False
    folder = str(tmp_path / "elsewhere")
    if other == "home":
        box.settings["hosts"] = [{"name": "other", "home": folder}]
    else:
        source = {"type": "fixture", "name": "other", "path": folder}
        box.settings["sources"] = [source]
    assert box.run("prune", "--delete") == 2
    assert "does not archive this machine" in capsys.readouterr().err
    assert path.exists()


def test_prune_uses_the_archive_root_of_the_command(box):
    path = box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    assert box.run("sync") == 0
    box.archive = load_archive()  # a new process knows only its arguments
    assert box.run("prune", "--delete") == 0
    assert not path.exists()


@pytest.mark.parametrize(
    "difference", ["longer", "time", "no size", "bad size", "no time"]
)
def test_dry_run_already_sees_a_session_that_differs(box, capsys, difference):
    path = box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    stamp = path.stat().st_mtime_ns
    assert box.run("sync") == 0
    entry = next((box.root / "hosts").rglob("a.jsonl.gz"))
    if difference == "longer":
        path.write_bytes(log({"n": 1}, {"n": 2}))
        os.utime(path, ns=(stamp, stamp))
    elif difference == "time":
        os.utime(path, ns=(stamp, stamp + 1000))
    elif difference == "no size":
        box.archive.size_sidecar(entry).unlink()
    elif difference == "bad size":
        box.archive.size_sidecar(entry).write_text("broken")
    else:
        box.archive.source_mtime_sidecar(entry).unlink()
    capsys.readouterr()
    size = path.stat().st_size
    for option, state in (([], "can be deleted"), (["--delete"], "deleted")):
        assert box.run("prune", *option) == 0
        assert prune_table(capsys.readouterr().out) == [
            f"pi 0 sessions 0 files 0B {state}",
            f"1 sessions {size}B kept: differs from the archive",
            "total 0 files 0B",
        ]
    assert path.exists()


def test_prune_finds_a_codex_log_archived_under_another_day(box):
    name = f"{Path(ROLLOUT).name}1.jsonl"
    path = box.write(box.codex / "2026/01/01" / name, log({"n": 1}))
    assert box.run("sync") == 0
    path = path.rename(box.codex / name)
    assert box.run("sync") == 0
    assert box.run("prune", "--delete") == 0
    assert not path.exists()


def test_prune_goes_on_after_a_session_it_cannot_mark(box, capsys):
    blocked = box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    other = box.write(box.pi / "p" / "b.jsonl", log({"n": 2}))
    assert box.run("sync") == 0
    entry = next((box.root / "hosts").rglob("a.jsonl.gz"))
    box.archive.pruned_marker(entry).mkdir()  # so the deletion can't be recorded
    capsys.readouterr()
    assert box.run("prune", "--delete") == 1
    out, err = capsys.readouterr()
    assert err.startswith("pi: a: ")
    assert blocked.exists() and not other.exists()
    assert prune_table(out)[0] == "pi 1 sessions 1 files 9B deleted"


def test_interrupted_prune_of_a_claude_session_can_be_repeated(box, monkeypatch):
    main = box.write(box.claude / "p" / f"{SID}1.jsonl", log({"n": 1}))
    folder = box.claude / "p" / f"{SID}1"
    box.write(folder / "subagents" / "agent-1.jsonl", log({"n": 2}))
    assert box.run("sync") == 0
    unlink = Path.unlink

    def refuse(path, *args, **kwargs):
        if path.name == "agent-1.jsonl":
            raise PermissionError("synthetic")
        unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", refuse)
        assert box.run("prune", "--delete") == 1
    # The main log identifies the session, so it goes last.
    assert main.exists()
    assert box.run("prune", "--delete") == 0
    assert not main.exists() and not folder.exists()


@pytest.mark.parametrize("tool", ["works", "missing"])
def test_prune_asks_lsof_where_there_is_no_proc(
    box, tmp_path, monkeypatch, capsys, tool
):
    held = box.write(box.pi / "p" / "held.jsonl", log({"n": 1}))
    free = box.write(box.pi / "p" / "free.jsonl", log({"n": 2}))
    assert box.run("sync") == 0
    is_dir = Path.is_dir
    monkeypatch.setattr(
        Path, "is_dir", lambda path: str(path) != "/proc/self/fd" and is_dir(path)
    )
    tools = tmp_path / "bin"
    tools.mkdir()
    if tool == "works":
        lsof = tools / "lsof"
        lsof.write_text(f"#!/bin/sh\nprintf 'p1\\nf3\\nn{os.path.realpath(held)}\\n'\n")
        lsof.chmod(0o755)
    monkeypatch.setenv("PATH", str(tools))
    capsys.readouterr()
    if tool == "works":
        assert box.run("prune", "--delete") == 0
        assert held.exists() and not free.exists()
    else:  # nothing may be deleted without knowing what is in use
        assert box.run("prune", "--delete") == 1
        assert held.exists() and free.exists()
        assert "pi: skipped, cannot tell which files" in capsys.readouterr().err


def test_prune_respects_a_lock_of_another_users_process(box, monkeypatch):
    log_file = box.write(box.copilot / "s1" / "events.jsonl", log({"n": 1}))
    broken = box.write(box.copilot / "s2" / "events.jsonl", log({"n": 1}))
    box.write(log_file.with_name("inuse.4242.lock"), b"")
    box.write(broken.with_name("inuse.none.lock"), b"")
    assert box.run("sync") == 0

    def foreign(pid, _signal):
        assert pid == 4242
        raise PermissionError("synthetic")

    monkeypatch.setattr(box.archive.os, "kill", foreign)
    assert box.run("prune", "--delete") == 0
    assert log_file.exists() and not broken.exists()


def test_claude_references_are_found_wherever_a_read_ends(box):
    text = (
        f"/tool-results /x/{SID}1/tool-results/a.txt {SID}2/subagents/b"
        f" {SID}3/other/c /{SID}4/tool-results"
    ).encode()

    class Pieces:
        def __init__(self, *pieces: bytes) -> None:
            self.pieces = [piece for piece in pieces if piece]

        def read(self, _size: int) -> bytes:
            return self.pieces.pop(0) if self.pieces else b""

    for cut in range(len(text)):
        found = box.archive._claude_references(Pieces(text[:cut], text[cut:]))
        assert found == {f"{SID}1", f"{SID}2", f"{SID}4"}, cut


def test_prune_waits_for_a_running_sync(box):
    path = box.write(box.pi / "p" / "a.jsonl", log({"n": 1}))
    assert box.run("sync") == 0
    with box.archive.sync_lock(box.root):
        assert box.run("prune", "--delete") == 1
    assert path.exists()


# --- Another home folder on this machine


def test_another_home_is_archived_as_its_own_host_and_never_pruned(box, tmp_path):
    other = tmp_path / "other"
    content = log({"n": 1})
    names = {
        ".claude/projects/p/s.jsonl": "projects/p/s.jsonl.gz",
        ".codex/sessions/r.jsonl": "harnesses/codex/sessions/r.jsonl.gz",
        ".copilot/session-state/s/events.jsonl": "harnesses/copilot/sessions/s/events.jsonl.gz",
        ".pi/agent/sessions/p/s.jsonl": "harnesses/pi/sessions/p/s.jsonl.gz",
    }
    for name in names:
        box.write(other / name, content)
    own = box.write(box.codex / f"{ROLLOUT}1.jsonl", content)
    box.settings["hosts"] = [{"name": "Box Windows", "home": str(other)}]

    assert box.run("sync") == 0
    expected = {f"box-windows/{name}": content for name in names.values()}
    assert box.archived() == {**expected, codex_entry(1): content}

    assert box.run("prune", "--delete") == 0
    assert not own.exists()
    assert all((other / name).is_file() for name in names)


def test_another_home_that_is_missing_is_skipped(box, tmp_path):
    box.settings["hosts"] = [{"name": "gone", "home": str(tmp_path / "gone")}]
    assert box.run("sync") == 0
    assert box.archived() == {}


def test_another_home_uses_the_standard_opencode_folder(box, tmp_path):
    host = box.archive.Host("o", "o", None, True, home=tmp_path)
    harness = box.archive.HarnessConfig(box.archive.HARNESS_DEFINITIONS["opencode"])
    assert box.archive._harness_local_path(host, harness) == (
        tmp_path / ".local/share/opencode/opencode.db"
    )


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"home": "relative"}, "absolute path"),
        ({"home": 1}, "absolute path"),
        ({"home": "/other", "ssh": "ssh x"}, "either ssh or home"),
        ({"home": "~"}, "own home"),
        ({}, "ssh must be"),
    ],
)
def test_another_home_is_validated(box, entry, message):
    if entry.get("home") == "~":  # the home the test runs with
        entry = {"home": str(Path.home())}
    box.settings["hosts"] = [{"name": "x", **entry}]
    box.config.write_text(json.dumps(box.settings))
    with pytest.raises(box.archive.ConfigError, match=message):
        box.archive.load_config(box.config)


def test_desktop_copies_of_ssh_sessions_are_archived_only_without_an_original(
    box, tmp_path
):
    main, agent = log({"n": 1}), log({"n": 2})
    longer = log({"n": 3}, pad=5)
    project = box.claude / "p"
    box.write(project / f"{SID}1.jsonl", main)
    box.write(project / f"{SID}1" / "subagents" / "agent-a.jsonl", agent)
    box.write(project / f"{SID}1" / "subagents" / "agent-b.jsonl", log({"n": 3}))
    other = tmp_path / "other"
    copy = other / ".claude" / "projects" / f"ssh-{SID}1"
    box.write(copy / f"{SID}1.jsonl", main)
    box.write(copy / "agent-a.jsonl", agent)
    box.write(copy / "agent-b.jsonl", longer)  # has more than the original
    unknown = other / ".claude" / "projects" / f"ssh-{SID}2"
    box.write(unknown / f"{SID}2.jsonl", main)
    box.write(unknown / "agent-a.jsonl", agent)  # same name, another session
    box.settings["hosts"] = [{"name": "win", "home": str(other)}]

    assert box.run("sync") == 0
    assert {k: v for k, v in box.archived().items() if k.startswith("win/")} == {
        f"win/projects/ssh-{SID}1/agent-b.jsonl.gz": longer,
        f"win/projects/ssh-{SID}2/{SID}2.jsonl.gz": main,
        f"win/projects/ssh-{SID}2/agent-a.jsonl.gz": agent,
    }


@pytest.mark.parametrize("copies", [True, False])
def test_local_desktop_copies_wait_for_the_ssh_hosts(
    box, tmp_path, monkeypatch, copies
):
    folder = f"ssh-{SID}1" if copies else "p"
    box.write(box.claude / folder / f"{SID}1.jsonl", log({"n": 1}))
    box.settings["hosts"] = [
        {"name": "win", "home": str(tmp_path / "other")},
        {"name": "remote", "ssh": "ssh remote"},
    ]
    rounds = []

    class Pool(box.archive.ThreadPoolExecutor):
        def submit(self, _function, host, *_args):
            rounds.append(host.slug)
            return super().submit(box.archive.HostStats, "")

    monkeypatch.setattr(box.archive, "ThreadPoolExecutor", Pool)
    monkeypatch.setattr(box.archive, "print_sync_summary", lambda *_: None)
    box.run("sync")
    assert rounds == (["remote", "box", "win"] if copies else ["box", "remote", "win"])


def test_a_host_whose_desktop_copies_vanish_during_the_sync_is_still_synced(
    box, tmp_path, monkeypatch
):
    copy = box.claude / f"ssh-{SID}1"
    box.write(copy / f"{SID}1.jsonl", log({"n": 1}))
    box.settings["hosts"] = [{"name": "remote", "ssh": "ssh remote"}]
    synced = []

    def process_host(host, *_args):
        synced.append(host.slug)
        if host.slug == "remote":
            copy.rename(tmp_path / "gone")
        return box.archive.HostStats("")

    monkeypatch.setattr(box.archive, "process_host", process_host)
    monkeypatch.setattr(box.archive, "print_sync_summary", lambda *_: None)
    assert box.run("sync") == 0
    assert synced == ["remote", "box"]


def test_local_name_replaces_the_hostname(box):
    box.write(box.codex / f"{ROLLOUT}1.jsonl", log({"n": 1}))
    box.settings["local_name"] = "My Laptop"
    assert box.run("sync") == 0
    assert [name.split("/")[0] for name in box.archived()] == ["my-laptop"]
    box.settings["local_name"] = " "
    box.config.write_text(json.dumps(box.settings))
    with pytest.raises(box.archive.ConfigError, match="local_name"):
        box.archive.load_config(box.config)
