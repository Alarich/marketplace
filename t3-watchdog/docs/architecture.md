# t3-watchdog architecture

## T3-context-only gating

`t3-watchdog` is designed to be undetectable outside T3 Code:

1. **`t3_watchdog/context.py`** inspects only the presence of five non-secret environment variable names: `T3CODE_THREAD_ID`, `T3_ACP_MCP_ENDPOINT`, `T3_ACP_MCP_NODE`, `T3CODE_DESKTOP_HOST_SCOPE`, and `T3CODE_LISTENER_OWNER`. It never reads or logs `T3_ACP_MCP_AUTHORIZATION`.
2. **`hooks/t3-context-check`** runs on `SessionStart` (`matcher: "startup"`). If none of those variables are set, it exits `0` immediately with no stdout, no stderr, and no disk reads. Inside T3 Code, it remains silent unless `<data home>/t3-watchdog/watchdog-state.json` exists and `last_sweep.at` is stale beyond its recorded grace window.
3. **`skills/t3-watchdog/SKILL.md`** opens with a T3 context gate requiring `t3-watchdog detect` before acting.
4. **`--require-t3`** (or `require_t3_context: true`) enforces hard failure on `scan`, `dispatch`, `run`, and `doctor` outside T3 Code.

## Tripwire rules

| Rule | Severity | Default trigger | Routing |
| --- | --- | --- | --- |
| `runaway_turn` | `hard` | Active run >= `45m` with no commit/PR update | Driver (`interrupt_allowed` only if top-level and `allow_hard_interrupt: true`) |
| `repeat_failure_loop` | `hard` | >= `3` consecutive failed runs or identical failure signatures | Driver (`interrupt_allowed` only if top-level and `allow_hard_interrupt: true`) |
| `spinning_wheels` | `soft` | >= `75m` active or >= `120` new items without commit/PR progress | Driver (`queue_only`) |
| `queue_or_cancel_pileup` | `soft` | >= `3` queued turns or >= `3` failed/cancelled/interrupted runs in `60m` | Driver (`queue_only`) |
| `repo_collision` | `soft` | >= `2` active mutating threads on one canonical repo with `CONFLICTING` or `behindBy >= 5` | Driver (`queue_only`) |
| `host_pressure` | `soft` | Severe pressure signal or local available RAM < `min_free_ram_gib` (`4.0 GiB`) | `notifier_command` directly (never wakes a Driver) |
| `goal_drift_checkpoint` | `soft` | >= `180m` active work without milestone/PR merge or recent goal check | Driver (`queue_only`) |
| `interrupted_followup_missing` | `soft` | Runner observed `interrupted`/`cancelled` within `60m` of an `interrupt_allowed` packet with no follow-up | Driver (`queue_only`) |

Healthy long-running serial threads that keep producing commits, PR updates, or merges do not trigger operational stall rules solely due to age.

## Anti-recursion and delegated subagents

- Recorded `driver_thread_id` values and any thread titled `[Watchdog Driver]` are excluded from tripwires.
- Settled, archived, deleted, snoozed, and (by default) dedicated PR-review threads are excluded.
- Orphan/internal subagents with no open standalone `parent_thread_id` are excluded.
- Open delegated child threads with a known open `parent_thread_id` are evaluated and routed to `target_thread_id = parent_thread_id` with `authorization: "queue_only"`.

## Lazy Driver lifecycle and reconciliation

- At most one read-only Driver thread is created per canonical project via `t3 thread start --local` (no extra git worktree) on the first runner- or repo-scoped tripwire for that project.
- Subsequent incidents and sibling threads reuse that Driver via `t3 thread send`.
- Before launching or waking, cached `t3 usage limits` selects primary or fallback `(provider, model)` based on `min_quota_remaining_pct`. When an existing Driver needs a provider switch, busy Drivers defer to the next sweep; idle Drivers run `t3 thread configure` before `t3 thread send`.
- Timed-out launches write `pending_launch` first and reconcile via `t3 thread list`. Timed-out wakes embed `WATCHDOG-INCIDENT: <incident_id>` and reconcile via `t3 thread show --messages 20`, failing closed and notifying after `unsure_escalation_minutes` if unverifiable.

## Prompt-injection framing and safety

- Every untrusted field (titles, goal excerpts, branch/PR text, error excerpts) is truncated to `packet_field_chars` and enclosed in a backtick fence strictly longer than any contiguous backtick run inside the text (minimum 3).
- Standing Driver instructions restrict Drivers to read-only inspection, require `t3_thread_read` before acting, default to `mode: "queue"`, forbid interrupting delegated subagents, and require retrying a failed post-interrupt send once with the same `clientRequestId`.
- Notifications mark `escalation_state`, `pressure_notify_state`, `cap_notified`, and `quota_notified_at` as delivered only after `notifier_command` exits `0` with JSON `{"status": "ok"}`. Failures retry after `escalation_retry_minutes`.

## Scheduling and rollback

1. **Dry run:** `t3-watchdog run --dry-run --json` verifies local and SSH telemetry with zero writes.
2. **Queue-only soak (24–48h):** Schedule `t3-watchdog run --json` every 5 minutes (via systemd user timer, cron, or a workflow runner) with `allow_hard_interrupt: false`.
3. **Optional health timer:** Run `t3-watchdog watchdog --notify` every 15 minutes to catch a stopped scheduler.
4. **Hard interrupts:** Flip `allow_hard_interrupt: true` only after a clean soak.
5. **Rollback:** Disable any health timer first (`systemctl --user disable --now <timer>`) and clear the runtime warning marker before stopping the 5-minute sweep schedule.

## Privacy guarantees

- No raw prompts, credentials, or tokens are written to tracked files, logs, or notifications.
- `watchdog-state.json` is stored under mode `0700` directory / `0600` file permissions outside the repository.
- Non-secret T3 environment variable names are checked only for presence; `T3_ACP_MCP_AUTHORIZATION` is never read.
