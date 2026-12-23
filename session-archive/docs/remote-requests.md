# Remote requests

## S3 ledger

Sync lists each host's objects once and uses that listing for both the push and the S3→local pass. `s3-ledger/` in the data folder remembers, per bucket and host, the ETag, size and modification time of each object that a HEAD verified, with its uncompressed size and SHA-256. File names hold a hash of the endpoint and bucket. The entries name session paths, so keep the folder private.

Sync skips an object's HEAD only when the listing still matches its entry and the mirrored file has the recorded size and digest. Anything else is checked with a HEAD, including a missing or damaged ledger, a failed listing and a provider that omits ETags. OpenCode snapshots are always checked. An object missing from the listing also gets a HEAD before its upload, because another machine may have uploaded it since.

To check every object again, delete `s3-ledger/`. That costs one HEAD per object and nothing else.

## S3 throttling

HEAD, GET and LIST wait and retry up to four times after HTTP 429 or 503, with growing, randomized waits. `Retry-After` is honored up to 30 seconds; a longer one ends the retries. A throttled upload is repeated only if a new HEAD shows the object unchanged. After one request runs out of retries, others of the same kind fail without waiting until one succeeds.

## SSH connections

Commands for one host share a connection through a control socket in a private temporary folder. It closes when sync ends. Sharing is skipped when the `ssh` command or your SSH config already sets connection sharing, when no socket folder short enough for a socket path can be created, or when the first connection fails. Each command then connects on its own.
