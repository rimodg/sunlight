"""Run one Linux watch service against an explicitly mounted journal directory."""
from __future__ import annotations

from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
from threading import Event

from build_identity import runtime_identity
from watch_capture import policy
from watch_engine import WatchEngine, run_scheduler
from watch_journal import Journal

ROOT = Path(__file__).resolve().parents[1]
DATA = Path("/var/lib/sunlight")
POLICY = Path("/etc/sunlight/source-policy.json")


def run():
    identity = runtime_identity(ROOT)
    if identity["state"] != "packaged_files_match":
        raise ValueError("packaged build manifest required")

    raw_policy = POLICY.read_bytes()
    if hashlib.sha256(raw_policy).hexdigest() != os.environ.get("SUNLIGHT_WATCH_POLICY_SHA256"):
        raise ValueError("source policy digest mismatch")
    source_policy = policy(json.loads(raw_policy))
    interval = int(os.environ.get("SUNLIGHT_WATCH_INTERVAL_SECONDS", "60"))
    if interval < 1:
        raise ValueError("invalid_scheduler_interval")

    stop = Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    os.umask(0o077)

    # Hold this across sleeps as well as ticks. The engine's existing tick lock
    # remains in force for the regular watch CLI.
    lease_flags = os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(DATA / "watch-service.lock", lease_flags, 0o600), "w") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in ("journal.sqlite3", "journal.sqlite3-wal", "journal.sqlite3-shm", "journal.lock"):
            if (DATA / name).is_symlink():
                raise ValueError("symlinked journal file refused")
        journal_path = DATA / "journal.sqlite3"
        # Catch an empty mount or foreign database before the writable opener
        # can initialize a replacement journal.
        with closing(Journal(journal_path, readonly=True)) as previous:
            previous.db.execute("SELECT seq, hash FROM watch_events ORDER BY seq DESC LIMIT 1").fetchone()
        with closing(Journal(journal_path)) as journal:
            engine = WatchEngine(journal, source_policy, interval=interval)
            if identity["git_commit"]:
                engine.build["git_commit"] = identity["git_commit"]
                engine.build["git_commit_basis"] = identity["git_commit_basis"]
            run_scheduler(engine, stop=stop)


def main():
    try:
        run()
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error):
        print("SUNLIGHT watch startup refused; check the packaged build, source policy and journal mount", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
