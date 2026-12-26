# autocleanup

Reclaim temporary space as each Claude Code session ends on Linux.

## Why

Parallel sessions can leave gigabytes of builds, test fixtures and downloads in their scratchpads.

## How it works

The SessionEnd hook takes the project name from the transcript path and checks the session ID. It moves the matching scratchpad to a private temporary directory and starts deletion in the background. A new session can reuse the original path immediately.

## Install

Claude Code on Linux with Python 3.8 or newer

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install autocleanup@ai-dev-tools
```

Start a new session or run `/reload-plugins`.

## Usage

Enabling the plugin activates cleanup immediately. Save anything you want to keep outside the scratchpad **before exiting, clearing or switching sessions**. Resuming a conversation does not restore deleted files.

## Configuration

No configuration. Run `/plugin disable autocleanup@ai-dev-tools` to stop future cleanups.

## Data

Only `/tmp/claude-<uid>/<project>/<session-id>/scratchpad` is eligible. Transcripts, task output beside the scratchpad and other temporary directories stay in place. The hook checks local process environments for the session ID and reads mount information. It stores and sends no records.

## Limits

In a Claude Agent SDK host, ending a turn leaves the session open. Closing the SDK query can trigger cleanup. Archiving a thread only works if the host also ends the session.

Cleanup is best effort. A surviving process advertising the session ID, a mount inside the scratchpad, unsafe directory permissions or an unfamiliar layout can leave files behind. Jobs that discard the ID or hide their environment cannot be detected reliably. A crash or forced shutdown may skip the hook. Keep OS temporary file cleanup enabled as a fallback.

## Development

Run `devtools/validate --plugin autocleanup` and `devtools/smoke --only 05-harnesses` from the marketplace root.
