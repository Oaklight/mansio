"""Queue systems under test: production Mansio mailbox queue and a matched strong baseline.

Both expose the same per-thread Handle API. Production code is imported read-only; the
only instrumentation is a timing wrapper around the private ``Mailbox._begin_immediate``.
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from research.v1_scale.workload import TaskSpec

NOW_MS = lambda: time.time_ns() // 1_000_000


class StaleAck(Exception):
    pass


@dataclass
class Got:
    task_id: str
    project: str
    stage: int
    requires: list[str]
    attempt: int
    fence: int
    token: object


class LockStats:
    """Process-wide time spent acquiring the SQLite write lock (BEGIN IMMEDIATE)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls = 0
        self.total_s = 0.0
        self.max_s = 0.0
        self.slow_calls = 0  # > 5 ms

    def add(self, dt: float) -> None:
        with self.lock:
            self.calls += 1
            self.total_s += dt
            self.max_s = max(self.max_s, dt)
            if dt > 0.005:
                self.slow_calls += 1

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "calls": self.calls,
                "total_s": round(self.total_s, 4),
                "max_s": round(self.max_s, 4),
                "slow_calls_gt_5ms": self.slow_calls,
            }


LOCK_STATS = LockStats()
_PATCHED = False


def _patch_mailbox() -> None:
    global _PATCHED
    if _PATCHED:
        return
    from mansio_v1.mailbox import Mailbox

    orig = Mailbox._begin_immediate

    def timed(self, conn):  # type: ignore[no-untyped-def]
        t = time.perf_counter()
        try:
            return orig(self, conn)
        finally:
            LOCK_STATS.add(time.perf_counter() - t)

    Mailbox._begin_immediate = timed  # type: ignore[method-assign]
    _PATCHED = True


# ---------------------------------------------------------------- mansio (production)


class MansioHandle:
    def __init__(self, system: MansioSystem) -> None:
        self.q = system.queue

    def add(self, spec: TaskSpec) -> None:
        from mansio_v1.scheduler import Task

        self.q.add(
            Task(
                id=spec.id,
                project_id=spec.project,
                title=spec.id,
                payload={"stage": spec.stage},
                requires=list(spec.deps),
            )
        )

    def claim(self, agent: str, project: str) -> Got | None:
        t = self.q.claim(agent, project)
        if t is None:
            return None
        return Got(
            t.id, t.project_id, t.payload["stage"], list(t.requires), t.claim.attempt, t.fence, t
        )

    def done(self, agent: str, got: Got, result: str) -> None:
        t = got.token
        try:
            self.q.done(agent, t.id, result, claim=t.claim)
        except PermissionError as exc:
            raise StaleAck(str(exc)) from exc

    def result_of(self, task_id: str) -> str | None:
        m = self.q._mbox().get(task_id)
        return m.result if m is not None and m.status == "acked" else None


