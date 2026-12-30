import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "session-analyzer" / "lib"))
import failure_stats as stats
from test_session_analyzer_flow import (
    config_for,
    run_analyzer,
    write_jsonl,
)

BEGIN = datetime(2026, 2, 3, 12, tzinfo=timezone.utc)


class Session:
    """Runs calls one after another, or several at once with start and end."""

    def __init__(self, log, name="s", harness="codex"):
        self.log, self.name, self.harness, self.clock = log, name, harness, BEGIN

    def start(self, key, command=None, tool="Bash"):
        self.log.start(
            (self.name, key),
            host="h",
            harness=self.harness,
            session=self.name,
            day="2026-02-03",
            cwd="/home/user/code/app",
            tool=tool,
            command=command,
            started=self.clock,
        )

    def end(self, key, text="", seconds=10):
        self.clock += timedelta(seconds=seconds)
        self.log.finish(
            (self.name, key), text=text, failed=bool(text), ended=self.clock
        )

    def run(self, command=None, text="", seconds=10, tool="Bash"):
        key = object()
        self.start(key, command, tool)
        self.end(key, text, seconds)


@pytest.mark.parametrize(
    ("text", "pairs"),
    [
        (
            "npx vitest run --reporter=dot --pool forks",
            [
                ("npx vitest", "run"),
                ("npx vitest", "--reporter"),
                ("npx vitest", "--reporter dot"),
                ("npx vitest", "--pool"),
                ("npx vitest", "--pool forks"),
                ("npx vitest", "forks"),
            ],
        ),
        ("cat /home/user/private/notes.md 2>/dev/null", [("cat", "notes.md")]),
        ("git push origin main", [("git push", "origin"), ("git push", "main")]),
        ("cd /x && make -j 8", [("make", "-j"), ("make", "-j 8")]),
        ("tool --token ghp_0123456789abcdefghijABCDEFGHIJ", [("tool", "--token")]),
        ("mail someone@example.com 'a longer text' $HOME", []),
        ("python3 - <<'E'\nopen('secret')\nE", []),
    ],
)
def test_arguments_leave_out_paths_texts_and_secrets(text, pairs):
    assert stats.arguments(text) == pairs


def test_an_argument_is_kept_only_when_it_fails_again_and_again():
    log = stats.CallLog()
    unknown = "Exit code 2\nerror: unknown option '--fast'"
    for name in ("one", "two"):
        session = Session(log, name)
        session.run("tool build --fast", unknown)
        session.run("git status && tool build --fast", unknown)
        session.run("tool build --slow")
        session.run(
            "tool build --odd" if name == "one" else "tool build", "Exit code 2"
        )
        # A failed test is no fault of its arguments.
        session.run("pytest tests/test_a.py", "Exit code 1\n3 failed, 2 passed")
        session.run("pytest tests/test_a.py", "Exit code 1\n3 failed, 2 passed")
    lonely = Session(log, "three")
    for _ in range(4):
        lonely.run(
            "cat job1.output", "Exit code 1\njob1.output: No such file or directory"
        )
    found = log.failures().arguments
    kept = {(row.name, row.argument) for row in found}
    assert ("tool", "--fast") in kept
    assert not {"--slow", "--odd", "test_a.py", "job1.output"} & {a for _, a in kept}
    fast = [row for row in found if row.argument == "--fast"]
    assert (sum(row.runs for row in fast), sum(row.named for row in fast)) == (4, 4)
    table = stats.argument_table(found, log.rows(), 10)
    assert len(table) == 2 and "--fast" in table[1] and "100%" in table[1]


@pytest.mark.parametrize(
    ("following", "expected"),
    [
        (None, stats.STOPPED),
        ({"command": "tool x"}, stats.SAME),
        ({"command": "tool y"}, stats.CHANGED),
        ({"command": "tool --help"}, stats.HELP),
        ({"command": "cat log | head"}, stats.LOOKED),
        ({"tool": "Read"}, stats.LOOKED),
        ({"tool": "Edit"}, stats.EDITED),
        ({"tool": "WebSearch"}, stats.OTHER_TOOL),
        ({"command": "npm test"}, stats.OTHER),
    ],
)
def test_reactions(following, expected):
    log = stats.CallLog()
    session = Session(log)
    session.run("tool x", "Exit code 2")
    if following:
        session.run(**following)
    (row,) = log.failures().reactions
    assert (row.reaction, row.times) == (expected, 1)


def test_a_reaction_starts_after_the_failure_and_stays_with_its_agent():
    log = stats.CallLog()
    session, other = Session(log, "a"), Session(log, "b")
    session.start(1, "make x")
    session.start(2, "npm test")  # already running when the first one fails
    session.end(1, "Exit code 2")
    other.run("make x")
    session.end(2)
    session.run(tool="Edit")
    session.run("make x", seconds=30)
    (row,) = log.failures().reactions
    assert (row.reaction, row.fixed, row.steps) == (stats.EDITED, 1, "[2]")


