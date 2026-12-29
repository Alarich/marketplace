"""Create consistent SQLite copies and check the resulting encrypted snapshot."""

import json
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path


def copy(source: Path, target: Path):
    deadline = time.monotonic() + 300

    def progress(_status, _remaining, _pages):
        if time.monotonic() >= deadline:
            raise TimeoutError("busy database")

    if not source.is_file() or source.resolve() != source or not source.stat().st_size:
        raise ValueError("invalid SQLite source")
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live,
        closing(sqlite3.connect(target)) as saved,
    ):
        # backup retries busy pages against the deadline, even when the schema is initially locked.
        live.backup(saved, pages=256, progress=progress)
        if saved.execute(
            "SELECT 1 FROM sqlite_schema WHERE name IN ('knowledge_decisions', 'knowledge_state')"
        ).fetchone():
            raise ValueError("use the application checkpoint and journal recovery")
        if saved.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise ValueError("copy needs a journal")
        if saved.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")


def snapshot_id(rows):
    (summary,) = (row for row in rows if row["message_type"] == "summary")
    number = summary["snapshot_id"]
    if not re.fullmatch("[0-9a-f]{8,64}", number):
        raise ValueError("unrecognized snapshot")
    return number


def verify(stage, sources, rows):
    files = {row["path"]: row["size"] for row in rows if row.get("type") == "file"}
    for source in sources:
        path = stage / Path(source).name
        if not path.is_file() or files.get(str(path)) != path.stat().st_size:
            raise ValueError("missing SQLite copy")


def main(action, stage, data):
    if action == "prepare":
        for index, name in enumerate(data.read_text(encoding="utf-8").splitlines(), 1):
            source = Path(name)
            try:
                copy(source, stage / source.name)
            except (OSError, sqlite3.Error, ValueError) as error:
                reason = getattr(error, "sqlite_errorname", type(error).__name__)
                if isinstance(error, (ValueError, TimeoutError)):
                    reason = str(error)
                sys.exit(
                    f"SQLite backup incomplete at private.sqlite entry {index}. {reason}"
                )
        return
    with data.open(encoding="utf-8") as stream:
        rows = map(json.loads, stream)
        if action == "id":
            print(snapshot_id(rows))
        else:
            sources = (data.parent / "sqlite").read_text(encoding="utf-8").splitlines()
            if action == "preview":
                included = {
                    row["item"]
                    for row in rows
                    if row.get("action") in ("new", "modified", "unchanged")
                }
                for index, source in enumerate(sources, 1):
                    if str(stage / Path(source).name) not in included:
                        sys.exit(
                            f"SQLite export excluded at private.sqlite entry {index}"
                        )
            else:
                verify(stage, sources, rows)


if __name__ == "__main__":
    try:
        main(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]))
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        sys.exit(
            "SQLite backup incomplete. Check sources, integrity, available space and exclusions."
        )
