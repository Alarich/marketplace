"""Usage that only the session-archive mirror still has."""

from __future__ import annotations

import gzip
import json
import os
import socket
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from test_aiusage_accounting import AIUSAGE_BIN, load_aiusage, seeded_prices  # noqa: F401

TODAY = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
LOCAL = socket.gethostname()
LIVE = {
    "claude": ".claude/projects",
    "codex": ".codex/sessions",
    "copilot": ".copilot/session-state",
    "pi": ".pi/agent/sessions",
    "pi-codex": ".pi/agent/sessions",
}
MIRROR = {
    "claude": "projects",
    "codex": "harnesses/codex/sessions",
    "copilot": "harnesses/copilot/sessions",
    "pi": "harnesses/pi/sessions",
    "pi-codex": "harnesses/pi/sessions",
    "opencode": "harnesses/opencode/latest",
}


def day(days_ago: int) -> str:
    return (TODAY - timedelta(days=days_ago)).date().isoformat()


def stamp(days_ago: int, minute: int = 0) -> str:
    moment = TODAY - timedelta(days=days_ago) + timedelta(minutes=minute)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def claude(request: str, tokens: int, days_ago: int, **extra) -> dict:
    return {
        "type": "assistant",
        "requestId": request,
        "uuid": request,
        "timestamp": stamp(days_ago),
        "message": {
            "id": f"msg-{request}",
            "model": "claude-test",
            "usage": {"input_tokens": tokens, "output_tokens": 1},
            "content": [{"type": "tool_use", "id": f"tool-{request}", "name": "Bash"}],
        },
        **extra,
    }


def session(tool: str, tokens: int, days_ago: int) -> tuple[str, list[dict]]:
    """One session's path and records, with one request of `tokens` input tokens."""
    when = stamp(days_ago)
    if tool == "claude":
        return "project/s1.jsonl", [claude("r1", tokens, days_ago)]
    if tool == "codex":
        usage = {"input_tokens": tokens, "output_tokens": 1}
        folder = day(days_ago).replace("-", "/")
        return f"{folder}/rollout-s1.jsonl", [
            {"type": "turn_context", "payload": {"model": "gpt-5"}},
            {
                "type": "event_msg",
                "timestamp": when,
                "payload": {
                    "type": "token_count",
                    "info": {"last_token_usage": usage, "total_token_usage": usage},
                },
            },
        ]
    if tool == "copilot":
        return "s1/events.jsonl", [
            {
                "type": "session.start",
                "id": "e0",
                "timestamp": when,
                "data": {"selectedModel": "gpt-5"},
            },
            {"type": "user.message", "id": "e1", "timestamp": when, "data": {}},
            {
                "type": "session.usage_record",
                "id": "e2",
                "timestamp": when,
                "data": {
                    "usage": {
                        "model": "gpt-5",
                        "inputTokens": tokens,
                        "outputTokens": 1,
                    }
                },
            },
        ]
    provider = "openai" if tool == "pi" else "openai-codex"
    return "project/s1.jsonl", [
        {"type": "session", "id": "s1", "timestamp": when},
        {
            "type": "message",
            "id": "m1",
            "timestamp": when,
            "message": {
                "role": "assistant",
                "provider": provider,
                "model": "gpt-5",
                "usage": {"input": tokens, "output": 1},
            },
        },
    ]


