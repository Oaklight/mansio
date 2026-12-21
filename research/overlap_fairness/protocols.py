"""Matched RQ2/H2.2 queue adapters used by the fairness experiment.

All adapters expose the minimal interface consumed by
``mansio_v1.scheduler.BipartiteScheduler``:

    add(task) -> str
    claim(agent_id, project_id) -> Task | None
    done(agent_id, task_id, outcome, *, fence=None, claim=None) -> None
    release(agent_id, task_id, *, fence=None, claim=None) -> None
    close() -> None
    snapshot() -> dict

Protocols:
- ``minimal_global``: one minimal SQLite task table, dependencies enforced,
  global FIFO claim ignoring project assignment (unisolated comparator).
- ``minimal_project``: the existing single-table MinimalQueueB from #606,
  dependency/project gated and polled only for the requested project.
- ``fair_sqlite``: independent shared-SQLite polling baseline with per-thread
  connections, atomic claims, expiring leases, fencing, revision checks, and
  dependency/project gating. It is intentionally a strong fair comparator.
- ``mansio``: real ``MailboxQueue`` over ``src/mansio_v1/mailbox.py`` and
  ``src/mansio_v1/scheduler.py``.

No protocol imports model/network code. All state is local SQLite WAL.
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mansio_v1.mailbox import Claim as MailboxClaim
from mansio_v1.scheduler import MailboxQueue, Task
from research.minqueue_baseline.baseline_queue import MinimalQueueB
from research.overlap_fairness.fair_sqlite import FairSqlitePollingQueue
from research.overlap_fairness.workload import serialize_payload

PROTOCOLS = ("minimal_global", "minimal_project", "fair_sqlite", "mansio")


class StaleCompletion(Exception):
    """A completion or release no longer owns a live, fenced claim."""


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _connect(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
    except FileExistsError:
        pass
    conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA busy_timeout = 0")
    return conn


class _ConnectionPool:
    """Thread-affine SQLite connections plus bounded jittered transaction retry."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._local = threading.local()
        self._lock = threading.Lock()
        self._conns: list[sqlite3.Connection] = []
        self._rng = random.Random()

    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = _connect(self.db_path)
            self._local.conn = conn
            with self._lock:
                self._conns.append(conn)
        return conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = self.conn()
        deadline = time.monotonic() + 10.0
        while True:
            try:
                conn.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                message = str(exc).lower()
                if "locked" not in message and "busy" not in message:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(remaining, 0.0005 + self._rng.random() * 0.0015))
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        with self._lock:
            for conn in self._conns:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._conns.clear()


@dataclass(frozen=True, slots=True)
class FairClaim:
    task_id: str
    owner: str
    fence: int
    revision: int
    attempt: int
    payload: str
    lease_until_ms: int

    @property
    def raw(self) -> "FairClaim":
        return self