def test_cases_are_streaks_and_long_losses():
    log = stats.CallLog()
    session = Session(log)
    for _ in range(3):
        session.run("make x", "Exit code 2")
    session.run("make x")
    session.run("make x", "Exit code 2")  # too short to count
    session.run("npm test", "Exit code 1\nboom", seconds=900)
    cases = {
        (row.name, row.failures, row.lost, row.ending) for row in log.failures().cases
    }
    assert cases == {
        ("make x", 3, 30.0, stats.WORKED),
        ("npm test", 1, 900.0, "left it"),
    }


@pytest.mark.parametrize(
    ("details", "reason"),
    [
        ((429, "rate_limit", "Too many requests"), "rate limit"),
        ((429, "rate_limit", "You've hit your weekly limit"), "usage limit reached"),
        ((529, None, "Overloaded"), "model overloaded"),
        (
            (400, None, "The 'x' model is not supported when using Y"),
            "model not available",
        ),
        ((None, "authentication_failed", "Login expired"), "not signed in"),
        ((None, None, "WebSocket error"), "connection lost"),
        ((503, "query", None), "server error"),
        ((None, None, None), "other error"),
    ],
)
def test_request_reasons(details, reason):
    assert stats.request_reason(*details) == reason


def test_failures_report_from_an_archive(tmp_path):
    archive, data = tmp_path / "archive", tmp_path / "data"
    folder = archive / "hosts/example/harnesses/copilot/sessions"
    base = {"timestamp": "2026-02-03T12:00:00Z"}
    for name in (
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
    ):
        rows = [{**base, "id": f"{name}-0", "type": "session.start", "data": {"context": {"cwd": "/home/user/code/app"}}}]  # fmt: skip
        for number in range(3):
            call = {
                "toolCallId": f"{name}-{number}",
                "toolName": "bash",
                "model": "m",
                "turnId": "1",
            }
            rows.append({**base, "id": f"{name}-s{number}", "type": "tool.execution_start", "data": {**call, "arguments": {"command": "tool --fast /private/PRIVATE_PATH"}}})  # fmt: skip
            rows.append({**base, "id": f"{name}-e{number}", "type": "tool.execution_complete", "data": {**call, "success": False, "error": {"message": "Exit code 2\nunknown option --fast PRIVATE_OUT"}}})  # fmt: skip
        rows.append({**base, "id": f"{name}-x", "type": "session.error", "data": {"errorType": "rate_limit", "statusCode": 429, "message": "Too many requests PRIVATE_MESSAGE"}})  # fmt: skip
        write_jsonl(folder / name / "events.jsonl", rows)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    window = ("--days", "1", "--end-date", "2026-02-03")
    text = run_analyzer(config, "failures", *window).stdout
    assert "6 calls failed, timed out or were refused." in text
    assert "2 model requests failed." in text
    for heading in ("Worst cases", "Arguments that keep going wrong", "What the agent did next", "By reason", "Failed model requests"):  # fmt: skip
        assert f"\n{heading}\n" in text
    assert "--fast" in text and "rate limit" in text and "11111111" in text
    other = run_analyzer(config, "failures", *window, "--folder", "other").stdout
    assert "No failed calls in this window." in other
    assert "Failures:" in run_analyzer(config, "report", *window).stdout
    with sqlite3.connect(data / "sessions.db") as conn:
        dump = "\n".join(conn.iterdump())
    conn.close()
    for private in ("PRIVATE_OUT", "PRIVATE_MESSAGE", "/private", "/home/user"):
        assert private not in dump


@pytest.mark.parametrize("tool", [None, 7, "Read"])
def test_a_call_without_a_usable_tool_name_is_still_counted(tool):
    log = stats.CallLog()
    Session(log).run(tool=tool)
    assert len(log.finished) == 1


@pytest.mark.parametrize("search", ["rg -n help README.md", "rg man", "rg -- --help"])
@pytest.mark.parametrize("tool", ["Read", "Edit"])
def test_corrected_search_after_a_tool_call(tool, search):
    log = stats.CallLog()
    session = Session(log)
    for _ in range(2):
        session.run("rg --broken", "Exit code 2\nunknown option --broken", seconds=60)
    session.run(tool=tool)
    session.run(search)
    found = log.failures()
    assert len(found.retries) == 1
    assert stats.retry_table(found.retries, 1)[1].split()[1] == "1.00"


@pytest.mark.parametrize(
    "program,corrected",
    [
        ("du", "du -h>sizes.txt"),
        ("df", "df -h"),
        ("ls", "ls -h ."),
        ("rg", "rg -n -e '--help' README.md"),
        ("grep", "grep --regexp -h README.md"),
        ("grep", "grep -h pattern README.md"),
    ],
)
def test_non_help_options_still_count_as_corrections(program, corrected):
    log = stats.CallLog()
    session = Session(log)
    for _ in range(2):
        session.run(program + " --broken", "Exit code 2\nunknown option --broken")
    session.run(corrected)
    assert len(log.failures().retries) == 1
    assert not log.finished[-1].asks_help


