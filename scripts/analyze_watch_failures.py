#!/usr/bin/env python3
"""Classify watch source failures from a journal, read-only.

Answers WATCH-OPS-001 (#21): why captures fail. The journal's
source_receipt events are classified by two observable signatures:

- post-stall: the receipt follows a scheduler gap longer than 600
  seconds. The scheduler only stalls that long when the host process
  itself was suspended (system sleep). The tick that runs on resume
  fails before the network stack is back.
- on-cadence: the scheduler kept its interval; both sources were
  unreachable simultaneously while the host was awake (local network
  drop).

A failure with an HTTP status would be a source-side answer; none has
ever been observed (every captured receipt is HTTP 200). Usage:

    python scripts/analyze_watch_failures.py JOURNAL.sqlite3 [--gap 600]

Reads only; never writes, never opens the journal for write.
"""
import argparse
import bisect
import json
import sqlite3
from collections import Counter
from datetime import datetime, timedelta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('journal')
    parser.add_argument('--gap', type=int, default=600,
                        help='scheduler stall in seconds that marks a suspended host (default 600)')
    args = parser.parse_args()

    db = sqlite3.connect(f'file:{args.journal}?mode=ro', uri=True)
    cur = db.cursor()
    receipts = []
    for at, payload in cur.execute(
            "select at, payload from watch_events where kind='source_receipt' order by seq"):
        receipts.append((datetime.fromisoformat(at), json.loads(payload)))
    starts = sorted(datetime.fromisoformat(at) for (at,) in
                    cur.execute("select at from watch_events where kind='scheduler_started'"))

    statuses = Counter((r['outcome'], r['http_status']) for _, r in receipts)
    fails = [t for t, r in receipts if r['outcome'] != 'captured']
    post_stall = on_cadence = 0
    for t in fails:
        i = bisect.bisect_left(starts, t)
        gap = (starts[i] - starts[i - 1]).total_seconds() if 0 < i < len(starts) else 0
        if gap > args.gap:
            post_stall += 1
        else:
            on_cadence += 1

    # Cluster failures into episodes: a gap over 30 minutes starts a new one.
    episodes = []
    if fails:
        start = prev = fails[0]
        for t in fails[1:]:
            if t - prev > timedelta(minutes=30):
                episodes.append((start, prev))
                start = t
            prev = t
        episodes.append((start, prev))

    both = sum(1 for t, r in receipts if r['outcome'] == 'unavailable')
    captured = sum(1 for _, r in receipts if r['outcome'] == 'captured')
    print(json.dumps({
        'journal': args.journal,
        'receipts': len(receipts),
        'captured': captured,
        'failed': both,
        'capture_rate': round(captured / len(receipts), 4) if receipts else None,
        'outcome_status_counts': {f'{o}/{s}': c for (o, s), c in statuses.items()},
        'failed_after_stall': post_stall,
        'failed_on_cadence': on_cadence,
        'distinct_failure_episodes': len(episodes),
        'longest_episode_minutes': round(max((e - s).total_seconds() / 60 for s, e in episodes), 1) if episodes else 0,
    }, indent=2, default=str))


if __name__ == '__main__':
    main()