class _TableQueue:
    """Minimal single-table queue with deps/project gating for RQ2.

    ``honor_project=False`` ignores the requested project and returns the
    globally oldest ready task (minimal unisolated baseline). When true, it
    returns the oldest ready task of the requested project.
    """

    def __init__(
        self,
        db_path: str,
        *,
        lease_ms: int,
        max_attempts: int = 3,
        honor_project: bool = True,
        table: str = "overlap_tasks",
        revision: bool = False,
    ) -> None:
        self.db_path = db_path
        self.lease_ms = lease_ms
        self.max_attempts = max_attempts
        self.honor_project = honor_project
        self.table = table
        self.revision = revision
        self.pool = _ConnectionPool(db_path)
        rev_col = "revision INTEGER NOT NULL DEFAULT 1," if revision else ""
        with self.pool.tx() as conn:
            conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {table} (
                    id TEXT PRIMARY KEY,
                    project TEXT NOT NULL,
                    deps TEXT NOT NULL DEFAULT '[]',
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'claimed', 'acked', 'dead')),
                    owner TEXT,
                    lease_until_ms INTEGER,
                    {rev_col}
                    fence INTEGER NOT NULL DEFAULT 0,
                    attempt INTEGER NOT NULL DEFAULT 0,
                    result TEXT,
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{table}_project "
                f"ON {table}(project, status)"
            )

    def warmup(self) -> None:
        """Open this worker thread's connection before the timed region."""
        self.pool.conn()

    def add(self, task: Task) -> str:
        deps_json = json.dumps(sorted(task.requires))
        payload = serialize_payload(task.payload)
        with self.pool.tx() as conn:
            row = conn.execute(
                f"SELECT project, deps, payload FROM {self.table} WHERE id = ?",
                (task.id,),
            ).fetchone()
            if row is not None:
                if (
                    row["project"] != task.project_id
                    or row["deps"] != deps_json
                    or row["payload"] != payload
                ):
                    raise ValueError(f"conflicting duplicate task id {task.id}")
                return task.id
            now = _now_ms()
            conn.execute(
                f"INSERT INTO {self.table} "
                "(id, project, deps, payload, status, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
                (task.id, task.project_id, deps_json, payload, now, now),
            )
        return task.id

    def _recover(self, conn: sqlite3.Connection, now: int, project: str | None) -> None:
        sql = (
            f"UPDATE {self.table} SET status = CASE WHEN attempt >= ? THEN 'dead' "
            "ELSE 'pending' END, owner = NULL, lease_until_ms = NULL, "
            "updated_at_ms = ? WHERE status = 'claimed' AND lease_until_ms IS NOT NULL "
            "AND lease_until_ms <= ?"
        )
        params: list[Any] = [self.max_attempts, now, now]
        if project is not None:
            sql += " AND project = ?"
            params.append(project)
        conn.execute(sql, params)

    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        ready = (
            "NOT EXISTS (SELECT 1 FROM json_each(t.deps) AS j "
            f"LEFT JOIN {self.table} AS d ON d.id = j.value "
            "WHERE d.status IS NULL OR d.status != 'acked')"
        )
        with self.pool.tx() as conn:
            now = _now_ms()
            scope = project_id if (self.honor_project and project_id) else None
            self._recover(conn, now, scope)
            params: list[Any] = []
            where = "t.status = 'pending'"
            if scope is not None:
                where += " AND t.project = ?"
                params.append(scope)
            row = conn.execute(
                f"SELECT t.* FROM {self.table} AS t WHERE {where} AND {ready} "
                "ORDER BY t.rowid LIMIT 1",
                params,
            ).fetchone()
            if row is None:
                return None
            fence = int(row["fence"]) + 1
            attempt = int(row["attempt"]) + 1
            lease_until = now + self.lease_ms
            if self.revision:
                revision = int(row["revision"]) + 1
                conn.execute(
                    f"UPDATE {self.table} SET status = 'claimed', owner = ?, "
                    "lease_until_ms = ?, fence = ?, attempt = ?, revision = ?, "
                    "updated_at_ms = ? WHERE id = ?",
                    (agent_id, lease_until, fence, attempt, revision, now, row["id"]),
                )
                claim = FairClaim(
                    task_id=str(row["id"]),
                    owner=agent_id,
                    fence=fence,
                    revision=revision,
                    attempt=attempt,
                    payload=str(row["payload"]),
                    lease_until_ms=lease_until,
                )
            else:
                conn.execute(
                    f"UPDATE {self.table} SET status = 'claimed', owner = ?, "
                    "lease_until_ms = ?, fence = ?, attempt = ?, updated_at_ms = ? "
                    "WHERE id = ?",
                    (agent_id, lease_until, fence, attempt, now, row["id"]),
                )
                claim = FairClaim(
                    task_id=str(row["id"]),
                    owner=agent_id,
                    fence=fence,
                    revision=0,
                    attempt=attempt,
                    payload=str(row["payload"]),
                    lease_until_ms=lease_until,
                )
            return Task(
                id=str(row["id"]),
                project_id=str(row["project"]),
                title=str(row["id"]),
                fence=fence,
                payload=json.loads(row["payload"]),
                requires=json.loads(row["deps"]),
                claim=claim,  # type: ignore[arg-type]
            )

    def _validate(self, conn: sqlite3.Connection, claim: Any, now: int) -> sqlite3.Row:
        if not isinstance(claim, FairClaim):
            raise TypeError("claim receipt is required for strict fencing")
        row = conn.execute(
            f"SELECT * FROM {self.table} WHERE id = ?", (claim.task_id,)
        ).fetchone()
        if row is None:
            raise StaleCompletion("missing")
        if row["status"] == "acked" and row["owner"] == claim.owner and row["fence"] == claim.fence:
            return row
        if row["status"] != "claimed" or row["owner"] != claim.owner:
            raise StaleCompletion("owner_or_status")
        if int(row["fence"]) != claim.fence:
            raise StaleCompletion("fence")
        if self.revision and int(row["revision"]) != claim.revision:
            raise StaleCompletion("revision")
        if row["lease_until_ms"] is None or now >= int(row["lease_until_ms"]):
            raise StaleCompletion("lease_expired")
        return row

    def done(
        self,
        agent_id: str,
        task_id: str,
        outcome: str,
        *,
        fence: int | None = None,
        claim: Any = None,
    ) -> None:
        if not isinstance(claim, FairClaim):
            raise TypeError("claim receipt is required for strict fencing")
        if claim.owner != agent_id or claim.task_id != task_id:
            raise PermissionError("claim receipt does not match agent/task")
        if fence is not None and claim.fence != fence:
            raise PermissionError("claim fence does not match")
        with self.pool.tx() as conn:
            now = _now_ms()
            row = self._validate(conn, claim, now)
            if row["status"] == "acked":
                return
            if self.revision:
                conn.execute(
                    f"UPDATE {self.table} SET status = 'acked', result = ?, "
                    "revision = revision + 1, updated_at_ms = ? WHERE id = ?",
                    (outcome, now, task_id),
                )
            else:
                conn.execute(
                    f"UPDATE {self.table} SET status = 'acked', result = ?, "
                    "updated_at_ms = ? WHERE id = ?",
                    (outcome, now, task_id),
                )

    def release(
        self,
        agent_id: str,
        task_id: str,
        *,
        fence: int | None = None,
        claim: Any = None,
    ) -> None:
        if not isinstance(claim, FairClaim):
            raise TypeError("claim receipt is required for strict fencing")
        if claim.owner != agent_id or claim.task_id != task_id:
            raise PermissionError("claim receipt does not match agent/task")
        if fence is not None and claim.fence != fence:
            raise PermissionError("claim fence does not match")
        with self.pool.tx() as conn:
            now = _now_ms()
            row = self._validate(conn, claim, now)
            if row["status"] == "acked":
                raise StaleCompletion("already_acked")
            if self.revision:
                conn.execute(
                    f"UPDATE {self.table} SET status = 'pending', owner = NULL, "
                    "lease_until_ms = NULL, revision = revision + 1, fence = fence + 1, "
                    "updated_at_ms = ? WHERE id = ?",
                    (now, task_id),
                )
            else:
                conn.execute(
                    f"UPDATE {self.table} SET status = 'pending', owner = NULL, "
                    "lease_until_ms = NULL, updated_at_ms = ? WHERE id = ?",
                    (now, task_id),
                )

    def snapshot(self) -> dict[str, Any]:
        with self.pool.tx() as conn:
            rows = conn.execute(f"SELECT status, attempt FROM {self.table}").fetchall()
        statuses: dict[str, int] = {}
        attempts: dict[str, int] = {}
        for row in rows:
            statuses[str(row["status"])] = statuses.get(str(row["status"]), 0) + 1
            attempts[str(int(row["attempt"]))] = attempts.get(str(int(row["attempt"])), 0) + 1
        return {
            "table": self.table,
            "rows": len(rows),
            "status_counts": statuses,
            "attempt_counts": attempts,
            "max_attempt": max((int(r["attempt"]) for r in rows), default=0),
            "dead_letters": statuses.get("dead", 0),
            "redelivered_tasks": sum(v for k, v in attempts.items() if int(k) > 1),
        }

    def close(self) -> None:
        self.pool.close()