def opencode_db(path, messages) -> bytes:
    path.unlink(missing_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE message (id TEXT, time_created INTEGER, data TEXT)")
        for name, tokens, days_ago, seconds in messages:
            created = int((TODAY - timedelta(days=days_ago)).timestamp() * 1000)
            data = {
                "role": "assistant",
                "providerID": "openai",
                "modelID": "gpt-5",
                "tokens": {"input": tokens, "output": 1},
                "time": {"created": created},
            }
            if seconds is not None:
                data["time"]["completed"] = created + seconds
            conn.execute(
                "INSERT INTO message VALUES (?, ?, ?)",
                (name, created, json.dumps(data)),
            )
    conn.close()
    return path.read_bytes()


class Machine:
    """A home with live logs, a session archive and a usage database."""

    def __init__(self, tmp_path, homes):
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.tmp = tmp_path
        self.config_home = homes["AI_DEV_TOOLS_CONFIG_HOME"]
        self.archive = homes["AI_DEV_TOOLS_DATA_HOME"] / "session-archive"
        self.db = tmp_path / "usage.db"
        self.bin = tmp_path / "bin"

    def live(self, tool, relative, records):
        path = self.home / LIVE[tool] / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        return path

    def archived(self, host, tool, relative, records, days_ago=0):
        content = records
        if not isinstance(records, bytes):
            content = "".join(json.dumps(r) + "\n" for r in records).encode()
        path = self.archive / "hosts" / host / MIRROR[tool] / f"{relative}.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(content))
        written = (TODAY - timedelta(days=days_ago)).timestamp()
        (path.parent / f"{path.name}.size").write_text(f"{len(content)}\n")
        (path.parent / f"{path.name}.source-mtime").write_text(
            f"{int(written * 1e9)}\n"
        )
        return path

    def stored(self, host, tool, tokens, days_ago, model="claude-test"):
        aiusage = load_aiusage()
        conn = aiusage.open_db(self.db)
        aiusage.upsert_daily_row(
            conn,
            day(days_ago),
            host,
            tool,
            "",
            model,
            {"input_tokens": tokens, "output_tokens": 1},
            1.0,
            "{}",
            "2026-01-01T00:00:00Z",
            day(0),
        )
        conn.commit()
        conn.close()

    def sync(self, *args, days=60, expect=0):
        env = {
            **os.environ,
            "HOME": str(self.home),
            "TZ": "UTC",
            "PATH": f"{self.bin}:{os.environ['PATH']}",
        }
        env.pop("COPILOT_HOME", None)
        result = subprocess.run(
            [sys.executable, str(AIUSAGE_BIN), "sync", "--days", str(days)]
            + ["--db", str(self.db), *args],
            env=env,
            text=True,
            capture_output=True,
        )
        assert result.returncode == expect, result.stderr
        return result.stdout if "--preview" in args and result.stdout else result.stderr

    def query(self, sql):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def rows(self):
        return self.query(
            "SELECT host, tool, date, input_tokens FROM daily_usage "
            "WHERE input_tokens > 0 ORDER BY 1, 2, 3"
        )

    def snapshot(self):
        tables = ("daily_usage", "daily_usage_shape", "archive_files")
        return [self.query(f"SELECT * FROM {t} ORDER BY 1, 2, 3, 4, 5") for t in tables]


@pytest.fixture
def machine(tmp_path, isolated_storage_homes):
    return Machine(tmp_path, isolated_storage_homes)


@pytest.mark.parametrize("tool", ["claude", "codex", "copilot", "pi", "pi-codex"])
def test_an_empty_database_gets_archived_usage(machine, tool):
    relative, records = session(tool, 2000, 40)
    machine.archived("old-host", tool, relative, records, 40)
    assert f"reading the session archive for {tool}: 1 files" in machine.sync()
    assert machine.rows() == [("old-host", tool, day(40), 2000)]
    assert machine.query("SELECT cost_usd > 0 FROM daily_usage") == [
        (int(tool != "claude"),)
    ]
    turns = "SELECT assistant_turns FROM daily_usage_shape"
    assert machine.query(turns) == [(1,)]


def test_opencode_snapshots_count_each_message_once(machine):
    snapshot = machine.tmp / "snapshot.db"
    # The kept snapshot has a deleted message and an unfinished copy of another.
    latest = [("a", 500, 20, 7), ("copy-of-a", 500, 20, 7), ("b", 900, 19, 8)]
    kept = [("deleted", 70, 21, 5), ("b", 3, 19, None)]
    machine.archived(
        "old-host", "opencode", "opencode.db", opencode_db(snapshot, latest), 1
    )
    machine.archived(
        "old-host",
        "opencode",
        "opencode-kept-0123456789abcdef.db",
        opencode_db(snapshot, kept),
        1,
    )
    machine.sync()
    assert machine.rows() == [
        ("old-host", "opencode", day(21), 70),
        ("old-host", "opencode", day(20), 500),
        ("old-host", "opencode", day(19), 900),
    ]


def test_live_and_archived_copies_count_once(machine):
    kept, pruned = claude("r1", 100, 30), claude("r2", 40, 30)
    later = claude("r3", 7, 2)
    slug = load_aiusage().archive_source.host_slug(LOCAL)
    # The live session has grown since it was archived.
    machine.live("claude", "project/kept.jsonl", [kept, later])
    machine.archived(slug, "claude", "project/kept.jsonl", [kept], 30)
    path = machine.archived(slug, "claude", "project/pruned.jsonl", [pruned], 30)
    path.with_name(f"{path.name}.pruned").write_text("")
    machine.sync()
    # Pruned usage joins the row that the live log started.
    assert machine.rows() == [
        (LOCAL, "claude", day(30), 140),
        (LOCAL, "claude", day(2), 7),
    ]
    assert machine.query(
        "SELECT date, sessions, assistant_turns, tool_uses, bash_calls "
        "FROM daily_usage_shape ORDER BY date"
    ) == [(day(30), 2, 2, 2, 2), (day(2), 1, 1, 1, 1)]


@pytest.mark.parametrize("live", [False, True])
def test_a_session_under_two_hosts_counts_once(machine, live):
    records = [claude("r1", 100, 30), claude("r2", 40, 29)]
    machine.archived("workstation", "claude", "project/s1.jsonl", records, 29)
    # A desktop app's copy of an SSH session, with one request of its own.
    own = claude("r3", 5, 29)
    machine.archived("desktop", "claude", "ssh-1/s1.jsonl", [*records[:1], own], 29)
    if live:
        machine.live("claude", "project/s1.jsonl", records)
    machine.sync()
    assert machine.rows() == sorted(
        [
            ("desktop", "claude", day(29), 5),
            (LOCAL if live else "workstation", "claude", day(30), 100),
            (LOCAL if live else "workstation", "claude", day(29), 40),
        ]
    )


def test_a_longer_copy_of_a_response_wins(machine):
    placeholder = claude("r1", 10, 30)
    machine.archived("a-host", "claude", "project/s1.jsonl", [placeholder], 30)
    machine.archived("b-host", "claude", "p/s1.jsonl", [claude("r1", 90, 30)], 30)
    machine.sync()
    assert machine.rows() == [("a-host", "claude", day(30), 90)]


def test_a_second_sync_changes_nothing_and_skips_the_archive(machine):
    machine.live("claude", "project/now.jsonl", [claude("r0", 3, 5)])
    for tool in LIVE:
        relative, records = session(tool, 2000, 40)
        machine.archived("old-host", tool, relative, records, 40)
    machine.sync()
    before = machine.snapshot()
    assert "reading the session archive" not in machine.sync()
    assert machine.snapshot() == before
    # A longer window can hold files that the first one left out.
    assert "reading the session archive" in machine.sync(days=80)
    assert machine.snapshot()[0] == before[0]


def test_new_archived_files_are_picked_up(machine):
    machine.archived("old-host", "claude", "p/a.jsonl", [claude("r1", 100, 30)], 30)
    machine.sync()
    machine.archived("old-host", "claude", "p/b.jsonl", [claude("r2", 11, 30)], 30)
    machine.archived("new-host", "claude", "p/c.jsonl", [claude("r3", 5, 30)], 30)
    machine.sync()
    assert machine.rows() == [
        ("new-host", "claude", day(30), 5),
        ("old-host", "claude", day(30), 111),
    ]


def test_a_stored_host_with_another_spelling_is_not_added_again(machine):
    records = [claude("r1", 100, 30), claude("r2", 40, 20)]
    machine.archived("foo-bar", "claude", "p/a.jsonl", records, 20)
    machine.stored("Foo bar", "claude", 100, 30)
    machine.sync()
    assert machine.rows() == [
        ("Foo bar", "claude", day(30), 100),
        ("Foo bar", "claude", day(20), 40),
    ]


@pytest.mark.parametrize("tokens", [100, 130])
def test_usage_that_another_stored_host_may_count_is_left_out(machine, tokens):
    machine.archived("foo-bar", "claude", "p/a.jsonl", [claude("r1", 100, 30)], 30)
    machine.stored("renamed laptop", "claude", tokens, 30)
    machine.stored("renamed laptop", "claude", 9, 25)
    log = machine.sync()
    # An equal total is the same usage. Any other total leaves it open.
    unclear = "101 tokens on 1 days were not added, because the rows stored for renamed"
    assert (unclear in log) is (tokens != 100)
    assert machine.rows() == [
        ("renamed laptop", "claude", day(30), tokens),
        ("renamed laptop", "claude", day(25), 9),
    ]


def test_stored_history_is_never_lowered(machine):
    machine.archived("foo-bar", "claude", "p/a.jsonl", [claude("r1", 100, 30)], 30)
    machine.stored("foo-bar", "claude", 500, 30)
    machine.sync()
    assert machine.rows() == [("foo-bar", "claude", day(30), 500)]


def test_a_request_stored_under_one_of_two_hosts_is_not_repeated(machine):
    shared = claude("r1", 100, 30)
    # Both hosts have more in the archive than in the database, so neither row
    # shows whether it counts the shared request.
    for host in ("a-host", "b-host"):
        own = [claude(f"{host}-{i}", 10, 30) for i in range(2)]
        machine.archived(host, "claude", f"{host}/s.jsonl", [shared, *own], 30)
        machine.stored(host, "claude", 15 if host == "a-host" else 110, 30)
    machine.sync()
    total = sum(row[3] for row in machine.rows())
    assert 125 <= total <= 140


def test_days_of_a_host_in_another_time_zone_are_not_raised(machine):
    # The host filed 30 of day 20's tokens under the day before.
    records = [claude("r1", 100, 21), claude("r2", 30, 20), claude("r3", 50, 20)]
    machine.archived("foo-bar", "claude", "p/a.jsonl", records, 20)
    machine.stored("foo-bar", "claude", 131, 21)
    machine.stored("foo-bar", "claude", 50, 20)
    machine.sync()
    assert [row[3] for row in machine.rows()] == [131, 50]


def test_a_damaged_archived_file_is_reported_once(machine):
    machine.live("claude", "project/live.jsonl", [claude("r1", 100, 3)])
    machine.archived("old-host", "claude", "p/good.jsonl", [claude("r2", 40, 30)], 30)
    path = machine.archived(
        "old-host", "claude", "p/bad.jsonl", [claude("r3", 5, 30)] * 500, 30
    )
    path.write_bytes(path.read_bytes()[:-30])
    log = machine.sync(expect=1)
    assert "session archive, claude: damaged archived files=1" in log
    rows = machine.rows()
    assert (LOCAL, "claude", day(3), 100) in rows
    assert next(row[3] for row in rows if row[0] == "old-host") >= 40
    assert "damaged" not in machine.sync()
    assert machine.rows() == rows


def test_reingest_keeps_pruned_usage(machine):
    slug = load_aiusage().archive_source.host_slug(LOCAL)
    old, new = claude("r1", 100, 30), claude("r2", 40, 30)
    live = machine.live("claude", "project/a.jsonl", [old])
    machine.live("claude", "project/b.jsonl", [new])
    machine.archived(slug, "claude", "project/a.jsonl", [old], 30)
    machine.sync()
    live.unlink()
    # A host without an archive makes the day unclear, but not what it had.
    machine.stored("renamed laptop", "claude", 9, 30)
    machine.sync("--reingest")
    # The name of this machine decides the order.
    assert set(machine.rows()) == {
        (LOCAL, "claude", day(30), 140),
        ("renamed laptop", "claude", day(30), 9),
    }


def test_reingest_keeps_higher_rows_when_the_archive_is_unreadable(machine):
    slug = load_aiusage().archive_source.host_slug(LOCAL)
    old, new = claude("r1", 100, 30), claude("r2", 40, 30)
    live = machine.live("claude", "project/a.jsonl", [old])
    machine.live("claude", "project/b.jsonl", [new, claude("r3", 7, 2)])
    path = machine.archived(slug, "claude", "project/a.jsonl", [old], 30)
    machine.sync()
    before = machine.snapshot()[:2]
    live.unlink()
    path.write_bytes(path.read_bytes()[:-20])
    assert "claude: kept 1 higher stored rows" in machine.sync("--reingest", expect=1)
    assert machine.rows() == [
        (LOCAL, "claude", day(30), 140),
        (LOCAL, "claude", day(2), 7),
    ]
    # The row comes back whole, with its counters.
    assert [table[0] for table in machine.snapshot()[:2]] == [t[0] for t in before]


def test_the_archive_is_compared_again_when_a_host_is_back(machine):
    copied, pruned = claude("r1", 100, 30), claude("r2", 40, 30)
    machine.archived("laptop", "claude", "p/a.jsonl", [copied], 30)
    machine.archived("laptop", "claude", "p/b.jsonl", [pruned], 30)
    # The same session, archived under a name that nothing links to the laptop.
    machine.archived("other", "claude", "p/c.jsonl", [claude("r3", 7, 30)], 30)
    machine.bin.mkdir()
    ssh = machine.bin / "ssh"
    ssh.write_text("#!/bin/sh\nexit 255\n")
    ssh.chmod(0o755)
    config = machine.tmp / "config.json"
    config.write_text(json.dumps({"hosts": [{"name": "Laptop", "ssh": "ssh laptop"}]}))
    options = ("--config", str(config), "--tool", "claude")
    machine.sync(*options, expect=1)
    archived = [
        ("Laptop", "claude", day(30), 140),
        ("other", "claude", day(30), 7),
    ]
    assert machine.rows() == archived
    assert "reading the session archive" not in machine.sync(*options, expect=1)

    # Back online, with a log that the archive has under the other name too.
    remote = machine.tmp / "remote"
    machine.home, local = remote, machine.home
    new = claude("r4", 9, 20)
    machine.live("claude", "p/a.jsonl", [copied, new])
    machine.live("claude", "p/c.jsonl", [claude("r3", 7, 30)])
    machine.home = local
    ssh.write_text(
        "#!/bin/sh\n"
        '[ "$1" = -G ] && exit 1\n'
        "for last; do :; done\n"
        f'HOME={remote} exec sh -c "$last"\n'
    )
    log = machine.sync(*options)
    assert "reading the session archive" in log
    assert machine.rows() == sorted([*archived, ("Laptop", "claude", day(20), 9)])
    assert "reading the session archive" not in machine.sync(*options)


def test_usage_stored_under_two_hosts_is_reported(machine):
    records = [claude("r1", 100, 30)]
    for host in ("a-host", "b-host"):
        machine.archived(host, "claude", "p/a.jsonl", records, 30)
        machine.stored(host, "claude", 100, 30)
    log = machine.sync()
    assert "101 stored tokens count the same requests under more than one host" in log


def test_the_archive_is_optional_and_can_be_elsewhere(machine):
    machine.live("claude", "project/a.jsonl", [claude("r1", 100, 3)])
    assert "archive" not in machine.sync()
    machine.archive = machine.tmp / "mirror"
    machine.archived("old-host", "claude", "p/b.jsonl", [claude("r2", 40, 30)], 30)
    config = machine.config_home / "session-archive" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps({"sinks": [{"type": "local", "path": str(machine.archive)}]})
    )
    machine.sync()
    assert len(machine.rows()) == 2


