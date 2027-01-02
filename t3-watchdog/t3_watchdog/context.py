"""T3 Code execution-context detection using non-secret environment variables."""

from __future__ import annotations

import os
from typing import Mapping

# Presence-only check on non-secret variables.
# T3_ACP_MCP_AUTHORIZATION is intentionally never inspected or logged.
NON_SECRET_T3_VARS = (
    "T3CODE_THREAD_ID",
    "T3_ACP_MCP_ENDPOINT",
    "T3_ACP_MCP_NODE",
    "T3CODE_DESKTOP_HOST_SCOPE",
    "T3CODE_LISTENER_OWNER",
)


def active_vars(environ: Mapping[str, str] | None = None) -> list[str]:
    """Return non-secret T3 Code environment variable names currently set."""
    env = os.environ if environ is None else environ
    return [name for name in NON_SECRET_T3_VARS if env.get(name)]


def in_t3_context(environ: Mapping[str, str] | None = None) -> bool:
    """Return True when the current process runs inside a T3 Code context."""
    return bool(active_vars(environ))


def detect_report(environ: Mapping[str, str] | None = None) -> dict[str, object]:
    """Return a secret-free status payload describing T3 Code detection."""
    present = active_vars(environ)
    return {
        "in_t3_context": bool(present),
        "matched_vars": present,
    }
