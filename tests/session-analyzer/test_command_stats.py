import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "session-analyzer" / "lib"))
import command_stats as stats
from test_session_analyzer_flow import (
    config_for,
    load_analyzer,
    run_analyzer,
    write_jsonl,
)


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("cd x && git -C /a/b status --short | head -5", ["git status", "head"]),
        ("cd /somewhere", ["cd"]),
        ("FOO=secret timeout -k 5 540 devtools/validate", ["devtools/validate"]),
        ("sudo -n apt-get update", ["apt-get update"]),
        ("find . | xargs -n 1 -P 4 python3 tools/x.py", ["find", "python3 tools/x.py"]),
        ("python3 - <<'E'\nrm -rf x\nE\nls", ["python3 (inline)", "ls"]),
        ("cat <<EOF > f\nnever\nclosed", ["cat"]),
        ("bash -lc 'npm run build && npm test'", ["npm run build", "npm test"]),
        ("until grep -q x log; do sleep 2; done", ["grep", "sleep"]),
        ("timeout 590 tail -n 0 -f out.log", ["tail -f"]),
        ("tail -5 file.log", ["tail"]),
        ("uv run --with foo pytest -q", ["uv run pytest"]),
        ("python3 -m pytest tests", ["python3 -m pytest"]),
        ("gh pr view 12 --json x", ["gh pr view"]),
        ("docker compose -f a.yml up -d", ["docker compose up"]),
        ("rev=$(git rev-parse HEAD); /home/user/bin/tool x", ["git rev-parse", "tool"]),
        ("[ -f x ] || exit 1", ["test"]),
        ("echo 'a; b' # git push", ["echo"]),
        ("AbCd1234efgh5678IJKL90 x", ["(other)"]),
        ("git abcdef0123456789abcdef01", ["git"]),
        ("ls 'unclosed", ["ls"]),
        ("find . ( -name a )", ["find"]),
    ],
)
def test_commands_are_named_without_their_arguments(text, names):
    assert stats.command_names(text) == names


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("PreToolUse:Bash hook error: Do not use absolute paths in commands. Use x", ("refused", "hook: no absolute paths")),
        ("Do not use $() or backticks in commands.", ("refused", "hook: no $() or backticks")),
        ("The user doesn't want to proceed with this tool use.", ("refused", "you said no")),
        ("Permission for this action was denied by the Claude Code auto mode classifier.", ("refused", "auto mode")),
        ("Permission to use Bash has been denied.", ("refused", "permission rule")),
        ("ls in '/x' needs approval.", ("refused", "needed approval")),
        ("<tool_use_error>Cancelled: parallel tool call Bash(ls) errored", ("cancelled", "")),
        ("<tool_use_error>File has not been read yet. Read it first", ("failed", "file not read first")),
        ("Exit code 1\n3 failed, 2 passed", ("failed", "tests or checks failed")),
        # What a command prints is not a refusal.
        ("Exit code 1\nPermission to use Bash has been denied.", ("failed", "exit code 1")),
        ("Exit code 127\nfoo: command not found", ("failed", "command not found")),
        ("Exit code 143\nCommand timed out after 2m", ("timeout", "timed out or stopped")),
        ("", ("failed", "failed without a reason")),
    ],
)  # fmt: skip
def test_outcomes(text, expected):
    assert stats.outcome_of(text, True) == expected


def test_no_match_is_not_a_failure():
    assert stats.outcome_of("Exit code 1", True, names=["cat", "rg"]) == ("ok", "")
    assert stats.outcome_of("Exit code 2", True, names=["rg"])[0] == "failed"
    assert stats.outcome_of("Exit code 1", True, names=["rg", "pytest"])[0] == "failed"


@pytest.mark.parametrize(
    ("text", "outcome"),
    [
        ("timeout 590 tail -n 0 -f job.log", "ok"),
        ("timeout 540 bash -c 'until grep -q x log; do sleep 2; done'", "ok"),
        ("timeout 60 make test", "timeout"),
        ("sleep 5; timeout 60 make test", "timeout"),
        ("timeout 5 grep -r x /", "timeout"),
    ],
)
def test_a_wait_that_reaches_its_limit_did_not_fail(text, outcome):
    names = stats.command_names(text)
    assert stats.outcome_of("Exit code 124", True, names=names)[0] == outcome


@pytest.mark.parametrize(
    ("cwd", "label"),
    [
        ("/home/user/code/app/src/deep", "app"),
        ("/home/user/.t3/worktrees/app/t3-1", "app"),
        ("/home/user/code/app/.claude/worktrees/x", "app"),
        ("C:\\Users\\user\\code\\app", "app"),
        ("/home/user", "(home)"),
        ("/home/user/code", "code"),
        ("/tmp/x", "tmp"),
        (None, "(unknown)"),
    ],
)
def test_folder_labels(cwd, label):
    assert stats.folder_label(cwd) == label


def test_codex_scripts_and_results():
    script = 'text(await tools.exec_command({cmd:"git status\\nls", workdir: "/x"}))'
    assert stats.codex_command("exec", script) == ("Bash", "git status\nls")
    helper = 'await eval(load("r"))(`git log; ls`)'
    assert stats.codex_command("exec", helper) == ("Bash", "git log; ls")
    prefixed = "tools.exec_command({cmd:load('p')+`python3 a.py`})"
    assert stats.codex_command("exec", prefixed) == ("Bash", "python3 a.py")
    assert stats.codex_command("exec", "await tools.view({})") == ("view", None)
    assert stats.codex_command("shell", '{"command":["bash","-lc","ls -l"]}') == (
        "Bash",
        "ls -l",
    )
    text = 'Script completed\nWall time 2.5 seconds\nOutput:\n{"exit_code":3}'
    result = stats.codex_result(text, False)
    assert (result["failed"], result["code"], result["seconds"]) == (True, 3, 2.5)
    # The header names the code, whatever the command printed.
    text = 'Process exited with code 2\nOutput:\n{"exit_code":1}'
    assert stats.codex_result(text, True)["code"] is None
    assert stats.outcome_of(text, True, None, ["rg"]) == ("failed", "exit code 2")


