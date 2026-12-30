# Full-text fallback

Confirm [source scope and model access](setup.md#scope-and-installation) before reading any document. Choose approved Markdown or plain-text files that benefit from exact retrieval, such as a runbook with examples, tables, literal values and exceptions. The helper processes every byte of each selected file. It does not scan for secrets or apply `.openwikiignore`. If access to the entire document is uncertain, leave it out and record the gap. Keep the selection and snapshot on access-controlled storage outside the checkout. A copied document has the same sensitivity as its source.

When a question-based guide omits an exact value, command example or exception, use the full copy or the authoritative document and confirm the answer against current source. Record gaps in recurring questions through the [maintenance review process](maintenance.md).

## Build and verify

Save one canonical Git-root-relative path per line in a UTF-8 selection file. Use forward slashes. Omit colons, backslashes, blank lines and comments. For example, a project might select these two documents.

```text
README.md
docs/runtime.md
```

With `skill_dir` pointing to the directory containing this skill's `SKILL.md`, `selection` to the approved list, and `snapshot` to a new directory path under an existing private parent:

```sh
root="$(git rev-parse --show-toplevel)"
python3 "$skill_dir/scripts/snapshot.py" build "$root" "$selection" "$snapshot"
python3 "$skill_dir/scripts/snapshot.py" verify "$root" "$selection" "$snapshot"
```

Use a stable checkout while building and verifying. Record the source commit and dirty state alongside the selection. The helper compares the exact file set, exact bytes and recreated index with current sources. Verification detects source drift as well as truncation, changed line endings, missing or additional files, and edited ranges. Keep the source revision available to reproduce older snapshots. A build requires a new directory, so refresh at a new path and switch readers only after verification.

## Read exact details

Search only under `$snapshot/files` with `rg -n` or the host's scoped text search. Use `index.json` to find the original path, complete heading path, and exact ranges. In a document entry, `size` and `sha256` cover the entire raw file. Each section has one-based inclusive `lines` and zero-based half-open `bytes` into that raw file. Sections are ordered and contiguous. Slice the bytes at those offsets or read the inclusive lines. Use source path plus range for citations and to distinguish duplicate headings.

The splitter indexes top-level ATX Markdown headings of levels 1–6, tracking their parents and ignoring heading-like lines inside top-level backtick or tilde fences. Preambles and documents without matching headings have an empty heading path. Empty files have no sections. Other Markdown constructs remain in the copied text. The helper preserves every byte, including tables, fence contents, UTF-8 characters, LF or CRLF and final lines without a newline. Hidden paths and symlinks are rejected. The index has no section size cap, so use scoped hits or bounded line reads for very large sections. The snapshot is searchable with ordinary file tools and stays separate from OpenWiki's generated guides and Claims.
