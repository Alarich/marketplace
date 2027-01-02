# Full-text fallback

Choose tracked first-party Markdown or plain-text files that benefit from exact retrieval, such as a runbook with examples, tables, literal values and exceptions. Filter out paths in the project's [opt-out `.openwikiignore`](setup.md#scope-and-installation). The helper copies every byte of each selected file, so keep local and secret data out of the selection. Keep the selection and snapshot on access-controlled storage outside the checkout.

When a question-based guide omits an exact value, command example or exception, use the full copy or the authoritative document and confirm the answer against current source. Record gaps in recurring questions through the [maintenance review process](maintenance.md).

## Build and verify

Set `root="$(git rev-parse --show-toplevel)"` and `selection` to a UTF-8 file outside the checkout. Save one canonical Git-root-relative path per line. Use forward slashes and omit colons, backslashes, blank lines and comments. An explicit selection might look like this.

```text
README.md
docs/runtime.md
```

To select tracked Markdown automatically, subtract the tracked paths matched by `.openwikiignore`. Patterns are exclusions, so extracting `!/` entries cannot produce the selection. The example also excludes generated wiki pages and filters hidden paths and symlinks, which `snapshot.py` rejects. If `.openwiki.json` sets `wikiDirectory`, set `wiki_dir` to that repository-relative path.

```sh
wiki_dir="${wiki_dir:-openwiki}"
python3 - "$root" "$wiki_dir" > "$selection" <<'PY'
import subprocess
import sys
from pathlib import Path

root = Path(sys.argv[1])
wiki_dir = Path(sys.argv[2])

def tracked(*args):
    output = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", *args]
    )
    return set(output.decode("utf-8").split("\0")) - {""}

ignored = tracked("--ignored", "--exclude-from=.openwikiignore")
for name in sorted(tracked() - ignored):
    path = Path(name)
    if path.suffix != ".md" or wiki_dir in path.parents:
        continue
    if any(part.startswith(".") for part in path.parts):
        continue
    if (root / path).is_file() and not any(
        (root / part).is_symlink() for part in (path, *path.parents)
    ):
        print(name)
PY
```

Set `skill_dir` to the directory containing this skill's `SKILL.md` and `snapshot` to a new directory path under an existing private parent. Run both commands to build and verify the snapshot.

```sh
python3 "$skill_dir/scripts/snapshot.py" build "$root" "$selection" "$snapshot" &&
    python3 "$skill_dir/scripts/snapshot.py" verify "$root" "$selection" "$snapshot"
```

Use a stable checkout while building and verifying. Record the source commit and dirty state alongside the selection. The helper compares the exact file set, exact bytes and recreated index with current sources. Verification detects source drift as well as truncation, changed line endings, missing or additional files, and edited ranges. Keep the source revision available to reproduce older snapshots. A build requires a new directory, so refresh at a new path and switch readers only after verification.

## Read exact details

Search only under `$snapshot/files` with `rg -n` or the host's scoped text search. Use `index.json` to find the original path, complete heading path, and exact ranges. In a document entry, `size` and `sha256` cover the entire raw file. Each section has one-based inclusive `lines` and zero-based half-open `bytes` into that raw file. Sections are ordered and contiguous. Slice the bytes at those offsets or read the inclusive lines. Use source path plus range for citations and to distinguish duplicate headings.

The splitter indexes top-level ATX Markdown headings of levels 1–6, tracking their parents and ignoring heading-like lines inside top-level backtick or tilde fences. Preambles and documents without matching headings have an empty heading path. Empty files have no sections. Other Markdown constructs remain in the copied text. The helper preserves every byte, including tables, fence contents, UTF-8 characters, LF or CRLF and final lines without a newline. Hidden paths and symlinks are rejected. The index has no section size cap, so use scoped hits or bounded line reads for very large sections. The snapshot is searchable with ordinary file tools and stays separate from OpenWiki's generated guides and Claims.
