"""Exercise the hook against private fixtures, including parallel sessions."""

import json
import os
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
    monkeypatch.setattr(cleanup, "TEMP", tmp_path / "autocleanup")
    for key in ("PLUGIN_ROOT", "COPILOT_PLUGIN_ROOT", "CLAUDE_ENV_FILE"):
        monkeypatch.delenv(key, raising=False)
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
    cleanup.cleanup({**EVENT, "hook_event_name": "SessionStart"})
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


def test_own_hook_is_not_active(pad, monkeypatch):
    """The hook can still be exiting while the process it started scans."""
    process = cleanup.PROC / str(os.getpid())
    process.mkdir()
    (process / "environ").write_bytes(b"CLAUDE_CODE_SESSION_ID=" + SID.encode())

    def detach():
        monkeypatch.setattr(cleanup.os, "getpid", lambda: 77)
        return True

    monkeypatch.setattr(cleanup, "detach", detach)
    cleanup.cleanup(EVENT)
    assert not pad.exists()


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
        assert not cleanup.busy(SID, pad, 1)


def test_parent_returns_before_scan(pad, monkeypatch):
    monkeypatch.setattr(cleanup, "detach", lambda: False)
    cleanup.cleanup(EVENT)
    assert pad.exists()


@pytest.mark.parametrize("client", ["claude", "codex", "pi", "copilot"])
def test_temp_lifecycle(client, pad, tmp_path, monkeypatch, capsys):
    cleanup.cleanup(EVENT)
    pad.mkdir(mode=0o700)
    env_file = tmp_path / "env"
    monkeypatch.setenv("CLAUDE_ENV_FILE", str(env_file))
    if client == "copilot":
        monkeypatch.setenv("COPILOT_PLUGIN_ROOT", "plugin")
    if client == "codex":
        monkeypatch.setenv("PLUGIN_ROOT", "plugin")
    event = {**EVENT, "client": client}
    cleanup.cleanup({**event, "hook_event_name": "SessionStart"})
    root = cleanup.ROOT if client == "claude" else cleanup.TEMP
    folder = root / f"{client}-{SID}"
    assert folder.stat().st_mode & 0o777 == 0o700
    if client == "pi":
        assert capsys.readouterr().out.strip() == str(folder)
    if client == "claude":
        assert env_file.read_text() == f"export TMPDIR={folder}\n"
    if client == "copilot":
        tool = {
            **event,
            "hook_event_name": "PreToolUse",
            "tool_input": {"command": "mktemp", "timeout": 8},
        }
        cleanup.cleanup(tool)
        assert json.loads(capsys.readouterr().out) == {
            "modifiedArgs": {"command": f"export TMPDIR={folder}\nmktemp", "timeout": 8}
        }
        cleanup.cleanup({**tool, "tool_input": None})
        assert not capsys.readouterr().out
    if client == "codex":
        result = subprocess.check_output(
            ["bash", "-c", 'printf %s "$TMPDIR"'],
            env={
                "BASH_ENV": str(HOOK.with_name("codex-env.bash")),
                "CODEX_THREAD_ID": "../escape",
                "TMPDIR": "keep",
            },
        )
        assert result == b"keep"
    process = cleanup.PROC / "42"
    process.mkdir()
    (process / "environ").write_bytes(b"TMPDIR=" + bytes(folder) + b"\0")
    cleanup.cleanup(event)
    assert folder.exists()
    (process / "environ").unlink()
    cleanup.cleanup({**event, "hook_event_name": "SessionStart"})
    cleanup.cleanup(event)
    assert not folder.exists()
    assert pad.exists() == (client != "claude")


@pytest.mark.parametrize("root", [True, False])
def test_untrusted_temp_directory(root, pad, tmp_path, monkeypatch):
    monkeypatch.setenv("PLUGIN_ROOT", "plugin")
    other = tmp_path / "other"
    other.mkdir()
    if root:
        cleanup.TEMP.symlink_to(other)
    else:
        cleanup.TEMP.mkdir(mode=0o700)
        (cleanup.TEMP / f"codex-{SID}").symlink_to(other)
    cleanup.cleanup({**EVENT, "hook_event_name": "SessionStart"})
    assert not list(other.iterdir())


def test_shared_session(pad):
    start = {**EVENT, "hook_event_name": "SessionStart"}
    cleanup.cleanup({**start, "source": "resume"})
    cleanup.cleanup({**start, "source": "compact"})
    folder = cleanup.ROOT / f"claude-{SID}"
    cleanup.cleanup(EVENT)
    assert folder.exists() and (pad / "keep").exists()
    cleanup.cleanup(EVENT)
    assert not folder.exists() and not pad.exists()
    cleanup.cleanup(EVENT)


def test_resume_during_scan(pad, monkeypatch):
    def resume(*args):
        cleanup.cleanup({**EVENT, "hook_event_name": "SessionStart"})
        return False

    monkeypatch.setattr(cleanup, "busy", resume)
    cleanup.cleanup(EVENT)
    assert (pad / "keep").exists()


def test_read_only_and_full(pad, monkeypatch, tmp_path):
    module = pad / "module"
    module.mkdir()
    (module / "data").touch()
    (module / "link").symlink_to(tmp_path)
    module.chmod(0o555)

    def full(*args, **kwargs):
        raise OSError("no inodes")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "mkdir", full)
        cleanup.cleanup(EVENT)
    assert not pad.exists() and not list(pad.parent.iterdir())


def test_independent_failures(pad, monkeypatch):
    discard = cleanup.discard

    def fail_first(path):
        if path.parent == cleanup.ROOT:
            raise OSError("unreadable")
        discard(path)

    monkeypatch.setattr(cleanup, "discard", fail_first)
    cleanup.cleanup(EVENT)
    assert not pad.exists()
