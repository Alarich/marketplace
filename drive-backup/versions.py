"""Turn `restic find --json` and `restic snapshots --json` into one line per distinct version."""

import json
import re
import sys
from datetime import datetime, timezone


def instant(text):
    """Sortable moment for an RFC 3339 time, whatever its UTC offset or number of decimals."""
    match = re.fullmatch(r"([^.Z+]+?)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)", text)
    if match is None:
        raise ValueError(f"not an RFC 3339 time: {text!r}")
    base, fraction, offset = match.groups()
    moment = datetime.fromisoformat(base + ("+00:00" if offset == "Z" else offset))
    return moment.astimezone(timezone.utc).isoformat(), (fraction or "").ljust(9, "0")


def distinct_versions(found, snapshots):
    """Newest first; consecutive snapshots holding the same content become one row."""
    order = {
        snap["id"]: index
        for index, snap in enumerate(
            sorted(snapshots, key=lambda s: instant(s["time"]))
        )
    }
    times = {snap["id"]: snap["time"] for snap in snapshots}
    paths = {}
    for hit in found:
        if hit["snapshot"] not in times:  # removed between the two queries
            continue
        for match in hit.get("matches") or []:
            paths.setdefault(match["path"], []).append(
                (order[hit["snapshot"]], hit["snapshot"], match)
            )
    result = {}
    for path, hits in sorted(paths.items()):
        rows = []
        for _, snapshot, match in sorted(hits, key=lambda hit: hit[0]):
            # ctime catches edits that keep both the size and the modification time.
            key = (
                match["type"],
                match.get("size"),
                instant(match["mtime"]),
                instant(match["ctime"]),
            )
            if not rows or rows[-1]["key"] != key:
                rows.append({"key": key, "match": match})
            # The newest snapshot with this content is kept longest.
            rows[-1]["snapshot"] = snapshot
        in_latest = max(hit[0] for hit in hits) == len(snapshots) - 1
        result[path] = {
            "rows": rows[::-1],
            "in_latest": in_latest,
            "last_seen": times[rows[-1]["snapshot"]],
        }
    return result


def main():
    with open(sys.argv[1]) as found, open(sys.argv[2]) as snapshots:
        versions = distinct_versions(json.load(found) or [], json.load(snapshots))
    if not versions:
        print("Not found in any backup version.", file=sys.stderr)
        return 1
    for path, info in versions.items():
        state = (
            ""
            if info["in_latest"]
            else f"  [not in the latest backup; last seen {info['last_seen'][:16]}]"
        )
        print(path + state)
        for row in info["rows"]:
            size = (
                f"{row['match'].get('size', 0):>12,} bytes"
                if row["match"]["type"] == "file"
                else row["match"]["type"]
            )
            print(
                f"  {row['snapshot'][:8]}  modified {row['match']['mtime'][:19].replace('T', ' ')}  {size}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
