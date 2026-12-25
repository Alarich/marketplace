# OpenCode snapshots

Snapshots, including kept ones, are full copies readable only by you. They include any login tokens in the database.

Before replacing `latest/opencode.db.gz`, sync compares the session, message and part IDs in both databases. If the new one lacks any, or they cannot be compared, the old one is kept beside it as `opencode-kept-<content hash>.db.gz`. A damaged old file is kept as `.db.damaged`. Other databases work [the same way](coverage.md).

`report`, session-analyzer and topic-time read only the latest snapshot, so nothing counts twice. Sessions found only in a kept copy are missing from their reports.
