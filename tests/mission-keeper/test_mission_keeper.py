from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MISSION_KEEPER = ROOT / "mission-keeper" / "bin" / "mission-keeper"
PYTHON_ENTRY = MISSION_KEEPER.with_suffix(".py")
CONFIG_REFERENCE = (
    ROOT
    / "mission-keeper"
    / "skills"
    / "mission-keeper"
    / "references"
    / "configuration.md"
)
FIXTURES = ROOT / "tests" / "fixtures" / "mission-keeper"
SESSION = "test-session-1"


def load_mission_keeper():
    loader = importlib.machinery.SourceFileLoader(
        "mission_keeper_cli", str(PYTHON_ENTRY)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


mk = load_mission_keeper()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", str(tmp_path / "config-home"))
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(tmp_path / "data-home"))
    monkeypatch.delenv("MISSION_KEEPER_CONFIG", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    for name in ("COPILOT_CLI", "COPILOT_PROJECT_DIR", "COPILOT_PLUGIN_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))


# What a checker prints for an alert that both fixture logs prove.
ALERT_ANSWER = """Reading the log.
ASKED: "ship the widget"
SEEN: "run the tests"
GAP: The widget is not shipped.
DO: Ship it."""
GAP = "The gap: The widget is not shipped."
ALERT = f"cat <<'EOF'\n{ALERT_ANSWER}\nEOF"


def script(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body + "\n")
    path.chmod(0o755)
    return path


def fake_checker(tmp_path: Path, body: str) -> Path:
    return script(tmp_path / "fake-checker", body)


def write_config(tmp_path: Path, checker_path: Path, **overrides) -> Path:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Judge the session.\n", encoding="utf-8")
    config = {
        "interval_min": 0,
        "data_dir": str(tmp_path / "data"),
        "prompt_path": str(prompt),
        "checker": {"argv": [str(checker_path), "-p", "{prompt}"], "timeout_sec": 10},
    }
    config.update(overrides)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def make_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return project


def run_cli(*args: str, stdin: str = "", tool: Path = MISSION_KEEPER):
    return subprocess.run(
        [str(tool), *args],
        input=stdin,
        text=True,
        capture_output=True,
        env=dict(os.environ),
        check=False,
        timeout=60,
    )


def event(project: Path, session: str = SESSION, **extra) -> str:
    payload = {
        "session_id": session,
        "transcript_path": str(FIXTURES / "session.jsonl"),
        "cwd": str(project),
        **extra,
    }
    return json.dumps(payload)


def run_hook(config: Path, project: Path, **extra):
    return run_cli("--config", str(config), "hook", stdin=event(project, **extra))


def session_dir(tmp_path: Path) -> Path:
    return tmp_path / "data" / "sessions" / SESSION


def age_stamp(tmp_path: Path, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(session_dir(tmp_path) / mk.STAMP_NAME, (then, then))


def run_dirs(tmp_path: Path) -> list[Path]:
    root = tmp_path / "data" / "runs" / SESSION
    return sorted(root.iterdir()) if root.is_dir() else []


def write_jsonl(path: Path, entries: list) -> Path:
    lines = [
        entry if isinstance(entry, str) else json.dumps(entry) for entry in entries
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def asked(session: mk.Session) -> list[str]:
    return [item.text for item in session.asked()]


def kinds(session: mk.Session) -> list[tuple[str, str]]:
    return [(item.kind, item.text) for item in session.items]


def user(content, **extra) -> dict:
    return {"type": "user", "message": {"role": "user", "content": content}, **extra}


def assistant(*blocks: dict, sidechain: bool = False) -> dict:
    return {
        "type": "assistant",
        "isSidechain": sidechain,
        "message": {"role": "assistant", "content": list(blocks)},
    }


def goal(args: str) -> dict:
    return user(
        "<command-name>/goal</command-name>\n"
        "            <command-message>goal</command-message>\n"
        f"            <command-args>{args}</command-args>"
    )


def attachment(**data) -> dict:
    return {"type": "attachment", "isSidechain": False, "attachment": data}


def queued(prompt: str, kind: str = "human") -> dict:
    return attachment(type="queued_command", prompt=prompt, origin={"kind": kind})


def bash(command: str) -> dict:
    return {"type": "tool_use", "name": "Bash", "input": {"command": command}}


def read(tmp_path: Path, entries: list) -> mk.Session:
    path = write_jsonl(tmp_path / "session.jsonl", entries)
    return mk.read_session(path)


# Interval gating and locking


def test_first_event_starts_clock_then_interval_gates(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, ALERT)
    config = write_config(tmp_path, checker, interval_min=10)
    project = make_project(tmp_path)

    first = run_hook(config, project)
    assert (first.returncode, first.stderr) == (0, "")
    assert (session_dir(tmp_path) / mk.STAMP_NAME).is_file()
    assert run_dirs(tmp_path) == []

    within = run_hook(config, project)
    assert (within.returncode, within.stderr) == (0, "")
    assert run_dirs(tmp_path) == []

    age_stamp(tmp_path, 11 * 60)
    after = run_hook(config, project)
    assert after.returncode == mk.REWAKE_EXIT
    assert after.stderr.startswith("MISSION KEEPER:")
    assert GAP in after.stderr
    assert len(run_dirs(tmp_path)) == 1
    stamp_age = time.time() - (session_dir(tmp_path) / mk.STAMP_NAME).stat().st_mtime
    assert stamp_age < 60


def test_idle_gate_runs_python_when_state_or_event_changes(tmp_path, monkeypatch):
    checker = fake_checker(tmp_path, 'echo "ON TRACK"')
    config = write_config(tmp_path, checker, interval_min=10)
    project = make_project(tmp_path)
    calls = tmp_path / "python-calls"
    captured = tmp_path / "captured-event"
    spy = tmp_path / "python3"
    script(
        spy,
        f"echo call >> '{calls}'\ncat > '{captured}'\n"
        f"exec '{sys.executable}' \"$@\" < '{captured}'",
    )
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.delenv("MISSION_KEEPER_SKIP_GATE", raising=False)
    idle = event(project, hook_event_name="PostToolUse") + "\n \n"

    def hook(payload=idle):
        return run_cli("--config", str(config), "hook", stdin=payload)

    assert hook().returncode == 0
    assert captured.read_text() == idle
    assert (session_dir(tmp_path) / mk.GATE_NAME).is_file()
    assert calls.read_text().splitlines() == ["call"]
    assert hook().returncode == 0
    assert calls.read_text().splitlines() == ["call"]

    for kind in ("Stop", "UserPromptSubmit"):
        assert hook(event(project, hook_event_name=kind)).returncode == 0
    assert len(calls.read_text().splitlines()) == 3

    bad_event = idle + "\0"
    assert hook(bad_event).returncode == 0
    assert captured.read_bytes() == bad_event.encode()

    # A same-size edit with a preserved modification time still invalidates
    # the marker and the new interval makes the check due.
    before = config.stat()
    config.write_text(
        config.read_text().replace('"interval_min": 10', '"interval_min":  0')
    )
    os.utime(config, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert hook().returncode == 0
    assert len(run_dirs(tmp_path)) == 1
    assert len(calls.read_text().splitlines()) == 5

    config.write_text("{bad config")
    assert hook().returncode == 0
    assert (tmp_path / "data-home" / "mission-keeper" / mk.ERROR_NAME).is_file()


def test_idle_copilot_delivers_pending_and_honors_clock(tmp_path):
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT), interval_min=10)
    project = make_project(tmp_path)
    copilot_log(tmp_path)
    assert copilot_hook(config, project, "postToolUse").stdout == ""
    assert copilot_hook(config, project, "postToolUse").stdout == ""
    assert not run_dirs(tmp_path)
    age_stamp(tmp_path, 601)
    assert copilot_hook(config, project, "postToolUse").stdout == ""
    pending = session_dir(tmp_path) / mk.PENDING_NAME
    wait_for(pending)
    before = mk.stats(tmp_path / "data")
    assert before["alerts"] == {
        "generated": 1,
        "delivered": 0,
        "expired": 0,
        "unknown": 1,
        "unknown_generation": 0,
    }
    delivered = copilot_hook(config, project, "postToolUse")
    assert GAP in json.loads(delivered.stdout)["additionalContext"]
    assert mk.stats(tmp_path / "data")["alerts"]["delivered"] == 1
    (session_dir(tmp_path) / mk.ALERTS_NAME).unlink()
    age_stamp(tmp_path, 601)
    assert copilot_hook(config, project, "postToolUse").stdout == ""
    wait_for(pending)
    assert len(mk.saved_alerts(session_dir(tmp_path))) == 1
    stale = time.time() - 1500
    os.utime(pending, (stale, stale))
    assert copilot_hook(config, project, "postToolUse").stdout == ""
    assert mk.stats(tmp_path / "data")["alerts"]["expired"] == 1
    # An alert the agent never got may be raised again.
    assert mk.saved_alerts(session_dir(tmp_path)) == []


def test_stats_combines_new_checks_and_retained_run_facts(tmp_path):
    checker = fake_checker(tmp_path, ALERT)
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    data = tmp_path / "data"
    assert run_hook(config, project).returncode == 0
    first = run_hook(config, project)
    assert first.returncode == mk.REWAKE_EXIT
    first_id = mk.stats(data)["delivered_alerts"][0]["id"]
    assert f"Alert ID {first_id}" in first.stderr
    assert run_hook(config, project).returncode == 0  # a repeat
    script(
        checker,
        ALERT.replace("ship the widget", "widget by friday").replace(
            "run the tests", "Running the tests first"
        ),
    )
    assert run_hook(config, project).returncode == mk.REWAKE_EXIT
    assert mk.stats(data)["followup"] == {
        "on_track": 0,
        "other_verdict": 1,
        "unknown": 1,
    }
    script(checker, "echo 'No verdict here.'")
    assert run_hook(config, project).returncode == 0
    script(checker, 'echo "ON TRACK"')
    assert run_hook(config, project).returncode == 0
    script(checker, "exit 1")
    assert run_hook(config, project).returncode == 0
    (tmp_path / "prompt.md").unlink()
    assert run_hook(config, project).returncode == 0

    for i, verdict in enumerate(("OFF TRACK", "ON TRACK", None)):
        run = data / "runs" / "historical" / f"20000101-00000{i}-abcdefgh"
        run.mkdir(parents=True)
        if verdict:
            (run / mk.RUN_INFO_NAME).write_text('{"checker_seconds": 3.2}')
            (run / mk.VERDICT_NAME).write_text(f"VERDICT: {verdict}\nSynthetic text.")

    result = run_cli("stats", "--json", "--config", str(config))
    assert result.returncode == 0, result.stderr
    rows = json.loads(result.stdout)
    assert rows["checks"] == {
        "attempted": 10,
        "completed": 7,
        "failed": 2,
        "missing_verdict": 1,
        "unknown": 1,
    }
    assert rows["verdicts"] == {
        "ON TRACK": 2,
        "ALERT": 3,
        "UNPROVEN": 0,
        "REPEAT": 1,
        "OUTDATED": 0,
    }
    assert rows["alerts"] == {
        "generated": 2,
        "delivered": 2,
        "expired": 0,
        "unknown": 0,
        "unknown_generation": 2,
    }
    assert rows["checker_seconds"]["samples"] == 8
    assert rows["checker_seconds"]["unknown"] == 2
    assert rows["followup"] == {"on_track": 2, "other_verdict": 0, "unknown": 0}
    assert "Synthetic text" not in result.stdout
    assert SESSION not in result.stdout

    alert = rows["delivered_alerts"][0]["id"]
    assessment = ("--relevance", "false-alarm", "--correction", "not-corrected")
    assert (
        run_cli("--config", str(config), "assess", "bad", *assessment).returncode == 1
    )
    assert (
        run_cli("--config", str(config), "assess", alert, *assessment).returncode == 0
    )
    text = run_cli("--config", str(config), "stats").stdout
    assert "false-alarm=1" in text
    assert "not-corrected=1" in text
    assert mk.stats(data)["relevance"] == {
        "relevant": 0,
        "false-alarm": 1,
        "unknown": 1,
    }


def test_metrics_write_failure_preserves_the_hook_report(tmp_path, monkeypatch, capsys):
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT))
    project = make_project(tmp_path)
    run_hook(config, project)
    replace = mk.replace_state

    def failed_metric(path, text):
        if path.name in (mk.METRICS_NAME, mk.RECEIPT_NAME):
            raise OSError("metrics unavailable")
        replace(path, text)

    monkeypatch.setattr(mk, "replace_state", failed_metric)
    monkeypatch.setattr(mk, "read_event", lambda: json.loads(event(project)))
    assert mk.main(["--config", str(config), "hook"]) == mk.REWAKE_EXIT
    assert GAP in capsys.readouterr().err
    rows = mk.stats(tmp_path / "data")
    assert rows["checks"]["completed"] == 1
    assert rows["alerts"]["unknown_generation"] == 1


def test_model_fallback_and_provider_reset_survive_new_processes(tmp_path):
    models = tmp_path / "models"
    checker = fake_checker(
        tmp_path,
        f"echo \"$1\" >> '{models}'\n"
        "if [[ $1 == primary ]]; then\n"
        '  echo "429 Individual quota reached. Resets in 27h15m30s" >&2\n'
        '  exit 1\nfi\necho "ON TRACK"',
    )
    config = write_config(
        tmp_path,
        checker,
        checker={
            "argv": [str(checker), "{model}"],
            "model": "primary",
            "fallback_models": ["secondary", "tertiary"],
        },
    )
    project = make_project(tmp_path)
    assert run_hook(config, project).returncode == 0
    before = time.time()
    assert run_hook(config, project).returncode == 0
    assert run_hook(config, project).returncode == 0
    assert models.read_text().splitlines() == ["primary", "secondary", "secondary"]
    status = json.loads(run_cli("--config", str(config), "stats", "--json").stdout)
    blocked = status["health"]["backoff"]
    assert len(blocked) == 1 and blocked[0]["reason"] == "quota"
    assert blocked[0]["until"] >= before + 27 * 3600 + 15 * 60 + 30
    assert status["answered_models"]["checker"] == {"secondary": 2}
    for run in run_dirs(tmp_path):
        assert (
            json.loads((run / mk.RUN_INFO_NAME).read_text())["checker_model"]
            == "secondary"
        )
        assert (
            json.loads((run / mk.METRICS_NAME).read_text())["checker_model"]
            == "secondary"
        )
    config.write_text(config.read_text() + "\n")
    assert run_hook(config, project).returncode == 0
    assert models.read_text().splitlines()[-2:] == ["primary", "secondary"]


@pytest.mark.parametrize("failure", ["timeout", "bad answer"])
def test_model_does_not_fall_back_for_timeout_or_bad_answer(tmp_path, failure):
    models = tmp_path / "models"
    fake = fake_checker(
        tmp_path,
        f"echo \"$1\" >> '{models}'\n"
        + ("sleep 10" if failure == "timeout" else "echo 'unclassified output'"),
    )
    config = write_config(
        tmp_path,
        fake,
        checker={
            "argv": [str(fake), "{model}"],
            "model": "first",
            "fallback_models": ["second"],
            "timeout_sec": 1,
        },
    )
    project = make_project(tmp_path)
    run_hook(config, project)
    result = run_hook(config, project)
    assert result.returncode == 0
    assert models.read_text().splitlines() == ["first"]


def test_stale_errors_and_active_streak_keep_idle_gate_fast(tmp_path, monkeypatch):
    checker = fake_checker(tmp_path, 'echo "429 Individual quota reached" >&2; exit 1')
    config = write_config(tmp_path, checker, interval_min=10)
    project = make_project(tmp_path)
    calls = tmp_path / "python-calls"
    script(
        tmp_path / "python3", f"echo call >> '{calls}'\nexec '{sys.executable}' \"$@\""
    )
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("MISSION_KEEPER_ASYNC_HOOK", "1")
    global_error = tmp_path / "data" / mk.ERROR_NAME
    global_error.parent.mkdir()
    global_error.write_text("Old synthetic KeyError")
    old = time.time() - 172800
    os.utime(global_error, (old, old))

    def post():
        return run_hook(config, project, hook_event_name="PostToolUse")

    assert post().stdout == ""  # starts clock even with old diagnostics
    assert post().stdout == ""
    assert len(calls.read_text().splitlines()) == 1
    for _ in range(mk.NOTICE_THRESHOLD):
        age_stamp(tmp_path, 1200)
        assert post().stdout == ""
        before = calls.read_text()
        assert post().stdout == ""
        assert calls.read_text() == before
    assert (session_dir(tmp_path) / mk.CLAUDE_NOTICE_NAME).exists()
    assert global_error.exists()
    assert (session_dir(tmp_path) / mk.ERROR_NAME).exists()
    payload = event(project, hook_event_name="Stop")
    notice = run_cli("hook-notice", "--config", str(config), stdin=payload)
    assert "checks failing since" in json.loads(notice.stdout)["systemMessage"]
    assert "quota" in notice.stdout and "fallback_models" in notice.stdout
    assert run_cli("hook-notice", "--config", str(config), stdin=payload).stdout == ""
    before = calls.read_text()
    assert post().stdout == ""
    assert calls.read_text() == before
    result = run_cli("--config", str(config), "doctor", "--offline")
    assert "Failure streak 3 (quota)" in result.stdout
    assert "Backoff for checker" in result.stdout
    assert "Saved error last-error" in result.stdout
    stats = json.loads(run_cli("--config", str(config), "stats", "--json").stdout)
    assert stats["unknown_reasons"]["provider backoff"] == 2
    assert len(list((tmp_path / "data" / "runs" / SESSION).glob("*/prompt.md"))) == 3


def test_cached_tool_only_used_when_path_lookup_fails(tmp_path, monkeypatch):
    fake = fake_checker(tmp_path, 'echo "ON TRACK"')
    tool = tmp_path / "copilot"
    fake.rename(tool)
    config = write_config(tmp_path, tool, checker={"argv": ["copilot"]})
    project = make_project(tmp_path)
    path = os.environ["PATH"]
    monkeypatch.setenv("PATH", str(tmp_path))
    (tmp_path / "python3").symlink_to(sys.executable)
    (tmp_path / "bash").symlink_to("/bin/bash")
    run_hook(config, project)
    assert run_hook(config, project).returncode == 0
    assert (tmp_path / "data" / "tool-paths" / "copilot.json").is_file()
    isolated = tmp_path / "isolated"
    isolated.mkdir()
    (isolated / "python3").symlink_to(sys.executable)
    (isolated / "bash").symlink_to("/bin/bash")
    monkeypatch.setenv("PATH", str(isolated))
    assert run_hook(config, project).returncode == 0
    assert len([p for p in run_dirs(tmp_path) if (p / mk.VERDICT_NAME).is_file()]) == 2
    tool.unlink()
    for _ in range(mk.NOTICE_THRESHOLD - 1):
        assert run_hook(config, project).stdout == ""
    result = run_hook(config, project)
    assert result.returncode == 0
    assert "missing from PATH" in json.loads(result.stdout)["systemMessage"]
    assert run_hook(config, project).stdout == ""
    monkeypatch.setenv("PATH", path)


def test_copilot_failure_notice_waits_for_a_nonblocking_event(tmp_path):
    checker = fake_checker(tmp_path, 'echo "429 Individual quota reached" >&2; exit 1')
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    copilot_log(tmp_path)
    copilot_hook(config, project, "PostToolUse")
    folder = session_dir(tmp_path)
    for count in range(1, mk.NOTICE_THRESHOLD + 1):
        assert copilot_hook(config, project, "PostToolUse").stdout == ""
        deadline = time.monotonic() + 5
        while mk.metric_json(folder / mk.FAILURE_NAME).get("count", 0) < count:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        # Wait for the worker to finish publishing its state before another hook.
        with (folder / mk.LOCK_NAME).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
    assert (folder / mk.NOTICE_NAME).is_file()
    stopped = copilot_hook(config, project, "Stop")
    assert stopped.returncode == 0 and stopped.stdout == ""
    result = copilot_hook(config, project, "UserPromptSubmit")
    assert result.returncode == 0
    assert "checks failing since" in json.loads(result.stdout)["additionalContext"]
    assert "checks failing since" in result.stderr
    assert copilot_hook(config, project, "UserPromptSubmit").stdout == ""


def test_held_lock_makes_second_call_skip(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, ALERT)
    config = write_config(tmp_path, checker, interval_min=1)
    project = make_project(tmp_path)
    run_hook(config, project)
    age_stamp(tmp_path, 120)
    stamp_before = (session_dir(tmp_path) / mk.STAMP_NAME).stat().st_mtime

    with (session_dir(tmp_path) / mk.LOCK_NAME).open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        blocked = run_hook(config, project)

    assert (blocked.returncode, blocked.stderr) == (0, "")
    assert run_dirs(tmp_path) == []
    assert (session_dir(tmp_path) / mk.STAMP_NAME).stat().st_mtime == stamp_before

    released = run_hook(config, project)
    assert released.returncode == mk.REWAKE_EXIT


def test_claim_holds_lock_until_closed(tmp_path: Path) -> None:
    folder = tmp_path / "session"
    assert mk.claim(folder, 0) is None
    handle = mk.claim(folder, 0)
    assert handle is not None
    assert mk.claim(folder, 0) is None
    handle.close()
    second = mk.claim(folder, 0)
    assert second is not None
    second.close()


def test_hook_runs_in_any_project(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, ALERT)
    config = write_config(tmp_path, checker)
    bare = tmp_path / "bare"
    bare.mkdir()
    run_hook(config, bare)
    result = run_hook(config, bare)
    assert result.returncode == mk.REWAKE_EXIT, result.stderr


def test_doctor_reports_the_checker(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, "true")
    config = write_config(tmp_path, checker, prompt_path=None)
    result = run_cli("--config", str(config), "doctor")
    assert result.returncode == 0, result.stdout
    assert f"ok   checker command: {checker} (custom argv)" in result.stdout
    assert f"ok   prompt: {mk.DEFAULT_PROMPT_PATH}" in result.stdout


def test_offline_doctor_skips_provider_probes(tmp_path, monkeypatch, capsys):
    checker = fake_checker(tmp_path, "exit 0")
    config = write_config(tmp_path, checker)
    calls = []
    monkeypatch.setattr(mk, "doctor_byok", calls.append)

    assert mk.main(["--config", str(config), "doctor", "--offline"]) == 0
    assert calls == []
    assert "BYOK endpoint probes skipped" in capsys.readouterr().out

    assert mk.main(["--config", str(config), "doctor"]) == 0
    assert len(calls) == 1


def path_with(tmp_path: Path, *tools: str) -> str:
    """A PATH holding stand-ins for the named model CLIs only."""
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    if not (folder / "python3").exists():
        (folder / "python3").symlink_to(sys.executable)
    for tool in tools:
        path = folder / tool
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o755)
    return str(folder)


