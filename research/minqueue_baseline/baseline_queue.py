"""Minimal reliable shared-SQLite queues: A (flat) and B (dependencies + projects).

Baseline A is a single ``tasks_a`` table with an atomic claim, an expiring
lease, a monotonically increasing per-task fence, and an idempotency key.
Baseline B adds a project namespace, dependency gating inside the claim
transaction, and per-project claim filtering. Both require owner, fence, and
an unexpired lease on ack/release; a stale claim never commits. No envelope,
mailbox, or message abstractions are used.
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Sequence

DB_FILE_MODE = 0o600


class QueueError(Exception):
    """Base error."""


class StaleClaim(QueueError):
    """Camp owner/fence is stale or the lease expired."""


class IdempotencyConflict(QueueError):
    """The same idempotency key was reused with a different payload."""


@dataclass(frozen=True, slots=True)
class Claim:
    task_id: str
    owner: str
    fence: int
    payload: str
    lease_until_ms: int


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _connect(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, DB_FILE_MODE)
        os.close(fd)
    except FileExistsError:
        pass
    conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    for suffix in ("", "-wal", "-shm"):
        try:
            os.chmod(path + suffix, DB_FILE_MODE)
        except FileNotFoundError:
            pass
    return conn


class BaseQueue:
    SCHEMA: tuple[str, ...] = ()
    TABLE = ""

    def __init__(self, path: str, *, max_attempts: int = 3) -> None:
        self.path = path
        self.max_attempts = max_attempts
        self.conn = _connect(path)
        self.conn.execute("PRAGMA foreign_keys = ON")
        for stmt in self.SCHEMA:
            self.conn.execute(stmt)
        # Match the mailbox's bounded short-jitter contention loop rather than
        # SQLite's default 1-100 ms busy-handler backoff under many writers.
        self._retry_rng = random.Random()
        self.conn.execute("PRAGMA busy_timeout = 0")

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self.conn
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
                time.sleep(min(remaining, 0.0005 + self._retry_rng.random() * 0.0015))
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def _recover_expired_in_tx(self, now: int, *, project: str | None = None) -> int:
        sql = (
            f"UPDATE {self.TABLE} SET status = CASE WHEN attempt >= ? THEN 'dead' ELSE 'pending' END, "
            "owner = NULL, lease_until_ms = NULL, updated_at_ms = ? "
            "WHERE status = 'claimed' AND lease_until_ms IS NOT NULL AND lease_until_ms <= ?"
        )
        params: list[object] = [self.max_attempts, now, now]
        if project is not None:
            sql += " AND project = ?"
            params.append(project)
        cur = self.conn.execute(sql, params)
        return cur.rowcount

    def _get_row(self, task_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            f"SELECT * FROM {self.TABLE} WHERE id = ?", (task_id,)
        ).fetchone()

    def recover_expired(self) -> int:
        with self._tx() as conn:
            return self._recover_expired_in_tx(_now_ms())

    def get(self, task_id: str) -> dict | None:
        row = self._get_row(task_id)
        return dict(row) if row is not None else None

    def count_status(self) -> dict[str, int]:
        rows = self.conn.execute(
            f"SELECT status, COUNT(*) AS n FROM {self.TABLE} GROUP BY status"
        ).fetchall()
        return {row["status"]: row["n"] for row in rows}


class MinimalQueueA(BaseQueue):
    """Flat single-table reliable queue (no dependencies, no project isolation)."""

    TABLE = "tasks_a"
    SCHEMA = (
        """
        CREATE TABLE IF NOT EXISTS tasks_a (
            id TEXT PRIMARY KEY,
            idempotency_key TEXT NOT NULL UNIQUE,
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'claimed', 'acked', 'dead')),
            owner TEXT,
            lease_until_ms INTEGER,
            fence INTEGER NOT NULL DEFAULT 0,
            attempt INTEGER NOT NULL DEFAULT 0,
            result TEXT,
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_tasks_a_pending ON tasks_a(status)",
    )

    def enqueue(self, task_id: str, payload: str, *, idempotency_key: str) -> None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT payload FROM tasks_a WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if row is not None:
                if row["payload"] != payload:
                    raise IdempotencyConflict(idempotency_key)
                return
            now = _now_ms()
            conn.execute(
                "INSERT INTO tasks_a (id, idempotency_key, payload, status, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, ?, 'pending', ?, ?)",
                (task_id, idempotency_key, payload, now, now),
            )

    def claim(self, owner: str, *, lease_ms: int) -> Claim | None:
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._tx() as conn:
            now = _now_ms()
            self._recover_expired_in_tx(now)
            row = conn.execute(
                "SELECT * FROM tasks_a WHERE status = 'pending' ORDER BY rowid LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            fence = row["fence"] + 1
            lease_until = now + lease_ms
            conn.execute(
                "UPDATE tasks_a SET status = 'claimed', owner = ?, lease_until_ms = ?, "
                "fence = ?, attempt = attempt + 1, updated_at_ms = ? WHERE id = ?",
                (owner, lease_until, fence, now, row["id"]),
            )
            return Claim(row["id"], owner, fence, row["payload"], lease_until)

    def _validate_claim(self, conn: sqlite3.Connection, claim: Claim, now: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM tasks_a WHERE id = ?", (claim.task_id,)).fetchone()
        if row is None:
            raise StaleClaim(claim.task_id)
        if row["status"] == "acked" and row["owner"] == claim.owner and row["fence"] == claim.fence:
            return row
        if row["status"] != "claimed" or row["owner"] != claim.owner or row["fence"] != claim.fence:
            raise StaleClaim(claim.task_id)
        if now >= row["lease_until_ms"]:
            raise StaleClaim(claim.task_id)
        return row

    def ack(self, claim: Claim, result: str) -> bool:
        with self._tx() as conn:
            now = _now_ms()
            row = self._validate_claim(conn, claim, now)
            if row["status"] == "acked":
                return False  # idempotent replay; no duplicate effect
            conn.execute(
                "UPDATE tasks_a SET status = 'acked', result = ?, updated_at_ms = ? WHERE id = ?",
                (result, now, claim.task_id),
            )
            return True

    def release(self, claim: Claim, reason: str = "") -> bool:
        with self._tx() as conn:
            now = _now_ms()
            row = self._validate_claim(conn, claim, now)
            if row["status"] == "acked":
                raise StaleClaim(claim.task_id)
            conn.execute(
                "UPDATE tasks_a SET status = 'pending', owner = NULL, lease_until_ms = NULL, "
                "result = ?, updated_at_ms = ? WHERE id = ?",
                (f"released:{reason}", now, claim.task_id),
            )
            return True


class MinimalQueueB(BaseQueue):
    """Single reliable task table plus dependency gating and project isolation."""

    TABLE = "tasks_b"
    SCHEMA = (
        """
        CREATE TABLE IF NOT EXISTS tasks_b (
            id TEXT PRIMARY KEY,
            idempotency_key TEXT NOT NULL UNIQUE,
            project TEXT NOT NULL,
            deps TEXT NOT NULL DEFAULT '[]',
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'claimed', 'acked', 'dead')),
            owner TEXT,
            lease_until_ms INTEGER,
            fence INTEGER NOT NULL DEFAULT 0,
            attempt INTEGER NOT NULL DEFAULT 0,
            result TEXT,
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_tasks_b_claim ON tasks_b(project, status)",
    )

    def enqueue(
        self,
        task_id: str,
        project: str,
        payload: str,
        *,
        idempotency_key: str,
        deps: Sequence[str] = (),
    ) -> None:
        deps_json = json.dumps(sorted(deps))
        with self._tx() as conn:
            row = conn.execute(
                "SELECT project, payload, deps FROM tasks_b WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if row is not None:
                if row["payload"] != payload or row["project"] != project or row["deps"] != deps_json:
                    raise IdempotencyConflict(idempotency_key)
                return
            now = _now_ms()
            conn.execute(
                "INSERT INTO tasks_b (id, idempotency_key, project, deps, payload, status, "
                "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                (task_id, idempotency_key, project, deps_json, payload, now, now),
            )

    def claim(self, owner: str, *, lease_ms: int, projects: Sequence[str] | None = None) -> Claim | None:
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        project_list = list(projects) if projects is not None else None
        with self._tx() as conn:
            now = _now_ms()
            ready_clause = (
                "NOT EXISTS ("
                "SELECT 1 FROM json_each(tasks_b.deps) AS j "
                "LEFT JOIN tasks_b AS dep ON dep.id = j.value "
                "WHERE dep.status IS NULL OR dep.status != 'acked')"
            )
            if project_list is None:
                self._recover_expired_in_tx(now)
                row = conn.execute(
                    f"SELECT * FROM tasks_b WHERE status = 'pending' AND {ready_clause} "
                    "ORDER BY rowid LIMIT 1"
                ).fetchone()
            else:
                if not project_list:
                    return None
                placeholders = ",".join("?" for _ in project_list)
                for project in project_list:
                    self._recover_expired_in_tx(now, project=project)
                row = conn.execute(
                    f"SELECT * FROM tasks_b WHERE status = 'pending' AND project IN ({placeholders}) "
                    f"AND {ready_clause} ORDER BY rowid LIMIT 1",
                    project_list,
                ).fetchone()
            if row is None:
                return None
            fence = row["fence"] + 1
            lease_until = now + lease_ms
            conn.execute(
                "UPDATE tasks_b SET status = 'claimed', owner = ?, lease_until_ms = ?, "
                "fence = ?, attempt = attempt + 1, updated_at_ms = ? WHERE id = ?",
                (owner, lease_until, fence, now, row["id"]),
            )
            return Claim(row["id"], owner, fence, row["payload"], lease_until)

    def _validate_claim(self, conn: sqlite3.Connection, claim: Claim, now: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM tasks_b WHERE id = ?", (claim.task_id,)).fetchone()
        if row is None:
            raise StaleClaim(claim.task_id)
        if row["status"] == "acked" and row["owner"] == claim.owner and row["fence"] == claim.fence:
            return row
        if row["status"] != "claimed" or row["owner"] != claim.owner or row["fence"] != claim.fence:
            raise StaleClaim(claim.task_id)
        if now >= row["lease_until_ms"]:
            raise StaleClaim(claim.task_id)
        return row

    def ack(self, claim: Claim, result: str) -> bool:
        with self._tx() as conn:
            now = _now_ms()
            row = self._validate_claim(conn, claim, now)
            if row["status"] == "acked":
                return False
            conn.execute(
                "UPDATE tasks_b SET status = 'acked', result = ?, updated_at_ms = ? WHERE id = ?",
                (result, now, claim.task_id),
            )
            return True

    def release(self, claim: Claim, reason: str = "") -> bool:
        with self._tx() as conn:
            now = _now_ms()
            row = self._validate_claim(conn, claim, now)
            if row["status"] == "acked":
                raise StaleClaim(claim.task_id)
            conn.execute(
                "UPDATE tasks_b SET status = 'pending', owner = NULL, lease_until_ms = NULL, "
                "result = ?, updated_at_ms = ? WHERE id = ?",
                (f"released:{reason}", now, claim.task_id),
            )
            return True
