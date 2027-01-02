# t3-watchdog configuration

All configuration lives in one file, `<config home>/t3-watchdog/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`. `t3-watchdog paths` prints resolved locations.

Without a default config file, `t3-watchdog` runs from built-in local-only defaults and leaves the config path untouched. Include only the keys you want to override. Unknown keys emit a one-line warning without failing. Run `t3-watchdog init` to create the file from defaults, edit it with the user's choices, then run `t3-watchdog doctor`.

## Ask at setup

The defaults monitor only the local T3 Code instance in queue-only mode (`allow_hard_interrupt: false`) with no external notifier. When customizing setup, ask:

- Whether to monitor additional Linux hosts over non-interactive SSH (`peers`).
- Which primary and fallback Driver provider/model pairs to use (`driver`).
- Whether to configure a local owner-notification command (`notifier_command`).
- Whether to keep `allow_hard_interrupt` set to `false` during a shadow soak before enabling interrupts.

## Keys

| Key | Type | Default | Effect |
| --- | --- | --- | --- |
| `t3_home` | string | `"~/.t3"` | Local T3 Code home directory holding `userdata/statev2.sqlite`. |
| `t3_bin` | string or null | `null` | Optional path to the `t3` CLI binary. When `null`, searches `PATH` and `~/.t3/wsl-runtime/current/t3`. |
| `fallback_project` | string or null | `null` | Local project path on this machine used when a remote-only repository has no local checkout. |
| `require_t3_context` | boolean | `false` | When `true`, `scan`, `dispatch`, `run`, and `doctor` exit non-zero outside T3 Code context. |
| `include_review_threads` | boolean | `false` | Include dedicated PR review threads in tripwire evaluation. |
| `allow_hard_interrupt` | boolean | `false` | Authorize `t3_thread_interrupt` on verified top-level `runaway_turn` and `repeat_failure_loop` incidents. |
| `runaway_turn_minutes` | integer >= 1 | `45` | Active run duration without commit/PR updates before `runaway_turn` fires. |
| `spinning_wheels_minutes` | integer >= 1 | `75` | Active minutes without commit/PR progress before `spinning_wheels` fires. |
| `spinning_wheels_items` | integer >= 1 | `120` | New thread items without commit/PR progress before `spinning_wheels` fires. |
| `queue_pileup_count` | integer >= 1 | `3` | Queued turns before `queue_or_cancel_pileup` fires. |
| `cancel_pileup_count` | integer >= 1 | `3` | Failed, cancelled, or interrupted runs in `cancel_window_minutes`. |
| `cancel_window_minutes` | integer >= 1 | `60` | Rolling window in minutes for `cancel_pileup_count`. |
| `repeat_failure_count` | integer >= 2 | `3` | Consecutive failed runs or repeating failure signatures for `repeat_failure_loop`. |
| `behind_by_threshold` | integer >= 1 | `5` | PR `behindBy` threshold for `repo_collision` with sibling mutating threads. |
| `min_free_ram_gib` | number > 0 | `4.0` | Local available RAM floor before `host_pressure` alerts directly. |
| `goal_drift_minutes` | integer >= 1 | `180` | Active minutes without milestone/PR merge or goal check before `goal_drift_checkpoint`. |
| `cooldown_minutes` | integer >= 1 | `30` | Cooldown window for operational rules and `host_pressure`. |
| `goal_drift_cooldown_minutes` | integer >= 1 | `180` | Cooldown window for `goal_drift_checkpoint`. |
| `escalation_retry_minutes` | integer >= 1 | `10` | Retry backoff for failed `notifier_command` deliveries. |
| `unsure_escalation_minutes` | integer >= 1 | `30` | Age before an unverifiable pending launch or wake triggers a notice. |
| `max_driver_attempts` | integer >= 1 | `2` | Failed Driver attempts before escalating the episode to the notifier. |
| `max_drivers_per_sweep` | integer >= 1 | `3` | Maximum Driver launches/wakes per sweep (hard runaways first). |
| `max_wakes_per_day` | integer >= 1 | `30` | Maximum Driver launches/wakes per local calendar day. |
| `packet_field_chars` | integer >= 100 | `2500` | Maximum characters retained per untrusted field in Tripwire Packets. |
| `ssh_timeout_s` | integer >= 1 | `15` | Timeout in seconds per SSH peer snapshot. |
| `watchdog_grace_minutes` | integer >= 5 | `20` | Maximum sweep checkpoint age before `watchdog` reports stale. |
| `driver.primary_provider` | string | `"default"` | Primary T3 provider instance ID for Driver threads. |
| `driver.primary_model` | string | `"default"` | Primary model slug for Driver threads. |
| `driver.primary_options` | array of string | `[]` | Extra `--option key=value` flags passed to primary Driver launches/configures. |
| `driver.fallback_provider` | string | `"fallback"` | Fallback T3 provider instance ID when primary quota is low. |
| `driver.fallback_model` | string | `"default"` | Fallback model slug when primary quota is low. |
| `driver.fallback_options` | array of string | `[]` | Extra `--option key=value` flags passed to fallback Driver launches/configures. |
| `driver.min_quota_remaining_pct` | number >= 0 | `5.0` | Minimum remaining quota percent required before using a provider. |
| `peers` | array of object | `[]` | Optional Linux SSH peers: `{name, environment_id, ssh_host, t3_home}`. |
| `projects` | object | `{}` | Optional canonical repository slug (`owner/repo`) to local path overrides. |
| `capacity_command` | array of string or null | `null` | Optional argv command printing capacity JSON (`{"nodes": [...]}`). Defaults to local stdlib RAM check. |
| `notifier_command` | array of string or null | `null` | Optional argv command receiving notification JSON on stdin and returning `{"status": "ok"}`. |
| `logging.enabled` | boolean | `false` | Append opt-in diagnostic lines to `<data home>/t3-watchdog/logs/watchdog.log`. |
| `logging.path` | string or null | `null` | Override directory for `watchdog.log`. |

