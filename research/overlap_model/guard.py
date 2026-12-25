"""Durable opt-in coordination guard for overlapping agent/project queues.

Research-only: this module does not alter the production ``mansio_v1`` queue.
It preserves the small queue interface used by ``BipartiteScheduler`` while
putting membership, single-flight, dependency scope, resource capacities, and
release artifacts in one durable SQLite state machine.  Claim admission and
its task update occur in the same ``BEGIN IMMEDIATE`` transaction.

The guard defaults to membership and durable single-flight enforcement.  The
matched baseline arms explicitly disable those switches; enabling durable
enforcement never silently falls back to process-local state.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mansio_v1.scheduler import Task

SCHEMA_VERSION = 1


class OverlapError(Exception):
    """Base error for the research coordination guard."""


class StaleClaim(PermissionError, OverlapError):
    """A completion/release receipt is stale, expired, or not current."""


class DependencyScopeError(OverlapError):
    """A release edge does not describe a declared cross-project dependency."""


class ReleaseArtifactError(OverlapError):
    """A declared release artifact is missing or outside its edge contract."""


class ArtifactVerificationError(ReleaseArtifactError):
    """An artifact digest does not match its declared release edge."""


@dataclass(frozen=True, slots=True)
class OverlapClaim:
    """Durable receipt returned with a claimed :class:`Task`."""

    task_id: str
    owner: str
    fence: int
    revision: int
    attempt: int
    lease_until_ms: int

    @property
    def message_id(self) -> str:
        """Name compatibility with the mailbox claim receipt."""
        return self.task_id


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _text(value: object, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str")
    if not allow_empty and not value:
        raise ValueError(f"{name} must be non-empty")
    return value


def _artifact_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _connect(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    for suffix in ("", "-wal", "-shm"):
        try:
            os.chmod(path + suffix, 0o600)
        except FileNotFoundError:
            pass
    conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 0")
    return conn


class _Connections:
    """Thread-affine connections with bounded SQLite writer retries."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.local = threading.local()
        self.lock = threading.Lock()
        self.connections: list[sqlite3.Connection] = []
        self.rng = random.Random()

    def conn(self) -> sqlite3.Connection:
        conn = getattr(self.local, "conn", None)
        if conn is None:
            conn = _connect(self.path)
            self.local.conn = conn
            with self.lock:
                self.connections.append(conn)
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
                time.sleep(min(remaining, 0.0005 + self.rng.random() * 0.0015))
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        with self.lock:
            for conn in self.connections:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self.connections.clear()


_SCHEMA = (
    """
    CREATE TABLE overlap_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE overlap_memberships (
        agent_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        revision INTEGER NOT NULL DEFAULT 1,
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (agent_id, project_id)
    )
    """,
    """
    CREATE TABLE overlap_tasks (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        payload TEXT NOT NULL,
        requires TEXT NOT NULL,
        resource TEXT,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending', 'claimed', 'acked', 'dead')),
        owner TEXT,
        claimed_at_ms INTEGER,
        lease_until_ms INTEGER,
        fence INTEGER NOT NULL DEFAULT 0,
        revision INTEGER NOT NULL DEFAULT 1,
        attempt INTEGER NOT NULL DEFAULT 0,
        result TEXT,
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL
    )
    """,
    "CREATE INDEX idx_overlap_tasks_claim ON overlap_tasks(project_id, status)",
    """
    CREATE TABLE overlap_agent_claims (
        agent_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL,
        fence INTEGER NOT NULL,
        revision INTEGER NOT NULL,
        claimed_at_ms INTEGER NOT NULL,
        lease_until_ms INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE overlap_release_edges (
        producer_id TEXT NOT NULL,
        consumer_id TEXT NOT NULL,
        artifact_id TEXT NOT NULL,
        expected_sha256 TEXT,
        PRIMARY KEY (producer_id, consumer_id, artifact_id)
    )
    """,
    """
    CREATE TABLE overlap_artifacts (
        artifact_id TEXT PRIMARY KEY,
        producer_id TEXT NOT NULL,
        consumer_id TEXT NOT NULL,
        body BLOB NOT NULL,
        sha256 TEXT NOT NULL,
        created_at_ms INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE overlap_capacities (
        scope TEXT PRIMARY KEY,
        capacity INTEGER NOT NULL CHECK (capacity >= 0)
    )
    """,
    """
    CREATE TABLE overlap_counters (
        name TEXT PRIMARY KEY,
        value INTEGER NOT NULL DEFAULT 0
    )
    """,
)

