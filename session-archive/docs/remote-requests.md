# Remote requests

## S3 ledger

Sync lists each host's objects once and uses that listing for both the push and the S3→local pass. `s3-ledger/` in the data folder remembers, per bucket and host, the ETag, size and modification time of each object that a HEAD verified, with its uncompressed size and SHA-256. File names hold a hash of the endpoint and bucket. The entries name session paths, so keep the folder private.

Sync skips an object's HEAD only when the listing still matches its entry and the mirrored file has the recorded size and digest. Anything else is checked with a HEAD, including a missing or damaged ledger, a failed listing and a provider that omits ETags. The latest OpenCode snapshot is always checked. An object missing from the listing also gets a HEAD before its upload, because another machine may have uploaded it since.

To check every object again, delete `s3-ledger/`. That costs one HEAD per object and nothing else.

An existing object without size metadata may be longer than the mirrored file. Sync downloads it once, keeps the longer content and uploads that with metadata.

An object is replaced as damaged only when its complete download, confirmed by a second HEAD, is not valid gzip or does not match its size and digest metadata. Its bytes are first kept beside the mirrored file as `.damaged`, because they may hold lines found nowhere else. A network error, a short download, a changed object or a local disk error stops that upload until the next sync.

A file name that is not valid UTF-8 cannot be an S3 key. Sync mirrors the file locally, uploads the others and warns on every run that this one has no S3 copy.

## OpenCode snapshots

Snapshots, including kept ones, are full copies readable only by you. They include any login tokens in the database.

Before replacing `latest/opencode.db.gz`, sync compares the session, message and part IDs in both databases. If the new one lacks any, or they cannot be compared, the old one is kept beside it as `opencode-kept-<content hash>.db.gz` and uploaded first. A damaged old file is kept locally as `.db.damaged`. When S3 holds a snapshot with no local record that it was compared, sync downloads and compares it the same way before uploading, so two machines that archive the same host into one bucket cost a download per change. A damaged S3 snapshot is kept locally before it is replaced: as `.db.gz` if it still unpacks, else as `.db.damaged`.

`report`, session-analyzer and topic-time read only the latest snapshot, so nothing counts twice. Sessions found only in a kept copy are missing from their reports. Every machine that syncs the same host needs a version that knows these files; older ones report them as unexpected keys.

## S3 throttling

HEAD, GET and LIST wait and retry up to four times after HTTP 429 or 503, with growing, randomized waits. `Retry-After` is honored up to 30 seconds; a longer one ends the retries. A throttled upload is repeated only if a new HEAD shows the object unchanged. After one request runs out of retries, others of the same kind fail without waiting until one succeeds.

## SSH connections

Commands for one host share a connection through a control socket in a private temporary folder. It closes when sync ends. Sharing is skipped when the `ssh` command or your SSH config already sets connection sharing, when no socket folder short enough for a socket path can be created, or when the first connection fails. Each command then connects on its own.
