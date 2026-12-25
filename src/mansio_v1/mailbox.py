"""Minimal database-first mailbox core for Mansio v1.

The SQLite database is the only source of truth and the only coordination
point. Every state transition runs in one ``BEGIN IMMEDIATE`` transaction on
the caller's own connection; there is no in-process writer queue, no server,
and no background worker. Multiple threads or processes that open the same
database file serialize through SQLite WAL.

Message state machine::

    pending --claim--> claimed --ack--> acked
       ^                 |
       +--release--------+  (attempt unchanged)
       ^                 |
       +--expiry---------+  (attempt < max_attempts)

    claimed --expiry--> dead  (attempt >= max_attempts)

``revision`` increases on every mutation. ``fence`` increases on every claim,
release, and ``supersede``. ``ack`` and ``renew`` require the exact owner, fence,
revision, and an unexpired lease, so a stale worker cannot commit after its
lease expired, was reclaimed, or was superseded.
Schema coordination: all mailbox tables are namespaced ``mailbox_*`` and the
mailbox schema version lives in its own ``mailbox_meta`` table. The module
never reads or writes the database-global ``PRAGMA user_version``, so a
shared SQLite file owned by another v1 component is not clobbered.

Permissions: a file-backed database and its ``-wal`` / ``-shm`` sidecars are
created and kept owner-only (mode ``0600``).
"""

from __future__ import annotations

import collections
import os
import random
import sqlite3
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

MAILBOX_SCHEMA_VERSION = 1

class _PathGate:
    """Process-wide, strictly FIFO writer admission for one database file (no OS locks).

    Many ``Mailbox`` connections in one process (one per agent thread) would otherwise all retry
    ``BEGIN IMMEDIATE`` every millisecond; those wake-ups compete for the GIL with the one thread that
    holds the SQLite write lock and stretch its hold time. Threads instead queue here and block (no polling).
    ``release`` hands ownership directly to the longest waiter, so a newly arriving thread cannot barge ahead
    of one that has been waiting (a plain ``threading.Lock`` allows that and starved waiters for seconds).
    Writers in other processes still contend in SQLite through the retry loop in ``_begin_immediate``.
    """

    __slots__ = ("__weakref__", "_held", "_m", "_q")

    def __init__(self) -> None:
        self._m = threading.Lock()
        self._q: collections.deque[threading.Event] = collections.deque()
        self._held = False

    def acquire(self, timeout: float) -> bool:
        with self._m:
            if not self._held and not self._q:
                self._held = True
                return True
            ev = threading.Event()
            self._q.append(ev)
        try:
            woken = ev.wait(max(timeout, 0.0))
        except BaseException:
            # Interrupted while queued (KeyboardInterrupt/SystemExit/async exception): never leave
            # a dead waiter in the queue, and pass on ownership if it was already handed to us.
            with self._m:
                if ev.is_set():
                    self._release_locked()
                else:
                    self._q.remove(ev)
            raise
        if woken:
            return True  # release() handed ownership to us
        with self._m:
            if ev.is_set():  # handed over just as the wait timed out: we own it
                return True
            self._q.remove(ev)
            return False

    def _release_locked(self) -> None:
        if self._q:
            self._q.popleft().set()  # ownership passes; ``_held`` stays True
        else:
            self._held = False

    def release(self) -> None:
        with self._m:
            self._release_locked()

    def reset_after_fork(self) -> None:
        self._m = threading.Lock()
        self._q = collections.deque()
        self._held = False


_GATES: weakref.WeakValueDictionary[str, _PathGate] = weakref.WeakValueDictionary()
_GATES_GUARD = threading.Lock()


def _gate_for(path: str) -> _PathGate:
    key = os.path.realpath(path)
    with _GATES_GUARD:
        gate = _GATES.get(key)
        if gate is None:
            gate = _GATES[key] = _PathGate()
        return gate


def _reset_gates_after_fork() -> None:
    # A lock held by a thread that does not exist in the child would never be released.
    global _GATES_GUARD
    _GATES_GUARD = threading.Lock()
    for gate in list(_GATES.values()):
        gate.reset_after_fork()


os.register_at_fork(after_in_child=_reset_gates_after_fork)

_SCHEMA = (
    """
    CREATE TABLE mailbox_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE mailbox_messages (
        id TEXT PRIMARY KEY,
        recipient TEXT NOT NULL,
        sender TEXT NOT NULL DEFAULT '',
        body TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending', 'claimed', 'acked', 'dead')),
        revision INTEGER NOT NULL DEFAULT 1,
        attempt INTEGER NOT NULL DEFAULT 0,
        fence INTEGER NOT NULL DEFAULT 0,
        claim_owner TEXT,
        claimed_at_ms INTEGER,
        lease_until_ms INTEGER,
        acked_at_ms INTEGER,
        result TEXT,
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL
    )
    """,
    "CREATE INDEX idx_mailbox_messages_inbox ON mailbox_messages(recipient, status)",
)

_REQUIRED_MESSAGE_COLUMNS = frozenset(
    {
        "id",
        "recipient",
        "sender",
        "body",
        "status",
        "revision",
        "attempt",
        "fence",
        "claim_owner",
        "claimed_at_ms",
        "lease_until_ms",
        "acked_at_ms",
        "result",
        "created_at_ms",
        "updated_at_ms",
    }
)


def _default_clock_ms() -> int:
    return time.time_ns() // 1_000_000


