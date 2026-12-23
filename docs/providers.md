# Providers

Providers keep integrations optional and replace hardcoded private assumptions.

Provider categories:

- usage providers/readers
- archive sources
- archive sinks
- issue/worklog providers
- classifier rule providers
- GitLab command providers

Loading rules:

1. Built-in providers are registered first.
2. Disabled providers are ignored.
3. Optional unavailable providers emit a warning and are skipped.
4. Explicitly requested unavailable providers fail with a targeted error naming the provider.
5. Public examples use generic names only.

Optional hosts, tools and harnesses are partial by design. An SSH host may be offline, a host may lack a harness, a reader may have no rows, or an issue or cost provider may be unavailable. Those warnings are informational for normal reports. Tools continue from the local data they can read and frame the warning only as a possible undercount or coverage caveat. Explicitly required providers, invalid config, unreadable local state, and safety-cap aborts remain hard failures.

So:

- a free-text `topic-time` report works without an issue tracker;
- local archive sync continues when optional hosts or sinks are unavailable;
- usage and analyzer reports render from the available local database and index rows;
- `gitlab-report` validation runs against a fake provider without network access.

`gitlab-report` and `github-report` report on one user on one host: the signed-in `glab`/`gh` user, or `--user LOGIN`. Cached reports still render when the provider binary is temporarily unavailable.
