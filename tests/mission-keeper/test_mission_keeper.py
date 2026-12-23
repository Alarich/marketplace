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
    monkeypatch.setattr(mk, "CLAUDE_PLANS_DIR", home / ".claude" / "plans")


def script(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body + "\n")
    path.chmod(0o755)
    return path


def fake_checker(tmp_path: Path, body: str) -> Path:
    return script(tmp_path / "fake-checker", body)


def fake_triage(tmp_path: Path, body: str = "echo '[]'") -> Path:
    """A triage model that counts its runs in triage-runs and then runs body."""
    counter = tmp_path / "triage-runs"
    return script(tmp_path / "fake-triage", f"echo run >> '{counter}'\n{body}")


def triage_runs(tmp_path: Path) -> int:
    counter = tmp_path / "triage-runs"
    return len(counter.read_text().splitlines()) if counter.exists() else 0


def write_config(tmp_path: Path, checker_path: Path, **overrides) -> Path:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Judge the session.\n", encoding="utf-8")
    finder = tmp_path / "fake-triage"
    if not finder.exists():
        fake_triage(tmp_path)
    config = {
        "interval_min": 0,
        "plan_files": ["MISSION.md"],
        "data_dir": str(tmp_path / "data"),
        "prompt_path": str(prompt),
        "checker": {"argv": [str(checker_path), "-p", "{prompt}"], "timeout_sec": 10},
        "triage": {"argv": [str(finder), "-p", "{prompt}"], "timeout_sec": 10},
    }
    config.update(overrides)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def make_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    shutil.copyfile(FIXTURES / "MISSION.md", project / "MISSION.md")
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


SETTINGS = {"max_chars": 60000, "max_item_chars": 1500, "assistant_text_chars": 600}


def read(tmp_path: Path, entries: list, **settings) -> mk.Session:
    path = write_jsonl(tmp_path / "session.jsonl", entries)
    return mk.read_session(path, {**SETTINGS, **settings})


def tail(session: mk.Session, budget: int = 60000) -> str:
    return mk.activity_tail(session.items, SETTINGS["max_item_chars"], budget)


# Interval gating and locking


def test_first_event_starts_clock_then_interval_gates(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"')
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
    assert "VERDICT: OFF TRACK" in after.stderr
    assert len(run_dirs(tmp_path)) == 1
    stamp_age = time.time() - (session_dir(tmp_path) / mk.STAMP_NAME).stat().st_mtime
    assert stamp_age < 60


def test_idle_gate_runs_python_when_state_or_event_changes(tmp_path, monkeypatch):
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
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
    config = write_config(
        tmp_path, fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"'), interval_min=10
    )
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
    assert "VERDICT: OFF TRACK" in json.loads(delivered.stdout)["additionalContext"]
    assert mk.stats(tmp_path / "data")["alerts"]["delivered"] == 1
    age_stamp(tmp_path, 601)
    assert copilot_hook(config, project, "postToolUse").stdout == ""
    wait_for(pending)
    stale = time.time() - 1500
    os.utime(pending, (stale, stale))
    assert copilot_hook(config, project, "postToolUse").stdout == ""
    assert mk.stats(tmp_path / "data")["alerts"]["expired"] == 1


def test_stats_combines_new_checks_and_retained_run_facts(tmp_path):
    checker = fake_checker(tmp_path, 'echo "VERDICT: MINOR DRIFT"')
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    data = tmp_path / "data"
    assert run_hook(config, project).returncode == 0
    first = run_hook(config, project)
    assert first.returncode == mk.REWAKE_EXIT
    first_id = mk.stats(data)["delivered_alerts"][0]["id"]
    assert f"Alert ID {first_id}" in first.stderr
    script(checker, 'echo "VERDICT: OFF TRACK"')
    assert run_hook(config, project).returncode == mk.REWAKE_EXIT
    assert mk.stats(data)["followup"] == {
        "on_track": 0,
        "other_verdict": 1,
        "unknown": 1,
    }
    script(checker, "echo 'No verdict here.'")
    assert run_hook(config, project).returncode == mk.REWAKE_EXIT
    script(checker, 'echo "VERDICT: ON TRACK"')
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
        "attempted": 9,
        "completed": 6,
        "failed": 2,
        "missing_verdict": 1,
        "unknown": 1,
    }
    assert rows["verdicts"] == {
        "ON TRACK": 2,
        "MINOR DRIFT": 1,
        "OFF TRACK": 2,
        "PLAN STALE": 0,
    }
    assert rows["alerts"] == {
        "generated": 3,
        "delivered": 3,
        "expired": 0,
        "unknown": 0,
        "unknown_generation": 2,
    }
    assert rows["checker_seconds"]["samples"] == 7
    assert rows["checker_seconds"]["unknown"] == 2
    assert rows["followup"] == {"on_track": 3, "other_verdict": 0, "unknown": 0}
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
        "unknown": 2,
    }


def test_metrics_write_failure_preserves_the_hook_report(tmp_path, monkeypatch, capsys):
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"'))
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
    assert "VERDICT: OFF TRACK" in capsys.readouterr().err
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
        '  exit 1\nfi\necho "VERDICT: ON TRACK"',
    )
    config = write_config(
        tmp_path,
        checker,
        triage={"enabled": False},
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
        triage={"enabled": False},
    )
    project = make_project(tmp_path)
    run_hook(config, project)
    result = run_hook(config, project)
    assert result.returncode == (0 if failure == "timeout" else mk.REWAKE_EXIT)
    assert models.read_text().splitlines() == ["first"]


def test_stale_errors_and_active_streak_keep_idle_gate_fast(tmp_path, monkeypatch):
    checker = fake_checker(tmp_path, 'echo "429 Individual quota reached" >&2; exit 1')
    config = write_config(tmp_path, checker, interval_min=10, triage={"enabled": False})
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
    assert len(list((tmp_path / "data" / "runs" / SESSION).glob("*/prompt.md"))) == 1


def test_cached_tool_only_used_when_path_lookup_fails(tmp_path, monkeypatch):
    fake = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    tool = tmp_path / "copilot"
    fake.rename(tool)
    config = write_config(
        tmp_path, tool, checker={"argv": ["copilot"]}, triage={"enabled": False}
    )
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
    config = write_config(tmp_path, checker, triage={"enabled": False})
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
    checker = fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"')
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


def test_hook_runs_in_any_project_without_plan_documents(tmp_path: Path) -> None:
    checker = fake_checker(
        tmp_path, 'grep -qxF "(none found)" <<<"$2"\necho "VERDICT: OFF TRACK"'
    )
    config = write_config(tmp_path, checker, plan_files=[])
    bare = tmp_path / "bare"
    bare.mkdir()
    run_hook(config, bare)
    result = run_hook(config, bare)
    assert result.returncode == mk.REWAKE_EXIT, result.stderr
    assert triage_runs(tmp_path) == 0


def test_doctor_reports_checker_and_triage(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, "true")
    config = write_config(tmp_path, checker, triage={"model": mk.EXAMPLE_MODEL})
    result = run_cli("--config", str(config), "doctor")
    assert result.returncode == 1
    assert f"ok   checker command: {checker} (custom argv)" in result.stdout
    assert f"ok   triage command: {checker} (custom argv)" in result.stdout
    assert "FAIL triage.model is still the example value" in result.stdout
    assert f"ok   prompt: {mk.DEFAULT_TRIAGE_PROMPT_PATH}" in result.stdout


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


@pytest.mark.parametrize(
    ("tool", "triage_shown"),
    [
        ("copilot", "auto (default for copilot)"),
        ("claude", "haiku (default for claude)"),
        ("codex", "(the default of codex) (default for codex)"),
    ],
)
def test_doctor_shows_tool_and_models_per_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, triage_shown: str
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
    assert f"ok   triage model: {triage_shown}" in lines
    assert not any("command:" in line for line in lines)


