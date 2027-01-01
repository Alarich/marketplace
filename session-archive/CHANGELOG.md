# session-archive changelog

## 0.2.2

- Restores Python 3.9+ compatibility.

## 0.2.1

- Sync keeps one archive per session log, the longer one, and no longer saves a shorter version beside it.

## 0.2.0

- Sync preserves divergent shorter logs privately beside the longer archive without counting a session twice.

## 0.1.3

- Requires Python 3.12 or newer.

## 0.1.2

- Keeps the longer archive of a compressed Codex log that was shortened on this machine, takes the longer of two copies, and no longer counts tool results as sessions.

## 0.1.1

- Syncs every host even if its Claude Desktop copies of SSH sessions disappear during the sync.

## 0.1.0

- Archives the sessions of this machine without setup, and of SSH hosts and the Windows side of WSL on any of them with compressed and archived Codex logs, Claude tool results, prompt histories, Copilot's session store and Antigravity conversations, keeps the fuller copy when a source shrinks, and can prune old local sessions that are safely archived.