## Worked example

Synthetic configuration monitoring this machine plus one Linux peer:

```json
{
  "t3_home": "~/.t3",
  "fallback_project": "/home/user/code/example-watchdog",
  "require_t3_context": false,
  "include_review_threads": false,
  "allow_hard_interrupt": false,
  "runaway_turn_minutes": 45,
  "spinning_wheels_minutes": 75,
  "spinning_wheels_items": 120,
  "queue_pileup_count": 3,
  "cancel_pileup_count": 3,
  "cancel_window_minutes": 60,
  "repeat_failure_count": 3,
  "behind_by_threshold": 5,
  "min_free_ram_gib": 4.0,
  "goal_drift_minutes": 180,
  "cooldown_minutes": 30,
  "goal_drift_cooldown_minutes": 180,
  "escalation_retry_minutes": 10,
  "unsure_escalation_minutes": 30,
  "max_driver_attempts": 2,
  "max_drivers_per_sweep": 3,
  "max_wakes_per_day": 30,
  "packet_field_chars": 2500,
  "ssh_timeout_s": 15,
  "watchdog_grace_minutes": 20,
  "driver": {
    "primary_provider": "primary-provider",
    "primary_model": "primary-model",
    "primary_options": [],
    "fallback_provider": "fallback-provider",
    "fallback_model": "fallback-model",
    "fallback_options": [],
    "min_quota_remaining_pct": 5.0
  },
  "peers": [
    {
      "name": "worker-1",
      "environment_id": "00000000-0000-0000-0000-000000000001",
      "ssh_host": "worker-1",
      "t3_home": "~/.t3"
    }
  ],
  "projects": {
    "example/service": "/home/user/code/service"
  },
  "capacity_command": null,
  "notifier_command": null,
  "logging": {
    "enabled": false,
    "path": null
  }
}
```
