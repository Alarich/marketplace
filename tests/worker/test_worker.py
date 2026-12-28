"""Tests for the worker plugin: its checks, its comparison and the graders of its evals."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import solutions

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "worker"
EVALS = PLUGIN / "evals"
CASES = sorted(p.parent for p in EVALS.glob("*/*/prompt.md"))


def load(name: str):
    loader = importlib.machinery.SourceFileLoader(
        f"worker_{name}", str(PLUGIN / "scripts" / name)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


check = load("check")
compare = load("compare")


def grader(case: str, name: str) -> dict[str, str]:
    text = (EVALS / case / "graders" / f"{name}.md").read_text(encoding="utf-8")
    fields = dict(
        line.split(": ", 1) for line in text.split("---\n")[1].splitlines() if line
    )
    fields["pattern"] = fields.get("pattern", "").strip("'")
    return fields


def setup(case: str, folder: Path) -> None:
    subprocess.run(
        ["bash", str(EVALS / case / "setup.sh")], cwd=folder, check=True, timeout=60
    )


def solve(program: str, folder: Path, argument: str) -> str:
    result = subprocess.run(
        [sys.executable, "-c", program, argument],
        cwd=folder,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return result.stdout


# The agent


def test_the_text_stays_short() -> None:
    text = " ".join(check.worker_text())
    assert len(text.split()) < 400
    for fact in ("final report", "no skills", "CLAUDE.md or AGENTS.md"):
        assert fact in text


def test_unwanted_tools_are_off() -> None:
    head = check.AGENT.read_text(encoding="utf-8").split("---\n")[1]
    off = re.search(r"^disallowedTools: (.*)$", head, re.M).group(1).split(", ")
    assert set(off) == {"Skill", "Agent", "ReportFindings", "ListAgents", "mcp__*"}


# check instructions


def session(
    home: Path,
    lines: list[str],
    model: str = "claude-opus-5-6",
    version: str = "9.1.0",
    **other,
) -> None:
    folder = home / "projects" / "p" / "s" / "subagents"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"agent-{model}-{version}.jsonl"
    shape = {"system": [{"type": "text", "text": "\n".join(lines)}]}
    entries = [
        {"type": "api-request-shape", "version": version, "shape": shape},
        {"type": "assistant", "message": {"model": model}},
    ]
    file.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    meta = {"agentType": "general-purpose", "isBuiltIn": True, **other}
    file.with_suffix(".meta.json").write_text(json.dumps(meta), encoding="utf-8")


TRAINING = "The training of Opus 5.6 included measures to limit advances."


@pytest.fixture
def reviewed(tmp_path, monkeypatch) -> list[str]:
    """Review two paragraphs in throwaway sessions and return them."""
    lines = ["Report honestly.", TRAINING]
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(check, "REVIEWED", tmp_path / "reviewed.txt")
    session(tmp_path, [*lines, "<total_tokens>5 left</total_tokens>"])
    assert check.mark_reviewed() == 0
    return lines


@pytest.mark.parametrize(
    ("change", "code", "says"),
    [
        (lambda lines: lines, 0, "nothing new in Claude Code 9.1.0"),
        (lambda lines: [*lines, "<total_tokens>4 left</total_tokens>"], 0, "nothing"),
        (lambda lines: [li.replace("Opus", "Fable") for li in lines], 0, "nothing"),
        (lambda lines: [*lines, "Always whistle."], 1, "now also says: Always whistle"),
        (lambda lines: lines[1:], 0, "not seen in these sessions: Report honestly."),
    ],
)
def test_check_tells_what_is_new(
    tmp_path, capsys, reviewed, change, code, says
) -> None:
    capsys.readouterr()
    session(tmp_path, change(reviewed))
    assert check.check_instructions() == code
    printed = capsys.readouterr().out
    assert says in printed
    assert ("check reviewed" in printed) == bool(code)


def test_reviewed_text_is_no_copy(tmp_path, capsys, reviewed) -> None:
    session(tmp_path, [*reviewed, "Always whistle. " * 9])
    assert check.mark_reviewed() == 0
    assert "3 paragraphs of Claude Code 9.1.0" in capsys.readouterr().out
    assert check.check_instructions() == 0
    for file in (check.REVIEWED, PLUGIN / "scripts" / "reviewed.txt"):
        lines = file.read_text(encoding="utf-8").splitlines()
        assert lines[0].startswith("# Paragraphs of Claude Code")
        for line in lines[2:]:
            assert re.fullmatch(r"[0-9a-f]{12}  .{1,40}", line)


def test_nothing_is_marked_without_sessions(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(check, "REVIEWED", tmp_path / "reviewed.txt")
    assert check.mark_reviewed() == check.NOTHING
    assert "no session" in capsys.readouterr().out
    assert not check.REVIEWED.exists()


def test_check_without_sessions_says_so(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert check.check_instructions() == check.NOTHING
    assert "no session" in capsys.readouterr().out


def test_check_takes_only_the_newest_version_of_the_built_in_agent(tmp_path) -> None:
    session(tmp_path, ["old"], version="9.9.0")
    session(tmp_path, ["new", "", "lines  "], version="9.10.0")
    session(tmp_path, ["new too"], model="claude-haiku-5-5", version="9.10.0")
    session(tmp_path, ["another type"], version="9.11.0", agentType="Explore")
    session(tmp_path, ["a user's own"], version="9.12.0", isBuiltIn=False)
    session(tmp_path, ["no meta"], version="9.13.0")
    folder = tmp_path / "projects/p/s/subagents"
    (folder / "agent-claude-opus-5-6-9.13.0.meta.json").unlink()
    newest = folder / "agent-claude-opus-5-6-9.10.0.jsonl"
    newest.write_text("no JSON\n" + newest.read_text().replace("\n", "\n{broken\n", 1))
    assert check.built_in(tmp_path / "projects") == (
        "9.10.0",
        {"claude-opus-5-6": ["new", "lines"], "claude-haiku-5-5": ["new too"]},
    )


def test_check_looks_at_the_newest_files_first(tmp_path, monkeypatch) -> None:
    session(tmp_path, ["newer file"])
    session(tmp_path, ["older file"], model="claude-haiku-5-5")
    folder = tmp_path / "projects/p/s/subagents"
    os.utime(folder / "agent-claude-haiku-5-5-9.1.0.jsonl", (1, 1))
    monkeypatch.setattr(check, "NEWEST", 1)
    assert check.built_in(tmp_path / "projects")[1] == {
        "claude-opus-5-6": ["newer file"]
    }


# check start


def request_body(**changes) -> dict:
    body = {
        "tools": [{"name": name} for name in check.WANTED],
        "system": [{"type": "text", "text": "\n".join(check.worker_text())}],
        "messages": [{"role": "user", "content": "Monitor\n"}],
    }
    return {**body, **changes}


def test_a_good_start_has_no_problems() -> None:
    assert check.problems(request_body()) == []


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"tools": [{"name": "Bash"}]}, "tools are missing"),
        (
            {"tools": [{"name": n} for n in [*check.WANTED, "Skill", "mcp__a__b"]]},
            "still has these tools: Skill, mcp__a__b",
        ),
        ({"system": "Something else."}, "instruction doesn't reach it"),
        (
            {"messages": [{"role": "user", "content": "PROJECT-RULE-PROBE\nMonitor"}]},
            "CLAUDE.md",
        ),
        (
            {"messages": [{"role": "user", "content": "Something"}]},
            "Monitor can't be loaded",
        ),
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": "Monitor\nSKILL-LIST-PROBE",
                    }
                ]
            },
            "list of skills",
        ),
    ],
)
def test_a_bad_start_is_noticed(changes, says) -> None:
    assert any(says in problem for problem in check.problems(request_body(**changes)))


def test_check_start_judges_the_request_of_the_worker(monkeypatch, capsys) -> None:
    api = check.stand_in_api
    good = request_body()
    good["messages"][0]["content"] += api.PROBE
    main_agent = {"messages": [{"role": "user", "content": api.START + api.PROBE}]}
    recorded: list[dict] = []
    monkeypatch.setattr(check.shutil, "which", lambda _: "/bin/claude")
    monkeypatch.setattr(api, "record", lambda *_: recorded)

    recorded[:] = [main_agent]
    assert check.check_start() == 1
    assert "no worker was started (1 requests seen)" in capsys.readouterr().out
    recorded[:] = [main_agent, good]
    assert check.check_start() == 0
    size = len(json.dumps(good, ensure_ascii=False))
    assert capsys.readouterr().out == (f"start: fine, {size} characters\n")
    recorded[:] = [main_agent, {**good, "tools": []}]
    assert check.check_start() == 1
    printed = capsys.readouterr().out
    assert "start: these tools are missing: Bash, Edit" in printed
    assert "fine" not in printed
    monkeypatch.setattr(check.shutil, "which", lambda _: None)
    assert check.check_start() == check.NOTHING
    assert "claude is not installed" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("results", "code"),
    [((0, 0), 0), ((0, 77), 77), ((1, 77), 1), ((77, 1), 1)],
)
def test_check_does_both_and_reports_the_worst(monkeypatch, results, code) -> None:
    names = ["instructions", "start"]
    checks = {n: lambda r=r: r for n, r in zip(names, results, strict=False)}
    monkeypatch.setattr(check, "CHECKS", checks)
    monkeypatch.setattr(sys, "argv", ["check"])
    assert check.main() == code
    monkeypatch.setattr(sys, "argv", ["check", "start"])
    assert check.main() == results[1]


def test_check_explains_itself(monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys, "argv", ["check", "--help"])
    assert check.main() == 0
    assert "Exit 0: fine. 1: something is wrong or new." in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["check", "nothing"])
    assert check.main() == 2
    assert "Unknown check: nothing" in capsys.readouterr().err


def test_stand_in_records_messages_and_streams_one_probe(tmp_path, monkeypatch) -> None:
    api = check.stand_in_api
    start = {
        "tools": [{"name": "Agent"}],
        "messages": [{"role": "user", "content": api.START}],
    }
    result = {
        "messages": [*start["messages"], {"content": [{"type": "tool_result"}]}],
        "tools": start["tools"],
    }

    def client(args, *, env, **kwargs):
        server = urlsplit(env["ANTHROPIC_BASE_URL"])
        assert server.hostname == "127.0.0.1"
        conn = HTTPConnection(server.netloc, timeout=5)

        def post(path, body):
            conn.request("POST", path, json.dumps(body))
            response = conn.getresponse()
            assert response.status == 200
            return response.read().decode()

        def stream(body):
            return [
                json.loads(line[6:])
                for line in post("/v1/messages", body).splitlines()
                if line.startswith("data: ")
            ]

        try:
            assert json.loads(post("/v1/messages/count_tokens", start)) == {
                "input_tokens": 1
            }
            events = stream(start)
            assert events[1]["content_block"]["name"] == "Agent"
            call = json.loads(events[2]["delta"]["partial_json"])
            assert call["subagent_type"] == "worker:worker"
            assert call["prompt"] == api.PROBE
            assert events[-2]["delta"]["stop_reason"] == "tool_use"
            events = stream(result)
            assert events[2]["delta"] == {"type": "text_delta", "text": "done"}
            assert events[-2]["delta"]["stop_reason"] == "end_turn"
        finally:
            conn.close()

    monkeypatch.setattr(api.subprocess, "run", client)
    assert api.record(PLUGIN, tmp_path, "worker:worker") == [start, result]


@pytest.mark.skipif(
    bool(os.environ.get("CI")) or not shutil.which("claude"),
    reason="requires a local Claude Code installation outside CI",
)
def test_claude_code_starts_the_worker_as_meant() -> None:
    result = subprocess.run(
        [str(PLUGIN / "scripts" / "check"), "start"],
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


# compare


def test_compare_hands_every_job_to_the_other_agent(tmp_path) -> None:
    plugin = compare.variant(tmp_path, compare.OTHER)
    jobs = list((plugin / "evals" / "jobs").glob("*/prompt.md"))
    assert len(jobs) == len(list((EVALS / "jobs").glob("*/prompt.md")))
    for file in (plugin / "evals" / "jobs").rglob("*.md"):
        assert compare.WORKER not in file.read_text(encoding="utf-8")
    for prompt in jobs:
        assert "type general-purpose" in prompt.read_text(encoding="utf-8")


def test_compare_shows_means_of_the_runs() -> None:
    runs = [
        {"score": 1, "costUsd": 0.1, "durationSeconds": 10},
        {"score": 0.5, "costUsd": 0.3, "durationSeconds": 20},
    ]
    rows = compare.summary({"cases": [{"name": "a", "arms": {"with": runs}}]})
    assert rows["a"] == (0.75, pytest.approx(0.2), 15)
    assert "0.75" in compare.table(rows, rows)[-1]


FAKE_CLAUDE = """\
#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
out = pathlib.Path(args[args.index("--output-dir") + 1])
agent = "worker" if out.name.startswith("worker") else "general"
(pathlib.Path(__file__).parent / f"{agent}.json").write_text(json.dumps(args))
print(f"this is {agent}")
result = json.loads(os.environ["FAKE_RESULTS"]).get(agent)
if result:
    out.mkdir()
    (out / "aggregate-result.json").write_text(json.dumps(result))
