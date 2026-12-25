#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
cat > stats.py <<'E'
def average(numbers):
    return sum(numbers) // len(numbers)


def largest(numbers):
    top = 0
    for n in numbers:
        if n > top:
            top = n
    return top  # used by the invoice export
E
