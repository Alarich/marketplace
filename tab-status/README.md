# tab-status

A Claude Code and GitHub Copilot CLI plugin that sets the terminal tab title to the agent's live state, the project, and the code location it is working in.

## Why

With several agent tabs open side by side, you need to see at a glance which tab is working, which is done and which waits for your permission. Wrapper monorepos that hold several sub-repos as siblings also need the title to show which sub-repo is active.

## How it works

Hooks on `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop`, `PermissionRequest` and `SessionStart` write the title with an OSC escape sequence. The plugin reads `.git/HEAD` directly for the branch. When a tool touches a file inside a sub-repo below `CLAUDE_PROJECT_DIR`, the title shows that sub-repo's path and branch. A permission request flashes the title in red and white until work resumes, a write fails or an hour elapses. Per-script details: [docs/internals.md](docs/internals.md).

Titles show state, not command text. While a tool runs, the title names the tool (`Bash`, `Edit`, `Skill: <name>`, `<server>: <method>` for MCP tools) and never its command, prompt, description, pattern or file path. Every title has control characters (ESC, BEL, the rest of C0, DEL and C1) stripped before it reaches the terminal, and tool and skill labels keep only plain ASCII, capped at 40 characters.

| State | Tab title |
|-------|-----------|
| Done, your turn | `✅ acme/example-app · main` |
| Thinking | `💭 acme/example-app · main` |
| Tool running | `⚡ acme/example-app · main · Bash` |
| Wrapper, sub-repo touched | `✏️ acme/wrapper · services/api:feat/oauth · Edit` |
| Two sub-repos touched | `✅ acme/wrapper · services/web:main (+1)` |
| Detached HEAD | `✅ acme/some-repo · @a3f2c1d` |
| No `.git` | `✅ tmp/scratch` |
| Question or plan approval | `❓ acme/example-app · main · Waiting for input` |
| Permission needed | `🔴 acme/example-app · main Permission needed` (flashing) |

Title structure: `<icon>  <parent>/<basename>  ·  <branch-or-subrepo>[(+N)]  [·  <tool>]`. The separator is U+00B7 MIDDLE DOT (` · `). Icons: 🔍 read or search, ✏️ edit, ⚡ shell or other, 🤖 agent or skill, 🔌 MCP tool, ❓ waiting for your answer.

## Install

Claude Code

```text
/plugin marketplace add /absolute/path/to/clone
/plugin install tab-status@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add /absolute/path/to/clone
copilot plugin install tab-status@ai-dev-tools
```

Register once per client. Replace the path with your local clone or, after publication, `alarich/marketplace`. Start a new session after installation.

In GitHub Copilot CLI, start the next session with `COPILOT_DISABLE_TERMINAL_TITLE=1 copilot` or set `"updateTerminalTitle": false` in Copilot settings to let the plugin control the title.

Requirements:

- `jq` to parse complex hook payloads when an event needs a title or alert update.
- `flock` or Perl for serialized updates. Without either, the setup notice and debug log are unavailable and parallel repository counts are approximate.
- `git` only for its file format. It is not invoked as a subprocess; the plugin reads `.git/HEAD` directly.
- A terminal that supports OSC title escape sequences. Most modern terminals do.
- A terminal font that contains emoji glyphs. If icons render as boxes (`▢ READY`), that is a font or terminal limitation, not a plugin bug. Switch to a font that includes emoji, such as most Nerd Fonts, Apple SF Pro or JetBrains Mono+.

## Usage

Nothing to run. After the required setup below, titles update on every prompt, tool call and turn end.

## Configuration

Claude Code sets its own tab title by default. You must disable it for this plugin to work. Add this to your `.claude/settings.local.json` (project, gitignored) or `~/.claude/settings.json` (global):

```json
{
  "env": {
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"
  }
}
```

Claude Code shows a one-time notice at session start when the variable is missing. In Copilot CLI, start with `COPILOT_DISABLE_TERMINAL_TITLE=1 copilot` or set `"updateTerminalTitle": false` in Copilot settings.

Set `TAB_STATUS_DEBUG=1` in the same `env` block to write per-hook decision traces to `$CLAUDE_PLUGIN_DATA/.discovery.log`. It is off by default.

tab-status has no plugin config file.

## Data

The plugin stores permission alert tokens, repository tallies, terminal cache entries and optional diagnostics under `$CLAUDE_PLUGIN_DATA`. Session IDs separate state. Claude uses `tab-status-*`. Copilot provides `plugin-data/<marketplace>/tab-status` for marketplace installs and `plugin-data/_direct/<source-id>` for direct installs. The plugin skips persistent state outside a recognized directory. SessionStart clears the session’s previous terminal mapping, stops existing alerts on the newly selected terminal and prunes old state.

## Limits

- No titles in VSCode's integrated terminal. This is intentional: writing titles there from a hook has produced tab hangups, so the plugin writes to `/dev/null` when `TERM_PROGRAM=vscode`.
- If the original tab was closed or the session was resumed with `claude -c` in another window, title writes can hang. A supervisor limits each write to about one second and invalidates a failed destination.
- Since Claude Code 2.1.139, hooks run without a controlling terminal, so the plugin finds the terminal by inspecting the process tree.

Fixes and the debug trace format: [docs/internals.md](docs/internals.md#troubleshooting).

## Development

Run `devtools/validate --plugin tab-status` from the marketplace root. The suite under `tests/tab-status/` uses synthetic project trees and runs offline. The preview tool ships with its fixtures in `tab-status/fixtures/`. To see the titles for each scenario, run `tab-status/scripts/preview-titles --catalog` from the marketplace root.
