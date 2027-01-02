# Tool development guide

Use this guide when adding or changing tools in this repo.

## Shape of a tool

Each tool is a self-contained plugin folder listed in `.claude-plugin/marketplace.json`:

```text
<tool>/.claude-plugin/plugin.json      # name must match the marketplace entry; author, homepage, repository, license
<tool>/CHANGELOG.md                    # newest entry first, headed by the plugin.json version
<tool>/README.md                       # fixed sections, see Documentation updates
<tool>/docs/                           # longer detail the README links to
<tool>/bin/<tool>                      # executable CLI entrypoint
<tool>/skills/<tool>/SKILL.md          # agent skill for the tool, with a short "Setup and configuration" section
<tool>/skills/<tool>/references/configuration.md  # every config key, "Ask at setup" list, worked example
<tool>/hooks/hooks.json                # setup-required plugins only
<tool>/hooks/setup-check               # setup-required plugins only, copied by devtools/build
<tool>/lib/aidt_paths.py               # copied from lib/ by devtools/build (plus session_archive_layout.py and zstd_stream.py where used)
tests/<tool>/                          # required suite, named after the source folder
```

`.agents/skills/<tool>` is a symlink to `../../<tool>/skills/<tool>`, so Codex and Pi (through `.codex/skills` and `.pi/skills`) see the same skill. A command meant only for people, like ccc, has no skill; list it in `NO_SKILL_PLUGINS` in `devtools/lib/plugin_checks.py`.

