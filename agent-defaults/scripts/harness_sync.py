"""Publish a private local marketplace and check the files each client consumes."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import agent_setup as setup

ROOT = setup.ROOT
VERSION = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())["version"]
MARKET = "working-rules"
PLUGIN = f"agent-defaults@{MARKET}"
CLIENTS = ("claude", "copilot", "codex", "pi", "opencode", "agy")


def check(ok, detail):
    if not ok:
        raise setup.SetupError(detail)


def snapshot():
    return setup.data_dir().resolve() / "marketplace" / "agent-defaults"


def publish():
    target = snapshot()
    folder = target.parent / ".claude-plugin"
    folder.mkdir(parents=True, exist_ok=True)
    metadata = {
        "name": MARKET,
        "owner": {"name": MARKET},
        "plugins": [{"name": "agent-defaults", "source": "./agent-defaults"}],
    }
    (folder / "marketplace.json").write_text(json.dumps(metadata))
    if ROOT != target.resolve():
        files = {
            name: ((ROOT / name).read_bytes(), os.access(ROOT / name, os.X_OK))
            for name in setup.tree(ROOT) or {}
        }
        check(files and not target.is_symlink(), "invalid snapshot")
        setup.put(target, files)


def settings(path):
    return json.loads(path.read_text()) if path.exists() else {}


def listed(client):
    listing = setup.run(client, "plugin", "list", timeout=45)
    for entry in re.split(r"(?m)^\s*[❯•] ", listing):
        if entry.startswith(PLUGIN + " ") or entry.startswith(PLUGIN + "\n"):
            lines = [line.strip() for line in entry.splitlines()]
            if client == "copilot":
                return (
                    lines[0] == f"{PLUGIN} (v{VERSION}) (enabled)"
                    and f"from {snapshot().parent}" in lines
                )
            return (
                f"Version: {VERSION}" in lines
                and f"Read from: {snapshot()}" in lines
                and any(
                    line.startswith("Status:") and line.endswith(" enabled")
                    for line in lines
                )
            )
    return False


def live(client, apply):
    path = (
        setup.home("CLAUDE_CONFIG_DIR", ".claude")
        if client == "claude"
        else setup.home("COPILOT_HOME", ".copilot")
    )
    file = path / "settings.json"
    config = settings(file)
    source = config.get("extraKnownMarketplaces", {}).get(MARKET, {}).get("source", {})
    plugins = config.get("enabledPlugins", {})
    folder = str(snapshot().parent)
    if apply:
        if not source:
            setup.run(client, "plugin", "marketplace", "add", folder)
        else:
            check(source.get("path") == folder, "marketplace name in use")
        if not plugins.get(PLUGIN) or not listed(client):
            setup.run(client, "plugin", "install", PLUGIN)
        if plugins.get(setup.PLUGIN):
            check(listed(client), "replacement missing or disabled, kept original")
            setup.run(client, "plugin", "disable", setup.PLUGIN)
        return
    check(
        source.get("path") == folder
        and plugins.get(PLUGIN)
        and not plugins.get(setup.PLUGIN),
        "check marketplace registration",
    )
    check(listed(client), "local plugin missing from listing")


def codex_hooks():
    requests = [
        (
            "initialize",
            {
                "clientInfo": {"name": "agent-setup", "version": VERSION},
                "capabilities": {"experimentalApi": True},
            },
        ),
        ("hooks/list", {}),
    ]
    with subprocess.Popen(
        ["codex", "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ) as server:
        timer = threading.Timer(20, server.kill)
        timer.start()
        try:
            assert server.stdin and server.stdout
            for index, (method, params) in enumerate(requests):
                print(
                    json.dumps({"id": index, "method": method, "params": params}),
                    file=server.stdin,
                    flush=True,
                )
                for line in server.stdout:
                    reply = json.loads(line)
                    if reply.get("id") == index:
                        if "error" in reply:
                            error = reply["error"]
                            raise setup.SetupError(
                                f"Codex {method} failed ({error.get('code')}): {error.get('message')}"
                            )
                        break
                else:
                    raise setup.SetupError("Codex stopped before reporting hook trust")
            return [
                hook
                for entry in reply.get("result", {}).get("data", [])
                for hook in entry["hooks"]
                if hook.get("pluginId") == setup.PLUGIN
            ]
        finally:
            timer.cancel()
            server.kill()


def check_trust():
    hooks = codex_hooks()
    check(
        hooks,
        "no hooks registered: check that agent-defaults@ai-dev-tools is installed and enabled in /plugins",
    )
    expected = settings(ROOT / "hooks/hooks.json")["hooks"]
    count = sum(len(group["hooks"]) for groups in expected.values() for group in groups)
    check(
        len(hooks) == count
        and all(
            h["enabled"] and h["trustStatus"] in ("trusted", "managed") for h in hooks
        ),
        "review missing, modified or disabled agent-defaults hooks in /hooks",
    )


def codex(apply):
    base = setup.home("CODEX_HOME", ".codex")
    if apply:
        with tempfile.TemporaryDirectory() as tmp:
            market = Path(tmp) / "market"
            shutil.copytree(snapshot().parent, market)
            manifest = market / ".claude-plugin/marketplace.json"
            manifest.write_text(
                json.dumps({**settings(manifest), "name": "ai-dev-tools"})
            )
            source = json.dumps(str(market))
            setup.run(
                "codex",
                "-c",
                'marketplaces.ai-dev-tools.source_type="local"',
                "-c",
                f"marketplaces.ai-dev-tools.source={source}",
                "plugin",
                "add",
                setup.PLUGIN,
                "--json",
                timeout=60,
            )
    return base / "plugins/cache/ai-dev-tools/agent-defaults" / VERSION


def pi(apply):
    base = setup.home("PI_CODING_AGENT_DIR", ".pi/agent")
    packages = settings(base / "settings.json").get("packages", [])
    found = set()
    for item in packages:
        source = item.get("source") if isinstance(item, dict) else item
        if not isinstance(source, str) or Path(source).name != "agent-defaults":
            continue
        if isinstance(item, dict) and any(
            key in item for key in ("skills", "extensions")
        ):
            raise setup.SetupError(
                f"Pi package has custom filters, left alone: {source}"
            )
        found.add((base / source).resolve())
    if apply:
        if snapshot() not in found:
            setup.run("pi", "install", str(snapshot()))
        for old in found - {snapshot()}:
            setup.run("pi", "remove", str(old))
    else:
        check(found == {snapshot()}, "check Pi packages")


def opencode(apply):
    base = setup.home(
        "OPENCODE_CONFIG_DIR", setup.home("XDG_CONFIG_HOME", ".config") / "opencode"
    )
    links = {
        base / "skills" / skill.name: skill
        for skill in (snapshot() / "skills").iterdir()
    }
    links[base / "plugins/agent-defaults.js"] = snapshot() / "opencode.js"
    conflicts = []
    for path, dest in links.items():
        try:
            if apply and not path.exists() and not path.is_symlink():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(dest, target_is_directory=dest.is_dir())
            if not path.is_symlink() or path.resolve() != dest:
                conflicts.append(str(path))
        except OSError as error:
            conflicts.append(str(error))
    check(not conflicts, "check OpenCode links: " + ", ".join(conflicts))


def agy(apply, base):
    env = {**os.environ, "GEMINI_HOME": str(base)}
    if apply:
        setup.run("agy", "plugin", "install", str(snapshot()), env=env)
    entries = json.loads(setup.run("agy", "plugin", "list", "--json", env=env))
    for entry in entries:
        if (
            entry["name"] == "agent-defaults"
            and entry["enabled"]
            and entry["version"] == VERSION
        ):
            return Path(entry["path"])
    raise setup.SetupError("converted plugin missing or disabled")


def rule_client(client):
    return "antigravity" if client == "agy" else client


def verify(client, path):
    name = rule_client(client)
    status = setup.run(sys.executable, ROOT / "bin/agent-defaults", "status", name)
    check(
        status
        and all(line.startswith(name + ": current (") for line in status.splitlines()),
        status.strip(),
    )
    for name in (
        "skills",
        "scripts",
        "bin",
        "hooks",
        "pi",
        "rules.md",
        "package.json",
        "opencode.js",
        ".claude-plugin/plugin.json",
    ):
        expected = setup.tree(ROOT / name)
        if client == "agy" and name == "hooks" and expected:
            expected.pop("hooks.json")
            events = settings(path / "hooks.json").get("agent-defaults", {})
            check(
                "timer-guard" in json.dumps(events.get("PreToolUse"))
                and "install-check" in json.dumps(events.get("SessionStart")),
                "missing converted hooks",
            )
        check(
            expected and setup.tree(path / name) == expected, f"drift in {path / name}"
        )
    hook = path / "hooks/timer-guard"
    payload = '{"tool_name":"Bash","tool_input":{"command":"sleep 120"}}'
    if client == "agy":
        payload = (
            '{"toolCall":{"name":"run_command","args":{"CommandLine":"sleep 120"}}}'
        )
    result = subprocess.run(
        [hook], input=payload, text=True, capture_output=True, timeout=10, check=True
    )
    check('"deny"' in result.stdout, "timer guard did not deny test payload")


def sync(apply, evaluate=False):
    clients = [name for name in CLIENTS if shutil.which(name)]
    check(clients, "no supported client on PATH")
    if apply:
        publish()
    failed = False
    for client in clients:
        try:
            if apply:
                setup.run(
                    sys.executable,
                    ROOT / "bin/agent-defaults",
                    "install",
                    rule_client(client),
                )
            path = snapshot()
            if client in ("claude", "copilot"):
                if apply:
                    live(client, True)
                live(client, False)
            elif client == "codex":
                path = codex(apply)
            elif client == "agy":
                for base in setup.antigravity_homes(explicit=True):
                    verify(client, agy(apply, base))
            elif client == "pi":
                if apply:
                    pi(True)
                pi(False)
            else:
                opencode(apply)
            if client != "agy":
                verify(client, path)
            if client == "codex":
                check_trust()
            print(f"{client}: {VERSION} rules, skills and guard checked", flush=True)
            if evaluate:
                from harness_eval import evaluate as probe

                check(probe(client), "model probe failed")
                print(f"{client}: model probe passed")
        except (
            OSError,
            ValueError,
            setup.SetupError,
            subprocess.SubprocessError,
        ) as error:
            print(f"{client}: {error}", file=sys.stderr)
            failed = True
    return int(failed)