@pytest.mark.parametrize(
    "args,expected", [("-h", True), ("-h needle", False), ("-e -h", False)]
)
def test_git_grep_help(args, expected):
    log = stats.CallLog()
    Session(log).run(f"git grep {args}")
    assert log.finished[-1].asks_help is expected


def test_help_subcommand_is_not_a_correction():
    log = stats.CallLog()
    session = Session(log)
    for _ in range(2):
        session.run("git --broken", "Exit code 2\nunknown option --broken")
    session.run(tool="Read")
    session.run("git help status")
    assert not log.failures().retries


def test_rank_ten_repeated_failures_by_measured_time():
    log = stats.CallLog()
    for i in range(1, 11):
        session = Session(log, f"s{i}")
        session.clock += timedelta(hours=i)
        for seconds in (900, 60 * i):
            session.run(
                f"tool{i} --bad PRIVATE",
                "Exit code 2\nunknown option --bad",
                seconds=seconds,
            )
        session.run(f"tool{i} --ok PRIVATE", seconds=800)
    found = log.failures()
    table = stats.retry_table(found.retries, 10)
    assert len(table) == 11
    for i, line in zip(range(10, 0, -1), table[1:], strict=True):
        assert line.split() == [f"tool{i}", f"{i}.00", "wrong", "option", f"tool{i}"]
    report = stats.render("Failures", log.rows(), found, 3)
    assert "Potential time saved" in report
    assert "PRIVATE" not in report


def test_overlapping_failures_count_once_even_across_sessions():
    log = stats.CallLog()
    for name, offset in (("one", 0), ("two", 30), ("three", 30)):
        session = Session(log, name)
        session.clock += timedelta(seconds=offset)
        for _ in range(2):
            session.run(
                "tool --broken", "Exit code 2\nunknown option --broken", seconds=60
            )
        session.run("tool --fixed")
    retries = log.failures().retries
    assert len(retries) == 3
    assert stats.retry_table(retries, 1)[1].split()[1] == "1.50"


@pytest.mark.parametrize(
    "error,following",
    [
        ("HTTP 503", "tool --fixed"),
        ("rate limit", "tool --fixed"),
        ("3 failed, 1 passed", "tool --fixed"),
        ("unknown option", "tool --broken"),
        ("unknown option", "tool --help"),
        ("unknown option", "tool --help>out"),
        ("unknown option", "tool -h|head"),
        ("unknown option", 'tool "--help"&&echo done'),
        ("unknown option", "tool -h;"),
        ("unknown option", "unrelated"),
    ],
)
def test_exclude_transient_or_unconfirmed_repeats(error, following):
    log = stats.CallLog()
    session = Session(log)
    for _ in range(2):
        session.run("tool --broken", "Exit code 2\n" + error, seconds=60)
    session.run(following)
    assert not log.failures().retries


def test_repeat_cost_survives_indexing_and_filters(tmp_path):
    archive, data = tmp_path / "archive", tmp_path / "data"
    name = "11111111-1111-4111-8111-111111111111"
    rows = []

    def add(kind, seconds, payload):
        rows.append(
            {
                "timestamp": (BEGIN + timedelta(seconds=seconds)).isoformat(),
                "id": f"{name}-{len(rows)}",
                "type": kind,
                "data": payload,
            }
        )

    add("session.start", 0, {"context": {"cwd": "/home/user/code/app"}})
    for n in range(4):
        call = {"toolCallId": f"t{n}", "toolName": "bash", "model": "m", "turnId": "1"}
        cmd = "tool --fast /private/PRIVATE_PATH" if n < 3 else "tool --slow"
        add(
            "tool.execution_start", n * 100 + 1, {**call, "arguments": {"command": cmd}}
        )
        end = {**call, "success": n == 3}
        if n < 3:
            end["error"] = {"message": "Exit code 2\nunknown option --fast PRIVATE_OUT"}
        add("tool.execution_complete", n * 100 + 61, end)
    folder = archive / "hosts/h/harnesses/copilot/sessions"
    write_jsonl(folder / name / "events.jsonl", rows)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    window = ("--days", "1", "--end-date", "2026-02-03")
    text = run_analyzer(config, "failures", *window).stdout
    assert "Potential time saved" in text
    assert "2.00" in text and "PRIVATE" not in text
    filtered = run_analyzer(config, "failures", *window, "--folder", "other").stdout
    assert "Potential time saved" not in filtered
    with sqlite3.connect(data / "sessions.db") as conn:
        saved = conn.execute("SELECT * FROM failed_retries").fetchall()
    conn.close()
    assert len(saved) == 2 and "PRIVATE" not in repr(saved)
