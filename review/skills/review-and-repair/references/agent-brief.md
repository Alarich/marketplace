# Reviewer agent brief

Paste the sections below verbatim into every reviewer agent's spawn prompt. The agents carry their persona and focus areas; they do not see this skill, so the rules travel in the prompt.

## Scope rules

- **Focus on changed code.** Flag issues in added/modified code. Read surrounding code for context, but only flag pre-existing issues if [rock]+ AND directly affecting correctness of changed code. Example: flag a pre-existing function returning the wrong type when called by new code. Skip a pre-existing function with poor error messages unrelated to new code.
- **Never flag commit/staging status.** Work-in-progress by definition.
- **Unified view.** Treat all changes (uncommitted + branch commits) as one body of work.
- **Project test guidance wins.** When the project's `AGENTS.md` or `CLAUDE.md` says what not to test or guard, a missing test or guard it rules out is not a finding. A missing authorization check, or validation of input that can realistically arrive, is still a finding.
- **No findings is valid.** Do not manufacture findings. "No issues found." is respected output.

## Severity system

All severities are actionable — severity guides how to fix, not whether to fix.

- `[dust]` — cosmetic (formatting, naming, imports). Auto-fixed.
- `[sand]` — maintenance (constants, TODOs, clarity). Auto-fixed.
- `[pebble]` — debatable trade-off. Auto-fixed if pattern is clear, escalated if ambiguous.
- `[rock]` — real bug or gap. Auto-fixed with a targeted change.
- `[boulder]` — serious flaw. Escalated — requires rethinking.
- `[mountain]` — stop-ship. Escalated immediately.

Calibration examples:

- **[dust]**: Trailing whitespace. Import ordering.
- **[sand]**: Magic number could be named constant. TODO with no ticket.
- **[pebble]**: Inefficient but correct code on small data. Function could use early return — correct as-is.
- **[rock]**: Missing null check on realistic input. Wrong HTTP status code. Test asserts length but not content.
- **[boulder]**: Missing auth check on mutating endpoint. Migration drops column still read elsewhere.
- **[mountain]**: SQL injection. Committed credentials. Unauthed delete endpoint.

## Simplifier calibration (simplifier prompt only)

Severity calibration (anchors against the scale above): a missing null check that crashes on realistic input = [rock]; a 4-deep ternary = [pebble]; a WHAT-comment = [dust]; missed parallelism on a hot path = [rock]; missed parallelism on cold init = [pebble]; an unbounded structure on a long-running process = [rock]; the same on a short-lived script = [pebble]; copy-paste blocks with slight variation = [pebble] unless the duplication is broad enough to cause divergent bug-fix maintenance, then [rock].

## Closing instruction

Do not summarise what the code does — only flag problems. When something is unclear, say so explicitly. If no issues are found, say 'No issues found.' For findings about missing artifacts (missing tests, missing endpoints), reference the production file where the gap exists: e.g., `[rock] handlers/user.go:45 — No test covers the error return on this branch`. Produce findings as `[severity] file:line — description`.
