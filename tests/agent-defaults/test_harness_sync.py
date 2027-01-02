"""Use actual profile files, the rule installer and timer guard with fake client CLIs."""

import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent-defaults/scripts"))
import harness_eval
import harness_sync as sync


@pytest.fixture
def machine(tmp_path, monkeypatch):
    for key in (
        "CODEX_HOME",
        "CLAUDE_CONFIG_DIR",
        "COPILOT_HOME",
        "PI_CODING_AGENT_DIR",
        "GEMINI_HOME",
        "OPENCODE_CONFIG_DIR",
        "AI_DEV_TOOLS_DATA_HOME",
        "XDG_DATA_HOME",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(
        sync, "codex_hooks", lambda: [{"enabled": True, "trustStatus": "trusted"}] * 6
    )
    original = sync.setup.run
    codex = tmp_path / ".codex"
    agy = tmp_path / "converted"
    pi = tmp_path / ".pi/agent/settings.json"
    pi.parent.mkdir(parents=True)
    pi.write_text('{"packages":["legacy/agent-defaults"]}')
    for name in ("claude", "copilot"):
        base = tmp_path / ("." + name)
        base.mkdir()
        (base / "settings.json").write_text(
            json.dumps({"enabledPlugins": {sync.setup.PLUGIN: True}})
        )

    def run(client, *args, **kw):
        if client == sys.executable:
            return original(client, *args, **kw)
        if client in ("claude", "copilot"):
            file = tmp_path / ("." + client) / "settings.json"
            data = sync.settings(file)
            if args[1] == "marketplace":
                data["extraKnownMarketplaces"] = {
                    sync.MARKET: {"source": {"path": args[-1]}}
                }
            elif args[1] == "list":
                return f"{sync.PLUGIN} {sync.snapshot().parent}"
            else:
                data["enabledPlugins"][args[-1]] = args[1] == "install"
            file.write_text(json.dumps(data))
        elif client == "codex":
            path = codex / "plugins/cache/ai-dev-tools/agent-defaults" / sync.VERSION
            source = Path(json.loads(args[3].split("=", 1)[1]))
            assert (
                sync.settings(source / ".claude-plugin/marketplace.json")["name"]
                == "ai-dev-tools"
            )
            shutil.copytree(source / "agent-defaults", path, dirs_exist_ok=True)
            (codex / "config.toml").write_text(
                '[plugins."agent-defaults@ai-dev-tools"]\nenabled = true\n'
            )
        elif client == "pi":
            data = sync.settings(pi)
            if args[0] == "install":
                data["packages"].append(args[1])
            else:
                data["packages"].remove("legacy/agent-defaults")
            pi.write_text(json.dumps(data))
        elif client == "agy":
            if args[1] == "install":
                shutil.copytree(sync.snapshot(), agy, dirs_exist_ok=True)
                hooks = agy / "hooks/hooks.json"
                (agy / "hooks.json").write_text(
                    json.dumps({"agent-defaults": sync.settings(hooks)["hooks"]})
                )
                hooks.unlink()
            return json.dumps(
                [
                    {
                        "name": "agent-defaults",
                        "enabled": True,
                        "version": sync.VERSION,
                        "path": str(agy),
                    }
                ]
            )
        else:
            pytest.fail(client)
        return ""

    monkeypatch.setattr(sync.setup, "run", run)
    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda n: n if n in sync.CLIENTS else which(n))
    return tmp_path


def test_sync_and_drift(machine, monkeypatch):
    seen = []
    monkeypatch.setattr(
        harness_eval, "evaluate", lambda client: seen.append(client) or True
    )
    assert sync.sync(True, True) == 0
    assert tuple(seen) == sync.CLIENTS
    assert sync.sync(True) == 0
    assert sync.sync(False) == 0
    (sync.snapshot() / "skills/delegate-work/SKILL.md").write_text("different")
    assert sync.sync(False) == 1
    assert sync.sync(True) == 0
    (machine / ".codex/AGENTS.md").write_text("mine")
    assert sync.sync(False) == 1


def test_edited_rules_and_link_conflict(machine):
    target = machine / ".config/opencode/plugins/agent-defaults.js"
    target.parent.mkdir(parents=True)
    target.write_text("custom")
    assert sync.sync(True) == 1
    assert target.read_text() == "custom"
    assert (machine / ".gemini/AGENTS.md").exists()
    assert f"RULES-{sync.VERSION}" in (machine / ".gemini/AGENTS.md").read_text()


def test_no_client(machine, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(sync.setup.SetupError, match="no supported"):
        sync.sync(False)


def test_codex_hook_status(monkeypatch):
    import io
    from contextlib import nullcontext
    from types import SimpleNamespace

    hooks = [
        {"pluginId": sync.setup.PLUGIN, "enabled": True, "trustStatus": "modified"}
    ] * 6
    reply = {"id": 1, "result": {"data": [{"hooks": hooks}]}}
    process = SimpleNamespace(
        stdin=io.StringIO(),
        stdout=io.StringIO('{"id":0}\n' + json.dumps(reply) + "\n"),
        kill=lambda: None,
    )
    monkeypatch.setattr(sync.subprocess, "Popen", lambda *a, **kw: nullcontext(process))
    with pytest.raises(sync.setup.SetupError, match="modified"):
        sync.check_trust()
    assert "hooks/list" in process.stdin.getvalue()
    with pytest.raises(sync.setup.SetupError, match="stopped"):
        sync.check_trust()