def test_links_in_the_archive_are_not_followed(machine):
    path = machine.archived("host", "claude", "p/a.jsonl", [claude("r1", 1, 30)], 30)
    outside = machine.tmp / "outside.jsonl.gz"
    path.rename(outside)
    path.symlink_to(outside)
    machine.sync()
    assert machine.rows() == []


def test_a_compressed_live_log_is_the_original(machine, monkeypatch):
    source = load_aiusage().archive_source
    relative, records = session("codex", 2000, 40)
    machine.archived("host", "codex", relative, records, 40)
    (file,) = source.list_files(machine.archive, "codex", source.Counter())
    monkeypatch.setenv("HOME", str(machine.home))
    live = machine.home / LIVE["codex"] / f"{relative}.zst"
    live.parent.mkdir(parents=True)
    size = sum(len(json.dumps(r)) + 1 for r in records)
    # A frame header with an 8-byte content size.
    for stated, same in ((size, True), (size - 1, False)):
        live.write_bytes(
            source.zstd_stream.MAGIC + b"\xe0" + stated.to_bytes(8, "little")
        )
        assert file.has_live_original("codex") is same


def test_reading_the_archive_leaves_the_database_unlocked(machine, monkeypatch):
    aiusage = load_aiusage()
    machine.archived("laptop", "claude", "p/a.jsonl", [claude("r1", 100, 30)], 30)
    conn = aiusage.open_db(machine.tmp / "a.db")
    conn.execute(
        "INSERT INTO archive_files (tool, file, size, mtime_ns, since) "
        "VALUES ('claude', 'x', 1, 1, '20200101')"
    )
    conn.commit()
    locked = []

    def collect(*_args):
        locked.append(conn.in_transaction)
        return None, {}, ["stop"]

    monkeypatch.setattr(aiusage, "_missed_archive_read", lambda *_: True)
    monkeypatch.setattr(aiusage, "_collect_requests", collect)
    host = aiusage.HostCfg(name="laptop", ssh="ssh laptop", enabled=True)
    since = day(60).replace("-", "")
    aiusage._sync_archived_tool(
        conn,
        machine.archive,
        "claude",
        [host],
        [host],
        since,
        "20991231",
        dict,
        None,
        True,
    )
    assert locked == [False]


