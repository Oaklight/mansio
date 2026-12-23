"""A7-batch harness systems (does not modify research/v1_scale).

``mansio_gc0`` / ``mansio_gc2``: the production ``MailboxQueue`` with optional durable group
commit (window 0 ms / 2 ms, max batch 64). ``mansio`` is unchanged (so the same block runs on
the baseline tree, which has no group commit).
"""

from __future__ import annotations

from pathlib import Path

import research.v1_scale.queues as queues

GC_SYSTEMS = {"mansio_gc0": 0.0, "mansio_gc2": 2.0}
_orig_make = queues.make_system


def make_system(name: str, db: Path, lease_ms: int):
    if name not in GC_SYSTEMS:
        return _orig_make(name, db, lease_ms)
    from mansio_v1.groupcommit import GroupCommitConfig
    from mansio_v1.scheduler import MailboxQueue

    system = _orig_make("mansio", db, lease_ms)
    system.queue = MailboxQueue(
        system.db,
        lease_ms=lease_ms,
        group_commit=GroupCommitConfig(window_ms=GC_SYSTEMS[name], max_batch=64),
    )
    return system
