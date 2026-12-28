"""Limits and sums of the report modules, with values worked out by hand."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(Path(__file__).parent),
    str(ROOT / "session-analyzer/lib"),
]

import cache_stats as cache  # noqa: E402
import command_stats as commands  # noqa: E402
import context_stats as context  # noqa: E402
import failure_stats as failures  # noqa: E402
from test_cache_stats import Agent, losses, usage  # noqa: E402
from test_context_stats import WHERE, session  # noqa: E402
from test_failure_stats import Session  # noqa: E402
from test_rule_stats import run_log  # noqa: E402
from test_session_analyzer_flow import load_analyzer  # noqa: E402

BEGIN = datetime(2026, 2, 3, 12, tzinfo=timezone.utc)
ERROR = "Exit code 2"


def cells(line: str) -> list[str]:
    return [cell for cell in line.split("  ") if cell.strip()]


def table(lines: list[str]) -> list[list[str]]:
    """The rows below the heading, by column."""
    return [[cell.strip() for cell in cells(line)] for line in lines[1:]]


# --- commands -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("sudo", ["sudo"]),
        ("timeout 5", ["timeout"]),
        ("sudo -u user make", ["make"]),
        ("env A=1 make all", ["make all"]),
        ("nohup ./run.sh", ["run.sh"]),
        ("bash", ["bash"]),
        ("bash -c", ["bash"]),
        ("bash -x scripts/run.sh", ["bash scripts/run.sh"]),
        ("python3", ["python3 (inline)"]),
        ("python3 -V", ["python3"]),
        ("python3 -u tool.py", ["python3 tool.py"]),
        ("python3 -m", ["python3"]),
        ("node -e 'x'", ["node (inline)"]),
        ("bun run build.ts", ["bun build.ts"]),
        ("npm exec eslint .", ["npm exec eslint"]),
        ("npm run", ["npm run"]),
        ("uv run", ["uv run"]),
        ("gh", ["gh"]),
        ("gh pr", ["gh pr"]),
        ("aws s3 ls", ["aws s3 ls"]),
        ("kubectl -n prod get pods", ["kubectl get"]),
        ("tail --follow=name x", ["tail -f"]),
        ("{ make; }", ["make"]),
    ],
)
def test_more_command_names(text, names):
    assert commands.command_names(text) == names


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [
        (0, "0.0s"), (9.94, "9.9s"), (10, "10s"), (59, "59s"), (60, "1m 00s"),
        (3599, "59m 59s"), (3600, "1h 00m"), (7325, "2h 02m"),
    ],
)  # fmt: skip
def test_durations(seconds, shown):
    assert commands._duration(seconds) == shown


def finish(command="make x", *, tool="Bash", **end):
    """The one row of a call that ran alone."""
    log = commands.CommandLog()
    log.start(1, host="h", harness="pi", session="s", day="d", cwd=None, tool=tool, command=command, started=BEGIN)  # fmt: skip
    log.finish(1, **end)
    (row,) = log.rows()
    return row.kind, row.name, row.outcome, row.reason, json.loads(row.seconds)


def after(seconds):
    return BEGIN + timedelta(seconds=seconds)


@pytest.mark.parametrize(
    ("end", "expected"),
    [
        ({"ended": after(7200)}, ("ok", "", [7200.0])),
        # Longer than two hours was a computer asleep, and time never runs back.
        ({"ended": after(7201)}, ("ok", "", [])),
        ({"ended": after(-1)}, ("ok", "", [])),
        ({"ended": after(9), "seconds": 0.0}, ("ok", "", [0.0])),
        ({"ended": after(9), "background": True}, ("background", "", [])),
        ({"ended": after(9), "background": True, "failed": True, "text": ERROR}, ("failed", "exit code 2", [9.0])),
        ({"ended": after(9), "failed": True, "code": 7}, ("failed", "exit code 7", [9.0])),
        ({"ended": after(9), "failed": True, "code": 137}, ("timeout", "timed out or stopped", [9.0])),
        ({"ended": after(9), "refused": True}, ("refused", "permission rule", [])),
        ({"ended": after(9), "failed": True, "text": "Cancelled: parallel tool call"}, ("cancelled", "", [])),
    ],
)  # fmt: skip
def test_how_a_call_ends(end, expected):
    assert finish(**end) == ("command", "make x", *expected)


def test_a_tool_has_no_time_and_an_open_call_no_outcome():
    assert finish(None, tool="Read", ended=after(9)) == ("tool", "Read", "ok", "", [])
    log = commands.CommandLog()
    log.start(1, host="h", harness="pi", session="s", day="d", cwd=None, tool="Bash", command="make x")  # fmt: skip
    log.finish("another call")
    ((*_, name, outcome, _reason, runs, _retries, seconds),) = log.rows()
    assert (name, outcome, runs, seconds) == ("make x", "unknown", 1, "[]")


@pytest.mark.parametrize(
    ("name", "arguments", "expected"),
    [
        ("exec", 'tools.exec_command({cmd:"a\\x"})', ("Bash", "a\\x")),
        ("exec", None, ("exec", None)),
        ("shell", '{"command":["git","status"]}', ("Bash", "git status")),
        ("shell", '{"cmd":"ls"}', ("Bash", "ls")),
        ("view", '{"path":"x"}', ("view", None)),
        ("view", "no json", ("view", None)),
        (None, "[]", ("unknown", None)),
    ],
)
def test_codex_arguments(name, arguments, expected):
    assert commands.codex_command(name, arguments) == expected


def run_row(name, outcome, reason, seconds, *, runs=None, retries=0, kind="command"):
    count = len(seconds) if runs is None else runs
    where = ("2026-02-05", "h", "codex", "app", kind)
    return commands.RunRow(*where, name, outcome, reason, count, retries, json.dumps(seconds))  # fmt: skip


def test_command_tables():
    rows = [
        run_row("make x", "ok", "", [1, 2, 3, 4, 5, 6, 7, 8]),
        run_row("make x", "failed", "exit code 2", [60, 3600], retries=1),
        run_row("sleep", "ok", "", [30]),
        run_row("cat", "part", "", [], runs=4),
        run_row("Edit", "ok", "", [], runs=3, kind="tool"),
        run_row("Edit", "refused", "auto mode", [], runs=1, kind="tool"),
    ]
    before = [run_row("make x", "ok", "", [10, 20, 30, 40, 50]), run_row("sleep", "ok", "", [1])]  # fmt: skip
    text = commands.render_commands(rows, before, "T", 10)
    assert "11 shell calls took 1h 02m. 30s was waiting in sleep or tail -f. 1h 01m went to calls that failed or timed out." in text  # fmt: skip
    assert "2 failed, 0 timed out, 0 were refused, and 1 repeated a call" in text
    sections = {}
    for block in text.split("\n\n")[2:]:
        heading, *lines = block.splitlines()
        sections[heading] = table(lines)
    assert sections == {
        "Most time": [
            ["make x", "1h 01m", "10", "6.0s", "30s", "1h 00m", "1h 00m"],
            ["sleep", "30s", "1", "30s", "-", "30s", "30s"],
        ],
        "Most time lost to failures and timeouts": [
            ["make x", "1h 01m", "2", "20%", "exit code 2 (100%)"]
        ],
        "Most failures": [["make x", "2", "20%", "exit code 2 (100%)"]],
        "Most refused": [["Edit tool", "1", "25%", "auto mode (100%)"]],
        "Why calls were refused": [["auto mode", "1"]],
        "Repeated with nothing changed, and went wrong again": [
            ["make x", "1", "exit code 2 (100%)"]
        ],
        "Most used": [["make x", "10"], ["cat", "4"], ["sleep", "1"]],
        "Where": [
            ["app (codex)", "15", "1h 02m", "1h 01m", "13%", "7%", "exit code 2 (67%)"]
        ],
    }


def test_one_command_in_detail():
    rows = [
        run_row("make x", "ok", "", [1, 2, 30]),
        run_row("make x", "failed", "exit code 2", [90]),
        run_row("make x", "refused", "auto mode", [], runs=1),
        run_row("make x", "part", "", [], runs=2),
    ]
    text = commands.render_command(rows, "T", 10)
    assert "7 uses, 5 as the main command, 2m 03s in all." in text
    assert "Typical 30s, slowest 10% over 1m 30s, longest 1m 30s." in text
    assert table(text.split("Where\n")[1].split("\n\n")[0].splitlines()) == [
        ["app (codex)", "5", "2m 03s", "30s", "1", "1"]
    ]


# --- cache ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lifetime", "pause", "second", "expected"),
    [
        # At least 5,000 tokens and a fifth of what was cached.
        (cache.SHORT, 60, usage(20_000, 5000), [("gone before it expired", 5000)]),
        (cache.SHORT, 60, usage(20_001, 5000), []),
        (cache.SHORT, 299, usage(0, 25_000), [("gone before it expired", 25_000)]),
        (cache.SHORT, 300, usage(0, 25_000), [("expired", 25_000)]),
        (cache.LONG, 299, usage(25_000, 1), []),
        (cache.LONG, 300, usage(25_000, 1), [("kept", 25_000)]),
        (cache.LONG, 3599, usage(0, 25_000), [("gone before it expired", 25_000)]),
        (cache.LONG, 3600, usage(0, 25_000), [("expired", 25_000)]),
    ],
)
def test_limits_of_a_lost_cache(lifetime, pause, second, expected):
    log = cache.CacheLog()
    agent = Agent(log)
    agent.ask(1000, usage(0, 25_000, lifetime))
    agent.ask(1000 + pause, second)
    assert [(reason, tokens) for reason, _, _, tokens in losses(log)] == expected


@pytest.mark.parametrize(
    ("calls", "waited"),
    [
        ([], cache.IDLE),
        # Clock at the end, and how long it took. The pause is 1000 to 1400.
        ([(1300, 200, ("make x",))], "make x"),
        ([(1300, 199, ("make x",))], cache.IDLE),
        ([(1100, 1000, ("make x",))], cache.IDLE),
        ([(1300, 210, ("make x",)), (1395, 390, ("npm test",))], "npm test"),
        ([(1390, 380, ("cd", "npm test"))], "npm test"),
        ([(1390, 380, ())], "Task"),
        ([(None, 380, ("make x",))], cache.IDLE),
    ],
)
def test_what_ran_while_the_cache_expired(calls, waited):
    log = cache.CacheLog()
    agent = Agent(log)
    agent.ask(1000, usage(0, 25_000))
    agent.ask(1400, usage(0, 26_000))
    ran = [
        SimpleNamespace(
            stream="s", clock=clock, seconds=seconds, names=names, name="Task"
        )  # fmt: skip
        for clock, seconds, names in calls
    ]
    elsewhere = SimpleNamespace(stream="t", clock=1400, seconds=400, names=("x",), name="x")  # fmt: skip
    (row,) = log.rows([*ran, elsewhere], {"npm test": 9.0, "cd": 1.0}).losses
    assert row.waited == waited


def test_cache_prices_need_all_three_rates(tmp_path):
    keys = ("cache_creation_input_token_cost", "cache_creation_input_token_cost_above_1hr", "cache_read_input_token_cost")  # fmt: skip
    models = {
        "full": dict(zip(keys, (5e-6, 1e-5, 5e-7), strict=False)),
        "free": dict(zip(keys, (5e-6, 1e-5, 0), strict=False)),
        "partial": {keys[0]: 5e-6},
    }
    path = tmp_path / "prices.json"
    path.write_text(json.dumps({"models": models}), encoding="utf-8")
    assert cache.load_prices(path) == {"full": cache.Price(5e-6, 1e-5, 5e-7)}


def test_cache_costs():
    log = cache.CacheLog()
    agent = Agent(log)
    agent.ask(1000, usage(0, 100_000))
    agent.ask(1400, usage(0, 100_000))
    found = log.rows([], {})
    price = cache.Price(short=5e-6, long=1e-5, read=1e-6)
    first, second = cache.headline(found, {"m": price})
    assert first == "The cache was lost 1 times. 0.1M tokens were sent again, 50% of all that was written to it."  # fmt: skip
    assert second == "That cost $0.40 more than reading them from the cache. All cache writes cost $1.00."  # fmt: skip
    assert "That cost ? more" in cache.headline(found, {})[1]


# --- rules ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("make -j4 lint 2>&1 | tail", (1, 1)),
        ("npm run test:unit | tail", (1, 1)),
        ("bash scripts/run-tests.sh | tail", (1, 1)),
        ("python3 -m unittest | tail", (1, 1)),
        ("pytest | cat | tail", (1, 1)),
        ("pytest 2>/dev/null | awk '{print}'", (1, 1)),
        ("pytest & tail run.log", (1, 0)),
        ("(pytest; ls) | tail", (1, 0)),
        ("pytest > run.log | cat", (1, 0)),
        ("node scripts/run.mjs | tail", None),
        ("bash scripts/check.txt | tail", None),
        ("validate | tail", None),
        ("git diff --check | head", None),
        ("echo a | pytest | tail", None),
        ("# pytest | tail\nmake build", None),
    ],
)
def test_more_checks_that_lose_their_exit_status(command, expected):
    counts, _ = run_log(command)
    assert (counts["piped check"][:2] if "piped check" in counts else None) == expected


@pytest.mark.parametrize(("seconds", "broken"), [(9, 0), (10, 1)])
def test_a_short_sleep_is_no_wait(seconds, broken):
    counts, _ = run_log({"command": f"sleep {seconds}", "seconds": 60})
    assert counts["fixed sleep"][:2] == (1, broken)


def test_a_repeated_chain_is_named_after_what_did_the_work():
    call = {"command": "cat a.md && tool x", "text": ERROR}
    _, log = run_log(call, call)
    found = [(row.rule, row.name, row.broken) for row in log.rules.rows()]
    assert found == [("blind repeat", "tool", 1)]


# --- context --------------------------------------------------------------------


def test_sizes_of_results():
    reads, log = session()
    same = "x" * context.MIN_BODY
    for size in (context.LARGE, context.LARGE + 1):
        reads.read("make x", text="y" * size)
    reads.read("make x", text="")
    for _ in range(3):
        reads.read("cat a.md", text=same)
    for _ in range(2):
        reads.read("cat a.md b.md", text=same[1:])
    log.compacted("s", **WHERE)
    reads.read("cat a.md", text=same)
    found = log.rows()
    (load,) = found.loads
    small, few = context.MIN_BODY, context.MIN_BODY - 1
    chars = 2 * context.LARGE + 1 + 4 * small + 2 * few
    assert load[5:] == (8, chars, 1, context.LARGE + 1, 3, 3 * small, 1)
    # Two files share a result, so neither gets its size. Only one was read often.
    (read,) = found.reads
    assert (read.file, *read[6:]) == ("a.md", 6, 4 * small, 3, 1)
    assert {row.name: row[6:] for row in found.sizes} == {
        "cat": (6, 4 * small + 2 * few, 0, 0, small),
        "make x": (2, 2 * context.LARGE + 1, 1, context.LARGE + 1, context.LARGE + 1),
    }
    lines = context.headline(found)
    assert lines[0].startswith("8 tool results put 41k characters into context. 1 were")
    assert lines[1] == "characters: 12% of the results, 49% of the text."
    assert lines[2] == "1 compactions in 1 of 1 sessions."
    assert lines[3] == "3 reads returned what the agent had already read (600 characters), 1 of them after a compaction."  # fmt: skip


@pytest.mark.parametrize(
    ("number", "shown"),
    [(None, "-"), (999, "999"), (1000, "1k"), (999_499, "999k"), (999_500, "1.0M")],
)
def test_short_numbers(number, shown):
    assert context._short(number) == shown


# --- failures -------------------------------------------------------------------


@pytest.mark.parametrize(("between", "cases"), [(19, 1), (20, 0)])
def test_a_streak_ends_when_the_command_is_left_alone(between, cases):
    log = failures.CallLog()
    agent = Session(log)
    agent.run("make x", ERROR)
    agent.run("make x", ERROR)
    for _ in range(between):
        agent.run("ls")
    agent.run("make x", ERROR)
    assert len(log.failures().cases) == cases


@pytest.mark.parametrize(("later", "fixed"), [(20, "[20]"), (21, "[]")])
def test_how_soon_a_command_works_again(later, fixed):
    log = failures.CallLog()
    agent = Session(log)
    agent.run("make x", ERROR)
    for _ in range(later - 1):
        agent.run("ls")
    agent.run("make x", seconds=30)
    (row,) = log.failures().reactions
    assert row.steps == fixed
    seconds = [10.0 * (later - 1) + 30] if later == 20 else []
    assert json.loads(row.seconds) == seconds


def test_how_long_a_case_lasted():
    log = failures.CallLog()
    agent = Session(log)
    agent.run("make x", "Exit code 9")
    agent.run("npm test", seconds=100)
    agent.run("make x", ERROR)
    agent.run("make x", ERROR)
    agent.run("cargo build", ERROR, seconds=600)
    agent.run("cargo test", ERROR, seconds=599)
    cases = [(row.name, *row[6:]) for row in log.failures().cases]
    assert cases == [
        # From the start of the first failure to the end of the last one.
        ("make x", "exit code 2", 3, 30.0, 130.0, "left it"),
        ("cargo build", "exit code 2", 1, 600.0, 600.0, "left it"),
    ]


def argument(name, value, reason, runs, named=0):
    return failures.ArgumentRow("d", "h", "pi", "app", name, value, reason, runs, named)


def test_arguments_that_fail_more_often_than_their_command():
    def uses(name, failed, worked):
        return [
            run_row(name, "failed", "exit code 2", [], runs=failed),
            run_row(name, "ok", "", [], runs=worked),
            run_row(name, "part", "", [], runs=100),
        ]

    rows = [
        # Half of the uses, and 3 of them, are enough.
        argument("tool", "--half", "exit code 2", 2, 1),
        argument("tool", "--half", "wrong option", 1, 1),
        argument("tool", "--half", "", 3),
        argument("tool", "--less", "exit code 2", 3),
        argument("tool", "--less", "", 4),
        argument("tool", "--few", "exit code 2", 2),
        # The option alone says it already.
        argument("tool", "--half x", "exit code 2", 3),
        argument("tool", "--other x", "exit code 2", 4),
        # This command fails in 6 of 10 runs anyway, so 9 of 10 it must be.
        argument("flaky", "--often", "exit code 2", 8),
        argument("flaky", "--often", "", 1),
        argument("flaky", "--always", "exit code 2", 9),
        argument("flaky", "--always", "", 1),
    ]
    usual = [*uses("tool", 5, 15), *uses("flaky", 6, 4)]
    assert table(failures.argument_table(rows, usual, 10)) == [
        ["flaky", "--always", "9", "90%", "0", "exit code 2 (100%)"],
        ["tool", "--other x", "4", "100%", "0", "exit code 2 (100%)"],
        ["tool", "--half", "3", "50%", "2", "exit code 2 (67%)"],
    ]
    assert len(failures.argument_table(rows, usual, 1)) == 2


def test_failure_tables():
    def case(name, day, count, lost, ending):
        return failures.CaseRow(day, "h", "pi", "app", name, "session-1", "exit code 2", count, lost, lost, ending)  # fmt: skip

    found = failures.case_table(
        [
            case("make x", "2026-02-04", 3, 5.0, failures.WORKED),
            case("make x", "2026-02-03", 4, 6.0, "left it"),
            case("npm test", "2026-02-03", 1, 200.0, "left it"),
        ],
        10,
    )
    # A failure weighs as much as 30 lost seconds: 221 against 230.
    assert table(found) == [
        ["npm test", "app", "2026-02-03", "session-", "1", "3m 20s", "0 of 1", "exit code 2 (100%)"],
        ["make x", "app", "2026-02-03", "session-", "7", "11s", "1 of 2", "exit code 2 (100%)"],
    ]  # fmt: skip
    requests = [
        failures.RequestRow("2026-02-03", "h", "pi", "app", "a", "rate limit", 2),
        failures.RequestRow("2026-02-04", "h", "pi", "app", "a", "rate limit", 1),
        failures.RequestRow("2026-02-04", "h", "pi", "app", "b", "rate limit", 4),
    ]
    assert table(failures.request_table(requests, 10)) == [
        ["rate limit", "pi", "7", "2", "4", "2026-02-04"]
    ]


# --- profile --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "score"),
    [
        ("this is fine really?", None),  # no word that says it
        ("this is wrong", 0),
        ("this is wrong really?", 1),
        ("this is wrong really? really?", 1),
        ("this is wrong!!", 1),
        ("this is wrong!! again?", 2),
        # Capitals count from three words on, when over 30% of them shout.
        ("WRONG AGAIN", 0),
        ("this is WRONG", 1),
        ("this is so very WRONG", 0),
        ("it's NOT wrong", 1),
        ("IT IS wrong", 0),
        ("it is wrong and THE BIG red ONE is off", 0),
        ("THIS IS WRONG!! really?", 3),
    ],
)
def test_frustration_score(text, score):
    profile_lib = load_analyzer().profile_lib
    marks = {**profile_lib.DEFAULT_PROFILE["frustration"], "mode": "score"}
    for minimum in range(1, 5):
        frustration = {**marks, "minimum_intensifiers": minimum}
        profile = {**profile_lib.DEFAULT_PROFILE, "frustration": frustration}
        expected = score is not None and score >= minimum
        assert profile_lib.is_frustrated(text, profile) is expected
