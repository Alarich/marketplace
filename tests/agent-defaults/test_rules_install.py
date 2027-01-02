"""Installing the rules never harms the user's own instruction files."""

import json
import os
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "agent-defaults"
HOMES = (
    "OPENCODE_CONFIG_DIR",
    "XDG_CONFIG_HOME",
    "CLAUDE_CONFIG_DIR",
    "COPILOT_HOME",
    "CODEX_HOME",
    "PI_CODING_AGENT_DIR",
    "GEMINI_HOME",
    "T3CODE_HOME",
)
FILES = {
    "claude": ".claude/rules/agent-defaults.md",
    "copilot": ".copilot/instructions/agent-defaults.instructions.md",
    "codex": ".codex/AGENTS.md",
    "opencode": ".config/opencode/AGENTS.md",
    "pi": ".pi/agent/AGENTS.md",
    "antigravity": ".gemini/config/AGENTS.md",
}
RULE = "Validate what changed, unpiped"


@pytest.fixture
def run(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in HOMES}

    def call(*args, **extra):
        return subprocess.run(
            [str(PLUGIN / "bin" / "agent-defaults"), *args],
            env={**env, "HOME": str(tmp_path), **extra},
            capture_output=True,
            text=True,
            check=False,
        )

    return call


@pytest.mark.parametrize("harness", FILES)
def test_install_twice_then_uninstall(run, tmp_path, harness):
    path = tmp_path / FILES[harness]
    assert run("install", harness).returncode == 0
    first = path.read_bytes()
    assert first.decode().count(RULE) == 1
    assert "already installed" in run("install", harness).stdout
    assert path.read_bytes() == first
    assert run("uninstall", harness).returncode == 0
    assert not path.exists()
    assert "not installed" in run("uninstall", harness).stdout


@pytest.mark.parametrize("own", [b"# Mine\n\nKeep this.\n", b"# Mine\r\n", b"a\n\n"])
def test_own_text_survives(run, tmp_path, own):
    path = tmp_path / FILES["codex"]
    path.parent.mkdir()
    path.write_bytes(own)
    path.chmod(0o600)
    run("install", "codex")
    assert path.read_bytes().startswith(own) and RULE in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    run("uninstall", "codex")
    assert path.read_bytes() == own


def outdate(path):
    """Rewrite the block as an older, unedited version of the rules."""
    import hashlib

    lines = path.read_text().splitlines(keepends=True)
    start = next(i for i, line in enumerate(lines) if "managed block" in line)
    digest = hashlib.sha256(b"old rules\n").hexdigest()[:12]
    marker = f"<!-- agent-defaults {digest}:" + lines[start].split(":", 1)[1]
    path.write_text("".join([*lines[:start], marker, "old rules\n", lines[-1]]))


def test_update_and_session_note(run, tmp_path):
    path = tmp_path / FILES["codex"]
    path.parent.mkdir()
    path.write_text("mine\n")
    assert run("check-session").stdout == ""
    run("install", "codex")
    assert run("check-session").stdout == ""
    outdate(path)
    note = json.loads(run("check-session").stdout)
    # Codex rejects a note at the top level, and Copilot CLI reads only that.
    assert set(note) == {"hookSpecificOutput"}
    assert "install codex" in note["hookSpecificOutput"]["additionalContext"]
    copilot = {"CLAUDE_PLUGIN_ROOT": "/p", "COPILOT_PLUGIN_ROOT": "/p"}
    note = json.loads(run("check-session", **copilot).stdout)
    assert "install codex" in note["additionalContext"]
    assert "updated" in run("install", "codex").stdout
    text = path.read_text()
    assert text.startswith("mine\n") and RULE in text and "old rules" not in text


def test_edited_block_is_left_alone(run, tmp_path):
    path = tmp_path / FILES["claude"]
    run("install", "claude")
    edited = path.read_text().replace("Do small jobs yourself.", "My edit.")
    path.write_text(edited)
    for command in ("install", "uninstall"):
        result = run(command, "claude")
        assert result.returncode == 1 and "edited" in result.stderr
        assert path.read_text() == edited
    assert run("check-session").stdout == ""


