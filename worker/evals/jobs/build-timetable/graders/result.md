---
type: regex
pattern: '^a 2026-03-01 00:00\nb 2026-01-31 23:45\nc 2026-02-02 09:00\nd 2028-02-29 12:30\ne never\nf 2026-02-13 06:00\ng 2026-02-01 08:05\nh 2026-12-31 23:59\ni 2026-02-01 10:10\nj error\nk error\nl 2026-02-06 17:00\n?$'
target: { source: file, path: result.txt }
---
