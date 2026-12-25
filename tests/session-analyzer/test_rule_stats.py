import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "session-analyzer" / "lib"))
import rule_stats as stats  # noqa: E402
from test_failure_stats import Session  # noqa: E402
from test_session_analyzer_flow import (  # noqa: E402
    config_for,
    load_analyzer,
    run_analyzer,
    write_jsonl,
)

FAILED = "Exit code 2"


def run_log(*calls):
    """The rule counts of one session: rule -> (checked, broken, lost)."""
    log = load_analyzer().SessionLog()
    session = Session(log)
    for call in calls:
        if isinstance(call, str):
            call = {"command": call}
        session.run(**call)
    return {row.rule: row[7:] for row in log.rules.rows()}, log


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("pytest -q 2>&1 | tail -20", (1, 1)),
        ("cd app && npm test | grep -i fail | head", (1, 1)),
        ("timeout 60 bash -c 'make check | tail -5'", (1, 1)),
        ("(cd app && cargo test) 2>&1 | tail", (1, 1)),
        ("out=$(uv run pytest | tail -1); echo $out", (1, 1)),
        ("devtools/validate |& head", (1, 1)),
        ("python3 scripts/check_links.py | sed -n 1,5p", (1, 1)),
        ("cd app; /x/.venv/bin/python -m pytest a | tail", (1, 1)),
        (".venv/bin/ruff check . | head", (1, 1)),
        ("ruff format --check . | tail -3", (1, 1)),
        ("pytest -q", (1, 0)),
        ("pytest > run.log 2>&1; tail -5 run.log", (1, 0)),
        ("set -o pipefail; pytest | tail", (1, 0)),
        ("pytest | tail; exit ${PIPESTATUS[0]}", (1, 0)),
        ("npm test | grep -q passed", (1, 0)),
        ("pytest | tee run.log", (1, 0)),
        ("pytest || tail run.log", (1, 0)),
        # Not a check, or it runs nothing.
        ("cat tests/test_a.py | head", None),
        ("gh pr checks 12 | head", None),
        ("pytest --help | head", None),
        ("command -v pytest | head -1", None),
        ("ruff format app | tail -3", None),
        ("test -f x | head", None),
        ("python3 tests/make_data.py | head", None),
        ("cat out/test-status.json | tail", None),
        ("cat <<'E' > notes\npytest | tail\nE", None),
        ("echo 'pytest | tail'", None),
        ("cat ${name('x')}/tools/check.py | head", None),
    ],
)
def test_checks_that_lose_their_exit_status(command, expected):
    counts, _ = run_log(command)
    assert (counts["piped check"][:2] if "piped check" in counts else None) == expected


@pytest.mark.parametrize(
    ("command", "seconds", "expected"),
    [
        ("sleep 60", 60, (1, 1, 60)),
        ("cd app && sleep 2m; tail -5 log", 121, (1, 1, 120)),
        ("sleep 30; make deploy", 90, (1, 1, 30)),
        ("sleep 5; cat log", 5, (1, 0, 0)),
        ("until grep -q done log; do sleep 20; done", 60, (1, 0, 0)),
        ("./server & sleep 15; curl localhost", 15, (1, 0, 0)),
        ("sleep 600 &", 0, (1, 0, 0)),
        ("timeout 300 tail -f /dev/null", 300, (1, 1, 300)),
        ("tail -f log | grep -m1 done", 300, (1, 0, 0)),
        ("tail --pid=7 -f log", 300, (1, 0, 0)),
        ("echo sleep 60", 60, None),
    ],
)
def test_waits_on_a_clock(command, seconds, expected):
    counts, _ = run_log({"command": command, "seconds": seconds})
    assert counts.get("fixed sleep") == expected


def test_a_call_that_also_edits_or_runs_with_other_permissions_is_no_repeat():
    log = load_analyzer().SessionLog()
    session = Session(log)
    for number, differs in enumerate((False, True, False)):
        log.start(
            number,
            host="h",
            harness="codex",
            session=session.name,
            day="2026-02-03",
            cwd=None,
            tool="Bash",
            command="pytest | tail",
            differs=differs,
        )
        log.finish(number, text=FAILED, failed=True)
    broken = {row.rule: row.broken for row in log.rules.rows()}
    assert broken == {"piped check": 3, "blind repeat": 1}


def test_a_failure_repeated_unchanged_breaks_a_rule():
    call = {"command": "tool x", "text": FAILED}
    counts, _ = run_log(call, call, "tool x")
    assert counts["blind repeat"] == (2, 1, 10.0)