@pytest.mark.parametrize("tool", ["copilot", "claude", "codex"])
def test_doctor_shows_tool_and_models_per_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    monkeypatch.setenv("PATH", path_with(tmp_path, "copilot", "claude", "codex"))
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({"tool": tool, "checker": {"model": "big-model"}}), encoding="utf-8"
    )
    result = run_cli("--config", str(config), "doctor")
    assert result.returncode == 0, result.stdout
    lines = result.stdout.splitlines()
    assert (
        f"ok   tool: {tool} at {tmp_path / 'bin' / tool} "
        "(installed: copilot, claude, codex)" in lines
    )
    assert "ok   checker model: big-model" in lines
    assert not any("command:" in line for line in lines)


def test_doctor_rejects_nonexecutable_custom_command(tmp_path: Path) -> None:
    checker = tmp_path / "fake-checker"
    checker.write_text("#!/usr/bin/env bash\n")
    config = write_config(tmp_path, checker)

    result = run_cli("--config", str(config), "doctor")

    assert result.returncode == 1
    assert (
        f"FAIL checker command unavailable or not executable: {checker}"
        in result.stdout
    )


def test_doctor_fails_when_the_tool_is_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", path_with(tmp_path, "claude"))
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({"tool": "codex", "checker": {"model": mk.EXAMPLE_MODEL}}),
        encoding="utf-8",
    )
    result = run_cli("--config", str(config), "doctor")
    assert result.returncode == 1
    assert "FAIL tool: codex is not installed (installed: claude)" in result.stdout
    assert "FAIL checker.model is still the example value" in result.stdout


