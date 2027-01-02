# alarich/marketplace

`ai-dev-tools` is a collection of self-contained plugins for Claude Code, GitHub Copilot CLI and Codex. Install the tools you want for usage tracking, session archives, project reports or workflow checks.

## Install

Choose a plugin from the table. Register the marketplace once per client and install each plugin by its public name. The example uses AI Usage.

Claude Code, inside a session

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install aiusage@ai-dev-tools
```

GitHub Copilot CLI, in a shell

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install aiusage@ai-dev-tools
```

Codex, in a shell

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add aiusage@ai-dev-tools
```

Start a new session. Codex runs a plugin's hooks only after you trust them in `/hooks`, and asks again when an update changes them. Check installed plugins with `claude plugin list`, `copilot plugin list` or `codex plugin list`. Installed plugins stay on their version until you update them. In Claude Code run `/plugin marketplace update ai-dev-tools` followed by `/plugin update aiusage@ai-dev-tools` for the example plugin. In a shell, Copilot CLI uses `copilot plugin marketplace update ai-dev-tools` and `copilot plugin update aiusage@ai-dev-tools`. For Codex, `codex plugin marketplace upgrade ai-dev-tools` updates the marketplace and every plugin you installed from it.

Use Linux or macOS with Python 3.9 or newer as `python3` (works with default macOS Python). Check each plugin's README for other requirements.

## First run

Ask the agent to run the installed skill. Installation leaves your shell PATH unchanged, so to run a tool yourself, clone the repository and call it from there.

```sh
git clone https://github.com/alarich/marketplace
cd marketplace
aiusage/bin/aiusage doctor
aiusage/bin/aiusage report
```

- AI Usage and Session Archive start with local sources. Run `session-archive/bin/session-archive sync` before using Session Analyzer or Topic Time. Run `session-analyzer/bin/session-analyzer sync` to build its index.
- GitHub Report uses your signed-in `gh` account. It and the four tools above use built-in settings until you choose to run `init` or supply a config. Use `paths` to inspect storage and `doctor` to check readiness.
- Skill Guard and Drive Backup ask for setup before using your settings. Drive Backup asks separately before turning on its hourly timer. The ccc launcher asks separately before installing into `~/.local/bin`.

See the [configuration and storage guide](docs/configuration.md) for all plugins, prerequisites and overrides.

## Plugins

| Plugin | What it does | Claude Code | Copilot CLI | Codex |
| --- | --- | --- | --- | --- |
| [aiusage](aiusage/README.md) | Daily token counts and API-rate cost of local AI coding tools, with week-over-week reports. | yes | yes | yes |
| [session-archive](session-archive/README.md) | Mirrors raw agent session files from this machine and SSH hosts into a local archive. | yes | yes | yes |
| [session-analyzer](session-analyzer/README.md) | Which commands waste time, fail or get refused, and session-quality reports over the archive. | yes | yes | yes |
| [topic-time](topic-time/README.md) | Time spent on a topic or issue key, from the archive. | yes | yes | yes |
| [github-report](github-report/README.md) | GitHub productivity and quality reports for the login `gh` is signed in as. | yes | yes | yes |
| [gitlab-report](gitlab-report/README.md) | Archived: GitLab productivity and quality reports for the user `glab` is signed in as. | yes | yes | yes |
| [drive-backup](drive-backup/README.md) | Hourly versioned backup of chosen local files to Google Drive, with an optional encrypted part. | yes | yes | yes |
| [ccc](ccc/README.md) | Launcher that resumes or starts a Claude Code, Copilot CLI, Codex or pi session in the current folder. | yes | yes | yes |
| [review](review/README.md) | Code review of GitHub pull requests, GitLab merge requests and local work, with one or three independent reviewers. | yes | yes | yes |
| [worker](worker/README.md) | A lean subagent for delegated work, with a third of the usual starting context. | yes | no | no |
| [autocleanup](autocleanup/README.md) | Clean up temporary Bash files on session exit (Linux, also Pi). | yes | yes | yes |
| [report](html-report/README.md) | Self-contained HTML reports and slide decks from fixed templates. | yes | yes | yes |
| [openwiki-onboarding](openwiki-onboarding/README.md) | Set up question-based OpenWiki guides, a lossless source fallback, and model-free PR checks. | yes | yes | yes |
| [devtools-kit](devtools-kit/README.md) | Sets up `devtools/` with one gate and a manual for agents. Helps speed up local checks and GitHub Actions. | yes | yes | yes |
| [agent-defaults](agent-defaults/README.md) | General working rules, installed on request, skills for splitting work across agents and machines and for handling pull request reviews, a guard that blocks commands that only wait out a clock, and a hook that keeps waiting Claude Code subagents cached. Also for Pi. | yes | yes | yes |
| [skill-guard](skill-guard/README.md) | Tracks required workflow steps using your private rules and reminds the agent about missed calls. | yes | yes | yes |
| [t3-watchdog](t3-watchdog/README.md) | T3 Code-only zero-LLM tripwire monitor and lazy per-project Driver dispatcher for long unattended runner threads. | yes | yes | yes |

## Privacy

Several tools read session logs locally or from configured SSH hosts. Session Archive keeps its archive on this machine. Drive Backup uploads the files you list to your Google Drive, unencrypted except for those under `private`.

Most plugins with settings use `~/.config/ai-dev-tools/<plugin>/config.json`. Most runtime data lives under `~/.local/share/ai-dev-tools/<plugin>/`. XDG variables and `AI_DEV_TOOLS_CONFIG_HOME` / `AI_DEV_TOOLS_DATA_HOME` override these paths. Some hooks keep session state in the client’s plugin data folder. See [docs/configuration.md](docs/configuration.md) and [docs/privacy.md](docs/privacy.md).

Report bugs in [Issues](https://github.com/Alarich/marketplace/issues). Remove private details from logs before posting. For vulnerabilities, use [private reporting](SECURITY.md).

## Development

Use the [release checklist](docs/release-checklist.md) before publishing. See [AGENTS.md](AGENTS.md) for how the repo is organised and the rules for changing it.

Set up a clone once:

1. Install [uv](https://docs.astral.sh/uv/), [Node.js](https://nodejs.org/en/download) 22.22 or newer, ShellCheck, Bats and jq. On Debian or Ubuntu: `sudo apt-get install -y shellcheck bats jq`. On macOS: `brew install shellcheck bats-core jq`.
2. Run `devtools/install --hooks`. It installs the pinned checkers, pytest, OpenWiki, gitleaks, restic and rclone into `~/.cache`, names any missing system package and turns on the Git hooks in `.githooks`. Leave out `--hooks` to keep the hooks off.
3. Run `devtools/validate`.

While you work, run `devtools/validate --changed`, or `devtools/validate --plugin NAME` for a single plugin. Each suite lives under `tests/<plugin folder>/`. The full `devtools/validate` command is the required gate. GitHub runs the same gate on pull requests, pushes to `main` and manual runs. To try your changes, register your clone with its absolute path instead of the URL. Claude Code and Copilot CLI read it live. Codex copies each plugin when you install it, so run `codex plugin add NAME@ai-dev-tools` again after a change.

Use the [marketplace OpenWiki quickstart](openwiki/quickstart.md) to find task guides across plugins. See [wiki maintenance](docs/openwiki.md) for source scope and the full-text fallback.

## License

MIT, see [LICENSE](LICENSE).
