#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
cat > TIMETABLE.md <<'E'
# next_run.py

`python3 next_run.py FILE` prints when each job runs next. A line of the file is `id | start | expression`, with the start as `YYYY-MM-DD HH:MM`. For each line it prints `id YYYY-MM-DD HH:MM`: the first minute strictly after the start that fits the expression. If there is none within five years of the start it prints `id never`. If the expression is invalid it prints `id error`.

An expression has five fields, separated by spaces: minute (0-59), hour (0-23), day of the month (1-31), month (1-12) and day of the week (0-7, where 0 and 7 are both Sunday).

- A field is a list of parts with commas. A part is `*`, a number, or a range `a-b`. `/n` behind `*` or a range takes every n-th value, counted from the first of the range.
- Months can be written `jan` to `dec` and days `sun` to `sat`, in any case, also in ranges. `fri-mon` is invalid, because a range may not run backwards. In a range `sun` is 0.
- If both the day of the month and the day of the week are restricted, a day fits if either of them fits. A field is restricted unless it starts with `*`.
- `n` in `/n` must be 1 or more. A number behind a single number, such as `5/10`, is invalid.
E
cat > jobs.txt <<'E'
a | 2026-02-01 00:00 | 0 0 1 * *
b | 2026-01-31 23:30 | */15 * * * *
c | 2026-01-31 09:00 | 0 9 * * mon-fri
d | 2026-03-01 00:00 | 30 12 29 feb *
e | 2026-01-01 00:00 | 0 0 30 2 *
f | 2026-02-08 07:00 | 0 6 13 * FRI
g | 2026-01-31 20:00 | 5-59/20 8-10 * * 7
h | 2026-01-01 00:00 | 59 23 31 DEC *
i | 2026-01-31 12:00 | 10 10 */31 * *
j | 2026-01-01 00:00 | 0 0 * * fri-mon
k | 2026-01-01 00:00 | 5/10 * * * *
l | 2026-02-04 18:00 | 0 17 10-12,20 jan-mar 5
E
