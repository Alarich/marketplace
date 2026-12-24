import json
import os

import pytest

from test_aiusage_accounting import load_aiusage


def request(name, second, tokens, **extra):
    return {
        "type": "assistant",
        "uuid": f"uuid-{name}",
        "requestId": f"request-{name}",
        "timestamp": f"2026-03-04T00:00:0{second}Z",
        "message": {
            "id": f"message-{name}",
            "model": "claude-test",
            "usage": {"input_tokens": tokens},
        },
        **extra,
    }


def test_clean_refresh_keeps_requests_a_shortened_transcript_lost(tmp_path, capsys):
    aiusage = load_aiusage()
    root = tmp_path / "projects"
    project = root / "example"
    project.mkdir(parents=True)
    conn = aiusage.open_db(tmp_path / "usage.db")

    def refresh(*records):
        (project / "synthetic-session.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in records)
        )
        aiusage.ingest_claude_session(conn, root, "synthetic-session", {})
        assert not capsys.readouterr().err
        return dict(conn.execute("SELECT request_id, input_tokens FROM request_usage"))

    first, second, third = (request(str(n), n, n) for n in (1, 2, 3))
    stored = {"request-1": 1, "request-2": 2, "request-3": 3}
    assert refresh(first, second, third) == stored
    assert refresh(third) == stored
    assert refresh(first) == stored
    assert refresh(first, third) == stored
    # A complete refresh still replaces the requests it reads.
    assert refresh(request("1", 1, 9)) == {**stored, "request-1": 9}


@pytest.mark.parametrize(
    "damaged", [("request",), ("message",), ("request", "message")]
)
def test_clean_refresh_replaces_a_request_stored_under_damaged_ids(tmp_path, damaged):
    aiusage = load_aiusage()
    root = tmp_path / "projects"
    project = root / "example"
    project.mkdir(parents=True)
    conn = aiusage.open_db(tmp_path / "usage.db")

    def refresh(*records):
        (project / "synthetic-session.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in records)
        )
        aiusage.ingest_claude_session(conn, root, "synthetic-session", {})
        return conn.execute(
            "SELECT request_id, message_id, input_tokens FROM request_usage "
            "ORDER BY input_tokens"
        ).fetchall()

    healthy = request("1", 1, 5)
    broken = request("1", 1, 5)
    if "request" in damaged:
        broken["requestId"] = []
    if "message" in damaged:
        broken["message"]["id"] = []
    other = request("2", 2, 7)
    kept = ("request-2", "message-2", 7)
    assert len(refresh(broken, other)) == 2
    assert refresh(healthy, other) == [("request-1", "message-1", 5), kept]


def test_partial_refresh_completes_a_partly_recovered_request(tmp_path):
    aiusage = load_aiusage()
    root = tmp_path / "projects"
    subagents = root / "example" / "synthetic-session" / "subagents"
    subagents.mkdir(parents=True)
    meta = subagents / "agent-a.meta.json"
    meta.write_text(json.dumps({"description": "Synthetic helper"}))
    pricing = {"claude-test": {"input_cost_per_token": 1.0}}
    conn = aiusage.open_db(tmp_path / "usage.db")

    def refresh(**usage):
        record = {
            "type": "assistant",
            "requestId": "request-1",
            "timestamp": "2026-03-04T00:00:00Z",
            "message": {"id": "message-1", "model": "claude-test", "usage": usage},
        }
        (subagents / "agent-a.jsonl").write_text("{bad-json\n" + json.dumps(record))
        aiusage.ingest_claude_session(conn, root, "synthetic-session", pricing)
        return conn.execute(
            "SELECT input_tokens, output_tokens, cache_create_5m_tokens, "
            "cache_create_1h_tokens, cost_usd, description FROM request_usage"
        ).fetchall()

    helper = "Synthetic helper"
    assert refresh(input_tokens=2**63, output_tokens=7) == [(0, 7, 0, 0, 0, helper)]
    # A damaged metadata file must not blank what the ledger already knows.
    meta.write_text("{bad-json")
    assert refresh(input_tokens=3, output_tokens=7) == [(3, 7, 0, 0, 3, helper)]
    # A reading that lost any counter cannot replace a fuller one.
    assert refresh(input_tokens=9, output_tokens=6) == [(3, 7, 0, 0, 3, helper)]
    writes = {"input_tokens": 3, "output_tokens": 7, "cache_creation_input_tokens": 10}
    assert refresh(**writes) == [(3, 7, 10, 0, 13, helper)]
    # The 1-hour share moves tokens between the two cache-write columns.
    split = {**writes, "cache_creation": {"ephemeral_1h_input_tokens": 4}}
    assert refresh(**split) == [(3, 7, 6, 4, 17, helper)]


