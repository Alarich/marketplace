# skill-guard configuration

All user configuration lives in one file, `<config home>/skill-guard/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`. `skill-guard paths` prints the resolved path.

Every key has a built-in default, so `{}` is a valid config (no guards loaded). Unknown top-level keys are ignored with a one-line warning. A legacy `<config home>/skill-guard/guards.json` is still read if `config.json` does not exist, with a one-line notice to fold it into `config.json` under `"guards"`. The agent reads and edits `config.json` itself: run `skill-guard init`, edit the file with the user's answers, then run `skill-guard doctor`, which prints the config path, keys changed from defaults, and any invalid guards or missing dependencies.

An optional second tier, `<project>/.claude/skill-guards.json`, uses the same format and replaces a user guard of the same name. `enforce: true` is honoured only from the user file.

## Ask at setup

`init` writes an empty `{"guards": {}}` config, which switches skill-guard on with no active guards. Ask:

- Which workflow skills or slash commands should start a guard (e.g. `/example-workflow:prepare`), and what steps must run after each (`require_after_change`, such as `{"bash": "devtools/validate"}` or `{"skill": "check-output"}`).
- Which transitions should close a phase or be flagged if run early (`block_until_required`, such as `"/example-workflow:publish"`, or `[]` for none).
- Whether any guard should hard-block turn end (`enforce: true`) instead of reminding (`enforce: false`, default).

## Keys

| Key | Type | Default | What it does and when to change it |
| --- | --- | --- | --- |
| `guards` | object, name -> guard object | `{}` | Map of guard names (`^[a-z0-9][a-z0-9-]{0,39}$`) to guard definitions. Add one entry per workflow to guard. |
| `guards.<name>.start` | non-empty string array | (required per guard) | Slash commands or skills with a leading `/` that open the phase. A model-invoked `plugin:skill` also matches `/skill`. |
| `guards.<name>.require_after_change` | array of `{"bash": "..."}` or `{"skill": "[plugin:]name"}` | (required per guard) | Steps that must be called after `start`. |
| `guards.<name>.block_until_required` | array of `/cmd` or `{"bash": "..."}` | (required per guard) | Transitions that close the phase when clean, or are named in reminders when run before required steps. Use `[]` for none. |
| `guards.<name>.enabled` | boolean | `true` | Set to `false` (or `{"enabled": false}` on its own in a project file) to disable a guard. |
| `guards.<name>.enforce` | boolean | `false` | When `true` in the user config, turns reminders into a Stop `decision: "block"`. Ignored in project-tier files. |

`init` writes `{"guards": {}}` to `config.json` and creates `<data home>/skill-guard` with mode `0700`. `--force` overwrites an existing config.

## Worked example

This example checks a sample artifact before publication. Assume the project has `devtools/validate` and a custom skill named `check-output`.

```json
{
  "guards": {
    "prepare": {
      "start": ["/example-workflow:prepare"],
      "require_after_change": [
        { "bash": "devtools/validate" },
        { "skill": "check-output" }
      ],
      "block_until_required": [
        "/example-workflow:publish"
      ],
      "enforce": false
    }
  }
}
```

## Environment

`AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` move the config and data homes. `CLAUDE_PLUGIN_DATA`, which Codex sets too, or, in Copilot CLI, `COPILOT_PLUGIN_DATA` overrides session storage when it is an absolute path ending in `skill-guard` or `skill-guard-*`. Otherwise storage uses the configured data home. `SKILL_GUARD_DEBUG=1` prints hook errors to stderr.
