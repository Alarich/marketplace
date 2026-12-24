# aiusage changelog

## 0.2.0

- Counts the model calls that a workflow runner writes to its own usage log, shows them per workflow with `report --by-workflow`, counts the cache writes that OpenAI charges for in Codex usage, reads the logs that Codex compresses, rebuilds missing history from the session archive without counting anything twice, and no longer counts Copilot cache writes twice.

## 0.1.0

- Runs locally without setup, preserves growing Codex totals despite gaps, counts a growing shared store once, keeps stored requests when a transcript is shortened, recognizes Copilot rates, and reports pricing and collection gaps separately.
