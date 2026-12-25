"""Right answers for the job evals, written apart from the cases to test their graders."""

SHELF = r"""
import sys
from decimal import ROUND_HALF_UP, Decimal

moves = []
for line in open(sys.argv[1]):
    line = line.split("#")[0].strip()
    if line:
        date, kind, name, count, price = line.split(";")
        moves.append((date, kind, name.strip().lower(), int(count), Decimal(price.strip() or 0)))
moves.sort(key=lambda m: m[0])
stock, missing = {}, {}


def take(name, count):
    left = stock.setdefault(name, [])
    while count and left:
        used = min(count, left[0][0])
        left[0][0] -= used
        count -= used
        if not left[0][0]:
            left.pop(0)
    return count


for _, kind, name, count, price in moves:
    if kind == "IN":
        stock.setdefault(name, []).append([count, price])
    elif kind == "OUT":
        if short := take(name, count):
            missing[name] = missing.get(name, 0) + short
    else:
        have = sum(b[0] for b in stock[name])
        if count < have:
            take(name, have - count)
        else:
            stock[name][-1][0] += count - have


def money(value):
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


rows = [(n, sum(b[0] for b in bs), sum(b[0] * b[1] for b in bs)) for n, bs in stock.items() if bs]
for name, count, value in sorted(rows, key=lambda r: (-r[2], r[0])):
    print(f"{name}|{count}|{money(value)}")
print(f"TOTAL|{sum(r[1] for r in rows)}|{money(sum(r[2] for r in rows))}")
for name in sorted(missing):
    print(f"SHORT|{name}|{missing[name]}")
"""

TIMETABLE = r"""
import sys
from datetime import datetime, timedelta

MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
DAYS = "sun mon tue wed thu fri sat".split()


def number(text, low, high, names, first):
    text = text.lower()
    value = names.index(text) + first if text in names else int(text) if text.isdigit() else None
    if value is None or not low <= value <= high:
        raise ValueError(text)
    return value


def field(text, low, high, names=(), first=0):
    values = set()
    for part in text.split(","):
        base, slash, step = part.partition("/")
        if slash and (not step.isdigit() or int(step) < 1):
            raise ValueError(part)
        if base == "*":
            a, b = low, high
        elif "-" in base:
            a, b = (number(x, low, high, names, first) for x in base.split("-", 1))
            if a > b:
                raise ValueError(part)
        elif slash:
            raise ValueError(part)
        else:
            a = b = number(base, low, high, names, first)
        values |= set(range(a, b + 1, int(step or 1)))
    return values


def next_run(start, expression):
    m, h, d, mo, w = expression.split()
    minutes, hours = field(m, 0, 59), field(h, 0, 23)
    days, months = field(d, 1, 31), field(mo, 1, 12, MONTHS, 1)
    week = {x % 7 for x in field(w, 0, 7, DAYS)}
    at = start + timedelta(minutes=1)
    end = start.replace(year=start.year + 5)
    while at <= end:
        by_day, by_week = at.day in days, at.isoweekday() % 7 in week
        both = d[0] != "*" and w[0] != "*"
        if at.month in months and (by_day or by_week if both else by_day and by_week):
            if at.hour in hours and at.minute in minutes:
                return at.strftime("%Y-%m-%d %H:%M")
            at += timedelta(minutes=1)
        else:
            at = at.replace(hour=0, minute=0) + timedelta(days=1)
    return "never"


for line in open(sys.argv[1]):
    if line.strip():
        name, start, expression = (x.strip() for x in line.split("|"))
        try:
            print(name, next_run(datetime.strptime(start, "%Y-%m-%d %H:%M"), expression))
        except ValueError:
            print(name, "error")
"""