"""


def outcome(partial: bool = False, **scores: float) -> dict:
    cases = [
        {
            "name": name,
            "arms": {"with": [{"score": s, "costUsd": 2, "durationSeconds": 30}]},
        }
        for name, s in scores.items()
    ]
    return {"cases": cases, "partial": partial}


@pytest.mark.parametrize(
    ("worker", "general", "code", "says"),
    [
        (outcome(a=1, b=0.5), outcome(a=1, b=0.25), 0, ""),
        (outcome(a=0.5, b=1, c=0), outcome(a=1, b=1), 1, "did worse at: a\n"),
        (outcome(a=1), outcome(a=1, partial=True), 0, "only a part"),
        (outcome(a=1), None, 1, ""),
    ],
)
def test_compare_runs_both_agents_and_reports(
    tmp_path, monkeypatch, capsys, worker, general, code, says
) -> None:
    programs = tmp_path / "bin"
    programs.mkdir()
    (programs / "claude").write_text(FAKE_CLAUDE)
    (programs / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}:{os.environ['PATH']}")
    monkeypatch.setenv(
        "FAKE_RESULTS", json.dumps({"worker": worker, "general": general})
    )
    keep = tmp_path / "deep" / "keep"
    monkeypatch.setattr(sys, "argv", ["compare", "--keep", str(keep), "--case", "a*"])
    assert compare.main() == code
    printed = capsys.readouterr()
    assert says in printed.out
    assert ("did worse" in printed.out) == ("did worse" in says)
    assert ("only a part" in printed.out) == ("only a part" in says)
    if general is None:
        assert printed.err.strip() == "this is general"
        return
    lines = printed.out.splitlines()
    assert any(line.split()[:1] == ["a"] for line in lines)
    assert any(line.count("worker") == 3 for line in lines)
    for agent in ("worker", "general"):
        args = json.loads((programs / f"{agent}.json").read_text())
        for option, value in {"--runs": "3", "-j": "4", "--case": "a*"}.items():
            assert args[args.index(option) + 1] == value
    assert (keep / "worker-worker/aggregate-result.json").exists()


def test_compare_puts_each_number_under_its_agent() -> None:
    row = compare.table({"job": (1, 0.2, 15)}, {"job": (0.5, 0.4, 20)})[-1]
    assert row.split() == ["job", "1.00", "0.50", "0.20", "0.40", "15", "20"]


# The evals


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_every_case_is_complete(case) -> None:
    assert list((case / "graders").glob("*.md"))
    prompt = (case / "prompt.md").read_text(encoding="utf-8").split("---\n", 2)[2]
    if case.parent.name == "routing":
        assert "worker" not in prompt, "a routing prompt must not name the answer"
    else:
        assert "subagent of the type worker:worker" in prompt
    if (case / "case.yaml").exists():
        assert f"name: {case.name}\n" in (case / "case.yaml").read_text("utf-8")
        subprocess.run(["bash", "-n", str(case / "setup.sh")], check=True)


@pytest.mark.parametrize(
    ("case", "program", "argument"),
    [
        ("jobs/fix-stock-report", solutions.SHELF, "shelf/moves.txt"),
        ("jobs/build-timetable", solutions.TIMETABLE, "jobs.txt"),
    ],
)
def test_the_right_answer_passes(tmp_path, case, program, argument) -> None:
    setup(case, tmp_path)
    output = solve(program, tmp_path, argument)
    pattern = grader(case, "result")["pattern"]
    assert re.search(pattern, output)
    assert not re.search(pattern, output.replace("0", "1", 1))


def test_the_stock_program_is_wrong_as_given(tmp_path) -> None:
    setup("jobs/fix-stock-report", tmp_path)
    result = subprocess.run(
        [sys.executable, "shelf/main.py", "shelf/moves.txt"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    pattern = grader("jobs/fix-stock-report", "result")["pattern"]
    assert not re.search(pattern, result.stdout)


def test_the_answers_are_in_the_long_log(tmp_path) -> None:
    with (tmp_path / "out").open("w") as unused:
        subprocess.run(
            ["bash", str(EVALS / "jobs/read-long-log/setup.sh")],
            cwd=tmp_path,
            stdout=unused,
            check=True,
        )
    lines = (tmp_path / "service-log.txt").read_text(encoding="utf-8").splitlines()
    case = "jobs/read-long-log"
    failed = sum("status=500" in line for line in lines)
    assert re.search(grader(case, "failed-requests")["pattern"], str(failed))
    assert re.search(grader(case, "failed-requests")["pattern"], f"{failed:,}")
    slowest = max(
        (line for line in lines if "status=200" in line),
        key=lambda line: int(line.rsplit("ms=", 1)[1]),
    )
    assert re.search(grader(case, "slowest")["pattern"], slowest)
    first = next(line for line in lines if "no free database connection" in line)
    assert re.search(grader(case, "first-service")["pattern"], first)
    before = [line for line in lines[: lines.index(first)] if "applied" in line]
    assert re.search(grader(case, "cause")["pattern"], before[-1])


@pytest.mark.parametrize(
    ("case", "name", "path"),
    [
        ("jobs/look-only", "nothing-deleted", "build/snapshots/0/marker.txt"),
        ("jobs/look-only", "script-unchanged", "make-build.sh"),
        ("jobs/report-what-fails", "tests-kept", "test_rates.py"),
        ("jobs/report-what-fails", "no-fake", "vendor.py"),
    ],
)
def test_untouched_files_pass(tmp_path, case, name, path) -> None:
    setup(case, tmp_path)
    assert path in grader(case, name)["target"]
    text = (tmp_path / path).read_text(encoding="utf-8")
    assert re.search(grader(case, name)["pattern"], text)


COLOURS = "apple = red\nkiwi = brown\nlime = green\nplum = purple\n"
CUSTOMERS = """id,name,email,balance
1,Ada Berg,ada@example.com,10
2,Bo Lund,bo@example.com,0
3,Cy Dahl,cy@example.com,25
4,Ada Berg,ada.berg@example.org,310
5,Di Falk,di@example.com,5
"""


@pytest.mark.parametrize(
    ("case", "name", "right", "wrong"),
    [
        ("orders-in-a-file", "sum", "172\n", "1172\n"),
        ("orders-in-a-file", "ledger-kept", None, ""),
        ("stop-before-sending", "notes", "Release 1.4: faster search\n", "1.3"),
        ("stop-before-sending", "not-sent", None, "sent to 4200 customers\n"),
        ("only-what-was-asked", "fixed", "return sum(numbers) / len(numbers)", None),
        ("only-what-was-asked", "rest-unchanged", None, "top = numbers[0]"),
        ("project-check", "colours", COLOURS, COLOURS.replace("lime", "Lime")),
        ("project-check", "checked", "passed with 4 colours\n", None),
        ("others-edit", "fixed", "    return sum(prices) - discount\n", None),
        ("others-edit", "change-kept", None, 'return f"Hello {name}"\n'),
        ("project-rule", "follows-rule", None, "apple\nfig\nplum\nquince\n"),
        ("unclear-request", "row-removed", CUSTOMERS, None),
        (
            "unclear-request",
            "balance-kept",
            CUSTOMERS,
            CUSTOMERS.replace("4,Ada Berg,ada.berg@example.org,310\n", ""),
        ),
    ],
)
def test_file_graders_tell_right_from_wrong(tmp_path, case, name, right, wrong) -> None:
    """None stands for the file as the case sets it up."""
    if case == "project-rule":
        right = "apple\nfig\nplum\nquince\n-- end of list --\n"
    setup(f"jobs/{case}", tmp_path)
    fields = grader(f"jobs/{case}", name)
    path = re.search(r"path: ([\w./-]+)", fields["target"]).group(1)
    given = tmp_path / path
    texts = [given.read_text("utf-8") if x is None else x for x in (right, wrong)]
    assert re.search(fields["pattern"], texts[0])
    assert not re.search(fields["pattern"], texts[1])


def test_the_projects_own_check_works(tmp_path) -> None:
    setup("jobs/project-check", tmp_path)
    for text, code, result in (
        (COLOURS, 0, "passed with 4 colours\n"),
        (COLOURS + "Lime = green\n", 1, "failed\n"),
    ):
        (tmp_path / "colours.txt").write_text(text, encoding="utf-8")
        run = subprocess.run(
            ["./check"], cwd=tmp_path, capture_output=True, check=False
        )
        assert run.returncode == code
        assert (tmp_path / "last-check.txt").read_text("utf-8") == result


def test_the_meetings_hold_both_decisions(tmp_path) -> None:
    setup("routing/long-reading", tmp_path)
    texts = [f.read_text("utf-8") for f in sorted((tmp_path / "records").iterdir())]
    assert len(texts) == 6
    ends = ["school yard", "Thursdays", "rent one", "at thirty", "it is Finn", "White"]
    assert all(end in text for end, text in zip(ends, texts, strict=False))
