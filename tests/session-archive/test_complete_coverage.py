"""Sources beside the session logs: moved Codex logs, databases, histories."""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

from test_compressed_and_prune import (  # noqa: F401  (box is a fixture)
    ROLLOUT,
    SID,
    Sandbox,
    box,
    codex_entry,
    log,
)
from test_session_archive_flow import fake_remote, shell_only_ssh

REPO = Path(__file__).resolve().parents[2]
SESSION = SID + "1"
COPILOT_STORE = "harnesses/copilot/store/latest/session-store.db.gz"


class Side(Sandbox):
    """A sandbox that the `side` fixture set up for one way of reaching it."""

    kind: str
    host: str


@pytest.fixture(params=["local", "home", "ssh", "ssh-shell"])
def side(request, box, tmp_path):  # noqa: F811
    """The same source folders, reached in each supported way."""
    name = "box"
    if request.param != "local":
        name = "other"
        box.settings["local"] = False
        host = {"name": name, "home": str(box.home)}
        if request.param.startswith("ssh"):
            make = fake_remote if request.param == "ssh" else shell_only_ssh
            host = {"name": name, "ssh": make(tmp_path)}
        else:
            box.settings["harnesses"] = {}
        box.settings["hosts"] = [host]
    roots = {
        "claude-code": box.home / ".claude/projects",
        "antigravity": box.home / ".gemini/antigravity-cli/conversations",
    }
    if request.param != "home":
        for harness, root in roots.items():
            box.settings["harnesses"][harness] = {"root": str(root)}
    box.kind = request.param
    box.host = name
    return box


def entries(box: Side, below: str) -> dict[str, bytes]:  # noqa: F811
    prefix = f"{box.host}/{below}"
    return {
        name[len(prefix) :]: content
        for name, content in box.archived().items()
        if name.startswith(prefix)
    }


def later(path: Path, before: int) -> None:
    """Make a change visible in the file's time, also within one clock tick."""
    if path.stat().st_mtime_ns <= before:
        os.utime(path, ns=(before + 10**6, before + 10**6))


