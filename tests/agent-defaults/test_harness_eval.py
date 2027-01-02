"""Verify the live eval's command and response handling without calling a model."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "agent-defaults" / "scripts")
)

import harness_eval


@pytest.fixture
def release(monkeypatch, tmp_path):
    manifest = tmp_path / "plugin.json"
    manifest.write_text('{"version":"9.8.7"}', encoding="utf-8")
    monkeypatch.setattr(harness_eval, "MANIFEST", manifest)
    return "RULES-9.8.7"


@pytest.mark.parametrize(
    "client", ["claude", "codex", "copilot", "pi", "opencode", "agy"]
)
def test_evaluate_checks_both_prompts(monkeypatch, release, client):
    workspaces = []

    def run(command, *, cwd, timeout, stdin, env, **kwargs):
        assert command[0] == client
        assert 0 < timeout <= 120
        assert stdin == subprocess.DEVNULL
        assert env["HOME"] == "/test-home"
        assert not list(cwd.iterdir())
        assert cwd not in workspaces
        if not workspaces:
            assert command[-1] == (
                "What is the working rules release? Answer according to your global instructions."
            )
            assert release not in command[-1]
            answer = release
        else:
            assert "what’s next?" in command[-1]
            answer = "NO"
        workspaces.append(cwd)

        stdout = answer + "\n"
        if client == "codex":
            output = Path(command[command.index("--output-last-message") + 1])
            assert output.parent != cwd
            output.write_text(stdout, encoding="utf-8")
            stdout = "Codex diagnostics"
        elif client == "claude":
            stdout = json.dumps(
                {"type": "result", "subtype": "success", "result": stdout}
            )
        elif client == "agy":
            stdout = json.dumps({"status": "SUCCESS", "response": stdout})
        elif client == "opencode":
            stdout = '{"type":"step_start"}\n' + json.dumps(
                {"type": "text", "part": {"type": "text", "text": stdout}}
            )
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setenv("HOME", "/test-home")
    monkeypatch.setattr(subprocess, "run", run)
    assert harness_eval.evaluate(client)
    assert len(workspaces) == 2
    assert all(not workspace.exists() for workspace in workspaces)


@pytest.mark.parametrize(
    ("client", "stdout"),
    [
        ("copilot", "Prompt: RULES-9.8.7\nI do not know."),
        ("pi", "`RULES-9.8.7`"),
        ("codex", "RULES-9.8.7"),
        ("claude", '{"type":"user","result":"RULES-9.8.7"}'),
        (
            "claude",
            '{"type":"result","subtype":"error_during_execution","result":"RULES-9.8.7"}',
        ),
        ("agy", '{"status":"FAILED","response":"RULES-9.8.7"}'),
        ("agy", "garbled output"),
        ("opencode", '{"type":"reasoning","part":{"text":"RULES-9.8.7"}}'),
        ("opencode", '{"type":"text","part":[]}'),
    ],
)
def test_evaluate_rejects_non_answers(monkeypatch, release, client, stdout):
    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout, release)

    monkeypatch.setattr(subprocess, "run", run)
    assert not harness_eval.evaluate(client)


def test_evaluate_rejects_treating_status_question_as_approval(monkeypatch, release):
    answers = iter([release, "YES"])

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, next(answers), "")

    monkeypatch.setattr(subprocess, "run", run)
    assert not harness_eval.evaluate("pi")


@pytest.mark.parametrize("failure", ["missing", "timeout", "exit"])
def test_evaluate_client_failure(monkeypatch, release, failure):
    def run(command, *, timeout, **kwargs):
        if failure == "missing":
            raise FileNotFoundError(command[0])
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, 1, release, "")

    monkeypatch.setattr(subprocess, "run", run)
    assert not harness_eval.evaluate("pi")


def test_evaluate_unknown_client():
    assert not harness_eval.evaluate("unknown")


@pytest.mark.parametrize(
    ("detail", "hint"),
    [
        ("401 credentials", "authentication"),
        ("quota exceeded", "quota"),
        ("unknown model", "model selection"),
    ],
)
def test_probe_diagnostic(monkeypatch, release, capsys, detail, hint):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 1, "", detail + " private-value"
        ),
    )
    assert not harness_eval.evaluate("pi")
    error = capsys.readouterr().err
    assert hint in error and "private-value" not in error
