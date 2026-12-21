"""Independent fair shared-SQLite polling baseline for RQ2/H2.2.

This implementation is intentionally separate from Mansio's mailbox and from
the minimal global queue. Each worker thread owns one SQLite WAL connection.
``claim`` selects the oldest ready pending row for the requested project in
``BEGIN IMMEDIATE`` and recovers expired leases first. ``done`` and ``release``
require the exact owner, fence, revision, and an unexpired lease. Dependencies
are checked in the same claim transaction.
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

from mansio_v1.scheduler import Task
from research.overlap_fairness.workload import serialize_payload


class StalePollingCompletion(Exception):
    """A fair-polling completion or release lost its live claim."""


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class _PollingPool:
    """Thread-affine SQLite WAL connections plus short jittered lock retry."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._local = threading.local()
        self._lock = threading.Lock()
        self._conns: list[sqlite3.Connection] = []
        self._rng = random.Random()

    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            try:
                fd = os.open(self.db_path, os.O_RDWR | os.O_CREAT, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
            conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA busy_timeout = 0")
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
class FairPollingClaim:
    """Lease/fence/revision receipt for the independent fair polling table."""

    task_id: str
    owner: str
    fence: int
    revision: int
    attempt: int
    lease_until_ms: int

    @property
    def raw(self) -> "FairPollingClaim":
        return self


class FairSqlitePollingQueue:
    TABLE = "fair_polling_tasks"

    def __init__(self, db_path: str, *, lease_ms: int, max_attempts: int = 3) -> None:
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        self.db_path = db_path
        self.lease_ms = lease_ms
        self.max_attempts = max_attempts
        self.pool = _PollingPool(db_path)
        with self.pool.tx() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fair_polling_tasks (
                    id TEXT PRIMARY KEY,
                    project TEXT NOT NULL,
                    deps TEXT NOT NULL DEFAULT '[]',
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'claimed', 'acked', 'dead')),
                    owner TEXT,
                    lease_until_ms INTEGER,
                    revision INTEGER NOT NULL DEFAULT 1,
                    fence INTEGER NOT NULL DEFAULT 0,
                    attempt INTEGER NOT NULL DEFAULT 0,
                    result TEXT,
                    claimed_at_ms INTEGER,
                    acked_at_ms INTEGER,
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fair_polling_project "
                "ON fair_polling_tasks(project, status)"
            )

    def warmup(self) -> None:
        """Open this worker thread's connection before the timed region."""
        self.pool.conn()

    def add(self, task: Task) -> str:
        deps_json = json.dumps(sorted(task.requires))
        payload = serialize_payload(task.payload)
        with self.pool.tx() as conn:
            row = conn.execute(
                f"SELECT project, deps, payload FROM {self.TABLE} WHERE id = ?",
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
                f"INSERT INTO {self.TABLE} "
                "(id, project, deps, payload, status, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
                (task.id, task.project_id, deps_json, payload, now, now),
            )
        return task.id

    def _recover_expired(self, conn: sqlite3.Connection, now: int, project: str | None) -> None:
        sql = (
            f"UPDATE {self.TABLE} SET status = CASE WHEN attempt >= ? THEN 'dead' "
            "ELSE 'pending' END, owner = NULL, lease_until_ms = NULL, "
            "revision = revision + 1, updated_at_ms = ? "
            "WHERE status = 'claimed' AND lease_until_ms IS NOT NULL AND lease_until_ms <= ?"
        )
        params: list[Any] = [self.max_attempts, now, now]
        if project is not None:
            sql += " AND project = ?"
            params.append(project)
        conn.execute(sql, params)

    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        ready = (
            "NOT EXISTS (SELECT 1 FROM json_each(f.deps) AS j "
            f"LEFT JOIN {self.TABLE} AS d ON d.id = j.value "
            "WHERE d.status IS NULL OR d.status != 'acked')"
        )
        with self.pool.tx() as conn:
            now = _now_ms()
            self._recover_expired(conn, now, project_id)
            where = "f.status = 'pending'"
            params: list[Any] = []
            if project_id is not None:
                where += " AND f.project = ?"
                params.append(project_id)
            row = conn.execute(
                f"SELECT f.* FROM {self.TABLE} AS f WHERE {where} AND {ready} "
                "ORDER BY f.rowid LIMIT 1",
                params,
            ).fetchone()
            if row is None:
                return None
            fence = int(row["fence"]) + 1
            attempt = int(row["attempt"]) + 1
            revision = int(row["revision"]) + 1
            lease_until = now + self.lease_ms
            conn.execute(
                f"UPDATE {self.TABLE} SET status = 'claimed', owner = ?, "
                "lease_until_ms = ?, fence = ?, attempt = ?, revision = ?, "
                "claimed_at_ms = ?, updated_at_ms = ? WHERE id = ?",
                (agent_id, lease_until, fence, attempt, revision, now, now, row["id"]),
            )
            return Task(
                id=str(row["id"]),
                project_id=str(row["project"]),
                title=str(row["id"]),
                fence=fence,
                payload=json.loads(row["payload"]),
                requires=json.loads(row["deps"]),
                claim=FairPollingClaim(  # type: ignore[arg-type]
                    task_id=str(row["id"]),
                    owner=agent_id,
                    fence=fence,
                    revision=revision,
                    attempt=attempt,
                    lease_until_ms=lease_until,
                ),
            )

    def _validate(
        self, conn: sqlite3.Connection, claim: Any, now: int
    ) -> sqlite3.Row:
        if not isinstance(claim, FairPollingClaim):
            raise TypeError("claim receipt is required for strict fencing")
        row = conn.execute(
            f"SELECT * FROM {self.TABLE} WHERE id = ?", (claim.task_id,)
        ).fetchone()
        if row is None:
            raise StalePollingCompletion("missing")
        if row["status"] == "acked" and row["owner"] == claim.owner and row["fence"] == claim.fence:
            return row
        if row["status"] != "claimed" or row["owner"] != claim.owner:
            raise StalePollingCompletion("owner_or_status")
        if int(row["fence"]) != claim.fence:
            raise StalePollingCompletion("fence")
        if int(row["revision"]) != claim.revision:
            raise StalePollingCompletion("revision")
        if row["lease_until_ms"] is None or now >= int(row["lease_until_ms"]):
            raise StalePollingCompletion("lease_expired")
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
        if not isinstance(claim, FairPollingClaim):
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
            conn.execute(
                f"UPDATE {self.TABLE} SET status = 'acked', result = ?, "
                "acked_at_ms = ?, revision = revision + 1, updated_at_ms = ? WHERE id = ?",
                (outcome, now, now, task_id),
            )

    def release(
        self,
        agent_id: str,
        task_id: str,
        *,
        fence: int | None = None,
        claim: Any = None,
    ) -> None:
        if not isinstance(claim, FairPollingClaim):
            raise TypeError("claim receipt is required for strict fencing")
        if claim.owner != agent_id or claim.task_id != task_id:
            raise PermissionError("claim receipt does not match agent/task")
        if fence is not None and claim.fence != fence:
            raise PermissionError("claim fence does not match")
        with self.pool.tx() as conn:
            now = _now_ms()
            row = self._validate(conn, claim, now)
            if row["status"] == "acked":
                raise StalePollingCompletion("already_acked")
            conn.execute(
                f"UPDATE {self.TABLE} SET status = 'pending', owner = NULL, "
                "lease_until_ms = NULL, revision = revision + 1, fence = fence + 1, "
                "updated_at_ms = ? WHERE id = ?",
                (now, task_id),
            )

    def snapshot(self) -> dict[str, Any]:
        with self.pool.tx() as conn:
            rows = conn.execute(
                f"SELECT status, attempt FROM {self.TABLE}"
            ).fetchall()
        statuses: dict[str, int] = {}
        attempts: dict[str, int] = {}
        for row in rows:
            statuses[str(row["status"])] = statuses.get(str(row["status"]), 0) + 1
            attempts[str(int(row["attempt"]))] = attempts.get(str(int(row["attempt"])), 0) + 1
        return {
            "table": self.TABLE,
            "rows": len(rows),
            "status_counts": dict(sorted(statuses.items())),
            "attempt_counts": dict(sorted(attempts.items())),
            "max_attempt": max((int(r["attempt"]) for r in rows), default=0),
            "dead_letters": statuses.get("dead", 0),
            "redelivered_tasks": sum(v for k, v in attempts.items() if int(k) > 1),
        }

    def close(self) -> None:
        self.pool.close()