def test_symlink_is_left_alone(run, tmp_path):
    shared = tmp_path / "AGENTS.md"
    shared.write_text("shared\n")
    path = tmp_path / FILES["codex"]
    path.parent.mkdir()
    path.symlink_to(shared)
    result = run("install", "codex")
    assert result.returncode == 1 and "symlink" in result.stderr
    assert path.is_symlink() and shared.read_text() == "shared\n"


def test_pi_uses_the_file_it_already_reads(run, tmp_path):
    own = tmp_path / ".pi/agent/CLAUDE.md"
    own.parent.mkdir(parents=True)
    own.write_text("mine\n")
    run("install", "pi")
    # A new AGENTS.md would hide the CLAUDE.md that Pi reads now.
    assert RULE in own.read_text()
    assert not (own.parent / "AGENTS.md").exists()


def test_default_covers_only_clients_set_up_here(run, tmp_path):
    (tmp_path / ".codex").mkdir()
    custom = tmp_path / "custom"
    custom.mkdir()
    run("install", CLAUDE_CONFIG_DIR=str(custom))
    assert (custom / "rules/agent-defaults.md").exists()
    assert (tmp_path / FILES["codex"]).exists()
    assert not (tmp_path / ".copilot").exists() and not (tmp_path / ".pi").exists()


def test_pi_override_file_gets_the_rules(run, tmp_path):
    # Pi reads only the first of its instruction files that exists.
    folder = tmp_path / ".pi/agent"
    folder.mkdir(parents=True)
    (folder / "AGENTS.md").write_text("hidden\n")
    (folder / "AGENTS.override.md").write_text("mine\n")
    assert run("install", "pi").returncode == 0
    assert RULE in (folder / "AGENTS.override.md").read_text()
    assert (folder / "AGENTS.md").read_text() == "hidden\n"


def test_text_around_the_block_survives(run, tmp_path):
    path = tmp_path / FILES["codex"]
    path.parent.mkdir()
    path.write_text("before\n")
    path.chmod(0o640)
    assert run("install", "codex").stdout.startswith("codex: installed (")
    outdate(path)
    path.write_text(path.read_text() + "\nafter\n")
    assert run("install", "codex").stdout.startswith("codex: updated (")
    text = path.read_text()
    assert text.startswith("before\n\n<!--") and text.endswith("-->\n\nafter\n")
    assert text.count(RULE) == 1
    assert run("uninstall", "codex").stdout.startswith("codex: removed (")
    assert path.read_text() == "before\n\nafter\n"
    assert path.stat().st_mode & 0o777 == 0o640
    assert [item.name for item in path.parent.iterdir()] == ["AGENTS.md"]


def test_a_new_file_can_be_read_like_any_other(run, tmp_path):
    run("install", "claude")
    assert (tmp_path / FILES["claude"]).stat().st_mode & 0o777 == 0o644


def _twice(text):
    return text + text


def _without_start(text):
    return "".join(x for x in text.splitlines(True) if "managed block" not in x)


def _without_end(text):
    return text.replace("<!-- /agent-defaults -->\n", "")


@pytest.mark.parametrize("damage", [_twice, _without_start, _without_end])
def test_a_damaged_block_is_left_alone(run, tmp_path, damage):
    path = tmp_path / FILES["codex"]
    path.parent.mkdir()
    run("install", "codex")
    path.write_text(damage(path.read_text()) + "mine\n")
    before = path.read_bytes()
    for command in ("install", "uninstall"):
        result = run(command, "codex")
        assert result.returncode == 1 and "is edited" in result.stderr
        assert path.read_bytes() == before


def test_a_file_that_is_no_text_is_left_alone(run, tmp_path):
    path = tmp_path / FILES["codex"]
    path.parent.mkdir()
    path.write_bytes(b"caf\xe9\n")
    for command in ("install", "uninstall"):
        result = run(command, "codex")
        assert result.returncode == 1 and "unreadable" in result.stderr
        assert path.read_bytes() == b"caf\xe9\n"
    assert run("check-session").returncode == 0


