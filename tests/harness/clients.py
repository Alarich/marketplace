"""Run the real Claude Code, Copilot CLI and Codex, each with a throwaway profile, against
the stand-in model. Nothing of the user's own setup is read or changed."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from stand_in_model import StandInModel, Step

CLIENTS = ("claude", "copilot", "codex")
LIMIT = 120  # seconds for one command of a client


@dataclass
class Run:
    """What one session did: every request of its main agent, and what the client printed."""

    requests: list[dict]
    output: str
    problems: list[str] = field(default_factory=list)
    returncode: int = 0

    def sent(self, number: int) -> str:
        """Everything that the model was sent in a request, as text."""
        if number >= len(self.requests):
            return ""
        body = self.requests[number]
        parts = [body.get(k) for k in ("system", "instructions", "messages", "input")]
        return json.dumps(parts, ensure_ascii=False)


class Client:
    """One client with a home, a profile and a project folder of its own."""

    def __init__(self, name: str, folder: Path) -> None:
        self.name = name
        self.home = folder / "home"
        self.profile = (
            self.home
            / {
                "claude": ".claude",
                "copilot": ".copilot",
                "codex": ".codex",
            }[name]
        )
        self.project = folder / "project"
        self.profile.mkdir(parents=True)
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ["PATH"],
            "TERM": "dumb",
            "LANG": "C.UTF-8",
        }
        if name == "claude":
            self.env.update(
                CLAUDE_CONFIG_DIR=str(self.profile),
                ANTHROPIC_API_KEY="not-a-real-key",
                CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                DISABLE_AUTOUPDATER="1",
            )
            client_state = {
                "hasCompletedOnboarding": True,
                "projects": {str(self.project): {"hasTrustDialogAccepted": True}},
            }
            (self.profile / ".claude.json").write_text(
                json.dumps(client_state), "utf-8"
            )
        elif name == "copilot":
            self.env.update(
                COPILOT_HOME=str(self.profile),
                COPILOT_AUTO_UPDATE="false",
                COPILOT_OFFLINE="true",
                COPILOT_ALLOW_ALL="true",
                COPILOT_PROVIDER_TYPE="anthropic",
                COPILOT_PROVIDER_API_KEY="not-a-real-key",
                COPILOT_MODEL="claude-sonnet-4.5",
            )
        else:
            self.env.update(CODEX_HOME=str(self.profile))

    @staticmethod
    def installed(name: str) -> bool:
        return shutil.which(name) is not None

    def command(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                [self.name, *args],
                cwd=self.project,
                env={**self.env, **env},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=LIMIT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"not done after {LIMIT} seconds") from None

    def install(self, marketplace: Path, market: str, *plugins: str) -> None:
        """Register the marketplace folder and install plugins with the client's own commands."""
        verb = "add" if self.name == "codex" else "install"
        commands: list[tuple[str, ...]] = [
            ("plugin", "marketplace", "add", str(marketplace)),
            *(("plugin", verb, f"{plugin}@{market}") for plugin in plugins),
        ]
        for command in commands:
            done = self.command(*command)
            if done.returncode != 0:
                raise RuntimeError(f"{self.name} {' '.join(command)}: {done.stdout}")

    def run(
        self,
        prompt: str,
        script: list[Step],
        config: Path,
        resume: str = "",
        *,
        session_id: str = "",
    ) -> Run:
        """Start a session with a prompt, let the stand-in model play the script.

        config holds the settings of the plugins, so that sessions with different ones can
        run at the same time. resume is the id of a session of Copilot CLI to go on with."""
        with StandInModel(script) as model:
            if self.name == "claude":
                args = (
                    "-p",
                    prompt,
                    "--model",
                    "opus",
                    "--dangerously-skip-permissions",
                    *(("--session-id", session_id) if session_id else ()),
                )
                env = {"ANTHROPIC_BASE_URL": model.url}
            elif self.name == "copilot":
                args = (
                    "-p",
                    prompt,
                    "--allow-all",
                    *([f"--resume={resume}"] * bool(resume)),
                )
                env = {"COPILOT_PROVIDER_BASE_URL": model.url}
            else:
                provider = (
                    f'{{name="stand-in",base_url="{model.url}/v1",wire_api="responses",'
                    "request_max_retries=0,stream_max_retries=0}"
                )
                args = (
                    *("exec", "--skip-git-repo-check", "-m", "gpt-6.2-sol"),
                    # The hooks are this repository's own, so skip the review in /hooks.
                    *("--dangerously-bypass-hook-trust", "-s", "danger-full-access"),
                    *("-c", f"model_providers.stand-in={provider}"),
                    *("-c", 'model_provider="stand-in"', prompt),
                )
                env = {}
            done = self.command(*args, AI_DEV_TOOLS_CONFIG_HOME=str(config), **env)
        return Run(model.requests, done.stdout, model.problems, done.returncode)
