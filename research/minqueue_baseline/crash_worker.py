#!/usr/bin/env python3
"""Subprocess worker that claims one task, records its claim, and sleeps.

The parent sends SIGKILL after the marker file appears, simulating a hard
crash while a lease is held. Run only as part of run_matrix.py crash suite.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "src"
for p in (str(ROOT), str(SRC)):
    if p not in sys.path:
        sys.path.insert(0, p)

from research.minqueue_baseline.protocols import WorkerHandle  # noqa: E402
from research.minqueue_baseline.workload import build_dag  # noqa: E402


def main() -> int:
    protocol, db_path, owner, project, lease_ms_s, marker_path, seed_s = sys.argv[1:8]
    lease_ms = int(lease_ms_s)
    seed = int(seed_s)
    tasks = build_dag(projects=1, chains=1, stages=2, seed=seed)
    handle = WorkerHandle(protocol, db_path, owner, [project], lease_ms, tasks)
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            claim = handle.claim()
            if claim is not None:
                raw = claim.raw
                marker = {
                    "pid": os.getpid(),
                    "task_id": claim.task_id,
                    "owner": claim.owner,
                    "fence": claim.fence,
                    "project": claim.project,
                }
                if hasattr(raw, "revision"):
                    marker["revision"] = raw.revision
                    marker["claimed_at_ms"] = raw.claimed_at_ms
                    marker["lease_until_ms"] = raw.lease_until_ms
                    marker["payload"] = raw.body
                else:
                    marker["lease_until_ms"] = raw.lease_until_ms
                    marker["payload"] = raw.payload
                tmp = marker_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(marker, fh)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, marker_path)
                while True:
                    time.sleep(30)
            time.sleep(0.005)
        return 3
    finally:
        handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