def test_reingest_preview_preserves_database_and_matches_apply(machine):
    slug = load_aiusage().archive_source.host_slug(LOCAL)
    repeated = claude("r1", 40, 30)
    machine.live("claude", "project/a.jsonl", [repeated])
    machine.archived(slug, "claude", "project/a.jsonl", [repeated], 30)
    machine.stored(LOCAL, "claude", 100, 30)
    original = machine.db.read_bytes()
    marker = load_aiusage()._lastsync_path_for_db(machine.db)

    def files():
        return {
            p: (p.stat().st_mtime_ns, p.stat().st_size)
            for p in machine.tmp.rglob("*")
            if p.is_file()
        }

    before = files()
    plan = json.loads(machine.sync("--reingest", "--preview"))
    assert plan["sync_status"] == 0
    assert machine.db.read_bytes() == original and files() == before
    assert not marker.exists()
    machine.sync("--reingest")
    assert machine.rows() == [(LOCAL, "claude", day(30), 40)]
    (row,) = plan["changes"]
    assert row["host"] == LOCAL and row["tool"] == "claude" and row["date"] == day(30)
    assert row["changed"] == 1
    assert row["token_delta"] == machine.rows()[0][-1] - 100
    assert (
        row["cost_delta_usd"]
        == machine.query("SELECT cost_usd FROM daily_usage")[0][0] - 1
    )
    assert row["unpriced"] == 1
    (again,) = json.loads(machine.sync("--reingest", "--preview"))["changes"]
    assert again["changed"] == again["added"] == again["removed"] == 0


