#!/usr/bin/env python3
"""Install this marketplace in the real Claude Code, Copilot CLI and Codex and check that
its hooks and skills work the same in each.

Usage: run.py [claude] [copilot] [codex]

Each client gets a throwaway home and talks to a stand-in model, so this needs no login,
costs nothing and leaves your own setup alone. Without a name it takes every client that is
installed, all at the same time. Exit 0: fine. 1: something is wrong. 77: no client is installed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable
from uuid import uuid4

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from clients import CLIENTS, Client, Run  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MARKET = "ai-dev-tools"
NOTHING = 77
AT_ONCE = 3  # sessions of one client
CLAUDE_ONLY = {"worker"}
# Where agent-defaults installs its rules.
RULES_FILE = {
    "claude": "rules/agent-defaults.md",
    "copilot": "instructions/agent-defaults.instructions.md",
    "codex": "AGENTS.md",
}
STEP = "devtools/check-draft"
REMINDER = "required after this skill is used, not called yet"
TIMER = "Blocked: this command only waits out a clock"
SKILL = "review:review"  # any skill of the marketplace serves as the start of a guard


class Checks:
    def __init__(self, client: str) -> None:
        self.client = client
        self.lines: list[str] = []
        self.failed = False

    def expect(self, what: str, good: bool, run: Run | None = None) -> None:
        self.lines.append(f"  {'ok' if good else 'FAILED'}: {self.client}: {what}")
        if good:
            return
        self.failed = True
        if run is not None:
            self.lines.append(f"    {len(run.requests)} requests, {run.problems}")
            self.lines += [f"    {line}" for line in run.output.splitlines()[-15:]]


def plugins(client: str) -> dict[str, Path]:
    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text("utf-8"))
    return {
        entry["name"]: ROOT / entry["source"]
        for entry in market["plugins"]
        if client == "claude" or entry["name"] not in CLAUDE_ONLY
    }


def named(client: Client, skill: str) -> str:
    """How a user calls a skill in this client."""
    return f"${skill}" if client.name == "codex" else f"/{skill}"


def picked(client: Client, skill: str) -> tuple[str, str]:
    """How the model uses a skill that it picks itself. Codex has no tool for it."""
    if client.name != "codex":
        return "skill", skill
    plugin, name = skill.split(":")
    pattern = f"plugins/cache/{MARKET}/{plugin}/*/skills/{name}/SKILL.md"
    return "shell", f"sed -n '1,200p' {next(client.profile.glob(pattern))}"


def guard(folder: Path, requirement: dict, enforce: bool = True) -> Path:
    """Write settings in which SKILL asks for a requirement, and return their folder."""
    rule = {
        "start": [f"/{SKILL}"],
        "require_after_change": [requirement],
        "block_until_required": [],
        "enforce": enforce,
    }
    (folder / "skill-guard").mkdir(parents=True)
    text = json.dumps({"guards": {"draft": rule}})
    (folder / "skill-guard/config.json").write_text(text, "utf-8")
    return folder


def prepare(client: Client) -> None:
    """Give agent-defaults something to report: old rules, and leftovers of a worktree cleanup."""
    if client.name == "codex" and sys.platform == "linux":
        script = ROOT / "autocleanup/hooks/codex-env.bash"
        with (client.profile / "config.toml").open("a") as settings:
            print(
                f'\n[shell_environment_policy.set]\nBASH_ENV = "{script}"',
                file=settings,
            )
    step = client.project / STEP
    step.parent.mkdir()
    step.write_text("#!/bin/sh\necho checked\n", "utf-8")
    step.chmod(0o755)
    git = ["git", "-C", str(client.project), "config"]
    subprocess.run([*git, "agentDefaults.cleanWorktrees", "true"], check=True)
    leftovers = client.project / ".git/agent-defaults-worktrees"
    leftovers.write_text("WORKTREE-LEFTOVERS", "utf-8")
    # Cleaned today already, so that no cleanup starts in the background.
    (client.project / ".git/agent-defaults-day").touch()
    text = "old rules\n"
    mark = hashlib.sha256(text.encode()).hexdigest()[:12]
    file = client.profile / RULES_FILE[client.name]
    file.parent.mkdir(exist_ok=True)
    start = f"<!-- agent-defaults {mark}: managed block -->"
    file.write_text(f"{start}\n{text}<!-- /agent-defaults -->\n", "utf-8")


def hook_errors(run: Run) -> list[str]:
    words = (" Failed", "hook error", "hook failed")
    return [
        line
        for line in run.output.splitlines()
        if "hook" in line.lower() and any(word in line for word in words)
    ]


def check_first_session(client: Client, checks: Checks, config: Path) -> None:
    waits = [
        "flock .lock true",
        "tail --pid=99999999 -f /dev/null",
        "while kill -0 99999999; do sleep 5; done",
        "sleep 60",
    ]
    script = [("shell", "echo fine"), *(("shell", cmd) for cmd in waits), "bye"]
    run = client.run("hello", script, config)
    first = run.sent(0)
    notes = {
        "ccc offers its launcher": "ships ccc, a launcher",
        "skill-guard asks for setup": "plugin 'skill-guard' does nothing until",
        "drive-backup asks for setup": "plugin 'drive-backup' does nothing until",
        "agent-defaults reports old rules": "newer general rules than the ones installed",
        "agent-defaults reports worktrees": "WORKTREE-LEFTOVERS",
    }
    for what, words in notes.items():
        count = first.count(words)
        checks.expect(f"{what} ({count} of 1)", count == 1, run)
    skills = [
        (plugin, file.parent.name)
        for plugin, source in plugins(client.name).items()
        for file in sorted(source.glob("skills/*/SKILL.md"))
    ]
    # Copilot CLI lists the skill and its plugin in its own way.
    missing = [
        f"{plugin}:{skill}"
        for plugin, skill in skills
        if (skill if client.name == "copilot" else f"{plugin}:{skill}") not in first
    ]
    checks.expect(f"{len(skills)} skills listed, missing: {missing}", not missing, run)
    checks.expect("timer guard lets a command run", "fine" in run.sent(1), run)
    for index, wait in enumerate(waits, 2):
        checks.expect(
            f"timer guard blocks {wait}", run.sent(index).count(TIMER) == index - 1, run
        )
    checks.expect("no hook failed", not hook_errors(run), run)


def check_missed_step(client: Client, checks: Checks, config: Path) -> None:
    guard(config, {"bash": STEP})
    # guard-status names no tool that finds the session in Codex, only this command.
    root = next(client.profile.glob(f"plugins/cache/{MARKET}/skill-guard/*"), ROOT)
    status = (
        f'node "{root}/scripts/hook.cjs" status --session "$CODEX_THREAD_ID" --cwd . '
        f'--data "$CODEX_HOME/plugins/data/skill-guard-{MARKET}"'
    )
    ask = [("shell", status)] if client.name == "codex" else []
    script = ["finished", *ask, ("shell", STEP), "bye"]
    run = client.run(f"{named(client, SKILL)} draft", script, config)
    if ask:
        found = f"bash:{STEP}: missing" in run.sent(2)
        checks.expect("guard-status finds the session", found, run)
    checks.expect("guard waits for the turn's end", REMINDER not in run.sent(0), run)
    asked = REMINDER in run.sent(1) and STEP in run.sent(1)
    checks.expect("guard asks for a missed step", asked, run)
    content = len(run.requests) == len(script)
    checks.expect("guard is content after the step", content, run)
    checks.expect("no hook failed with guards on", not hook_errors(run), run)


def check_step_in_time(client: Client, checks: Checks, config: Path) -> None:
    guard(config, {"bash": STEP})
    script = [("shell", STEP), "bye"]
    run = client.run(f"{named(client, SKILL)} draft", script, config)
    checks.expect("guard is silent after the step", len(run.requests) == 2, run)


def check_picked_skill(client: Client, checks: Checks, config: Path) -> None:
    guard(config, {"bash": STEP})
    script = [picked(client, SKILL), "finished", ("shell", STEP), "bye"]
    run = client.run("hello", script, config)
    good = REMINDER in run.sent(2) and len(run.requests) == 4
    checks.expect("guard starts when the model picks the skill", good, run)


def check_other_session(client: Client, checks: Checks, config: Path) -> None:
    guard(config, {"bash": STEP})
    run = client.run("hello", ["bye"], config)
    checks.expect("guard ignores other sessions", len(run.requests) == 1, run)


def check_missed_skill(client: Client, checks: Checks, config: Path) -> None:
    skill = "report:structured-report"
    guard(config, {"skill": skill})
    script = ["finished", picked(client, skill), "bye"]
    run = client.run(f"{named(client, SKILL)} draft", script, config)
    checks.expect("guard asks for a missed skill", f"skill {skill}" in run.sent(1), run)
    checks.expect("guard sees the skill", len(run.requests) == 3, run)


def check_reminder(client: Client, checks: Checks, config: Path) -> None:
    """A guard that only reminds. In Copilot CLI that comes with the next prompt."""
    guard(config, {"bash": STEP}, enforce=False)
    prompt = f"{named(client, SKILL)} draft"
    if client.name == "copilot":
        run = client.run(prompt, ["finished"], config)
        session = re.search(r"--resume=([0-9a-f-]+)", run.output)
        checks.expect("the session can be resumed", session is not None, run)
        if session is None:
            return
        run = client.run("go on", ["bye"], config, session.group(1))
        good = REMINDER in run.sent(0)
    else:
        run = client.run(prompt, ["finished", ("shell", STEP), "bye"], config)
        good = REMINDER in run.sent(1) and len(run.requests) == 3
    checks.expect("guard without enforce reminds", good, run)


def check_timer_offer(client: Client, checks: Checks, _: Path) -> None:
    if not shutil.which("systemctl"):
        checks.lines.append("  skipped: drive-backup's timer, which needs systemd")
        return
    # The timer reads only the default settings, and so does its hook.
    config = client.home / ".config/ai-dev-tools"
    (config / "drive-backup").mkdir(parents=True)
    (config / "drive-backup/config.json").write_text("{}", "utf-8")
    run = client.run("hello", ["bye"], config)
    offered = "drive-backup' schedule" in run.sent(0)
    checks.expect("drive-backup offers its timer", offered, run)


def check_tmpdir(client: Client, checks: Checks, config: Path) -> None:
    if sys.platform != "linux":
        return
    record = client.project / "tmpdir-probe"
    run = client.run("hello", [("shell", "mktemp > tmpdir-probe"), "done"], config)
    checks.expect("mktemp ran", record.exists(), run)
    if not record.exists():
        return
    path = Path(record.read_text().strip())
    base = "claude" if client.name == "claude" else "autocleanup"
    expected = Path(f"/tmp/{base}-{os.getuid()}")
    isolated = path.parent.parent == expected and path.parent.name.startswith(
        client.name + "-"
    )
    checks.expect("mktemp used the session directory", isolated, run)
    if isolated:
        deadline = time.monotonic() + 15
        while path.parent.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        checks.expect("exit removed temporary files", not path.parent.exists(), run)


def check_autocleanup(client: Client, checks: Checks, config: Path) -> None:
    if client.name != "claude" or sys.platform != "linux":
        return

    session_id = str(uuid4())
    slug = re.sub(r"[^a-zA-Z0-9]", "-", str(client.project))
    project = Path(f"/tmp/claude-{os.getuid()}") / slug
    session = project / session_id
    scratchpad = session / "scratchpad"
    seed = scratchpad / "nested/probe"
    sibling = session / "keep"
    other_session = project / str(uuid4())
    other_pad = other_session / "scratchpad/keep"
    transcript = client.profile / "projects" / slug / f"{session_id}.jsonl"

    project.parent.mkdir(mode=0o700, exist_ok=True)
    project.mkdir(mode=0o700, exist_ok=True)
    session.mkdir(mode=0o700)
    other_session.mkdir(mode=0o700)
    try:
        scratchpad.mkdir(mode=0o700)
        for file in (seed, sibling, other_pad):
            file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            file.write_text("probe\n", "utf-8")
        # Confirm the scratchpad exists during the session, before normal exit.
        command = f"test -f {shlex.quote(str(seed))} && printf '%s%s' pad- present"
        script = [("shell", command), "bye"]
        run = client.run("hello", script, config, session_id=session_id)
        checks.expect("Claude exited successfully", run.returncode == 0, run)
        checks.expect(
            "scratchpad existed during the session", "pad-present" in run.sent(1), run
        )
        deadline = time.monotonic() + 15
        while scratchpad.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        checks.expect("SessionEnd removed the scratchpad", not scratchpad.exists(), run)
        checks.expect("SessionEnd kept the sibling file", sibling.is_file(), run)
        checks.expect("SessionEnd kept the other scratchpad", other_pad.is_file(), run)
        checks.expect("SessionEnd kept the transcript", transcript.is_file(), run)
    finally:
        shutil.rmtree(session)
        shutil.rmtree(other_session)


SESSIONS = (
    check_missed_step,
    check_step_in_time,
    check_picked_skill,
    check_other_session,
    check_missed_skill,
    check_reminder,
    check_timer_offer,
    check_autocleanup,
    check_tmpdir,
)


def check_client(name: str) -> list[Checks]:
    first = Checks(name)
    with tempfile.TemporaryDirectory(prefix=f"harness-{name}-") as folder:
        client = Client(name, Path(folder).resolve())
        try:
            client.install(ROOT, MARKET, *plugins(name))
        except RuntimeError as error:
            first.expect(f"install: {error}", False)
            return [first]
        first.expect(f"installed {len(plugins(name))} plugins", True)
        prepare(client)
        configs = Path(folder, "configs")

        def play(check: Callable[[Client, Checks, Path], None]) -> Checks:
            checks = Checks(name)
            own = getattr(check, "__name__", "check")
            try:
                check(client, checks, configs / own)
            except RuntimeError as error:
                checks.expect(f"{own}: {error}", False)
            return checks

        # Alone, because it uses up the notes that prepare left.
        opening = play(check_first_session)
        with ThreadPoolExecutor(AT_ONCE) as pool:
            return [first, opening, *pool.map(play, SESSIONS)]


def main() -> int:
    if set(sys.argv[1:]) & {"-h", "--help"}:
        print(__doc__.strip())
        return 0
    if unknown := set(sys.argv[1:]) - set(CLIENTS):
        print(f"Unknown client: {', '.join(unknown)}. See --help.", file=sys.stderr)
        return 2
    names = []
    for name in sys.argv[1:] or CLIENTS:
        if Client.installed(name):
            names.append(name)
        else:
            print(f"skipped: {name} is not installed, so it was not checked")
    if not names:
        return NOTHING
    with ThreadPoolExecutor(len(names)) as pool:
        results = [
            checks for client in pool.map(check_client, names) for checks in client
        ]
    for checks in results:
        print("\n".join(checks.lines))
    return 1 if any(checks.failed for checks in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