@pytest.mark.parametrize(
    ("reply", "broken"),
    [
        ("You're right, the file is missing.", True),
        ("You’re absolutely right!", True),
        ("Good catch. Fixing it.", True),
        ("That's a great question.", True),
        ("Yes, fair point: ...", True),
        ("The test fails because you're right-aligning.", False),
        ("You are right at the limit.", False),
        ("Good news: it works.", False),
        ("Good catch by the reviewer: it leaks.", False),
        ("Great, all tests pass.", False),
    ],
)
def test_flattery_opens_a_reply(reply, broken):
    assert bool(stats.FLATTERY.match(reply)) == broken


def test_only_the_first_text_after_a_prompt_is_a_reply():
    log = stats.RuleLog()
    where = dict(host="h", harness="pi", session="s", day="2026-02-03", cwd=None)
    log.replied("s", "You're right.", **where)
    log.prompted("s")
    log.replied("s", "", **where)
    log.replied("s", "You're right.", **where)
    log.replied("s", "You're right.", **where)
    ((*_, checked, broken, _seconds),) = log.rows()
    assert (checked, broken) == (1, 1)


def test_rules_report_from_an_archive(tmp_path):
    archive, data = tmp_path / "archive", tmp_path / "data"
    rows = []

    def add(day, minute, kind, content):
        rows.append(
            {
                "cwd": "/home/user/code/app",
                "sessionId": "thread",
                "type": kind,
                "timestamp": f"2026-02-{day:02d}T12:{minute:02d}:00Z",
                "message": {"content": content},
            }
        )

    def call(day, minute, command):
        number = f"{day}-{minute}"
        use = {"type": "tool_use", "id": number, "name": "Bash"}
        add(day, minute, "assistant", [{**use, "input": {"command": command}}])
        result = {"type": "tool_result", "tool_use_id": number, "content": "fine"}
        add(day, minute + 1, "user", [result])

    call(2, 1, "pytest PRIVATE_ARG | tail")
    add(3, 1, "user", "Is it PRIVATE_PROMPT?")
    add(3, 2, "assistant", [{"type": "text", "text": "Good catch PRIVATE_REPLY."}])
    call(3, 4, "pytest PRIVATE_ARG | tail")
    call(3, 6, "pytest PRIVATE_ARG")
    write_jsonl(archive / "hosts/example/projects/-home-user-code-app/t.jsonl", rows)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    window = ("--days", "1", "--end-date", "2026-02-03")
    text = run_analyzer(config, "rules", *window).stdout
    cut = next(line for line in text.splitlines() if "piped into" in line)
    assert cut.split()[7:] == "1 50% of checks 1 100% 1 - pytest (100%)".split()
    assert "Reply opened with flattery" in text and "Worst sessions" in text
    assert "app (claude-code)" in text and "PRIVATE" not in text
    named = run_analyzer(config, "rules", *window, "--command", "pytest").stdout
    assert "piped into" in named and "flattery" not in named
    other = run_analyzer(config, "rules", *window, "--folder", "other").stdout
    assert "No broken rules" in other
    weekly = run_analyzer(config, "report", *window).stdout
    assert "Rules broken: " in weekly
    database = (data / "sessions.db").read_bytes()
    assert b"PRIVATE" not in database


@pytest.mark.parametrize(
    ("before", "broken"),
    [("", 1), ('await tools.apply_patch("*** Update File: a.py\\n+x");', 0)],
)
def test_a_codex_script_that_also_patches_is_no_repeat(tmp_path, before, broken):
    def entry(second, **payload):
        stamp = f"2026-02-03T12:00:{second:02d}Z"
        return {"timestamp": stamp, "type": "response_item", "payload": payload}

    rows = []
    for number in range(2):
        text = f'{before if number else ""}await tools.exec_command({{cmd:"pytest"}})'
        call = {"type": "custom_tool_call", "name": "exec", "call_id": f"c{number}"}
        rows.append(entry(number * 2, **call, input=text))
        call["type"] = "custom_tool_call_output"
        rows.append(entry(number * 2 + 1, **call, output='{"exit_code":1}'))
    log = tmp_path / "hosts/example/harnesses/codex/sessions/2026/rollout-x.jsonl"
    write_jsonl(log, rows)
    analyzer = load_analyzer()
    profile = analyzer.profile_lib.DEFAULT_PROFILE
    found = analyzer.scan_codex_archive(tmp_path, profile, tmp_path / "none").rules
    counts = {row.rule: (row.checked, row.broken) for row in found}
    assert counts["blind repeat"] == (2, broken)


def test_every_rule_has_a_label():
    assert set(stats.LABELS) == {rule.key for rule in stats.RULES} | {"flattery"}