_REQUIRED_TABLES = frozenset(
    {
        "overlap_meta",
        "overlap_memberships",
        "overlap_tasks",
        "overlap_agent_claims",
        "overlap_release_edges",
        "overlap_artifacts",
        "overlap_capacities",
        "overlap_counters",
    }
)


class DurableOverlapQueue:
    """Durable, opt-in queue with project and agent isolation.

    ``claim`` returns ``None`` for an unauthorized identity, a busy durable
    single-flight identity, an exhausted resource capacity, or no ready task.
    These are non-claims, not permission to bypass a guard.  A caller that
    needs to distinguish those outcomes can inspect ``snapshot()['counters']``.

    A cross-project ``requires`` edge is runnable only after an explicit
    ``add_release_edge`` declaration and a verified artifact published by
    ``done(..., artifacts={artifact_id: value})``.  The artifact body is not
    included in the consumer's task payload.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        lease_ms: int = 5000,
        max_attempts: int = 3,
        enforce_membership: bool = True,
        durable_single_flight: bool = True,
        project_capacity: int | None = None,
        resource_capacities: Mapping[str, int] | None = None,
        clock: Any = None,
    ) -> None:
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if project_capacity is not None and project_capacity < 0:
            raise ValueError("project_capacity must be non-negative")
        self.db_path = str(path)
        self.lease_ms = int(lease_ms)
        self.max_attempts = int(max_attempts)
        self.enforce_membership = bool(enforce_membership)
        self.durable_single_flight = bool(durable_single_flight)
        self._clock = clock or _now_ms
        self._pool = _Connections(self.db_path)
        with self._pool.tx() as conn:
            self._init_schema(conn)
            if project_capacity is not None:
                self._set_capacity_in_tx(conn, "project:*", project_capacity)
            for name, capacity in (resource_capacities or {}).items():
                self._set_capacity_in_tx(conn, f"resource:{_text(name, 'resource')}", capacity)

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        has_meta = self._table_exists(conn, "overlap_meta")
        row = (
            conn.execute("SELECT value FROM overlap_meta WHERE key = 'schema_version'").fetchone()
            if has_meta
            else None
        )
        if row is not None:
            if int(row["value"]) != SCHEMA_VERSION:
                raise OverlapError(f"unsupported overlap schema version {row['value']!r}")
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'overlap_%'"
                )
            }
            missing = _REQUIRED_TABLES - tables
            if missing:
                raise OverlapError(f"overlap schema is missing tables: {sorted(missing)}")
            return
        existing = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name LIKE 'overlap_%'"
        ).fetchone()
        if existing is not None:
            raise OverlapError("unversioned overlap schema; refusing to adopt it")
        for statement in _SCHEMA:
            conn.execute(statement)
        conn.execute(
            "INSERT INTO overlap_meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone() is not None

    @staticmethod
    def _set_capacity_in_tx(conn: sqlite3.Connection, scope: str, capacity: int) -> None:
        if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity < 0:
            raise ValueError("capacity must be a non-negative integer")
        conn.execute(
            "INSERT INTO overlap_capacities (scope, capacity) VALUES (?, ?) "
            "ON CONFLICT(scope) DO UPDATE SET capacity = excluded.capacity",
            (scope, capacity),
        )

    def set_capacity(self, scope: str, capacity: int) -> None:
        """Set a declared ``project:<id>`` or ``resource:<name>`` slot count."""
        scope = _text(scope, "scope")
        if not scope.startswith(("project:", "resource:")) or scope == "project:*":
            raise ValueError("scope must be project:<id> or resource:<name>")
        with self._pool.tx() as conn:
            self._set_capacity_in_tx(conn, scope, capacity)

    def set_project_capacity(self, project_id: str, capacity: int) -> None:
        self.set_capacity(f"project:{_text(project_id, 'project_id')}", capacity)

    def set_resource_capacity(self, resource: str, capacity: int) -> None:
        self.set_capacity(f"resource:{_text(resource, 'resource')}", capacity)

    def join(self, agent_id: str, project_id: str) -> None:
        _text(agent_id, "agent_id")
        _text(project_id, "project_id")
        with self._pool.tx() as conn:
            conn.execute(
                "INSERT INTO overlap_memberships "
                "(agent_id, project_id, active, revision, updated_at_ms) "
                "VALUES (?, ?, 1, 1, ?) ON CONFLICT(agent_id, project_id) DO UPDATE SET "
                "active = 1, revision = revision + 1, updated_at_ms = excluded.updated_at_ms",
                (agent_id, project_id, self._clock()),
            )

    def leave(self, agent_id: str, project_id: str) -> None:
        """Disable future claims; an already fenced claim may finish/release."""
        _text(agent_id, "agent_id")
        _text(project_id, "project_id")
        with self._pool.tx() as conn:
            conn.execute(
                "UPDATE overlap_memberships SET active = 0, revision = revision + 1, "
                "updated_at_ms = ? WHERE agent_id = ? AND project_id = ?",
                (self._clock(), agent_id, project_id),
            )

    def set_membership(self, assignments: Mapping[str, Sequence[str]]) -> None:
        """Replace membership only while no task claim is active."""
        with self._pool.tx() as conn:
            active = conn.execute(
                "SELECT 1 FROM overlap_tasks WHERE status = 'claimed' LIMIT 1"
            ).fetchone()
            if active is not None:
                raise OverlapError("cannot replace membership with an active claim")
            conn.execute("DELETE FROM overlap_memberships")
            now = self._clock()
            for agent, projects in assignments.items():
                for project in dict.fromkeys(projects):
                    conn.execute(
                        "INSERT INTO overlap_memberships "
                        "(agent_id, project_id, active, revision, updated_at_ms) "
                        "VALUES (?, ?, 1, 1, ?)",
                        (agent, project, now),
                    )

    def warmup(self) -> None:
        self._pool.conn()

    def add(self, task: Task, *, resource: str | None = None) -> str:
        _text(task.id, "task id")
        _text(task.project_id, "project_id")
        if resource is not None:
            _text(resource, "resource")
        payload = json.dumps(task.payload, sort_keys=True, separators=(",", ":"))
        requires = json.dumps(sorted(task.requires), separators=(",", ":"))
        with self._pool.tx() as conn:
            existing = conn.execute(
                "SELECT project_id, payload, requires, resource FROM overlap_tasks WHERE id = ?",
                (task.id,),
            ).fetchone()
            if existing is not None:
                if (
                    existing["project_id"] != task.project_id
                    or existing["payload"] != payload
                    or existing["requires"] != requires
                    or existing["resource"] != resource
                ):
                    raise OverlapError(f"conflicting duplicate task id {task.id!r}")
                return task.id
            now = self._clock()
            conn.execute(
                "INSERT INTO overlap_tasks "
                "(id, project_id, payload, requires, resource, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (task.id, task.project_id, payload, requires, resource, now, now),
            )
        return task.id

    def add_release_edge(
        self,
        producer_id: str,
        consumer_id: str,
        artifact_id: str,
        *,
        expected_sha256: str | None = None,
    ) -> None:
        """Declare a cross-project dependency and its verified artifact contract."""
        _text(producer_id, "producer_id")
        _text(consumer_id, "consumer_id")
        _text(artifact_id, "artifact_id")
        if expected_sha256 is not None:
            expected_sha256 = expected_sha256.lower()
            if len(expected_sha256) != 64 or any(c not in "0123456789abcdef" for c in expected_sha256):
                raise ValueError("expected_sha256 must be a SHA-256 hex digest")
        with self._pool.tx() as conn:
            producer = conn.execute(
                "SELECT project_id FROM overlap_tasks WHERE id = ?", (producer_id,)
            ).fetchone()
            consumer = conn.execute(
                "SELECT project_id, requires FROM overlap_tasks WHERE id = ?", (consumer_id,)
            ).fetchone()
            if producer is None or consumer is None:
                raise DependencyScopeError("both tasks must exist before declaring a release edge")
            if producer["project_id"] == consumer["project_id"]:
                raise DependencyScopeError("release edges must be cross-project")
            if producer_id not in json.loads(consumer["requires"]):
                raise DependencyScopeError("release edge must be declared in consumer requires")
            values = (producer_id, consumer_id, artifact_id, expected_sha256)
            existing = conn.execute(
                "SELECT * FROM overlap_release_edges "
                "WHERE producer_id = ? AND consumer_id = ? AND artifact_id = ?",
                values[:3],
            ).fetchone()
            if existing is not None:
                if existing["expected_sha256"] != expected_sha256:
                    raise OverlapError("conflicting release-edge declaration")
                return
            conn.execute(
                "INSERT INTO overlap_release_edges "
                "(producer_id, consumer_id, artifact_id, expected_sha256) VALUES (?, ?, ?, ?)",
                values,
            )

    def _counter(self, conn: sqlite3.Connection, name: str) -> None:
        conn.execute(
            "INSERT INTO overlap_counters (name, value) VALUES (?, 1) "
            "ON CONFLICT(name) DO UPDATE SET value = value + 1",
            (name,),
        )

    def _recover_expired(self, conn: sqlite3.Connection, now: int) -> None:
        rows = conn.execute(
            "SELECT id, attempt FROM overlap_tasks "
            "WHERE status = 'claimed' AND lease_until_ms IS NOT NULL AND lease_until_ms <= ?",
            (now,),
        ).fetchall()
        for row in rows:
            status = "dead" if int(row["attempt"]) >= self.max_attempts else "pending"
            conn.execute(
                "UPDATE overlap_tasks SET status = ?, owner = NULL, claimed_at_ms = NULL, "
                "lease_until_ms = NULL, revision = revision + 1, fence = fence + 1, "
                "updated_at_ms = ? WHERE id = ?",
                (status, now, row["id"]),
            )
            conn.execute("DELETE FROM overlap_agent_claims WHERE task_id = ?", (row["id"],))

    def _member(self, conn: sqlite3.Connection, agent_id: str, project_id: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM overlap_memberships "
            "WHERE agent_id = ? AND project_id = ? AND active = 1",
            (agent_id, project_id),
        ).fetchone() is not None

    def _capacity(self, conn: sqlite3.Connection, scope: str) -> int | None:
        row = conn.execute(
            "SELECT capacity FROM overlap_capacities WHERE scope = ?", (scope,)
        ).fetchone()
        return None if row is None else int(row["capacity"])

    def _capacity_available(self, conn: sqlite3.Connection, task: sqlite3.Row, now: int) -> bool:
        capacity = self._capacity(conn, f"project:{task['project_id']}")
        if capacity is None:
            capacity = self._capacity(conn, "project:*")
        if capacity is not None:
            active = conn.execute(
                "SELECT COUNT(*) AS n FROM overlap_tasks "
                "WHERE project_id = ? AND status = 'claimed' AND lease_until_ms > ?",
                (task["project_id"], now),
            ).fetchone()["n"]
            if int(active) >= capacity:
                self._counter(conn, "project_capacity_conflicts")
                return False
        resource = task["resource"]
        if resource is not None:
            capacity = self._capacity(conn, f"resource:{resource}")
            if capacity is not None:
                active = conn.execute(
                    "SELECT COUNT(*) AS n FROM overlap_tasks "
                    "WHERE resource = ? AND status = 'claimed' AND lease_until_ms > ?",
                    (resource, now),
                ).fetchone()["n"]
                if int(active) >= capacity:
                    self._counter(conn, "resource_capacity_conflicts")
                    return False
        return True

    def _ready(self, conn: sqlite3.Connection, task: sqlite3.Row) -> bool:
        for dependency in json.loads(task["requires"]):
            dep = conn.execute(
                "SELECT project_id, status FROM overlap_tasks WHERE id = ?", (dependency,)
            ).fetchone()
            if dep is None or dep["status"] != "acked":
                return False
            if dep["project_id"] == task["project_id"]:
                continue
            edges = conn.execute(
                "SELECT artifact_id, expected_sha256 FROM overlap_release_edges "
                "WHERE producer_id = ? AND consumer_id = ?",
                (dependency, task["id"]),
            ).fetchall()
            if not edges:
                self._counter(conn, "undeclared_cross_project_blocked")
                return False
            for edge in edges:
                artifact = conn.execute(
                    "SELECT sha256 FROM overlap_artifacts WHERE artifact_id = ? "
                    "AND producer_id = ? AND consumer_id = ?",
                    (edge["artifact_id"], dependency, task["id"]),
                ).fetchone()
                if artifact is None:
                    return False
                if (
                    edge["expected_sha256"] is not None
                    and artifact["sha256"] != edge["expected_sha256"]
                ):
                    return False
        return True

    def claim(
        self, agent_id: str, project_id: str | None = None, *, lease_ms: int | None = None
    ) -> Task | None:
        _text(agent_id, "agent_id")
        _text(project_id, "project_id")
        lease = self.lease_ms if lease_ms is None else lease_ms
        if lease <= 0:
            raise ValueError("lease_ms must be positive")
        with self._pool.tx() as conn:
            now = self._clock()
            self._recover_expired(conn, now)
            if self.enforce_membership and not self._member(conn, agent_id, project_id):
                self._counter(conn, "membership_denials")
                return None
            if self.durable_single_flight:
                active = conn.execute(
                    "SELECT 1 FROM overlap_agent_claims WHERE agent_id = ? AND lease_until_ms > ?",
                    (agent_id, now),
                ).fetchone()
                if active is not None:
                    self._counter(conn, "single_flight_busy")
                    return None
            candidates = conn.execute(
                "SELECT * FROM overlap_tasks WHERE project_id = ? AND status = 'pending' "
                "ORDER BY rowid",
                (project_id,),
            ).fetchall()
            for row in candidates:
                if not self._ready(conn, row):
                    continue
                if not self._capacity_available(conn, row, now):
                    continue
                fence = int(row["fence"]) + 1
                revision = int(row["revision"]) + 1
                attempt = int(row["attempt"]) + 1
                lease_until = now + int(lease)
                changed = conn.execute(
                    "UPDATE overlap_tasks SET status = 'claimed', owner = ?, "
                    "claimed_at_ms = ?, lease_until_ms = ?, fence = ?, revision = ?, "
                    "attempt = ?, updated_at_ms = ? WHERE id = ? AND status = 'pending'",
                    (agent_id, now, lease_until, fence, revision, attempt, now, row["id"]),
                ).rowcount
                if changed != 1:
                    continue
                if self.durable_single_flight:
                    conn.execute(
                        "INSERT INTO overlap_agent_claims "
                        "(agent_id, task_id, fence, revision, claimed_at_ms, lease_until_ms) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (agent_id, row["id"], fence, revision, now, lease_until),
                    )
                receipt = OverlapClaim(
                    task_id=row["id"], owner=agent_id, fence=fence,
                    revision=revision, attempt=attempt, lease_until_ms=lease_until,
                )
                return Task(
                    id=row["id"], project_id=row["project_id"], title=row["id"],
                    fence=fence, payload=json.loads(row["payload"]),
                    requires=json.loads(row["requires"]), claim=receipt,  # type: ignore[arg-type]
                )
            return None

    @staticmethod
    def _validate_claim(
        conn: sqlite3.Connection, claim: OverlapClaim, now: int
    ) -> tuple[sqlite3.Row, bool]:
        if not isinstance(claim, OverlapClaim):
            raise TypeError("claim must be an OverlapClaim")
        row = conn.execute("SELECT * FROM overlap_tasks WHERE id = ?", (claim.task_id,)).fetchone()
        if row is None:
            raise StaleClaim(claim.task_id)
        if row["status"] == "acked" and row["owner"] == claim.owner and row["fence"] == claim.fence:
            return row, True
        if row["status"] != "claimed" or row["owner"] != claim.owner:
            raise StaleClaim(claim.task_id)
        if now >= int(row["lease_until_ms"]):
            raise StaleClaim(claim.task_id)
        if int(row["fence"]) != claim.fence or int(row["revision"]) != claim.revision:
            raise StaleClaim(claim.task_id)
        return row, False

    def _check_agent_claim(
        self, conn: sqlite3.Connection, claim: OverlapClaim
    ) -> None:
        if not self.durable_single_flight:
            return
        row = conn.execute(
            "SELECT task_id, fence, revision FROM overlap_agent_claims WHERE agent_id = ?",
            (claim.owner,),
        ).fetchone()
        if row is None or row["task_id"] != claim.task_id or int(row["fence"]) != claim.fence or int(row["revision"]) != claim.revision:
            raise StaleClaim(claim.task_id)

    def _outgoing_edges(self, conn: sqlite3.Connection, task_id: str) -> list[sqlite3.Row]:
        edges = conn.execute(
            "SELECT artifact_id, consumer_id, expected_sha256 FROM overlap_release_edges "
            "WHERE producer_id = ?", (task_id,)
        ).fetchall()
        result = []
        for edge in edges:
            consumer = conn.execute(
                "SELECT requires FROM overlap_tasks WHERE id = ?", (edge["consumer_id"],)
            ).fetchone()
            if consumer is not None and task_id in json.loads(consumer["requires"]):
                result.append(edge)
        return result

    def done(
        self,
        agent_id: str,
        task_id: str,
        outcome: str,
        *,
        fence: int | None = None,
        claim: OverlapClaim | None = None,
        artifacts: Mapping[str, object] | None = None,
    ) -> None:
        _text(agent_id, "agent_id")
        _text(task_id, "task_id")
        _text(outcome, "outcome", allow_empty=True)
        if claim is None or claim.owner != agent_id or claim.task_id != task_id:
            raise PermissionError("claim receipt does not match agent/task")
        if fence is not None and claim.fence != fence:
            raise PermissionError("claim fence does not match")
        supplied = dict(artifacts or {})
        with self._pool.tx() as conn:
            now = self._clock()
            self._recover_expired(conn, now)
            _row, replay = self._validate_claim(conn, claim, now)
            if replay:
                return
            self._check_agent_claim(conn, claim)
            edges = self._outgoing_edges(conn, task_id)
            if set(supplied) - {edge["artifact_id"] for edge in edges}:
                raise ReleaseArtifactError("artifact supplied without a declared outgoing edge")
            published: list[tuple[str, str, str, bytes, str]] = []
            for edge in edges:
                artifact_id = edge["artifact_id"]
                if artifact_id not in supplied:
                    raise ReleaseArtifactError(f"missing release artifact {artifact_id!r}")
                body = _artifact_bytes(supplied[artifact_id])
                digest = hashlib.sha256(body).hexdigest()
                if edge["expected_sha256"] is not None and digest != edge["expected_sha256"]:
                    raise ArtifactVerificationError(artifact_id)
                existing = conn.execute(
                    "SELECT * FROM overlap_artifacts WHERE artifact_id = ?", (artifact_id,)
                ).fetchone()
                if existing is not None and (
                    existing["producer_id"] != task_id
                    or existing["consumer_id"] != edge["consumer_id"]
                    or existing["sha256"] != digest
                    or bytes(existing["body"]) != body
                ):
                    raise OverlapError(f"conflicting artifact id {artifact_id!r}")
                published.append((artifact_id, task_id, edge["consumer_id"], body, digest))
            conn.execute(
                "UPDATE overlap_tasks SET status = 'acked', result = ?, "
                "revision = revision + 1, updated_at_ms = ? WHERE id = ?",
                (outcome, now, task_id),
            )
            conn.execute(
                "DELETE FROM overlap_agent_claims WHERE agent_id = ? AND task_id = ?",
                (agent_id, task_id),
            )
            for artifact_id, producer, consumer, body, digest in published:
                conn.execute(
                    "INSERT INTO overlap_artifacts "
                    "(artifact_id, producer_id, consumer_id, body, sha256, created_at_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(artifact_id) DO NOTHING",
                    (artifact_id, producer, consumer, body, digest, now),
                )

    def release(
        self,
        agent_id: str,
        task_id: str,
        *,
        fence: int | None = None,
        claim: OverlapClaim | None = None,
    ) -> None:
        if claim is None or claim.owner != agent_id or claim.task_id != task_id:
            raise PermissionError("claim receipt does not match agent/task")
        if fence is not None and claim.fence != fence:
            raise PermissionError("claim fence does not match")
        with self._pool.tx() as conn:
            now = self._clock()
            self._recover_expired(conn, now)
            _row, replay = self._validate_claim(conn, claim, now)
            if replay:
                raise StaleClaim(task_id)
            self._check_agent_claim(conn, claim)
            conn.execute(
                "UPDATE overlap_tasks SET status = 'pending', owner = NULL, "
                "claimed_at_ms = NULL, lease_until_ms = NULL, revision = revision + 1, "
                "fence = fence + 1, updated_at_ms = ? WHERE id = ?",
                (now, task_id),
            )
            conn.execute(
                "DELETE FROM overlap_agent_claims WHERE agent_id = ? AND task_id = ?",
                (agent_id, task_id),
            )

    def read_release_artifact(
        self, agent_id: str, consumer_task_id: str, artifact_id: str
    ) -> bytes:
        """Read only a declared, verified artifact for a member of the consumer project."""
        _text(agent_id, "agent_id")
        _text(consumer_task_id, "consumer_task_id")
        _text(artifact_id, "artifact_id")
        conn = self._pool.conn()
        task = conn.execute(
            "SELECT project_id, requires FROM overlap_tasks WHERE id = ?", (consumer_task_id,)
        ).fetchone()
        if task is None or (
            self.enforce_membership and not self._member(conn, agent_id, task["project_id"])
        ):
            raise PermissionError("artifact read is outside consumer membership")
        edge = conn.execute(
            "SELECT * FROM overlap_release_edges WHERE consumer_id = ? AND artifact_id = ?",
            (consumer_task_id, artifact_id),
        ).fetchone()
        if edge is None or edge["producer_id"] not in json.loads(task["requires"]):
            raise PermissionError("artifact is not a declared consumer release edge")
        artifact = conn.execute(
            "SELECT * FROM overlap_artifacts WHERE artifact_id = ?", (artifact_id,)
        ).fetchone()
        if (
            artifact is None
            or artifact["producer_id"] != edge["producer_id"]
            or artifact["consumer_id"] != consumer_task_id
        ):
            raise PermissionError("artifact is not published")
        body = bytes(artifact["body"])
        if hashlib.sha256(body).hexdigest() != artifact["sha256"]:
            raise ArtifactVerificationError(artifact_id)
        if edge["expected_sha256"] is not None and artifact["sha256"] != edge["expected_sha256"]:
            raise ArtifactVerificationError(artifact_id)
        return body

    def task_status(self, task_id: str) -> dict[str, Any] | None:
        row = self._pool.conn().execute(
            "SELECT id, project_id, status, owner, fence, revision, attempt, result "
            "FROM overlap_tasks WHERE id = ?", (task_id,)
        ).fetchone()
        return None if row is None else dict(row)

    def snapshot(self) -> dict[str, Any]:
        conn = self._pool.conn()
        statuses: dict[str, int] = {}
        attempts: dict[str, int] = {}
        for row in conn.execute("SELECT status, attempt FROM overlap_tasks"):
            statuses[str(row["status"])] = statuses.get(str(row["status"]), 0) + 1
            key = str(int(row["attempt"]))
            attempts[key] = attempts.get(key, 0) + 1
        counters = {
            str(row["name"]): int(row["value"])
            for row in conn.execute("SELECT name, value FROM overlap_counters")
        }
        return {
            "table": "overlap_tasks",
            "rows": sum(statuses.values()),
            "status_counts": dict(sorted(statuses.items())),
            "attempt_counts": dict(sorted(attempts.items())),
            "max_attempt": max((int(k) for k in attempts), default=0),
            "dead_letters": statuses.get("dead", 0),
            "redelivered_tasks": sum(v for k, v in attempts.items() if int(k) > 1),
            "active_agent_claims": conn.execute(
                "SELECT COUNT(*) AS n FROM overlap_agent_claims"
            ).fetchone()["n"],
            "memberships": conn.execute(
                "SELECT COUNT(*) AS n FROM overlap_memberships WHERE active = 1"
            ).fetchone()["n"],
            "release_edges": conn.execute(
                "SELECT COUNT(*) AS n FROM overlap_release_edges"
            ).fetchone()["n"],
            "artifacts": conn.execute("SELECT COUNT(*) AS n FROM overlap_artifacts").fetchone()["n"],
            "counters": counters,
        }

    def close(self) -> None:
        self._pool.close()


__all__ = [
    "ArtifactVerificationError",
    "DependencyScopeError",
    "DurableOverlapQueue",
    "OverlapClaim",
    "OverlapError",
    "ReleaseArtifactError",
    "StaleClaim",
]