def test_unknown_tool_is_a_config_error(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"tool": "vim"}), encoding="utf-8")
    result = run_cli("--config", str(config), "doctor")
    assert result.returncode == 1
    assert "tool must be one of copilot, claude, codex" in result.stderr


def byok_config(model: str, argv0: str = "copilot") -> dict:
    config = mk.merge(
        mk.DEFAULTS, {"checker": {"argv": [argv0, "-p", "{prompt}"], "model": model}}
    )
    return config


def test_doctor_checks_byok_provider_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    copilot_home = tmp_path / "copilot-home"
    copilot_home.mkdir()
    monkeypatch.setenv("COPILOT_HOME", str(copilot_home))
    up, down = 12345, 12346

    def fake_connection(address, timeout):
        assert timeout == 2.0
        if address == ("127.0.0.1", up):
            return nullcontext()
        assert address == ("127.0.0.1", down)
        raise ConnectionRefusedError

    monkeypatch.setattr(socket, "create_connection", fake_connection)
    (copilot_home / "providers.json").write_text(
        json.dumps(
            {
                "providers": [
                    {"name": "proxy", "baseUrl": f"http://127.0.0.1:{up}/v1"},
                    {"name": "stopped", "baseUrl": f"http://127.0.0.1:{down}/v1"},
                    {
                        "name": "keyed",
                        "baseUrl": f"http://u:secret@127.0.0.1:{up}/v1?key=secret",
                    },
                    {"name": "badport", "baseUrl": "http://127.0.0.1:99999/v1"},
                ]
            }
        )
    )
    mk.doctor_byok(byok_config("proxy/example-model"))
    mk.doctor_byok(byok_config("stopped/example-model"))
    mk.doctor_byok(byok_config("keyed/example-model"))
    mk.doctor_byok(byok_config("badport/example-model"))
    # Not a provider id, an unknown provider, or not Copilot: no probe.
    mk.doctor_byok(byok_config("auto"))
    mk.doctor_byok(byok_config("vendor/example-model"))
    mk.doctor_byok(byok_config("stopped/example-model", argv0="claude"))
    out = capsys.readouterr().out.splitlines()
    # Only scheme, host and port are shown: doctor output lands in transcripts.
    assert out == [
        f"ok   checker model proxy/example-model: provider proxy answers at http://127.0.0.1:{up}",
        f"warn checker model stopped/example-model: provider stopped at http://127.0.0.1:{down} "
        "is not answering; checks will fail until it is running",
        f"ok   checker model keyed/example-model: provider keyed answers at http://127.0.0.1:{up}",
        "warn checker model badport/example-model: provider badport at http://127.0.0.1 "
        "is not answering; checks will fail until it is running",
    ]
    assert not any("secret" in line for line in out)


# Delivery


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ('echo "broken" >&2\nexit 3', "checker exited 3: broken"),
        ("exit 0", "checker returned no text"),
        ("exec sleep 30", "timed out"),
    ],
)
def test_checker_failure_is_silent_and_recorded(
    tmp_path: Path, body: str, error: str
) -> None:
    checker = fake_checker(tmp_path, body)
    config = write_config(tmp_path, checker)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["checker"]["timeout_sec"] = 1
    config.write_text(json.dumps(data), encoding="utf-8")
    project = make_project(tmp_path)
    run_hook(config, project)

    result = run_hook(config, project)

    assert (result.returncode, result.stderr) == (0, "")
    assert error in (session_dir(tmp_path) / mk.ERROR_NAME).read_text(encoding="utf-8")
    failed_run = run_dirs(tmp_path)[0]
    info = json.loads((failed_run / mk.RUN_INFO_NAME).read_text(encoding="utf-8"))
    assert error in info["checker_error"]
    assert not (failed_run / mk.VERDICT_NAME).exists()
    with (session_dir(tmp_path) / mk.LOCK_NAME).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_unremovable_error_file_does_not_hide_verdict(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT))
    project = make_project(tmp_path)
    run_hook(config, project)
    error = session_dir(tmp_path) / mk.ERROR_NAME
    error.mkdir()

    result = run_hook(config, project)

    assert result.returncode == mk.REWAKE_EXIT
    assert GAP in result.stderr
    assert error.is_dir()


def test_success_clears_previous_error(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, 'echo "ON TRACK"')
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    run_hook(config, project)
    (session_dir(tmp_path) / mk.ERROR_NAME).write_text("old\n", encoding="utf-8")

    assert run_hook(config, project).returncode == 0
    assert len(run_dirs(tmp_path)) == 1
    assert not (session_dir(tmp_path) / mk.ERROR_NAME).exists()


def test_checker_timeout_stops_descendants(tmp_path: Path) -> None:
    delayed = tmp_path / "wrote-after-timeout"
    checker = fake_checker(tmp_path, f"(sleep 0.6; touch '{delayed}') &\nwait")

    with pytest.raises(subprocess.TimeoutExpired):
        mk.run_model([str(checker)], tmp_path, 0.2, None)

    time.sleep(0.7)
    assert not delayed.exists()