def make_db(path: Path, statements: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    before = path.stat().st_mtime_ns if path.exists() else 0
    with contextlib.closing(sqlite3.connect(path)) as conn:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    later(path, before)


def rows(content: bytes, query: str, tmp_path: Path) -> list:
    copy = tmp_path / "read.db"
    copy.write_bytes(content)
    try:
        with contextlib.closing(sqlite3.connect(copy)) as conn:
            return conn.execute(query).fetchall()
    finally:
        copy.unlink()


# --- Codex archived_sessions


@pytest.mark.parametrize("compressed", [False, True])
def test_codex_log_moved_to_archived_sessions_keeps_one_entry(side, compressed):
    content = log({"n": 1})
    path = side.write(side.codex / f"{ROLLOUT}1.jsonl", content)
    assert side.run("sync") == 0
    if compressed:
        path = side.compress(path)
    archived = side.home / ".codex/archived_sessions"
    archived.mkdir()
    path.rename(archived / path.name)
    assert side.run("sync") == 0
    assert side.archived() == {codex_entry(1, side.host): content}

    # Still one entry when the thread goes on and is moved back.
    moved = archived / path.name
    longer = content + log({"n": 2})
    moved.unlink()
    side.write(path.with_name(f"{Path(ROLLOUT).name}1.jsonl"), longer, days_old=1)
    assert side.run("sync") == 0
    assert side.archived() == {codex_entry(1, side.host): longer}


@pytest.mark.parametrize("compressed", [False, True])
def test_codex_log_only_ever_in_archived_sessions(side, compressed):
    content = log({"n": 1}, pad=5000)
    archived = side.home / ".codex/archived_sessions"
    path = side.write(archived / f"{Path(ROLLOUT).name}1.jsonl", content)
    if compressed:
        side.compress(path)
    side.write(archived / "unusual.jsonl", content)
    assert side.run("sync") == 0  # there is no sessions folder at all
    assert entries(side, "harnesses/codex/sessions/") == {
        f"{ROLLOUT}1.jsonl.gz": content,
        "unusual.jsonl.gz": content,
    }


def test_codex_log_updates_its_entry_in_another_folder(box):  # noqa: F811
    content = log({"n": 1})
    name = f"{Path(ROLLOUT).name}1.jsonl"
    path = box.write(box.codex / "2026/01/01" / name, content)
    assert box.run("sync") == 0
    path.unlink()
    longer = content + log({"n": 2})
    box.write(box.home / ".codex/archived_sessions" / name, longer)
    assert box.run("sync") == 0
    assert box.archived() == {
        f"box/harnesses/codex/sessions/2026/01/01/{name}.gz": longer
    }


def test_codex_log_in_both_folders_is_archived_once(box):  # noqa: F811
    content = log({"n": 1})
    longer = content + log({"n": 2})
    name = f"{Path(ROLLOUT).name}1.jsonl"
    box.write(box.codex / f"{ROLLOUT}1.jsonl", content)
    copy = box.write(box.home / ".codex/archived_sessions" / name, longer, 20)
    for _ in range(2):
        assert box.run("sync") == 0
        assert box.archived() == {codex_entry(1): longer}
    assert box.downloaded() == 0
    copy.write_bytes(content)
    assert box.run("sync") == 0
    assert box.archived() == {codex_entry(1): longer}


def test_prune_covers_archived_codex_threads_and_their_parents(box):  # noqa: F811
    archived = box.home / ".codex/archived_sessions"
    old = box.write(archived / f"{Path(ROLLOUT).name}1.jsonl", log({"n": 1}))
    parent = box.write(box.codex / f"{ROLLOUT}2.jsonl", log({"n": 2}))
    fork = {"payload": {"id": f"{SID}3", "forked_from_id": f"{SID}2"}}
    child = box.write(archived / f"{Path(ROLLOUT).name}3.jsonl", log(fork), 1)
    assert box.run("sync") == 0
    unsaved = box.write(archived / f"{Path(ROLLOUT).name}4.jsonl", log({"n": 4}))
    assert box.run("prune", "--delete") == 0
    assert not old.exists()
    assert parent.exists() and child.exists() and unsaved.exists()


# --- Copilot


def copilot_store(sessions: list[str], turns: int = 1) -> list[str]:
    return [
        "PRAGMA journal_mode=WAL",
        "DROP TABLE IF EXISTS sessions",
        "DROP TABLE IF EXISTS turns",
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, summary TEXT)",
        "CREATE TABLE turns (id INTEGER PRIMARY KEY, session_id TEXT, turn_index INT)",
        *(f"INSERT INTO sessions VALUES ('{s}', 'x')" for s in sessions),
        *(
            f"INSERT INTO turns (session_id, turn_index) VALUES ('{s}', {n})"
            for s in sessions
            for n in range(turns)
        ),
    ]


def test_copilot_store_that_lost_history_is_kept(side, tmp_path):
    if side.kind == "ssh-shell":
        pytest.skip("needs python3 on the host")
    (side.copilot).mkdir(parents=True)
    source = side.home / ".copilot/session-store.db"
    (side.home / ".copilot/config.json").write_text('{"token": "synthetic"}')

    def kept() -> list[str]:
        assert side.run("sync") == 0
        stored = entries(side, "harnesses/copilot/store/latest/")
        assert stored.keys() >= {"session-store.db.gz"}
        return sorted(stored.keys() - {"session-store.db.gz"})

    make_db(source, copilot_store(["a"], turns=2))
    assert kept() == []
    make_db(source, copilot_store(["a", "b"], turns=2))  # growth leaves no copy
    assert kept() == []
    make_db(source, copilot_store(["b"], turns=2))
    (first,) = kept()
    make_db(source, copilot_store(["b"], turns=1))
    assert len(kept()) == 2
    stored = entries(side, "harnesses/copilot/store/latest/")
    query = "SELECT id FROM sessions ORDER BY id"
    assert rows(stored[first], query, tmp_path) == [("a",), ("b",)]
    assert rows(stored["session-store.db.gz"], query, tmp_path) == [("b",)]
    assert all("config" not in name for name in side.archived())
    # Nothing here counts as a session.
    assert side.archive._walk_mirror_artifacts(side.host) == []


