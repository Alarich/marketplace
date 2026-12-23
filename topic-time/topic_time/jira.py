"""Jira expansion and metadata helpers for topic-time."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from http.client import IncompleteRead
from pathlib import Path

from topic_time.http_retry import MAX_TOTAL_WAIT, open_with_retry

TOOL_ROOT = Path(__file__).resolve().parents[1]

# Strict ticket validator used at the JQL-interpolation boundary. Distinct
# from `_TICKET_KEY_RE`: that one is lowercased and used against archive text /
# branch names; this one is the policy gate before a key is spliced into a
# Jira REST query. Reject anything else loudly.
_TICKET_RE_STRICT = re.compile(r"^[A-Z][A-Z0-9_]+-\d+$")


def _is_ticket_shaped(key: str) -> bool:
    return bool(_TICKET_RE_STRICT.match(key or ""))


# Inflated-session thresholds: a kept session with wall-clock spanning ≥2
# calendar days AND active time >6 hours likely accumulates parent active
# time during long subagent runs, and its `active_min` reads as an upper
# bound on attended work rather than seated time. The renderer surfaces
# these in the ⚠ block so the user can interpret the totals.
INFLATED_WALL_MIN = 2880
INFLATED_ACTIVE_MIN = 360
# Worklogs Jira's issue search embeds per issue. When `worklog.total` exceeds
# this, we fall back to `topic-time worklogs` for the full history.
# Max keys per `jira search?jql=key in (...)` batch — Jira's default
# `maxResults`. Topics with >50 keys chunk into multiple search calls.
JIRA_SEARCH_CHUNK = 50
# Per-request HTTP timeout for Jira REST calls. Matches the existing
# convention in `topic-time/jira_worklogs.py`.
HTTP_TIMEOUT = 30
# Outer bound on the `jira issue list` and `topic-time worklogs` subprocess
# calls. Either getting hung is the failure mode this guards against.
SUBPROCESS_TIMEOUT = 60
# The worklogs helper may also spend this long waiting out Jira rate limits.
WORKLOGS_TIMEOUT = SUBPROCESS_TIMEOUT + MAX_TOTAL_WAIT

# Path to the jira CLI config used only for local REST metadata enrichment.
_JIRA_CONFIG_PATH = Path.home() / ".config/.jira/.config.yml"
_WORKLOGS_CONFIG_PATH: Path | None = None


def configure_worklogs_config(path: Path | None) -> None:
    global _WORKLOGS_CONFIG_PATH
    _WORKLOGS_CONFIG_PATH = path


class JiraConfigError(RuntimeError):
    """Raised when the jira CLI config or `JIRA_API_TOKEN` is missing/malformed.

    Surfaced from credential helpers so callers can degrade gracefully
    (emit a stderr warning, leave `jira_metadata` empty, continue with
    archive-side report only).
    """


def _yaml_value(line: str) -> str:
    """The value of a `key: value` line, without YAML quotes."""
    value = line.split(":", 1)[1].strip()
    if value[:1] in ('"', "'"):
        end = value.find(value[0], 1)
        if end > 0:
            return value[1:end].strip()
    return value


def _read_jira_config() -> tuple[str, str]:
    """Return (server, login) from environment or the local jira CLI config."""
    server = (os.environ.get("JIRA_BASE_URL") or "").strip()
    login = (os.environ.get("JIRA_EMAIL") or "").strip()
    if not server or not login:
        if not _JIRA_CONFIG_PATH.is_file():
            raise JiraConfigError(
                "Jira server/login unavailable; set JIRA_BASE_URL and JIRA_EMAIL"
            )
        try:
            with open(_JIRA_CONFIG_PATH, "r", encoding="utf-8") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not server and stripped.startswith("server:"):
                        server = _yaml_value(stripped)
                    elif not login and stripped.startswith("login:"):
                        login = _yaml_value(stripped)
                    if server and login:
                        break
        except (OSError, UnicodeError) as e:
            raise JiraConfigError(f"cannot read Jira CLI config: {e}") from e
    if not server or not login:
        raise JiraConfigError("Jira server or login missing")
    if not server.lower().startswith("https://"):
        raise JiraConfigError("Jira server must use https")
    server = server.rstrip("/")
    os.environ["JIRA_BASE_URL"] = server
    os.environ["JIRA_EMAIL"] = login
    return server, login


def _read_jira_token() -> str:
    token = os.environ.get("JIRA_API_TOKEN")
    if not token:
        raise JiraConfigError("JIRA_API_TOKEN is not set in the environment")
    return token


def _jira_basic_auth_header(login: str, token: str) -> str:
    raw = f"{login}:{token}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _jira_get(
    server: str, path: str, auth_header: str, params: dict | None = None
) -> dict:
    """Thin GET wrapper for Jira REST. Returns parsed JSON.

    Raises `urllib.error.HTTPError`, `urllib.error.URLError`, `OSError`
    (covers `socket.timeout`, `ConnectionResetError`, etc.),
    `http.client.IncompleteRead`, and `json.JSONDecodeError` unchanged so the caller can decide how to
    degrade (per-request errors at batch granularity are documented as
    "set jira_metadata to {} and continue").
    """
    qs = "?" + urllib.parse.urlencode(params) if params else ""
    url = f"{server}{path}{qs}"
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json"},
    )
    req.add_unredirected_header("Authorization", auth_header)
    with open_with_retry(req, timeout=HTTP_TIMEOUT) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError("Jira response must be a JSON object")
        return data


# ---------------------------------------------------------------------------
# Jira parent expansion + batched metadata fetch
# ---------------------------------------------------------------------------


def expand_jira_parents(
    keys: list[str], parent_by_child: dict[str, str] | None = None
) -> list[str]:
    """Resolve any ticket-shaped key in `keys` to (itself + its Jira subtasks).

    Each key's `jira issue list` result falls into one of five cases:
    MISSING (jira CLI absent) → OK-with-zero (stderr matches
    /no result found/i) → FAILED (other non-zero) → PARSE_MISMATCH (zero
    exit, non-zero rows, zero parsed keys) → OK (happy path). Non-OK cases
    emit one stderr line and leave the keyword set unchanged for that key.
    """
    if shutil.which("jira") is None:
        # MISSING — only emit a note when at least one input is ticket-shaped,
        # otherwise this is a no-op and the warning is noise.
        if any(_is_ticket_shaped(k.upper()) for k in keys):
            print(
                "topic-time: Jira CLI not installed — using free-text keywords only",
                file=sys.stderr,
            )
        return list(keys)

    out: list[str] = []
    seen: set[str] = set()
    for key in keys:
        norm = key.upper()
        if norm not in seen:
            seen.add(norm)
            out.append(key)
        if not _is_ticket_shaped(norm):
            continue
        # Defensive: validate once more before interpolating into the JQL
        # string. The upstream filter already excludes anything that doesn't
        # match `_TICKET_RE_STRICT`, but keeping this gate at the
        # interpolation boundary documents the policy.
        if not _TICKET_RE_STRICT.match(norm):
            continue
        try:
            proc = subprocess.run(
                [
                    "jira",
                    "issue",
                    "list",
                    "--jql",
                    f"parent = {norm}",
                    "--columns",
                    "key",
                ],
                capture_output=True,
                text=True,
                timeout=SUBPROCESS_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            print(
                f"topic-time: Jira subtask expansion could not run for {norm} — "
                "using free-text keywords only",
                file=sys.stderr,
            )
            continue
        stderr_text = proc.stderr or ""
        stdout_text = proc.stdout or ""
        data_rows = [
            ln for ln in stdout_text.splitlines()[1:] if ln.strip()
        ]  # skip header
        parsed_keys = [
            tok.split()[0].strip()
            for tok in data_rows
            if tok.split() and _TICKET_RE_STRICT.match(tok.split()[0].strip())
        ]
        # OK-with-zero: jira exits 1 on empty result sets with this stderr.
        if proc.returncode != 0 and re.search(r"no result found", stderr_text, re.I):
            continue
        if proc.returncode != 0:
            first_err = next((ln for ln in stderr_text.splitlines() if ln.strip()), "")
            print(
                f"topic-time: Jira subtask expansion failed for {norm} — "
                "using free-text keywords only",
                file=sys.stderr,
            )
            if first_err:
                print(f"  {first_err}", file=sys.stderr)
            continue
        if data_rows and not parsed_keys:
            print(
                f"topic-time: Jira returned {len(data_rows)} rows for {norm} "
                "but parser yielded 0 keys — format drift suspected, using "
                "free-text keywords only",
                file=sys.stderr,
            )
            print(f"  {data_rows[0]}", file=sys.stderr)
            continue
        if parsed_keys:
            added = 0
            for k in parsed_keys:
                if parent_by_child is not None:
                    parent_by_child[k.lower()] = norm.lower()
                if k not in seen:
                    seen.add(k)
                    out.append(k)
                    added += 1
            print(
                f"topic-time: Expanded {norm} to {added} subtasks via Jira",
                file=sys.stderr,
            )
    return out


def _extract_adf_text(node) -> str:
    """Walk an Atlassian Document Format node and space-join text leaves."""
    parts: list[str] = []

    def walk(value) -> None:
        if isinstance(value, str):
            parts.append(value)
            return
        if isinstance(value, list):
            for item in value:
                walk(item)
            return
        if isinstance(value, dict):
            if value.get("type") == "text" and isinstance(value.get("text"), str):
                parts.append(value["text"])
            children = value.get("content")
            if isinstance(children, list):
                walk(children)

    walk(node)
    return " ".join(parts).strip()


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def fetch_jira_metadata(
    keys: list[str], server: str, auth_header: str
) -> dict[str, dict]:
    """Batched issue fetch via `/rest/api/3/search?jql=key in (...)`.

    Returns a dict keyed by issue key. Each value has the fields the
    renderer expects (`summary`, `issuetype`, `status`, `parent`,
    `timeSpentSeconds`, `originalEstimateSeconds`, `worklog_total`,
    `worklog_truncated`, `worklogs[]`). Keys whose REST returns nothing
    are simply absent from the map — caller renders `—` for them.
    """
    out: dict[str, dict] = {}
    ticket_keys = [k for k in keys if _is_ticket_shaped(k)]
    if not ticket_keys:
        return out
    fields = "summary,issuetype,status,parent,timetracking,worklog"
    for i in range(0, len(ticket_keys), JIRA_SEARCH_CHUNK):
        chunk = ticket_keys[i : i + JIRA_SEARCH_CHUNK]
        # Defensive — every element is already validated by _is_ticket_shaped.
        safe_keys = [k for k in chunk if _TICKET_RE_STRICT.match(k)]
        if not safe_keys:
            continue
        jql = "key in (" + ",".join(safe_keys) + ")"
        params = {"jql": jql, "fields": fields, "maxResults": JIRA_SEARCH_CHUNK}
        seen_tokens = set()
        issues = []
        while True:
            try:
                payload = _jira_get(
                    server, "/rest/api/3/search/jql", auth_header, params
                )
            except (OSError, ValueError, IncompleteRead) as error:
                print(
                    f"topic-time: Jira metadata page failed ({error}) — keeping earlier issues",
                    file=sys.stderr,
                )
                break
            page_issues = payload.get("issues")
            if not isinstance(page_issues, list):
                print(
                    "topic-time: Jira metadata page has no issue list", file=sys.stderr
                )
                break
            issues.extend(issue for issue in page_issues if isinstance(issue, dict))
            token = payload.get("nextPageToken")
            if payload.get("isLast") or not token:
                break
            if not isinstance(token, str) or token in seen_tokens:
                print(
                    "topic-time: Jira repeated a metadata page token", file=sys.stderr
                )
                break
            seen_tokens.add(token)
            params["nextPageToken"] = token
        for issue in issues:
            key = issue.get("key")
            if not isinstance(key, str) or not key:
                continue
            f = _object(issue.get("fields"))
            tt = _object(f.get("timetracking"))
            wl = _object(f.get("worklog"))
            wl_entries: list[dict] = []
            raw_worklogs = wl.get("worklogs")
            for w in raw_worklogs if isinstance(raw_worklogs, list) else ():
                if not isinstance(w, dict):
                    continue
                wl_entries.append(
                    {
                        "started": w.get("started"),
                        "timeSpent": w.get("timeSpent"),
                        "timeSpentSeconds": w.get("timeSpentSeconds", 0),
                        "comment_text": _extract_adf_text(w.get("comment")),
                    }
                )
            worklog_total = wl.get("total")
            if not isinstance(worklog_total, int) or worklog_total < len(wl_entries):
                worklog_total = len(wl_entries)
            issuetype = _object(f.get("issuetype")).get("name")
            status = _object(f.get("status")).get("name")
            parent = _object(f.get("parent")).get("key")
            out[key] = {
                "summary": f.get("summary") or "",
                "issuetype": issuetype,
                "status": status,
                "parent": parent,
                "timeSpentSeconds": tt.get("timeSpentSeconds", 0) or 0,
                "originalEstimateSeconds": tt.get("originalEstimateSeconds"),
                "worklog_total": worklog_total,
                "worklog_truncated": worklog_total > len(wl_entries),
                "worklogs": wl_entries,
            }
    return out


def fetch_full_worklogs(truncated_keys: list[str]) -> dict[str, dict]:
    """Shell out to `topic-time worklogs --issues K1,K2,...`.

    Returns the parsed JSON keyed by issue key. On timeout or non-zero
    exit, emits one stderr warning and returns `{}` — callers keep their
    existing truncated worklog list. `--no-tempo` saves requests: the
    report uses only the Jira fields of each worklog.
    """
    if not truncated_keys:
        return {}
    bin_path = TOOL_ROOT / "bin" / "topic-time"
    if not bin_path.is_file():
        print(
            "topic-time: worklogs helper missing — keeping truncated worklogs",
            file=sys.stderr,
        )
        return {}
    try:
        cmd = [str(bin_path), "worklogs"]
        if _WORKLOGS_CONFIG_PATH is not None:
            cmd.extend(["--config", str(_WORKLOGS_CONFIG_PATH)])
        cmd.extend(["--no-tempo", "--issues", ",".join(truncated_keys)])
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=WORKLOGS_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(
            "topic-time: worklogs fallback timed out — keeping truncated worklogs",
            file=sys.stderr,
        )
        return {}
    except OSError:
        print(
            "topic-time: could not launch worklogs fallback — keeping truncated worklogs",
            file=sys.stderr,
        )
        return {}
    # `topic-time worklogs` exits 4 on per-issue transport errors but still emits
    # valid (partial) JSON on stdout — keep the successful keys instead of
    # discarding the whole payload. Only treat truly empty / malformed
    # stdout as a complete failure.
    try:
        parsed = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as e:
        print(
            f"topic-time: worklogs returned non-JSON — keeping truncated worklogs ({e})",
            file=sys.stderr,
        )
        return {}
    if proc.returncode != 0:
        first_err = next(
            (ln for ln in (proc.stderr or "").splitlines() if ln.strip()), ""
        )
        successful = sum(
            1
            for v in (parsed or {}).values()
            if isinstance(v, dict) and "error" not in v
        )
        print(
            f"topic-time: worklogs exit={proc.returncode}, "
            f"{successful} key(s) returned good data (per-key failures kept as truncated)",
            file=sys.stderr,
        )
        if first_err:
            print(f"  {first_err}", file=sys.stderr)
    return parsed