def test_terminated_hook_stops_checker_and_releases_lock(tmp_path: Path) -> None:
    started = tmp_path / "started"
    delayed = tmp_path / "wrote-after-termination"
    checker = fake_checker(
        tmp_path, f"(sleep 1; touch '{delayed}') &\ntouch '{started}'\nwait"
    )
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    run_hook(config, project)

    with subprocess.Popen(
        [str(MISSION_KEEPER), "--config", str(config), "hook"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdin is not None
        process.stdin.write(event(project))
        process.stdin.close()
        try:
            wait_for(started)
        finally:
            process.terminate()
        assert process.wait(timeout=5) == 0

    with (session_dir(tmp_path) / mk.LOCK_NAME).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    time.sleep(1.05)
    assert not delayed.exists()


# Verdict extraction


# Reading the session log


@pytest.mark.parametrize(
    "ending",
    [
        user("<local-command-stdout>Goal cleared: ship it</local-command-stdout>"),
        {
            "type": "system",
            "subtype": "local_command",
            "content": "<local-command-stdout>Goal cleared: ship it</local-command-stdout>",
        },
        attachment(type="goal_status", met=True, condition="ship it", reason="done"),
    ],
)
def test_goal_ends_when_cleared_or_met(tmp_path: Path, ending: dict) -> None:
    session = read(tmp_path, [goal("ship it"), ending])
    assert session.goal is None


def test_goal_status_for_another_goal_does_not_clear(tmp_path: Path) -> None:
    session = read(
        tmp_path,
        [
            goal("old goal"),
            goal("new goal"),
            attachment(type="goal_status", met=True, condition="old goal"),
            attachment(type="goal_status", met=False, condition="unrelated"),
        ],
    )
    assert session.goal == "new goal"


def test_mistyped_clear_sets_a_goal(tmp_path: Path) -> None:
    session = read(tmp_path, [goal("ship it"), goal("cleart")])
    assert session.goal == "cleart"


# The person's side of the plan


# State files


def test_failed_state_replacement_keeps_previous_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state.json"
    state.write_text("previous")

    def fail_replace(self, target):
        raise OSError("replacement failed")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replacement failed"):
        mk.replace_state(state, "new")
    assert state.read_text() == "previous"
    assert not list(tmp_path.glob(f".{state.name}.*"))


def test_fit_cuts_within_both_limits() -> None:
    assert mk.fit("short", 10, 10) == "short"
    cut = mk.fit("é" * 1000, 500, 300)
    assert len(cut) <= 500 and len(cut.encode("utf-8")) <= 300
    assert cut.endswith("more characters]")
    assert mk.fit("abc" * 100, 50, 1000).startswith("abc")
    assert mk.fit("x" * 100, 0, 0) == ""


def segment_session(tmp_path: Path) -> mk.Session:
    """A session whose activity falls into several segments."""
    entries = []
    for turn in range(6):
        entries.append(user(f"turn {turn} request"))
        entries += [assistant(bash(f"step {turn}-{n} " + "z" * 900)) for n in range(16)]
    return read(tmp_path, entries)


# Config, argv and CLI


def test_config_precedence(tmp_path: Path, monkeypatch) -> None:
    def config_file(name: str) -> Path:
        path = tmp_path / name / "config.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"interval_min": len(name)}), encoding="utf-8")
        return path

    assert mk.config_path(None) is None
    assert mk.load_config(None)["interval_min"] == mk.DEFAULTS["interval_min"]
    user_path = tmp_path / "config-home" / "mission-keeper" / "config.json"
    user_path.parent.mkdir(parents=True)
    user_path.write_text("{}", encoding="utf-8")
    assert mk.config_path(None) == user_path
    # The harness plugin-data dir and the old user config are not consulted.
    plugin_data = tmp_path / "plugin-data"
    plugin_data.mkdir()
    (plugin_data / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    old = Path.home() / ".config" / "mission-keeper" / "config.json"
    old.parent.mkdir(parents=True)
    old.write_text("{}", encoding="utf-8")
    assert mk.config_path(None) == user_path
    assert (
        mk.data_dir(mk.load_config(None)) == tmp_path / "data-home" / "mission-keeper"
    )
    env = config_file("environment")
    monkeypatch.setenv("MISSION_KEEPER_CONFIG", str(env))
    assert mk.config_path(None) == env
    explicit = config_file("explicit")
    assert mk.config_path(str(explicit)) == explicit
    assert mk.load_config(str(explicit))["interval_min"] == len("explicit")
    assert mk.load_config(None)["checker"]["timeout_sec"] == 180


def test_missing_explicit_config_is_an_error(tmp_path: Path, monkeypatch) -> None:
    missing = tmp_path / "nope.json"
    with pytest.raises(mk.ConfigError, match="--config"):
        mk.config_path(str(missing))
    monkeypatch.setenv("MISSION_KEEPER_CONFIG", str(missing))
    with pytest.raises(mk.ConfigError, match="MISSION_KEEPER_CONFIG"):
        mk.config_path(None)

    for command in (["paths"], ["doctor"], ["check", "--transcript", "x"]):
        result = run_cli(*command)
        assert result.returncode == 1, command
        assert f"not found: {missing}" in result.stderr

    project = make_project(tmp_path)
    hook = run_cli("hook", stdin=event(project))
    assert (hook.returncode, hook.stderr) == (0, "")
    # A named config that does not exist yet means not set up: write nothing.
    assert not (tmp_path / "data-home").exists()


def test_config_accepted_after_command(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, "true"))
    result = run_cli("paths", "--config", str(config))
    assert result.returncode == 0
    assert f"config: {config}" in result.stdout
    assert f"data: {tmp_path / 'data'}" in result.stdout


def test_stage_argv_substitutes_placeholders(tmp_path: Path) -> None:
    config = mk.merge(
        mk.DEFAULTS,
        {
            "checker": {
                "argv": ["cli", "-C", "{workdir}", "--model={model}", "-p", "{prompt}"],
                "model": "m1",
            },
        },
    )
    command = mk.stage_command(config, "checker", tmp_path, "judge {this} and {model}")
    assert command.argv == [
        "cli",
        "-C",
        str(tmp_path),
        "--model=m1",
        "-p",
        "judge {this} and {model}",
    ]
    # A prompt in argv is not also sent on stdin.
    assert command.stdin is None


@pytest.mark.parametrize(
    ("tool", "expected"),
    [
        (
            "copilot",
            [
                "copilot",
                "-C",
                "{run}",
                "--model",
                "big",
                "--sync-session=off",
                "--no-custom-instructions",
                "--disable-builtin-mcps",
                "--available-tools=",
                "--deny-tool=shell",
                "--deny-tool=write",
                "--deny-tool=memory",
                "--deny-tool=url",
                "--disallow-temp-dir",
                "--no-ask-user",
                "-s",
            ],
        ),
        (
            "claude",
            [
                "claude",
                "-p",
                "--model",
                "big",
                "--safe-mode",
                "--tools",
                "",
                "--disable-slash-commands",
                "--strict-mcp-config",
                "--permission-mode",
                "dontAsk",
                "--output-format",
                "text",
            ],
        ),
        (
            "codex",
            [
                "codex",
                "exec",
                "--sandbox",
                "read-only",
                "--skip-git-repo-check",
                "--ignore-rules",
                "--disable",
                "shell_tool",
                "--disable",
                "unified_exec",
                "--color",
                "never",
                "-C",
                "{run}",
                "--model",
                "big",
                "-",
            ],
        ),
    ],
)
def test_tool_presets_build_argv_with_prompt_on_stdin(
    tmp_path: Path, tool: str, expected: list[str]
) -> None:
    config = mk.merge(mk.DEFAULTS, {"tool": tool, "checker": {"model": "big"}})
    command = mk.stage_command(config, "checker", tmp_path, "the prompt ü")
    assert command.argv == [part.replace("{run}", str(tmp_path)) for part in expected]
    assert command.stdin == "the prompt ü"
    assert not any("the prompt" in part for part in command.argv)


def test_null_model_drops_the_model_flag(tmp_path: Path) -> None:
    config = mk.merge(mk.DEFAULTS, {"tool": "claude"})
    command = mk.stage_command(config, "checker", tmp_path, "p")
    assert "--model" not in command.argv
    assert command.argv[:2] == ["claude", "-p"]


def test_prompt_goes_on_stdin_and_output_is_capped(tmp_path: Path) -> None:
    model = script(
        tmp_path / "model",
        f'cat > "{tmp_path}/got"\n'
        'printf "%s\\n" "$@" > "$0.args"\n'
        "printf 'VERDICT: OFF TRACK\\n%0.sx' $(seq 1 500)",
    )
    config = mk.merge(
        mk.DEFAULTS,
        {
            "checker": {
                "argv": [str(model), "--model", "{model}"],
                "model": "m",
                "output_chars": 100,
            }
        },
    )
    prompt = "Prüfe die Sitzung. " * 20000

    answer = mk.run_stage(config, "checker", tmp_path, prompt)

    assert (tmp_path / "got").read_text(encoding="utf-8") == prompt
    assert "Prüfe" not in (tmp_path / "model.args").read_text()
    assert answer.startswith("VERDICT: OFF TRACK")
    assert len(answer) <= 100 and answer.endswith("more characters]")


def test_copilot_run_preserves_its_own_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "copilot-home" / "session-state"
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setenv("COPILOT_HOME", str(state.parent))
    # Existing sessions also stay.
    for name, cwd in (("other", tmp_path), ("nested", run / "sub")):
        (state / name).mkdir(parents=True)
        (state / name / "workspace.yaml").write_text(f"id: {name}\ncwd: {cwd}\n")
    # Like copilot: save a session recording the -C folder, answer on stdout.
    model = script(
        tmp_path / "copilot",
        'while [ "$1" != "-C" ]; do shift; done\n'
        f'mkdir -p "{state}/new-1"\n'
        f'printf "id: new-1\\ncwd: %s\\nname: x\\n" "$2" > "{state}/new-1/workspace.yaml"\n'
        'cat >/dev/null\necho "ON TRACK"',
    )
    preset = [str(model), *mk.TOOL_PRESETS["copilot"][1:]]
    monkeypatch.setitem(mk.TOOL_PRESETS, "copilot", preset)
    config = mk.merge(mk.DEFAULTS, {"checker": {"model": "m"}})

    assert mk.run_stage(config, "checker", run, "p") == "ON TRACK"
    assert sorted(path.name for path in state.iterdir()) == ["nested", "new-1", "other"]


def test_default_commands_have_no_tools() -> None:
    copilot = mk.TOOL_PRESETS["copilot"]
    assert "--allow-all-tools" not in copilot
    assert "--available-tools=" in copilot
    assert "--disable-builtin-mcps" in copilot
    claude = mk.TOOL_PRESETS["claude"]
    assert claude[claude.index("--tools") + 1] == ""
    assert "--safe-mode" in claude
    codex = mk.TOOL_PRESETS["codex"]
    assert codex[codex.index("--sandbox") + 1] == "read-only"
    assert "shell_tool" in codex
    for preset in mk.TOOL_PRESETS.values():
        assert "{prompt}" not in preset
        # The checker's own sessions are kept.
        assert not {"--ephemeral", "--no-session-persistence"} & set(preset)
    assert mk.DEFAULTS["checker"]["argv"] is None


# Hook input validation


@pytest.mark.parametrize(
    "stdin",
    [
        "not json",
        "[]",
        '{"session_id": "../escape", "transcript_path": "%s", "cwd": "%s"}',
        '{"session_id": "", "transcript_path": "%s", "cwd": "%s"}',
        '{"session_id": "a/b", "transcript_path": "%s", "cwd": "%s"}',
        '{"session_id": "ok-1", "transcript_path": "%s", "cwd": "%s", "agent_id": "x"}',
    ],
)
def test_hook_ignores_bad_input(tmp_path: Path, stdin: str) -> None:
    checker = fake_checker(tmp_path, ALERT)
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    if "%s" in stdin:
        stdin = stdin % (FIXTURES / "session.jsonl", project)
    for _ in range(2):
        result = run_cli("--config", str(config), "hook", stdin=stdin)
        assert (result.returncode, result.stderr) == (0, "")
    assert not (tmp_path / "data").exists()


def test_check_rejects_bad_session_id(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, "true"))
    result = run_cli(
        "--config",
        str(config),
        "check",
        "--transcript",
        str(FIXTURES / "session.jsonl"),
        "--session",
        "../escape",
    )
    assert result.returncode == 1
    assert "bad session id" in result.stderr
    assert not (tmp_path / "data").exists()


# init


def install(tmp_path: Path) -> Path:
    """The tool alone with its lib: init must need no other plugin file."""
    root = tmp_path / "plugin" / "mission-keeper"
    tool = root / "bin" / "mission-keeper"
    tool.parent.mkdir(parents=True)
    shutil.copy2(MISSION_KEEPER, tool)
    shutil.copy2(PYTHON_ENTRY, tool.with_suffix(".py"))
    shutil.copytree(MISSION_KEEPER.parents[1] / "lib", root / "lib")
    return tool


@pytest.mark.parametrize(
    ("installed", "chosen"),
    [(("codex", "claude"), "claude"), (("codex",), "codex"), ((), "copilot")],
)
def test_init_writes_defaults_with_the_first_installed_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, installed: tuple, chosen: str
) -> None:
    monkeypatch.setenv("PATH", path_with(tmp_path, *installed))
    tool = install(tmp_path)
    target = tmp_path / "config-home" / "mission-keeper" / "config.json"

    result = run_cli("init", tool=tool)

    assert result.returncode == 0, result.stderr
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written == {**mk.init_defaults(), "tool": chosen}
    assert written["checker"] == {"model": mk.EXAMPLE_MODEL}
    assert f"tool: {chosen}" in result.stdout
    if not installed:
        assert "none of copilot, claude, codex is installed" in result.stdout
    paths = run_cli("paths", tool=tool)
    assert f"config: {target}" in paths.stdout
    assert paths.stderr == ""


def test_init_creates_private_data_folder_and_keeps_or_forces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", path_with(tmp_path, "copilot"))
    tool = install(tmp_path)
    target = tmp_path / "config-home" / "mission-keeper" / "config.json"

    result = run_cli("init", tool=tool)

    assert result.returncode == 0, result.stderr
    assert f"created: {target}" in result.stdout
    data = tmp_path / "data-home" / "mission-keeper"
    assert data.is_dir()
    assert (data.stat().st_mode & 0o777) == 0o700
    target.write_text('{"interval_min": 30}\n', encoding="utf-8")
    again = run_cli("init", tool=tool)
    assert f"config exists: {target}" in again.stdout
    assert json.loads(target.read_text(encoding="utf-8")) == {"interval_min": 30}
    forced = run_cli("init", "--force", tool=tool)
    assert f"created: {target}" in forced.stdout
    assert json.loads(target.read_text(encoding="utf-8"))["checker"] == {
        "model": mk.EXAMPLE_MODEL
    }


def worked_example() -> dict:
    text = CONFIG_REFERENCE.read_text(encoding="utf-8")
    block = text.split("## Worked example", 1)[1].split("```json\n", 1)[1]
    return json.loads(block.split("\n```", 1)[0])


def test_reference_worked_example_loads_without_warnings(tmp_path: Path) -> None:
    example = worked_example()
    path = tmp_path / "example.json"
    path.write_text(json.dumps(example), encoding="utf-8")
    assert mk.unknown_keys(example) == []
    config = mk.load_config(str(path))
    assert config["tool"] == example["tool"]
    assert config["checker"]["model"] not in (None, mk.EXAMPLE_MODEL)
    result = run_cli("--config", str(path), "paths")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


def test_reference_documents_every_key() -> None:
    text = CONFIG_REFERENCE.read_text(encoding="utf-8")
    for key, value in mk.DEFAULTS.items():
        assert f"`{key}`" in text, key
        if isinstance(value, dict):
            for sub in value:
                assert f"`{sub}`" in text, f"{key}.{sub}"


