"""Exercise the hook against private fixtures, including parallel sessions."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[2] / "autocleanup/hooks/cleanup.py"
sys.path.insert(0, str(HOOK.parent))
import cleanup  # noqa: E402

sys.path.pop(0)
SID = "12345678-1234-1234-1234-123456789abc"
EVENT = dict(
    hook_event_name="SessionEnd",
    session_id=SID,
    transcript_path=f"/projects/-project/{SID}.jsonl",
)


@pytest.fixture
def pad(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, "detach", lambda: True)
    root = tmp_path / "claude"
    monkeypatch.setattr(cleanup, "ROOT", root)
    proc = tmp_path / "proc"
    monkeypatch.setattr(cleanup, "PROC", proc)
    (proc / "self").mkdir(parents=True)
    (proc / "self/mountinfo").write_text("1 2 3 / / rw")
    path = root / "-project" / SID / "scratchpad"
    for folder in (root, path.parents[1], path.parent, path):
        folder.mkdir(mode=0o700)
    (path / "keep").touch()
    return path


def test_parallel_and_resume(pad, tmp_path):
    other = pad.parents[1] / "other-session"
    other.mkdir()
    (pad / "link").symlink_to(other)
    (pad / "build").mkdir()
    for i in range(500):
        (pad / "build" / str(i)).touch()
    (cleanup.PROC / "11").mkdir()
    (cleanup.PROC / "12").mkdir()
    (cleanup.PROC / "12/environ").write_bytes(b"CLAUDE_CODE_SESSION_ID=other")
    cleanup.cleanup(EVENT)
    assert not pad.exists()
    pad.mkdir()
    (pad / "new").touch()
    assert not list(cleanup.ROOT.glob(".autocleanup-*"))
    assert other.is_dir() and (pad / "new").exists()


@pytest.mark.parametrize(
    "change",
    [
        {"hook_event_name": "Stop"},
        {"session_id": "../bad"},
        {"transcript_path": None},
        {"transcript_path": f"/../{SID}.jsonl"},
        {"transcript_path": "/projects/-project/other.jsonl"},
    ],
)
def test_bad_event(pad, change):
    cleanup.cleanup({**EVENT, **change})
    assert pad.exists()


@pytest.mark.parametrize("level", range(4))
def test_symlink(pad, level):
    target = pad.parents[level - 1] if level else pad
    moved = target.rename(target.with_name("moved"))
    target.symlink_to(moved)
    cleanup.cleanup(EVENT)
    assert (pad / "keep").exists()


def test_unsafe(pad):
    pad.chmod(0o777)
    cleanup.cleanup(EVENT)
    assert pad.exists()


def test_active(pad):
    process = cleanup.PROC / "42"
    process.mkdir()
    (process / "environ").write_bytes(
        b"x=y\0CLAUDE_CODE_SESSION_ID=" + SID.encode() + b"\0"
    )
    cleanup.cleanup(EVENT)
    assert pad.exists()


def test_mount(pad):
    (cleanup.PROC / "self/mountinfo").write_text(f"1 2 3 / {pad}/build rw")
    cleanup.cleanup(EVENT)
    assert pad.exists()


@pytest.mark.parametrize(
    "data", ["invalid", "null", json.dumps({"hook_event_name": "SessionEnd"})]
)
def test_entry(data, tmp_path):
    subprocess.run(
        [sys.executable, "-I", str(HOOK)],
        cwd=tmp_path,
        input=data,
        text=True,
        check=True,
    )


def test_detach(monkeypatch):
    redirects = []
    monkeypatch.setattr(cleanup.os, "fork", lambda: 1)
    assert not cleanup.detach()
    monkeypatch.setattr(cleanup.os, "fork", lambda: 0)
    monkeypatch.setattr(cleanup.os, "setsid", lambda: None)
    monkeypatch.setattr(cleanup.os, "dup2", lambda src, dst: redirects.append(dst))
    assert cleanup.detach()
    assert redirects == [0, 1, 2]


def test_replaced_during_scan(pad, monkeypatch):
    def replace(*args):
        pad.rename(pad.with_name("old"))
        pad.mkdir()
        return False

    monkeypatch.setattr(cleanup, "busy", replace)
    cleanup.cleanup(EVENT)
    assert pad.is_dir()


def test_foreign_process(pad, monkeypatch):
    process = cleanup.PROC / "99"
    process.mkdir()
    (process / "environ").write_bytes(b"CLAUDE_CODE_SESSION_ID=" + SID.encode())
    # Simulate another user without creating privileged fixtures.
    with monkeypatch.context() as patch:
        patch.setattr(cleanup.os, "getuid", lambda: -1)
        assert not cleanup.busy(SID, pad)


def test_parent_returns_before_scan(pad, monkeypatch):
    monkeypatch.setattr(cleanup, "detach", lambda: False)
    cleanup.cleanup(EVENT)
    assert pad.exists()
