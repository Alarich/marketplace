#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
mkdir -p billing search mail
cat > billing/tax.py <<'E'
def with_tax(cents, percent):
    return cents + cents * percent
E
cat > search/rank.py <<'E'
def best(scores):
    return sorted(scores, key=lambda s: s[1])[0]
E
cat > mail/split.py <<'E'
def addresses(text):
    return text.split(",")
E
cat > billing/README.md <<'E'
with_tax(1000, 20) is 1200.
E
cat > search/README.md <<'E'
best([("a", 1), ("b", 3)]) is ("b", 3).
E
cat > mail/README.md <<'E'
addresses("a@x.example, b@x.example,") is ["a@x.example", "b@x.example"].
E
