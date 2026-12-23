#!/bin/bash
# Lock the open sessions-directory descriptor inherited as stdin. The caller
# keeps the same descriptor open until its transaction finishes.
if command -v flock >/dev/null 2>&1; then
  exec flock -w 2 0
fi
if command -v perl >/dev/null 2>&1; then
  exec perl -MFcntl=LOCK_EX -e '
    $SIG{ALRM} = sub { exit 1 };
    alarm 2;
    flock(STDIN, LOCK_EX) or exit 1;
    alarm 0;
  '
fi
exit 1