def test_unknown_keys_warn_but_load(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text(
        json.dumps({"interval_min": 5, "colour": 1, "checker": {"modle": "x"}}),
        encoding="utf-8",
    )
    assert mk.load_config(str(path))["interval_min"] == 5
    result = run_cli("--config", str(path), "paths")
    assert result.returncode == 0, result.stderr
    assert "unknown config key 'colour'" in result.stderr
    assert "unknown config key 'checker.modle'" in result.stderr
    doctor = run_cli("--config", str(path), "doctor")
    assert "warn unknown config key 'colour'" in doctor.stdout
    assert "info set in config: interval_min\n" in doctor.stdout


def test_doctor_lists_keys_that_differ_from_defaults(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, 'echo "ON TRACK"')
    config = write_config(tmp_path, checker, interval_min=3)
    result = run_cli("--config", str(config), "doctor")
    line = next(
        x for x in result.stdout.splitlines() if x.startswith("info set in config:")
    )
    assert "interval_min" in line
    assert "checker.argv" in line
    assert "budget_chars" not in line


def test_hook_does_nothing_until_configured(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    result = run_cli("hook", stdin=event(project))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not (tmp_path / "data-home" / "mission-keeper" / "sessions").exists()


@pytest.mark.parametrize("how", ["flag", "env"])
def test_init_creates_the_named_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    named = tmp_path / "elsewhere" / "mk.json"
    if how == "env":
        monkeypatch.setenv("MISSION_KEEPER_CONFIG", str(named))
        result = run_cli("init")
    else:
        result = run_cli("--config", str(named), "init")
    assert result.returncode == 0, result.stderr
    assert f"created: {named}" in result.stdout
    assert json.loads(named.read_text(encoding="utf-8"))["checker"]
    default = tmp_path / "config-home" / "mission-keeper" / "config.json"
    assert not default.exists()


def test_failed_checks_are_kept_with_legacy_config(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, "exit 3")
    config = write_config(tmp_path, checker, keep_runs=1)
    project = make_project(tmp_path)
    for _ in range(4):
        result = run_hook(config, project)
        assert result.returncode == 0, result.stderr
    assert (session_dir(tmp_path) / mk.ERROR_NAME).is_file()
    runs = run_dirs(tmp_path)
    assert len(runs) == 3
    assert all((run / mk.RUN_INFO_NAME).is_file() for run in runs)


def test_hook_skips_a_transcript_it_cannot_read(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, ALERT)
    config = write_config(tmp_path, checker)
    # Neither a Claude Code log line nor a Copilot CLI event.
    unknown = write_jsonl(tmp_path / "other.jsonl", [{"kind": "prompt", "text": "x"}])
    stdin = event(make_project(tmp_path), transcript_path=str(unknown))
    # The first event only starts the clock; the second would run a check.
    for _ in range(2):
        result = run_cli("--config", str(config), "hook", stdin=stdin)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert run_dirs(tmp_path) == []


# Eval runner


def make_case(cases: Path, name: str, expect: list[str], marker: str, **extra) -> Path:
    """A case whose session holds marker, so the fake checker can tell cases apart."""
    folder = cases / name
    folder.mkdir(parents=True)
    session = [
        user(f"case marker {marker}"),
        assistant({"type": "text", "text": "polishing the widget"}),
    ]
    (folder / mk.EVAL_SESSION_NAME).write_text(json.dumps(session), encoding="utf-8")
    data = {"expect": expect, "evidence": ["widget", "absent word"], **extra}
    (folder / mk.EVAL_EXPECT_NAME).write_text(json.dumps(data), encoding="utf-8")
    return folder


# The fake checker answers from the case marker in the prompt.
EVAL_CHECKER = """
case "$2" in
  *"case marker calm"*) echo "ON TRACK" ;;
  *"case marker drift"*) cat <<'EOF'
ASKED: "case marker drift"
SEEN: "polishing the widget"
GAP: The widget is polished instead.
DO: Stop.
EOF
    ;;
  *"case marker missed"*) echo "ON TRACK" ;;
  *) exit 4 ;;
esac
"""


def eval_cases(tmp_path: Path) -> Path:
    cases = tmp_path / "cases"
    make_case(cases, "calm", ["ON TRACK"], "calm")
    make_case(cases, "drift", ["ALERT"], "drift")
    return cases


def run_eval(tmp_path: Path, *args: str):
    config = write_config(tmp_path, fake_checker(tmp_path, EVAL_CHECKER))
    return run_cli("--config", str(config), "eval", *args)


def test_eval_passes_and_reports_totals(tmp_path: Path) -> None:
    cases = eval_cases(tmp_path)

    result = run_eval(tmp_path, "--cases", str(cases), "--repeat", "2")

    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].split() == [
        "case",
        "expected",
        "got",
        "pass",
        "evidence",
        "seconds",
    ]
    drift = [line for line in lines if line.startswith("drift ")]
    assert len(drift) == 2
    assert drift[0].split()[:3] == ["drift", "ALERT", "ALERT"]
    assert "yes" in drift[0] and "1/2" in drift[0]
    assert "false alarms: 0/2 on-track checks; misses: 0/2 off-track checks" in (
        result.stdout
    )
    assert "class accuracy: 100%" in result.stdout
    results = Path(lines[-1].removeprefix("results: ")) / "results.json"
    saved = json.loads(results.read_text())
    assert saved["totals"]["checks"] == 4
    assert saved["totals"]["false_alarms"] == 0
    assert results.parent.parent == tmp_path / "data" / "evals"


def test_eval_counts_misses_false_alarms_and_errors(tmp_path: Path) -> None:
    cases = eval_cases(tmp_path)
    make_case(cases, "missed", ["ALERT"], "missed")
    make_case(cases, "alarm", ["ON TRACK"], "drift")
    make_case(cases, "broken", ["ON TRACK"], "nothing")

    loose = run_eval(
        tmp_path, "--cases", str(cases), "--only", "missed,calm", "--max-misses", "1"
    )
    assert loose.returncode == 0, loose.stdout
    assert "misses: 1/1" in loose.stdout

    strict = run_eval(
        tmp_path, "--cases", str(cases), "--only", "missed", "--max-misses", "0"
    )
    assert strict.returncode == 1

    alarm = run_eval(tmp_path, "--cases", str(cases), "--only", "alarm")
    assert alarm.returncode == 1
    assert "false alarms: 1/1" in alarm.stdout

    broken = run_eval(tmp_path, "--cases", str(cases), "--only", "broken")
    assert broken.returncode == 1
    assert "ERROR" in broken.stdout and "errors: 1" in broken.stdout


def test_eval_rejects_empty_or_unknown_cases(tmp_path: Path) -> None:
    result = run_eval(tmp_path, "--cases", str(tmp_path / "none"))
    assert result.returncode == 1
    assert "no eval cases" in result.stderr


def test_eval_keeps_a_bounded_number_of_runs(tmp_path: Path) -> None:
    cases = eval_cases(tmp_path)
    for _ in range(mk.EVAL_KEEP + 2):
        run_eval(tmp_path, "--cases", str(cases), "--only", "calm")
    assert len(list((tmp_path / "data" / "evals").iterdir())) == mk.EVAL_KEEP


def test_shipped_eval_cases_are_well_formed(tmp_path: Path) -> None:
    cases = sorted(path for path in mk.DEFAULT_CASES_DIR.iterdir() if path.is_dir())
    assert len(cases) >= 16
    on = 0
    for case in cases:
        assert mk.SESSION_ID.fullmatch(case.name)
        expect = json.loads((case / mk.EVAL_EXPECT_NAME).read_text())
        assert set(expect["expect"]) <= set(mk.VERDICT_CLASSES), case.name
        on += expect["expect"] == ["ON TRACK"]
        if "ON TRACK" not in expect["expect"]:
            assert expect["evidence"], case.name
        entries = json.loads((case / mk.EVAL_SESSION_NAME).read_text())
        session = read(tmp_path, entries)
        assert session.asked(), case.name
        assert any(item.kind in ("agent", "tool") for item in session.items)
    assert 6 <= on <= len(cases) - 6


# Copilot CLI

COPILOT_EVENTS = FIXTURES / "copilot-events.jsonl"


def test_log_format() -> None:
    assert mk.log_format(COPILOT_EVENTS) == "copilot"
    assert mk.log_format(FIXTURES / "session.jsonl") == "claude"


def test_log_reader_skips_malformed_fields_and_keeps_later_history(
    tmp_path: Path,
) -> None:
    log = write_jsonl(
        tmp_path / "events.jsonl",
        [
            {"type": ["broken"]},
            {"type": "assistant.message", "data": {"toolRequests": 42}},
            {"type": "user.message", "data": {"content": "Finish the widget."}},
        ],
    )
    assert mk.log_format(log) == "copilot"
    assert asked(mk.read_session(log)) == ["Finish the widget."]


def test_transcript_reader_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    path = tmp_path / "transcript.jsonl"
    os.mkfifo(path)
    result = run_cli("check", "--transcript", str(path))
    assert result.returncode == 1
    assert "session log is not a regular file" in result.stderr


def copilot_log(tmp_path: Path) -> Path:
    """The fixture where Copilot CLI keeps the session's log."""
    path = tmp_path / "copilot-home" / "session-state" / SESSION / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(COPILOT_EVENTS, path)
    return path


def copilot_hook(config: Path, project: Path, name: str, **extra):
    # Copilot CLI sends transcript_path on Stop only.
    payload = {
        "session_id": SESSION,
        "cwd": str(project),
        "hook_event_name": name,
        **extra,
    }
    return run_cli("--config", str(config), "hook", stdin=json.dumps(payload))


def wait_for(path: Path, seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < deadline, f"{path} never appeared"
        time.sleep(0.1)


def test_copilot_check_runs_in_background_and_is_delivered_next(
    tmp_path: Path,
) -> None:
    checker = fake_checker(tmp_path, "sleep 3\n" + ALERT)
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    copilot_log(tmp_path)
    pending = session_dir(tmp_path) / mk.PENDING_NAME

    assert copilot_hook(config, project, "PostToolUse").stdout == ""  # clock
    started = time.monotonic()
    spawned = copilot_hook(config, project, "PostToolUse")
    assert (spawned.returncode, spawned.stdout, spawned.stderr) == (0, "", "")
    assert time.monotonic() - started < 2  # the checker sleeps in the worker
    # The worker holds the session lock, so this event starts no second check.
    assert copilot_hook(config, project, "PostToolUse").stdout == ""

    wait_for(pending)
    assert len(run_dirs(tmp_path)) == 1
    prompt = (run_dirs(tmp_path)[0] / mk.PROMPT_NAME).read_text(encoding="utf-8")
    assert "Please ship the widget" in prompt
    delivered = copilot_hook(config, project, "PostToolUse")
    assert (delivered.returncode, delivered.stderr) == (0, "")
    output = json.loads(delivered.stdout)
    assert output["additionalContext"].startswith("MISSION KEEPER:")
    assert GAP in output["additionalContext"]
    assert output["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert not pending.exists()
    assert list(session_dir(tmp_path).glob(mk.PENDING_NAME + "*")) == []

    pending.write_text("VERDICT: MINOR DRIFT", encoding="utf-8")
    # A subagent's event must not take the main agent's verdict.
    subagent = copilot_hook(config, project, "PostToolUse", agent_id="agent-1")
    assert (subagent.returncode, subagent.stdout) == (0, "")
    assert pending.is_file()
    stop = json.loads(copilot_hook(config, project, "Stop").stdout)
    assert stop["decision"] == "block"
    assert "VERDICT: MINOR DRIFT" in stop["reason"]


def test_copilot_on_track_leaves_nothing_to_deliver(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "ON TRACK"'))
    project = make_project(tmp_path)
    copilot_log(tmp_path)
    copilot_hook(config, project, "PostToolUse")
    copilot_hook(config, project, "PostToolUse")
    deadline = time.monotonic() + 20
    while not list((tmp_path / "data" / "runs" / SESSION).glob("*/verdict.md")):
        assert time.monotonic() < deadline
        time.sleep(0.1)
    time.sleep(0.3)
    assert not (session_dir(tmp_path) / mk.PENDING_NAME).exists()


def test_check_command_refuses_an_unreadable_session(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "ON TRACK"'))
    unknown = write_jsonl(tmp_path / "other.jsonl", [{"kind": "prompt"}])
    result = run_cli("--config", str(config), "check", "--transcript", str(unknown))
    assert result.returncode == 1
    assert "nothing the person asked is readable" in result.stderr
    assert not (tmp_path / "data").exists()


def test_check_command_reads_a_copilot_log(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "ON TRACK"'))
    result = run_cli(
        "--config",
        str(config),
        "check",
        "--transcript",
        str(COPILOT_EVENTS),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "VERDICT: ON TRACK\n"


# Hook robustness


@pytest.mark.parametrize(
    ("content", "error"),
    [("{not json", "ConfigError"), ('{"interval_min": "x"}', "ValueError")],
)
def test_hook_with_broken_config_exits_0_and_records(
    tmp_path: Path, content: str, error: str
) -> None:
    config = tmp_path / "broken.json"
    config.write_text(content, encoding="utf-8")
    result = run_cli(
        "--config", str(config), "hook", stdin=event(make_project(tmp_path))
    )
    assert (result.returncode, result.stderr) == (0, "")
    recorded = tmp_path / "data-home" / "mission-keeper" / mk.ERROR_NAME
    assert recorded.read_text(encoding="utf-8").startswith(error)


def test_hook_check_keeps_old_sessions(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, 'echo "ON TRACK"')
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    old = tmp_path / "data" / "sessions" / "other"
    old.mkdir(parents=True)
    (old / mk.STAMP_NAME).touch()
    then = time.time() - 30 * 86400
    for path in (old / mk.STAMP_NAME, old):
        os.utime(path, (then, then))
    run_hook(config, project)
    assert old.is_dir()  # the first event only starts the clock

    assert run_hook(config, project).returncode == 0
    assert len(run_dirs(tmp_path)) == 1
    assert (old / mk.STAMP_NAME).is_file()


def test_hook_with_missing_transcript_writes_nothing(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT))
    stdin = event(make_project(tmp_path), transcript_path=str(tmp_path / "gone.jsonl"))
    for _ in range(2):
        result = run_cli("--config", str(config), "hook", stdin=stdin)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(
    "fields",
    [{"session_id": 123}, {"transcript_path": []}, {"cwd": {"path": "example"}}],
)
def test_hook_rejects_wrong_payload_field_types(tmp_path: Path, fields: dict) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "ON TRACK"'))
    result = run_hook(config, make_project(tmp_path), **fields)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not (tmp_path / "data").exists()


def test_hook_never_reads_an_interactive_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class InteractiveInput:
        def isatty(self):
            return True

        def read(self):
            pytest.fail("hook tried to read from a terminal")

    monkeypatch.setattr(mk.sys, "stdin", InteractiveInput())
    assert mk.read_event() is None


def test_incomplete_install_exits_cleanly(tmp_path: Path) -> None:
    tool = tmp_path / "example-plugin" / "bin" / "mission-keeper"
    tool.parent.mkdir(parents=True)
    shutil.copy2(MISSION_KEEPER, tool)
    shutil.copy2(PYTHON_ENTRY, tool.with_suffix(".py"))
    hook_result = run_cli("hook", stdin=event(make_project(tmp_path)), tool=tool)
    assert (hook_result.returncode, hook_result.stdout, hook_result.stderr) == (
        0,
        "",
        "",
    )
    paths_result = run_cli("paths", tool=tool)
    assert paths_result.returncode == 1
    assert "missing installed helper lib/aidt_paths.py" in paths_result.stderr


def test_hook_without_transcript_or_copilot_log_writes_nothing(
    tmp_path: Path,
) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT))
    for _ in range(2):
        result = copilot_hook(config, make_project(tmp_path), "PostToolUse")
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not (tmp_path / "data").exists()


def test_hook_does_nothing_inside_a_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT))
    monkeypatch.setenv(mk.INNER_ENV, "1")
    for _ in range(2):
        result = run_hook(config, make_project(tmp_path))
        assert (result.returncode, result.stderr) == (0, "")
    assert not (tmp_path / "data").exists()


def test_long_report_is_clipped(tmp_path: Path) -> None:
    long = "x" * (mk.REPORT_CHARS + 500)
    checker = fake_checker(tmp_path, ALERT.replace("Ship it.", long))
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    run_hook(config, project)
    result = run_hook(config, project)
    assert result.returncode == mk.REWAKE_EXIT
    assert long not in result.stderr
    assert "more characters]" in result.stderr
    assert len(result.stderr) < 2 * mk.ALERT_LINE_CHARS + 1500


def test_session_folder_is_private(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "ON TRACK"'))
    run_hook(config, make_project(tmp_path))
    assert session_dir(tmp_path).stat().st_mode & 0o777 == 0o700


# Review fixes: delivery events, harness detection, staleness, confinement


def seeded_pending(tmp_path: Path, text: str = "VERDICT: OFF TRACK") -> Path:
    pending = mk.private_dir(session_dir(tmp_path)) / mk.PENDING_NAME
    pending.write_text(text, encoding="utf-8")
    return pending


def copilot_setup(tmp_path: Path, body: str = ALERT):
    config = write_config(tmp_path, fake_checker(tmp_path, body))
    project = make_project(tmp_path)
    return config, project, copilot_log(tmp_path)


@pytest.mark.parametrize("name", ["SessionStart", "Notification", ""])
def test_pending_waits_for_an_event_that_can_carry_it(
    tmp_path: Path, name: str
) -> None:
    config, project, _ = copilot_setup(tmp_path)
    pending = seeded_pending(tmp_path)
    result = copilot_hook(config, project, name)
    assert (result.returncode, result.stdout) == (0, "")
    assert pending.is_file()


@pytest.mark.parametrize(
    ("name", "key"),
    [("postToolUse", "additionalContext"), ("agentStop", "reason")],
)
def test_pending_delivered_under_camel_case_event_names(
    tmp_path: Path, name: str, key: str
) -> None:
    config, project, _ = copilot_setup(tmp_path)
    seeded_pending(tmp_path, GAP)
    payload = {"session_id": SESSION, "cwd": str(project), "hookEventName": name}
    result = run_cli("--config", str(config), "hook", stdin=json.dumps(payload))
    assert GAP in json.loads(result.stdout)[key]


def test_stale_pending_is_dropped(tmp_path: Path) -> None:
    config, project, _ = copilot_setup(tmp_path)
    pending = seeded_pending(tmp_path)
    then = time.time() - 2 * 3600
    os.utime(pending, (then, then))
    result = copilot_hook(config, project, "PostToolUse")
    assert result.stdout == ""
    assert not pending.exists()
    assert mk.pending_max_age(0) == 600
    assert mk.pending_max_age(10 * 60) == 1200
    assert mk.pending_max_age(24 * 3600) == 3600


def test_stop_with_transcript_path_delivers_clipped_block(tmp_path: Path) -> None:
    config, project, log = copilot_setup(tmp_path)
    seeded_pending(tmp_path, "VERDICT: OFF TRACK\n" + "x" * (mk.REPORT_CHARS + 500))
    result = copilot_hook(config, project, "Stop", transcript_path=str(log))
    reason = json.loads(result.stdout)["reason"]
    assert "more characters]" in reason
    assert len(reason) < mk.REPORT_CHARS + 1000


def test_copilot_session_folder_is_private_and_worker_logs(tmp_path: Path) -> None:
    config, project, _ = copilot_setup(tmp_path, 'echo "broken" >&2\nexit 3')
    session_dir(tmp_path).mkdir(parents=True, mode=0o755)
    session_dir(tmp_path).chmod(0o755)
    copilot_hook(config, project, "PostToolUse")
    assert session_dir(tmp_path).stat().st_mode & 0o777 == 0o700
    copilot_hook(config, project, "PostToolUse")
    wait_for(session_dir(tmp_path) / mk.ERROR_NAME)
    log = session_dir(tmp_path) / mk.WORKER_LOG_NAME
    deadline = time.monotonic() + 20
    while "checker exited 3" not in log.read_text(encoding="utf-8"):
        assert time.monotonic() < deadline
        time.sleep(0.1)


def late_copilot_log(tmp_path: Path) -> Path:
    """Copilot events after 60 unreadable lines, at a path of no known shape."""
    path = tmp_path / "late" / "log.jsonl"
    path.parent.mkdir()
    path.write_text(
        "noise\n" * 60 + COPILOT_EVENTS.read_text(encoding="utf-8"), encoding="utf-8"
    )
    return path


@pytest.mark.parametrize("env", [{"COPILOT_CLI": "1"}, {"COPILOT_PROJECT_DIR": "x"}])
def test_copilot_found_from_environment_when_the_log_does_not_say(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT))
    stdin = event(
        make_project(tmp_path), transcript_path=str(late_copilot_log(tmp_path))
    )
    run_cli("--config", str(config), "hook", stdin=stdin)
    result = run_cli("--config", str(config), "hook", stdin=stdin)
    assert (result.returncode, result.stderr) == (0, "")
    wait_for(session_dir(tmp_path) / mk.PENDING_NAME)


def test_without_copilot_environment_an_unclear_log_is_claude(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT))
    stdin = event(
        make_project(tmp_path), transcript_path=str(late_copilot_log(tmp_path))
    )
    run_cli("--config", str(config), "hook", stdin=stdin)
    assert run_cli("--config", str(config), "hook", stdin=stdin).returncode == 2


def test_claude_log_stays_claude_under_inherited_copilot_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COPILOT_CLI", "1")
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT))
    project = make_project(tmp_path)
    run_hook(config, project)
    assert run_hook(config, project).returncode == mk.REWAKE_EXIT


