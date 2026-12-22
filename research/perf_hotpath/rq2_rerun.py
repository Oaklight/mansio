#!/usr/bin/env python3
"""H3' replication driver: the unmodified #644 RQ2 runner/workload/metrics with
extra protocols (``*_tuned``) and a selectable ``mansio_v1`` source tree.

``mansio_v1`` is resolved from ``PYTHONPATH`` (first entry) *before* the RQ2
runner is imported, so the runner's own ``sys.path`` insert cannot swap it.
Usage::

    PYTHONPATH=<tree>/src:<this worktree> python3 -m research.perf_hotpath.rq2_rerun \
        --label orig --out raw.json --seeds ... --protocols mansio,minimal_project
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import mansio_v1.mailbox as _mb  # noqa: F401  (pin tree before runner import)
import mansio_v1.scheduler as _sc  # noqa: F401

from research.perf_hotpath.queues import FairSqliteTuned, MinimalProjectTuned
from research.overlap_fairness import protocols as _protocols
from research.rq2_matched_baseline import runner as _runner

_orig_make_queue = _protocols.make_queue


def make_queue(protocol: str, db_path: str, *, lease_ms: int, max_attempts: int = 3):
    if protocol == "minimal_project_tuned":
        return MinimalProjectTuned(db_path, lease_ms=lease_ms, max_attempts=max_attempts)
    if protocol == "fair_sqlite_tuned":
        return FairSqliteTuned(db_path, lease_ms=lease_ms, max_attempts=max_attempts)
    return _orig_make_queue(protocol, db_path, lease_ms=lease_ms, max_attempts=max_attempts)


_runner.make_queue = make_queue


def _sha(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main() -> int:
    argv = sys.argv[1:]
    label = "unlabelled"
    if "--label" in argv:
        i = argv.index("--label")
        label = argv[i + 1]
        del argv[i : i + 2]
    commit = os.environ.get("MANSIO_SOURCE_COMMIT", "unknown")
    _runner._source_provenance = lambda: {  # type: ignore[assignment]
        "source_commit": commit,
        "source_dirty": False,
        "tree_label": label,
        "mansio_v1_file": _mb.__file__,
        "mailbox_sha256": _sha(_mb.__file__),
        "scheduler_sha256": _sha(_sc.__file__),
    }
    rc = _runner.main(argv)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
