# Output template

Concise action report, emitted once at the end of the run:

```markdown
## Review Summary

Reviewed N files against `<branch>` (<N> commits + uncommitted). [Standard review]
Reviewers: architect, qa, simplifier, ux (analyst skipped — no requirements).
Validation: `devtools/validate` passed after fixes.
```

Then only sections that apply:

```markdown
## Fixed (N items)

| # | Area | What was wrong | What was done |
|---|------|---------------|---------------|
| 1 | path/file.go:45 | [rock] Missing null check | Added nil guard matching line 32 |
| 2 | path/file_test.go | [rock] No test for error path | Added TestFoo_ReturnsErrorOnNil |
| 3 | path/util.go:12 | [dust] Unused import | Removed |

## Needs Your Decision (N items)

### 1. path/handler.go:78 — [boulder] (architect)

[code snippet + explanation + options A/B/C]

### 2. [existing code] path/other.go:120 — [pebble] (compat)

Not part of your changes. Reviewer flagged stale error message after your refactor. Update? [y/N]

## Clean Areas

- Positive observation (only if genuinely noteworthy)
```

With no user present, title the escalation section `## Unresolved (N items)`, drop the `[y/N]` prompts, and say for each item that it was not fixed and why.

Notes:

- **"Fixed"** includes ALL severity levels — severity tag is context, not a filter.
- **"Needs Your Decision"** batches everything requiring human judgment, presented once after all auto-fixes.
- The **Validation** line names the `devtools/` command that ran and its final result, or says the project has no validator under `devtools/`. Pre-existing failures the review did not cause are listed, not hidden.
- No "Low / Info" section — everything is either fixed or escalated. No passive reporting.
- No verdict line — reporting what was done, not approving/rejecting.

## Presenting spec drift

If detected:

> **Spec drift detected** — these aspects changed from your original request during review:
> (table: What changed | Direction | Impact)
> Not necessarily problems — flagged for your awareness.

If none: `No spec drift detected.`