def test_partial_refresh_cannot_overwrite_a_different_request_without_ids(tmp_path):
    aiusage = load_aiusage()
    project = tmp_path / "projects" / "example"
    project.mkdir(parents=True)
    conn = aiusage.open_db(tmp_path / "usage.db")

    def refresh(*lines):
        (project / "synthetic-session.jsonl").write_text("\n".join(lines))
        aiusage.ingest_claude_session(conn, project.parent, "synthetic-session", {})
        return conn.execute(
            "SELECT started_at, input_tokens FROM request_usage WHERE message_id='0'"
        ).fetchall()

    def anonymous(second, tokens):
        record = request("1", second, tokens, uuid=None, requestId=None)
        del record["message"]["id"]
        return json.dumps(record)

    first = [("2026-03-04T00:00:01Z", 3)]
    assert refresh(anonymous(1, 3), anonymous(2, 8)) == first
    # Losing the first line moves the second request to the first position.
    assert refresh("{bad-json", anonymous(2, 8)) == first


def test_session_ledger_retains_requests_from_damaged_transcripts(tmp_path, capsys):
    aiusage = load_aiusage()
    root = tmp_path / "projects"
    project = root / "synthetic-project"
    subagents = project / "synthetic-session" / "subagents"
    subagents.mkdir(parents=True)
    main = project / "synthetic-session.jsonl"
    record = {
        "type": "assistant",
        "requestId": "request-1",
        "requestRef": {},
        "timestamp": "0001-01-01T00:00:00+01:00",
        "message": {"id": "message-1", "model": "claude-test", "content": 23},
    }
    corrected = {**record, "timestamp": "2026-03-04T00:00:00Z"}
    corrected["message"] = {
        **record["message"],
        "usage": {"input_tokens": 2**63, "output_tokens": 7},
    }
    following = {**corrected, "requestId": "request-2"}
    following["message"] = {
        "id": "message-2",
        "model": "claude-test",
        "usage": {"input_tokens": 11},
    }
    main.write_bytes(
        b"\xff\n[]\n"
        + b"[" * 10000
        + b"]" * 10000
        + b"\n"
        + b"".join(
            json.dumps(item).encode() + b"\n" for item in (record, corrected, following)
        )
    )
    os.mkfifo(subagents / "agent-special.jsonl")
    os.mkfifo(subagents / "agent-healthy.meta.json")
    (subagents / "agent-healthy.jsonl").write_text(
        json.dumps({**following, "requestId": "request-healthy"}), encoding="utf-8"
    )
    (subagents / "agent-bad-meta.jsonl").write_text(
        json.dumps({**following, "requestId": "request-bad-meta"}), encoding="utf-8"
    )
    (subagents / "agent-bad-meta.meta.json").write_text(
        json.dumps({"toolUseId": {}, "description": [], "model": "\ud800"}),
        encoding="utf-8",
    )

    with aiusage.open_db(tmp_path / "aiusage.db") as conn:
        assert aiusage.ingest_claude_session(conn, root, "synthetic-session", {}) == 4
        rows = aiusage.query_session_requests(conn, "synthetic-session")

    requests = {(row["agent_id"], row["request_id"]): row for row in rows}
    first = requests["main", "request-1"]
    assert first["started_at"] == "2026-03-04T00:00:00Z"
    assert first["input_tokens"] == 0
    assert first["output_tokens"] == 7
    assert requests["main", "request-2"]["input_tokens"] == 11
    assert requests["healthy", "request-healthy"]["input_tokens"] == 11
    assert requests["bad-meta", "request-bad-meta"]["requested_model"] is None
    warning = capsys.readouterr().err
    assert "partial session ledger" in warning
    assert "2 malformed JSON records" in warning
    assert "2 non-regular session files" in warning
    assert "1 invalid token counts" in warning


@pytest.mark.parametrize("order", [(1, 90), (90, 1)])
def test_ledger_stores_the_most_complete_copy_of_a_request(tmp_path, order):
    aiusage = load_aiusage()
    project = tmp_path / "projects" / "example"
    project.mkdir(parents=True)
    (project / "synthetic-session.jsonl").write_text(
        "".join(json.dumps(request("1", 1, tokens)) + "\n" for tokens in order)
    )
    conn = aiusage.open_db(tmp_path / "usage.db")
    aiusage.ingest_claude_session(conn, project.parent, "synthetic-session", {})
    assert conn.execute("SELECT input_tokens FROM request_usage").fetchall() == [(90,)]


def write_fork(root, parent, child):
    """A parent with a forked helper whose transcript starts with a copy."""
    folder = root / "example" / "synthetic-session" / "subagents"
    folder.mkdir(parents=True, exist_ok=True)
    call = {"type": "tool_use", "id": "spawn", "name": "Agent"}
    parent["message"]["content"] = child["message"]["content"] = [call]
    (root / "example" / "synthetic-session.jsonl").write_text(json.dumps(parent) + "\n")
    own = json.dumps(request("own", 5, 3))
    (folder / "agent-a.jsonl").write_text(json.dumps(child) + "\n" + own + "\n")
    (folder / "agent-a.meta.json").write_text(json.dumps({"toolUseId": "spawn"}))


