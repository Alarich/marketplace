---
name: optimize-ci
description: Diagnose slow devtools commands, test suites and GitHub Actions workflows. Use to explain regressions, find duplicate work, or reduce check latency and runner cost while preserving what the checks catch.
---

# Optimize checks

Start with the repository's development manual and the user's target. Time to first failure, time until a pull request can merge, local feedback, runner minutes and billed cost can favor different changes. For diagnosis or a dry run, use saved evidence or isolated scratch runs and leave the project untouched.

## Follow one run end to end

Trace each relevant entry point (local command, hook, push, pull request) through filters, cancellation, matrix expansion, job dependencies, reusable workflows and actions. Resolve aliases and wrappers to the executable and arguments they actually launch. Follow scripts and subprocesses to the individual test IDs and parameters actually run. Record who selects them and how failures reach the required status. Include retries and post-job actions.

Build a timeline from queued, started and finished times. Trace the critical path backwards from the event the user cares about, such as the first visible failure, local result or merge readiness. Account for runner and worker availability, locks and gaps between steps. Count overlapping time once for elapsed time. A job that fails after 30 seconds instead of 60 can halve the wait for feedback even if a parallel job still takes 90 seconds.

## Measure where the time goes

- Retrieve logs for the relevant run ID and attempt number before considering a rerun. Save the raw run logs, timings, exit statuses, test results and coverage privately before another run overwrites them. Record revision, command, inputs, tool versions, runner, concurrency, load and cache hits. Compare equivalent saved runs. Separate clean setup and cold caches from warm reruns, and say which layers were actually cold.
- Measure elapsed time and user plus system CPU seconds including children. Divide CPU seconds by elapsed seconds for average cores used. Avoid double counting parent totals and children. Compare with effective capacity. On Linux follow the process's cgroup up through its ancestors for CPU quota/period and throttling deltas, and check affinity and effective cpuset. Check nested worker counts and competing load before adding parallelism.
- Split slow steps into collection, shared setup, per-test fixtures and assertions, teardown and reporting. Charge shared setup once. Match per-test durations to the outer clock. Trace unexplained gaps through process startup, service readiness, polling, retries, timeouts, child shutdown and artifact transfers. Use I/O counters, pressure and wait traces to distinguish storage, network and synchronization delays. Low CPU alone cannot identify the cause.

## Choose a change

Pair comparable runs over the same workload and time horizon. For latency, count gross wait removed before the chosen event, even when reordering leaves total work unchanged. For runner usage, count gross runner minutes saved. For billed cost, use actual charges or apply the relevant rates and billing rules per job. Divide gross savings by all added costs in matching units across affected work, including downstream slowdowns. Exclude agent work. Compute wall and CPU ratios separately and report resource tradeoffs. A net CPU saving divided by the cost of setting a flag misses the work that flag triggers.

Report both amounts and require a ratio above 1× for the chosen metric. For positive savings with verified zero added cost, state that explicitly. If the amounts cannot be separated, show the target and whole-run measurements before and after, mark the ratio unknown and leave the option unproven.

Rank qualifying changes by net savings in the chosen metric. Prefer the simplest readable change that beats run-to-run noise. Check whether moving work shifts the bottleneck to another job or slows a common standalone run.

Before combining runs, compare inputs, environments, assertions, failure behavior and outputs. A source tree and an installed package can run the same tests against different code. Share work only where contracts match. Keep each check independently runnable from a clean state, with isolated writable files, ports and fixtures. Exercise cache misses and invalidation as well as hits.

## Prove the result

Use clean, pinned checkouts and the same comparison base so concurrent edits cannot change test selection or coverage. Alternate baseline and candidate runs on fixed inputs with only the proposed change varied. Compare medians and spread within each cache and load condition. Verify the affected check alone, its normal callers and the full gate. Compare collected and executed IDs, skips and reasons, expected failures, coverage denominators and missed lines, required statuses and artifacts. Investigate every loss even if the percentage rises.

In disposable copies, run a clean control and introduce a known fault for each affected contract. Confirm both versions fail for the intended reason and propagate failure to the outer gate. Preserve existing negative controls. Remove the fault and verify a clean rerun, including after a failed run reused state.

Report the measured difference, evidence paths, remaining bottleneck and any untested conditions. Label estimates separately and explain what would confirm them.
