import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "session-analyzer" / "lib"))
import context_stats as stats  # noqa: E402
from test_failure_stats import Session  # noqa: E402
from test_session_analyzer_flow import (  # noqa: E402
    config_for,
    load_analyzer,
    run_analyzer,
    write_jsonl,
)

BODY = "a line of a file\n" * 20
WHERE = dict(host="h", harness="codex", session="s", day="2026-02-03", cwd=None)


class Reads(Session):
    """A session whose calls all work and return some text."""

    def read(self, command=None, text=BODY, file=None, tool="Bash", stream=None):
        key = object()
        self.log.start(
            key,
            host="h",
            harness=self.harness,
            session=self.name,
            day="2026-02-03",
            cwd=None,
            tool=tool,
            command=command,
            stream=stream,
            file=file,
        )
        self.log.finish(key, text=text)


def session(harness="codex"):
    log = load_analyzer().SessionLog()
    return Reads(log, harness=harness), log.context


@pytest.mark.parametrize(
    ("command", "names"),
    [
        ("cat /home/user/private/notes.md", ["notes.md"]),
        ("cd app && sed -n '1,40p' src/main.py | head", ["main.py"]),
        ("cat a.md b.md; rg -n word", ["a.md", "b.md"]),
        ("tail -n 20 log.txt 2>/dev/null", ["log.txt"]),
        ("cat a0123456789abcdefghijABCDEFGHIJ", ["(other)"]),
        ("sed -i s/a/b/ main.py", []),
        ("cat a.md > b.md", []),
        ("cat a.md && make", []),
        ("cat $FILE *.md", []),
        ("rg -n word src", []),
    ],
)
def test_files_that_a_command_reads(command, names):
    reads, context = session()
    for _ in range(stats.MANY_READS):
        reads.read(command)
    assert sorted(row.file for row in context.rows().reads) == names


def test_the_same_text_again_is_nothing_new():
    reads, context = session()
    reads.read("cat a.md")
    reads.read("nl a.md", text=BODY + "changed")
    reads.read("sed -n 1,99p a.md")  # another command, the same text
    reads.read("cat a.md", stream="subagent")  # another agent has not seen it
    reads.read("cat a.md", text="short")
    reads.read("cat a.md", text="short")
    context.compacted("s", before=1000, **WHERE)
    reads.read("cat a.md")
    reads.read(tool="Read", file="/x/a.md", text="File unchanged since last read.")
    (load,) = context.rows().loads
    assert (load.results, load.again, load.lost) == (8, 3, 1)


@pytest.mark.parametrize(
    ("harness", "one", "two"),
    [
        (
            "codex",
            'Script completed\nWall time 0.1 seconds\nOutput:\n\n{"chunk_id":"a1","wall_time_seconds":0.1,"output":"%s"}',
            'Script completed\nWall time 0.7 seconds\nOutput:\n\n{"chunk_id":"b2","wall_time_seconds":0.2,"output":"%s"}',
        ),
        (
            "copilot",
            "%s\n<shellId: 1 completed with exit code 0>",
            "%s\n<shellId: 2 completed with exit code 0>",
        ),
        ("claude-code", "%s", "%s\n\n<system-reminder>\nnote\n</system-reminder>"),
    ],
)
def test_what_a_harness_adds_to_a_file_does_not_count(harness, one, two):
    reads, context = session(harness)
    reads.read("cat a.md", text=one % BODY)
    reads.read("cat a.md", text=two % BODY)
    assert context.rows().loads[0].again == 1


def test_a_chain_goes_to_the_command_that_prints_most():
    reads, context = session()
    reads.read("git status", text="x" * 50)
    reads.read("git log", text="x" * 500)
    reads.read("git status && git log", text="x" * (stats.LARGE + 1))
    sizes = {row.name: row for row in context.rows().sizes}
    assert sizes["git log"].large == 1 and sizes["git log"].results == 2
    assert sizes["git status"].chars == 50


def test_the_size_after_a_compaction_comes_from_the_next_request():
    context = stats.ContextLog()
    context.shrunk_to("s", 5)
    context.compacted("s", before=1000, **WHERE)
    context.shrunk_to("s", 200)
    context.shrunk_to("s", 300)
    context.compacted("s", before=1000, **WHERE)
    context.shrunk_to("s", 2000)  # not a smaller context, so unknown
    context.compacted("s", before="x", after=True, seconds=2.0, **WHERE)
    found = [(row.before, row.after, row.seconds) for row in context.rows().compactions]
    assert found == [(1000, 200, None), (1000, None, None), (None, None, 2.0)]