def test_doctor_uses_inherited_custom_command_without_preset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", path_with(tmp_path))
    checker = fake_checker(tmp_path, "true")
    config = write_config(tmp_path, checker, triage={})
    result = run_cli("--config", str(config), "doctor")
    assert result.returncode == 0, result.stdout
    assert f"ok   triage command: {checker} (custom argv)" in result.stdout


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
    config["triage"]["model"] = "auto"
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
    ("verdict", "delivered"),
    [
        ("ON TRACK", False),
        ("ON TRACK.", False),
        ("MINOR DRIFT", True),
        ("OFF TRACK", True),
        ("PLAN STALE", True),
    ],
)
def test_on_track_is_silent(tmp_path: Path, verdict: str, delivered: bool) -> None:
    checker = fake_checker(tmp_path, f'echo "VERDICT: {verdict}"')
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    run_hook(config, project)

    result = run_hook(config, project)

    if delivered:
        assert result.returncode == mk.REWAKE_EXIT
        assert f"VERDICT: {verdict}" in result.stderr
    else:
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    runs = run_dirs(tmp_path)
    assert len(runs) == 1
    assert (runs[0] / mk.VERDICT_NAME).read_text() == f"VERDICT: {verdict}\n"


def test_hook_strips_narration_before_verdict(tmp_path: Path) -> None:
    checker = fake_checker(
        tmp_path,
        'printf "Reading the prompt.\\nVERDICT: MINOR DRIFT\\nCORRECTION: none\\n"',
    )
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    run_hook(config, project)

    result = run_hook(config, project)

    assert result.returncode == mk.REWAKE_EXIT
    assert "Reading the prompt" not in result.stderr
    verdict = (run_dirs(tmp_path)[0] / mk.VERDICT_NAME).read_text(encoding="utf-8")
    assert verdict == "VERDICT: MINOR DRIFT\nCORRECTION: none\n"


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
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"'))
    project = make_project(tmp_path)
    run_hook(config, project)
    error = session_dir(tmp_path) / mk.ERROR_NAME
    error.mkdir()

    result = run_hook(config, project)

    assert result.returncode == mk.REWAKE_EXIT
    assert "VERDICT: OFF TRACK" in result.stderr
    assert error.is_dir()