def test_preview_rejects_unsafe_combinations(machine):
    assert "requires --reingest" in machine.sync("--preview", expect=2)
    assert "excludes --refresh-pricing" in machine.sync(
        "--preview", "--reingest", "--refresh-pricing", expect=2
    )
    assert "standalone" in machine.sync("--preview", "--reingest", expect=2)
    assert not machine.db.exists()


@pytest.mark.parametrize("missing", [False, True])
def test_reingest_preview_skips_pi_parent_history(machine, missing):
    path, records = session("pi", 10, 4)
    header, live = records
    header.update(parentSession={"id": "parent"}, timestamp=stamp(4, 1))
    live.update(timestamp=stamp(4, 2))
    _, older = session("pi", 1000, 4)
    parent = dict(older[1], id="parent-message")
    if not missing:
        parent_path = machine.live(
            "pi", "project/parent.jsonl", [dict(older[0], id="parent"), parent]
        )
        header["parentSession"] = str(parent_path)
    machine.live("pi", path, [header, parent, live])
    load_aiusage().open_db(machine.db).close()
    expected = 1 if missing else 0  # Ambiguous parent time is a partial scan.
    plan = json.loads(
        machine.sync("--preview", "--reingest", "--tool", "pi", expect=expected)
    )
    assert plan["sync_status"] == expected
    assert machine.rows() == []
    (change,) = plan["changes"]
    machine.sync("--reingest", "--tool", "pi", expect=expected)
    assert machine.rows() == [(LOCAL, "pi", day(4), 10 if missing else 1010)]
    assert change["token_delta"] == (11 if missing else 1012)
    assert change["added"] == 1