def record(log, key, command, seconds, text="", failed=False, session="s"):
    begin = datetime(2026, 2, 3, 12, tzinfo=timezone.utc)
    log.start(
        key,
        host="h",
        harness="claude-code",
        session=session,
        day="2026-02-03",
        cwd="/home/user/code/app",
        tool="Bash",
        command=command,
        started=begin,
    )
    log.finish(key, text=text, failed=failed, ended=begin + timedelta(seconds=seconds))


def test_a_chain_goes_to_its_slowest_command_and_repeats_are_counted():
    log = stats.CommandLog()
    record(log, 1, "git status", 1)
    record(log, 2, "make test", 60)
    record(log, 3, "git status && make test", 50, "Exit code 2", True)
    record(log, 4, "git status && make test", 40, "Exit code 2", True)
    record(log, 5, "git status && make test", 30)
    record(log, 6, "git status && make test", 5, "Exit code 2", True, session="other")
    record(log, 7, "sleep 9999", 9999)
    rows = {(row.name, row.outcome): row for row in log.rows()}
    failed = rows["make test", "failed"]
    assert (failed.runs, failed.retries) == (3, 1)
    assert sorted(json.loads(failed.seconds)) == [5, 40, 50]
    assert rows["git status", "part"].runs == 4
    assert rows["git status", "ok"].runs == 1
    assert rows["sleep", "ok"].seconds == "[]"


@pytest.mark.parametrize(
    ("between", "repeats"),
    [
        (None, 1),
        ("grep -n x log 2>&1 >/dev/null | head", 1),
        ("sed -n 1,5p a.py", 1),
        ("sed -i s/a/b/ a.py", 0),
        ("cat b.py > a.py", 0),
        ("python3 fix.py", 0),
    ],
)
def test_a_repeat_after_a_change_is_not_blind(between, repeats):
    log = stats.CommandLog()
    record(log, 1, "make test", 5, "Exit code 2", True)
    if between:
        record(log, 2, between, 1)
    record(log, 3, "make test", 5, "Exit code 2", True)
    assert sum(row.retries for row in log.rows()) == repeats


def test_commands_report_from_an_archive(tmp_path):
    archive, data = tmp_path / "archive", tmp_path / "data"
    log = archive / "hosts/example/projects/-home-user-code-app/thread.jsonl"
    rows = []

    def call(number, minute, name, arguments, text, error=False, day=3):
        stamp = f"2026-02-{day:02d}T12:{minute:02d}"
        base = {"cwd": "/home/user/code/app", "sessionId": "thread"}
        use = {"type": "tool_use", "id": number, "name": name, "input": arguments}
        result = {
            "type": "tool_result",
            "tool_use_id": number,
            "is_error": error,
            "content": text,
        }
        rows.append(
            {**base, "type": "assistant", "timestamp": f"{stamp}:00Z", "message": {"content": [use]}}
        )  # fmt: skip
        rows.append(
            {**base, "type": "user", "timestamp": f"{stamp}:30Z", "message": {"content": [result]}}
        )  # fmt: skip

    call("a", 1, "Bash", {"command": "make test TOKEN=PRIVATE_ARG"}, "fine")
    call("b", 2, "Bash", {"command": "make test"}, "Exit code 2\nPRIVATE_OUT", True)
    call("c", 3, "Bash", {"command": "cd /private/x"}, "PreToolUse:Bash hook error: Do not use cd. PRIVATE", True)  # fmt: skip
    call("d", 4, "Edit", {"file_path": "/private/f"}, "File has not been read yet.", True)  # fmt: skip
    write_jsonl(log, rows)
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    window = ("--days", "1", "--end-date", "2026-02-03")
    text = run_analyzer(config, "commands", *window).stdout
    assert "3 shell calls took 1m 00s. 30s went to calls that failed" in text
    assert "1 failed, 0 timed out, 1 were refused" in text
    assert "hook: no cd (100%)" in text
    assert "file not read first (100%)" in text
    assert "app (claude-code)" in text
    detail = run_analyzer(config, "commands", *window, "--command", "make test").stdout
    assert "2 uses, 2 as the main command" in detail
    assert "exit code 2" in detail
    weekly = run_analyzer(config, "report", *window).stdout
    assert "Most refused:" in weekly
    with sqlite3.connect(data / "sessions.db") as conn:
        dump = "\n".join(conn.iterdump())
        assert "PRIVATE" not in dump and "/private" not in dump
        # An index from before commands were tracked asks for a sync.
        conn.execute("DELETE FROM meta WHERE key='commands_indexed'")
    conn.close()
    old = run_analyzer(config, "commands", *window, check=False)
    assert old.returncode == 2 and "sync" in old.stderr
    assert "sync` first" in run_analyzer(config, "report", *window).stdout


def test_indexing_works_without_shared_memory(tmp_path, monkeypatch):
    analyzer = load_analyzer()
    archive = Path(__file__).parents[1] / "fixtures" / "archive"
    profile = analyzer.profile_lib.DEFAULT_PROFILE
    arguments = (archive, profile, tmp_path / "no-rules")
    together = analyzer.scan_archive(*arguments)

    def denied(_workers):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(analyzer, "ProcessPoolExecutor", denied)
    assert analyzer.scan_archive(*arguments) == together
    assert together.coverage