def claude_rows():
    base = {"cwd": "/home/user/code/app", "sessionId": "thread"}
    rows = []
    for number in range(6):
        stamp = f"2026-02-03T12:{number:02d}"
        use = {"type": "tool_use", "id": f"u{number}", "name": "Read"}
        use["input"] = {"file_path": "/home/user/PRIVATE_DIR/notes.md"}
        text = "PRIVATE_TEXT " * 2000
        result = {"type": "tool_result", "tool_use_id": f"u{number}", "content": text}
        for second, kind, block in ((0, "assistant", use), (30, "user", result)):
            entry = {"type": kind, "timestamp": f"{stamp}:{second:02d}Z"}
            rows.append({**base, **entry, "message": {"content": [block]}})
    details = {"preTokens": 150_000, "postTokens": 12_000, "durationMs": 45_000}
    entry = {"type": "system", "subtype": "compact_boundary", "uuid": "c1"}
    entry["timestamp"] = "2026-02-03T12:04:45Z"
    rows.insert(-2, {**base, **entry, "compactMetadata": details})
    return rows


def pi_rows():
    return [
        {"type": "session", "id": "p", "timestamp": "2026-02-03T12:00:00Z", "cwd": "/home/user/code/app"},
        {"type": "compaction", "id": "c", "timestamp": "2026-02-03T12:01:00Z", "summary": "PRIVATE_SUMMARY", "tokensBefore": 90_000},
    ]  # fmt: skip


def codex_rows():
    def entry(second, kind, **payload):
        stamp = f"2026-02-03T12:00:{second:02d}Z"
        return {"timestamp": stamp, "type": kind, "payload": payload}

    def tokens(second, total):
        usage = {"input_tokens": total, "output_tokens": 0, "total_tokens": total}
        info = {"last_token_usage": usage, "total_token_usage": usage}
        return entry(second, "event_msg", type="token_count", info=info)

    return [
        entry(0, "session_meta", cwd="/home/user/code/app"),
        # History that came with the thread was not shortened here.
        entry(1, "compacted", message="PRIVATE_SUMMARY"),
        tokens(2, 200_000),
        entry(3, "compacted", message="PRIVATE_SUMMARY"),
        tokens(4, 30_000),
    ]


def copilot_rows():
    data = {
        "success": True,
        "summaryContent": "PRIVATE_SUMMARY",
        "preCompactionTokens": 110_000,
        "postCompactionTokens": 17_000,
        "attemptMetrics": {"durationMs": 90_000},
        "compactionTokensUsed": {"model": "m", "inputTokens": 1, "outputTokens": 1},
    }
    stamp = {"timestamp": "2026-02-03T12:00:00Z"}
    done = "session.compaction_complete"
    return [
        {**stamp, "id": "1", "type": "session.start", "data": {"context": {"cwd": "/home/user/code/app"}}},
        {**stamp, "id": "2", "type": done, "data": data},
        {**stamp, "id": "3", "type": done, "data": {"success": False}},
    ]  # fmt: skip


def test_context_report_from_an_archive(tmp_path):
    archive, data = tmp_path / "archive", tmp_path / "data"
    host = archive / "hosts/example"
    write_jsonl(host / "projects/-home-user-code-app/thread.jsonl", claude_rows())
    write_jsonl(host / "harnesses/pi/sessions/one/p.jsonl", pi_rows())
    write_jsonl(host / "harnesses/codex/sessions/2026/rollout-x.jsonl", codex_rows())
    write_jsonl(host / "harnesses/copilot/sessions/c/events.jsonl", copilot_rows())
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    window = ("--days", "1", "--end-date", "2026-02-03")
    text = run_analyzer(config, "context", *window).stdout
    assert "6 tool results put 156k characters into context. 6 were over" in text
    assert "4 compactions in 4 of 4 sessions." in text
    assert "5 reads returned what the agent had already read" in text
    assert "1 of them after a compaction" in text
    compactions = {
        line.split()[0]: line.split()[4:]
        for line in text.split("\nCompactions\n")[1].split("\n\n")[0].splitlines()
    }
    assert compactions["claude-code"] == ["150k", "12k", "45s"]
    assert compactions["codex"] == ["200k", "30k", "-"]
    assert compactions["copilot"] == ["110k", "17k", "1m", "30s"]
    assert compactions["pi"] == ["90k", "-", "-"]
    assert "Not logged by pi: the size after a compaction." in text
    assert "Not logged by codex, pi: how long a compaction takes." in text
    assert "notes.md" in text and "Read tool" in text
    one = run_analyzer(config, "context", *window, "--command", "Read").stdout
    assert "Read tool" in one and "Compactions" not in one
    other = run_analyzer(config, "context", *window, "--folder", "other").stdout
    assert "No tool results in this window." in other
    assert "Context:" in run_analyzer(config, "report", *window).stdout
    with sqlite3.connect(data / "sessions.db") as conn:
        dump = "\n".join(conn.iterdump())
    conn.close()
    assert "PRIVATE" not in dump and "/home/user" not in dump
