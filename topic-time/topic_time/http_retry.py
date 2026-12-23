"""Bounded back-off for Jira and Tempo GETs, shared by the report and `worklogs`."""

from __future__ import annotations

import datetime as dt
import math
import random
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime

RETRY_STATUSES = (429, 503)
MAX_ATTEMPTS = 5
MAX_WAIT = 15.0
# Total for the process. The report allows for it in the `topic-time worklogs`
# subprocess timeout, so waiting never costs already fetched data.
MAX_TOTAL_WAIT = 30.0

_waited = 0.0


def _retry_after_seconds(value: str | None) -> float | None:
    """Seconds asked for by a Retry-After header (seconds or HTTP date)."""
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt.timezone.utc)
        seconds = when.timestamp() - time.time()
    return max(0.0, seconds) if math.isfinite(seconds) else None


def open_with_retry(request: urllib.request.Request, *, timeout: float):
    """`urlopen` that waits and retries on 429 and 503.

    Raises the last `HTTPError` once the attempts or the wait caps are used up,
    or at once when the server asks for a longer wait than the caps allow:
    retrying earlier than asked would only add requests.
    """
    global _waited
    attempt = 1
    while True:
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            if error.code not in RETRY_STATUSES or attempt >= MAX_ATTEMPTS:
                raise
            header = error.headers.get("Retry-After") if error.headers else None
            delay = _retry_after_seconds(header)
            if delay is None:
                delay = 2 ** (attempt - 1) * random.uniform(0.5, 1.0)
            if delay > min(MAX_WAIT, MAX_TOTAL_WAIT - _waited):
                raise
            error.close()
        _waited += delay
        time.sleep(delay)
        attempt += 1
