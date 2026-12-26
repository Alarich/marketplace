"""A synthetic archive of one harness, indexed and read in this process.

With one harness the scanner runs here and not in a worker process, which is
faster and lets devtools/coverage and devtools/mutate see it.
"""

from __future__ import annotations

import contextlib
import gzip
import io
import json
import sqlite3
from pathlib import Path
from typing import Any, NamedTuple

from test_session_analyzer_flow import load_analyzer

HARNESSES = ("claude-code", "pi", "codex", "copilot", "opencode")
RULES = {"rules": [{"pattern": "/work/alpha", "label": "alpha"}], "default": "misc"}


class Done(NamedTuple):
    code: int
    out: str
    err: str


class Archive:
    def __init__(self, folder: Path, harness: str) -> None:
        self.folder, self.harness = folder, harness
        self.root, self.data = folder / "archive", folder / "data"
        self.config = folder / "config.json"
        projects = folder / "projects.json"
        projects.write_text(json.dumps(RULES), encoding="utf-8")
        self.settings: dict[str, Any] = {
            "archive_root": str(self.root),
            "data_dir": str(self.data),
            "projects": str(projects),
            "harnesses": {name: {"enabled": name == harness} for name in HARNESSES},
        }
        self.configure()
        self.tool = load_analyzer()

    def configure(self, **settings: Any) -> None:
        self.settings.update(settings)
        self.config.write_text(json.dumps(self.settings), encoding="utf-8")

    def path(self, name: str, host: str = "example") -> Path:
        """Where a log of this harness belongs."""
        base = self.root / "hosts" / host
        if self.harness == "claude-code":
            return base / "projects" / name
        return base / "harnesses" / self.harness / "sessions" / name

    def write(self, name: str, *lines: Any, host: str = "example") -> Path:
        """Write a log. A string is a line as it is, everything else a record."""
        path = self.path(name, host)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "".join(
            (line if isinstance(line, str) else json.dumps(line)) + "\n"
            for line in lines
        ).encode()
        path.write_bytes(gzip.compress(body) if name.endswith(".gz") else body)
        return path

    def run(self, command: str, *args: str) -> Done:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.tool.main([command, "--config", str(self.config), *args])
        return Done(code, out.getvalue(), err.getvalue())

    def sync(self, *args: str) -> Done:
        done = self.run("sync", *args)
        assert done.code == 0, done.err
        return done

    def rows(self, sql: str, *values: Any) -> list[tuple[Any, ...]]:
        with contextlib.closing(sqlite3.connect(self.data / "sessions.db")) as conn:
            return conn.execute(sql, values).fetchall()

    def records(self, sql: str, *values: Any) -> list[dict[str, Any]]:
        with contextlib.closing(sqlite3.connect(self.data / "sessions.db")) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, values)]

    def session(self, sid: str, host: str = "example") -> dict[str, Any]:
        """A session row without empty counters and what differs on every run."""
        (row,) = self.records(
            "SELECT * FROM sessions WHERE session_id=? AND host=?", sid, host
        )
        assert row["harness"] == self.harness
        for name in ("session_id", "host", "harness", "cwd", "updated_at"):
            del row[name]
        return {name: value for name, value in row.items() if value}

    def day(self, date: str, project: str, host: str = "example") -> dict[str, Any]:
        """The counters of a day that are not zero."""
        (row,) = self.records(
            "SELECT * FROM daily_metrics WHERE date=? AND project=? AND host=?",
            date,
            project,
            host,
        )
        assert row["harness"] == self.harness
        for name in ("date", "project", "host", "harness", "profile_hash"):
            del row[name]
        return {name: value for name, value in row.items() if value}

    def errors(self) -> list[tuple[Any, ...]]:
        """Day, project, tool, kind and count; signatures only keep them apart."""
        found = self.rows(
            "SELECT date, project, tool, error_kind, SUM(count), "
            "COUNT(DISTINCT signature) FROM error_signatures "
            "GROUP BY date, project, tool, error_kind ORDER BY 1, 2, 3, 4"
        )
        return [
            (*row[:2], "(other)" if row[2].startswith("tool:") else row[2], *row[3:])
            for row in found
        ]

    def commands(self) -> list[tuple[Any, ...]]:
        """Day, name, outcome, reason and times of each shell command."""
        return [
            (*row[:4], json.loads(row[4]))
            for row in self.rows(
                "SELECT date, name, outcome, reason, seconds FROM command_runs "
                "WHERE kind='command' ORDER BY 1, 2, 3, 4"
            )
        ]
