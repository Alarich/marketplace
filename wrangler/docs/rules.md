# wrangler rules in detail

## Rules enforced

1. **No pipes, chains, semicolons, or newline-separated commands.** One command per Bash call, spaced or not (`ls|grep`, `a&&b`, `a;b`, `a & b`). The check is quote-aware: operators inside `"…"` or `'…'`, or backslash-escaped (`find … \;`), are allowed, and quoted strings may span lines. A trailing `| head` or `| tail` is allowed. Bash clobber redirection (`>|`) is allowed, and so are redirections that use `&` (`2>&1`, `&>file`) and a single `&` at the end of the line. Rule 1 does not parse comments, so `ls # a | b` still denies. Heredoc detection treats an unquoted `#` starting a word as a comment. Heredoc bodies are data: only the body lines are skipped, so the rest of the `<<` line and any command after the terminator line are checked. A quoted `"<<"` or a `<<<` here-string opens nothing. *Mode-gated*: bypassed when `permission_mode` is `auto` or `bypassPermissions`.
2. **No active command substitutions in `git commit`**. Literal `$()` and backticks inside single quotes pass. Use `git commit -F- <<'EOF'` for multi-line messages. *Mode-gated*.
3. (a) **No shell-by-name interpreters with `-c`** (`bash -c`, `sh -c`, `dash -c`, `ash -c`, `zsh -c`, `ksh -c`, `mksh -c`, `yash -c`). Script arguments such as `bash build.sh -c` are allowed. *Mode-gated*. (b) **No `eval`**. *Always-on*.
4. **No review-process wording in commit messages.** The hook checks explicit `git commit` message options, regular message files and heredocs fed to `git commit -F-`. A commit message outlives the review that prompted it, so wording about the process tells a later reader nothing about what changed. Each entry is a POSIX ERE matched case-insensitively and checks whole words within one line. For example, `per reviewer` is allowed. The first match names the label in the deny reason:
   - `address review` (`address`, `addresses`, `addressed`, `addressing`, optional `the`, `review` or `reviews`)
   - `address comments` (also `address review comments`)
   - `address <bot>` (`address copilot`, `address the bot`)
   - `per review`, `apply review`, `respond to review`, `cleanup after review`
   - `review round N`: `round <number>` together with the word `review` or `feedback` anywhere in the message

   Ordinary messages that mention review or comments pass, for example `Fix comments in parser`, `Add review feedback form` or `Link PR #45`. *Always-on regardless of mode*.

   The scan covers `-m`/`--message`/`-am` text, the body of a heredoc opened on the `git commit` line (`-F-`, `-F /dev/stdin` or `-m "$(cat <<EOF`), and the contents of a `-F <path>` / `--file <path>` regular file (first 1 MiB). A heredoc is skipped when a later redirection plainly replaces it as stdin, and scanned when that is in doubt. Relative paths start from the working directory in the hook payload and follow any Git `-C` options. If the file is not there, the hook looks in `$CLAUDE_PROJECT_DIR` or `$PWD`. Other heredocs in the same call, such as a CHANGELOG written before the commit, are not the message.

## How command words are found

Rule 3 checks every simple command, not just the first. The hook splits the line on unquoted `;`, `|`, `&`, `(`, `)` and newlines. So `true && eval foo`, `ls | eval foo` and `( eval foo )` are caught. `eval` as an argument (`grep -n eval file`), or inside a quoted string or heredoc body, is not.

Each command word is read de-quoted, so `"eval"`, `\eval` and `e''val` all read as `eval`. The hook skips leading blanks, `NAME=value` assignments, redirections (`2>/dev/null eval ls`), reserved words (`!`, `{`, `if`, `then`, `do`, …), and these wrappers with their options:

- `env`, with `-i`, `-u NAME` / `-uNAME` / `--unset[=]NAME`, `-C` / `--chdir DIR` (attached `-C/tmp`, `--chdir=/tmp`), `-P`/`-L`/`-U` operands, clustered short flags (`-iu X`), quoted option words (`'-u'`), `--`, and `-S` / `--split-string`. The `-S` string is parsed as the command.
- `command` (`-p`), `builtin`, `time` (`-p`, `-f`/`-o`/`--format`/`--output` operands), `exec` (`-c`, `-l`, `-a NAME`, clusters like `-ca NAME`), `nohup`, `nice` (`-n N`, `--adjustment N`, `-N`).
- `timeout` (`-s`/`--signal`, `-k`/`--kill-after` operands, then the DURATION) and `sudo` (`-u`/`-g`/`-C`/`-D`/`-h`/`-p`/`-r`/`-t`/`-U`/`-R`/`-T` operands and their long forms).

So `FOO=1 eval …`, `env -i eval …`, `command eval …` and `nice -n 5 eval …` are caught. `command -v eval` and `command -V` are lookups and stay allowed.

## Known gaps

The hook is a lexer, not a shell.

- Wrappers other than those above are not skipped: `stdbuf`, `setsid`, `xargs`.
- Backtick substitution is not split into commands. `$(eval …)` inside an argument is seen only when the line already takes the slow path.
- `bash -c 'eval x'` passes in `auto` mode, because rule 3a is mode-gated and the quoted string is data.
- A heredoc fed to an interpreter (`bash <<EOF`) runs its body unchecked.
- A `cd` in the same command is not followed when finding a relative `-F` file.
- A `-F` file that the same command first overwrites with `>` is not scanned, because its old text is not the message. When it is unclear that both are the same file (a relative path in a command that also uses `cd`, or a `..`), the file is scanned.
- Anything resolved at run time is not seen: `$X`, `$'\x65…'` escapes, aliases, shell functions.

## Cost

The hook reads one JSON object with `jq` and applies rules to its decoded command. Auto mode reads optional configuration and unknown keys in one additional `jq` call. Commands with operators, heredocs, or commit messages use additional processing as needed. Bash writes the deny response directly.