class MailboxError(Exception):
    """Base class for mailbox errors."""


class NotFound(MailboxError):
    """The message id does not exist."""

    def __init__(self, message_id: str) -> None:
        self.message_id = message_id
        super().__init__(f"message {message_id!r} not found")


class InvalidTransition(MailboxError):
    """The operation is not legal in the message's current status."""

    def __init__(self, message_id: str, status: str, operation: str) -> None:
        self.message_id = message_id
        self.status = status
        self.operation = operation
        super().__init__(f"cannot {operation} message {message_id!r} in status {status!r}")


class RevisionConflict(MailboxError):
    """The caller acted on an outdated message revision."""

    def __init__(self, message_id: str, expected: int, actual: int) -> None:
        self.message_id = message_id
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"revision conflict on {message_id!r}: expected {expected}, actual {actual}"
        )


class StaleFence(MailboxError):
    """The claim was fenced out by expiry, takeover, or supersession."""

    def __init__(self, message_id: str, reason: str) -> None:
        self.message_id = message_id
        self.reason = reason
        super().__init__(f"stale claim on {message_id!r}: {reason}")


class IdConflict(MailboxError):
    """A message id already exists with different content."""

    def __init__(self, message_id: str) -> None:
        self.message_id = message_id
        super().__init__(f"message id {message_id!r} already exists with different content")


class SchemaError(MailboxError):
    """The SQLite file's mailbox schema cannot be used safely."""


class SchemaVersionError(SchemaError):
    """The mailbox schema version is not the version this module supports."""

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"unsupported mailbox schema version: expected {expected}, actual {actual}"
        )