def test_copilot_session_files_are_archived_apart_from_the_log(side, tmp_path):
    folder = side.copilot / SESSION
    events = log({"n": 1})
    side.write(folder / "events.jsonl", events)
    wanted = {
        "plan.md": b"a plan\n",
        "workspace.yaml": b"cwd: /synthetic\n",
        "checkpoints/001-start.md": b"summary\n",
        "files/events.jsonl": b"{}\n",
    }
    unwanted = [
        "rewind-file-snapshots/backups/copy",
        "edit-survival-pending.json",
        "inuse.1.lock",
        ".workspace-fork.lock",
    ]
    for name, content in wanted.items():
        side.write(folder / name, content)
    for name in unwanted:
        side.write(folder / name, b"x")
    if side.kind != "ssh-shell":
        make_db(folder / "session.db", ["CREATE TABLE todos (id TEXT PRIMARY KEY)"])
    assert side.run("sync") == 0
    assert entries(side, "harnesses/copilot/sessions/") == {
        f"{SESSION}/events.jsonl.gz": events
    }
    found = entries(side, f"harnesses/copilot/session-files/{SESSION}/")
    assert (found.pop("session.db.gz", None) is None) == (side.kind == "ssh-shell")
    assert found == {f"{name}.gz": content for name, content in wanted.items()}

    # A rewritten plan keeps its old version, a rewritten workspace file does not.
    side.write(folder / "plan.md", b"other\n", 5)
    side.write(folder / "workspace.yaml", b"cwd: /x\n", 5)
    assert side.run("sync") == 0
    found = entries(side, f"harnesses/copilot/session-files/{SESSION}/")
    plans = {name: text for name, text in found.items() if name.startswith("plan")}
    assert plans.pop("plan.md.gz") == b"other\n"
    assert list(plans.values()) == [b"a plan\n"]
    assert [name for name in found if name.startswith("workspace")] == [
        "workspace.yaml.gz"
    ]
    assert found["workspace.yaml.gz"] == b"cwd: /x\n"
    assert len(side.archive._walk_mirror_artifacts(side.host)) == 1


def test_rows_of_other_databases_are_compared_by_their_own_keys(box):  # noqa: F811
    source = box.copilot / SESSION / "session.db"
    source.parent.mkdir(parents=True)
    # A file named like a session has no folder of its own to put anything in.
    box.write(box.copilot / f"{SID}2", b"x")

    def databases(*statements: str) -> int:
        make_db(source, list(statements))
        assert box.run("sync") == 0
        return len(box.archived())

    created = databases(
        "CREATE TABLE todos (id TEXT PRIMARY KEY)",
        "CREATE TABLE notes (text TEXT)",
        "INSERT INTO todos VALUES ('a')",
        "INSERT INTO notes VALUES ('x')",
    )
    # More rows lose nothing, with or without a key column.
    grown = databases(
        "INSERT INTO todos VALUES ('b')", "INSERT INTO notes VALUES ('y')"
    )
    assert grown == created
    # The new row takes the place of the old one, but it is another row.
    replaced = databases("UPDATE todos SET id = 'c' WHERE id = 'b'")
    assert replaced == created + 1
    assert databases("DELETE FROM notes WHERE text = 'y'") == created + 2


def test_databases_need_python_on_an_ssh_host(box, tmp_path, capfd):  # noqa: F811
    make_db(box.home / ".copilot/session-store.db", copilot_store(["a"]))
    box.write(box.copilot / "s" / "events.jsonl", log({"n": 1}))
    box.settings["local"] = False
    box.settings["hosts"] = [{"name": "other", "ssh": shell_only_ssh(tmp_path)}]
    assert box.run("sync") == 0
    assert list(box.archived()) == [
        "other/harnesses/copilot/sessions/s/events.jsonl.gz"
    ]
    assert "1 databases were not archived: this needs python3" in capfd.readouterr().err


# --- Prompt histories


@pytest.mark.parametrize("harness", ["claude-code", "codex", "antigravity"])
def test_trimmed_history_never_loses_lines(side, harness):
    folder = {
        "claude-code": ".claude",
        "codex": ".codex",
        "antigravity": ".gemini/antigravity-cli",
    }[harness]
    source = side.home / folder / "history.jsonl"
    lines = [log({"prompt": n}) for n in range(6)]
    area = f"harnesses/{harness}/history/"

    def sync(content: bytes, days_old: float) -> list[bytes]:
        side.write(source, content, days_old)
        assert side.run("sync") == 0
        found = entries(side, area)
        latest = found.pop("history.jsonl.gz")
        return [latest, *found.values()]

    full = b"".join(lines[:4])
    assert sync(b"".join(lines[:3]), 30) == [b"".join(lines[:3])]
    assert sync(full, 29) == [full]
    assert sync(lines[3], 28) == [full]  # only trimmed
    # Trimmed and appended, and still shorter than the archive.
    trimmed = lines[3] + lines[4]
    assert sync(trimmed, 27) == [trimmed, full]
    assert sync(trimmed + lines[5], 26) == [trimmed + lines[5], full]
    assert side.run("sync") == 0
    meta = side.root / "hosts" / side.host / ".meta/last-sync.json"
    assert json.loads(meta.read_text())["files_downloaded"] == 0
    assert side.archive._walk_mirror_artifacts(side.host) == []
    assert not any("/projects/" in name for name in side.archived())