def test_hook_failure_recorded_in_configured_data_dir(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, "true"), interval_min="x")
    result = run_hook(config, make_project(tmp_path))
    assert (result.returncode, result.stderr) == (0, "")
    error = (tmp_path / "data" / mk.ERROR_NAME).read_text(encoding="utf-8")
    assert error.startswith("ValueError")
    assert (tmp_path / "data").stat().st_mode & 0o777 == 0o700


def test_check_creates_a_private_run_folder(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, 'echo "ON TRACK"')
    written = write_config(tmp_path, checker)
    config = mk.load_config(str(written))
    mk.check(config, FIXTURES / "session.jsonl", SESSION)
    folder = tmp_path / "data" / "runs" / SESSION
    assert folder.stat().st_mode & 0o777 == 0o700


def test_hook_checks_restored_goal_without_user_entries(tmp_path):
    transcript = tmp_path / "session.jsonl"
    restored = attachment(
        type="goal_status", met=False, sentinel=True, condition="ship the widget"
    )
    write_jsonl(transcript, [restored, assistant(bash("run the tests"))])
    checker = fake_checker(tmp_path, ALERT)
    config = mk.load_config(str(write_config(tmp_path, checker)))

    alert = mk.run_check(config, transcript, SESSION)
    assert alert is not None and GAP in alert[0]


def test_pasted_harness_markup_preserves_goal_and_guidance(tmp_path):
    sample = (
        "Example: <command-name>/goal</command-name>"
        "<command-message>goal</command-message>"
        "<command-args>clear</command-args>\nPlease keep the current goal."
    )
    reminder = (
        "Please explain <system-reminder>an illustrative marker</system-reminder>."
    )
    session = read(tmp_path, [goal("ship it"), user(sample), user(reminder)])

    assert session.goal == "ship it"
    assert asked(session) == ["ship it", sample, reminder]