def ledger(conn):
    return conn.execute(
        "SELECT agent_id, parent_agent_id, request_id, input_tokens "
        "FROM request_usage ORDER BY agent_id DESC, request_id"
    ).fetchall()


@pytest.mark.parametrize("copy_tokens", [1, 7, 9])
def test_ledger_counts_a_request_copied_into_a_fork_once(tmp_path, copy_tokens):
    aiusage = load_aiusage()
    root = tmp_path / "projects"
    write_fork(root, request("1", 1, 7), request("1", 1, copy_tokens))
    conn = aiusage.open_db(tmp_path / "usage.db")
    aiusage.ingest_claude_session(conn, root, "synthetic-session", {})
    assert ledger(conn) == [
        ("main", None, "request-1", max(7, copy_tokens)),
        ("a", "main", "request-own", 3),
    ]


def test_refresh_removes_stored_copies_only_when_covered(tmp_path):
    aiusage = load_aiusage()
    root = tmp_path / "projects"
    write_fork(root, request("1", 1, 7), request("1", 1, 7))
    conn = aiusage.open_db(tmp_path / "usage.db")
    aiusage.ingest_claude_session(conn, root, "synthetic-session", {})
    clean = ledger(conn)

    def store_copy(request_id, tokens):
        conn.execute(
            "INSERT INTO request_usage (session_id, agent_id, request_id, message_id, "
            "model, input_tokens) VALUES ('synthetic-session', 'a', ?, ?, 'm', ?)",
            (f"request-{request_id}", f"message-{request_id}", tokens),
        )

    store_copy("1", 7)
    store_copy("gone", 5)
    aiusage.ingest_claude_session(conn, root, "synthetic-session", {})
    kept = ("a", None, "request-gone", 5)
    assert ledger(conn) == [clean[0], kept, clean[1]]

    store_copy("1", 8)
    aiusage.ingest_claude_session(conn, root, "synthetic-session", {})
    assert ("a", None, "request-1", 8) in ledger(conn)


def test_partial_refresh_does_not_store_a_copy_again(tmp_path, capsys):
    aiusage = load_aiusage()
    root = tmp_path / "projects"
    write_fork(root, request("1", 1, 7), request("1", 1, 9))
    conn = aiusage.open_db(tmp_path / "usage.db")
    aiusage.ingest_claude_session(conn, root, "synthetic-session", {})
    clean = ledger(conn)
    (root / "example" / "synthetic-session.jsonl").write_text("{damaged\n")
    aiusage.ingest_claude_session(conn, root, "synthetic-session", {})
    assert "partial session ledger" in capsys.readouterr().err
    assert ledger(conn) == clean


@pytest.mark.parametrize("known", ["metadata", "call", "neither"])
def test_ledger_includes_workflow_agents(tmp_path, capsys, known):
    aiusage = load_aiusage()
    root = tmp_path / "projects"
    session = root / "example" / "synthetic-session"
    run = session / "subagents" / "workflows" / "wf_1"
    run.mkdir(parents=True)
    result = {"runId": "wf_1", "workflowName": "sweep"}
    records = [request("1", 1, 7)]
    if known != "neither":
        records.append({"type": "user", "message": {}, "toolUseResult": result})
    session.with_suffix(".jsonl").write_text(
        "".join(json.dumps(record) + "\n" for record in records)
    )
    # The first request is a copy of the main session's.
    (run / "agent-w.jsonl").write_text(
        "".join(json.dumps(request(*r)) + "\n" for r in (("1", 1, 7), ("2", 2, 3)))
    )
    (run / "journal.jsonl").write_text(json.dumps({"type": "started"}) + "\n")
    if known == "metadata":
        meta = {"description": "Check one file", "agentType": "reviewer"}
        (run / "agent-w.meta.json").write_text(json.dumps(meta))
    conn = aiusage.open_db(tmp_path / "usage.db")
    for _ in range(2):
        aiusage.ingest_claude_session(conn, root, "synthetic-session", {})
    assert not capsys.readouterr().err
    rows = conn.execute(
        "SELECT agent_id, parent_agent_id, description, agent_type, input_tokens "
        "FROM request_usage ORDER BY input_tokens DESC"
    ).fetchall()
    expected = {
        "metadata": ("main", "Check one file", "reviewer"),
        "call": ("main", "sweep", "workflow"),
        "neither": (None, None, "workflow"),
    }
    assert rows == [
        ("main", None, "main session", "main", 7),
        ("w", *expected[known], 3),
    ]
