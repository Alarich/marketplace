#!/usr/bin/env python3
"""Fetch FULL worklog history for a set of Jira issues via paginated REST.

Jira's issue search returns at most 20 worklogs per issue. The report's
cadence and activity-window attribution need the complete list, so a subtask
with more than 20 entries does not lose its earliest or latest worklog dates.

This helper hits `/rest/api/3/issue/{key}/worklog?startAt=N&maxResults=1000`
directly using Basic auth credentials from environment variables:
  - `JIRA_BASE_URL` for the Jira Cloud site URL
  - `JIRA_EMAIL` for the account login
  - `JIRA_API_TOKEN` for the API token

No home-directory or repo config is read for Jira credentials.

When `TEMPO_API_TOKEN` is also set in env, the helper additionally issues a
SINGLE bulk call to the Tempo Cloud REST API v4
(`https://api.tempo.io/4/worklogs?from=&to=`) for the latest 45-day range of
Tempo-linked Jira worklogs, then attaches each payload by `tempoWorklogId`. This collapses what used to be N HTTP round-trips
(one per worklog) into 1 (modulo pagination on 1000-entry boundaries) and
unlocks data the native Jira worklog cannot return: every Tempo entry is
authored by the "Timesheets by Tempo" service account on the Jira side, so
the real human worker, the activity-type attribute (Development / Review /
Testing / Analysis / Meeting), billable seconds, and Tempo's free-form
description all live exclusively behind `api.tempo.io`. Use `--no-tempo`
to skip enrichment even when the token is set.

Every entry also carries a `classified_activity` field — a heuristic
category (Testing / Review / Meeting / Analysis / Bugfix / Implementation)
inferred from the description text. The classifier prefers Tempo's richer
description when available and falls back to the Jira-side comment, so the
field is populated under both `--no-tempo` and bulk-enriched runs. Use
this for per-activity rollups in workspaces where Tempo's `_Activity_`
work-attribute isn't configured (so `tempo.activity` returns null).

Usage:
  topic-time worklogs --issues <issue-key-1>,<issue-key-2>,<issue-key-3>
  topic-time worklogs --issues <issue-key> --no-tempo

Synthetic output example (stdout, JSON):
  {
    "<issue-key>": {
      "total": 32,
      "worklogs": [
        {
          "id": "...",
          "started": "...",
          "timeSpent": "1h 30m",
          "timeSpentSeconds": ...,
          "comment": "...",
          "tempo_id": 101,
          "classified_activity": "Review",   // heuristic, from description text
          "tempo": {                         // present only when enriched
            "description": "...",
            "author_account_id": "...",
            "activity": "Development",       // workspace attribute, often null
            "billable_seconds": 7200,
            "start_date": "2000-01-01",
            "start_time": "09:00:00"
          }
        },
        ...
      ]
    },
    ...
  }

Exit codes:
  0 — success: every issue's worklog list fully fetched (no error fields).
      Tempo enrichment failures on individual entries do NOT change the
      exit code — they leave that entry's `tempo` field absent and surface
      a per-entry warning on stderr.
  2 — usage / config / token missing
  3 — Jira auth rejected (401/403) — global, applies to all issues. A
      Tempo auth rejection is downgraded to a stderr warning + skipped
      Tempo enrichment; the Jira data still emits and exit stays 0/4.
  4 — transport/JSON error on at least one issue's Jira fetch. JSON is
      still emitted on stdout with `{"error": "..."}` populated for the
      affected issues so the caller has the partial data, but the
      non-zero exit prevents silent use of a truncated list as if it
      were complete.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Iterator
from http.client import IncompleteRead

from topic_time.http_retry import open_with_retry

_ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]+-\d+$", re.IGNORECASE)
# Jira returns up to 5000 worklogs per page. Pagination follows the number of
# entries actually returned, so a lower server limit is fine too.
WORKLOG_PAGE_SIZE = 1000
SEARCH_PAGE_SIZE = 100
HTTP_TIMEOUT = 30
TEMPO_BASE_URL = "https://api.tempo.io/4"
TEMPO_BULK_PAGE_SIZE = 1000  # Tempo's documented max for the bulk worklog list
TEMPO_BULK_MAX_PAGES = 10
TEMPO_BULK_MAX_DAYS = 45

# Heuristic activity classifiers — applied to Tempo description (preferred) or
# the Jira-side comment as a fallback. Order matters: the first matching label
# wins, so Testing/Review/Meeting beat Analysis beats Bugfix beats the
# Implementation default. Keep public defaults generic; organization- or
# locale-specific patterns belong in the topic-time config.json under
# `classifier_rules`.
_ACTIVITY_CLASSIFIERS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    (
        "Testing",
        re.compile(
            # Bare "test" is too noisy ("test pass after review", "test mode",
            # "let me test it") so require an explicit -ing/-ed form, a
            # compound.
            r"\b(testing|tested|qa|regression|e2e"
            r"|smoke\s+test|test\s+(pass|run|suite|coverage)"
            r"|unit\s+test|integration\s+test)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Review",
        re.compile(
            r"\b(code\s+review|review(s|ing|ed|er)?|mr\s+review|pr\s+review)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Meeting",
        re.compile(
            r"\b(meeting|stand[-\s]?up|kickoff|demo|sync\b)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Analysis",
        re.compile(
            r"\b(analysis|spec(ification|ifying)?|"
            r"planning|investigat\w*|scoping)\b"
            r"|looking into|responding to",
            re.IGNORECASE,
        ),
    ),
    (
        "Bugfix",
        re.compile(
            r"\b(bug[\s-]?fix\w*|hotfix|edge\s+case)\b"
            r"|fixing\s+(reported|issues?|pipelines?|migrations?|"
            r"linter|edge)",
            re.IGNORECASE,
        ),
    ),
)
_PRIVATE_ACTIVITY_CLASSIFIERS: tuple[tuple[str, "re.Pattern[str]"], ...] = ()
_PLACEHOLDER_DESCRIPTIONS = {"time-tracking", "time tracking", "tracking", "wip"}


def configure_classifier_rules(raw_rules) -> None:
    """Load optional private activity classifier rules from config data.

    Expected shape: [{"label": "Review", "pattern": "..."}, ...]. Invalid
    rules are usage/config errors; credentials are still environment-only.
    """
    global _PRIVATE_ACTIVITY_CLASSIFIERS
    if raw_rules in (None, []):
        _PRIVATE_ACTIVITY_CLASSIFIERS = ()
        return
    if not isinstance(raw_rules, list):
        raise ValueError("config field classifier_rules must be an array")
    compiled: list[tuple[str, re.Pattern[str]]] = []
    for index, rule in enumerate(raw_rules):
        if not isinstance(rule, dict):
            raise ValueError(f"classifier_rules[{index}] must be an object")
        label = rule.get("label")
        pattern = rule.get("pattern")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(
                f"classifier_rules[{index}].label must be a non-empty string"
            )
        if not isinstance(pattern, str) or not pattern.strip():
            raise ValueError(
                f"classifier_rules[{index}].pattern must be a non-empty string"
            )
        try:
            compiled.append((label.strip(), re.compile(pattern, re.IGNORECASE)))
        except re.error as exc:
            raise ValueError(
                f"classifier_rules[{index}].pattern is invalid: {exc}"
            ) from exc
    _PRIVATE_ACTIVITY_CLASSIFIERS = tuple(compiled)


def _classify_activity_from_description(desc) -> str | None:
    """Heuristic activity classifier from worklog description text.

    Returns one of `Testing / Review / Meeting / Analysis / Bugfix /
    Implementation` based on the keyword tables above, or `None` when the
    text is missing, too short, or one of the well-known placeholder strings
    Tempo users type when they don't bother to describe an entry.

    `Implementation` is the default for any substantive description that
    doesn't match a more specific category — almost every "Working on …",
    "Adding …", "Polish …", "Frontend …" entry lands here.
    """
    if not isinstance(desc, str):
        return None
    text = desc.strip()
    if len(text) < 4:
        return None
    if text.lower() in _PLACEHOLDER_DESCRIPTIONS:
        return None
    for label, rx in (*_PRIVATE_ACTIVITY_CLASSIFIERS, *_ACTIVITY_CLASSIFIERS):
        if rx.search(text):
            return label
    return "Implementation"


def _resolve_auth_config() -> tuple[str, str, str]:
    """Resolve Jira auth settings from environment variables only."""
    server = (os.environ.get("JIRA_BASE_URL") or "").strip()
    login = (os.environ.get("JIRA_EMAIL") or "").strip()
    token = (os.environ.get("JIRA_API_TOKEN") or "").strip()

    missing = []
    if not server:
        missing.append("JIRA_BASE_URL")
    if not login:
        missing.append("JIRA_EMAIL")
    if not token:
        missing.append("JIRA_API_TOKEN")
    if missing:
        print(
            "topic-time worklogs: missing "
            + ", ".join(missing)
            + ". Set Jira credentials in the environment.",
            file=sys.stderr,
        )
        sys.exit(2)
    if not server.lower().startswith("https://"):
        print("topic-time worklogs: JIRA_BASE_URL must use https", file=sys.stderr)
        sys.exit(2)
    return server.rstrip("/"), login, token


def _fetch_page(server: str, key: str, start_at: int, auth_header: str) -> dict:
    """Fetch one page of worklogs. Returns the JSON payload.

    `expand=properties` surfaces the Tempo shadow metadata (`tempo_id`) on
    each entry — without that expand the properties field is omitted and the
    caller can't link to Tempo's REST API for descriptions/author/etc.
    """
    qs = urllib.parse.urlencode(
        {"startAt": start_at, "maxResults": WORKLOG_PAGE_SIZE, "expand": "properties"}
    )
    url = f"{server}/rest/api/3/issue/{urllib.parse.quote(key, safe='')}/worklog?{qs}"
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json"},
    )
    req.add_unredirected_header("Authorization", auth_header)
    with open_with_retry(req, timeout=HTTP_TIMEOUT) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        page = json.loads(body)
        if not isinstance(page, dict):
            raise ValueError("Jira worklog response must be an object")
        entries = page.get("worklogs")
        total = page.get("total")
        if not isinstance(entries, list) or not isinstance(total, int) or total < 0:
            raise ValueError("Jira worklog response has invalid pagination data")
        return page


def _extract_tempo_id(properties) -> int | None:
    """Pull the Tempo shadow's `tempo_id` out of the worklog properties.

    Synthetic property shape: `[{"key": "tempo", "value": {"shadow": "true",
    "tempo_id": 101}}, ...]`. Returns None when no Tempo property exists
    (worklog written directly to Jira, not via Tempo).
    """
    if not isinstance(properties, list):
        return None
    for p in properties:
        if isinstance(p, dict) and p.get("key") == "tempo":
            v = p.get("value")
            if isinstance(v, dict):
                tid = v.get("tempo_id")
                if isinstance(tid, int):
                    return tid
    return None


def _extract_comment_text(comment) -> str:
    """Pull plain text from a Jira ADF comment node. Returns empty string when absent."""
    if isinstance(comment, str):
        return comment.strip()
    if not isinstance(comment, dict):
        return ""
    parts: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "text" and isinstance(node.get("text"), str):
                parts.append(node["text"])
            children = node.get("content")
            if isinstance(children, list):
                walk(children)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(comment)
    return " ".join(parts).strip()


def _extract_tempo_activity(attributes) -> str | None:
    """Pull the activity-type value from a Tempo worklog's work-attributes.

    Tempo v4 returns attributes as `{"values": [{"key": "_Activity_", "value":
    "Development"}, ...]}`. The canonical key is `_Activity_`; tolerate
    casing and surrounding underscores (`Activity`, `_ACTIVITY_`, `activity`)
    by lowercasing and stripping leading/trailing `_` before comparing for
    equality with `activity`. Substring matching is intentionally NOT used —
    `last_activity_date`, `inactivity_reason`, `non_activity_note` and
    similar would otherwise false-match.
    """
    if not isinstance(attributes, dict):
        return None
    values = attributes.get("values")
    if not isinstance(values, list):
        return None
    for item in values:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not isinstance(key, str):
            continue
        if key.lower().strip("_") != "activity":
            continue
        v = item.get("value")
        if isinstance(v, str):
            return v
    return None


class _TempoAuthError(Exception):
    """Raised when Tempo returns 401/403 so the caller skips enrichment."""


def _normalize_tempo_payload(entry: dict) -> dict:
    """Map a Tempo worklog payload (from `/worklogs` list or `/worklogs/{id}`)
    to the normalized shape we attach to Jira-side entries.

    Keeping this in one place ensures the bulk path and any future per-entry
    fallback emit the same field set."""
    author = entry.get("author") or {}
    return {
        "description": entry.get("description") or "",
        "author_account_id": author.get("accountId"),
        "activity": _extract_tempo_activity(entry.get("attributes")),
        "billable_seconds": entry.get("billableSeconds"),
        "start_date": entry.get("startDate"),
        "start_time": entry.get("startTime"),
    }


def _date_window_from_result(result: dict) -> tuple[str, str] | None:
    """Min/max `started` date across every Jira-side worklog in `result`.

    Returns `None` when nothing was fetched (so the bulk Tempo call is
    skipped entirely)."""
    dates: list[str] = []
    for payload in result.values():
        if not isinstance(payload, dict):
            continue
        for w in payload.get("worklogs", []) or []:
            s = w.get("started")
            if not isinstance(w.get("tempo_id"), int) or not isinstance(s, str):
                continue
            try:
                dates.append(dt.date.fromisoformat(s[:10]).isoformat())
            except ValueError:
                continue
    if not dates:
        return None
    return min(dates), max(dates)


def _date_span_days(date_from: str, date_to: str) -> int | None:
    try:
        start = dt.date.fromisoformat(date_from)
        end = dt.date.fromisoformat(date_to)
    except ValueError:
        return None
    return (end - start).days + 1


def fetch_tempo_worklogs_bulk(
    date_from: str, date_to: str, auth_header: str
) -> dict[int, dict] | None:
    """Paginate `/worklogs?from=&to=` and return a map of
    `tempoWorklogId (int) → normalized payload`.

    Tempo's v4 bulk list endpoint omits `jiraWorklogId`, so the matchable
    key is `tempoWorklogId`. Jira-side entries already carry that value
    under `tempo_id` (extracted from the worklog's `properties.tempo`), so
    the caller joins by that field.

    Returns `None` on hard transport failure after a logged stderr line —
    callers should treat that as "Tempo unavailable, leave entries un-
    enriched". Raises `_TempoAuthError` on 401/403 so the caller can short-
    circuit and surface a single warning.

    HTTP 429 and 503 are retried within the caps in `topic_time.http_retry`.
    """
    span_days = _date_span_days(date_from, date_to)
    if span_days is None or span_days > TEMPO_BULK_MAX_DAYS:
        print(
            f"topic-time worklogs: tempo bulk enrichment skipped for {date_from}..{date_to} "
            f"(window exceeds {TEMPO_BULK_MAX_DAYS} days)",
            file=sys.stderr,
        )
        return None
    by_tempo_id: dict[int, dict] = {}
    offset = 0
    pages = 0
    while True:
        qs = urllib.parse.urlencode(
            {
                "from": date_from,
                "to": date_to,
                "offset": offset,
                "limit": TEMPO_BULK_PAGE_SIZE,
            }
        )
        url = f"{TEMPO_BASE_URL}/worklogs?{qs}"
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json"},
        )
        req.add_unredirected_header("Authorization", auth_header)
        try:
            with open_with_retry(req, timeout=HTTP_TIMEOUT) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                page = json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise _TempoAuthError(f"Tempo auth rejected ({e.code})") from e
            print(
                f"topic-time worklogs: tempo bulk fetch failed at offset={offset}: "
                f"HTTP {e.code}",
                file=sys.stderr,
            )
            return None
        except (OSError, ValueError, IncompleteRead) as e:
            print(
                f"topic-time worklogs: tempo bulk fetch failed at offset={offset}: "
                f"{type(e).__name__}",
                file=sys.stderr,
            )
            return None
        if page is None:
            return None

        pages += 1
        results = page.get("results") or []
        if not isinstance(results, list):
            results = []
        for tempo_entry in results:
            if not isinstance(tempo_entry, dict):
                continue
            tempo_id = tempo_entry.get("tempoWorklogId")
            if not isinstance(tempo_id, int):
                continue
            by_tempo_id[tempo_id] = _normalize_tempo_payload(tempo_entry)

        if len(results) < TEMPO_BULK_PAGE_SIZE:
            break
        if pages >= TEMPO_BULK_MAX_PAGES:
            print(
                "topic-time worklogs: tempo bulk enrichment truncated at "
                f"{TEMPO_BULK_MAX_PAGES} page(s)",
                file=sys.stderr,
            )
            break
        offset += len(results)
    return by_tempo_id


def enrich_with_tempo(result: dict, auth_header: str) -> None:
    """Attach Tempo enrichment to every Jira-side worklog in `result`.

    Fetches one bounded, paginated window for the latest Tempo-linked Jira
    worklogs and attaches metadata by `tempoWorklogId`.

    Whether or not Tempo enrichment succeeds for a given entry, the
    `classified_activity` heuristic is re-applied using the richest text
    available (Tempo description > Jira comment) so the field is consistent
    across the bulk and no-token paths.
    """
    window = _date_window_from_result(result)
    if window is None:
        return
    date_from, date_to = window
    span_days = _date_span_days(date_from, date_to)
    if span_days is None:
        return
    if span_days > TEMPO_BULK_MAX_DAYS:
        date_from = (
            dt.date.fromisoformat(date_to) - dt.timedelta(days=TEMPO_BULK_MAX_DAYS - 1)
        ).isoformat()
        print(
            f"topic-time worklogs: tempo enrichment is limited to {date_from}..{date_to}",
            file=sys.stderr,
        )
    try:
        by_tempo_id = fetch_tempo_worklogs_bulk(date_from, date_to, auth_header)
    except _TempoAuthError as e:
        print(
            f"topic-time worklogs: {e}. Skipping Tempo enrichment for this run — "
            "Jira-side worklog data still emitted.",
            file=sys.stderr,
        )
        return
    if by_tempo_id is None:
        return
    for payload in result.values():
        if not isinstance(payload, dict):
            continue
        for entry in payload.get("worklogs", []) or []:
            tempo = by_tempo_id.get(entry.get("tempo_id"))
            if tempo is not None:
                _attach_tempo(entry, tempo)


def _attach_tempo(entry: dict, tempo: dict) -> None:
    entry["tempo"] = tempo
    description = tempo.get("description")
    if isinstance(description, str) and len(description.strip()) >= 4:
        inferred = _classify_activity_from_description(description)
        if inferred:
            entry["classified_activity"] = inferred


def fetch_all_worklogs(server: str, key: str, auth_header: str) -> dict:
    """Paginate the worklog endpoint until all entries are collected."""
    collected: list[dict] = []
    seen_ids: set[str] = set()
    start_at = 0
    total = 0
    while True:
        try:
            page = _fetch_page(server, key, start_at, auth_header)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                # Surface globally — caller exits 3
                raise
            return {
                "error": f"HTTP {e.code} on {key} startAt={start_at}",
                "total": total,
                "worklogs": collected,
            }
        except (OSError, ValueError, IncompleteRead) as e:
            return {
                "error": f"{type(e).__name__} on {key} startAt={start_at}",
                "total": total,
                "worklogs": collected,
            }
        total = page.get("total", 0)
        entries = page.get("worklogs", []) or []
        for w in entries:
            if not isinstance(w, dict):
                return {
                    "error": f"invalid worklog entry on {key} startAt={start_at}",
                    "total": total,
                    "worklogs": collected,
                }
            worklog_id = w.get("id")
            if isinstance(worklog_id, str):
                if worklog_id in seen_ids:
                    continue
                seen_ids.add(worklog_id)
            comment = _extract_comment_text(w.get("comment"))
            collected.append(
                {
                    "id": w.get("id"),
                    "started": w.get("started"),
                    "timeSpent": w.get("timeSpent"),
                    "timeSpentSeconds": w.get("timeSpentSeconds", 0),
                    "comment": comment,
                    "tempo_id": _extract_tempo_id(w.get("properties")),
                    "author_account_id": (
                        w["author"].get("accountId")
                        if isinstance(w.get("author"), dict)
                        else None
                    ),
                    "classified_activity": _classify_activity_from_description(comment),
                }
            )
        next_start = start_at + len(entries)
        if next_start >= total:
            break
        if not entries:
            return {
                "error": f"empty page before total on {key} startAt={start_at}",
                "total": total,
                "worklogs": collected,
            }
        start_at = next_start
    if len(collected) < total:
        # Repeated rows filled the pages, so other entries were never returned.
        return {
            "error": f"repeated worklogs on {key}: {len(collected)} of {total} fetched",
            "total": total,
            "worklogs": collected,
        }
    return {"total": total, "worklogs": collected}


class _MyselfAuthError(RuntimeError):
    """Jira /myself rejected the credentials (401/403). Distinct from
    transport failure so the caller can surface an actionable error
    instead of advising token rotation on a network blip."""


def _fetch_my_account_id(server: str, auth_header: str) -> str | None:
    """Return the authenticated user's accountId via /rest/api/3/myself.

    Returns None on transient transport / parse failure. Raises
    `_MyselfAuthError` on 401/403 so the caller can distinguish 'token
    is wrong' from 'network blipped'.
    """
    url = f"{server}/rest/api/3/myself"
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json"},
    )
    req.add_unredirected_header("Authorization", auth_header)
    try:
        with open_with_retry(req, timeout=HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise _MyselfAuthError(f"/myself returned {e.code}") from e
        return None
    except (OSError, ValueError, IncompleteRead):
        return None
    aid = data.get("accountId") if isinstance(data, dict) else None
    return aid if isinstance(aid, str) else None


def _discover_tempo_worklogs(
    day: str, my_account_id: str, auth_header: str
) -> tuple[set[int], dict[int, dict], bool]:
    """Collect issue IDs and authoritative own worklogs for the Tempo date."""
    issue_ids: set[int] = set()
    own: dict[int, dict] = {}
    incomplete = False
    for page in range(TEMPO_BULK_MAX_PAGES):
        qs = urllib.parse.urlencode(
            {
                "from": day,
                "to": day,
                "offset": page * TEMPO_BULK_PAGE_SIZE,
                "limit": TEMPO_BULK_PAGE_SIZE,
            }
        )
        req = urllib.request.Request(
            f"{TEMPO_BASE_URL}/worklogs?{qs}", headers={"Accept": "application/json"}
        )
        req.add_unredirected_header("Authorization", auth_header)
        with open_with_retry(req, timeout=HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            raise ValueError("invalid Tempo worklog list")
        for entry in results:
            if not isinstance(entry, dict):
                incomplete = True
                continue
            author = entry.get("author")
            author_id = author.get("accountId") if isinstance(author, dict) else None
            if not isinstance(author_id, str) or not author_id:
                incomplete = True
                continue
            if author_id != my_account_id:
                continue
            start_date = entry.get("startDate")
            if not isinstance(start_date, str):
                incomplete = True
                continue
            if start_date != day:
                continue
            issue = entry.get("issue")
            issue_id = issue.get("id") if isinstance(issue, dict) else None
            worklog_id = entry.get("tempoWorklogId")
            if not isinstance(issue_id, int) or not isinstance(worklog_id, int):
                incomplete = True
                continue
            issue_ids.add(issue_id)
            own[worklog_id] = _normalize_tempo_payload(entry)
        if len(results) < TEMPO_BULK_PAGE_SIZE:
            return issue_ids, own, incomplete
    return issue_ids, own, True


def _search_issues(server: str, jql: str, auth_header: str) -> Iterator[dict]:
    """Yield every issue matching `jql`, with only its ID and key.

    Raises when a page fails or the result ends without its last page, after
    yielding the issues found so far.
    """
    params = {"jql": jql, "fields": "key", "maxResults": SEARCH_PAGE_SIZE}
    seen: set[str] = set()
    while True:
        qs = urllib.parse.urlencode(params)
        req = urllib.request.Request(
            f"{server}/rest/api/3/search/jql?{qs}",
            headers={"Accept": "application/json"},
        )
        req.add_unredirected_header("Authorization", auth_header)
        with open_with_retry(req, timeout=HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        issues = data.get("issues") if isinstance(data, dict) else None
        if not isinstance(issues, list):
            raise ValueError("Jira search page has no issue list")
        for issue in issues:
            key = issue.get("key") if isinstance(issue, dict) else None
            if not isinstance(key, str) or not _ISSUE_KEY_RE.fullmatch(key):
                raise ValueError("Jira search returned an invalid issue")
            yield issue
        if data.get("isLast") is True:
            return
        token = data.get("nextPageToken")
        if not isinstance(token, str) or not token or token in seen:
            raise ValueError("Jira search ended before its last page")
        seen.add(token)
        params["nextPageToken"] = token


def _discover_native_worklog_issues(
    server: str, day: str, auth_header: str
) -> tuple[set[str], bool]:
    """Search Jira's worklog index for native worklog candidates."""
    jql = f'worklogAuthor = currentUser() AND worklogDate = "{day}"'
    keys: set[str] = set()
    try:
        for issue in _search_issues(server, jql, auth_header):
            keys.add(issue["key"])
    except (OSError, ValueError, IncompleteRead):
        return keys, True
    return keys, False


def _resolve_issue_ids_to_keys(
    server: str, issue_ids: Iterable[int], auth_header: str
) -> tuple[list[str], list[int]]:
    """Resolve Jira issue IDs to keys with one search per batch of IDs.

    Tempo's bulk worklogs response only gives numeric IDs; this turns them
    into the human-readable keys the rest of the pipeline uses. Jira rejects
    a search (400) or drops rows for IDs that are deleted, hidden or not yet
    indexed, so IDs without a row are looked up one by one. Any other batch
    failure fails the batch's missing IDs without further requests.

    Returns (resolved_keys, failed_ids), so the caller can surface 'we know
    you logged time on N issues but couldn't enumerate M of them'."""
    ids = list(issue_ids)
    keys: list[str] = []
    failed: list[int] = []
    for start in range(0, len(ids), SEARCH_PAGE_SIZE):
        batch = ids[start : start + SEARCH_PAGE_SIZE]
        found: dict[str, str] = {}
        look_up_missing = True
        try:
            jql = f"id in ({','.join(map(str, batch))})"
            for issue in _search_issues(server, jql, auth_header):
                found[str(issue.get("id"))] = issue["key"]
        except (OSError, ValueError, IncompleteRead) as exc:
            if not isinstance(exc, urllib.error.HTTPError) or exc.code != 400:
                look_up_missing = False
                print(
                    "topic-time worklogs: Jira issue id search failed: "
                    f"{type(exc).__name__}",
                    file=sys.stderr,
                )
        for iid in batch:
            key = found.get(str(iid))
            if key is None and look_up_missing:
                key = _fetch_issue_key(server, iid, auth_header)
            if key is None:
                failed.append(iid)
            else:
                keys.append(key)
    return keys, failed


def _fetch_issue_key(server: str, iid: int, auth_header: str) -> str | None:
    """Look up one issue ID, or return None after a stderr line on failure."""
    req = urllib.request.Request(
        f"{server}/rest/api/3/issue/{iid}?fields=key",
        headers={"Accept": "application/json"},
    )
    req.add_unredirected_header("Authorization", auth_header)
    try:
        with open_with_retry(req, timeout=HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, ValueError, IncompleteRead) as exc:
        print(
            f"topic-time worklogs: failed to resolve Jira issue id {iid}: "
            f"{type(exc).__name__}",
            file=sys.stderr,
        )
        return None
    key = data.get("key") if isinstance(data, dict) else None
    return key if isinstance(key, str) and _ISSUE_KEY_RE.fullmatch(key) else None


def add_cli_args(parser: argparse.ArgumentParser) -> None:
    parser.epilog = (
        "Environment: JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN; "
        "TEMPO_API_TOKEN is optional except for --day mode."
    )
    parser.add_argument(
        "--issues",
        help="Comma-separated issue keys. With --day, also fetch these issues directly.",
    )
    parser.add_argument(
        "--day",
        metavar="YYYY-MM-DD",
        help="Find worklogs by the authenticated user on this day. Discover "
        "candidate issues via Tempo and Jira search, then filter their worklogs.",
    )
    parser.add_argument(
        "--no-tempo",
        action="store_true",
        help="Skip Tempo enrichment for --issues mode; invalid with --day.",
    )


def run(args: argparse.Namespace) -> int:

    # `--day --no-tempo` is a contradictory combination: --day mode uses
    # Tempo for BOTH issue discovery and per-entry author filtering. The
    # Jira `/worklog` endpoint reports many entries as authored by the
    # "Timesheets by Tempo" service account (not the human worker), so
    # without Tempo enrichment we can't tell whose worklog an entry is —
    # teammate hours on shared tickets would leak in. Reject the
    # combination explicitly rather than silently producing wrong totals.
    if args.day is not None and args.no_tempo:
        print(
            "topic-time worklogs: --day is incompatible with --no-tempo. The "
            "day-mode author filter relies on Tempo enrichment; --no-tempo "
            "would silently let other people's worklogs on shared tickets "
            "into the result. Drop --no-tempo, or use --issues KEY,KEY "
            "instead.",
            file=sys.stderr,
        )
        return 2

    if args.day is None and args.issues is None:
        print("topic-time worklogs: specify --day or --issues", file=sys.stderr)
        return 2
    explicit_keys = []
    if args.issues is not None:
        explicit_keys = [
            key.strip().upper() for key in args.issues.split(",") if key.strip()
        ]
        bad = [key for key in explicit_keys if not _ISSUE_KEY_RE.fullmatch(key)]
        if bad:
            print(
                f"topic-time worklogs: invalid issue key(s) {bad} — must match "
                "^[A-Z][A-Z0-9_]+-\\d+$ (case-insensitive)",
                file=sys.stderr,
            )
            return 2
        if not explicit_keys:
            print("topic-time worklogs: --issues empty", file=sys.stderr)
            return 2

    # Day mode combines Tempo's dated worklog IDs with native Jira candidates.
    # Native candidates still need an exact author and timestamp check.
    day_filter: str | None = None
    my_account_id: str | None = None
    day_incomplete = False
    tempo_worklogs: dict[int, dict] = {}
    if args.day is not None:
        try:
            if dt.date.fromisoformat(args.day).isoformat() != args.day:
                raise ValueError
        except ValueError:
            print(
                f"topic-time worklogs: --day must be YYYY-MM-DD (got {args.day!r})",
                file=sys.stderr,
            )
            return 2
        day_filter = args.day
        # Jira search can find native candidates but not reliably attribute
        # shadow worklogs to the human Tempo author.
        tempo_token = (os.environ.get("TEMPO_API_TOKEN") or "").strip()
        if not tempo_token:
            print(
                "topic-time worklogs: --day mode requires TEMPO_API_TOKEN — it "
                "needs Tempo's bulk worklog data to identify the human "
                "authors of Tempo entries.",
                file=sys.stderr,
            )
            return 2
        server, login, token = _resolve_auth_config()
        auth_header = "Basic " + base64.b64encode(
            f"{login}:{token}".encode("utf-8")
        ).decode("ascii")
        try:
            my_account_id = _fetch_my_account_id(server, auth_header)
        except _MyselfAuthError as exc:
            print(
                f"topic-time worklogs: Jira /myself rejected credentials ({exc}). "
                "Check JIRA_BASE_URL, JIRA_EMAIL, and JIRA_API_TOKEN.",
                file=sys.stderr,
            )
            return 3
        if my_account_id is None:
            print(
                "topic-time worklogs: could not resolve authenticated user's "
                "accountId from /rest/api/3/myself (transient transport or "
                "parse failure — your token may still be valid; retry).",
                file=sys.stderr,
            )
            return 4
        tempo_auth_header = f"Bearer {tempo_token}"
        try:
            issue_ids, tempo_worklogs, day_incomplete = _discover_tempo_worklogs(
                day_filter,
                my_account_id,
                tempo_auth_header,
            )
        except urllib.error.HTTPError as e:
            print(
                f"topic-time worklogs: Tempo bulk fetch failed: HTTP {e.code}",
                file=sys.stderr,
            )
            return 4
        except (OSError, ValueError, IncompleteRead) as e:
            print(
                f"topic-time worklogs: Tempo bulk fetch failed: {type(e).__name__}",
                file=sys.stderr,
            )
            return 4
        if day_incomplete:
            print(
                "topic-time worklogs: Tempo returned incomplete author or worklog data",
                file=sys.stderr,
            )
        keys, failed_resolve = _resolve_issue_ids_to_keys(
            server, sorted(issue_ids), auth_header
        )
        if failed_resolve:
            print(
                f"topic-time worklogs: {len(failed_resolve)} issue ID(s) could "
                "not be resolved to keys; their worklogs are missing "
                "from this run's output.",
                file=sys.stderr,
            )
        native_keys, native_failed = _discover_native_worklog_issues(
            server, day_filter, auth_header
        )
        if native_failed:
            print(
                "topic-time worklogs: native Jira worklog search was incomplete",
                file=sys.stderr,
            )
        else:
            print(
                "topic-time worklogs: Jira search can omit recently logged native entries "
                "until its index updates; add known issue keys with --issues",
                file=sys.stderr,
            )
        day_incomplete = day_incomplete or native_failed or bool(failed_resolve)
        keys = sorted({key.upper() for key in (*keys, *native_keys, *explicit_keys)})
    else:
        keys = list(dict.fromkeys(explicit_keys))
        server, login, token = _resolve_auth_config()
        auth_header = "Basic " + base64.b64encode(
            f"{login}:{token}".encode("utf-8")
        ).decode("ascii")

    result: dict = {}
    for key in keys:
        try:
            result[key] = fetch_all_worklogs(server, key, auth_header)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                print(
                    f"topic-time worklogs: auth rejected ({e.code}). Check "
                    "JIRA_BASE_URL, JIRA_EMAIL, and JIRA_API_TOKEN.",
                    file=sys.stderr,
                )
                return 3
            raise

    # Capture per-issue fetch failures BEFORE the day-mode filters might
    # drop the affected entries (e.g. on `total == 0` after filtering an
    # errored payload). If we deferred this to after the filters, a real
    # transport failure could be silently swallowed and the run would
    # exit 0 with stale/partial data. The set of `(key, reason)` is what
    # the final exit-code decision uses.
    failed_keys: list[tuple[str, str]] = [
        (k, v["error"])
        for k, v in result.items()
        if isinstance(v, dict) and "error" in v
    ]

    tempo_token = (os.environ.get("TEMPO_API_TOKEN") or "").strip()
    if day_filter is None and tempo_token and not args.no_tempo:
        tempo_auth_header = f"Bearer {tempo_token}"
        try:
            enrich_with_tempo(result, tempo_auth_header)
        except Exception as e:  # noqa: BLE001 — Jira data must still emit
            print(
                f"topic-time worklogs: tempo enrichment aborted by unexpected "
                f"{type(e).__name__}. Jira-side data still emitted.",
                file=sys.stderr,
            )

    if day_filter is not None:
        unmatched = set(tempo_worklogs)
        for payload in result.values():
            kept = []
            for entry in payload.get("worklogs") or []:
                tempo_id = entry.get("tempo_id")
                if tempo_id in unmatched:
                    _attach_tempo(entry, tempo_worklogs[tempo_id])
                    unmatched.remove(tempo_id)
                    kept.append(entry)
                elif (
                    tempo_id is None
                    and entry.get("author_account_id") == my_account_id
                    and isinstance(entry.get("started"), str)
                    and entry["started"][:10] == day_filter
                ):
                    kept.append(entry)
            payload["worklogs"] = kept
            payload["total"] = len(kept)
        if unmatched:
            print(
                f"topic-time worklogs: {len(unmatched)} discovered Tempo worklog(s) "
                "missing from Jira's results",
                file=sys.stderr,
            )
        day_incomplete = day_incomplete or bool(unmatched)
        result = {k: v for k, v in result.items() if v["total"] or "error" in v}

    json.dump(result, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")

    if failed_keys:
        for k, reason in failed_keys:
            print(f"topic-time worklogs: {k}: {reason}", file=sys.stderr)
        return 4
    if day_incomplete:
        # Output was truncated relative to the discovered issue set —
        # surface non-zero so callers don't treat partial data as
        # complete. The per-ID warning was already printed earlier.
        return 4
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="topic-time worklogs",
        description="Fetch full worklog history for Jira issues via paginated REST.",
    )
    add_cli_args(parser)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
