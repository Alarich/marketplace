"""Report repository growth from complete, day-spaced size observations."""

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DAY = 86400


def natural(value):
    if type(value) is not int or value < 0:
        raise ValueError("Expected a nonnegative byte count or timestamp")
    return value


def report(samples, budget, current=None):
    now, last = samples[-1]
    size = last if current is None else current
    result = [f"Repository: {size:,} bytes"]
    rates = [
        (b - a) * DAY / (end - start)
        for (start, a), (end, b) in zip(samples, samples[1:], strict=False)
    ]
    if rates:
        elapsed = (now - samples[0][0]) / DAY
        change = last - samples[0][1]
        result.append(
            f"Net growth between saved samples: {change:+,} bytes in {elapsed:.1f} days ({change / elapsed:+,.1f} bytes/day)"
        )
    else:
        result.append(
            "Net growth unknown. Measure again at least a day after the first sample."
        )
    if budget is None:
        result.append("Time to budget unknown. Supply a repository budget in bytes.")
    elif size >= budget:
        result.append("Repository budget reached.")
    elif not rates or max(rates) <= 0:
        result.append("Time to budget unknown. No measured growth.")
    else:
        left = budget - size
        earliest = left / max(rates)
        latest = f"{left / min(rates):,.1f}" if min(rates) > 0 else "unknown"
        result.append(f"Days to budget at observed rates: {earliest:,.1f} to {latest}")
    return "\n".join(result)


def repository_size(remote, restic):
    def listed(kind):
        return set(
            subprocess.check_output([*restic, "--no-lock", "list", kind]).splitlines()
        )

    # Snapshot checks bracket the lock checks to catch a complete backup during the scan.
    before = listed("snapshots")
    if listed("locks"):
        raise ValueError("Repository busy. Retry between backups.")
    data = json.loads(
        subprocess.check_output(["rclone", "size", "--json", "--", remote])
    )
    if listed("locks") or listed("snapshots") != before:
        raise ValueError(
            "Repository changed during measurement. Retry between backups."
        )
    if not natural(data["count"]) or natural(data["sizeless"]):
        raise ValueError("Incomplete repository listing")
    return natural(data["bytes"])


def measure(folder, remote, budget, restic):
    if budget is not None:
        natural(budget)
    identity = json.loads(
        subprocess.check_output([*restic, "--no-lock", "cat", "config"])
    )["id"]
    if not re.fullmatch("[0-9a-f]{64}", identity):
        raise ValueError("Invalid repository identity")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = folder / identity
    with state.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        samples = []
        if state.exists():
            saved = json.loads(state.read_bytes())
            if not isinstance(saved, list) or not 1 <= len(saved) <= 31:
                raise ValueError("Invalid growth history")
            for stamp, value in saved:
                if samples and stamp - samples[-1][0] < DAY:
                    raise ValueError("Invalid sample order")
                samples.append((natural(stamp), natural(value)))
        size = repository_size(remote, restic)
        now = int(time.time())
        if samples and now < samples[-1][0]:
            raise ValueError("Clock moved backwards")
        if samples and now - samples[-1][0] < DAY:
            # Show today's size without letting a short interval dominate the range.
            return report(samples, budget, size)
        samples = [*samples[-30:], (now, size)]
        result = report(samples, budget)
        with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as pending:
            path = Path(pending.name)
            try:
                json.dump(samples, pending)
                pending.flush()
                os.fsync(pending.fileno())
                path.replace(state)
            finally:
                path.unlink(missing_ok=True)
        return result


if __name__ == "__main__":
    try:
        limit = int(sys.argv[3]) if sys.argv[3] else None
        print(measure(Path(sys.argv[1]), sys.argv[2], limit, sys.argv[4:]))
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
    except BlockingIOError:
        sys.exit("A growth measurement is already running for this repository.")
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
        sys.exit(f"Cannot measure repository growth: {error}")