def test_preview_counts_replaced_models_without_net_token_change(machine):
    machine.stored("host", "claude", 100, 4)
    aiusage = load_aiusage()
    original = aiusage.open_snapshot(machine.db)
    proposed = sqlite3.connect(":memory:")
    try:
        original.backup(proposed)
        proposed.execute("UPDATE daily_usage SET model='different'")
        (change,) = aiusage._usage_changes(original, proposed, {})
        assert change["removed"] == change["added"] == 1
        assert (
            change["token_delta"] == change["cost_delta_usd"] == change["changed"] == 0
        )
    finally:
        original.close()
        proposed.close()


def test_preview_preserves_shape_only_changes_and_known_free_inputs(machine):
    machine.stored("host", "claude", 100, 4)
    aiusage = load_aiusage()
    original = aiusage.open_snapshot(machine.db)
    proposed = sqlite3.connect(":memory:")
    try:
        original.backup(proposed)
        proposed.execute("UPDATE daily_usage SET cost_usd=0, output_tokens=0")
        proposed.execute(
            """INSERT INTO daily_usage_shape
            (host,tool,model,date,assistant_turns,last_ingested_at)
            VALUES ('host','claude','shape-only',?,5,'today')""",
            (day(4),),
        )
        rates = {
            "claude-test": {"input_cost_per_token": 0, "output_cost_per_token": 0.001}
        }
        (change,) = aiusage._usage_changes(original, proposed, rates)
        assert change["added"] == change["changed"] == 1
        assert change["unpriced"] == 0
        (reverse,) = aiusage._usage_changes(proposed, original, rates)
        assert reverse["removed"] == 1
        (missing,) = aiusage._usage_changes(original, proposed, {})
        assert missing["unpriced"] == 1
        # An offline reingest skipped repricing. A cache entry by itself
        # cannot explain the zero cost of these 100 input tokens.
        rates["claude-test"]["input_cost_per_token"] = 0.001
        (unchanged,) = aiusage._usage_changes(proposed, proposed, rates)
        assert unchanged["unpriced"] == 1 and unchanged["changed"] == 0
    finally:
        original.close()
        proposed.close()


def test_preview_warns_about_missing_price_cache(machine, monkeypatch, capsys):
    aiusage = load_aiusage()
    aiusage.open_db(machine.db).close()
    monkeypatch.setattr(aiusage, "_read_pricing_cache", lambda: (None, None))
    config = aiusage.Config([], [], aiusage.PricingCfg())
    aiusage._preview_reingest(machine.db, config, "20260101", "20260101", None, True)
    result = capsys.readouterr()
    assert json.loads(result.out)["pricing"] == "unavailable"
    assert "cached prices unavailable" in result.err
