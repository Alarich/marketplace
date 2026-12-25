# alarich/marketplace

`ai-dev-tools` is a collection of self-contained plugins for Claude Code and GitHub Copilot CLI. Install the tools you want for usage tracking, session archives, project reports or workflow checks.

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

Start a new session. Check installed plugins with `claude plugin list` or `copilot plugin list`. Installed plugins stay on their version until you update them. In Claude Code run `/plugin marketplace update ai-dev-tools` followed by `/plugin update aiusage@ai-dev-tools` for the example plugin. In a shell, Copilot CLI uses `copilot plugin marketplace update ai-dev-tools` and `copilot plugin update aiusage@ai-dev-tools`.

Use Linux or macOS with Python 3.8+ for the Python tools. Check each plugin's README for additional programs such as Node, jq or a signed-in provider CLI.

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
- Mission Keeper, Skill Guard and Drive Backup ask for setup before using your settings. Drive Backup asks separately before turning on its hourly timer. The ccc launcher asks separately before installing into `~/.local/bin`.

See the [configuration and storage guide](docs/configuration.md) for all plugins, prerequisites and overrides.

## Plugins

| Plugin | What it does | Claude Code | Copilot CLI |
| --- | --- | --- | --- |
| [aiusage](aiusage/README.md) | Daily token counts and API-rate cost of local AI coding tools, with week-over-week reports. | yes | yes |
| [session-archive](session-archive/README.md) | Mirrors raw agent session files from this machine and SSH hosts into a local archive. | yes | yes |
| [session-analyzer](session-analyzer/README.md) | Which commands waste time, fail or get refused, and session-quality reports over the archive. | yes | yes |
| [topic-time](topic-time/README.md) | Time spent on a topic or issue key, from the archive. | yes | yes |
| [github-report](github-report/README.md) | GitHub productivity and quality reports for the login `gh` is signed in as. | yes | yes |
| [mission-keeper](mission-keeper/README.md) | Experimental: a second model tells the agent when something you asked for isn’t being done, with proof. | yes | yes |
| [drive-backup](drive-backup/README.md) | Hourly versioned backup of chosen local files to Google Drive, with an optional encrypted part. | yes | yes |
| [ccc](ccc/README.md) | Launcher that resumes or starts a Claude Code, Copilot CLI, Codex or pi session in the current folder. | yes | yes |
| [wsl-setup](wsl-setup/README.md) | Target layout, setup steps and a read-only checker for a WSL development machine. | yes | yes |
| [review](review/README.md) | Quick, deep and review-and-repair code review for GitHub pull requests and GitLab merge requests. | yes | no |
| [report](html-report/README.md) | Self-contained HTML reports and slide decks from fixed templates. | yes | no |
| [devtools-kit](devtools-kit/README.md) | Sets up the same `devtools/` in every repository: one gate that runs only what changed, a manual for agents, and optional coverage, mutation testing and linting. Also for Codex. | yes | yes |
| [agent-defaults](agent-defaults/README.md) | General working rules, installed on request, a skill for splitting work across agents and machines, and a guard that blocks commands that only wait out a clock. Also for Codex and Pi. | yes | yes |
| [skill-guard](skill-guard/README.md) | Tracks required workflow steps using your private rules and reminds the agent about missed calls. | yes | yes |

## Privacy

Several tools read session logs locally or from configured SSH hosts. Session Archive keeps its archive on this machine. Drive Backup uploads the files you list to your Google Drive, unencrypted except for those under `private`. Mission Keeper sends selected context to your chosen checker and keeps its local sessions.

Most plugins with settings use `~/.config/ai-dev-tools/<plugin>/config.json`. Most runtime data lives under `~/.local/share/ai-dev-tools/<plugin>/`. XDG variables and `AI_DEV_TOOLS_CONFIG_HOME` / `AI_DEV_TOOLS_DATA_HOME` override these paths. Some hooks keep session state in the client’s plugin data folder. See [docs/configuration.md](docs/configuration.md) and [docs/privacy.md](docs/privacy.md).

## Development

Use the [release checklist](docs/release-checklist.md) before publishing. See [AGENTS.md](AGENTS.md) for how the repo is organised and the rules for changing it. While you work, run `devtools/validate --changed`, or `devtools/validate --plugin NAME` for a single plugin. Each suite lives under `tests/<plugin folder>/`. The full `devtools/validate` command is the required gate. The GitHub workflow runs the same gate when started by hand. To try your changes, register your clone with its absolute path instead of the URL: both clients read it live.

## License

MIT, see [LICENSE](LICENSE).