class MansioSystem:
    name = "mansio"

    def __init__(self, db: Path, lease_ms: int) -> None:
        _patch_mailbox()
        from mansio_v1.scheduler import MailboxQueue

        self.db = Path(db)
        # explicit opt-in (default off): MANSIO_V1_LOCAL_WRITE_ADMISSION=1 enables the FIFO write gate
        self.queue = MailboxQueue(
            self.db,
            lease_ms=lease_ms,
            local_write_admission=os.environ.get("MANSIO_V1_LOCAL_WRITE_ADMISSION") == "1",
        )
        self._local = threading.local()

    def setup(self) -> None:
        self.queue._mbox().list_messages(status="dead")  # forces schema creation

    def handle(self) -> MansioHandle:
        if not hasattr(self._local, "h"):
            self._local.h = MansioHandle(self)
        return self._local.h

    def seed_history(self, ids: list[str], projects: list[str]) -> None:
        if not ids:
            return
        now = NOW_MS()
        conn = sqlite3.connect(self.db, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(
                "INSERT INTO mailbox_messages (id, recipient, sender, body, status, revision, "
                "attempt, fence, claim_owner, claimed_at_ms, lease_until_ms, acked_at_ms, result, "
                "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, 'acked', 3, 1, 1, NULL, NULL, "
                "NULL, ?, 'hist', ?, ?)",
                [
                    (
                        i,
                        projects[k % len(projects)],
                        projects[k % len(projects)],
                        json.dumps({"title": i, "payload": {"stage": 0}, "requires": []}),
                        now,
                        now,
                        now,
                    )
                    for k, i in enumerate(ids)
                ],
            )
            conn.execute("COMMIT")
        finally:
            conn.close()

    # read-only introspection (sampler / oracle) ---------------------------------
    def hist_max(self) -> int:
        c = sqlite3.connect(self.db)
        try:
            return c.execute("SELECT COALESCE(MAX(rowid),0) FROM mailbox_messages").fetchone()[0]
        finally:
            c.close()

    def snapshot(self, conn: sqlite3.Connection, hist_max: int) -> tuple[dict, set[str], set[str]]:
        counts = dict(
            conn.execute(
                "SELECT status, count(*) FROM mailbox_messages WHERE rowid > ? GROUP BY status",
                (hist_max,),
            ).fetchall()
        )
        pend = {
            r[0]
            for r in conn.execute(
                "SELECT id FROM mailbox_messages WHERE rowid > ? AND status='pending'", (hist_max,)
            )
        }
        acked = {
            r[0]
            for r in conn.execute(
                "SELECT id FROM mailbox_messages WHERE rowid > ? AND status='acked'", (hist_max,)
            )
        }
        return counts, pend, acked

    def inflight(self, conn: sqlite3.Connection, owners: list[str]) -> int:
        q = ",".join("?" * len(owners))
        return conn.execute(
            f"SELECT count(*) FROM mailbox_messages WHERE status='claimed' AND claim_owner IN ({q})",
            owners,
        ).fetchone()[0]

    def final_rows(self, conn: sqlite3.Connection, hist_max: int) -> dict[str, tuple]:
        return {
            r[0]: tuple(r[1:])
            for r in conn.execute(
                "SELECT id, status, result, attempt, fence, acked_at_ms FROM mailbox_messages WHERE rowid > ?",
                (hist_max,),
            )
        }


# ---------------------------------------------------------------- indexed baseline

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS tasks (seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, "
    "project TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', unmet INTEGER NOT NULL, "
    "attempt INTEGER NOT NULL DEFAULT 0, fence INTEGER NOT NULL DEFAULT 0, owner TEXT, "
    "lease_until_ms INTEGER, payload TEXT NOT NULL, result TEXT, acked_at_ms INTEGER)",
    "CREATE TABLE IF NOT EXISTS deps (dep_id TEXT NOT NULL, task_id TEXT NOT NULL, "
    "PRIMARY KEY (dep_id, task_id)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS tasks_ready ON tasks(project, seq) "
    "WHERE status='pending' AND unmet=0",
    "CREATE INDEX IF NOT EXISTS tasks_lease ON tasks(lease_until_ms) WHERE status='claimed'",
)


class IndexedHandle:
    def __init__(self, system: IndexedSystem) -> None:
        self.s = system
        db = str(system.db)
        self.conn = sqlite3.connect(db, timeout=10.0, isolation_level=None)
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = FULL")
        self.conn.execute("PRAGMA busy_timeout = 0")
        self.rng = random.Random()

    def _begin(self) -> None:
        deadline = time.monotonic() + 10.0
        t = time.perf_counter()
        pl = self.s.process_lock
        if pl is not None:
            pl.acquire()  # waiters of this process sleep here instead of spinning on SQLite
        while True:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                LOCK_STATS.add(time.perf_counter() - t)
                return
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if ("locked" not in msg and "busy" not in msg) or time.monotonic() >= deadline:
                    LOCK_STATS.add(time.perf_counter() - t)
                    if pl is not None:
                        pl.release()
                    raise
                time.sleep(0.0005 + self.rng.random() * 0.0015)

    def _tx_end(self, ok: bool) -> None:
        try:
            if self.conn.in_transaction:
                self.conn.execute("COMMIT" if ok else "ROLLBACK")
        finally:
            if self.s.process_lock is not None:
                self.s.process_lock.release()

    def add(self, spec: TaskSpec) -> None:
        c = self.conn
        self._begin()
        ok = False
        try:
            if c.execute("SELECT 1 FROM tasks WHERE id=?", (spec.id,)).fetchone():
                ok = True
                return
            acked = 0
            if spec.deps:
                q = ",".join("?" * len(spec.deps))
                acked = c.execute(
                    f"SELECT count(*) FROM tasks WHERE status='acked' AND id IN ({q})", spec.deps
                ).fetchone()[0]
            c.execute(
                "INSERT INTO tasks (id, project, unmet, payload) VALUES (?,?,?,?)",
                (
                    spec.id,
                    spec.project,
                    len(spec.deps) - acked,
                    json.dumps({"stage": spec.stage, "requires": list(spec.deps)}),
                ),
            )
            c.executemany("INSERT INTO deps VALUES (?,?)", [(d, spec.id) for d in spec.deps])
            ok = True
        finally:
            self._tx_end(ok)

    def claim(self, agent: str, project: str) -> Got | None:
        c = self.conn
        now = NOW_MS()
        # read-only peek: no write lock for empty polls
        ready = c.execute(
            "SELECT 1 FROM tasks WHERE project=? AND status='pending' AND unmet=0 LIMIT 1",
            (project,),
        ).fetchone()
        expired = c.execute(
            "SELECT 1 FROM tasks WHERE status='claimed' AND lease_until_ms<=? LIMIT 1", (now,)
        ).fetchone()
        if ready is None and expired is None:
            return None
        self._begin()
        ok = False
        try:
            now = NOW_MS()
            c.execute(
                "UPDATE tasks SET status=CASE WHEN attempt>=? THEN 'dead' ELSE 'pending' END, "
                "owner=NULL, lease_until_ms=NULL WHERE status='claimed' AND lease_until_ms<=?",
                (self.s.max_attempts, now),
            )
            row = c.execute(
                "SELECT seq, id, payload, attempt, fence FROM tasks WHERE project=? AND "
                "status='pending' AND unmet=0 ORDER BY seq LIMIT 1",
                (project,),
            ).fetchone()
            if row is None:
                ok = True
                return None
            seq, tid, payload, attempt, fence = row
            c.execute(
                "UPDATE tasks SET status='claimed', attempt=attempt+1, fence=fence+1, owner=?, "
                "lease_until_ms=? WHERE seq=?",
                (agent, now + self.s.lease_ms, seq),
            )
            ok = True
            p = json.loads(payload)
            return Got(
                tid, project, p["stage"], p["requires"], attempt + 1, fence + 1, (tid, fence + 1)
            )
        finally:
            self._tx_end(ok)

    def done(self, agent: str, got: Got, result: str) -> None:
        c = self.conn
        self._begin()
        ok = False
        try:
            cur = c.execute(
                "UPDATE tasks SET status='acked', result=?, acked_at_ms=?, owner=NULL, "
                "lease_until_ms=NULL WHERE id=? AND status='claimed' AND owner=? AND fence=? "
                "AND lease_until_ms>?",
                (result, NOW_MS(), got.task_id, agent, got.fence, NOW_MS()),
            )
            if cur.rowcount != 1:
                ok = True
                raise StaleAck(got.task_id)
            c.execute(
                "UPDATE tasks SET unmet=unmet-1 WHERE id IN "
                "(SELECT task_id FROM deps WHERE dep_id=?)",
                (got.task_id,),
            )
            ok = True
        finally:
            self._tx_end(ok)

    def result_of(self, task_id: str) -> str | None:
        r = self.conn.execute(
            "SELECT result FROM tasks WHERE id=? AND status='acked'", (task_id,)
        ).fetchone()
        return r[0] if r else None


class IndexedSystem:
    """Matched strong baseline. ``process_lock=True`` (``indexed_pl``) additionally serializes
    the writers of one OS process with a mutex, so waiting threads sleep instead of spinning
    on SQLite's write lock (amendment A4)."""

    name = "indexed"

    def __init__(
        self, db: Path, lease_ms: int, max_attempts: int = 3, process_lock: bool = False
    ) -> None:
        self.process_lock = threading.Lock() if process_lock else None
        self.db = Path(db)
        self.lease_ms = lease_ms
        self.max_attempts = max_attempts
        self._local = threading.local()

    def setup(self) -> None:
        self.db.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.db, os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        c = sqlite3.connect(self.db, isolation_level=None)
        c.execute("PRAGMA journal_mode = WAL")
        for s in _SCHEMA:
            c.execute(s)
        c.close()

    def handle(self) -> IndexedHandle:
        if not hasattr(self._local, "h"):
            self._local.h = IndexedHandle(self)
        return self._local.h

    def seed_history(self, ids: list[str], projects: list[str]) -> None:
        if not ids:
            return
        c = sqlite3.connect(self.db, isolation_level=None)
        try:
            c.execute("BEGIN IMMEDIATE")
            c.executemany(
                "INSERT INTO tasks (id, project, status, unmet, attempt, fence, payload, result, "
                "acked_at_ms) VALUES (?,?, 'acked', 0, 1, 1, ?, 'hist', ?)",
                [
                    (
                        i,
                        projects[k % len(projects)],
                        json.dumps({"stage": 0, "requires": []}),
                        NOW_MS(),
                    )
                    for k, i in enumerate(ids)
                ],
            )
            c.execute("COMMIT")
        finally:
            c.close()

    def hist_max(self) -> int:
        c = sqlite3.connect(self.db)
        try:
            return c.execute("SELECT COALESCE(MAX(seq),0) FROM tasks").fetchone()[0]
        finally:
            c.close()

    def snapshot(self, conn: sqlite3.Connection, hist_max: int) -> tuple[dict, set[str], set[str]]:
        counts = dict(
            conn.execute(
                "SELECT status, count(*) FROM tasks WHERE seq > ? GROUP BY status", (hist_max,)
            ).fetchall()
        )
        pend = {
            r[0]
            for r in conn.execute(
                "SELECT id FROM tasks WHERE seq > ? AND status='pending'", (hist_max,)
            )
        }
        acked = {
            r[0]
            for r in conn.execute(
                "SELECT id FROM tasks WHERE seq > ? AND status='acked'", (hist_max,)
            )
        }
        return counts, pend, acked

    def inflight(self, conn: sqlite3.Connection, owners: list[str]) -> int:
        q = ",".join("?" * len(owners))
        return conn.execute(
            f"SELECT count(*) FROM tasks WHERE status='claimed' AND owner IN ({q})", owners
        ).fetchone()[0]

    def final_rows(self, conn: sqlite3.Connection, hist_max: int) -> dict[str, tuple]:
        return {
            r[0]: tuple(r[1:])
            for r in conn.execute(
                "SELECT id, status, result, attempt, fence, acked_at_ms FROM tasks WHERE seq > ?",
                (hist_max,),
            )
        }


def make_system(name: str, db: Path, lease_ms: int):
    if name == "mansio":
        return MansioSystem(db, lease_ms)
    if name == "indexed":
        return IndexedSystem(db, lease_ms)
    if name == "indexed_pl":
        return IndexedSystem(db, lease_ms, process_lock=True)
    raise ValueError(name)
