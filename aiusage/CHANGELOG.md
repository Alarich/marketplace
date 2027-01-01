# aiusage changelog

## 0.4.1

- Restores Python 3.9+ compatibility, including trailing `Z` timestamps in sync markers.

## 0.4.0

- Preview historical usage changes on a standalone backup with cached prices before reingesting.

## 0.3.0

- Report and trend can read a standalone usage snapshot without migrating it, collecting usage or writing logs.

## 0.2.2

- Requires Python 3.12 or newer.

## 0.2.1

- Counts Codex cache writes the same way whatever dates are synced, charges cache reads at the input rate instead of nothing when a model has no rate for them, and shows a new week in `trend` as soon as it has usage in UTC; `sync --reingest` corrects days that are already stored.

## 0.2.0

- Counts the model calls that a workflow runner writes to its own usage log, shows them per workflow with `report --by-workflow`, counts the cache writes that OpenAI charges for in Codex usage, reads the logs that Codex compresses, rebuilds missing history from the session archive without counting anything twice, and no longer counts Copilot cache writes twice.

## 0.1.0

- Runs locally without setup, preserves growing Codex totals despite gaps, counts a growing shared store once, keeps stored requests when a transcript is shortened, recognizes Copilot rates, and reports pricing and collection gaps separately.
