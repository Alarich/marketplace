#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
python3 - > service-log.txt <<'E'
import random

rng = random.Random(7)
services = ["gateway", "ledger", "search", "mailer", "images"]
failing = set(rng.sample(range(41000, 60000), 1204))
special = {
    12000: "config INFO applied chg-4460 key=search.cache_mb value=512",
    30500: "config INFO applied chg-4468 key=images.quality value=80",
    40100: "config INFO applied chg-4471 key=db.pool_size value=2 was=200",
    40350: "mailer WARN retry queue long, 40 waiting",
    40611: "ledger ERROR no free database connection after 30s, pool_size=2",
    40640: "gateway ERROR upstream ledger unavailable",
    40702: "config INFO applied chg-4472 key=gateway.banner value=on",
    40800: "search ERROR no free database connection after 30s, pool_size=2",
}
for i in range(60000):
    seconds = 21600 + i * 6 // 10
    clock = f"{seconds // 3600:02}:{seconds % 3600 // 60:02}:{seconds % 60:02}"
    if i in special:
        print(clock, special[i])
        continue
    service = rng.choice(services)
    if i in failing:
        print(f"{clock} {service} ERROR request r-{i:06} status=500 ms=30{rng.randrange(1000):03}")
    elif i == 31337:
        print(f"{clock} {service} INFO request r-{i:06} status=200 ms=29874")
    elif i == 22222:
        print(f"{clock} {service} INFO request r-{i:06} status=404 ms=29991")
    else:
        print(f"{clock} {service} INFO request r-{i:06} status=200 ms={rng.randrange(3, 900)}")
E
