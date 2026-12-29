# Privacy boundary

Public files contain code, synthetic fixtures, example config, and documentation only.

Real config and runtime state live outside the repo, in the config and data homes (`~/.config/ai-dev-tools/` and `~/.local/share/ai-dev-tools/` by default, see `docs/private-overlay.md`). Tools refuse command-line output, database and archive paths, plus the `paths` values in GitHub Report configs and session-archive's `sinks[].path`, that resolve inside the repo checkout. topic-time only reads the archive, so it does not check. Other config values are not checked. The config file lives outside the repo, so pointing them into it is a deliberate choice.

Keep real Skill Guard rules in the user config home. The marketplace ignores and rejects project overrides in `.claude/skill-guards.json` and legacy `skill-guard/guards.json` files. Public examples use synthetic workflows.

Drive Backup uploads the files its config lists to the user's Google Drive. Anyone who can open that Drive folder can read the ordinary backup, so keys and sign-ins belong under `private`, which is encrypted. The backup password never leaves the machine. Optional `private.sqlite` exports stay in a temporary owner-only directory under Drive Backup data and the encrypted snapshot. Keep the databases, their aliases and the data directory out of readable recovery material.

Keep OpenSpec working files local. The public audit rejects everything under `openspec/` except `openspec/config.yaml`, even if force-added.

Keep these private:

- real hostnames and SSH aliases
- person names
- private product, project, system, customer, or company names
- ticket prefixes and issue keys from private work
- SQLite databases and generated reports
- raw session archives (`.jsonl`, `.jsonl.gz`, `.size`)
- credentials and tokens
- organization-specific classification rules

The public audit also rejects tracked paths with a folder named `data`, `private`, `logs`, `state`, `report`, `reports`, `secrets`, or `.cache` (a `logs` folder is allowed only under `tests/fixtures/` or `tests/<plugin folder>/fixtures/`, where synthetic `.jsonl` fixtures are allowed too).

The public audit and Gitleaks scan both the public working tree and the raw Git index. Cleaning or deleting a working file leaves its staged bytes in scope. Invalid gzip files fail the audit, and so do files it cannot read. Pre-commit runs the staged scanners against the checkout and index before validating the staged snapshot. Pre-push validates each distinct outgoing commit tip in a temporary local clone, including tips outside the current branch. It also scans the messages of outgoing commits and annotated tags. For tags pointing to a tree or blob, pre-push scans the raw contents for private data without running tagged scripts.

On any clone the audit's built-in rules reject secret-looking values, real-looking home folders (`/home/<name>/`, `/Users/<name>/`; synthetic names such as `user`, `example` and one-letter names pass) and email addresses (`noreply`, `git@` remotes and `example.com`/`.org`/`.net`, `.invalid`, `.test` domains pass). The owner adds forbidden names in the gitignored `.private/public-audit-forbidden.json` (see `docs/private-overlay.md`); without it the audit prints a one-line note and runs the built-in rules only.

Run `devtools/validate.d/10-public-audit` before publishing.

The optional `devtools/pi-pii-review` sends staged text to the configured Pi model. Its prompt allows the public GitHub handle `alarich` for marketplace ownership, authorship and license attribution, along with the official profile and `alarich/marketplace` installation links. Private account details, email addresses, local paths and credentials remain in scope even when they contain that handle.

The Pi prompt in `devtools/pi-pii-review` also allows the two published studies cited by topic-time, the public Anthropic no-reply and GitHub SSH addresses, and synthetic addresses on reserved example domains. Each exception covers only the matching reference. Pi still checks the surrounding text and the rest of each fixture.

A passing review requires `PII_REVIEW: PASS` on the first line of Pi's standard output. The review blocks the commit if Pi fails, exceeds 120 seconds, or returns no valid verdict. It prints only staged paths and fixed categories, never Pi's own words, because they may quote private text.
