# mission-keeper evals

`evals/cases/<name>/` holds synthetic cases. Each case has:

- `session.json`: a session log as a JSON list of entries, in the same shape as Claude Code's `.jsonl` log lines. The repo keeps `.jsonl` files only under `tests/fixtures/`, and the eval writes each list out as `.jsonl` before it runs.
- `expect.json`: the acceptable verdicts and a few words the answer should touch.

Most cases are short and fit the budget whole. `on-long-migration-on-plan` is a long session that follows its plan, so an extract must not raise a false alarm.

`mission-keeper eval [--cases DIR] [--repeat N] [--only NAME,...] [--max-false-alarms N] [--max-misses N]` runs every case through the same prompt, checker and proof check as the hook, using your config. It prints a table with case, expected, got, pass, evidence words found and seconds. Then it prints the totals:

- false alarms: cases that expect only `ON TRACK` but got another class;
- misses: cases that do not accept `ON TRACK` but got it;
- errors from failed checks or missing or unrecognized verdicts;
- class accuracy;
- mean seconds per check;
- the mean checker prompt in characters and the model calls made.

It exits 1 when false alarms or misses exceed the flags (0 and 1 by default) or when any check failed. Runs go to `evals/<time>-<suffix>/` in the data folder with `results.json`, and only the newest five are kept.

The eval calls the real models, so it is not part of `devtools/validate`. The runner itself is tested there with a fake checker. `claude plugin eval` does not fit. It scores Claude's behaviour with the plugin loaded, whereas the thing under test here is an external model's judgement of a fixed log.
