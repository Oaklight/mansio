"""Queue factory for the hot-path study.

``mansio`` resolves ``mansio_v1`` from ``PYTHONPATH`` so the identical harness
can run against the frozen original source tree and the optimized tree.
``*_tuned`` baselines receive the same generally applicable tuning the
optimized Mansio path gets (read-only idle probe before taking the write lock);
WAL, ``synchronous=FULL``, connection reuse, jittered ``BEGIN IMMEDIATE``
retry, and indexes are already identical in the frozen baselines.
"""

from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from mansio_v1.scheduler import MailboxQueue, Task
from research.minqueue_baseline.baseline_queue import MinimalQueueB
from research.overlap_fairness import fair_sqlite as _fair_mod
from research.overlap_fairness import protocols as _proto_mod
from research.overlap_fairness.fair_sqlite import FairSqlitePollingQueue
from research.overlap_fairness.protocols import MinimalProjectQueue

PROTOCOLS = (
    "mansio",
    "minimal_project",
    "fair_sqlite",
    "minimal_project_tuned",
    "fair_sqlite_tuned",
)


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


_READY = (
    "NOT EXISTS (SELECT 1 FROM json_each(t.deps) AS j "
    "LEFT JOIN {table} AS d ON d.id = j.value "
    "WHERE d.status IS NULL OR d.status != 'acked')"
)


def _probe(conn: sqlite3.Connection, table: str, project: str, now: int) -> bool:
    """Read-only check: is there anything to claim or recover for *project*?"""
    row = conn.execute(
        f"SELECT 1 FROM {table} AS t WHERE t.project = ? AND t.status = 'claimed' "
        "AND t.lease_until_ms IS NOT NULL AND t.lease_until_ms <= ? LIMIT 1",
        (project, now),
    ).fetchone()
    if row is not None:
        return True
    row = conn.execute(
        f"SELECT 1 FROM {table} AS t WHERE t.project = ? AND t.status = 'pending' "
        f"AND {_READY.format(table=table)} LIMIT 1",
        (project,),
    ).fetchone()
    return row is not None


class FairSqliteTuned(FairSqlitePollingQueue):
    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        if project_id is not None:
            conn = self.pool.conn()
            if not _probe(conn, self.TABLE, project_id, _now_ms()):
                return None
        return super().claim(agent_id, project_id)


class MinimalProjectTuned(MinimalProjectQueue):
    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        if project_id:
            if not _probe(self._queue().conn, "tasks_b", project_id, _now_ms()):
                return None
        return super().claim(agent_id, project_id)


def make_queue(protocol: str, db_path: str, *, lease_ms: int = 5000) -> Any:
    if protocol == "mansio":
        return MailboxQueue(Path(db_path), lease_ms=lease_ms)
    if protocol == "minimal_project":
        return MinimalProjectQueue(db_path, lease_ms=lease_ms)
    if protocol == "fair_sqlite":
        return FairSqlitePollingQueue(db_path, lease_ms=lease_ms)
    if protocol == "minimal_project_tuned":
        return MinimalProjectTuned(db_path, lease_ms=lease_ms)
    if protocol == "fair_sqlite_tuned":
        return FairSqliteTuned(db_path, lease_ms=lease_ms)
    raise ValueError(protocol)


def warm(queue: Any) -> None:
    fn = getattr(queue, "warmup", None)
    if callable(fn):
        fn()
    else:
        queue._mbox()  # MailboxQueue thread-local connection + schema check


def seed_history(protocol: str, queue: Any, db_path: str, n: int) -> None:
    """Bulk-insert *n* terminal acked rows (project ``hist``) as a test fixture."""
    if n <= 0:
        return
    warm(queue)
    now = _now_ms()
    conn = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    try:
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("BEGIN IMMEDIATE")
        if protocol == "mansio":
            rows = (
                (f"h{i}", "hist", "hist", '{"title":"h","payload":{},"requires":[]}', now, now, now)
                for i in range(n)
            )
            conn.executemany(
                "INSERT INTO mailbox_messages (id, recipient, sender, body, status, revision, "
                "attempt, fence, claim_owner, claimed_at_ms, lease_until_ms, acked_at_ms, result, "
                "created_at_ms, updated_at_ms) VALUES (?,?,?,?,'acked',3,1,1,'hist',?,NULL,?,'ok',?,?)",
                ((a, b, c, d, now, now, now, now) for a, b, c, d, *_ in rows),
            )
        elif protocol.startswith("minimal_project"):
            conn.executemany(
                "INSERT INTO tasks_b (id, idempotency_key, project, deps, payload, status, owner, "
                "lease_until_ms, fence, attempt, result, created_at_ms, updated_at_ms) "
                "VALUES (?,?,?,'[]','{}','acked','hist',NULL,1,1,'ok',?,?)",
                ((f"h{i}", f"h{i}", "hist", now, now) for i in range(n)),
            )
        else:
            conn.executemany(
                "INSERT INTO fair_polling_tasks (id, project, deps, payload, status, owner, "
                "lease_until_ms, revision, fence, attempt, result, claimed_at_ms, acked_at_ms, "
                "created_at_ms, updated_at_ms) VALUES (?,?,'[]','{}','acked','hist',NULL,3,1,1,'ok',"
                "?,?,?,?)",
                ((f"h{i}", "hist", now, now, now, now) for i in range(n)),
            )
        conn.execute("COMMIT")
    finally:
        conn.close()


class _TimeShim:
    """Proxy for the ``time`` module that records retry sleeps (lock waits)."""

    def __init__(self, stats: "LockStats") -> None:
        self._stats = stats

    def sleep(self, seconds: float) -> None:
        t0 = time.perf_counter()
        time.sleep(seconds)
        self._stats.record(time.perf_counter() - t0)

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


class LockStats:
    """Counts jittered ``BEGIN IMMEDIATE`` retry sleeps in every queue module."""

    def __init__(self) -> None:
        import threading

        self._lock = threading.Lock()
        self.retries = 0
        self.wait_s = 0.0
        self._patched: list[Any] = []

    def record(self, dt: float) -> None:
        with self._lock:
            self.retries += 1
            self.wait_s += dt

    def install(self) -> None:
        import research.minqueue_baseline.baseline_queue as bq

        mods = [bq, _fair_mod, _proto_mod]
        mods.append(sys.modules["mansio_v1.mailbox"])
        for mod in mods:
            self._patched.append((mod, mod.time))
            mod.time = _TimeShim(self)  # type: ignore[attr-defined]

    def uninstall(self) -> None:
        for mod, orig in self._patched:
            mod.time = orig
        self._patched.clear()

    def snapshot(self) -> dict[str, float]:
        return {"lock_retry_sleeps": self.retries, "lock_wait_ms": self.wait_s * 1000.0}