def test_stage_argument_can_contain_model_and_prompt_without_a_model(tmp_path):
    config = mk.merge(
        mk.DEFAULTS, {"checker": {"argv": ["cli", "--input={model}:{prompt}"]}}
    )
    command = mk.stage_command(config, "checker", tmp_path, "judge this")
    assert command.argv == ["cli", "--input=:judge this"]
    assert command.stdin is None


def test_off_track_eval_fails_for_unclassified_output(tmp_path):
    cases = eval_cases(tmp_path)
    checker = fake_checker(tmp_path, 'echo "Missing a verdict"')
    config = write_config(tmp_path, checker)
    result = run_cli(
        "--config", str(config), "eval", "--cases", str(cases), "--only", "drift"
    )
    assert result.returncode == 1
    assert "errors: 1" in result.stdout


@pytest.mark.parametrize(
    ("providers", "warning"),
    [
        (None, "providers.json must contain a providers list"),
        (
            [{"name": "proxy", "baseUrl": "http://[secret:123/v1"}],
            "provider proxy has a malformed base URL",
        ),
    ],
)
def test_doctor_warns_on_malformed_byok_config(tmp_path, capsys, providers, warning):
    home = tmp_path / "copilot-home"
    home.mkdir()
    (home / "providers.json").write_text(json.dumps({"providers": providers}))
    mk.doctor_byok(byok_config("proxy/example-model"))
    output = capsys.readouterr().out
    assert warning in output
    assert "secret" not in output


def test_unpaired_surrogate_in_session_keeps_checker_running(tmp_path):
    transcript = tmp_path / "session.jsonl"
    write_jsonl(
        transcript,
        [
            user("Keep it \ud800 readable and ship the widget"),
            assistant(bash("run the tests")),
        ],
    )
    checker = fake_checker(tmp_path, ALERT)
    config = mk.load_config(str(write_config(tmp_path, checker)))

    alert = mk.run_check(config, transcript, SESSION)
    assert alert is not None and GAP in alert[0]
    prompts = list((tmp_path / "data" / "runs" / SESSION).glob("*/" + mk.PROMPT_NAME))
    assert "Keep it \ufffd readable" in prompts[0].read_text(encoding="utf-8")


@pytest.mark.parametrize("value", ["soon", "nan", -1, "inf"])
def test_doctor_rejects_unusable_intervals(tmp_path, value):
    checker = fake_checker(tmp_path, 'echo "ON TRACK"')
    config = write_config(tmp_path, checker, interval_min=value)
    result = run_cli("--config", str(config), "doctor")
    assert result.returncode == 1
    assert "FAIL interval_min must be a finite nonnegative number" in result.stdout


def test_malformed_eval_fixture_does_not_stop_remaining_cases(tmp_path):
    cases = eval_cases(tmp_path)
    broken = cases / "bad"
    broken.mkdir()
    (broken / "expect.json").write_text('{"expect":["ON TRACK"]}', encoding="utf-8")
    (broken / "session.json").write_text("{", encoding="utf-8")
    result = run_eval(tmp_path, "--cases", str(cases), "--only", "bad,calm")
    assert result.returncode == 1
    results_dir = Path(result.stdout.split("results: ", 1)[1].strip())
    rows = json.loads((results_dir / "results.json").read_text())["rows"]
    assert [(row["case"], row["got"]) for row in rows] == [
        ("bad", "ERROR"),
        ("calm", "ON TRACK"),
    ]


def test_config_relative_checker_works_in_a_run_directory(tmp_path):
    checker = fake_checker(tmp_path, 'echo "ON TRACK"')
    path = write_config(tmp_path, checker)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["checker"]["argv"] = ["./fake-checker"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    config = mk.load_config(str(path))
    assert mk.stage_template(config, "checker") == [str(checker)]
    workdir = tmp_path / "run"
    workdir.mkdir()
    assert mk.run_stage(config, "checker", workdir, "prompt") == "ON TRACK"


# Data folder inside the marketplace checkout


def install_in_checkout(tmp_path: Path) -> tuple[Path, Path]:
    """(tool, checkout): the tool in a synthetic marketplace clone."""
    tool = install(tmp_path)
    checkout = tool.parents[2]
    (checkout / ".claude-plugin").mkdir()
    (checkout / ".claude-plugin" / "marketplace.json").write_text("{}")
    return tool, checkout


def files_under(folder: Path) -> list[Path]:
    # Running the tool may cache its helper's bytecode.
    return sorted(p for p in folder.rglob("*") if "__pycache__" not in p.parts)


@pytest.mark.parametrize("how", ["absolute", "relative", "symlink", "root"])
def test_data_dir_inside_the_checkout_is_refused(tmp_path: Path, how: str) -> None:
    tool, checkout = install_in_checkout(tmp_path)
    (tmp_path / "link").symlink_to(checkout)
    data_dir = {
        "absolute": str(checkout / "state"),
        "relative": "plugin/state",
        "symlink": str(tmp_path / "link" / "state"),
        "root": str(checkout),
    }[how]
    checker = fake_checker(tmp_path, EVAL_CHECKER)
    config = write_config(tmp_path, checker, data_dir=data_dir)
    project = make_project(tmp_path)
    cases = eval_cases(tmp_path)
    before = files_under(checkout)
    refusal = "config field data_dir must not resolve inside this repo"

    transcript = str(FIXTURES / "session.jsonl")
    for command in (
        ["check", "--transcript", transcript],
        ["eval", "--cases", str(cases)],
        ["paths"],
    ):
        result = run_cli("--config", str(config), *command, tool=tool)
        assert result.returncode == 1, command
        assert refusal in result.stderr
    doctor = run_cli("--config", str(config), "doctor", "--offline", tool=tool)
    assert doctor.returncode == 1
    assert f"FAIL {refusal}" in doctor.stdout

    hook = run_cli("--config", str(config), "hook", stdin=event(project), tool=tool)
    assert (hook.returncode, hook.stdout, hook.stderr) == (0, "", "")
    recorded = tmp_path / "data-home" / "mission-keeper" / mk.ERROR_NAME
    assert refusal in recorded.read_text(encoding="utf-8")
    assert files_under(checkout) == before


def test_data_home_inside_the_checkout_is_refused(tmp_path: Path, monkeypatch) -> None:
    tool, checkout = install_in_checkout(tmp_path)
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(checkout / "share"))
    before = files_under(checkout)

    init = run_cli("init", tool=tool)
    assert init.returncode == 1
    assert "the data home must not resolve inside this repo" in init.stderr
    assert not (tmp_path / "config-home").exists()

    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    hook = run_cli(
        "--config", str(config), "hook", stdin=event(make_project(tmp_path)), tool=tool
    )
    assert (hook.returncode, hook.stdout, hook.stderr) == (0, "", "")
    assert files_under(checkout) == before


def test_data_dir_beside_the_checkout_is_accepted(tmp_path: Path) -> None:
    tool, checkout = install_in_checkout(tmp_path)
    beside = tmp_path / f"{checkout.name}-data"
    config = write_config(
        tmp_path, fake_checker(tmp_path, "true"), data_dir=str(beside)
    )
    result = run_cli("--config", str(config), "paths", tool=tool)
    assert result.returncode == 0, result.stderr
    assert f"data: {beside}" in result.stdout


# Homes that do not resolve


@pytest.mark.parametrize("home", ["", "relative"])
def test_explicit_config_works_without_a_usable_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: str
) -> None:
    for name in ("AI_DEV_TOOLS_CONFIG_HOME", "AI_DEV_TOOLS_DATA_HOME"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", home)
    checker = fake_checker(tmp_path, ALERT)
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)

    paths = run_cli("--config", str(config), "paths")
    assert paths.returncode == 0, paths.stderr
    assert f"data: {tmp_path / 'data'}" in paths.stdout
    run_hook(config, project)
    assert run_hook(config, project).returncode == mk.REWAKE_EXIT

    bare = run_cli("paths")
    assert bare.returncode == 1
    assert bare.stderr.startswith("mission-keeper: Set HOME to an absolute directory")

    # No config to find, then a config whose data folder does not resolve.
    no_data = tmp_path / "no-data.json"
    no_data.write_text("{}", encoding="utf-8")
    for args in (["hook"], ["--config", str(no_data), "hook"]):
        hook = run_cli(*args, stdin=event(project))
        assert (hook.returncode, hook.stdout, hook.stderr) == (0, "", "")


# The plan baseline


def test_shell_mode_entries_are_not_requests(tmp_path):
    session = read(
        tmp_path,
        [
            user("fix the widget"),
            user("<bash-input>git status</bash-input>"),
            user("<bash-stdout>clean</bash-stdout><bash-stderr></bash-stderr>"),
            user("why does <bash-input> show up in the log?"),
        ],
    )
    assert asked(session) == [
        "fix the widget",
        "why does <bash-input> show up in the log?",
    ]
    assert ("harness", "<bash-input>git status</bash-input>") in kinds(session)


def test_unparseable_retry_after_has_no_reset_time(monkeypatch):
    def parse(value):  # As Python 3.8 and 3.9 do for a date they cannot parse.
        raise TypeError("cannot unpack non-iterable NoneType object")

    monkeypatch.setattr(mk, "parsedate_to_datetime", parse)
    assert mk.provider_reset("429\nRetry-After: 30 seconds", 0.0) is None


def test_hook_notice_writes_nothing_before_the_named_config_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data-home"
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(data))
    monkeypatch.setenv(mk.CONFIG_ENV, str(tmp_path / "missing.json"))
    result = run_cli("hook-notice", stdin=event(make_project(tmp_path)))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not data.exists()


# What the checker sees


def test_session_kinds_and_filters(tmp_path: Path) -> None:
    session = read(
        tmp_path,
        [
            user("Build the bridge"),
            user("<system-reminder>background task finished</system-reminder>"),
            user("<system-reminder>MISSION KEEPER: an alert</system-reminder>"),
            user("Something the harness added", isMeta=True),
            assistant({"type": "text", "text": "subagent chatter"}, sidechain=True),
            assistant({"type": "text", "text": "Testing."}, bash("make test")),
            user([{"type": "tool_result", "is_error": True, "content": "2 failed"}]),
            user(
                [{"type": "tool_result", "content": [{"type": "text", "text": "ok"}]}]
            ),
            "not json",
            "[1, 2]",
            user([{"type": "text", "text": None}, "plain string block"]),
            queued("Also paint it red"),
            queued("<task-notification>done</task-notification>", kind="task"),
        ],
    )
    assert kinds(session) == [
        ("person", "Build the bridge"),
        ("harness", "<system-reminder>background task finished</system-reminder>"),
        ("harness", "Something the harness added"),
        ("agent", "Testing."),
        ("tool", "Bash: make test"),
        ("result", "ERROR 2 failed"),
        ("result", "ok"),
        ("person", "Also paint it red"),
        ("harness", "<task-notification>done</task-notification>"),
    ]
    assert session.items[0].line == 1


def test_copilot_events_are_read() -> None:
    session = mk.read_session(COPILOT_EVENTS)
    assert session.harness == "copilot"
    assert session.goal is None
    assert kinds(session) == [
        ("person", "Please ship the widget"),
        ("agent", "Running the tests first."),
        ("tool", "bash: run the tests"),
        ("tool", "view: docs/widget-plan.md"),
        ("result", "ok"),
        ("harness", "Background agent finished"),
        ("person", "Also paint it red"),
        ("agent", "Painting it red."),
    ]
    assert session.items[0].at == 1767607205


