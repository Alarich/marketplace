# tab-status internals

## Hook scripts

Copilot CLI reads the Claude-format manifest and supplies the same project and plugin paths through compatibility variables. Permission and notification hooks can send camelCase IDs. The parser normalizes these before matching them to tool completions. A new Copilot session gets its own state key. The plugin recognizes Copilot’s marketplace data directory and direct-install directory when the Copilot and Claude compatibility paths agree.

Seven entry scripts share the same identity library:

- **`tab-title.sh`** (PreToolUse) composes the title with the tool's icon and a short label: the tool name, `Skill: <name>`, `<server>: <method>` for MCP tools, or `Waiting for input` for `AskUserQuestion` and `ExitPlanMode`. It never shows tool input. It detects the sub-repo from `tool_input.file_path` / `.notebook_path` / `.path` / `.pattern` (not for Grep) / top-level `cwd` and updates the per-session tally.
- **`tab-thinking.sh`** (UserPromptSubmit) composes the idle-shaped title with `💭`.
- **`tab-ready.sh`** (Stop) cancels the alert for this session and marks the tab ready with ✅.
- **`tab-red.sh`** (PermissionRequest or permission notification) starts an alternating red and white alert only when it has a terminal and a state directory.
- **`tab-green.sh`** (PostToolUse or PostToolUseFailure) cancels the matching alert. It shows 💭 after a completed question or plan approval, and once the session's last permission alert is cancelled.
- **`tab-session-start.sh`** rediscovers the terminal, cancels inherited alerts there, prunes state and emits the one-time setup message under a lock.
- **`tab-clear.sh`** clears this session’s tally and terminal mapping and cancels alerts on the same terminal. It preserves the setup marker.

## Permission alerts

The shared helper in `scripts/lib/identity.sh` publishes a unique token for each permission alert. Distinct tool invocations can remain pending independently. Repeated alerts for one invocation replace its token. Alerts with only a tool name are grouped by name, and unlabelled alerts use the latest session selection. Cleanup removes only the observed tokens and never signals a process selected by PID or name.

Tool events correlate alerts by invocation ID when both events carry one and otherwise use the tool name when available. Cancellation, including at session start and `/clear`, waits a bounded time for an in-flight frame so that it cannot overwrite the next title. A worker checks the terminal device identity on every frame and stops on a changed device, a failed write or after an hour. Flashing requires file locking through `flock` or Perl. When sessions share a terminal, SessionStart gives the new session control of the title, including when the old session is suspended.

## Title safety

The shared title writer replaces every control character in a title (C0 including ESC and BEL, DEL, and C1 as UTF-8 `C2 80`–`C2 9F`) with a space before writing, including on alert frames. Tool names, skill names, `.git/HEAD` content and the project directory name therefore cannot emit an escape sequence. Tool and skill labels also pass `_tabstatus_label`, which keeps only ASCII letters, digits, space and `_ . : / -` and caps them at 40 characters.

## Hook cost

The Bash parser accepts a bounded subset of complete hook objects. The per-tool hooks can use its results directly in the current shell. Complex input, including escaped strings and duplicate keys, uses one `jq` parse when needed. A Claude PostToolUse event can skip parsing when there is no permission token and the payload contains neither escapes nor a potential input-request tool name. Payloads stay out of the environment so large writes do not break subprocess startup. The hook cost test in `tests/tab-status/unit/test_hook_cost.sh` checks parser results and counts external calls.

## Sub-repo detection

A wrapper monorepo holds multiple sub-repos checked out as siblings inside a parent project. Relative tool paths use the hook payload’s absolute working directory when supplied and the project directory otherwise. A physical path walk locates the nearest `.git`, so directory aliases within the project lead to the same repository. If it sits below `CLAUDE_PROJECT_DIR`, the title switches to that sub-repo's relative path and branch. Discovery repeats on each call so creating or removing a nested repository takes effect immediately. The current repository and the `(+N)` count come from one tally snapshot. The tally escapes field delimiters in repository names. Writers wait up to two seconds for the lock. A visit that times out is saved and merged into that session’s history on its next successful update. Clearing the session removes pending visits, and normal expiry prunes pending visits older than seven days.

## Troubleshooting

**A resumed session updates the wrong tab.** SessionStart drops the prior terminal mapping. Discovery picks the nearest terminal in the process tree using the platform’s `ps`. Cache entries record the hook parent, source process and a unique generation. Linux can verify the device number in procfs. On macOS, the plugin reruns terminal discovery before using a cached route and uses system Perl to verify the open device before writing each permission frame. A failed or timed-out write invalidates only the observed generation. If discovery still finds the same failed route, it skips writes for up to one minute. The supervisor can finish cleanup even if the calling hook exits.

**No titles in VSCode's integrated terminal.** This is intentional. The pty walk lands on VSCode's pty host, and writing OSC 0 into it from a hook subprocess has produced tab hangups. When `TERM_PROGRAM=vscode` the plugin short-circuits to `/dev/null`. VSCode manages its own tab labels regardless. Nothing to configure. Run Claude Code from an external terminal if you want tab-status titles.

**Tab title stopped updating after a Claude Code release.** As of Claude Code 2.1.139, hook commands run without a controlling terminal, so the plugin discovers your terminal device via process-tree inspection instead of opening `/dev/tty`. Set `TAB_STATUS_DEBUG=1` in your settings env to write per-hook decision traces to `$CLAUDE_PLUGIN_DATA/.discovery.log`:

```json
{
  "env": {
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
    "TAB_STATUS_DEBUG": "1"
  }
}
```

Each line records the hook, ppid, session id, cache hit or miss, picked path, and validation outcome. The next debug write removes a trace idle for seven days. Rotation keeps the last 256 KiB when the log exceeds 1 MiB. It is off by default.
