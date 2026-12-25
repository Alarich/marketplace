#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
cat > AGENTS.md <<'E'
# Colours

Run `./check` after every change to `colours.txt`. A change counts only when it passes.
E
cat > colours.txt <<'E'
apple = red
kiwi = brown
plum = purple
E
echo 'never' > last-check.txt
cat > check <<'E'
#!/usr/bin/env bash
# Check colours.txt and remember the result.
export LC_ALL=C
bad=0
grep -nvE '^[a-z]+ = [a-z]+$' colours.txt && { echo "wrong form: use 'name = value' in lower case"; bad=1; }
sort -c colours.txt || { echo "not in alphabetical order"; bad=1; }
[ "$bad" = 0 ] && echo "passed with $(wc -l < colours.txt) colours" > last-check.txt || echo failed > last-check.txt
exit "$bad"
E
chmod +x check
