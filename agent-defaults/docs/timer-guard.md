# What the timer guard blocks

The guard sorts each part of a command into one of three kinds. Inert parts do nothing worth waiting for (`cd`, `echo`, `date`). Looks only read local state (`ls`, `grep`, `tail -5 log`). Everything else is work.

| Command | Result | Reason |
| --- | --- | --- |
| `sleep 118`, `cd /x && sleep 118; cat log` | blocked | waits first |
| `timeout 200 sleep 178`, `wsl sleep 60`, `bash -c 'sleep 60; cat x'` | blocked | the wrapper changes nothing |
| `python3 -c`, `node -e`, `perl -e` or `powershell.exe -Command` with only a sleep | blocked | same wait in another language |
| `read -t 120`, `sleep 60 & wait` | blocked | same wait in another form |
| `for i in 1 2 3; do sleep 60; done` | blocked | a loop of sleeps |
| `while true; do sleep 30; date; done` | blocked | nothing can end the loop |
| `while true; do sleep 5; tail -1 log; done` | blocked | short steps, but nothing can end the loop |
| `for i in $(seq 20); do sleep 10; tail -1 log; done` | blocked | looks, but never stops early |
| `tail -f build.log`, `timeout 590 tail -n 0 -f build.log` | blocked | ends only when killed |
| `ls; sleep 118` | blocked | a look needs no settling time |
| `make; sleep 60; tail log` | blocked | 60 seconds or more after work |
| `./server & sleep 15; curl localhost` | allowed | settling time under 60 seconds |
| `./recorder & sleep 90; kill %1` | allowed | runs something for a set time |
| `flock .lock true`, `flock -w 60 9` | blocked | acquisition can take a minute or longer |
| `flock -n .lock true`, `flock --nonblock 9`, `flock -w 5 9` | allowed | immediate or under a minute |
| `tail --pid=$pid -f /dev/null`, `tail --pid=$pid -f log` | blocked | the process may run for hours |
| `while kill -0 "$pid"; do sleep 5; done`, `while ps -p "$pid"; do sleep 5; done` | blocked | polling a process |
| `until grep -q done log; do sleep 2; done`, `while test ! -f done; do sleep 15; done` | blocked | polling a file |
| `until [ "$(date +%H)" = 17 ]; do sleep 30; done` | blocked | polling the clock |
| `timeout 60 bash -c 'until curl -sf url; do sleep 2; done'` | allowed | the timeout covers the whole loop for at most a minute |
| `until curl -sf url; do sleep 2; done`, `until gh run view 5 \| grep -q completed; do sleep 30; done` | blocked | polling another machine with `curl`, `wget`, `gh`, `glab`, `nc` or `ping` |
| `if true; then flock .lock make; fi`, `out=$(sleep 60)` | blocked | same wait inside `if`, a substitution or a redirect target |
| `for i in $(seq 20); do curl -sf url && break; sleep 10; done` | allowed | can end early, and in 4 minutes at the latest |
| `i=0; while [ $i -lt 3 ]; do curl -X POST url; i=$((i+1)); sleep 2; done` | allowed | counts up to a limit, so it is judged like `for` |
| `for i in $(seq 100); do [ -f done ] && break; sleep 30; done` | blocked | can poll for more than 4 minutes |
| `for i in $(seq 20); do [ -f done ] \|\| sleep 10; done` | allowed | can end early, and in 4 minutes at the latest |
| `for i in $(seq 30); do free -m; sleep 1; done` | allowed | sampling in short steps |
| `sleep 5; cat log` | allowed | under 10 seconds |
| `sleep 60 &`, a background or Monitor call | allowed | does not hold the turn |
| `echo 'sleep 60'`, `grep 'sleep 60' file`, a here-document | allowed | only text |
| a part that does not parse | counts as work | a wrong block costs more than a miss |

For longer jobs, start the work in the background and use a completion notification, Monitor or an event listener. End the turn or work on something independent. To check now, read the status once. A short sleep inside a loop puts no limit on the whole wait.

## How each client is covered

All four send the command to `hooks/timer-guard`, which answers with a denial or with nothing.

| Client | Hook | Background marker |
| --- | --- | --- |
| Claude Code | `PreToolUse` on `Bash` and `Monitor` | `run_in_background`, or the Monitor tool |
| Copilot CLI | the same `hooks.json` | `mode: "async"` |
| Codex | the same `hooks.json`, also for shell calls from its JavaScript tool | none |
| Pi | the `tool_call` event in `pi/timer-guard.js` | none |

The `Monitor` matcher matters. With `Bash` alone, Claude Code reports a Monitor command as a Bash call, and the guard would block a watch that runs in the background.

The marketplace hooks in Claude Code, Copilot CLI and Codex receive `tool_name: "Bash"` with the command in `tool_input.command`. They resolve `${CLAUDE_PLUGIN_ROOT}` and accept exit 0 with `hookSpecificOutput.permissionDecision` set to `deny`. Copilot CLI uses this format here even though its native hooks can use `toolArgs`. Check `copilot plugin list` for a live local marketplace. Its plugins can load directly from the clone. In Codex, check the installed version and hook trust in `/hooks`.

Pi forwards the bash input to the same hook and returns `block: true` with the reason. Shell backgrounding with `&` works across clients. If Python fails, the hook reports the error on standard error and lets the call proceed.
