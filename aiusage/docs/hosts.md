# Hosts that share a home directory

Readers report `source_anchors` from the real session-store path and a sample of its session files. Codex also includes each sampled file’s inode, so an ordinary copy at the same path can have its own identity. OpenCode uses the database path and its oldest message times. An empty store reports no anchors.

- Overlapping anchors associate hosts with a source. The first reporting host owns the source, and matching scans can share that owner’s rows.
- A complete scan with usage can claim the source for that sync. A later complete scan with matching usage is reported as `same source`. If a later complete scan has different totals, sync checks whether the logs simply grew between the scans. When no total dropped, it rescans the two hosts in turn, which can add up to two reader runs. If the scans match or keep growing in step, it is one shared store and is counted once under its owner. Otherwise the later host stores its rows under its own name. If a rescan fails, the later host's usage is not stored, sync exits 1, and the next sync tries again. A partial scan keeps the established ownership even when its counts differ. A matching complete scan can clear older provisional copies it covers.
- A host whose anchors stop overlapping because it got a different store can store rows under its own name again. Anchors and owners are kept in the `source_hosts` table.

Usage from the [session archive](accounting.md#session-archive) is matched by request instead, so a session copied to several hosts counts once. Give a host the same name in aiusage and session-archive. Otherwise a host that you add to aiusage after its archived usage was stored under another name is counted under both.

Hosts already stored separately stay separate, even if an earlier version split one growing store between them. Sync never merges their rows.

`aiusage dedupe-hosts` lists matching historical rows when the source records identify which host owns both copies. `dedupe-hosts --apply` removes the identified duplicate usage and its shape row. Identical counts alone are insufficient evidence of a shared store.