def test_an_unknown_client_changes_nothing(run, tmp_path):
    (tmp_path / ".codex").mkdir()
    result = run("install", "codex", "other")
    assert result.returncode == 2 and "unknown harness: other" in result.stderr
    assert not (tmp_path / FILES["codex"]).exists()


def test_status(run, tmp_path):
    for name in ("codex", "claude"):
        (tmp_path / FILES[name]).parent.mkdir(parents=True)
    run("install", "claude")
    (tmp_path / FILES["codex"]).write_text("mine\n")
    result = run("status")
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        f"claude: current ({tmp_path / FILES['claude']})",
        f"codex: absent ({tmp_path / FILES['codex']})",
    ]
    outdate(tmp_path / FILES["claude"])
    assert run("status", "claude").stdout.startswith("claude: outdated (")


def test_empty_codex_override_stays_empty(run, tmp_path):
    base = tmp_path / ".codex"
    base.mkdir()
    override = base / "AGENTS.override.md"
    override.write_text(" \n")
    rules = base / "AGENTS.md"
    rules.write_text("personal")
    assert run("install", "codex").returncode == 0
    assert rules.read_text().startswith("personal") and RULE in rules.read_text()
    assert override.read_text() == " \n"


def test_antigravity_gemini_home_override(run, tmp_path):
    (tmp_path / ".gemini/config").mkdir(parents=True)
    p1 = tmp_path / ".t3/userdata/providers/antigravity/p1/config"
    p1.mkdir(parents=True)
    custom = tmp_path / "custom-gemini"
    custom.mkdir()
    assert run("install", GEMINI_HOME=str(custom)).returncode == 0
    assert RULE in (custom / "config/AGENTS.md").read_text()
    assert not (tmp_path / ".gemini/config/AGENTS.md").exists()
    assert not (p1 / "AGENTS.md").exists()


def test_antigravity_multiple_homes_and_t3_env(run, tmp_path):
    gemini = tmp_path / ".gemini/config"
    gemini.mkdir(parents=True)
    p1 = tmp_path / ".t3/userdata/providers/antigravity/p1"
    p2 = tmp_path / ".t3/userdata/providers/antigravity/p2"
    (p1 / "config").mkdir(parents=True)
    (p2 / "config").mkdir(parents=True)
    # T3-injected GEMINI_HOME still manages ~/.gemini and sibling T3 homes.
    assert run("install", GEMINI_HOME=str(p1)).returncode == 0
    targets = [gemini / "AGENTS.md", p1 / "config/AGENTS.md", p2 / "config/AGENTS.md"]
    for target in targets:
        assert RULE in target.read_text()
    out = run("status", GEMINI_HOME=str(p1)).stdout
    assert all(f"antigravity: current ({t})" in out for t in targets)
    outdate(p2 / "config/AGENTS.md")
    note = json.loads(run("check-session", GEMINI_HOME=str(p1)).stdout)
    assert "install antigravity" in note["hookSpecificOutput"]["additionalContext"]
    assert run("uninstall", GEMINI_HOME=str(p1)).returncode == 0
    assert all(not t.exists() for t in targets)


def test_antigravity_explicit_install_creates_default(run, tmp_path):
    assert run("install", "antigravity").returncode == 0
    assert RULE in (tmp_path / FILES["antigravity"]).read_text()


def test_antigravity_partial_failure_updates_healthy_home(run, tmp_path):
    shared = tmp_path / "shared.md"
    shared.write_text("shared\n")
    broken = tmp_path / ".gemini/config/AGENTS.md"
    broken.parent.mkdir(parents=True)
    broken.symlink_to(shared)
    healthy = tmp_path / ".t3/userdata/providers/antigravity/p1/config"
    healthy.mkdir(parents=True)
    result = run("install")
    assert result.returncode == 1
    assert "symlink" in result.stderr
    assert RULE in (healthy / "AGENTS.md").read_text()
