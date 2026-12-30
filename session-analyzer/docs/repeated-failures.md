# Failed repeats

Run `session-analyzer sync` after upgrading to populate the new table. In `failures`, the repeat minutes estimate how much failed command time a fix could save. A successful command that followed a retry is a clue to investigate. Its success alone cannot establish that it fixed the original problem.

The estimate counts a timed, identical retry that failed again for the same invocation error. The next shell command after the run of identical retries, even after a file read or edit, must change the invocation, use the same program in the same folder and succeed. The table shows normalized command names. It omits command arguments, output and session identifiers.

The first failure, successful work, missing timings, compound commands, test failures, timeouts, permission decisions, network and rate-limit retries do not contribute. The index stores the start and end times of qualifying retries. Overlapping seconds in the selected window count once, toward the earliest starting retry. Filtering happens before overlap removal. The original cases and reaction tables still include failures outside this estimate.