class MinimalProjectQueue:
    """Adapter around the reviewed #606 single-table MinimalQueueB."""

    def __init__(self, db_path: str, *, lease_ms: int, max_attempts: int = 3) -> None:
        self.db_path = db_path
        self.lease_ms = lease_ms
        self.max_attempts = max_attempts
        self._local = threading.local()
        self._lock = threading.Lock()
        self._closables: list[MinimalQueueB] = []
        self._requires: dict[str, list[str]] = {}
        # Create/validate schema in the setup thread.
        self._queue()

    def _queue(self) -> MinimalQueueB:
        q = getattr(self._local, "q", None)
        if q is None:
            q = MinimalQueueB(self.db_path, max_attempts=self.max_attempts)
            self._local.q = q
            with self._lock:
                self._closables.append(q)
        return q

    def warmup(self) -> None:
        """Initialize this worker's MinimalQueueB connection/schema check."""
        self._queue()

    def add(self, task: Task) -> str:
        self._requires[task.id] = list(task.requires)
        self._queue().enqueue(
            task.id,
            task.project_id,
            serialize_payload(task.payload),
            idempotency_key=task.id,
            deps=task.requires,
        )
        return task.id

    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        projects = [project_id] if project_id else None
        claim = self._queue().claim(agent_id, lease_ms=self.lease_ms, projects=projects)
        if claim is None:
            return None
        payload = json.loads(claim.payload)
        return Task(
            id=claim.task_id,
            project_id=str(payload["project"]),
            title=claim.task_id,
            fence=claim.fence,
            payload=payload,
            requires=list(self._requires.get(claim.task_id, [])),
            claim=claim,  # type: ignore[arg-type]
        )

    def done(
        self,
        agent_id: str,
        task_id: str,
        outcome: str,
        *,
        fence: int | None = None,
        claim: Any = None,
    ) -> None:
        if claim is None:
            raise TypeError("claim receipt is required for strict fencing")
        if claim.owner != agent_id or claim.task_id != task_id:
            raise PermissionError("claim receipt does not match agent/task")
        if fence is not None and claim.fence != fence:
            raise PermissionError("claim fence does not match")
        try:
            self._queue().ack(claim, outcome)
        except Exception as exc:  # noqa: BLE001
            raise StaleCompletion(str(exc)) from exc

    def release(
        self,
        agent_id: str,
        task_id: str,
        *,
        fence: int | None = None,
        claim: Any = None,
    ) -> None:
        if claim is None:
            raise TypeError("claim receipt is required for strict fencing")
        if claim.owner != agent_id or claim.task_id != task_id:
            raise PermissionError("claim receipt does not match agent/task")
        if fence is not None and claim.fence != fence:
            raise PermissionError("claim fence does not match")
        try:
            self._queue().release(claim)
        except Exception as exc:  # noqa: BLE001
            raise StaleCompletion(str(exc)) from exc

    def snapshot(self) -> dict[str, Any]:
        conn = self._queue().conn
        rows = conn.execute("SELECT status, attempt FROM tasks_b").fetchall()
        statuses: dict[str, int] = {}
        attempts: dict[str, int] = {}
        for row in rows:
            statuses[str(row["status"])] = statuses.get(str(row["status"]), 0) + 1
            attempts[str(int(row["attempt"]))] = attempts.get(str(int(row["attempt"])), 0) + 1
        return {
            "table": "tasks_b",
            "rows": len(rows),
            "status_counts": statuses,
            "attempt_counts": attempts,
            "max_attempt": max((int(r["attempt"]) for r in rows), default=0),
            "dead_letters": statuses.get("dead", 0),
            "redelivered_tasks": sum(v for k, v in attempts.items() if int(k) > 1),
        }

    def close(self) -> None:
        with self._lock:
            for q in self._closables:
                try:
                    q.close()
                except sqlite3.Error:
                    pass
            self._closables.clear()


def make_queue(
    protocol: str, db_path: str, *, lease_ms: int, max_attempts: int = 3
) -> Any:
    if protocol == "minimal_global":
        return _TableQueue(
            db_path,
            lease_ms=lease_ms,
            max_attempts=max_attempts,
            honor_project=False,
            table="minimal_global_tasks",
            revision=False,
        )
    if protocol == "minimal_project":
        return MinimalProjectQueue(
            db_path, lease_ms=lease_ms, max_attempts=max_attempts
        )
    if protocol == "fair_sqlite":
        return FairSqlitePollingQueue(
            db_path, lease_ms=lease_ms, max_attempts=max_attempts
        )
    if protocol == "mansio":
        if max_attempts != 3:
            raise ValueError(
                "MailboxQueue adapter uses Mailbox default max_attempts=3"
            )
        return MailboxQueue(Path(db_path), lease_ms=lease_ms)
    raise ValueError(f"unknown protocol {protocol!r}")


__all__ = [
    "FairClaim",
    "MailboxClaim",
    "PROTOCOLS",
    "StaleCompletion",
    "make_queue",
]