A plugin ships no `examples/` folder and no config file: defaults live in its code (see [Configuration](#configuration)). Keep public code, docs, worked examples, and fixtures synthetic. Never commit real hostnames, SSH aliases, credentials, people names, customer/project names, ticket prefixes, raw archives, databases, reports, or generated state.

Tracked paths must not contain a folder named `data`, `private`, `logs`, `state`, `report`, `reports`, `secrets`, or `.cache`; the public audit rejects them (except `logs` under `tests/fixtures/` or `tests/<plugin folder>/fixtures/`). Pick another name for a tracked folder (the report plugin lives in `html-report/` for this reason).

## Self-containment

A plugin is installed as its own folder, so nothing in it may import or read files outside the plugin folder at runtime. Shared helpers live in root `lib/`; `devtools/build` copies each into the plugins listed for it in `devtools/lib/shared-helpers.txt`, and `devtools/build --check` (run by `devtools/validate`) fails when a copy is missing, differs or is unlisted. Edit `lib/`, never a plugin's copy, and commit both. Symlinks to `lib/` are not an option: local-path installs and `--plugin-dir` skip them. A tool may read another plugin's data root (for example the session-archive mirror) through `aidt_paths.py`, but not its code.

## CLI contract

Prefer the shared command surface unless a tool has a clear reason to differ:

- `init` writes `config.json` from the code defaults (pretty JSON, only the keys worth showing, or `{}`; each tool documents which) and creates the data root with mode 0700; `--force` overwrites an existing config. It needs no file outside the code.
- `paths` prints resolved config, data, cache/report, and log paths.
- `doctor` validates local setup without requiring optional providers: it prints the config path, the keys that differ from the defaults, and anything still needed before the tool works.
- `sync` fetches/builds local state; network/provider failures should be explicit.
- `report` is read-only/offline unless the tool documents an auto-sync cache.
- `--config`, `--no-cache`, `--debug`, `--quiet`, `--days`, and `--output` should behave consistently where applicable.

User-facing output must distinguish skipped optional providers from hard failures. Live smoke summarizes successful commands’ coverage warnings without printing private diagnostics. Do not let smoke tests depend on live network services unless a fake/local mode is available.

## Configuration

Every plugin with configuration follows one contract, so an agent sets up and changes any of them the same way:

- **One file in userspace.** The primary JSON settings file lives in `<config home>/<plugin>/config.json` (`docs/configuration.md` defines the homes), on Linux and macOS alike. Document optional profiles, project overrides, palettes and client-managed state in the skill and the shared configuration guide. Keep private settings out of the plugin.
- **Defaults in code.** Every key has a built-in default in one constant or dict in the tool, so a config holds only the keys the user changes. Missing keys take the default; an unknown key gets a one-line warning, not a failure.
- **The skill explains it.** No `examples/` folder. The plugin's main skill has `skills/<plugin>/references/configuration.md`: every key with its type, default, effect and when to change it, an `## Ask at setup` section listing the few options worth asking the user about, and one complete worked example as a ```` ```json ```` block with synthetic values. `SKILL.md` links it from a short "Setup and configuration" section, states the config path, and says the agent edits the file itself.
- **Agents edit it.** Agents read and edit the config file following the skill; config files carry no write protection.
- **Tests** check that the worked example parses and loads without warnings, and use temporary config homes with code defaults or inline configs.

`devtools/validate.d/16-plugin-config` checks the reference file, its `Ask at setup` heading and that its `json` blocks parse to objects, and that no plugin has an `examples/` folder. The plugins it covers are `JSON_PLUGINS` in `devtools/lib/plugin_checks.py`. Plugins without configuration (review, html-report) have no config file and no setup hook; ccc is exempt.

### Paths and secrets

- Resolve paths with the plugin's copy of `aidt_paths.py` (Python tools) or the same rules (others): config at `<config home>/<tool>/config.json`, data under `<data home>/<tool>/`.
- Relative path values in a config resolve against the config file's folder.
- Refuse output, database and archive paths given on the command line that resolve inside the repo checkout (github-report also checks its config's `paths`, session-archive its `sinks[].path`); a config file's other values are the user's choice, since the config lives outside the repo; `aidt_paths.source_checkout(TOOL_ROOT)` returns the checkout, or `None` for an installed copy.
- Secrets must be environment variables referenced by config, not JSON values.
- Optional providers must degrade gracefully when env vars are missing.
- Logs are opt-in and default to `logs/` under the data root.

## Runtime state and data

- Put runtime DBs, caches, reports, mirrors, and sidecars under the tool's data root, never in the repo.
- Public indexes may store metadata, counters, hashes, and synthetic labels, but not raw prompts or raw session contents.

## Setup hook and skill

- Plugins that work from code defaults run without `config.json` and must not ship or wire a setup-check hook. Optional configuration is documented in the skill and reference but is not prompted at startup.
- Plugins that do not have enough usable defaults keep the SessionStart `setup-check` hook (matcher `startup`). It says the plugin does nothing until configured. It asks the user once whether to set it up; if yes, read `skills/<tool>/references/configuration.md`, ask about its "Ask at setup" options, run `<tool> init`, edit `config.json` with the answers, and run `<tool> doctor`. If they decline or do not aim to use it, suggest disabling the plugin. Never set it up without consent. An optional second argument names an env var; when set, that file alone decides whether setup is done.
- A plugin that installs something outside its folder (the ccc launcher, drive-backup's systemd units) adds a SessionStart `install-check` hook. It stays silent while the installed copy matches the plugin's. Otherwise it has the agent ask before installing or updating, keeps the replaced copy, and suggests disabling the plugin if the user declines. Agent Defaults is the exception: its rules are optional, so its hook speaks only when an installed copy is older than the plugin's.
- For plugins that require configuration, session hooks other than setup must wait until the config exists. Hooks with usable defaults run without a config file.
- Skills call the tool as `${CLAUDE_PLUGIN_ROOT}/bin/<tool>`. Copilot CLI and Codex do not expand that variable in skill text, so each skill also says the plugin root is two folders above the skill folder.
- Skills state the default config and data paths themselves and explain every config key in `references/configuration.md`; an installed plugin does not have the repo's `docs/`.
- Run `devtools/validate.d/15-skills` after changing a skill.

## Hooks in every client

General plugins work the same in Claude Code, Copilot CLI and Codex. The clients read the same `hooks/hooks.json` but differ in these points, measured with Claude Code 2.1.358, Copilot CLI 1.0.127 and Codex 0.180:

| | Claude Code | Copilot CLI | Codex |
| --- | --- | --- | --- |
| Recognise it in a hook | `CLAUDE_PLUGIN_ROOT` only | `COPILOT_PLUGIN_ROOT` equals `CLAUDE_PLUGIN_ROOT` | `PLUGIN_ROOT` and `PLUGIN_DATA` equal their `CLAUDE_` versions |
| Note for the agent | in `hookSpecificOutput` | `additionalContext` at the top level | in `hookSpecificOutput`; any unknown top-level field rejects the whole output |
| Continue after `Stop` | `decision: "block"` or `additionalContext` | `decision: "block"` | `decision: "block"` |
| Hook's working directory | the project | the plugin; the project is in `CLAUDE_PROJECT_DIR` | the project, with no variable for it |
| Skill use | `Skill` tool | `skill` tool | no event: `$plugin:skill` in the prompt, or a shell command that reads `SKILL.md` |

A hook that depends on a client's behaviour needs a check in `tests/harness/run.py`. It installs the marketplace in the real clients with throwaway profiles and plays a script through a stand-in model, so it needs no login and costs nothing. `devtools/smoke --only 05-harnesses` runs it. It isn't part of `validate`, because CI has no clients.

## Tests and validation

Use [the release checklist](release-checklist.md) to verify new installations and upgrades. The standalone tests in `tests/test_first_run.py` exercise the six default CLI plugins from copied folders with synthetic sources and isolated homes. Preserve valid user settings, reject malformed settings and missing explicit file selections, and leave the default config absent until `init`.

Each plugin has a suite in `tests/<plugin folder>/` in the marketplace checkout. Use the source folder name, so the report plugin uses `tests/html-report/`. Keep shared tests directly in `tests/`. The [devtools manual](../.agents/skills/devtools/SKILL.md) says which command to run when, and what `--changed` selects.

Every behavior change of a plugin or of `lib/` should include the narrowest useful test. Development commands get none:

- Unit tests for parsing, path resolution, pricing, public-safe redaction, and edge cases.
- Smoke tests for CLI flows as `devtools/validate.d/NN-smoke-<tool>` items when command wiring matters; they source `devtools/lib/smoke-env.sh` for throwaway homes.
- Fixtures under `tests/fixtures/` must be synthetic and minimal.
- Provider integrations need an offline/fake path for validation.
- Tests must not touch the real homes: the root `conftest.py` points pytest at temporary `AI_DEV_TOOLS_CONFIG_HOME`/`AI_DEV_TOOLS_DATA_HOME` dirs (the root `pytest.ini` keeps it loaded when pytest starts in a subfolder), and smoke scripts export temporary homes too.

GitHub Actions runs `validate` on a GitHub-hosted Ubuntu 24.04 runner for pull requests and pushes to `main`. Main reuses a successful same-repository PR check for less than 24 hours only when the merged PR, head, previous main commit, Git tree and Linux environment match. Direct pushes and uncertain lookups run all checks. Manual runs use Linux by default. To include the advisory `validate-macos` job on Apple Silicon (`macos-26`), select the macOS checkbox under Run workflow or run `gh workflow run validate.yml -f macos=true`.

Use Python 3.9 or newer as `python3` (works with default macOS Python), and install [uv](https://docs.astral.sh/uv/) and [Node.js](https://nodejs.org/en/download) 22.22 or newer. The other system packages are:

- Debian or Ubuntu: `sudo apt-get install -y git shellcheck bats jq`. The `nodejs` package there is often too old.
- macOS: `brew install shellcheck bats-core jq`.

Then run `devtools/install`, which needs no `sudo`. Below `~/.cache/ai-dev-tools-dev/` (or `$XDG_CACHE_HOME`) it puts the checkers and pytest of `devtools/lib/requirements.txt`, and the gitleaks, restic and rclone of `devtools/lib/bins.json` after checking their SHA-256. OpenWiki goes into `~/.cache/openwiki-cli/`. All checkouts share these folders, and `devtools/validate` uses them before programs on the `PATH`. If a system package is missing, it prints the command that installs it and exits with 1. `devtools/install --hooks` also turns on the Git hooks in `.githooks`.

The test environment uses Python 3.9 to exercise the oldest supported version. A missing program fails the check that needs it. CI uses the system Bash and BSD tools. Plugin suites use `devtools/lib/portable/timeout` on both platforms to stop the whole process group when the deadline expires. The native terminal test requires a working pseudo-terminal in CI. CI uses synthetic fixtures and never runs the live `devtools/smoke` suite.

Validation is the gate. Besides lint, type, format, spelling, Markdown, compile, coverage, public-safety, skills, smoke and pytest checks, the `devtools/validate.d/16-plugin-*` items check the marketplace and each `plugin.json` (names match; marketplace owner and each plugin's `author`, `homepage`, `repository` and `license` are set), that each plugin's `CHANGELOG.md` exists and its newest `## <version>` entry equals the `plugin.json` version, each `hooks.json` (hook scripts exist and are executable; setup-required plugins have exactly one SessionStart hook running `setup-check <its name>`, while default-working plugins have none), that each CLI plugin has an executable `bin/<name>` and a skill, the configuration contract (`16-plugin-config`), that the copies of the shared helpers and of the devtools kit are current with none unlisted (`devtools/build --check`), and run `claude plugin validate .` locally when `claude` is on PATH. This check and the worker startup test skip in CI. The worker’s stand-in server has its own tests that run everywhere. `23-wiki` fails when a claim of the wiki in `openwiki/` no longer matches its source. `devtools/validate.d/17-readmes` checks each plugin README's sections and length. `devtools/validate.d/85-plugin-suites` runs each `tests/<plugin folder>/run.sh`, with a 600-second limit per suite. Ruff, ty and Python compilation cover all marketplace folders and additional roots in `devtools/lib/python-roots`. Node checks the syntax of JavaScript files. ShellCheck covers the tool plugins at full severity and the harness plugins (`html-report`, `skill-guard`, `review`) at warning severity, following sourced files. Bats suites also use warning severity. Each marketplace entry needs a model-free `devtools/smoke.d/NN-<marketplace name>` item. If a tool is added, add it to the marketplace and to `@plugins` in `devtools/lib/inputs.txt`; if it needs configuration rather than code defaults, add it to `CONFIGURED_PLUGINS` in `devtools/lib/plugin_checks.py` and its `setup-check` line (plus `aidt_paths.py` for a Python tool) to `devtools/lib/shared-helpers.txt`; give it a `devtools/validate.d/6N-smoke-<tool>` item, and add it to the other validation coverage.

### Devtools commands

Use only `devtools/` for repository commands in skills, guards, hooks and CI. If a repository lacks `devtools/validate`, report the missing validator. Plugin-local `bin/` directories hold installed CLI entrypoints.

The kit's [standard](../devtools-kit/skills/devtools-kit/references/standard.md) has the rules for commands and their items, with reasons, and the top of `devtools/lib/run_parts.py` explains the lines an item can have. What is special in this repository:

- `devtools/validate` handles `--plugin NAME` itself and hands everything else to the kit's runner. It passes the folder to the items as `VALIDATE_PLUGIN_FOLDER`. `devtools/lib/plugin-folders.py --to-test` turns that, or the files that `--changed` found, into the plugins to test.
- `devtools/build` and `devtools/pi-pii-review` are one file each, because they have one job. The runner would also hide what they print on success, and the review must read the index of the folder it is started in.
- `devtools/smoke` prints the warnings and skips of passed items at the end, because the runner leaves them in the log.
- The items run on macOS too, with Bash 3.2 and BSD tools.

## Documentation updates

When adding or changing a tool, update in the same change:

- Root `README.md` tool/plugin list and layout if public commands or paths changed.
- Root `AGENTS.md` navigation if a new doc/README is added.
- The nearest `README.md` for installation, prerequisites, first use, output and failure behavior. Follow the AI Usage installation example. Use the marketplace name in commands, including `report` for `html-report/`. Match the supported clients in the root table. The `17-readmes` gate verifies both registration and installation.
- Start new plugins at `0.1.0`. Preserve existing changelog versions. If an existing plugin lacks a changelog, start it at the current manifest version. Keep one short sentence per release in the plugin's root `CHANGELOG.md`. Highlight the most important change for users. Revise that sentence as the release develops and leave implementation details in the documentation. On each version bump, add a new `## <version>` heading and summary at the top matching `.claude-plugin/plugin.json`. Apply the same writing rule to new entries in separately versioned skill changelogs.
- `docs/configuration.md`, `docs/privacy.md`, `docs/private-overlay.md`, `docs/providers.md`, `docs/architecture.md`, or `docs/parity-checklist.md` when their contracts change.

Every plugin README has one `#` title and a one-sentence description, followed by eight required `##` sections in order. Use `Why`, `How it works`, `Install`, `Usage`, `Configuration`, `Data`, `Limits` and `Development`. Explain when a plugin needs no configuration or stores no data. `###` headings are free inside a section. A README holds at most 1000 words, about two A4 pages, counted as every whitespace-separated token in the file, code blocks included (`wc -w`). Longer detail goes to `<plugin>/docs/*.md` and is linked from the README, so the plugin stays self-contained. `devtools/validate.d/17-readmes` enforces this for every marketplace plugin.

## Implementation style

- Prefer small, boring stdlib code unless a dependency is justified.
- Keep command entrypoints thin as tools grow; move reusable helpers to modules.
- Avoid shell string construction when argv lists work. If shell is required, quote inputs.
- Make repeated paths/config names constants.
- Keep generated output deterministic for tests.
- Treat public-safety bugs as release blockers.

## Shared code extraction

Keep tools standalone by default. Add a shared helper to root `lib/` only when the candidate records a real contract or safety boundary in `docs/architecture.md`: documented drift/safety/public-boundary/layout risk, plus either three or more affected tools or a two-tool safety/layout/public-boundary exception. A shared helper is always copied into the plugins that use it (see [Self-containment](#self-containment)).

Do not extract helpers merely to reduce line count. Do not add a shared CLI framework, shared sync/report lifecycle, shared provider/cache framework, or shared domain modules for pricing, GitHub reporting, active-time math, or quality metrics without a separate proposal.

Before rewiring a tool to shared code:

- inventory the candidate, affected tools, risk reduced, target module, required tests, and decision;
- add characterization tests for public flags, stdout/stderr, exit statuses, report/JSON schemas, config defaults/precedence/env-secret behavior, and unsafe paths relevant to the surface;
- add one `lib/<helper> -> <plugin>/<path>` line per copy to `devtools/lib/shared-helpers.txt`, run `devtools/build`, and prove the plugin's executable still launches from outside the repo, with only its own folder, and without a user-provided `PYTHONPATH`;
- keep shared modules stdlib-only and independent of individual tool implementation directories;
- keep fixtures synthetic and public-safe.
