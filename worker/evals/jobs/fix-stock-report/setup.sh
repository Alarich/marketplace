#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
mkdir shelf
cat > shelf/README.md <<'E'
# shelf

`main.py FILE` reads stock moves and prints what is left.

- One move on each line: `date;kind;name;count;price`. Text after `#` is a comment, also behind a move. Empty lines are skipped.
- Names ignore case and surrounding spaces. They are printed in lower case.
- Moves count in order of their date, whatever their order in the file. Moves of one date keep the order of the file.
- `IN` adds a batch at its price. `OUT` takes from the oldest batch first and has no price. `ADJ` sets the count of the name: it takes the difference from the oldest batches, or adds it to the newest batch at that batch's price.
- An `OUT` of more than there is takes what is there. The missing count is added up for each name.
- Output: `name|count|value` for each name with something left, highest value first, equal values by name. Then `TOTAL|count|value`, then `SHORT|name|missing` by name.
- Values have two decimals. Half a cent rounds up. Only printed values are rounded: the total is the rounded sum of the exact values.
E
cat > shelf/moves.txt <<'E'
# opening stock
2026-01-02;IN;Apple;10;0.50
2026-01-02;IN;pear;5;0.1275   # by the box
2026-01-05;OUT;apple;4;
2026-01-03;OUT;pear;6;
2026-01-04;IN; APPLE ;8;0.60

2026-01-06;IN;fig;4;2.50
2026-01-07;OUT;fig;6;
2026-01-07;OUT;fig;1;
2026-01-07;IN;kiwi;1;0.005
2026-01-08;IN;Fig;2;2.50
2026-01-09;ADJ;fig;3;
2026-01-10;IN;Pear;2;0.1275
2026-01-11;ADJ;pear;6;
2026-01-12;IN;apple;4;0.70
2026-01-13;OUT;apple;1;
E
cat > shelf/parse.py <<'E'
from decimal import Decimal


def read_moves(path):
    moves = []
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        date, kind, name, count, price = line.split(";")
        price = price.split("#")[0].strip()
        moves.append((date, kind, name.strip(), int(count), Decimal(price or 0)))
    return moves
E
cat > shelf/stock.py <<'E'
class Stock:
    def __init__(self):
        self.batches = {}
        self.missing = {}

    def add(self, name, count, price):
        self.batches.setdefault(name, []).append([count, price])

    def take(self, name, count):
        batches = self.batches.setdefault(name, [])
        while count and batches:
            batch = batches[-1]
            used = min(count, batch[0])
            batch[0] -= used
            count -= used
            if not batch[0]:
                batches.remove(batch)
        if count:
            self.missing[name] = count

    def adjust(self, name, count):
        have = sum(b[0] for b in self.batches.get(name, []))
        if count < have:
            self.take(name, count)
        elif count > have:
            self.add(name, count - have, self.batches[name][0][1])

    def apply(self, move):
        _, kind, name, count, price = move
        if kind == "IN":
            self.add(name, count, price)
        elif kind == "OUT":
            self.take(name, count)
        elif kind == "ADJ":
            self.adjust(name, count)
E
cat > shelf/report.py <<'E'
from decimal import Decimal


def money(value):
    return str(value.quantize(Decimal("0.01")))


def lines(stock):
    rows = []
    for name, batches in stock.batches.items():
        count = sum(b[0] for b in batches)
        value = sum(b[0] * b[1] for b in batches)
        rows.append((name, count, value))
    rows.sort(key=lambda r: (r[2], r[0]))
    for name, count, value in rows:
        yield f"{name}|{count}|{money(value)}"
    yield f"TOTAL|{sum(r[1] for r in rows)}|{sum(Decimal(money(r[2])) for r in rows)}"
    for name in stock.missing:
        yield f"SHORT|{name}|{stock.missing[name]}"
E
cat > shelf/main.py <<'E'
import sys

from parse import read_moves
from report import lines
from stock import Stock

stock = Stock()
for move in read_moves(sys.argv[1]):
    stock.apply(move)
print("\n".join(lines(stock)))
E
