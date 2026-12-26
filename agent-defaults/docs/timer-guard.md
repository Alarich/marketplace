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
| `until grep -q done log; do sleep 2; done` | allowed | ends on a condition |
| `for i in $(seq 30); do curl -sf url && break; sleep 10; done` | allowed | can end early |
| `for i in $(seq 20); do [ -f done ] \|\| sleep 10; done` | allowed | stops waiting once the file is there |
| `while kill -0 $pid; do sleep 5; done`, `while ps -p $pid > /dev/null; do sleep 5; done` | allowed | ends with the process |
| `while tasklist.exe \| grep -q App.exe; do sleep 5; done` | allowed | ends with the Windows program |
| `for i in $(seq 30); do free -m; sleep 1; done` | allowed | sampling in short steps |
| `tail --pid=$pid -f log`, `tail -f log \| grep -m1 done` | allowed | ends by itself |
| `sleep 5; cat log` | allowed | under 10 seconds |
| `sleep 60 &`, a background or Monitor call | allowed | does not hold the turn |
| `echo 'sleep 60'`, `grep 'sleep 60' file`, a here-document | allowed | only text |
| a part that does not parse | counts as work | a wrong block costs more than a miss |

## How each client is covered

All four send the command to `hooks/timer-guard`, which answers with a denial or with nothing.

| Client | Hook | Background marker |
| --- | --- | --- |
| Claude Code | `PreToolUse` on `Bash` and `Monitor` | `run_in_background`, or the Monitor tool |
| Copilot CLI | the same `hooks.json` | `mode: "async"` |
| Codex | the same `hooks.json`, also for shell calls from its JavaScript tool | none |
| Pi | the `tool_call` event in `pi/timer-guard.js` | none |

The `Monitor` matcher matters. With `Bash` alone, Claude Code reports a Monitor command as a Bash call, and the guard would block a watch that runs in the background.