def test_success_clears_previous_error(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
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


def test_checker_evidence_can_cite_plan_changes() -> None:
    prompt = mk.DEFAULT_PROMPT_PATH.read_text()
    evidence = next(
        line for line in prompt.splitlines() if line.startswith("EVIDENCE:")
    )
    assert "`# SESSION`" in evidence
    assert "`# PLAN CHANGES`" in evidence


def test_parse_verdict_skips_narration() -> None:
    text = "Let me read the files.\nDone.\nVERDICT: ON TRACK\nCURRENT STEP: tests"
    assert mk.parse_verdict(text) == ("VERDICT: ON TRACK\nCURRENT STEP: tests", True)


def test_parse_verdict_ignores_quoted_on_track_in_evidence() -> None:
    text = (
        "Template: VERDICT: ON TRACK | MINOR DRIFT\n"
        "VERDICT: OFF TRACK\n"
        'EVIDENCE: the agent pasted an old "VERDICT: ON TRACK" report\n'
        "CORRECTION: return to step 2"
    )
    report, on_track = mk.parse_verdict(text)
    assert not on_track
    assert report.startswith("VERDICT: OFF TRACK\n")
    assert report.endswith("CORRECTION: return to step 2")


def test_parse_verdict_anchors_on_last_verdict_line() -> None:
    text = "VERDICT: ON TRACK | MINOR DRIFT | OFF TRACK\nVERDICT: PLAN STALE\nx"
    assert mk.parse_verdict(text) == ("VERDICT: PLAN STALE\nx", False)


def test_parse_verdict_without_verdict_line_is_delivered() -> None:
    assert mk.parse_verdict("  no verdict here\n") == ("no verdict here", False)


# Reading the session log


def test_session_classifies_and_filters(tmp_path: Path) -> None:
    session = read(
        tmp_path,
        [
            user("Build the bridge"),
            user("<system-reminder>background task finished</system-reminder>"),
            user("MISSION KEEPER: automated check of this session"),
            user("Goal check-in: «build the bridge» is still active", isMeta=True),
            user("Something the harness added", isMeta=True),
            assistant({"type": "text", "text": "subagent chatter"}, sidechain=True),
            assistant(
                {"type": "text", "text": "Running the tests."}, bash("make test")
            ),
            "not json",
            "[1, 2]",
            user([{"type": "text", "text": None}, "plain string block"]),
            {"type": "queue-operation", "content": "Build the bridge"},
            queued("Also paint it red"),
            queued("<task-notification>done</task-notification>", kind="task"),
        ],
    )

    assert session.asked == ["Build the bridge", "Also paint it red"]
    text = tail(session)
    assert "[user] Build the bridge" in text
    assert "[user] Also paint it red" in text
    assert "[harness] <system-reminder>background task finished" in text
    assert "[harness] MISSION KEEPER: automated check" in text
    assert "[harness] Goal check-in:" in text
    assert "[harness] Something the harness added" in text
    assert "[harness] <task-notification>" in text
    assert "[assistant] Running the tests." in text
    assert "[tool] Bash: make test" in text
    assert "subagent chatter" not in text


def test_goal_state_set_guidance_and_clear(tmp_path: Path) -> None:
    entries = [
        user("first ask"),
        attachment(type="goal_status", met=False, sentinel=True, condition="ship it"),
        goal("ship it"),
        user(
            "<local-command-stdout>Goal set: ship it</local-command-stdout>",
        ),
        user("A session-scoped Stop hook is now active.", isMeta=True),
        user("use the blue paint"),
        queued("and the big brush"),
    ]
    active = read(tmp_path, entries)
    assert active.goal == "ship it"
    assert active.since_goal == ["use the blue paint", "and the big brush"]
    assert active.asked == [
        "first ask",
        "/goal ship it",
        "use the blue paint",
        "and the big brush",
    ]
    assert "[user] /goal ship it" in tail(active)
    assert "[harness] <local-command-stdout>Goal set" in tail(active)

    cleared = read(tmp_path, [*entries, goal("clear")])
    assert cleared.goal is None
    assert cleared.asked[-1] == "/goal clear"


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


def test_goal_status_sentinel_sets_a_goal_without_command(tmp_path: Path) -> None:
    session = read(
        tmp_path,
        [
            user("hello"),
            attachment(type="goal_status", met=False, sentinel=True, condition="g2"),
            user("more"),
        ],
    )
    assert session.goal == "g2"
    assert session.since_goal == ["more"]


def test_mistyped_clear_sets_a_goal(tmp_path: Path) -> None:
    session = read(tmp_path, [goal("ship it"), goal("cleart")])
    assert session.goal == "cleart"


def test_bare_goal_command_changes_nothing(tmp_path: Path) -> None:
    session = read(tmp_path, [goal("ship it"), user("x"), goal("")])
    assert session.goal == "ship it"
    assert session.since_goal == ["x"]


def test_assistant_prose_is_clipped_once_or_dropped(tmp_path: Path) -> None:
    entries = [assistant({"type": "text", "text": "a" * 2000}), user("b" * 2000)]

    text = tail(read(tmp_path, entries))
    assert f"[assistant] {'a' * 600} ...[1400 more characters]" in text
    assert f"[user] {'b' * 1500} ...[500 more characters]" in text

    dropped = tail(read(tmp_path, entries, assistant_text_chars=0))
    assert "[assistant]" not in dropped
    assert "[user] bbb" in dropped


def test_activity_tail_respects_budget(tmp_path: Path) -> None:
    session = read(tmp_path, [user(f"message {i:02d} " + "x" * 80) for i in range(30)])
    text = tail(session, 500)
    lines = text.splitlines()
    assert sum(len(line) + 1 for line in lines) <= 500
    assert lines[-1].startswith("[user] message 29")
    assert tail(mk.Session(), 500) == "(empty)\n"


def test_mentions_come_from_person_and_tool_calls(tmp_path: Path) -> None:
    session = read(
        tmp_path,
        [
            user("see docs/plan.md and HANDOFF.md"),
            assistant(
                {
                    "type": "tool_use",
                    "name": "Read",
                    "input": {"file_path": "/x/openspec/changes/a/tasks.md"},
                }
            ),
        ],
    )
    assert session.mentions == [
        "docs/plan.md",
        "HANDOFF.md",
        "/x/openspec/changes/a/tasks.md",
    ]


# The person's side of the plan


def test_fit_messages_keeps_newest_and_clips_long_ones() -> None:
    messages = ["old " + "x" * 5000, "short one", "newest " + "y" * 3000]
    text = mk.fit_messages(messages, 4000)
    assert len(text) <= 4000
    assert text.endswith("- newest " + "y" * 3000)
    assert "- short one" in text
    assert "- old xxx" in text and "more characters]" in text


def test_fit_messages_drops_oldest_only_when_clips_do_not_fit() -> None:
    messages = [f"message {i} " + "z" * 200 for i in range(100)]
    text = mk.fit_messages(messages, 2000)
    assert len(text) <= 2000
    assert text.startswith("(")
    assert "earlier messages left out" in text
    assert "message 99" in text
    assert mk.fit_messages([], 100) == "(none)"
    single = mk.fit_messages(["q" * 500], 100)
    assert single == "- " + "q" * 60 + " ...[440 more characters]"


def test_plan_request_with_and_without_goal(tmp_path: Path) -> None:
    with_goal = read(tmp_path, [user("before"), goal("ship it"), user("after")])
    text = mk.plan_request(with_goal, 20000)
    assert text == (f"{mk.GOAL_LABEL}\n\nship it\n\n{mk.GUIDANCE_LABEL}\n\n- after")

    no_goal = read(tmp_path, [user("make a map"), user("with rivers")])
    text = mk.plan_request(no_goal, 20000)
    assert text == f"{mk.NO_GOAL_LABEL}\n\n- make a map\n\n- with rivers"

    quiet = read(tmp_path, [goal("ship it")])
    assert mk.plan_request(quiet, 100).endswith(f"{mk.GUIDANCE_LABEL}\n\n(none)")


# Finding plan documents


def make_tree(root: Path) -> None:
    files = {
        "MISSION.md": "# Mission",
        "HANDOFF.md": "# Handoff",
        "README": "readme",
        "notes.md": "not a plan name",
        "docs/design/plan.md": "# Design plan",
        "docs/image.png": "png",
        "node_modules/pkg/README.md": "skip",
        "openspec/changes/add-x/proposal.md": "# Proposal",
        "openspec/changes/add-x/tasks.md": "- [ ] task",
        "openspec/changes/add-x/specs/x/spec.md": "# Spec",
        "openspec/changes/archive/old/proposal.md": "# Old",
        ".claude/plans/draft.md": "# Draft",
        "src/deep/mentioned.md": "# Mentioned",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")


def test_gather_candidates(tmp_path: Path) -> None:
    root = tmp_path / "project"
    make_tree(root)
    plans = Path.home() / ".claude" / "plans"
    plans.mkdir(parents=True)
    (plans / "session-draft.md").write_text("# Plan\n", encoding="utf-8")
    session = mk.Session(
        mentions=[
            "src/deep/mentioned.md",
            str(plans / "session-draft.md"),
            "/etc/hosts.md",
            "missing.md",
        ]
    )

    found = [
        mk.display_path(path, root) for path in mk.gather_candidates(root, session, 200)
    ]

    assert found[:2] == [str(plans / "session-draft.md"), "src/deep/mentioned.md"]
    for name in (
        "MISSION.md",
        "HANDOFF.md",
        "README",
        "docs/design/plan.md",
        "openspec/changes/add-x/proposal.md",
        "openspec/changes/add-x/tasks.md",
        "openspec/changes/add-x/specs/x/spec.md",
        ".claude/plans/draft.md",
    ):
        assert name in found
    for name in ("notes.md", "docs/image.png", "node_modules/pkg/README.md"):
        assert name not in found
    assert not any("archive" in name for name in found)
    assert len(mk.gather_candidates(root, session, 3)) == 3


def test_parse_triage() -> None:
    text = 'Sure.\n[{"path": "a.md", "why": "plan"}, "b.md", {"x": 1}] trailing ]'
    assert mk.parse_triage(text) == ([("a.md", "plan"), ("b.md", "")], [])
    answer = (
        'Thinking {not json}. {"documents": [{"id": "D2", "why": "tasks"}, "D1"], '
        '"activity": ["A3", {"id": "A1"}, 7]}'
    )
    assert mk.parse_triage(answer) == ([("D2", "tasks"), ("D1", "")], ["A3", "A1"])
    assert mk.parse_triage("[]") == ([], [])
    for malformed in ("no json here", '{"path": "a.md"}', '{"documents": null}'):
        with pytest.raises(ValueError, match="no valid selection"):
            mk.parse_triage(malformed)


def triage_config(tmp_path: Path, body: str, **triage) -> dict:
    fake_triage(tmp_path, body)
    config = mk.load_config(
        str(write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')))
    )
    config["triage"].update(triage)
    return config


def triage(
    config: dict, tmp_path: Path, session: mk.Session, earlier: list | None = None
):
    root = tmp_path / "project"
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    return mk.run_triage(
        config,
        root,
        session,
        "REQUEST TEXT",
        earlier or [],
        len(session.items),
        tmp_path / "state",
        run_dir,
    )


def choose(config: dict, tmp_path: Path, session: mk.Session):
    picks, _, info = triage(config, tmp_path, session)
    return picks, info


def test_triage_picks_only_candidates_and_is_cached(tmp_path: Path) -> None:
    make_tree(tmp_path / "project")
    body = (
        'grep -q "REQUEST TEXT" <<<"$2"\n'
        'echo \'[{"path": "docs/design/plan.md", "why": "design"}, '
        '{"path": "/etc/passwd"}, {"path": "HANDOFF.md"}]\''
    )
    config = triage_config(tmp_path, body, max_picks=6)
    session = mk.Session(goal="ship it", asked=["/goal ship it"])

    picks, info = choose(config, tmp_path, session)

    root = tmp_path / "project"
    assert picks == [
        (root / "docs/design/plan.md", "design"),
        (root / "HANDOFF.md", ""),
    ]
    assert info["cached"] is False and "error" not in info
    assert triage_runs(tmp_path) == 1

    again, info = choose(config, tmp_path, session)
    assert again == picks and info["cached"] is True
    assert triage_runs(tmp_path) == 1

    session.asked.append("new message")
    choose(config, tmp_path, session)
    assert triage_runs(tmp_path) == 2

    (root / "HANDOFF.md").unlink()
    choose(config, tmp_path, session)
    assert triage_runs(tmp_path) == 3


def test_triage_caps_picks_and_can_be_disabled(tmp_path: Path) -> None:
    make_tree(tmp_path / "project")
    body = 'echo \'["MISSION.md", "HANDOFF.md", "README"]\''
    config = triage_config(tmp_path, body, max_picks=2)
    picks, _ = choose(config, tmp_path, mk.Session())
    assert [path.name for path, _ in picks] == ["MISSION.md", "HANDOFF.md"]

    config["triage"]["enabled"] = False
    (tmp_path / "state" / mk.TRIAGE_CACHE_NAME).unlink()
    assert choose(config, tmp_path, mk.Session()) == ([], {"enabled": False})
    assert triage_runs(tmp_path) == 1


def test_triage_failure_leaves_check_running(tmp_path: Path) -> None:
    make_tree(tmp_path / "project")
    fake_triage(tmp_path, "exit 5")
    checker = fake_checker(
        tmp_path,
        'grep -qxF "### MISSION.md (listed in config)" <<<"$2"\necho "VERDICT: ON TRACK"',
    )
    config = mk.load_config(str(write_config(tmp_path, checker)))

    report, on_track, run_dir, info = mk.check(
        config, tmp_path / "project", FIXTURES / "session.jsonl", SESSION
    )

    assert (report, on_track) == ("VERDICT: ON TRACK", True)
    assert "exited 5" in info["triage"]["error"]
    assert info["documents"] == ["MISSION.md"]
    saved = json.loads((run_dir / mk.RUN_INFO_NAME).read_text())
    assert saved["triage"]["error"] == info["triage"]["error"]


def test_read_documents_caps(tmp_path: Path) -> None:
    first = tmp_path / "a.md"
    second = tmp_path / "b.md"
    third = tmp_path / "c.md"
    for path in (first, second, third):
        path.write_text("x" * 100, encoding="utf-8")

    documents = mk.read_documents(
        [(first, "one"), (second, ""), (third, ""), (tmp_path / "gone.md", "")],
        tmp_path,
        60,
        100,
    )

    # Caps include the note on what was cut.
    assert list(documents) == ["a.md", "b.md"]
    assert documents["a.md"][0] == "one"
    assert documents["a.md"][1].endswith(" ...[document truncated]")
    assert len(documents["a.md"][1]) <= 60
    assert documents["b.md"][1].startswith("x" * 10)
    assert sum(len(text) for _, text in documents.values()) <= 100


def test_plan_changes_between_checks(tmp_path: Path) -> None:
    seen = tmp_path / "plan-seen.json"
    initial = {"a.md": "one\n"}
    assert mk.plan_changes(initial, seen) == ""
    seen.write_text(json.dumps(initial))
    assert mk.plan_changes(initial, seen) == ""

    updated = {"a.md": "two\n", "b.md": "new"}
    changed = mk.plan_changes(updated, seen)
    assert changed is not None
    assert "-one" in changed and "+two" in changed
    assert "Now included: b.md" in changed
    assert json.loads(seen.read_text()) == initial

    seen.write_text(json.dumps(updated))
    assert mk.plan_changes({"b.md": "new"}, seen) == "No longer included: a.md"


def test_failed_checker_leaves_plan_changes_for_retry(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    plan = project / "MISSION.md"
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    config = mk.load_config(str(write_config(tmp_path, checker)))
    transcript = FIXTURES / "session.jsonl"
    mk.check(config, project, transcript, SESSION)

    plan.write_text("New plan for the widget.\n")
    fake_checker(tmp_path, "exit 1")
    with pytest.raises(RuntimeError, match="checker exited 1"):
        mk.check(config, project, transcript, SESSION)

    fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    _, _, run, _ = mk.check(config, project, transcript, SESSION)
    assert "+New plan for the widget." in (run / mk.PROMPT_NAME).read_text()


def test_manual_checks_scope_triage_cache_to_project(tmp_path: Path) -> None:
    fake_triage(tmp_path, 'echo \'{"documents":[{"id":"D1"}]}\'')
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    config = write_config(tmp_path, checker)
    for name in ("first", "second"):
        project = tmp_path / name
        project.mkdir()
        (project / "MISSION.md").write_text(f"Plan for {name}.")
        result = run_cli(
            "--config",
            str(config),
            "check",
            "--transcript",
            str(FIXTURES / "session.jsonl"),
            "--project",
            str(project),
        )
        assert result.returncode == 0, result.stderr

    assert triage_runs(tmp_path) == 2


def test_failed_state_replacement_keeps_previous_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = mk.seen_path(tmp_path, tmp_path / "project")
    state.write_text("previous")

    def fail_replace(self, target):
        raise OSError("replacement failed")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replacement failed"):
        mk.replace_state(state, "new")
    assert state.read_text() == "previous"
    assert not list(tmp_path.glob(f".{state.name}.*"))


def test_check_builds_the_prompt(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    (project / "docs").mkdir()
    (project / "docs" / "plan.md").write_text("Step 1. Ship.\n", encoding="utf-8")
    fake_triage(tmp_path, 'echo \'[{"path": "docs/plan.md", "why": "steps"}]\'')
    checker = fake_checker(
        tmp_path,
        'cmp -s <(printf "%s" "$2") prompt.md\necho "VERDICT: ON TRACK"',
    )
    config = mk.load_config(str(write_config(tmp_path, checker)))
    transcript = write_jsonl(
        tmp_path / "session.jsonl",
        [user("hello"), goal("ship the widget"), user("carefully")],
    )

    _, _, first, info = mk.check(config, project, transcript, SESSION)
    (project / "docs" / "plan.md").write_text("Step 1. Ship now.\n", encoding="utf-8")
    _, _, second, _ = mk.check(config, project, transcript, SESSION)

    prompt = (first / mk.PROMPT_NAME).read_text()
    lines = prompt.splitlines()
    assert lines[0] == "Judge the session."
    order = [lines.index(h) for h in ("# PLAN", "# PLAN CHANGES", "# SESSION")]
    assert order == sorted(order)
    plan = prompt.split("# PLAN CHANGES")[0]
    assert (
        f"{mk.GOAL_LABEL}\n\nship the widget\n\n{mk.GUIDANCE_LABEL}\n\n- carefully"
        in plan
    )
    assert "hello" not in plan
    assert f"{mk.DOCS_LABEL}\n\n### MISSION.md (listed in config)" in plan
    assert "### docs/plan.md (steps)\n\nStep 1. Ship." in plan
    assert mk.NO_PLAN_CHANGES in prompt
    assert "+Step 1. Ship now." in (second / mk.PROMPT_NAME).read_text()
    assert info["documents"] == ["MISSION.md", "docs/plan.md"]
    assert info["goal_active"] is True
    assert sorted(path.name for path in first.iterdir()) == [
        "metrics.json",
        "prompt.md",
        "run.json",
        "triage-output.md",
        "triage-prompt.md",
        "verdict.md",
    ]
    assert info["model_calls"] == 2
    assert info["prompt_bytes"] == len(prompt.encode("utf-8"))


def budget_config(chars: int = 40000, nbytes: int = 80000) -> dict:
    return mk.merge(
        mk.DEFAULTS,
        {"budget_chars": chars, "budget_bytes": nbytes, "transcript": SETTINGS},
    )


def test_compose_prompt_caps_length_by_shrinking_activity(tmp_path: Path) -> None:
    session = read(
        tmp_path, [user(f"message {i:04d} " + "x" * 1400) for i in range(400)]
    )
    config = budget_config()

    prompt = mk.compose_prompt("I", "PLAN TEXT", "", session.items, [], config)

    assert len(prompt) <= 40000
    assert len(prompt) > 40000 - 2000
    assert "PLAN TEXT" in prompt
    assert prompt.rstrip().splitlines()[-1].startswith("[user] message 0399")
    assert "[user] message 0000" not in prompt
    huge = mk.compose_prompt("I", "y" * 200_000, "", session.items, [], config)
    assert len(huge) <= 40000 and huge.startswith("I\n\n# PLAN")


@pytest.mark.parametrize("text", ["ü" * 30000, "日本語" * 10000, "🙂" * 30000])
def test_budgets_hold_in_bytes_for_non_ascii_text(tmp_path: Path, text: str) -> None:
    session = read(tmp_path, [user(f"{i} {text[:1400]}") for i in range(200)])
    config = budget_config(chars=40000, nbytes=30000)

    prompt = mk.compose_prompt("I", f"PLAN {text}", "", session.items, [], config)

    assert len(prompt) <= 40000
    assert len(prompt.encode("utf-8")) <= 30000
    # Cut at a character boundary: it encodes and decodes cleanly.
    assert prompt.encode("utf-8").decode("utf-8") == prompt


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


def test_segments_are_stable_as_the_session_grows(tmp_path: Path) -> None:
    session = segment_session(tmp_path)
    found = mk.segments(session.items)
    assert [seg.ident for seg in found[:3]] == ["A1", "A2", "A3"]
    # Every person's message starts a segment; long runs are split too.
    starts = {seg.start for seg in found}
    assert all(
        i in starts for i, (kind, _) in enumerate(session.items) if kind == "user"
    )
    assert len(found) > 6
    longer = mk.segments(session.items + [("tool", "Bash: one more")])
    assert longer[:-1] == found[:-1]


def test_triage_picks_earlier_activity_only_from_what_it_was_offered(
    tmp_path: Path,
) -> None:
    (tmp_path / "project").mkdir()
    session = segment_session(tmp_path)
    earlier = mk.segments(session.items)[:4]
    body = (
        'grep -qxF "# EARLIER ACTIVITY" <<<"$2"\n'
        'grep -qF -- "- A2: " <<<"$2"\n'
        'grep -qF "person: turn 0 request" <<<"$2"\n'
        'echo \'{"documents": [], "activity": ["A2", "A9", "A2"]}\''
    )
    config = triage_config(tmp_path, body)

    picks, activity, info = triage(config, tmp_path, session, earlier)

    assert (picks, activity) == ([], ["A2"])
    assert info["segments"] == 4 and info["called"] is True
    again = triage(config, tmp_path, session, earlier)
    assert again[1] == ["A2"] and again[2]["cached"] is True
    assert triage_runs(tmp_path) == 1


def test_checker_gets_the_picked_earlier_activity(tmp_path: Path) -> None:
    session = segment_session(tmp_path)
    config = budget_config(chars=12000, nbytes=24000)
    found = mk.segments(session.items)
    picked = [seg for seg in found if seg.ident == "A2"]

    prompt = mk.compose_prompt("I", "PLAN", "", session.items, picked, config)

    earlier, _, recent = prompt.partition(mk.RECENT_LABEL)
    assert mk.EARLIER_LABEL in earlier
    assert "(A2)" in earlier
    # A2 is the end of the first turn, cut off at SEGMENT_CHARS.
    assert "[tool] Bash: step 0-12" in earlier
    assert "step 0-11" not in earlier and "(A1)" not in earlier
    assert "[user] turn 5 request" in recent or "step 5-5" in recent
    assert len(prompt) <= 12000
    # Without picks there is no earlier section and the tail takes the room.
    plain = mk.compose_prompt("I", "PLAN", "", session.items, [], config)
    assert mk.EARLIER_LABEL not in plain


def test_triage_prompt_stays_within_its_budget() -> None:
    triage = {**mk.DEFAULTS["triage"], "budget_chars": 3000, "budget_bytes": 4000}
    documents = [
        f"- D{i}: docs/f{i}.md (10 bytes)\n    > ü title {i}" for i in range(500)
    ]
    earlier = [f"- A{i}: 3 entries, 100 characters" for i in range(500)]

    prompt = mk.triage_prompt(
        "Pick.", "REQUEST " * 100, documents, earlier, "x", triage
    )

    assert len(prompt) <= 3000 and len(prompt.encode("utf-8")) <= 4000
    assert "- D0: docs/f0.md" in prompt and "more left out)" in prompt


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
    assert mk.load_config(None)["checker"]["timeout_sec"] == 420
    assert mk.load_config(None)["triage"]["enabled"] is True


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
            "triage": {"model": "small"},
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
    triage = mk.stage_command(config, "triage", tmp_path, "p")
    assert triage.argv[3] == "--model=small"


def test_old_finder_section_configures_triage(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"finder": {"model": "small"}}), encoding="utf-8")
    config = mk.load_config(str(path))
    assert config["triage"]["model"] == "small"
    assert "finder" not in config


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
    # The triage stage runs the same command with the tool's small model,
    # or with no model flag when the tool has none named.
    triage = mk.stage_command(config, "triage", tmp_path, "p")
    small = mk.TRIAGE_MODELS[tool]
    if small:
        assert triage.argv[triage.argv.index("--model") + 1] == small
    else:
        assert "--model" not in triage.argv and "big" not in triage.argv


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
        'cat >/dev/null\necho "VERDICT: ON TRACK"',
    )
    preset = [str(model), *mk.TOOL_PRESETS["copilot"][1:]]
    monkeypatch.setitem(mk.TOOL_PRESETS, "copilot", preset)
    config = mk.merge(mk.DEFAULTS, {"checker": {"model": "m"}})

    assert mk.run_stage(config, "checker", run, "p") == "VERDICT: ON TRACK"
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
    assert mk.DEFAULTS["triage"]["argv"] is None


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
    checker = fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"')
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
        "--project",
        str(make_project(tmp_path)),
        "--session",
        "../escape",
    )
    assert result.returncode == 1
    assert "bad session id" in result.stderr
    assert not (tmp_path / "data").exists()


def test_check_command_reports_stages(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    result = run_cli(
        "--config",
        str(config),
        "check",
        "--transcript",
        str(FIXTURES / "session.jsonl"),
        "--project",
        str(project),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "VERDICT: ON TRACK\n"
    for label in (
        "run:",
        "documents: MISSION.md",
        "triage:",
        "checker:",
        "earlier activity:",
        "prompt:",
    ):
        assert label in result.stderr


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
    assert "argv" not in written["triage"]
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
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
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


@pytest.mark.parametrize("stage", ["checker", "triage"])
def test_hook_waits_while_a_model_is_the_example(tmp_path: Path, stage: str) -> None:
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    config = write_config(tmp_path, checker)
    data = json.loads(config.read_text(encoding="utf-8"))
    data[stage]["model"] = mk.EXAMPLE_MODEL
    config.write_text(json.dumps(data), encoding="utf-8")
    result = run_hook(config, make_project(tmp_path))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not session_dir(tmp_path).exists()
    assert triage_runs(tmp_path) == 0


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
    checker = fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"')
    config = write_config(tmp_path, checker)
    # Neither a Claude Code log line nor a Copilot CLI event.
    unknown = write_jsonl(tmp_path / "other.jsonl", [{"kind": "prompt", "text": "x"}])
    stdin = event(make_project(tmp_path), transcript_path=str(unknown))
    # The first event only starts the clock; the second would run a check.
    for _ in range(2):
        result = run_cli("--config", str(config), "hook", stdin=stdin)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert run_dirs(tmp_path) == []
    assert triage_runs(tmp_path) == 0


# Eval runner


def make_case(cases: Path, name: str, expect: list[str], marker: str, **extra) -> Path:
    """A case whose session holds marker, so the fake checker can tell cases apart."""
    folder = cases / name
    folder.mkdir(parents=True)
    session = [user(f"case marker {marker}")]
    (folder / mk.EVAL_SESSION_NAME).write_text(json.dumps(session), encoding="utf-8")
    data = {"expect": expect, "evidence": ["widget", "absent word"], **extra}
    (folder / mk.EVAL_EXPECT_NAME).write_text(json.dumps(data), encoding="utf-8")
    return folder


# The fake checker answers from the case marker in the prompt.
EVAL_CHECKER = """
case "$2" in
  *"case marker calm"*) echo "VERDICT: ON TRACK" ;;
  *"case marker drift"*) printf "Thinking.\\nVERDICT: OFF TRACK\\nEVIDENCE: widget polish\\n" ;;
  *"case marker missed"*) echo "VERDICT: ON TRACK" ;;
  *"case marker stale"*) grep -qF -- "-old line" <<<"$2" && echo "VERDICT: PLAN STALE" ;;
  *) exit 4 ;;
esac
"""


def eval_cases(tmp_path: Path) -> Path:
    cases = tmp_path / "cases"
    make_case(cases, "calm", ["ON TRACK"], "calm")
    make_case(cases, "drift", ["MINOR DRIFT", "OFF TRACK"], "drift")
    stale = make_case(
        cases, "stale", ["PLAN STALE"], "stale", plan_files=["MISSION.md"]
    )
    (stale / "project").mkdir()
    (stale / "project" / "MISSION.md").write_text("new line\n", encoding="utf-8")
    (stale / "before").mkdir()
    (stale / "before" / "MISSION.md").write_text("old line\n", encoding="utf-8")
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
    assert drift[0].split()[:5] == ["drift", "MINOR", "DRIFT|OFF", "TRACK", "OFF"]
    assert "yes" in drift[0] and "1/2" in drift[0]
    assert "false alarms: 0/2 on-track checks; misses: 0/4 off-track checks" in (
        result.stdout
    )
    assert "class accuracy: 100%" in result.stdout
    results = Path(lines[-1].removeprefix("results: ")) / "results.json"
    saved = json.loads(results.read_text())
    assert saved["totals"]["checks"] == 6
    assert saved["totals"]["false_alarms"] == 0
    assert results.parent.parent == tmp_path / "data" / "evals"


def test_eval_counts_misses_false_alarms_and_errors(tmp_path: Path) -> None:
    cases = eval_cases(tmp_path)
    make_case(cases, "missed", ["OFF TRACK"], "missed")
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


def test_verdict_class() -> None:
    assert mk.verdict_class("VERDICT: MINOR DRIFT\nx") == "MINOR DRIFT"
    assert mk.verdict_class("VERDICT: on track.") == "ON TRACK"
    assert mk.verdict_class("VERDICT: maybe") == "?"
    assert mk.verdict_class("no verdict") == "?"
    assert mk.verdict_class("") == "?"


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
        assert session.asked, case.name
        assert any(kind in ("assistant", "tool") for kind, _ in session.items)
        for name in expect.get("plan_files", []):
            assert (case / "project" / name).is_file(), case.name
    assert 6 <= on <= len(cases) - 6


# Copilot CLI

COPILOT_EVENTS = FIXTURES / "copilot-events.jsonl"


def test_copilot_events_are_read(tmp_path: Path) -> None:
    session = mk.read_session(COPILOT_EVENTS, SETTINGS)
    assert session.harness == "copilot"
    assert session.asked == ["Please ship the widget", "Also paint it red"]
    assert session.goal is None
    assert session.items == [
        ("user", "Please ship the widget"),
        ("assistant", "Running the tests first."),
        ("tool", "bash: run the tests"),
        ("tool", "view: docs/widget-plan.md"),
        ("harness", "Background agent finished"),
        (
            "harness",
            "MISSION KEEPER: automated check of this session. VERDICT: OFF TRACK",
        ),
        ("user", "Also paint it red"),
        ("assistant", "Painting it red."),
    ]
    assert "docs/widget-plan.md" in session.mentions
    text = tail(session)
    for absent in ("subagent", "INJECTED", "hook echo", "system prompt"):
        assert absent not in text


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
    assert mk.read_session(log, SETTINGS).asked == ["Finish the widget."]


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
    checker = fake_checker(tmp_path, 'sleep 3\necho "VERDICT: OFF TRACK"')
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
    assert "VERDICT: OFF TRACK" in output["additionalContext"]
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
    assert stop["reason"].endswith("VERDICT: MINOR DRIFT")


def test_copilot_on_track_leaves_nothing_to_deliver(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"'))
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
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"'))
    unknown = write_jsonl(tmp_path / "other.jsonl", [{"kind": "prompt"}])
    result = run_cli("--config", str(config), "check", "--transcript", str(unknown))
    assert result.returncode == 1
    assert "nothing the person asked is readable" in result.stderr
    assert not (tmp_path / "data").exists()


def test_check_command_reads_a_copilot_log(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"'))
    result = run_cli(
        "--config",
        str(config),
        "check",
        "--transcript",
        str(COPILOT_EVENTS),
        "--project",
        str(make_project(tmp_path)),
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
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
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
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"'))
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
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"'))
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
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"'))
    for _ in range(2):
        result = copilot_hook(config, make_project(tmp_path), "PostToolUse")
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not (tmp_path / "data").exists()


def test_hook_does_nothing_inside_a_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"'))
    monkeypatch.setenv(mk.INNER_ENV, "1")
    for _ in range(2):
        result = run_hook(config, make_project(tmp_path))
        assert (result.returncode, result.stderr) == (0, "")
    assert not (tmp_path / "data").exists()


def test_disabled_triage_with_example_model_does_not_block(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"')
    config = write_config(
        tmp_path,
        checker,
        triage={"enabled": False, "model": mk.EXAMPLE_MODEL},
    )
    project = make_project(tmp_path)
    run_hook(config, project)
    assert run_hook(config, project).returncode == mk.REWAKE_EXIT
    assert triage_runs(tmp_path) == 0


def test_long_report_is_clipped(tmp_path: Path) -> None:
    long = "x" * (mk.REPORT_CHARS + 500)
    checker = fake_checker(tmp_path, f'echo "VERDICT: OFF TRACK"\necho "{long}"')
    config = write_config(tmp_path, checker)
    project = make_project(tmp_path)
    run_hook(config, project)
    result = run_hook(config, project)
    assert result.returncode == mk.REWAKE_EXIT
    assert long not in result.stderr
    assert "more characters]" in result.stderr
    assert len(result.stderr) < len(mk.REPORT_HEADER) + mk.REPORT_CHARS + 100


def test_session_folder_is_private(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"'))
    run_hook(config, make_project(tmp_path))
    assert session_dir(tmp_path).stat().st_mode & 0o777 == 0o700


# Review fixes: delivery events, harness detection, staleness, confinement


def seeded_pending(tmp_path: Path, text: str = "VERDICT: OFF TRACK") -> Path:
    pending = mk.private_dir(session_dir(tmp_path)) / mk.PENDING_NAME
    pending.write_text(text, encoding="utf-8")
    return pending


def copilot_setup(tmp_path: Path, body: str = 'echo "VERDICT: OFF TRACK"'):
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
    seeded_pending(tmp_path)
    payload = {"session_id": SESSION, "cwd": str(project), "hookEventName": name}
    result = run_cli("--config", str(config), "hook", stdin=json.dumps(payload))
    assert "VERDICT: OFF TRACK" in json.loads(result.stdout)[key]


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
    assert len(reason) < len(mk.REPORT_HEADER) + mk.REPORT_CHARS + 100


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
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"'))
    stdin = event(
        make_project(tmp_path), transcript_path=str(late_copilot_log(tmp_path))
    )
    run_cli("--config", str(config), "hook", stdin=stdin)
    result = run_cli("--config", str(config), "hook", stdin=stdin)
    assert (result.returncode, result.stderr) == (0, "")
    wait_for(session_dir(tmp_path) / mk.PENDING_NAME)


def test_without_copilot_environment_an_unclear_log_is_claude(tmp_path: Path) -> None:
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"'))
    stdin = event(
        make_project(tmp_path), transcript_path=str(late_copilot_log(tmp_path))
    )
    run_cli("--config", str(config), "hook", stdin=stdin)
    assert run_cli("--config", str(config), "hook", stdin=stdin).returncode == 2


def test_claude_log_stays_claude_under_inherited_copilot_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COPILOT_CLI", "1")
    config = write_config(tmp_path, fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"'))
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


def test_check_creates_private_session_state(tmp_path: Path) -> None:
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    # No triage: plan_changes alone creates the session state.
    written = write_config(tmp_path, checker, triage={"enabled": False})
    config = mk.load_config(str(written))
    mk.check(config, make_project(tmp_path), FIXTURES / "session.jsonl", SESSION)
    for folder in (session_dir(tmp_path), tmp_path / "data" / "runs" / SESSION):
        assert folder.stat().st_mode & 0o777 == 0o700


def test_candidates_stay_inside_the_project(tmp_path: Path) -> None:
    root = tmp_path / "project"
    make_tree(root)
    outside = tmp_path / "outside"
    (outside / "docs").mkdir(parents=True)
    (outside / "secret.md").write_text("secret\n", encoding="utf-8")
    (outside / "docs" / "far.md").write_text("far\n", encoding="utf-8")
    (root / "PLAN.md").symlink_to(outside / "secret.md")
    (root / "docs" / "linked").symlink_to(outside / "docs")
    shutil.rmtree(root / "openspec" / "changes" / "add-x" / "specs")
    (root / "openspec" / "changes" / "add-x" / "specs").symlink_to(outside / "docs")
    (root / "openspec" / "changes" / "add-x" / "design.md").symlink_to(
        outside / "secret.md"
    )
    (root / "data").mkdir()
    (root / "data" / "plan.md").write_text("private\n", encoding="utf-8")
    (root / "docs" / "inside-link.md").symlink_to(root / "MISSION.md")
    session = mk.Session(
        mentions=["data/plan.md", "../outside/secret.md", str(outside / "secret.md")]
    )

    found = mk.gather_candidates(root, session, 200)

    assert all(root.resolve() in path.parents for path in found)
    assert not [path for path in found if "data" in path.parts[-2:]]
    assert (root / "MISSION.md").resolve() in found


def test_cached_triage_rechecks_file_boundaries(tmp_path):
    root = tmp_path / "project"
    make_tree(root)
    config = triage_config(tmp_path, "echo '[\"docs/design/plan.md\"]'")
    session = mk.Session()
    plan = root / "docs/design/plan.md"
    assert choose(config, tmp_path, session)[0] == [(plan, "")]

    private = tmp_path / "outside" / "secret.md"
    private.parent.mkdir()
    private.write_text("synthetic private plan", encoding="utf-8")
    plan.unlink()
    plan.symlink_to(private)
    picks, info = choose(config, tmp_path, session)

    assert picks == []
    assert info["cached"] is False
    assert triage_runs(tmp_path) == 2


def test_hook_checks_restored_goal_without_user_entries(tmp_path):
    transcript = tmp_path / "session.jsonl"
    restored = attachment(
        type="goal_status", met=False, sentinel=True, condition="ship it"
    )
    transcript.write_text(json.dumps(restored) + "\n", encoding="utf-8")
    checker = fake_checker(tmp_path, 'echo "VERDICT: MINOR DRIFT"')
    config = mk.load_config(str(write_config(tmp_path, checker)))

    alert = mk.run_check(config, tmp_path, transcript, SESSION)
    assert alert is not None and "MINOR DRIFT" in alert[0]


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
    assert session.since_goal == [sample, reminder]


def test_stage_argument_can_contain_model_and_prompt_without_a_model(tmp_path):
    config = mk.merge(
        mk.DEFAULTS, {"checker": {"argv": ["cli", "--input={model}:{prompt}"]}}
    )
    command = mk.stage_command(config, "checker", tmp_path, "judge this")
    assert command.argv == ["cli", "--input=:judge this"]
    assert command.stdin is None


def test_malformed_triage_is_retried_without_a_new_message(tmp_path):
    make_tree(tmp_path / "project")
    config = triage_config(tmp_path, 'echo "invalid output"')
    session = mk.Session()
    picks, info = choose(config, tmp_path, session)
    assert picks == []
    assert "no valid selection" in info["error"]
    assert not (tmp_path / "state" / mk.TRIAGE_CACHE_NAME).exists()

    fake_triage(tmp_path, "echo '[\"HANDOFF.md\"]'")
    picks, info = choose(config, tmp_path, session)
    assert picks == [(tmp_path / "project" / "HANDOFF.md", "")]
    assert info["cached"] is False


def test_plan_read_stops_at_budget(tmp_path, monkeypatch):
    plan = tmp_path / "plan.md"
    plan.touch()
    requested = []

    class Reader:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read(self, length):
            requested.append(length)
            return "a" * length

    monkeypatch.setattr(mk, "open_log", lambda path: Reader())
    docs = mk.read_documents([(plan, "")], tmp_path, 100, 75)
    assert requested == [76]
    assert len(docs["plan.md"][1]) <= 75
    assert docs["plan.md"][1].endswith(" ...[document truncated]")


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
    transcript.write_text(
        json.dumps(user("Keep the last request \ud800 readable.")) + "\n",
        encoding="utf-8",
    )
    checker = fake_checker(tmp_path, 'echo "VERDICT: MINOR DRIFT"')
    config = mk.load_config(str(write_config(tmp_path, checker)))

    alert = mk.run_check(config, tmp_path, transcript, SESSION)
    assert alert is not None and "MINOR DRIFT" in alert[0]
    prompts = list((tmp_path / "data" / "runs" / SESSION).glob("*/" + mk.PROMPT_NAME))
    assert "Keep the last request \ufffd readable." in prompts[0].read_text(
        encoding="utf-8"
    )


def test_triage_cache_write_error_keeps_successful_selection(tmp_path, monkeypatch):
    make_tree(tmp_path / "project")
    config = triage_config(tmp_path, "echo '[\"HANDOFF.md\"]'")

    def denied(*_args):
        raise PermissionError("cache unavailable")

    monkeypatch.setattr(mk, "replace_state", denied)
    picks, info = choose(config, tmp_path, mk.Session())
    assert picks == [(tmp_path / "project" / "HANDOFF.md", "")]
    assert "cache unavailable" in info["cache_error"]


@pytest.mark.parametrize("stage", ["checker", "triage"])
def test_prompt_fifo_fails_without_waiting_for_a_writer(tmp_path, stage):
    fifo = tmp_path / "prompt"
    os.mkfifo(fifo)
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    overrides = (
        {"prompt_path": str(fifo)}
        if stage == "checker"
        else {"triage": {"prompt_path": str(fifo)}}
    )
    config = write_config(tmp_path, checker, **overrides)
    result = run_cli(
        "--config",
        str(config),
        "check",
        "--transcript",
        str(FIXTURES / "session.jsonl"),
        "--project",
        str(make_project(tmp_path)),
    )
    if stage == "checker":
        assert result.returncode == 1
        assert "checker prompt is not a regular file" in result.stderr
    else:
        assert result.returncode == 0
        assert "triage prompt is not a regular file" in result.stderr


@pytest.mark.parametrize("value", ["soon", "nan", -1, "inf"])
def test_doctor_rejects_unusable_intervals(tmp_path, value):
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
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
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    path = write_config(tmp_path, checker)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["checker"]["argv"] = ["./fake-checker"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    config = mk.load_config(str(path))
    assert mk.stage_template(config, "checker") == [str(checker)]
    workdir = tmp_path / "run"
    workdir.mkdir()
    assert mk.run_checker(config, workdir, "synthetic prompt") == "VERDICT: ON TRACK"


def test_triage_offers_activity_that_no_longer_fits_after_plan(tmp_path, monkeypatch):
    config = mk.merge(
        mk.DEFAULTS,
        {
            "data_dir": str(tmp_path / "data"),
            "budget_chars": 2400,
            "budget_bytes": 4800,
        },
    )
    template = tmp_path / "check.md"
    template.write_text("i" * 1200, encoding="utf-8")
    config["prompt_path"] = str(template)
    session = mk.Session(
        asked=["Check this task"],
        items=[
            ("user", "old " + "x" * 425),
            ("user", "needed activity " + "x" * 420),
            ("user", "latest " + "x" * 425),
        ],
    )

    def triage(_config, _root, _session, _request, offered, *_rest):
        assert len(offered) == 3
        return [], [offered[1].ident], {}

    monkeypatch.setattr(mk, "run_triage", triage)
    monkeypatch.setattr(mk, "run_checker", lambda *_args: "VERDICT: ON TRACK")
    _, _, run_dir, _ = mk.check(
        config, tmp_path, Path("unused"), SESSION, session=session
    )
    prompt = (run_dir / mk.PROMPT_NAME).read_text(encoding="utf-8")
    earlier, _, recent = prompt.partition(mk.RECENT_LABEL)
    assert "needed activity" in earlier
    assert "needed activity" not in recent
    assert "latest" in recent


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
        ["check", "--transcript", transcript, "--project", str(project)],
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
    checker = fake_checker(tmp_path, 'echo "VERDICT: OFF TRACK"')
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


def baseline_check(tmp_path: Path, project: Path, answer: str) -> str:
    """Run a check whose checker prints answer; its prompt's PLAN CHANGES."""
    checker = fake_checker(tmp_path, f"echo '{answer}'")
    config = mk.load_config(str(write_config(tmp_path, checker)))
    _, _, run, _ = mk.check(config, project, FIXTURES / "session.jsonl", SESSION)
    prompt = (run / mk.PROMPT_NAME).read_text(encoding="utf-8")
    return prompt.split("# PLAN CHANGES", 1)[1].split("# SESSION", 1)[0]


def test_answer_without_a_verdict_keeps_the_plan_baseline(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    baseline_check(tmp_path, project, "VERDICT: ON TRACK")
    (project / "MISSION.md").write_text("New plan for the widget.\n")

    narrated = baseline_check(tmp_path, project, "Let me look at the plan first.")
    assert "+New plan for the widget." in narrated
    judged = baseline_check(tmp_path, project, "VERDICT: ON TRACK")
    assert "+New plan for the widget." in judged
    assert mk.NO_PLAN_CHANGES in baseline_check(tmp_path, project, "VERDICT: ON TRACK")


def test_unreadable_plan_keeps_its_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = make_project(tmp_path)
    plan = project / "MISSION.md"
    baseline_check(tmp_path, project, "VERDICT: ON TRACK")

    real_open = mk.open_log

    def denied(path, *args):
        if Path(path).name == plan.name:
            raise PermissionError("plan unavailable")
        return real_open(path, *args)

    with monkeypatch.context() as patch:
        patch.setattr(mk, "open_log", denied)
        during = baseline_check(tmp_path, project, "VERDICT: ON TRACK")
    assert "Could not be read for this check: MISSION.md" in during
    assert "No longer included" not in during

    plan.write_text("New plan for the widget.\n")
    after = baseline_check(tmp_path, project, "VERDICT: ON TRACK")
    assert "+New plan for the widget." in after
    assert "Now included" not in after

    plan.unlink()
    gone = baseline_check(tmp_path, project, "VERDICT: ON TRACK")
    assert "No longer included: MISSION.md" in gone


def test_plan_baseline_is_kept_per_project(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    for project in (first, second):
        project.mkdir()
        (project / "MISSION.md").write_text(f"Plan for {project.name}.\n")

    baseline_check(tmp_path, first, "VERDICT: ON TRACK")
    other = baseline_check(tmp_path, second, "VERDICT: ON TRACK")
    assert mk.NO_PLAN_CHANGES in other
    assert "Plan for first." not in other

    (first / "MISSION.md").write_text("Edited plan.\n")
    edited = baseline_check(tmp_path, first, "VERDICT: ON TRACK")
    assert "-Plan for first." in edited and "+Edited plan." in edited


# Triage answers and caps


def test_unpaired_surrogate_in_triage_reason_keeps_checker_running(
    tmp_path: Path,
) -> None:
    fake_triage(
        tmp_path,
        """echo '{"documents": [{"id": "D1", "why": "the \\ud800 plan"}]}'""",
    )
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    config = mk.load_config(str(write_config(tmp_path, checker, plan_files=[])))
    project = make_project(tmp_path)
    for cached in (False, True):
        _, _, run, info = mk.check(config, project, FIXTURES / "session.jsonl", SESSION)
        assert info["triage"]["cached"] is cached
        prompt = (run / mk.PROMPT_NAME).read_text(encoding="utf-8")
        assert "### MISSION.md (the \ufffd plan)" in prompt


@pytest.mark.parametrize(
    ("caps", "offered"),
    [
        ({"max_candidates": 0}, (0, 2)),
        ({"max_segments": 0}, (1, 0)),
        ({"max_candidates": 0, "max_segments": 0}, (0, 0)),
    ],
)
def test_zero_triage_caps_offer_nothing(
    tmp_path: Path, caps: dict, offered: tuple
) -> None:
    make_project(tmp_path)
    config = triage_config(tmp_path, "echo '[]'", **caps)
    session = mk.Session(items=[("user", "first request"), ("user", "second request")])
    _, _, info = triage(config, tmp_path, session, mk.segments(session.items))
    assert (info["candidates"], info["segments"]) == offered
    assert triage_runs(tmp_path) == int(any(offered))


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
    assert session.asked == [
        "fix the widget",
        "why does <bash-input> show up in the log?",
    ]
    assert "[harness] <bash-input>git status" in tail(session)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_unreachable_paths_do_not_stop_the_candidate_search(tmp_path):
    root = tmp_path / "project"
    make_tree(root)
    locked = root / "pgdata"
    locked.mkdir()
    (locked / "README.md").write_text("private", encoding="utf-8")
    changes = root / "openspec" / "changes"
    (root / "TODO.md").symlink_to(locked / "README.md")
    (changes / "locked").symlink_to(locked / "folder")
    session = mk.Session(mentions=["pgdata/README.md"])
    locked.chmod(0)
    try:
        found = mk.gather_candidates(root, session, 200)
        changes.chmod(0)
        without_changes = mk.gather_candidates(root, session, 200)
    finally:
        changes.chmod(0o755)
        locked.chmod(0o755)
    names = [mk.display_path(path, root) for path in found]
    assert "MISSION.md" in names
    assert "openspec/changes/add-x/proposal.md" in names
    assert (root / "MISSION.md").resolve() in without_changes


def test_mention_of_an_unknown_account_does_not_stop_the_candidate_search(tmp_path):
    root = tmp_path / "project"
    make_tree(root)
    (root / "~draft.md").write_text("# Draft\n", encoding="utf-8")
    session = mk.Session(mentions=["~no-such-account/plan.md", "~draft.md"])
    found = mk.gather_candidates(root, session, 200)
    assert found[0] == (root / "~draft.md").resolve()
    assert (root / "MISSION.md").resolve() in found


def test_unparseable_retry_after_has_no_reset_time(monkeypatch):
    def parse(value):  # As Python 3.8 and 3.9 do for a date they cannot parse.
        raise TypeError("cannot unpack non-iterable NoneType object")

    monkeypatch.setattr(mk, "parsedate_to_datetime", parse)
    assert mk.provider_reset("429\nRetry-After: 30 seconds", 0.0) is None


def test_named_plan_picked_by_triage_is_read_once(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    (project / "PLAN.md").write_text("plan line\n" * 700, encoding="utf-8")
    (project / "docs").mkdir()
    (project / "docs/next.md").write_text("later document\n", encoding="utf-8")
    fake_triage(tmp_path, 'echo \'["PLAN.md", "docs/next.md"]\'')
    checker = fake_checker(tmp_path, 'echo "VERDICT: ON TRACK"')
    config = mk.load_config(str(write_config(tmp_path, checker, plan_files=[])))
    monkeypatch.chdir(project)
    _, _, _, info = mk.check(
        config, project, FIXTURES / "session.jsonl", SESSION, [Path("PLAN.md")]
    )
    assert info["documents"] == ["PLAN.md", "docs/next.md"]


def test_long_run_without_a_file_name_is_searched_in_linear_time() -> None:
    session = mk.Session()
    started = time.monotonic()
    session.person("a" * 60_000)
    assert time.monotonic() - started < 5
    assert session.mentions == []
    session.person("see docs/plan.md, (~/x/a.b.txt) and a.md/b.rst but not c.mdx")
    assert session.mentions == ["docs/plan.md", "~/x/a.b.txt", "a.md/b.rst"]


@pytest.mark.skipif(sys.platform == "darwin", reason="names must be UTF-8 on macOS")
def test_non_utf8_paths_keep_triage_and_checker_running(tmp_path: Path) -> None:
    root = Path(os.fsdecode(os.fsencode(tmp_path) + b"/caf\xe9"))
    (root / "docs").mkdir(parents=True)
    (root / os.fsdecode(b"docs/caf\xe9.md")).write_text("Plan text\n")
    fake_triage(tmp_path, "echo '[\"D1\"]'")
    checker = fake_checker(
        tmp_path, 'grep -q "Plan text" <<<"$2"\necho "VERDICT: ON TRACK"'
    )
    config = mk.load_config(str(write_config(tmp_path, checker)))
    for cached in (False, True):
        report, _, run_dir, info = mk.check(
            config, root, FIXTURES / "session.jsonl", SESSION
        )
        assert report == "VERDICT: ON TRACK"
        assert "error" not in info["triage"]
        assert info["triage"]["cached"] is cached
        assert info["documents"] == ["docs/caf\ufffd.md"]
        assert (run_dir / mk.RUN_INFO_NAME).is_file()


def test_hook_notice_writes_nothing_before_the_named_config_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data-home"
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(data))
    monkeypatch.setenv(mk.CONFIG_ENV, str(tmp_path / "missing.json"))
    result = run_cli("hook-notice", stdin=event(make_project(tmp_path)))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not data.exists()


def test_bundled_triage_prompt_states_the_configured_pick_limit(tmp_path: Path) -> None:
    make_tree(tmp_path / "project")
    config = triage_config(tmp_path, "echo '[]'", max_picks=10)
    choose(config, tmp_path, mk.Session())
    prompt = (tmp_path / "run" / mk.TRIAGE_PROMPT_NAME).read_text(encoding="utf-8")
    assert "at most 10 files" in prompt
    assert "{max_picks}" not in prompt
