"""Shared plugin helpers: path resolution and the setup-consent hook."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import aidt_paths  # noqa: E402

SETUP_CHECK = ROOT / "lib" / "setup-check"


def test_old_python_explains_how_to_upgrade(monkeypatch):
    with pytest.raises(SystemExit, match="Python 3.12 or newer"):
        monkeypatch.setattr(sys, "version_info", (3, 11, 0))
        aidt_paths.require_python()


def test_isolation_points_homes_at_temp(isolated_storage_homes):
    real_config = Path.home() / ".config" / "ai-dev-tools"
    assert (
        aidt_paths.config_home() == isolated_storage_homes["AI_DEV_TOOLS_CONFIG_HOME"]
    )
    assert aidt_paths.config_home() != real_config
    assert aidt_paths.data_home() == isolated_storage_homes["AI_DEV_TOOLS_DATA_HOME"]


def test_xdg_used_when_no_override(monkeypatch, tmp_path):
    monkeypatch.delenv("AI_DEV_TOOLS_CONFIG_HOME")
    monkeypatch.delenv("AI_DEV_TOOLS_DATA_HOME")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "d"))
    assert (
        aidt_paths.default_config("aiusage")
        == tmp_path / "c/ai-dev-tools/aiusage/config.json"
    )
    assert aidt_paths.data_dir("aiusage") == tmp_path / "d/ai-dev-tools/aiusage"
    # The hook resolves absolute XDG homes the same way.
    note = _note(_run_hook(_plugin_copy(tmp_path), "demo").stdout)
    assert f"{tmp_path}/c/ai-dev-tools/demo/config.json" in note
    assert f"data folder {tmp_path}/d/ai-dev-tools/demo)" in note


def test_home_fallback(monkeypatch, tmp_path):
    for name in ("AI_DEV_TOOLS_CONFIG_HOME", "AI_DEV_TOOLS_DATA_HOME"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert aidt_paths.config_home() == tmp_path / ".config/ai-dev-tools"
    assert aidt_paths.data_home() == tmp_path / ".local/share/ai-dev-tools"


def test_override_wins_over_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "x"))
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(tmp_path / "o"))
    assert aidt_paths.data_dir("topic-time") == tmp_path / "o/topic-time"


def test_resolve_in_relative_and_absolute(tmp_path):
    base = tmp_path / "c" / "topic-time"
    assert aidt_paths.resolve_in(base, "../mirror") == (tmp_path / "c/mirror").resolve()
    assert aidt_paths.resolve_in(base, "/abs/x") == Path("/abs/x")


def _plugin_copy(tmp_path: Path, name: str = "demo") -> Path:
    root = tmp_path / name
    (root / "hooks").mkdir(parents=True)
    hook = root / "hooks" / "setup-check"
    shutil.copy2(SETUP_CHECK, hook)
    return hook


def _run_hook(hook: Path, *args: str, env: dict | None = None):
    return subprocess.run(
        [str(hook), *args],
        input="{}",
        capture_output=True,
        text=True,
        env=env if env is not None else dict(os.environ),
        check=False,
    )


def _note(output):
    return json.loads(output)["hookSpecificOutput"]["additionalContext"]


def test_only_copilot_gets_the_top_level_note(tmp_path):
    """Copilot CLI reads only that field, and Codex rejects output that has it."""
    hook = _plugin_copy(tmp_path)
    root = {"CLAUDE_PLUGIN_ROOT": "/p"}
    for extra, copilot in (
        ({}, False),
        (root, False),
        ({**root, "PLUGIN_ROOT": "/p"}, False),  # Codex
        ({**root, "PLUGIN_ROOT": "/p", "COPILOT_PLUGIN_ROOT": "/p"}, True),
        ({**root, "COPILOT_PLUGIN_ROOT": "/other"}, False),  # started from Copilot CLI
    ):
        env = _bare_env(tmp_path, **extra)
        payload = json.loads(_run_hook(hook, "demo", env=env).stdout)
        note = payload["hookSpecificOutput"]["additionalContext"]
        assert payload.get("additionalContext") == (note if copilot else None), extra


def test_hook_injects_note_when_unconfigured(tmp_path):
    hook = _plugin_copy(tmp_path)
    result = _run_hook(hook, "demo")
    assert result.returncode == 0
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    note = _note(result.stdout)
    assert payload == {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": note,
        }
    }
    config = aidt_paths.default_config("demo")
    assert str(config) in note
    assert str(aidt_paths.data_dir("demo")) in note
    assert f"'{tmp_path / 'demo'}/bin/demo' init" in note
    assert f"'{tmp_path / 'demo'}/bin/demo' doctor" in note
    assert f"{tmp_path / 'demo'}/skills/demo/references/configuration.md" in note
    assert "/plugin disable demo@ai-dev-tools" in note
    assert "'Ask at setup' section" in note
    assert "Never set it up without their consent" in note


def test_hook_silent_when_configured(tmp_path):
    hook = _plugin_copy(tmp_path)
    config = aidt_paths.default_config("demo")
    config.parent.mkdir(parents=True)
    config.write_text("{}", encoding="utf-8")
    result = _run_hook(hook, "demo")
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_hook_silent_when_env_config_exists(tmp_path):
    hook = _plugin_copy(tmp_path)
    named = tmp_path / "named.json"
    named.write_text("{}", encoding="utf-8")
    env = dict(os.environ, DEMO_CONFIG=str(named))
    result = _run_hook(hook, "demo", "DEMO_CONFIG", env=env)
    assert (result.returncode, result.stdout) == (0, "")


def test_hook_and_python_agree_on_tilde_and_relative_homes(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", "~/cfg")
    # Relative homes are ignored, override and XDG alike.
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", "relative/data")
    monkeypatch.setenv("XDG_DATA_HOME", "relative/share")
    config = aidt_paths.default_config("demo")
    data = aidt_paths.data_dir("demo")
    assert config == home / "cfg/demo/config.json"
    assert data == home / ".local/share/ai-dev-tools/demo"
    hook = _plugin_copy(tmp_path)
    note = _note(_run_hook(hook, "demo").stdout)
    assert f"writes {config} from" in note
    assert f"data folder {data})" in note
    config.parent.mkdir(parents=True)
    config.write_text("{}", encoding="utf-8")
    assert _run_hook(hook, "demo").stdout == ""


def test_hook_names_the_env_config_that_init_would_create(tmp_path):
    hook = _plugin_copy(tmp_path)
    named = tmp_path / "named.json"
    # The default config existing must not hide the missing named one.
    default = tmp_path / "config-home" / "demo" / "config.json"
    default.parent.mkdir(parents=True)
    default.write_text("{}", encoding="utf-8")
    env = dict(
        os.environ,
        DEMO_CONFIG=str(named),
        AI_DEV_TOOLS_CONFIG_HOME=str(tmp_path / "config-home"),
    )
    note = _note(_run_hook(hook, "demo", "DEMO_CONFIG", env=env).stdout)
    assert f"writes {named} from" in note


def test_hook_silent_when_a_path_has_control_characters(tmp_path, monkeypatch):
    hook = _plugin_copy(tmp_path)
    for bad in ("tab\there", "new\nline"):
        for name in ("AI_DEV_TOOLS_CONFIG_HOME", "AI_DEV_TOOLS_DATA_HOME"):
            with monkeypatch.context() as patch:
                patch.setenv(name, str(tmp_path / bad))
                result = _run_hook(hook, "demo")
            assert (result.returncode, result.stdout) == (0, ""), (name, bad)
        odd = _plugin_copy(tmp_path / bad)
        assert _run_hook(odd, "demo").stdout == "", bad


def _bare_env(home: Path, **extra: str) -> dict:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("AI_DEV_TOOLS_", "XDG_"))
    }
    env.pop("DEMO_CONFIG", None)
    env["HOME"] = str(home)
    env.update(extra)
    return env


def test_hook_default_config_location(tmp_path):
    # The location real users hit: no overrides, no XDG.
    hook = _plugin_copy(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    result = _run_hook(hook, "demo", env=_bare_env(home))
    assert str(home / ".config/ai-dev-tools/demo/config.json") in result.stdout
    config = home / ".config/ai-dev-tools/demo/config.json"
    config.parent.mkdir(parents=True)
    config.write_text("{}")
    assert _run_hook(hook, "demo", env=_bare_env(home)).stdout == ""


def test_hook_escapes_quotes_and_backslashes_in_paths(tmp_path):
    odd = tmp_path / "a\"b\\n c's & d"
    hook = _plugin_copy(odd)
    env = _bare_env(
        tmp_path,
        AI_DEV_TOOLS_CONFIG_HOME=str(odd / "cfg"),
        AI_DEV_TOOLS_DATA_HOME=str(odd / "data"),
    )
    note = _note(_run_hook(hook, "demo", env=env).stdout)
    assert f"writes {odd}/cfg/demo/config.json from" in note
    assert f"data folder {odd}/data/demo)" in note
    command = note.split("run: ", 1)[1].split(" (it writes", 1)[0]
    assert shlex.split(command) == [str(odd / "demo/bin/demo"), "init"]


def test_hook_works_without_home_when_both_stores_are_absolute(tmp_path):
    hook = _plugin_copy(tmp_path)
    stores = {
        "AI_DEV_TOOLS_CONFIG_HOME": str(tmp_path / "cfg"),
        "AI_DEV_TOOLS_DATA_HOME": str(tmp_path / "data"),
    }
    env = _bare_env(tmp_path, **stores)
    del env["HOME"]
    note = _note(_run_hook(hook, "demo", env=env).stdout)
    assert f"writes {tmp_path}/cfg/demo/config.json from" in note
    assert f"data folder {tmp_path}/data/demo)" in note
    # Nothing here can say where a ~ path or a missing store would be.
    named = dict(env, DEMO_CONFIG="~/named.json")
    assert _run_hook(hook, "demo", "DEMO_CONFIG", env=named).stdout == ""
    for name in stores:
        partial = {key: value for key, value in env.items() if key != name}
        assert _run_hook(hook, "demo", env=partial).stdout == ""
        xdg = name.replace("AI_DEV_TOOLS_", "XDG_")
        tilde = {**env, name: "~/store", xdg: str(tmp_path / "xdg")}
        assert _run_hook(hook, "demo", env=tilde).stdout == ""


def test_hook_silent_for_a_legacy_skill_guard_config(tmp_path):
    hook = _plugin_copy(tmp_path)
    for plugin in ("skill-guard", "demo"):
        legacy = aidt_paths.config_dir(plugin) / "guards.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text('{"guards": {}}', encoding="utf-8")
    assert _run_hook(hook, "skill-guard").stdout == ""
    assert _run_hook(hook, "demo").stdout != ""


def test_hook_expands_tilde_in_the_env_named_config(tmp_path):
    hook = _plugin_copy(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    (home / "named.json").write_text("{}")
    env = _bare_env(home, DEMO_CONFIG="~/named.json")
    assert _run_hook(hook, "demo", "DEMO_CONFIG", env=env).stdout == ""


def test_source_checkout_only_for_the_marketplace_clone(tmp_path):
    assert aidt_paths.source_checkout(ROOT / "aiusage") == ROOT
    copy = tmp_path / "cache" / "aiusage"
    copy.mkdir(parents=True)
    assert aidt_paths.source_checkout(copy) is None


def test_hook_silent_on_broken_env(tmp_path):
    hook = _plugin_copy(tmp_path)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    result = _run_hook(hook, "demo", env=env)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_hook_rejects_bad_arguments(tmp_path):
    hook = _plugin_copy(tmp_path)
    for args in ((), ("Bad Name",), ("demo", "lower-case-env")):
        result = _run_hook(hook, *args)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


TOOL_PLUGINS = (
    "aiusage",
    "session-archive",
    "session-analyzer",
    "topic-time",
    "github-report",
    "gitlab-report",
    "drive-backup",
)


@pytest.mark.parametrize("plugin", TOOL_PLUGINS)
def test_plugin_runs_from_a_lone_copy(plugin, tmp_path):
    copy = tmp_path / "cache" / plugin
    shutil.copytree(
        ROOT / plugin,
        copy,
        ignore=shutil.ignore_patterns("data", "private", "logs", "__pycache__"),
    )
    tool = copy / "bin" / plugin
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)
    # Keep drive-backup's doctor away from a real Google Drive login.
    env["RCLONE_CONFIG"] = str(tmp_path / "rclone.conf")
    provider = {"github-report": "gh", "gitlab-report": "glab"}.get(plugin)
    if provider:
        # Keep doctor on the fixture CLI even when a real login is available.
        commands = tmp_path / "commands"
        commands.mkdir()
        shutil.copy2(
            ROOT / "tests/fixtures" / plugin / f"fake-{provider}", commands / provider
        )
        env["PATH"] = str(commands) + os.pathsep + env["PATH"]
    setup_hook = copy / "hooks" / "setup-check"
    if plugin == "drive-backup":
        before = subprocess.run(
            [str(setup_hook), plugin],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert f"'{tool}' init" in _note(before.stdout)
    else:
        assert not setup_hook.exists()
    for command in ("init", "paths"):
        result = subprocess.run(
            [str(tool), command],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert result.returncode == 0, (command, result.stderr)
        assert str(ROOT) not in result.stdout + result.stderr
    # doctor may fail on the default config; it must not crash on an import or
    # a file outside the copy.
    doctor = subprocess.run(
        [str(tool), "doctor"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=120,
    )
    if provider:
        assert doctor.returncode == 0, doctor.stderr
    assert "Traceback" not in doctor.stderr, doctor.stderr
    assert str(ROOT) not in doctor.stdout + doctor.stderr
    assert aidt_paths.default_config(plugin).is_file()


# One relative path value per tool, as a partial config (every other key keeps
# its code default); `paths` must show it resolved against the config file's
# folder, not the current directory.
RELATIVE_VALUE = {
    "aiusage": {"logging": {"path": "../target"}},
    "session-archive": {
        "sinks": [
            {
                "name": "local-mirror",
                "type": "local",
                "enabled": True,
                "path": "../target",
            }
        ]
    },
    "session-analyzer": {"data_dir": "../target"},
    "topic-time": {"archive_root": "../target"},
    "github-report": {"paths": {"data_dir": "../target"}},
    "gitlab-report": {"paths": {"data_dir": "../target"}},
    "drive-backup": {"password_file": "../target"},
}


@pytest.mark.parametrize("plugin", TOOL_PLUGINS)
def test_relative_config_paths_follow_the_config_folder(plugin, tmp_path):
    # The config sits deeper than the cwd, so `../target` lands in different
    # places depending on which folder it is resolved against.
    config = tmp_path / "a" / "cfg" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps(RELATIVE_VALUE[plugin]), encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    result = subprocess.run(
        [str(ROOT / plugin / "bin" / plugin), "paths", "--config", str(config)],
        cwd=elsewhere,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert str((tmp_path / "a" / "target").resolve()) in result.stdout


def test_setup_hook_quotes_apostrophes(tmp_path, monkeypatch):
    hook = _plugin_copy(tmp_path / "user's folder")
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", str(tmp_path / "user's config"))
    note = _note(_run_hook(hook, "demo").stdout)
    command = note.split("run: ", 1)[1].split(" (it writes", 1)[0]
    assert shlex.split(command) == [str(hook.parents[1] / "bin/demo"), "init"]


def test_xdg_homes_ignore_unknown_users(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for kind in ("CONFIG", "DATA"):
        monkeypatch.delenv(f"AI_DEV_TOOLS_{kind}_HOME", raising=False)
        monkeypatch.setenv(f"XDG_{kind}_HOME", "~no_such_user/cache")
    assert aidt_paths.config_home() == tmp_path / ".config/ai-dev-tools"
    assert aidt_paths.data_home() == tmp_path / ".local/share/ai-dev-tools"


@pytest.mark.parametrize("kind", ["CONFIG", "DATA"])
@pytest.mark.parametrize("case", ["trailing", "leading", "unknown-user"])
def test_raw_home_overrides_match_setup_hook(tmp_path, monkeypatch, kind, case):
    fallback = tmp_path / "xdg"
    monkeypatch.setenv(f"XDG_{kind}_HOME", str(fallback))
    raw = {
        "trailing": f"{tmp_path}/folder ",
        "leading": f" {tmp_path}/folder",
        "unknown-user": "~no_such_user/cache",
    }[case]
    monkeypatch.setenv(f"AI_DEV_TOOLS_{kind}_HOME", raw)
    expected = Path(raw) if case == "trailing" else fallback / "ai-dev-tools"
    home = aidt_paths.config_home if kind == "CONFIG" else aidt_paths.data_home
    assert home() == expected
    hook = _plugin_copy(tmp_path)
    note = _note(_run_hook(hook, "demo").stdout)
    assert str(expected / "demo") in note
    config = aidt_paths.default_config("demo")
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("{}")
    assert _run_hook(hook, "demo").stdout == ""


@pytest.mark.parametrize("kind", ["CONFIG", "DATA"])
@pytest.mark.parametrize("override", ["~", "~/store"])
def test_tilde_override_with_relative_home(tmp_path, monkeypatch, kind, override):
    monkeypatch.setenv("HOME", "relative")
    monkeypatch.setenv(f"AI_DEV_TOOLS_{kind}_HOME", override)
    monkeypatch.setenv(f"XDG_{kind}_HOME", str(tmp_path / "xdg"))
    home = aidt_paths.config_home if kind == "CONFIG" else aidt_paths.data_home
    expected = tmp_path / "xdg/ai-dev-tools"
    hook = _plugin_copy(tmp_path)
    for folder in (tmp_path, tmp_path.parent):
        monkeypatch.chdir(folder)
        assert home() == expected
        assert str(expected / "demo") in _run_hook(hook, "demo").stdout
    monkeypatch.delenv(f"XDG_{kind}_HOME")
    with pytest.raises(ValueError, match="HOME"):
        home()
    assert _run_hook(hook, "demo").stdout == ""


def test_absolute_homes_need_no_usable_home_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(tmp_path / "d"))
    for home in ("", "relative"):
        monkeypatch.setenv("HOME", home)
        assert aidt_paths.config_home() == tmp_path / "c"
        assert aidt_paths.data_home() == tmp_path / "d"
    monkeypatch.delenv("AI_DEV_TOOLS_DATA_HOME")
    with pytest.raises(ValueError, match="HOME"):
        aidt_paths.data_home()
