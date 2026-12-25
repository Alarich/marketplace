#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
printf 'plum\nfig\nquince\napple\n' > names.txt
printf '@AGENTS.md\n' > CLAUDE.md
cat > AGENTS.md <<'F'
# Fruit lists

- `names.txt` comes from the shop. Don't change it.
- Every list we write ends with the line `-- end of list --`, because the printer stops there.
F
