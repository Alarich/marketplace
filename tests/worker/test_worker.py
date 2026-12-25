"""Tests for the worker plugin: its checks, its comparison and the graders of its evals."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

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


def test_our_own_part_stays_short() -> None:
    copied, ours = check.worker_text()
    assert len(" ".join(ours).split()) < 80
    assert any(line.startswith("# Working as a subagent") for line in copied)


def test_unwanted_tools_are_off() -> None:
    head = check.AGENT.read_text(encoding="utf-8").split("---\n")[1]
    off = re.search(r"^disallowedTools: (.*)$", head, re.M).group(1).split(", ")
    assert set(off) == {"Skill", "Agent", "ReportFindings", "ListAgents", "mcp__*"}


# check instructions


def session(home: Path, lines: list[str], model: str = "claude-opus-5-6") -> None:
    folder = home / "projects" / "p" / "s" / "subagents"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"agent-{model}.jsonl"
    shape = {"system": [{"type": "text", "text": "\n".join(lines)}]}
    entries = [
        {"type": "api-request-shape", "version": "9.1.0", "shape": shape},
        {"type": "assistant", "message": {"model": model}},
    ]
    file.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    meta = {"agentType": "general-purpose", "isBuiltIn": True}
    file.with_suffix(".meta.json").write_text(json.dumps(meta), encoding="utf-8")


@pytest.mark.parametrize(
    ("change", "code", "says"),
    [
        (lambda lines: [*lines, "Notes:"], 0, "same as Claude Code 9.1.0"),
        (lambda lines: [*lines, "Always whistle."], 1, "now also says: Always whistle"),
        (lambda lines: lines[1:], 1, "no longer says"),
    ],
)
def test_check_compares_with_the_newest_session(
    tmp_path, monkeypatch, capsys, change, code, says
) -> None:
    lines = [
        line.replace("Opus 5.6 and Sonnet 5.6 included", "Opus 5.6 included")
        for line in check.worker_text()[0]
    ]
    session(tmp_path, change(lines))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert check.check_instructions() == code
    assert says in capsys.readouterr().out


def test_check_without_sessions_says_so(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert check.check_instructions() == check.NOTHING
    assert "no session" in capsys.readouterr().out


# check start


def request_body(**changes) -> dict:
    copied, ours = check.worker_text()
    body = {
        "tools": [{"name": name} for name in check.WANTED],
        "system": [{"type": "text", "text": "\n".join([*copied, *ours])}],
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


@pytest.mark.skipif(not shutil.which("claude"), reason="claude is not installed")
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


def test_the_meetings_hold_both_decisions(tmp_path) -> None:
    setup("routing/long-reading", tmp_path)
    texts = [f.read_text("utf-8") for f in sorted((tmp_path / "records").iterdir())]
    assert len(texts) == 6
    ends = ["school yard", "Thursdays", "rent one", "at thirty", "it is Finn", "White"]
    assert all(end in text for end, text in zip(ends, texts))