class SchemaMismatch(SchemaError):
    """The mailbox tables or metadata are missing or structurally invalid."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"mailbox schema mismatch: {reason}")


@dataclass(frozen=True, slots=True)
class Message:
    id: str
    recipient: str
    sender: str
    body: str
    status: str
    revision: int
    attempt: int
    fence: int
    claim_owner: str | None
    claimed_at_ms: int | None
    lease_until_ms: int | None
    acked_at_ms: int | None
    result: str | None
    created_at_ms: int
    updated_at_ms: int


@dataclass(frozen=True, slots=True)
class Claim:
    """Durable lease receipt returned by :meth:`Mailbox.claim`."""

    message_id: str
    recipient: str
    sender: str
    body: str
    owner: str
    fence: int
    revision: int
    attempt: int
    claimed_at_ms: int
    lease_until_ms: int


@dataclass(frozen=True, slots=True)
class PendingRef:
    """Lightweight pending-message view for schedulers (no claim columns)."""

    rowid: int
    id: str
    body: str


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    requeued: int = 0
    dead: int = 0


@dataclass(frozen=True, slots=True)
class InboxActivity:
    """Read-only pending/expired counts used as scheduling hints."""

    pending: int
    expired: int


@dataclass(frozen=True, slots=True)
class OutgoingMessage:
    """One deterministic message to enqueue atomically with an ACK.

    ``message_id`` is required so replaying the same ACK never duplicates a
    successor; callers should derive it deterministically from the claim.
    """

    recipient: str
    body: str
    message_id: str
    sender: str = ""


def _require_text(name: str, value: object, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str")
    if not allow_empty and not value:
        raise ValueError(f"{name} must be non-empty")


def _message_from_row(row: sqlite3.Row) -> Message:
    return Message(
        id=row["id"],
        recipient=row["recipient"],
        sender=row["sender"],
        body=row["body"],
        status=row["status"],
        revision=row["revision"],
        attempt=row["attempt"],
        fence=row["fence"],
        claim_owner=row["claim_owner"],
        claimed_at_ms=row["claimed_at_ms"],
        lease_until_ms=row["lease_until_ms"],
        acked_at_ms=row["acked_at_ms"],
        result=row["result"],
        created_at_ms=row["created_at_ms"],
        updated_at_ms=row["updated_at_ms"],
    )


def _claim_from_row(row: sqlite3.Row) -> Claim:
    return Claim(
        message_id=row["id"],
        recipient=row["recipient"],
        sender=row["sender"],
        body=row["body"],
        owner=row["claim_owner"],
        fence=row["fence"],
        revision=row["revision"],
        attempt=row["attempt"],
        claimed_at_ms=row["claimed_at_ms"],
        lease_until_ms=row["lease_until_ms"],
    )


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _read_schema_version(conn: sqlite3.Connection) -> int:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(mailbox_meta)")}
    if not {"key", "value"} <= columns:
        raise SchemaMismatch("mailbox_meta has unexpected columns")
    row = conn.execute(
        "SELECT value FROM mailbox_meta WHERE key = 'schema_version'"
    ).fetchone()
    if row is None:
        raise SchemaMismatch("mailbox_meta is missing schema_version")
    try:
        return int(row["value"])
    except (TypeError, ValueError):
        raise SchemaMismatch(f"invalid mailbox schema_version {row['value']!r}") from None


def _validate_messages_table(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(mailbox_messages)")}
    missing = _REQUIRED_MESSAGE_COLUMNS - columns
    if missing:
        raise SchemaMismatch(
            "mailbox_messages is missing columns: " + ", ".join(sorted(missing))
        )


def _recover_in_tx(
    conn: sqlite3.Connection, now_ms: int, *, recipient: str | None, max_attempts: int
) -> RecoveryReport:
    """Requeue or dead-letter expired claims. Caller holds the write transaction.

    Two set-based UPDATEs (dead at/after ``max_attempts``, otherwise pending)
    replace the per-row SELECT+UPDATE loop. Each affected row still advances
    ``revision`` and clears its claim columns.
    """
    scope = ""
    tail: list[object] = []
    if recipient is not None:
        scope = " AND recipient = ?"
        tail = [recipient]
    dead = conn.execute(
        "UPDATE mailbox_messages SET status = 'dead', revision = revision + 1, "
        "claim_owner = NULL, claimed_at_ms = NULL, lease_until_ms = NULL, "
        "updated_at_ms = ? WHERE status = 'claimed' AND lease_until_ms IS NOT NULL "
        "AND lease_until_ms <= ? AND attempt >= ?" + scope,
        [now_ms, now_ms, max_attempts, *tail],
    ).rowcount
    requeued = conn.execute(
        "UPDATE mailbox_messages SET status = 'pending', revision = revision + 1, "
        "claim_owner = NULL, claimed_at_ms = NULL, lease_until_ms = NULL, "
        "updated_at_ms = ? WHERE status = 'claimed' AND lease_until_ms IS NOT NULL "
        "AND lease_until_ms <= ? AND attempt < ?" + scope,
        [now_ms, now_ms, max_attempts, *tail],
    ).rowcount
    return RecoveryReport(requeued=requeued, dead=dead)


class Mailbox:
    """One connection to a SQLite WAL mailbox. Use one instance per thread.

    ``clock`` returns integer milliseconds and is injectable for deterministic
    tests. ``max_attempts`` bounds the number of claims: ``attempt`` increments
    on each claim and is preserved by ``release``, so a release spends one
    claim of the budget (after ``max_attempts - 1`` releases the next claim is
    the final attempt). A claimed message whose lease expires with
    ``attempt >= max_attempts`` moves to ``dead``.

    ``local_write_admission`` (default ``False``, explicit opt-in): threads of this process that
    write to the same database file queue strictly FIFO before ``BEGIN IMMEDIATE`` instead of all
    retrying it. It removes the retry storm that collapses throughput at N=512-1024 logical agents (the
    harness runs 8 shard processes, so about 64-128 writer threads per process); the measured cost is a higher claim latency tail at small N (about 1.2-1.5x
    claim-hit p99 at N=128, see research/a7_perf). Other processes still contend in SQLite. The
    gate is memory-only, is not re-entrant (a nested write on the same Mailbox waits
    ``busy_timeout_ms`` and fails with ``database is locked``) and is not safe against
    asynchronous exceptions delivered at every bytecode boundary.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Callable[[], int] | None = None,
        max_attempts: int = 3,
        busy_timeout_ms: int = 10_000,
        local_write_admission: bool = False,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if busy_timeout_ms < 0:
            raise ValueError("busy_timeout_ms must be non-negative")
        self._path = str(path)
        self._clock = clock or _default_clock_ms
        self._max_attempts = max_attempts
        self._busy_timeout_ms = busy_timeout_ms
        self._retry_rng = random.Random()
        self._is_memory = self._path == ":memory:"
        if not self._is_memory:
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            self._secure_db_files(create=True)
        self._conn = self._connect(busy_timeout_ms)
        self._gate: _PathGate | None = None
        self._gate_held = False
        try:
            if local_write_admission and not self._is_memory:
                self._gate = _gate_for(self._path)
            # Writes use _begin_immediate's short jittered retry loop instead
            # of SQLite's default busy-handler backoff (1-100 ms sleeps).
            self._conn.execute("PRAGMA busy_timeout = 0")
            self._init_schema()
        except BaseException:
            self._conn.close()
            raise
        if not self._is_memory:
            self._secure_db_files(create=False)

    def _secure_db_files(self, *, create: bool) -> None:
        if self._is_memory:
            return
        if create:
            try:
                fd = os.open(
                    self._path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600
                )
            except FileExistsError:
                pass
            else:
                os.close(fd)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(self._path + suffix, 0o600)
            except FileNotFoundError:
                pass

    def _connect(self, busy_timeout_ms: int) -> sqlite3.Connection:
        # Concurrent first opens can race on the WAL mode switch. Read the mode
        # first and retry the switch with a short wait; later opens are no-ops.
        deadline = time.monotonic() + max(busy_timeout_ms, 1_000) / 1_000
        while True:
            conn = sqlite3.connect(
                self._path, timeout=busy_timeout_ms / 1000, isolation_level=None
            )
            conn.row_factory = sqlite3.Row
            try:
                conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
                mode = conn.execute("PRAGMA journal_mode").fetchone()
                if mode is not None and str(mode[0]).lower() != "wal":
                    conn.execute("PRAGMA busy_timeout = 50")
                    conn.execute("PRAGMA journal_mode = WAL").fetchone()
                    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
                conn.execute("PRAGMA synchronous = FULL")
                conn.execute("PRAGMA foreign_keys = ON")
                return conn
            except sqlite3.OperationalError as exc:
                conn.close()
                message = str(exc).lower()
                if "locked" not in message and "busy" not in message:
                    raise
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)

    def _init_schema(self) -> None:
        """Create or validate the namespaced mailbox schema atomically.

        Never writes ``PRAGMA user_version``: that value belongs to the whole
        database file and may be owned by another v1 component. An existing
        mailbox schema at another version, or an unversioned mailbox table, is
        rejected instead of being adopted, downgraded, or overwritten.
        """
        with self._tx() as conn:
            has_meta = _table_exists(conn, "mailbox_meta")
            has_messages = _table_exists(conn, "mailbox_messages")
            if has_meta:
                version = _read_schema_version(conn)
                if version != MAILBOX_SCHEMA_VERSION:
                    raise SchemaVersionError(MAILBOX_SCHEMA_VERSION, version)
                if not has_messages:
                    raise SchemaMismatch(
                        "mailbox_meta exists but mailbox_messages is missing"
                    )
                _validate_messages_table(conn)
                return
            if has_messages:
                raise SchemaMismatch(
                    "mailbox_messages exists without mailbox_meta; "
                    "refusing to adopt an unversioned schema"
                )
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO mailbox_meta (key, value) VALUES ('schema_version', ?)",
                (str(MAILBOX_SCHEMA_VERSION),),
            )

    def _now(self) -> int:
        now = self._clock()
        if not isinstance(now, int) or isinstance(now, bool):
            raise TypeError("clock must return int milliseconds")
        return now

    def _begin_immediate(self, conn: sqlite3.Connection) -> None:
        """Acquire the write lock with short, jittered retries.

        Threads of this process first queue FIFO behind ``_acquire_gate`` so only one of
        them at a time retries here; the retry loop then mostly resolves contention with
        other processes. SQLite's default busy handler sleeps 1, 2, 5, 10, ..., 100 ms between
        attempts. Under multi-worker contention a waiter can sleep through
        many short free windows while an eager worker re-enters the lock; a
        bounded 0.5-2 ms jittered retry keeps every waiter in contention. The
        total wait remains bounded by ``busy_timeout_ms``.
        """
        deadline = time.monotonic() + self._busy_timeout_ms / 1000.0
        self._acquire_gate(deadline)
        try:
            while True:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    return
                except sqlite3.OperationalError as exc:
                    message = str(exc).lower()
                    if "locked" not in message and "busy" not in message:
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise
                    time.sleep(
                        min(remaining, 0.0005 + self._retry_rng.random() * 0.0015)
                    )
        except BaseException:
            self._release_gate()
            raise

    def _acquire_gate(self, deadline: float) -> None:
        """Queue behind other writer threads of this process for one database file.

        Pure admission control in front of ``BEGIN IMMEDIATE``. Correctness still rests on
        SQLite's own write lock and the fence/revision checks inside the transaction; other
        writers (other processes, or code that does not use the gate) only contend in SQLite as
        before, and a wait beyond ``deadline`` raises the same busy error SQLite would.

        Not re-entrant: a thread that starts a second write transaction on the same database
        while holding the gate waits for itself and fails with ``database is locked`` after
        ``busy_timeout_ms`` (before the gate this failed at once with "cannot start a transaction
        within a transaction").
        """
        gate = self._gate
        if gate is None:
            return
        if not gate.acquire(max(deadline - time.monotonic(), 0.0)):
            raise sqlite3.OperationalError("database is locked")
        self._gate_held = True

    def _release_gate(self) -> None:
        if self._gate_held and self._gate is not None:
            self._gate_held = False
            self._gate.release()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._conn
        self._begin_immediate(conn)
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            self._release_gate()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- ingress ---------------------------------------------------------

    def enqueue(
        self,
        recipient: str,
        body: str,
        *,
        sender: str = "",
        message_id: str | None = None,
    ) -> Message:
        """Insert a pending message atomically.

        Replaying the same ``(message_id, recipient, sender, body)`` is
        idempotent and returns the stored message unchanged (same revision).
        Reusing an id with different content raises :class:`IdConflict`.
        """
        _require_text("recipient", recipient)
        _require_text("body", body, allow_empty=True)
        _require_text("sender", sender, allow_empty=True)
        if message_id is None:
            message_id = uuid.uuid4().hex
        else:
            _require_text("message_id", message_id)
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT * FROM mailbox_messages WHERE id = ?", (message_id,)
            ).fetchone()
            if existing is not None:
                if (
                    existing["recipient"] == recipient
                    and existing["sender"] == sender
                    and existing["body"] == body
                ):
                    return _message_from_row(existing)
                raise IdConflict(message_id)
            now = self._now()
            conn.execute(
                "INSERT INTO mailbox_messages ("
                "id, recipient, sender, body, status, revision, attempt, fence, "
                "created_at_ms, updated_at_ms"
                ") VALUES (?, ?, ?, ?, 'pending', 1, 0, 0, ?, ?)",
                (message_id, recipient, sender, body, now, now),
            )
            row = conn.execute(
                "SELECT * FROM mailbox_messages WHERE id = ?", (message_id,)
            ).fetchone()
            return _message_from_row(row)

    # -- claim / lease ---------------------------------------------------

    def claim(self, recipient: str, owner: str, *, lease_ms: int) -> Claim | None:
        """Claim the oldest pending message for ``recipient``, or return None.

        Expired claims for the recipient are recovered in the same transaction
        before selection: requeued while below ``max_attempts``, else dead.
        """
        _require_text("recipient", recipient)
        _require_text("owner", owner)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._tx() as conn:
            now = self._now()
            _recover_in_tx(
                conn, now, recipient=recipient, max_attempts=self._max_attempts
            )
            row = conn.execute(
                "SELECT id, sender, body, attempt, fence, revision FROM mailbox_messages "
                "WHERE recipient = ? AND status = 'pending' ORDER BY rowid LIMIT 1",
                (recipient,),
            ).fetchone()
            if row is None:
                return None
            return self._claim_row_in_tx(conn, row, recipient, owner, now, lease_ms)

    @staticmethod
    def _claim_row_in_tx(
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        recipient: str,
        owner: str,
        now: int,
        lease_ms: int,
    ) -> Claim:
        """Transition the pending ``row`` to claimed and build its receipt.

        The row was read under the same write transaction, so the receipt is
        derived from those values instead of re-selecting the updated row.
        """
        lease_until = now + lease_ms
        conn.execute(
            "UPDATE mailbox_messages SET status = 'claimed', attempt = attempt + 1, "
            "fence = fence + 1, revision = revision + 1, claim_owner = ?, "
            "claimed_at_ms = ?, lease_until_ms = ?, updated_at_ms = ? "
            "WHERE id = ?",
            (owner, now, lease_until, now, row["id"]),
        )
        return Claim(
            message_id=row["id"],
            recipient=recipient,
            sender=row["sender"],
            body=row["body"],
            owner=owner,
            fence=row["fence"] + 1,
            revision=row["revision"] + 1,
            attempt=row["attempt"] + 1,
            claimed_at_ms=now,
            lease_until_ms=lease_until,
        )

    def claim_specific(
        self, message_id: str, recipient: str, owner: str, *, lease_ms: int
    ) -> Claim | None:
        """Claim one named pending message for ``recipient`` atomically.

        Expired claims for ``recipient`` are recovered in the same transaction
        first. Returns ``None`` without changing attempts/fences when the row
        is absent, belongs to another recipient, or is not ``pending`` (for
        example dependency-blocked or already claimed).
        """
        _require_text("message_id", message_id)
        _require_text("recipient", recipient)
        _require_text("owner", owner)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._tx() as conn:
            now = self._now()
            _recover_in_tx(
                conn, now, recipient=recipient, max_attempts=self._max_attempts
            )
            row = conn.execute(
                "SELECT id, recipient, status, sender, body, attempt, fence, revision "
                "FROM mailbox_messages WHERE id = ?",
                (message_id,),
            ).fetchone()
            if (
                row is None
                or row["recipient"] != recipient
                or row["status"] != "pending"
            ):
                return None
            return self._claim_row_in_tx(conn, row, recipient, owner, now, lease_ms)

    def release(self, claim: Claim) -> Message:
        """Atomically return a live claimed message to ``pending``.

        Requires the exact owner, fence, revision, and an unexpired lease.
        Advances revision and fence so the released receipt cannot later ACK;
        the attempt count is preserved for the next claim, so a release spends
        one claim of the ``max_attempts`` budget (releases alone never
        dead-letter a message).
        """
        if not isinstance(claim, Claim):
            raise TypeError("claim must be a Claim")
        with self._tx() as conn:
            now = self._now()
            self._require_live_claim(conn, claim, operation="release")
            conn.execute(
                "UPDATE mailbox_messages SET status = 'pending', "
                "revision = revision + 1, fence = fence + 1, claim_owner = NULL, "
                "claimed_at_ms = NULL, lease_until_ms = NULL, updated_at_ms = ? "
                "WHERE id = ?",
                (now, claim.message_id),
            )
            updated = conn.execute(
                "SELECT * FROM mailbox_messages WHERE id = ?", (claim.message_id,)
            ).fetchone()
            return _message_from_row(updated)

    @contextmanager
    def fenced_transaction(self, claim: Claim) -> Iterator[sqlite3.Connection]:
        """Yield the connection inside ``BEGIN IMMEDIATE`` for a live claim.

        The claim is validated before the callback and again before COMMIT, so
        a lease expiry during the callback fences the write. The callback must
        not call ``Mailbox`` methods; transaction-control statements issued by
        the callback are denied with :class:`MailboxError`. Use the yielded
        connection only for tables owned by the caller's layer.
        """
        if not isinstance(claim, Claim):
            raise TypeError("claim must be a Claim")
        conn = self._conn
        self._begin_immediate(conn)
        denied_transaction: list[str] = []

        def _deny_transaction(
            action: int,
            arg1: str | None,
            arg2: str | None,
            dbname: str | None,
            trigger: str | None,
        ) -> int:
            _ = (arg2, dbname, trigger)
            if action in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT):
                denied_transaction.append(str(arg1))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        try:
            self._require_live_claim(conn, claim, operation="fenced_transaction")
            conn.set_authorizer(_deny_transaction)
            try:
                yield conn
            except sqlite3.DatabaseError as exc:
                if denied_transaction:
                    raise MailboxError(
                        "fenced transaction callback must not commit or roll back"
                    ) from exc
                raise
            finally:
                conn.set_authorizer(None)
            if denied_transaction:
                raise MailboxError(
                    "fenced transaction callback must not commit or roll back"
                )
            if not conn.in_transaction:
                raise MailboxError(
                    "fenced transaction callback must not commit or roll back"
                )
            self._require_live_claim(conn, claim, operation="fenced_transaction")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            self._release_gate()

    def renew(self, claim: Claim, *, lease_ms: int) -> Claim:
        """Extend a live claim's lease. Advances revision and returns a new Claim."""
        if not isinstance(claim, Claim):
            raise TypeError("claim must be a Claim")
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._tx() as conn:
            now = self._now()
            row = self._fetch_claim_row(conn, claim.message_id)
            if row["status"] == "claimed" and now >= row["lease_until_ms"]:
                raise StaleFence(claim.message_id, "lease_expired")
            if row["fence"] != claim.fence or row["claim_owner"] != claim.owner:
                raise StaleFence(claim.message_id, "fenced")
            if row["status"] != "claimed":
                raise InvalidTransition(claim.message_id, row["status"], "renew")
            if row["revision"] != claim.revision:
                raise RevisionConflict(claim.message_id, claim.revision, row["revision"])
            new_revision = row["revision"] + 1
            new_lease_until = now + lease_ms
            conn.execute(
                "UPDATE mailbox_messages SET revision = ?, lease_until_ms = ?, updated_at_ms = ? "
                "WHERE id = ?",
                (new_revision, new_lease_until, now, claim.message_id),
            )
            return replace(claim, revision=new_revision, lease_until_ms=new_lease_until)

    # -- ack / supersede -------------------------------------------------

    def ack(self, claim: Claim, *, result: str | None = None) -> Message:
        """Terminally acknowledge a claimed message.

        Requires matching owner, fence, revision, and an unexpired lease.
        Replaying the ack for the claim that committed it is idempotent.
        """
        if not isinstance(claim, Claim):
            raise TypeError("claim must be a Claim")
        if result is not None:
            _require_text("result", result, allow_empty=True)
        with self._tx() as conn:
            now = self._now()
            row = self._fetch_claim_row(conn, claim.message_id)
            if (
                row["status"] == "acked"
                and row["fence"] == claim.fence
                and row["claim_owner"] == claim.owner
            ):
                return _message_from_row(row)
            if row["status"] == "claimed" and now >= row["lease_until_ms"]:
                raise StaleFence(claim.message_id, "lease_expired")
            if row["fence"] != claim.fence or row["claim_owner"] != claim.owner:
                raise StaleFence(claim.message_id, "fenced")
            if row["status"] != "claimed":
                raise InvalidTransition(claim.message_id, row["status"], "ack")
            if row["revision"] != claim.revision:
                raise RevisionConflict(claim.message_id, claim.revision, row["revision"])
            conn.execute(
                "UPDATE mailbox_messages SET status = 'acked', revision = revision + 1, "
                "acked_at_ms = ?, updated_at_ms = ?, result = ? WHERE id = ?",
                (now, now, result, claim.message_id),
            )
            updated = conn.execute(
                "SELECT * FROM mailbox_messages WHERE id = ?", (claim.message_id,)
            ).fetchone()
            return _message_from_row(updated)

    def ack_with_messages(
        self,
        claim: Claim,
        *,
        result: str | None = None,
        next_messages: Iterable[OutgoingMessage] = (),
    ) -> Message:
        """Atomically ACK a claim and enqueue deterministic successor messages.

        The same owner/fence/revision/live-lease checks as :meth:`ack` apply.
        Successor insertion and the ACK commit or roll back together; existing
        rows with the same id and content are idempotent no-ops, while a
        conflicting id/body rolls back the whole transaction. Replaying the
        committed ACK with the same successors returns the stored message.
        """
        if not isinstance(claim, Claim):
            raise TypeError("claim must be a Claim")
        if result is not None:
            _require_text("result", result, allow_empty=True)
        drafts = tuple(next_messages)
        for draft in drafts:
            if not isinstance(draft, OutgoingMessage):
                raise TypeError("next_messages entries must be OutgoingMessage")
            _require_text("recipient", draft.recipient)
            _require_text("body", draft.body, allow_empty=True)
            _require_text("sender", draft.sender, allow_empty=True)
            _require_text("message_id", draft.message_id)
            if draft.message_id == claim.message_id:
                raise IdConflict(draft.message_id)
        with self._tx() as conn:
            now = self._now()
            row = self._fetch_claim_row(conn, claim.message_id)
            if (
                row["status"] == "acked"
                and row["fence"] == claim.fence
                and row["claim_owner"] == claim.owner
            ):
                self._validate_acked_replay(conn, drafts)
                return _message_from_row(row)
            self._require_live_claim(conn, claim, operation="ack")
            for draft in drafts:
                existing = conn.execute(
                    "SELECT * FROM mailbox_messages WHERE id = ?",
                    (draft.message_id,),
                ).fetchone()
                if existing is not None:
                    if (
                        existing["recipient"] != draft.recipient
                        or existing["sender"] != draft.sender
                        or existing["body"] != draft.body
                    ):
                        raise IdConflict(draft.message_id)
                    continue
                conn.execute(
                    "INSERT INTO mailbox_messages ("
                    "id, recipient, sender, body, status, revision, attempt, fence, "
                    "created_at_ms, updated_at_ms"
                    ") VALUES (?, ?, ?, ?, 'pending', 1, 0, 0, ?, ?)",
                    (
                        draft.message_id,
                        draft.recipient,
                        draft.sender,
                        draft.body,
                        now,
                        now,
                    ),
                )
            conn.execute(
                "UPDATE mailbox_messages SET status = 'acked', revision = revision + 1, "
                "acked_at_ms = ?, updated_at_ms = ?, result = ? WHERE id = ?",
                (now, now, result, claim.message_id),
            )
            updated = conn.execute(
                "SELECT * FROM mailbox_messages WHERE id = ?", (claim.message_id,)
            ).fetchone()
            return _message_from_row(updated)

    @staticmethod
    def _validate_acked_replay(
        conn: sqlite3.Connection, drafts: tuple[OutgoingMessage, ...]
    ) -> None:
        for draft in drafts:
            existing = conn.execute(
                "SELECT * FROM mailbox_messages WHERE id = ?", (draft.message_id,)
            ).fetchone()
            if existing is None:
                raise MailboxError(
                    f"acked claim replay is missing next message {draft.message_id!r}"
                )
            if (
                existing["recipient"] != draft.recipient
                or existing["sender"] != draft.sender
                or existing["body"] != draft.body
            ):
                raise IdConflict(draft.message_id)

    def supersede(
        self, message_id: str, body: str, *, expected_revision: int
    ) -> Message:
        """Replace a pending or claimed message's body and reopen it.

        Requires ``expected_revision``. Advances both revision and fence and
        clears any claim, so the previous worker's claim is fenced out.
        """
        _require_text("message_id", message_id)
        _require_text("body", body, allow_empty=True)
        with self._tx() as conn:
            now = self._now()
            row = conn.execute(
                "SELECT * FROM mailbox_messages WHERE id = ?", (message_id,)
            ).fetchone()
            if row is None:
                raise NotFound(message_id)
            if row["revision"] != expected_revision:
                raise RevisionConflict(message_id, expected_revision, row["revision"])
            if row["status"] in ("acked", "dead"):
                raise InvalidTransition(message_id, row["status"], "supersede")
            conn.execute(
                "UPDATE mailbox_messages SET body = ?, status = 'pending', "
                "revision = revision + 1, fence = fence + 1, attempt = 0, "
                "claim_owner = NULL, claimed_at_ms = NULL, lease_until_ms = NULL, "
                "updated_at_ms = ? WHERE id = ?",
                (body, now, message_id),
            )
            updated = conn.execute(
                "SELECT * FROM mailbox_messages WHERE id = ?", (message_id,)
            ).fetchone()
            return _message_from_row(updated)

    # -- recovery and reads ----------------------------------------------

    def recover_expired(self, *, recipient: str | None = None) -> RecoveryReport:
        """Recover all expired claims, optionally limited to one recipient.

        :meth:`claim` performs the same recovery lazily for its recipient, so
        this method is only needed for explicit scans or tests.
        """
        if recipient is not None:
            _require_text("recipient", recipient)
        with self._tx() as conn:
            return _recover_in_tx(
                conn,
                self._now(),
                recipient=recipient,
                max_attempts=self._max_attempts,
            )

    def get(self, message_id: str) -> Message | None:
        _require_text("message_id", message_id)
        row = self._conn.execute(
            "SELECT * FROM mailbox_messages WHERE id = ?", (message_id,)
        ).fetchone()
        return _message_from_row(row) if row is not None else None

    def list_messages(
        self, *, recipient: str | None = None, status: str | None = None
    ) -> list[Message]:
        clauses: list[str] = []
        params: list[object] = []
        if recipient is not None:
            _require_text("recipient", recipient)
            clauses.append("recipient = ?")
            params.append(recipient)
        if status is not None:
            _require_text("status", status)
            clauses.append("status = ?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM mailbox_messages{where} ORDER BY rowid", params
        ).fetchall()
        return [_message_from_row(row) for row in rows]

    def peek_pending(
        self, recipient: str, *, limit: int = 64, after_rowid: int = 0
    ) -> list[PendingRef]:
        """Return up to ``limit`` pending messages in FIFO (rowid) order.

        Read-only: takes no write lock and materializes only ``rowid``, ``id``
        and ``body``. Resume a scan with ``after_rowid`` set to the last
        returned ``rowid``. The result is a snapshot; callers must claim with
        :meth:`claim_specific` or :meth:`claim_first_of`, which re-validate under
        the write lock.
        """
        _require_text("recipient", recipient)
        if limit < 1:
            raise ValueError("limit must be positive")
        rows = self._conn.execute(
            "SELECT rowid, id, body FROM mailbox_messages "
            "WHERE recipient = ? AND status = 'pending' AND rowid > ? "
            "ORDER BY rowid LIMIT ?",
            (recipient, after_rowid, limit),
        ).fetchall()
        return [PendingRef(row[0], row[1], row[2]) for row in rows]

    def acked_ids(self, message_ids: Iterable[str]) -> set[str]:
        """Return the subset of ``message_ids`` currently in status ``acked``.

        Read-only, set-based primary-key lookups; cost is independent of how
        many acked messages exist. ``acked`` is terminal (never reopened), so a
        positive answer stays true.
        """
        wanted = list(dict.fromkeys(message_ids))
        found: set[str] = set()
        for start in range(0, len(wanted), 500):
            chunk = wanted[start : start + 500]
            marks = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT id FROM mailbox_messages WHERE status = 'acked' AND id IN ({marks})",
                chunk,
            ).fetchall()
            found.update(row[0] for row in rows)
        return found

    def inbox_activity(self, recipients: Iterable[str]) -> dict[str, InboxActivity]:
        """Return pending and expired-claim counts for the requested inboxes.

        This is a read-only, bounded batch for a shared readiness poller. Each
        chunk uses the ``(recipient, status)`` index; no acked history is read.
        Recipients appear twice in the UNION, so 400-row chunks also stay below
        SQLite's legacy 999-variable limit.
        Counts are snapshots and hints only: claim/recovery still revalidate all
        durable state under the write lock. Empty input performs no query.
        """
        wanted = list(dict.fromkeys(recipients))
        for recipient in wanted:
            _require_text("recipient", recipient)
        found: dict[str, InboxActivity] = {}
        now = self._now()
        for start in range(0, len(wanted), 400):
            chunk = wanted[start : start + 400]
            marks = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                "SELECT recipient, "
                "SUM(CASE WHEN kind = 0 THEN n ELSE 0 END), "
                "SUM(CASE WHEN kind = 1 THEN n ELSE 0 END) FROM ("
                "SELECT recipient, 0 AS kind, COUNT(*) AS n FROM mailbox_messages "
                f"WHERE recipient IN ({marks}) AND status = 'pending' GROUP BY recipient "
                "UNION ALL "
                "SELECT recipient, 1 AS kind, COUNT(*) AS n FROM mailbox_messages "
                f"WHERE recipient IN ({marks}) AND status = 'claimed' "
                "AND lease_until_ms IS NOT NULL AND lease_until_ms <= ? "
                "GROUP BY recipient) GROUP BY recipient",
                [*chunk, *chunk, now],
            ).fetchall()
            found.update(
                (row[0], InboxActivity(pending=row[1], expired=row[2])) for row in rows
            )
        return found

    def has_expired_claims(self, *, recipient: str | None = None) -> bool:
        """Read-only check: does any claim's lease lie at or before now?

        Lets callers skip the recovery write transaction on idle polls.
        """
        sql = (
            "SELECT 1 FROM mailbox_messages WHERE status = 'claimed' "
            "AND lease_until_ms IS NOT NULL AND lease_until_ms <= ?"
        )
        params: list[object] = [self._now()]
        if recipient is not None:
            _require_text("recipient", recipient)
            sql += " AND recipient = ?"
            params.append(recipient)
        return self._conn.execute(sql + " LIMIT 1", params).fetchone() is not None

    def _require_live_claim(
        self, conn: sqlite3.Connection, claim: Claim, *, operation: str
    ) -> sqlite3.Row:
        now = self._now()
        row = self._fetch_claim_row(conn, claim.message_id)
        if row["status"] == "claimed" and now >= row["lease_until_ms"]:
            raise StaleFence(claim.message_id, "lease_expired")
        if row["fence"] != claim.fence or row["claim_owner"] != claim.owner:
            raise StaleFence(claim.message_id, "fenced")
        if row["status"] != "claimed":
            raise InvalidTransition(claim.message_id, row["status"], operation)
        if row["revision"] != claim.revision:
            raise RevisionConflict(claim.message_id, claim.revision, row["revision"])
        return row

    @staticmethod
    def _fetch_claim_row(
        conn: sqlite3.Connection, message_id: str
    ) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM mailbox_messages WHERE id = ?", (message_id,)
        ).fetchone()
        if row is None:
            raise NotFound(message_id)
        return row

    # -- batched candidate claim ---------------------------------------------

    def _recover_if_expired(
        self, conn: sqlite3.Connection, now: int, recipient: str
    ) -> None:
        """Run the recovery UPDATEs only when a lease for ``recipient`` expired."""
        expired = conn.execute(
            "SELECT 1 FROM mailbox_messages WHERE recipient = ? "
            "AND status = 'claimed' AND lease_until_ms IS NOT NULL "
            "AND lease_until_ms <= ? LIMIT 1",
            (recipient, now),
        ).fetchone()
        if expired is not None:
            _recover_in_tx(
                conn, now, recipient=recipient, max_attempts=self._max_attempts
            )

    def claim_first_of(
        self,
        message_ids: Sequence[str],
        recipient: str,
        owner: str,
        *,
        lease_ms: int,
    ) -> Claim | None:
        """Claim the oldest still-pending message among ``message_ids``.

        One write transaction replaces one transaction per candidate: losing a
        race on a candidate costs a row filter, not a write lock. Returns
        ``None`` when none of the ids is pending for ``recipient``. Same
        recipient scoping, recovery and fence/attempt/revision effects as
        :meth:`claim_specific` for the row it picks.
        """
        self._check_claim_first_of_args(message_ids, recipient, owner, lease_ms)
        with self._tx() as conn:
            return self._claim_first_of_in_tx(
                conn, tuple(message_ids), recipient, owner, lease_ms
            )

    @staticmethod
    def _check_claim_first_of_args(
        message_ids: Sequence[str], recipient: str, owner: str, lease_ms: int
    ) -> None:
        if not message_ids:
            raise ValueError("message_ids must be non-empty")
        for mid in message_ids:
            _require_text("message_id", mid)
        _require_text("recipient", recipient)
        _require_text("owner", owner)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")

    def _claim_first_of_in_tx(
        self,
        conn: sqlite3.Connection,
        message_ids: tuple[str, ...],
        recipient: str,
        owner: str,
        lease_ms: int,
    ) -> Claim | None:
        now = self._now()
        self._recover_if_expired(conn, now, recipient)
        marks = ",".join("?" * len(message_ids))
        row = conn.execute(
            "SELECT id, sender, body, attempt, fence, revision FROM mailbox_messages "
            f"WHERE recipient = ? AND status = 'pending' AND id IN ({marks}) "
            "ORDER BY rowid LIMIT 1",
            (recipient, *message_ids),
        ).fetchone()
        if row is None:
            return None
        return self._claim_row_in_tx(conn, row, recipient, owner, now, lease_ms)