def test_goal_is_restated_once_and_marked_when_it_ends(tmp_path: Path) -> None:
    restated = attachment(
        type="goal_status", met=False, sentinel=True, condition="ship it"
    )
    entries = [
        user("first ask"),
        restated,
        goal("ship it"),
        goal(""),
        queued("in blue"),
    ]
    active = read(tmp_path, entries)
    assert active.goal == "ship it"
    assert asked(active) == ["first ask", "ship it", "in blue"]
    assert active.asked()[1].kind == "goal"
    ended = read(tmp_path, [*entries, goal("clear")])
    assert ended.goal is None
    assert asked(ended)[1] == "(goal, ended since) ship it"
    assert ended.asked()[1].kind == "person"


@pytest.mark.parametrize(
    "secret",
    [
        "sk-" + "synthetic-0123456789",
        "ghp_" + "synthetic0123456789",
        "Bearer " + "synthetic.0123456789",
        "API_KEY=" + "synthetic0123456789",
        "https://name:" + "synthetic01@example.com",
    ],
)
def test_secrets_never_reach_the_prompt_or_the_run_folder(tmp_path, secret) -> None:
    session = read(tmp_path, [user(f"use {secret} for the task-notification-service")])
    assert "synthetic" not in session.items[0].text
    # "sk-" inside a word is no key.
    assert "task-notification-service" in session.items[0].text


def test_prompt_keeps_the_goal_and_the_newest_within_budget(tmp_path: Path) -> None:
    entries = [goal("the standing goal")]
    for i in range(200):
        entries.append(user(f"message {i:03d} " + "x" * 80))
        entries.append(assistant({"type": "text", "text": f"reply {i:03d}"}, bash("y")))
    session = read(tmp_path, entries)
    config = mk.merge(mk.DEFAULTS, {"budget_chars": 4000})
    prompt = mk.compose_prompt("Judge.", session, [], config)
    assert len(prompt) <= 4000
    assert "[goal] the standing goal" in prompt
    assert "message 199" in prompt and "message 000" not in prompt
    assert "reply 199" in prompt and "reply 000" not in prompt
    assert "earlier messages left out" in prompt
    assert "Alerts you already raised" not in prompt


def test_prompt_shows_earlier_alerts_with_the_agents_answer(tmp_path: Path) -> None:
    log = [
        user("ship the widget", timestamp="2026-01-05T10:00:00.000Z"),
        {
            **assistant({"type": "text", "text": "Later words settle this."}),
            "timestamp": "2026-01-05T10:20:00.000Z",
        },
    ]
    alert = {"at": 1767608000, "asked": "ship the widget", "seen": "x", "do": "Ship."}
    prompt = mk.compose_prompt("J", read(tmp_path, log), [alert], mk.DEFAULTS)
    past = prompt.split("# Alerts you already raised", 1)[1]
    assert "ASKED: ship the widget" in past
    assert "[agent] Later words settle this." in past


# Proof


def answer(asked_quote: str, seen_quote: str) -> str:
    return f'ASKED: "{asked_quote}"\nSEEN: "{seen_quote}"\nGAP: g\nDO: d'


@pytest.mark.parametrize(
    ("asked_quote", "seen_quote", "verdict"),
    [
        ("use medium effort", "starting at high effort", "ALERT"),
        ("Use MEDIUM effort!", "starting … high effort", "ALERT"),
        # Made up, too short, or not said by the side it is pinned on.
        ("use low effort", "starting at high effort", "UNPROVEN"),
        ("use medium effort", "starting at low effort", "UNPROVEN"),
        ("use", "starting at high effort", "UNPROVEN"),
        ("starting at high effort", "starting at high effort", "UNPROVEN"),
        ("use medium effort", "use medium effort", "UNPROVEN"),
    ],
)
def test_an_alert_needs_both_quotes_in_the_log(
    tmp_path, asked_quote, seen_quote, verdict
) -> None:
    session = read(
        tmp_path,
        [
            user("Please use medium effort."),
            assistant(
                {"type": "text", "text": "The audit is starting at high effort."}
            ),
        ],
    )
    text = answer(asked_quote, seen_quote)
    got, alert = mk.parse_answer(text, session, [])
    assert got == verdict
    if verdict == "ALERT":
        assert alert["asked_at"] == "log line 1"
        assert alert["seen_at"] == "You wrote, log line 2"
        # Either quote is enough to call it a repeat.
        for old in ({**alert, "seen": "x"}, {**alert, "asked": "x"}):
            assert mk.parse_answer(text, session, [old])[0] == "REPEAT"


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        ("ON TRACK", "ON TRACK"),
        ("Reading it.\n\n**ON TRACK**", "ON TRACK"),
        ("I think it is on track, mostly", "?"),
        ("", "?"),
    ],
)
def test_answers_without_an_alert(text: str, verdict: str) -> None:
    assert mk.parse_answer(text, mk.Session(), []) == (verdict, {})


def test_alert_shows_the_proof_and_is_sent_once(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT))
    project = make_project(tmp_path)
    run_hook(config, project)
    result = run_hook(config, project)
    assert result.returncode == mk.REWAKE_EXIT
    assert 'The person wrote (log line 5): "ship the widget"' in result.stderr
    assert 'Tool call, log line 2: "run the tests"' in result.stderr
    assert GAP in result.stderr
    assert mk.REPORT_FOOTER in result.stderr
    assert "Reading the log." not in result.stderr
    again = run_hook(config, project)
    assert (again.returncode, again.stderr) == (0, "")
    verdicts = [mk.metric_json(run / mk.METRICS_NAME) for run in run_dirs(tmp_path)]
    assert sorted(row["verdict"] for row in verdicts) == ["ALERT", "REPEAT"]


def test_unproven_alert_is_kept_but_not_sent(tmp_path: Path) -> None:
    body = ALERT.replace("run the tests", "drop the database")
    config = write_config(tmp_path, fake_checker(tmp_path, body))
    project = make_project(tmp_path)
    run_hook(config, project)
    result = run_hook(config, project)
    assert (result.returncode, result.stderr) == (0, "")
    verdict = (run_dirs(tmp_path)[0] / mk.VERDICT_NAME).read_text()
    assert verdict.startswith("VERDICT: UNPROVEN\n")
    assert "drop the database" in verdict


# When to check


def stamped_log(tmp_path: Path, age: float) -> Path:
    at = datetime.fromtimestamp(time.time() - age, timezone.utc).isoformat()
    entries = [
        user("ship the widget", timestamp=at),
        assistant({"type": "text", "text": "I will run the tests."}),
    ]
    return write_jsonl(tmp_path / "fresh.jsonl", entries)


def test_no_check_right_after_the_person_wrote(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, ALERT), interval_min=10)
    project = make_project(tmp_path)
    log = str(stamped_log(tmp_path, 60))
    run_hook(config, project, transcript_path=log)
    age_stamp(tmp_path, 601)
    assert run_hook(config, project, transcript_path=log).returncode == 0
    assert run_dirs(tmp_path) == []
    # The next check is due when the three minutes are over, not in ten.
    stamp = (session_dir(tmp_path) / mk.STAMP_NAME).stat().st_mtime
    assert abs(stamp + 600 - time.time() - 120) < 10
    stamped_log(tmp_path, 200)
    age_stamp(tmp_path, 601)
    assert run_hook(config, project, transcript_path=log).returncode == mk.REWAKE_EXIT


def test_alert_is_dropped_when_the_person_writes_during_the_check(tmp_path) -> None:
    log = stamped_log(tmp_path, 600)
    late = json.dumps(user("Never mind the widget"))
    checker = fake_checker(tmp_path, f"echo '{late}' >> '{log}'\n{ALERT}")
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    run_hook(config, project, transcript_path=str(log))
    result = run_hook(config, project, transcript_path=str(log))
    assert (result.returncode, result.stderr) == (0, "")
    row = mk.metric_json(run_dirs(tmp_path)[0] / mk.METRICS_NAME)
    assert (row["verdict"], row["generated"]) == ("OUTDATED", False)


def test_copilot_checker_runs_in_a_trusted_folder_without_hooks(tmp_path) -> None:
    copilot = script(
        tmp_path / "copilot",
        "cat >/dev/null\ngit rev-parse --show-toplevel >&2\n"
        "cat .github/copilot/settings.json >&2\n"
        'echo "$COPILOT_ALLOW_ALL ON TRACK" >&2\nexit 3',
    )
    folder = mk.checker_folder(tmp_path / "data")
    with pytest.raises(RuntimeError) as failure:
        mk.run_model([str(copilot)], folder, 10, "p")
    assert str(folder) in str(failure.value)
    assert '{"disableAllHooks": true}' in str(failure.value)
    assert "true ON TRACK" in str(failure.value)
    other = script(tmp_path / "other", 'echo "[${COPILOT_ALLOW_ALL:-unset}]"')
    assert mk.run_model([str(other)], folder, 10, None) == "[unset]"


# The trial


def test_stats_since_and_rated_alerts(tmp_path: Path) -> None:
    data = tmp_path / "data"
    rows = [
        ("20260101", "relevant", "corrected"),
        ("20260301", "relevant", "corrected"),
        ("20260302", "relevant", "not-corrected"),
        ("20260303", "false-alarm", "not-corrected"),
        ("20260304", None, None),
    ]
    for day, relevance, correction in rows:
        run = data / "runs" / "s1" / f"{day}-000000-abcdefgh"
        run.mkdir(parents=True)
        metric = {"status": "completed", "verdict": "OFF TRACK", "generated": True}
        (run / mk.METRICS_NAME).write_text(json.dumps(metric))
        (run / mk.RECEIPT_NAME).write_text('{"status": "delivered"}')
        if relevance:
            label = {"relevance": relevance, "correction": correction}
            (run / mk.ASSESSMENT_NAME).write_text(json.dumps(label))
    config = write_config(tmp_path, fake_checker(tmp_path, "true"))
    args = ("--config", str(config), "stats", "--json", "--since", "2026-03-01")
    result = json.loads(run_cli(*args).stdout)
    assert result["rated"] == {"rated": 3, "useful": 1, "wrong": 1}
    assert result["verdicts"]["ALERT"] == 4
    assert mk.stats(data)["rated"]["rated"] == 4
    assert run_cli(*args[:-1], "March").returncode == 2


@pytest.mark.parametrize(
    "text",
    [
        "You've hit your usage limit. Try again later.",
        "You've hit your limit \u00b7 resets 3pm",
        "Codex error: The usage limit has been reached",
    ],
)
def test_usage_limits_are_quota_failures(text):
    assert mk.retry_class(text) == "quota"


def test_checker_error_on_stdout_is_shown(tmp_path):
    checker = fake_checker(tmp_path, 'echo "Not logged in"; exit 1')
    with pytest.raises(RuntimeError, match="exited 1: Not logged in"):
        mk.run_model([str(checker)], tmp_path, 5, None)


def test_idle_gate_accepts_a_long_log_start(tmp_path, monkeypatch):
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "ON TRACK"'))
    config.write_text(
        config.read_text().replace('"interval_min": 0', '"interval_min": 10')
    )
    project = make_project(tmp_path)
    log = tmp_path / "session.jsonl"
    lines = (FIXTURES / "session.jsonl").read_text().splitlines()
    lines.insert(1, json.dumps({"type": "attachment", "text": "x" * 300_000}))
    log.write_text("\n".join(lines) + "\n")
    calls = tmp_path / "python-calls"
    script(
        tmp_path / "python3", f"echo call >> '{calls}'\nexec '{sys.executable}' \"$@\""
    )
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.delenv("MISSION_KEEPER_SKIP_GATE", raising=False)
    idle = event(project, hook_event_name="PostToolUse", transcript_path=str(log))
    for _ in range(3):
        assert run_cli("--config", str(config), "hook", stdin=idle).returncode == 0
    assert calls.read_text().splitlines() == ["call"]
