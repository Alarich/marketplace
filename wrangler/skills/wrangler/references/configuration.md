# wrangler configuration

`wrangler` works with no config file. When you want to change its one setting persistently, put it in `<config home>/wrangler/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`.

Every key has a built-in default, so `{}` (or no file at all) is valid. Unknown keys are ignored with a one-line warning on stderr. The agent reads and edits this file itself when asked.

## Ask at setup

No setup is required. If the user asks to configure `wrangler`, ask only:

- Whether to keep the mode-gated rules (no pipes/chains, no `$()` in `git commit`, no `bash -c`) enforced in `auto` mode (`enforce_in_auto: true`, default `false`). `bypassPermissions` always bypasses mode-gated rules; `eval` and the commit-message linter are always on.

## Keys

| Key | Type | Default | What it does and when to change it |
| --- | --- | --- | --- |
| `enforce_in_auto` | boolean | `false` | When `true`, keeps the mode-gated rules (1, 2, 3a) enforced in `auto` permission mode. A nonempty `WRANGLER_ENFORCE_IN_AUTO` overrides this setting. |

## Worked example

Keep the mode-gated rules on in `auto` mode:

```json
{
  "enforce_in_auto": true
}
```

## Environment

`WRANGLER_ENFORCE_IN_AUTO` (`1` to enforce, any other non-empty value such as `0` to relax) overrides `enforce_in_auto` in `config.json`. An absolute config home takes precedence. A leading `~/` expands to the home directory, and relative paths are ignored.