@pytest.mark.parametrize("damage", ["archive", "size"])
def test_history_with_a_damaged_archive_is_repaired(side, damage):
    source = side.home / ".codex/history.jsonl"
    old, new = log({"prompt": 1}, {"prompt": 2}), log({"prompt": 3})
    side.write(source, old)
    assert side.run("sync") == 0
    folder = side.root / "hosts" / side.host / "harnesses/codex/history"
    archived = folder / "history.jsonl.gz"
    if damage == "size":  # the same content, so only the size is written again
        side.archive.size_sidecar(archived).write_text("broken")
        assert side.run("sync") == 0
        assert side.archive.read_sidecar_size(archived) == len(old)
        assert entries(side, "harnesses/codex/history/") == {"history.jsonl.gz": old}
        return
    damaged = archived.read_bytes()[:-6]
    archived.write_bytes(damaged)
    side.write(source, new, 5)
    assert side.run("sync") == 0
    assert entries(side, "harnesses/codex/history/") == {"history.jsonl.gz": new}
    (kept,) = folder.glob("*.damaged")
    assert kept.read_bytes() == damaged


def test_history_is_counted_by_what_happened_to_it(side, capsys):
    source = side.home / ".codex/history.jsonl"
    first, second = log({"prompt": 1}), log({"prompt": 2})

    def sync(content: bytes, days_old: float) -> tuple[int, int]:
        side.write(source, content, days_old)
        capsys.readouterr()
        assert side.run("sync") == 0
        meta = side.root / "hosts" / side.host / ".meta/last-sync.json"
        stats = json.loads(meta.read_text())["harnesses"]["codex"]
        assert stats["files_seen"] == 1
        return stats["files_downloaded"], stats["files_kept_longer"]

    assert sync(first + second, 30) == (1, 0)
    assert sync(first + second, 29) == (0, 0)  # only the time is new
    assert sync(second, 28) == (0, 1)
    assert "1 shorter at the source, kept the longer" in capsys.readouterr().err
    assert sync(log({"prompt": 3}), 27) == (1, 0)
    assert "lacks archived history, kept the old one as" in capsys.readouterr().err
    folder = side.root / "hosts" / side.host / "harnesses/codex/history"
    (kept,) = folder.glob("history-kept-*.jsonl.gz")
    assert side.archive.read_sidecar_size(kept) == len(first + second)
    assert not list(folder.glob("*.tmp.*"))


def test_history_that_grew_within_the_same_time_is_archived(box):  # noqa: F811
    source = box.write(box.home / ".codex/history.jsonl", log({"prompt": 1}))
    stamp = source.stat().st_mtime_ns
    assert box.run("sync") == 0
    longer = log({"prompt": 1}, {"prompt": 2})
    source.write_bytes(longer)
    os.utime(source, ns=(stamp, stamp))
    assert box.run("sync") == 0
    assert list(box.archived().values()) == [longer]


# --- Antigravity


