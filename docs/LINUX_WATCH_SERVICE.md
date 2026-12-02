# Linux watch service

Run one watch container on a Linux host with its SQLite journal on a locally
mounted block volume. On AWS, use an EBS volume attached to the host. The watch
uses SQLite WAL and a local file lock, which require a local filesystem. See
[SQLite WAL](https://sqlite.org/wal.html). Provision and mount the volume before
starting Docker Compose. Create the journal subdirectory on the mounted
filesystem and confirm the mount with `findmnt --target` before start.

The image uses CPython 3.12.14 and the exact wheel-only requirements lock. It
verifies its packaged source and dependency identity at startup, runs as UID
and GID 1000, and exposes no ports. Compose makes the root filesystem and
source policy read-only, with temporary storage for SQLite scratch files.
The journal directory must be writable by UID 1000
for SQLite's WAL and shared-memory sidecars. Grant that account private access
to the directory and make the approved policy readable by the same account.
Use a single service replica. During normal stop, the service finishes the
current tick and closes SQLite, subject to the Compose stop deadline.

## Preserve the chain before moving the writer

1. Rehearse on a private, SQLite-consistent copy. Use SQLite's backup API,
   including when the Mac service is writing. A copy of only the live
   `journal.sqlite3` file can miss WAL transactions. Keep the journal and any
   backup outside the build context.
2. For cutover, stop the Mac writer, take a fresh consistent backup, and keep
   the original. Record the backup's SQLite integrity check, event count, and
   chain head from `watch_journal.Journal.verify()`, using the matching source
   checkout and a read-only journal handle. Copy the backup to the mounted
   Linux directory as `journal.sqlite3`, then check those same values before
   starting the service.
3. Mount the explicitly reviewed source policy used for the intended run.
   Set its expected SHA-256 from the approved copy. The container refuses a
   missing journal, a schema that lacks the watch ledger, or a mismatched
   policy. For an offline rehearsal, seed a separate journal with the
   existing watch CLI and the empty example policy.

From a clean checkout, with the destination and the approved policy supplied:

```sh
export SUNLIGHT_WATCH_DATA_DIR=/mnt/sunlight-block/watch
export SUNLIGHT_WATCH_POLICY=/etc/sunlight/approved-source-policy.json
export SUNLIGHT_WATCH_POLICY_SHA256=YOUR_APPROVED_POLICY_SHA256
export SUNLIGHT_BUILD_COMMIT="$(git rev-parse HEAD)"
docker compose -f deploy/watch/compose.yml up -d --build
docker compose -f deploy/watch/compose.yml logs --tail 30 watch
```

A running container establishes process state. Check the journal for a new
completed scheduler receipt from the packaged build, a preserved prior chain
head, and recent per-source capture receipts. Compare source outcomes as well
as scheduler completions because a tick can finish while a feed is in backoff.
Exercise a restart on the target and repeat these checks. Measure tick
duration, memory, and shutdown against a representative journal before
cutover. The container smoke test uses synthetic data.

For rollback, stop the Linux writer first. If Linux has appended events,
preserve and verify a final backup of the Linux journal before any restart on
the Mac. Resume from the authoritative verified chain so neither host creates
a separate continuation. Keep historical builds available for replay of
packets stamped with their source hashes.

## Container verification

The live Docker test starts with a synthetic journal. It verifies startup
refusals, exclusive writer ownership, graceful shutdown, preserved chain
continuity across container replacement, and a scheduler receipt carrying the
matching source fingerprint. The test passed on Linux arm64 and emulated
Linux amd64. The target-host rehearsal uses a full-size private backup and
measures resource use before the live writer moves.
