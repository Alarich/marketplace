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

`devtools/validate.d/16-plugin-config` checks the reference file, its `Ask at setup` heading and that its `json` blocks parse to objects, and that no plugin has an `examples/` folder. The plugins it covers are `JSON_PLUGINS` in `devtools/lib/plugin_checks.py`. Plugins without configuration (review, html-report, wsl-setup) have no config file and no setup hook; ccc is exempt.

### Paths and secrets

- Resolve paths with the plugin's copy of `aidt_paths.py` (Python tools) or the same rules (others): config at `<config home>/<tool>/config.json`, data under `<data home>/<tool>/`.
- Relative path values in a config resolve against the config file's folder.
- Refuse output, database and archive paths given on the command line that resolve inside the repo checkout (github-report also checks its config's `paths`, session-archive its `sinks[].path`, mission-keeper its `data_dir`); a config file's other values are the user's choice, since the config lives outside the repo; `aidt_paths.source_checkout(TOOL_ROOT)` returns the checkout, or `None` for an installed copy.
- Secrets must be environment variables referenced by config, not JSON values.
- Optional providers must degrade gracefully when env vars are missing.
- Logs are opt-in and default to `logs/` under the data root.

## Runtime state and data

- Put runtime DBs, caches, reports, mirrors, and sidecars under the tool's data root, never in the repo.
- Public indexes may store metadata, counters, hashes, and synthetic labels, but not raw prompts or raw session contents.

## Setup hook and skill

- Plugins that work from code defaults run without `config.json` and must not ship or wire a setup-check hook. Optional configuration is documented in the skill and reference but is not prompted at startup.
- Plugins that do not have enough usable defaults keep the SessionStart `setup-check` hook (matcher `startup`). It says the plugin does nothing until configured. It asks the user once whether to set it up; if yes, read `skills/<tool>/references/configuration.md`, ask about its "Ask at setup" options, run `<tool> init`, edit `config.json` with the answers, and run `<tool> doctor`. If they decline or do not aim to use it, suggest disabling the plugin. Never set it up without consent. An optional second argument names an env var; when set, that file alone decides whether setup is done (mission-keeper passes `MISSION_KEEPER_CONFIG`).
- A plugin that installs something outside its folder (the ccc launcher, drive-backup's systemd units) adds a SessionStart `install-check` hook. It stays silent while the installed copy matches the plugin's. Otherwise it has the agent ask before installing or updating, keeps the replaced copy, and suggests disabling the plugin if the user declines. Agent Defaults is the exception: its rules are optional, so its hook speaks only when an installed copy is older than the plugin's.
- For plugins that require configuration, session hooks other than setup must wait until the config exists. Hooks with usable defaults run without a config file.
- Skills call the tool as `${CLAUDE_PLUGIN_ROOT}/bin/<tool>`. Copilot CLI does not expand that variable in skill text, so each skill also says the plugin root is two folders above the skill folder.
- Skills state the default config and data paths themselves and explain every config key in `references/configuration.md`; an installed plugin does not have the repo's `docs/`.
- Run `devtools/validate.d/15-skills` after changing a skill.

## Tests and validation

Use [the release checklist](release-checklist.md) to verify new installations and upgrades. The standalone tests in `tests/test_first_run.py` exercise the six default CLI plugins from copied folders with synthetic sources and isolated homes. Preserve valid user settings, reject malformed settings and missing explicit file selections, and leave the default config absent until `init`.

Each plugin has a suite in `tests/<plugin folder>/` in the marketplace checkout. Use the source folder name, so the report plugin uses `tests/html-report/`. Keep shared tests directly in `tests/`. During development, use `devtools/validate --changed` to run every check, the shared tests and the tests of the plugins your changes can affect, or `devtools/validate --plugin NAME` for one plugin's tests and relevant checks. `--changed` compares with main (on main, with the last push) and includes uncommitted and new files. A change outside the plugins and the documentation, such as in `lib/` or `devtools/`, selects every plugin. `USED_BY` in `devtools/lib/changed-plugins.py` lists which plugins use each other. Run the full gate before handoff.

Every behavior change should include the narrowest useful test:

- Unit tests for parsing, path resolution, pricing, public-safe redaction, and edge cases.
- Smoke tests for CLI flows as `devtools/validate.d/NN-smoke-<tool>` items when command wiring matters; they source `devtools/lib/smoke-env.sh` for throwaway homes.
- Fixtures under `tests/fixtures/` must be synthetic and minimal.
- Provider integrations need an offline/fake path for validation.
- Tests must not touch the real homes: the root `conftest.py` points pytest at temporary `AI_DEV_TOOLS_CONFIG_HOME`/`AI_DEV_TOOLS_DATA_HOME` dirs (the root `pytest.ini` keeps it loaded when pytest starts in a subfolder), and smoke scripts export temporary homes too.

Before handoff, run:

```sh
devtools/validate
```

GitHub Actions runs `validate` on Ubuntu and `validate-macos` on Apple Silicon (`macos-26`) in parallel. It starts only by hand, to save runner minutes: `gh workflow run validate.yml` or Run workflow on the Actions page. Linux stops on the first failure. The macOS job uses `devtools/validate --keep-going` to report all failing checks in one run. It still exits nonzero on failure. During rollout only the macOS job is advisory. After a clean native run, set its matrix entry to `advisory: false` and require both check names in the branch rules.

On macOS, install bats-core, jq and ShellCheck with Homebrew. CI uses the system Bash and BSD tools. Plugin suites use `devtools/lib/portable/timeout` on both platforms to stop the whole process group when the deadline expires. The native terminal test requires a working pseudo-terminal in CI. CI uses synthetic fixtures and never runs the live `devtools/smoke` suite.

Validation is the gate. Besides lint, format, compile, public-safety, skills, smoke and pytest checks, the `devtools/validate.d/16-plugin-*` items check the marketplace and each `plugin.json` (names match; marketplace owner and each plugin's `author`, `homepage`, `repository` and `license` are set), that each plugin's `CHANGELOG.md` exists and its newest `## <version>` entry equals the `plugin.json` version, each `hooks.json` (hook scripts exist and are executable; setup-required plugins have exactly one SessionStart hook running `setup-check <its name>`, while default-working plugins have none), that each CLI plugin has an executable `bin/<name>` and a skill, the configuration contract (`16-plugin-config`), that shared-helper copies are current with none unlisted (`devtools/build --check`), and run `claude plugin validate .` when `claude` is on PATH (otherwise it prints `skipped: claude not installed`). `devtools/validate.d/17-readmes` checks each plugin README's sections and length. `devtools/validate.d/85-plugin-suites` runs each `tests/<plugin folder>/run.sh`, with a 600-second limit per suite. Ruff and Python compilation cover all marketplace folders and additional roots in `devtools/lib/python-roots`. Node checks the syntax of JavaScript files. ShellCheck covers the tool plugins at full severity and the harness plugins (`html-report`, `skill-guard`, `review`) at warning severity, following sourced files. Bats suites also use warning severity. Each marketplace entry needs a model-free `devtools/smoke.d/NN-<marketplace name>` item. If a tool is added, add it to the marketplace; if it needs configuration rather than code defaults, add it to `CONFIGURED_PLUGINS` in `devtools/lib/plugin_checks.py` and its `setup-check` line (plus `aidt_paths.py` for a Python tool) to `devtools/lib/shared-helpers.txt`; give it a `devtools/validate.d/6N-smoke-<tool>` item, and add it to the other validation coverage.

### Devtools commands

Use only `devtools/` for repository commands in skills, guards, hooks and CI. If a repository lacks `devtools/validate`, report the missing validator. Plugin-local `bin/` directories hold installed CLI entrypoints.

Each root `devtools/<command>` is a thin entrypoint over `devtools/<command>.d/`: one command, one folder of numbered items (`NN-name`), one feature per item. `devtools/lib/run-parts` runs the executable items in lexical order with the command's arguments, fails before running anything if an item is not executable, and stops at the first failure (`build` and `smoke` use `--keep-going`, so every item runs). Repeated `--only` selections run each matching item once in lexical order. An empty inventory fails validation. It ends with one summary line: `<command>: ok (...)`, or which item failed and the `--only` command that reruns it alone. Each item prints one short line saying what it checked or did (`==> name` for validate checks) and, on failure, what to do next, so an agent can act without reading the source. Line 2 of each item is its one-line description (a `# ...` comment or a docstring), which `--help` lists. Helpers the items share live in `devtools/lib/`, never in a `.d` folder, so they are never run as items.

Each entrypoint parses its own arguments before running anything. `-h`/`--help` prints its help to stdout and exits 0; any misuse prints the error and the same help to stderr and exits 2. The help says what the command is for, its usage and options, what it changes (files, network, model calls), its exit codes, what to do next, and lists the items from `run-parts --list`. To add a check, add one executable item; to add a command, add the entrypoint with that help and its `.d` folder.

## Documentation updates

When adding or changing a tool, update in the same change:

- Root `README.md` tool/plugin list and layout if public commands or paths changed.
- Root `AGENTS.md` navigation if a new doc/README is added.
- The nearest `README.md` for installation, prerequisites, first use, output and failure behavior. Follow the AI Usage installation example. Use the marketplace name in commands, including `report` for `html-report/`. Match the supported clients in the root table. The `17-readmes` gate verifies both registration and installation.
- Start new plugins at `0.1.0`. Preserve existing changelog versions. If an existing plugin lacks a changelog, start it at the current manifest version. Keep one short sentence per release in the plugin's root `CHANGELOG.md`. Highlight the most important change for users. Revise that sentence as the release develops and leave implementation details in the documentation. On each version bump, add a new `## <version>` heading and summary at the top matching `.claude-plugin/plugin.json`. Apply the same writing rule to new entries in separately versioned skill changelogs.

Every plugin README has one `#` title and a one-sentence description, followed by eight required `##` sections in order. Use `Why`, `How it works`, `Install`, `Usage`, `Configuration`, `Data`, `Limits` and `Development`. Explain when a plugin needs no configuration or stores no data. `###` headings are free inside a section. A README holds at most 1000 words, about two A4 pages, counted as every whitespace-separated token in the file, code blocks included (`wc -w`). Longer detail goes to `<plugin>/docs/*.md` and is linked from the README, so the plugin stays self-contained. `devtools/validate.d/17-readmes` enforces this for every marketplace plugin.
- `docs/configuration.md`, `docs/privacy.md`, `docs/private-overlay.md`, `docs/providers.md`, `docs/architecture.md`, or `docs/parity-checklist.md` when their contracts change.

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
- add one `lib/<helper> -> <plugin>/<path>` line per copy to `devtools/lib/shared-helpers.txt` (with an item in `devtools/build.d/` for a new helper), run `devtools/build`, and prove the plugin's executable still launches from outside the repo, with only its own folder, and without a user-provided `PYTHONPATH`;
- keep shared modules stdlib-only and independent of individual tool implementation directories;
- keep fixtures synthetic and public-safe.