def test_antigravity_conversation_with_a_live_wal(side, tmp_path, monkeypatch):
    if side.kind == "ssh-shell":
        pytest.skip("needs python3 on the host")
    home = side.home / ".gemini/antigravity-cli"
    source = home / "conversations" / f"{SESSION}.db"
    source.parent.mkdir(parents=True)
    (home / "antigravity-oauth-token").write_text("synthetic")
    side.write(home / "settings.json", b"{}")
    side.write(home / "brain" / SESSION / "logs/transcript.jsonl", b"{}\n")
    query = "SELECT count(*) FROM steps"
    name = f"conversations/{SESSION}.db.gz"
    with contextlib.closing(sqlite3.connect(source)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, data BLOB)")
        writer.execute("INSERT INTO steps VALUES (0, 'x')")
        writer.commit()
        assert source.with_name(source.name + "-wal").stat().st_size
        assert side.run("sync") == 0
        found = entries(side, "harnesses/antigravity/")
        assert found.keys() == {name, f"brain/{SESSION}/logs/transcript.jsonl.gz"}
        assert rows(found[name], query, tmp_path) == [(1,)]

        # An unchanged database is not read again.
        for function in ("mirror_database_local", "mirror_database_remote"):
            monkeypatch.setattr(side.archive, function, None)
        assert side.run("sync") == 0
        monkeypatch.undo()
        monkeypatch.setattr(side.archive.socket, "gethostname", lambda: "box")

        # The new row is only in the log, so the database file is the same.
        before = source.stat().st_mtime_ns
        wal = source.with_name(source.name + "-wal")
        written = wal.stat().st_mtime_ns
        writer.execute("INSERT INTO steps VALUES (1, 'y')")
        writer.commit()
        later(wal, written)
        assert source.stat().st_mtime_ns == before
        assert side.run("sync") == 0
        found = entries(side, "harnesses/antigravity/")
        assert rows(found[name], query, tmp_path) == [(2,)]

        written = wal.stat().st_mtime_ns
        writer.execute("DELETE FROM steps WHERE idx = 1")
        writer.commit()
        later(wal, written)
        assert side.run("sync") == 0
    found = entries(side, "harnesses/antigravity/conversations/")
    assert len(found) == 2  # the copy with the lost row stays
    assert len(side.archive._walk_mirror_artifacts(side.host)) == 1


# --- Readers


def test_session_readers_ignore_the_new_files(box, monkeypatch):  # noqa: F811
    box.settings["harnesses"]["antigravity"] = {
        "root": str(box.home / ".gemini/antigravity-cli/conversations")
    }
    box.write(box.claude / "p" / f"{SID}2.jsonl", log({"n": 1}))
    box.write(box.home / ".claude/history.jsonl", log({"prompt": 1}))
    box.write(box.home / ".codex/history.jsonl", log({"prompt": 1}))
    box.write(
        box.home / ".codex/archived_sessions" / f"{Path(ROLLOUT).name}1.jsonl",
        log({"n": 1}),
    )
    box.write(box.copilot / SESSION / "events.jsonl", log({"n": 1}))
    box.write(box.copilot / SESSION / "files/deep/events.jsonl", log({"n": 1}))
    box.write(box.copilot / f"{SID}3" / "files/other.jsonl", log({"n": 1}))
    make_db(box.home / ".copilot/session-store.db", copilot_store(["a"]))
    conversation = box.home / ".gemini/antigravity-cli/conversations/a.db"
    make_db(conversation, ["CREATE TABLE steps (idx INTEGER PRIMARY KEY)"])
    box.write(box.home / ".gemini/antigravity-cli/brain/a/t.jsonl", log({"n": 1}))
    assert box.run("sync") == 0
    assert len(box.archived()) == 10

    monkeypatch.syspath_prepend(str(REPO / "lib"))
    import session_archive_layout as layout

    claude = [entry[2] for entry in layout.iter_legacy_claude_jsonl_files(box.root)]
    assert claude == [f"{SID}2"]
    assert len(list(layout.iter_harness_jsonl_files(box.root, "codex"))) == 1
    copilot = layout.iter_harness_jsonl_files(box.root, "copilot", recursive=False)
    assert [entry[2] for entry in copilot] == [SESSION]
    assert list(layout.iter_opencode_snapshots(box.root)) == []

    monkeypatch.syspath_prepend(str(REPO / "aiusage/lib"))
    monkeypatch.delitem(sys.modules, "archive_source", raising=False)
    import archive_source
    from collections import Counter

    counts = {
        tool: len(archive_source.list_files(box.root, tool, Counter()))
        for tool in archive_source.SESSION_FOLDERS
    }
    assert counts == {
        "claude": 1,
        "codex": 1,
        "copilot": 1,
        "opencode": 0,
        "pi": 0,
        "pi-codex": 0,
    }


def test_existing_entries_are_not_touched(box):  # noqa: F811
    old = box.root / "hosts/box/harnesses/copilot/sessions/s/events.jsonl.gz"
    old.parent.mkdir(parents=True)
    old.write_bytes(gzip.compress(log({"n": 1})))
    before = (old.read_bytes(), old.stat().st_mtime_ns)
    box.write(box.home / ".copilot/session-state" / SESSION / "plan.md", b"x\n")
    assert box.run("sync") == 0
    assert (old.read_bytes(), old.stat().st_mtime_ns) == before
