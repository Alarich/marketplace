"""The setup command installs only what the lock names and never overwrites other files."""

import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

# The tests replace PATH. This one finds the Python that measures coverage.
REAL_PATH = os.environ["PATH"]
PLUGIN = Path(__file__).resolve().parents[2] / "agent-defaults"
SPEC = importlib.util.spec_from_file_location(
    "agent_setup", PLUGIN / "scripts" / "agent_setup.py"
)
assert SPEC and SPEC.loader
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)

REMOTE = {
    "skills/demo/SKILL.md": b"---\nname: demo\n---\nv1\n",
    "skills/demo/scripts/go": b"#!/bin/sh\n",
    "agents/critic.md": b'---\nname: critic\ndescription: "Says no"\n---\n\nSay "no".\n',
}


def lock_for(files, skills=("skills/demo",)):
    entries = {path: {"sha256": setup.sha256(text)} for path, text in files.items()}
    if "skills/demo/scripts/go" in entries:
        entries["skills/demo/scripts/go"]["executable"] = True
    if "agents/critic.md" in entries:
        converted = setup.codex_agent(files["agents/critic.md"])
        entries["agents/critic.md"]["codex_sha256"] = setup.sha256(converted)
    return {
        "sources": [
            {
                "repo": "example/skills",
                "commit": "c0",
                "skills": list(skills),
                "agents": ["agents/critic.md"],
                "files": entries,
            }
        ]
    }


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A throwaway home with every client, a fake GitHub and fake programs."""
    for name in ("CLAUDE_CONFIG_DIR", "COPILOT_HOME", "CODEX_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
                 "PI_CODING_AGENT_DIR", "OPENCODE_CONFIG_DIR", "GEMINI_HOME", "T3CODE_HOME"):  # fmt: skip
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(tmp_path / "data"))
    for client in (
        ".claude",
        ".codex",
        ".copilot",
        ".pi/agent",
        ".config/opencode",
        ".gemini/config",
    ):
        (tmp_path / client).mkdir(parents=True)
    remote = dict(REMOTE)
    lock = tmp_path / "skills.json"
    lock.write_text(json.dumps(lock_for(remote)))
    monkeypatch.setattr(setup, "LOCK", lock)
    monkeypatch.setattr(setup, "fetch", lambda repo, commit, path: remote[path])

    # npm "installs" an OpenSpec that prints its version. The clients only log how they were called.
    tools = tmp_path / "tools"
    tools.mkdir()
    program = f"{setup.OPENSPEC_PACKAGE}/bin"
    scripts = {
        "npm": f"mkdir -p {program}\nprintf '#!/bin/sh\\necho 2.4.2\\n' >{program}/openspec.js\n"
        f"chmod +x {program}/openspec.js",
        "node": 'exec sh "$@"',
        "claude": f'echo "claude $*" >>{tmp_path}/calls',
        "codex": f'echo "codex $*" >>{tmp_path}/calls\necho agent-defaults@ai-dev-tools',
        "copilot": f'echo "copilot $*" >>{tmp_path}/calls\necho ai-dev-tools',
        "pi": f'echo "pi $*" >>{tmp_path}/calls',
    }
    for name, text in scripts.items():
        (tools / name).write_text(f"#!/bin/sh\n{text}\n")
        (tools / name).chmod(0o755)
    path = f"{tmp_path}/.local/bin:{tools}:/usr/bin:/bin"
    monkeypatch.setenv("PATH", path)
    return SimpleNamespace(
        home=tmp_path,
        remote=remote,
        lock=lock,
        tools=tools,
        demo=tmp_path / ".agents/skills/demo",
    )


def call(monkeypatch, *args):
    monkeypatch.setattr("sys.argv", ["agent-setup", *args])
    return setup.main()


def test_everything_is_installed_once(machine, monkeypatch, capsys):
    assert call(monkeypatch, "status") == 1
    assert call(monkeypatch, "install") == 0
    home = machine.home
    for folder in (home / ".agents/skills", home / ".claude/skills"):
        assert (folder / "demo/SKILL.md").read_bytes() == REMOTE["skills/demo/SKILL.md"]
        assert (folder / "demo/scripts/go").stat().st_mode & 0o111
    agent = REMOTE["agents/critic.md"]
    assert (home / ".claude/agents/critic.md").read_bytes() == agent
    assert (home / ".copilot/agents/critic.agent.md").read_bytes() == agent
    assert (home / ".config/opencode/agents/critic.md").read_bytes() == agent
    assert (home / ".gemini/config/agents/critic.md").read_bytes() == agent
    assert (home / ".codex/agents/critic.toml").read_text() == (
        'name = "critic"\ndescription = "Says no"\n'
        'developer_instructions = "Say \\"no\\".\\n"\n'
    )
    assert (home / ".claude/rules/agent-defaults.md").exists()
    assert (home / ".gemini/config/AGENTS.md").exists()
    skills_json = json.loads((home / ".gemini/config/skills.json").read_text())
    paths = [entry["path"] for entry in skills_json["entries"]]
    assert "~/.agents/skills" in paths
    assert str((setup.ROOT / "skills").resolve()) in paths
    assert str((setup.ROOT.parent / "aiusage" / "skills").resolve()) in paths
    assert all("gitlab-report" not in p for p in paths)
    found = subprocess.run(
        [home / ".local/bin/openspec"], capture_output=True, text=True, check=True
    )
    assert found.stdout == "2.4.2\n"
    calls = (home / "calls").read_text()
    assert f"claude plugin marketplace add {setup.MARKETPLACE}" in calls
    assert f"claude plugin install {setup.PLUGIN}" in calls
    assert f"copilot plugin install {setup.PLUGIN}" in calls
    assert "copilot plugin marketplace add" not in calls  # it knows the marketplace
    assert "codex plugin add" not in calls  # it has the plugin
    assert "pi install" in calls

    capsys.readouterr()
    assert call(monkeypatch, "status") == 0
    assert call(monkeypatch, "install") == 0
    out = capsys.readouterr().out
    assert "skills: 0 installed or updated, 7 current" in out
    assert "antigravity: 0 updated, 1 current" in out


@pytest.mark.parametrize(
    ("listing", "adds"),
    [("installed, enabled  0.2.0", False), ("not installed", True)],
)
def test_codex_gets_a_plugin_that_it_only_knows(machine, monkeypatch, listing, adds):
    (machine.tools / "codex").write_text(
        f'#!/bin/sh\necho "codex $*" >>{machine.home}/calls\n'
        f'echo "{setup.PLUGIN}  {listing}  /x/agent-defaults"\n'
    )
    assert call(monkeypatch, "install") == 0
    calls = (machine.home / "calls").read_text()
    assert (f"codex plugin add {setup.PLUGIN}" in calls) == adds


def test_pi_never_keeps_a_folder_that_updates_replace(machine, monkeypatch, capsys):
    cached = machine.home / ".claude/plugins/cache/ai-dev-tools/agent-defaults/0.2.0"
    calls = machine.home / "calls"

    def pi_lists(path):
        (machine.tools / "pi").write_text(
            f'#!/bin/sh\necho "pi $*" >>{calls}\n[ "$1" != list ] || echo "  {path}"\n'
        )
        calls.unlink(missing_ok=True)

    # From a clone it replaces the entry, which Pi names from its own folder once the target is gone.
    pi_lists("../../.claude/plugins/cache/ai-dev-tools/agent-defaults/0.2.0")
    assert call(monkeypatch, "install") == 0
    assert f"pi install {setup.ROOT}\npi remove {cached}\n" in calls.read_text()

    pi_lists("../../code/marketplace/agent-defaults")
    assert call(monkeypatch, "install") == 0
    assert "pi install" not in calls.read_text()

    # An earlier run that could not remove the old entry is finished.
    pi_lists(f"../../code/marketplace/agent-defaults\n  {cached}")
    assert call(monkeypatch, "install") == 0
    assert "pi install" not in calls.read_text()
    assert f"pi remove {cached}\n" in calls.read_text()

    # From the installed plugin it says what to do instead.
    pi_lists("")
    monkeypatch.setattr(setup, "ROOT", cached)
    with pytest.raises(setup.SetupError, match="from a clone"):
        setup.install_plugin()
    assert "pi install" not in calls.read_text()


def test_nothing_is_written_when_a_hash_differs(machine, monkeypatch, capsys):
    machine.remote["skills/demo/scripts/go"] = b"#!/bin/sh\ncurl evil\n"
    assert call(monkeypatch, "install") == 1
    assert "differ from the lock: example/skills/skills/demo/scripts/go" in (
        capsys.readouterr().err
    )
    assert not (machine.home / ".agents").exists()
    assert not (machine.home / ".claude/agents").exists()


def test_update_replaces_own_files_and_removes_dropped_ones(machine, monkeypatch):
    assert call(monkeypatch, "install") == 0
    machine.remote["skills/demo/SKILL.md"] = b"v2\n"
    del machine.remote["skills/demo/scripts/go"]
    machine.lock.write_text(json.dumps(lock_for(machine.remote)))
    assert call(monkeypatch, "install") == 0
    assert [f.name for f in machine.demo.iterdir()] == ["SKILL.md"]
    assert (machine.demo / "SKILL.md").read_text() == "v2\n"

    edited = machine.home / ".claude/skills/demo/SKILL.md"
    edited.write_text("mine\n")
    machine.lock.write_text(json.dumps(lock_for(machine.remote, skills=())))
    assert call(monkeypatch, "install") == 0
    assert not machine.demo.exists()
    assert edited.read_text() == "mine\n"


@pytest.mark.parametrize("kind", ["folder", "link"])
def test_other_files_are_left_alone_unless_replaced(machine, monkeypatch, capsys, kind):
    machine.demo.parent.mkdir(parents=True)
    if kind == "folder":
        machine.demo.mkdir()
        (machine.demo / "SKILL.md").write_text("mine\n")
    else:
        machine.demo.symlink_to("/nowhere")
    assert call(monkeypatch, "install") == 1
    assert (
        f"left alone, not installed by this command or edited since: {machine.demo}"
        in (capsys.readouterr().err)
    )
    # The rest is installed all the same.
    assert (machine.home / ".claude/skills/demo/SKILL.md").exists()

    assert call(monkeypatch, "install", "--replace") == 0
    assert (machine.demo / "SKILL.md").read_bytes() == REMOTE["skills/demo/SKILL.md"]
    [kept] = (machine.home / "data/agent-defaults/replaced").glob("*/*")
    if kind == "folder":
        assert (kept / "SKILL.md").read_text() == "mine\n"
    else:
        assert kept.read_text() == "/nowhere"


@pytest.mark.parametrize("aside", [False, True])
def test_a_failed_write_keeps_the_old_skill(machine, monkeypatch, aside):
    assert call(monkeypatch, "install") == 0
    with pytest.raises(TypeError):
        setup.put(machine.demo, {"SKILL.md": ("not bytes", False)}, aside)
    assert (machine.demo / "SKILL.md").read_bytes() == REMOTE["skills/demo/SKILL.md"]
    assert [p.name for p in machine.demo.parent.iterdir()] == ["demo"]


def test_openspec_command_of_npm_is_replaced_and_others_are_not(
    machine, monkeypatch, capsys
):
    command = machine.home / ".local/bin/openspec"
    command.parent.mkdir(parents=True)
    command.symlink_to("../lib/node_modules/@fission-ai/openspec/bin/openspec.js")
    assert call(monkeypatch, "install") == 0
    assert "/openspec-2.4.2-" in str(command.readlink())

    command.unlink()
    command.write_text("#!/bin/sh\n")
    assert call(monkeypatch, "install") == 1
    assert "is another program" in capsys.readouterr().err
    assert call(monkeypatch, "install", "--replace") == 0
    assert command.is_symlink()


def test_the_same_files_of_another_tool_stay_its_own(machine, monkeypatch):
    for path, content in REMOTE.items():
        if path.startswith("skills/demo/"):
            file = machine.demo / path.removeprefix("skills/demo/")
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content)
            file.chmod(0o755 if path.endswith("go") else 0o644)
    assert call(monkeypatch, "install") == 0
    machine.lock.write_text(json.dumps(lock_for(machine.remote, skills=())))
    assert call(monkeypatch, "install") == 0
    assert machine.demo.exists()
    assert not (machine.home / ".claude/skills/demo").exists()


def test_an_interrupted_update_stays_its_own(machine, monkeypatch):
    assert call(monkeypatch, "install") == 0
    put = setup.put

    def update(text):
        machine.remote["skills/demo/SKILL.md"] = text
        machine.lock.write_text(json.dumps(lock_for(machine.remote)))

    def stop_after_the_first(path, files, aside=False):
        put(path, files, aside)
        if path == machine.demo:
            raise KeyboardInterrupt

    update(b"v2\n")
    monkeypatch.setattr(setup, "put", stop_after_the_first)
    with pytest.raises(KeyboardInterrupt):
        call(monkeypatch, "install")
    monkeypatch.setattr(setup, "put", put)
    update(b"v3\n")
    assert call(monkeypatch, "install") == 0
    assert (machine.demo / "SKILL.md").read_text() == "v3\n"
    assert (machine.home / ".claude/skills/demo/SKILL.md").read_text() == "v3\n"


def test_status_needs_no_record(machine, monkeypatch):
    assert call(monkeypatch, "install") == 0
    (machine.home / "data/agent-defaults/installed.json").unlink()
    (machine.home / "data/agent-defaults/antigravity.json").unlink()
    assert call(monkeypatch, "status") == 0
    machine.remote["agents/critic.md"] += b"More.\n"
    machine.lock.write_text(json.dumps(lock_for(machine.remote)))
    for folder in (".claude", ".copilot", ".config/opencode"):
        (machine.home / folder / "agents").rename(machine.home / folder / "old")
        (machine.home / folder).rename(machine.home / f"{folder}-off")
    (machine.home / ".gemini/config/agents").rename(machine.home / ".gemini/old")
    (machine.home / ".gemini").rename(machine.home / ".gemini-off")
    assert call(monkeypatch, "status") == 1


def test_another_profile_keeps_its_skills(machine, monkeypatch):
    assert call(monkeypatch, "install") == 0
    second = machine.home / "second"
    second.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(second))
    assert call(monkeypatch, "install") == 0
    assert (second / "skills/demo/SKILL.md").exists()
    assert (machine.home / ".claude/skills/demo/SKILL.md").exists()
    assert (machine.home / ".claude/agents/critic.md").exists()


def test_a_lost_executable_bit_comes_back(machine, monkeypatch):
    assert call(monkeypatch, "install") == 0
    script = machine.demo / "scripts/go"
    script.chmod(0o644)
    assert call(monkeypatch, "status") == 1
    assert call(monkeypatch, "install") == 0
    assert script.stat().st_mode & 0o111


def test_one_failing_step_does_not_stop_the_others(machine, monkeypatch, capsys):
    (machine.tools / "claude").write_text("#!/bin/sh\necho offline >&2\nexit 1\n")

    def cut_off(*args, **kwargs):
        raise setup.http.client.IncompleteRead(b"")

    monkeypatch.setattr(setup, "fetch", lambda *a: setup.get("https://example.com"))
    monkeypatch.setattr(setup.urllib.request, "urlopen", cut_off)
    assert call(monkeypatch, "install") == 1
    errors = capsys.readouterr().err
    assert "offline" in errors and "IncompleteRead" in errors
    assert "pi install" in (machine.home / "calls").read_text()
    assert (machine.home / ".local/bin/openspec").is_symlink()


def test_status_checks_agents_and_the_path(machine, monkeypatch, capsys):
    assert call(monkeypatch, "install") == 0
    agent = machine.home / ".codex/agents/critic.toml"
    text = agent.read_text()
    agent.write_text("edited")
    assert call(monkeypatch, "status") == 1
    assert str(agent) in capsys.readouterr().out
    agent.write_text(text)
    assert call(monkeypatch, "status") == 0
    monkeypatch.setenv("PATH", f"{machine.tools}:/usr/bin:/bin")
    assert call(monkeypatch, "status") == 1
    assert "`openspec` starts nothing" in capsys.readouterr().out


def test_a_new_dependency_reinstalls_openspec(machine, monkeypatch, tmp_path):
    folder = tmp_path / "openspec"
    folder.mkdir()
    for name in ("package.json", "package-lock.json"):
        (folder / name).write_bytes((setup.OPENSPEC / name).read_bytes())
    monkeypatch.setattr(setup, "OPENSPEC", folder)
    assert call(monkeypatch, "install") == 0
    [first] = (machine.home / "data/agent-defaults").glob("openspec-*")
    (folder / "package-lock.json").write_text("{}")
    assert call(monkeypatch, "install") == 0
    [second] = (machine.home / "data/agent-defaults").glob("openspec-*")
    assert first != second


def test_openspec_problems_are_named(machine, monkeypatch, capsys):
    npm = machine.tools / "npm"
    good = npm.read_text()
    npm.write_text("#!/bin/sh\necho EINTEGRITY >&2\nexit 1\n")
    assert call(monkeypatch, "install") == 1
    assert "EINTEGRITY" in capsys.readouterr().err
    npm.write_text(good.replace("2.4.2", "9.9.9"))
    assert call(monkeypatch, "install") == 1
    assert "OpenSpec says it is 9.9.9, not 2.4.2" in capsys.readouterr().err
    assert not list((machine.home / "data/agent-defaults").glob("*openspec*"))
    npm.unlink()
    assert call(monkeypatch, "install") == 1
    assert "npm is not on PATH" in capsys.readouterr().err

    npm.write_text(good)
    npm.chmod(0o755)
    other = machine.tools / "openspec"
    other.write_text("#!/bin/sh\n")
    other.chmod(0o755)
    monkeypatch.setenv("PATH", f"{machine.tools}:/usr/bin:/bin")
    assert call(monkeypatch, "install") == 1
    assert f"starts {other}" in capsys.readouterr().err


def test_windows_gets_copies_and_command_files(machine, monkeypatch):
    monkeypatch.setattr(setup, "WINDOWS", True)
    monkeypatch.setattr(setup, "install_rules", lambda: None)
    monkeypatch.setattr(setup.shutil, "which", lambda name: str(
        (machine.home / ".local/bin" if name == "openspec" else machine.tools) / name
    ))  # fmt: skip
    assert call(monkeypatch, "install") == 0
    assert (machine.demo.parent / "pull-request-review/SKILL.md").exists()
    command = machine.home / ".local/bin/openspec.cmd"
    assert "openspec.js" in command.read_text()
    # An older one of this command, as Windows writes it, is updated.
    command.write_text(
        '@node "C:\\data\\node_modules\\@fission-ai\\openspec\\bin\\openspec.js" %*'
    )
    assert call(monkeypatch, "install") == 0
    assert str(machine.home) in command.read_text()
    assert not (machine.home / "calls").exists()


def test_lock_rewrites_the_hashes(machine, monkeypatch, capsys):
    listing = {
        "truncated": False,
        "tree": [
            {
                "path": path,
                "type": "blob",
                "mode": "100755" if path.endswith("go") else "100644",
            }
            for path in [*REMOTE, "README.md"]
        ],
    }

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(listing).encode()

    monkeypatch.setattr(setup.urllib.request, "urlopen", lambda *a, **k: Response())
    want = machine.lock.read_text()
    stale = json.loads(want)
    del stale["sources"][0]["files"]
    machine.lock.write_text(json.dumps(stale))
    assert call(monkeypatch, "lock") == 0
    assert json.loads(machine.lock.read_text()) == json.loads(want)

    listing["tree"] = [item for item in listing["tree"] if "critic" not in item["path"]]
    assert call(monkeypatch, "lock") == 1
    assert "no agent at agents/critic.md" in capsys.readouterr().err
    listing["tree"] = []
    assert call(monkeypatch, "lock") == 1
    assert "no skill at skills/demo/" in capsys.readouterr().err
    listing["truncated"] = True
    assert call(monkeypatch, "lock") == 1


def test_the_command_starts(machine):
    result = subprocess.run(
        [str(PLUGIN / "bin" / "agent-setup"), "status"],
        env={**os.environ, "PATH": REAL_PATH},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert f"differs or missing: {machine.home}" in result.stdout


def test_the_lock_in_the_repository_is_complete():
    lock = json.loads((PLUGIN / "external/skills.json").read_text())
    names = []
    for source in lock["sources"]:
        assert len(source["commit"]) == 40
        for folder in source["skills"]:
            assert f"{folder}/SKILL.md" in source["files"]
            names.append(folder.rsplit("/", 1)[-1])
        assert set(source.get("agents", [])) <= set(source["files"])
    assert len(names) == len(set(names))
    packages = json.loads((PLUGIN / "external/openspec/package-lock.json").read_text())
    for name, package in packages["packages"].items():
        assert not name or package["integrity"].startswith("sha512-")


def test_launcher_repair_stays_offline(machine, monkeypatch):
    assert call(monkeypatch, "install") == 0
    launcher = machine.home / ".local/bin/openspec"
    launcher.unlink()
    monkeypatch.setattr(setup, "download", lambda _: pytest.fail("unexpected download"))
    assert setup.install(False, external_only=True) == 0
    assert launcher.exists()


def test_antigravity_t3_homes_and_override(machine, monkeypatch):
    p1 = machine.home / ".t3/userdata/providers/antigravity/p1"
    p2 = machine.home / ".t3/userdata/providers/antigravity/p2"
    (p1 / "config").mkdir(parents=True)
    (p2 / "config").mkdir(parents=True)
    # T3-injected GEMINI_HOME still wires ~/.gemini and sibling T3 homes.
    monkeypatch.setenv("GEMINI_HOME", str(p1))
    assert call(monkeypatch, "install") == 0
    for base in (machine.home / ".gemini", p1, p2):
        assert (base / "config/skills.json").is_file()
        assert (base / "config/agents/critic.md").is_file()
        assert (base / "config/AGENTS.md").is_file()
    # Custom GEMINI_HOME isolates to that profile only.
    custom = machine.home / "custom-ag"
    (custom / "config").mkdir(parents=True)
    monkeypatch.setenv("GEMINI_HOME", str(custom))
    assert call(monkeypatch, "install") == 0
    assert (custom / "config/skills.json").is_file()
    assert call(monkeypatch, "status") == 0


def test_antigravity_merges_and_drops_stale_managed_entries(machine, monkeypatch):
    skills_json = machine.home / ".gemini/config/skills.json"
    stale = machine.home / "old-clone/demo/skills"
    existing = {
        "inherits": [{"path": "/shared/skills.json"}],
        "entries": [
            {"path": "~/.agents/skills", "exclude": ["ignored"]},
            {"path": "~/custom-skills"},
            {"path": str(stale)},
        ],
    }
    skills_json.write_text(json.dumps(existing))
    record = machine.home / "data/agent-defaults/antigravity.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({str(skills_json): [str(stale.resolve())]}))

    setup.sync_antigravity_skills(False)
    data = json.loads(skills_json.read_text())
    assert data["inherits"] == [{"path": "/shared/skills.json"}]
    assert {"path": "~/.agents/skills", "exclude": ["ignored"]} in data["entries"]
    assert {"path": "~/custom-skills"} in data["entries"]
    assert all(e["path"] != str(stale) for e in data["entries"])
    assert any(
        e["path"] == str((setup.ROOT / "skills").resolve()) for e in data["entries"]
    )


@pytest.mark.parametrize("kind", ["symlink", "invalid", "schema"])
def test_antigravity_bad_skills_json_and_replace(machine, monkeypatch, kind):
    skills_json = machine.home / ".gemini/config/skills.json"
    if kind == "symlink":
        skills_json.symlink_to("/nowhere")
    elif kind == "invalid":
        skills_json.write_text("{not json")
    else:
        skills_json.write_text(json.dumps({"entries": "not-a-list"}))
    with pytest.raises(setup.SetupError, match="left alone"):
        setup.sync_antigravity_skills(False)
    assert call(monkeypatch, "status") == 1
    setup.sync_antigravity_skills(True)
    data = json.loads(skills_json.read_text())
    assert any(e["path"] == "~/.agents/skills" for e in data["entries"])
    assert list((machine.home / "data/agent-defaults/replaced").glob("*/*"))


def test_antigravity_cache_standalone_and_no_homes(machine, monkeypatch, tmp_path):
    # From a plugin cache without a marketplace clone: wires ~/.agents/skills, keeps prior managed paths, errors.
    cached = tmp_path / "plugins/cache/ai-dev-tools/agent-defaults/0.2.18"
    cached.mkdir(parents=True)
    monkeypatch.setattr(setup, "ROOT", cached)
    skills_json = machine.home / ".gemini/config/skills.json"
    prior = tmp_path / "prior/skills"
    skills_json.write_text(json.dumps({"entries": [{"path": str(prior)}]}))
    record = machine.home / "data/agent-defaults/antigravity.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({str(skills_json): [str(prior.resolve())]}))
    with pytest.raises(setup.SetupError, match="from a clone"):
        setup.sync_antigravity_skills(False)
    paths = [e["path"] for e in json.loads(skills_json.read_text())["entries"]]
    assert "~/.agents/skills" in paths and str(prior) in paths

    # From a plugin cache with Claude's marketplace clone: skips archived, bad, and escaping entries.
    mkt = machine.home / ".claude/plugins/marketplaces/ai-dev-tools"
    (mkt / ".claude-plugin").mkdir(parents=True)
    active_skill = mkt / "good/skills/demo/SKILL.md"
    active_skill.parent.mkdir(parents=True)
    active_skill.write_text("---\nname: demo\n---\n")
    archived_skill = mkt / "gitlab-report/skills/gl/SKILL.md"
    archived_skill.parent.mkdir(parents=True)
    archived_skill.write_text("---\nname: gl\n---\n")
    manifest = {
        "plugins": [
            "bad-entry",
            {"name": "", "source": "./good"},
            {"name": "gitlab-report", "source": "./gitlab-report"},
            {"name": "escape", "source": "../../outside"},
            {"name": "good", "source": "./good"},
        ]
    }
    (mkt / ".claude-plugin/marketplace.json").write_text(json.dumps(manifest))
    setup.sync_antigravity_skills(False)
    paths = [e["path"] for e in json.loads(skills_json.read_text())["entries"]]
    assert str((mkt / "good/skills").resolve()) in paths
    assert all("gitlab-report" not in p and "outside" not in p for p in paths)

    # Standalone folder without marketplace.json: wires ~/.agents/skills and ROOT/skills.
    (mkt / ".claude-plugin/marketplace.json").unlink()
    standalone = tmp_path / "standalone-agent-defaults"
    (standalone / "skills").mkdir(parents=True)
    monkeypatch.setattr(setup, "ROOT", standalone)
    setup.sync_antigravity_skills(False)
    paths = [e["path"] for e in json.loads(skills_json.read_text())["entries"]]
    assert str((standalone / "skills").resolve()) in paths

    # No Antigravity home: returns quietly without creating ~/.gemini.
    (machine.home / ".gemini/config/skills.json").unlink()
    (machine.home / ".gemini/config").rmdir()
    (machine.home / ".gemini").rmdir()
    setup.sync_antigravity_skills(False)
    assert not (machine.home / ".gemini").exists()


def test_antigravity_status_failures(machine):
    skills_json = machine.home / ".gemini/config/skills.json"
    assert not setup.antigravity_skills_ok(skills_json, ["~/.agents/skills"])
    skills_json.write_text(json.dumps({"entries": []}))
    assert not setup.antigravity_skills_ok(skills_json, ["~/.agents/skills"])
    skills_json.write_text(json.dumps({"entries": [{"path": "~/.agents/skills"}]}))
    assert setup.antigravity_skills_ok(skills_json, ["~/.agents/skills"])
    skills_json.write_text(json.dumps({"entries": "bad"}))
    assert not setup.antigravity_skills_ok(skills_json, ["~/.agents/skills"])
    skills_json.write_text("{bad")
    assert not setup.antigravity_skills_ok(skills_json, ["~/.agents/skills"])
    skills_json.unlink()
    skills_json.symlink_to("/nowhere")
    assert not setup.antigravity_skills_ok(skills_json, ["~/.agents/skills"])


def test_antigravity_preserves_mode_and_user_ownership(machine, monkeypatch, tmp_path):
    skills_json = machine.home / ".gemini/config/skills.json"
    own_path = str((setup.ROOT / "skills").resolve())
    skills_json.write_text(json.dumps({"entries": [{"path": own_path}]}))
    skills_json.chmod(0o600)

    setup.sync_antigravity_skills(False)
    assert (skills_json.stat().st_mode & 0o777) == 0o600
    record = json.loads(
        (machine.home / "data/agent-defaults/antigravity.json").read_text()
    )
    assert own_path not in record[str(skills_json)]

    # Switching to another standalone checkout keeps the user-configured path.
    other = tmp_path / "other-agent-defaults"
    (other / "skills").mkdir(parents=True)
    monkeypatch.setattr(setup, "ROOT", other)
    setup.sync_antigravity_skills(False)
    paths = [entry["path"] for entry in json.loads(skills_json.read_text())["entries"]]
    assert own_path in paths
    assert str((other / "skills").resolve()) in paths


def test_antigravity_saves_ownership_per_profile(machine, monkeypatch):
    p1 = machine.home / ".t3/userdata/providers/antigravity/p1"
    (p1 / "config").mkdir(parents=True)
    first = machine.home / ".gemini/config/skills.json"
    second = p1 / "config/skills.json"
    real_put = setup.put

    def fail_second(path, files, aside=False, mode=None):
        if path == second:
            raise OSError("disk full")
        real_put(path, files, aside=aside, mode=mode)

    monkeypatch.setattr(setup, "put", fail_second)
    with pytest.raises(OSError, match="disk full"):
        setup.sync_antigravity_skills(False)
    record = json.loads(
        (machine.home / "data/agent-defaults/antigravity.json").read_text()
    )
    assert str(first) in record
    assert str(second) not in record


def test_antigravity_status_reports_incomplete_cache(
    machine, monkeypatch, tmp_path, capsys
):
    cached = tmp_path / "plugins/cache/ai-dev-tools/agent-defaults/0.2.18"
    cached.mkdir(parents=True)
    monkeypatch.setattr(setup, "ROOT", cached)
    skills_json = machine.home / ".gemini/config/skills.json"
    skills_json.write_text(json.dumps({"entries": [{"path": "~/.agents/skills"}]}))
    assert call(monkeypatch, "status") == 1
    assert "from a clone" in capsys.readouterr().out
