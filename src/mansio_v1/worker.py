"""Crash-safe mailbox worker for Mansio v1.

The worker is the narrow vertical slice between the durable mailbox and a
runtime adapter:

* **Wake is a hint.** ``wake_hint()`` only marks that a poll is wanted.  The
  worker still claims work from the SQLite mailbox; a wake without a row does
  nothing and a row without a wake is still delivered.
* **Poll / claim / ACK.** Claims use the mailbox lease and fence.  The worker
  renews the lease (which also checks owner, fence, and revision) after the
  adapter returns and before committing.
* **Idempotent side effects.** Completed runtime output is written to a
  namespaced ``runtime_effects`` journal keyed by message id and body digest.
  A crash after the journal commit but before ACK replays the stored result
  without calling the runtime again.  Replies use deterministic message ids,
  and artifact publication is idempotent, so a crash after ACK before reply
  is repaired by ``flush_pending_effects()``.
* **Fencing / revision.** A superseded message, an expired lease, or a stale
  owner fails ``renew``/``ack``; the worker discards the result and never
  sends its reply.  A superseded body has a different digest and therefore a
  different effect key, so a stale result is never reused for new content.
* **Artifact handoff.** An envelope may carry an ``ArtifactRef``.  The worker
  resolves and verifies it through ``LocalCas`` before invoking the adapter;
  an adapter may return artifact bytes that the worker publishes and attaches
  to its deterministic reply.
* **Safe point, budget, hop.** The worker refuses to claim when the adapter
  is not at a verified safe point or the circuit breaker is open.  Messages at
  the configured hop limit are acknowledged as suppressed without invoking
  the runtime, and stay readable in the mailbox.
"""

from __future__ import annotations

import hashlib
import json
import signal
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from mansio_v1.artifacts import ArtifactContractError, ArtifactError, ArtifactRef, LocalCas
from mansio_v1.db import connect
from mansio_v1.envelope import MAX_HOP, MAX_TEXT_CHARS, Envelope, EnvelopeError
from mansio_v1.mailbox import (
    Claim,
    InvalidTransition,
    Mailbox,
    Message,
    NotFound,
    RevisionConflict,
    StaleFence,
)
from mansio_v1.runtime import (
    DEFAULT_LEASE_MS,
    ArtifactPayload,
    BreakerState,
    CircuitBreaker,
    RuntimeAdapter,
    SafePointPolicy,
    TurnRequest,
    TurnResult,
    WakeBudget,
    validate_lease_for_adapter,
)

RUNTIME_DB_SCHEMA_VERSION = 1

_RUNTIME_SCHEMA = (
    """
    CREATE TABLE runtime_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE runtime_effects (
        effect_key TEXT PRIMARY KEY,
        message_id TEXT NOT NULL,
        content_sha256 TEXT NOT NULL,
        owner TEXT NOT NULL,
        fence INTEGER NOT NULL,
        revision INTEGER NOT NULL,
        result_json TEXT NOT NULL,
        reply_to TEXT,
        reply_message_id TEXT,
        reply_body TEXT,
        state TEXT NOT NULL DEFAULT 'computed'
            CHECK (state IN ('computed', 'acked', 'done', 'stale')),
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL
    )
    """,
    "CREATE INDEX idx_runtime_effects_message ON runtime_effects(message_id)",
    "CREATE INDEX idx_runtime_effects_state ON runtime_effects(state)",
)

_REQUIRED_EFFECT_COLUMNS = frozenset(
    {
        "effect_key",
        "message_id",
        "content_sha256",
        "owner",
        "fence",
        "revision",
        "result_json",
        "reply_to",
        "reply_message_id",
        "reply_body",
        "state",
        "created_at_ms",
        "updated_at_ms",
    }
)


class WorkerError(Exception):
    """Base error for worker operations."""


class RuntimeSchemaError(WorkerError):
    """The runtime journal schema cannot be used safely."""


class RuntimeSchemaVersionError(RuntimeSchemaError):
    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"unsupported runtime schema version: expected {expected}, actual {actual}"
        )


class RuntimeSchemaMismatch(RuntimeSchemaError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"runtime schema mismatch: {reason}")


class AdapterOutputError(WorkerError):
    """The adapter returned a value that cannot be published or replied."""


_BREAKER_FAILURE_STATUSES = frozenset({"runtime_error", "invalid_output"})


@dataclass(frozen=True, slots=True)
class RunResult:
    """Outcome of one ``poll_once`` call."""

    status: str
    message_id: str | None = None
    fence: int | None = None
    revision: int | None = None
    reply_to: str | None = None
    reply_message_id: str | None = None
    reused_effect: bool = False
    woke_hint: bool = False
    detail: str = ""


def _default_clock_ms() -> int:
    return time.time_ns() // 1_000_000


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _EffectJournal:
    """Namespaced SQLite journal sharing the v1 database file."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        clock: Callable[[], int],
        busy_timeout_ms: int = 10_000,
    ) -> None:
        self._path = str(db_path)
        self._clock = clock
        self._busy_timeout_ms = busy_timeout_ms
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = connect(self._path, busy_timeout_ms=busy_timeout_ms)
        try:
            self._init_schema()
        except BaseException:
            self._conn.close()
            raise

    def _init_schema(self) -> None:
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            has_meta = _table_exists(conn, "runtime_meta")
            has_effects = _table_exists(conn, "runtime_effects")
            if has_meta:
                meta_columns = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(runtime_meta)")
                }
                if not {"key", "value"} <= meta_columns:
                    raise RuntimeSchemaMismatch(
                        "runtime_meta has unexpected columns"
                    )
                row = conn.execute(
                    "SELECT value FROM runtime_meta WHERE key = 'schema_version'"
                ).fetchone()
                if row is None:
                    raise RuntimeSchemaMismatch("runtime_meta is missing schema_version")
                try:
                    version = int(row["value"])
                except (TypeError, ValueError):
                    raise RuntimeSchemaMismatch(
                        f"invalid runtime schema_version {row['value']!r}"
                    ) from None
                if version != RUNTIME_DB_SCHEMA_VERSION:
                    raise RuntimeSchemaVersionError(
                        RUNTIME_DB_SCHEMA_VERSION, version
                    )
                if not has_effects:
                    raise RuntimeSchemaMismatch(
                        "runtime_meta exists but runtime_effects is missing"
                    )
                columns = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(runtime_effects)")
                }
                missing = _REQUIRED_EFFECT_COLUMNS - columns
                if missing:
                    raise RuntimeSchemaMismatch(
                        "runtime_effects is missing columns: "
                        + ", ".join(sorted(missing))
                    )
                conn.execute("COMMIT")
                return
            if has_effects:
                raise RuntimeSchemaMismatch(
                    "runtime_effects exists without runtime_meta; refusing to adopt"
                )
            for statement in _RUNTIME_SCHEMA:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO runtime_meta (key, value) VALUES ('schema_version', ?)",
                (str(RUNTIME_DB_SCHEMA_VERSION),),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self._conn.close()

    def get(self, effect_key: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM runtime_effects WHERE effect_key = ?", (effect_key,)
        ).fetchone()
        return dict(row) if row is not None else None

    def save_result(
        self,
        *,
        mailbox: Mailbox,
        claim: Claim,
        effect_key: str,
        content_sha256: str,
        result_json: str,
        reply_to: str | None,
        reply_message_id: str | None,
        reply_body: str | None,
    ) -> None:
        """Commit a computed result only while its mailbox claim is live.

        Uses the L1 ``Mailbox.fenced_transaction(claim)`` seam: the claim
        owner/fence/revision/lease check and the runtime_effects write run in
        the same ``BEGIN IMMEDIATE`` transaction, without L3 reading mailbox
        tables directly. Replaying a crash after a valid commit keeps the
        stored result and reply payload; only owner/fence/revision change.
        """
        with mailbox.fenced_transaction(claim) as conn:
            now = self._clock()
            existing = conn.execute(
                "SELECT content_sha256, result_json, state FROM runtime_effects "
                "WHERE effect_key = ?",
                (effect_key,),
            ).fetchone()
            if existing is not None and existing["state"] != "stale":
                if (
                    existing["content_sha256"] != content_sha256
                    or existing["result_json"] != result_json
                ):
                    raise WorkerError(
                        f"effect {effect_key!r} already exists with different bytes"
                    )
                conn.execute(
                    "UPDATE runtime_effects SET owner = ?, fence = ?, revision = ?, "
                    "state = 'computed', updated_at_ms = ? WHERE effect_key = ?",
                    (claim.owner, claim.fence, claim.revision, now, effect_key),
                )
            elif existing is not None:
                conn.execute(
                    "UPDATE runtime_effects SET content_sha256 = ?, owner = ?, "
                    "fence = ?, revision = ?, result_json = ?, reply_to = ?, "
                    "reply_message_id = ?, reply_body = ?, state = 'computed', "
                    "updated_at_ms = ? WHERE effect_key = ?",
                    (
                        content_sha256,
                        claim.owner,
                        claim.fence,
                        claim.revision,
                        result_json,
                        reply_to,
                        reply_message_id,
                        reply_body,
                        now,
                        effect_key,
                    ),
                )
            else:
                conn.execute(
                    "INSERT INTO runtime_effects ("
                    "effect_key, message_id, content_sha256, owner, fence, revision, "
                    "result_json, reply_to, reply_message_id, reply_body, state, "
                    "created_at_ms, updated_at_ms"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'computed', ?, ?)",
                    (
                        effect_key,
                        claim.message_id,
                        content_sha256,
                        claim.owner,
                        claim.fence,
                        claim.revision,
                        result_json,
                        reply_to,
                        reply_message_id,
                        reply_body,
                        now,
                        now,
                    ),
                )

    def set_state(self, effect_key: str, state: str) -> None:
        now = self._clock()
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "UPDATE runtime_effects SET state = ?, updated_at_ms = ? "
                "WHERE effect_key = ?",
                (state, now, effect_key),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def pending(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM runtime_effects WHERE state IN ('computed', 'acked') "
            "ORDER BY rowid"
        ).fetchall()
        return [dict(row) for row in rows]


@dataclass(frozen=True, slots=True)
class _ValidatedOutput:
    reply_to: str | None
    reply_template: Envelope | None
    reply_message_id: str | None
    revises: str | None
    retracts: bool


class AgentWorker:
    """One agent identity polling the durable mailbox.

    ``owner`` must be unique per live process/instance (see P0 review L-1);
    the constructor generates a random suffix.
    """

    def __init__(
        self,
        agent_id: str,
        mailbox: Mailbox,
        adapter: RuntimeAdapter,
        *,
        db_path: str | Path | None = None,
        cas: LocalCas | None = None,
        clock: Callable[[], int] | None = None,
        lease_ms: int = DEFAULT_LEASE_MS,
        max_hop: int = 4,
        budget: WakeBudget | None = None,
        breaker: CircuitBreaker | None = None,
        busy_timeout_ms: int = 10_000,
    ) -> None:
        if not isinstance(agent_id, str) or not agent_id:
            raise ValueError("agent_id must be non-empty")
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        validate_lease_for_adapter(lease_ms, adapter)
        if max_hop < 1 or max_hop > MAX_HOP:
            raise ValueError(f"max_hop must be in [1, {MAX_HOP}]")
        self.agent_id = agent_id
        self.owner = f"{agent_id}-{uuid.uuid4().hex[:16]}"
        self._mailbox = mailbox
        self._adapter = adapter
        self._cas = cas
        self._clock = clock or _default_clock_ms
        self._lease_ms = lease_ms
        self._max_hop = max_hop
        if breaker is None:
            breaker = CircuitBreaker(
                budget=budget or WakeBudget(), clock=self._clock
            )
        self.breaker = breaker
        self._policy = SafePointPolicy(adapter.capabilities())
        if db_path is None:
            raw = getattr(mailbox, "_path", None)
            if not isinstance(raw, str) or not raw:
                raise ValueError("db_path is required for this mailbox")
            db_path = raw
        if str(db_path) == ":memory:":
            raise ValueError("AgentWorker requires a file-backed database")
        self._journal = _EffectJournal(
            db_path, clock=self._clock, busy_timeout_ms=busy_timeout_ms
        )
        self._wake_hint = False
        # Plain attribute, not an Event: a signal handler may run while the
        # interrupted thread holds a lock, and Event.set() would take one.
        self._stop_requested = False

    def close(self) -> None:
        self._journal.close()

    def __enter__(self) -> AgentWorker:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- hints and outbound helpers --------------------------------------

    def wake_hint(self) -> None:
        """Record a wake hint.  Delivery still requires a durable mailbox row."""
        self._wake_hint = True

    # -- graceful exit -----------------------------------------------------

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested

    def request_stop(self) -> None:
        """Ask the worker to stop; safe to call from a signal handler.

        Cooperative: nothing is interrupted. ``poll_once`` claims nothing new
        once stop is requested. A claim taken but not yet handed to the adapter
        is released through the fenced ``Mailbox.release``. Once the adapter has
        been invoked the turn is finished normally (journal, ACK, reply),
        because an external effect may already exist. A crash or SIGKILL is
        covered only by lease expiry. Stop is permanent for this instance:
        it is never cleared, so build a new worker to resume.
        """
        self._stop_requested = True

    def serve(
        self,
        *,
        poll_interval_s: float = 0.05,
        install_signal_handlers: bool = False,
    ) -> None:
        """Poll until :meth:`request_stop`; optionally stop on SIGTERM/SIGINT.

        Signal handlers can be installed only from the main thread. The
        previous handlers are restored on return. The loop returns after the
        in-flight ``poll_once`` finishes, so no claim is held on return except
        one deliberately left to lease expiry (see :meth:`request_stop`). A
        second signal restores the previous handlers and re-raises the signal.
        """
        if poll_interval_s <= 0:
            raise ValueError("poll_interval_s must be positive")
        previous: dict[int, Any] = {}

        def _restore() -> None:
            for signum, handler in previous.items():
                # signal.signal() returns None for a handler installed from C.
                signal.signal(signum, signal.SIG_DFL if handler is None else handler)

        def _handler(signum: int, frame: Any) -> None:
            _ = frame
            if self._stop_requested:
                # Second signal: give up the graceful path and let the previous
                # disposition (default: terminate; SIGINT: KeyboardInterrupt) act.
                _restore()
                signal.raise_signal(signum)
                return
            self._stop_requested = True

        try:
            if install_signal_handlers:
                if threading.current_thread() is not threading.main_thread():
                    raise ValueError("signal handlers require the main thread")
                for signum in (signal.SIGTERM, signal.SIGINT):
                    previous[signum] = signal.signal(signum, _handler)
            while not self._stop_requested:
                if self.poll_once().message_id is None and not self._stop_requested:
                    # Nothing handled (idle, deferred, budget or breaker): back off.
                    time.sleep(poll_interval_s)
        finally:
            _restore()

    def send(
        self,
        recipient: str,
        text: str,
        *,
        message_id: str | None = None,
        artifact: ArtifactRef | None = None,
        hop: int | None = None,
        revises: str | None = None,
        retracts: bool = False,
    ) -> Message:
        """Enqueue one typed envelope from this agent.

        A ``revises`` target must exist, belong to this sender, and not form a
        cycle.  Retractions require a non-empty text (RFC #584 convention).
        """
        if not isinstance(recipient, str) or not recipient:
            raise WorkerError("recipient must be non-empty")
        if message_id is None:
            message_id = uuid.uuid4().hex
        if revises is not None:
            target = self._mailbox.get(revises)
            if target is None:
                raise NotFound(revises)
            if target.sender != self.agent_id:
                raise WorkerError("revises target must have the same sender")
            self._reject_cycle(message_id=message_id, revises=revises)
            target_env = self._try_envelope(target.body)
            if hop is None and target_env is not None:
                hop = target_env.next_hop()
        if hop is None:
            hop = 0
        envelope = Envelope(
            text=text,
            artifact=artifact,
            hop=hop,
            revises=revises,
            retracts=retracts,
        )
        return self._mailbox.enqueue(
            recipient,
            envelope.to_body(),
            sender=self.agent_id,
            message_id=message_id,
        )

    def _reject_cycle(self, *, message_id: str, revises: str) -> None:
        seen = {message_id, revises}
        current_id = revises
        for _ in range(64):
            row = self._mailbox.get(current_id)
            if row is None:
                return
            env = self._try_envelope(row.body)
            if env is None or env.revises is None:
                return
            if env.revises in seen:
                raise WorkerError("revises chain contains a cycle")
            seen.add(env.revises)
            current_id = env.revises
        raise WorkerError("revises chain is too long")

    @staticmethod
    def _try_envelope(body: str) -> Envelope | None:
        try:
            return Envelope.from_body(body)
        except EnvelopeError:
            return None

    # -- crash / test seam -----------------------------------------------

    def _on_stage(self, stage: str, **info: Any) -> None:
        """No-op observable stage hook; tests override it to simulate crashes."""
        _ = (stage, info)

    # -- reply recovery ---------------------------------------------------

    def flush_pending_effects(self) -> int:
        """Deliver replies for effects whose ACK committed before a crash.

        When several agent workers share one runtime journal database, each
        worker may only reconcile effects for mailbox messages addressed to its
        own ``agent_id``; otherwise another worker could enqueue the reply with
        the wrong sender identity.
        """
        delivered = 0
        for effect in self._journal.pending():
            row = self._mailbox.get(str(effect["message_id"]))
            if row is not None and row.recipient != self.agent_id:
                continue
            if self._reconcile_effect(effect):
                delivered += 1
        return delivered

    def _reconcile_effect(self, effect: dict[str, Any]) -> bool:
        effect_key = str(effect["effect_key"])
        row = self._mailbox.get(str(effect["message_id"]))
        if row is None:
            self._journal.set_state(effect_key, "stale")
            return False
        body_hash = _sha256_text(row.body)
        if (
            row.status == "pending"
            and body_hash != effect["content_sha256"]
        ):
            self._journal.set_state(effect_key, "stale")
            return False
        if row.status in ("dead",):
            self._journal.set_state(effect_key, "stale")
            return False
        if row.status == "acked":
            if (
                row.fence != effect["fence"]
                or row.claim_owner != effect["owner"]
            ):
                self._journal.set_state(effect_key, "stale")
                return False
            if effect["state"] == "done":
                return False
            self._deliver_reply(effect)
            self._journal.set_state(effect_key, "done")
            return True
        return False

    def _deliver_reply(self, effect: dict[str, Any]) -> None:
        reply_to = effect["reply_to"]
        reply_message_id = effect["reply_message_id"]
        reply_body = effect["reply_body"]
        if not reply_to or not reply_message_id or reply_body is None:
            return
        self._mailbox.enqueue(
            str(reply_to),
            str(reply_body),
            sender=self.agent_id,
            message_id=str(reply_message_id),
        )

    # -- poll / claim / execute / ack ------------------------------------

    def poll_once(self) -> RunResult:
        """Flush pending replies, then process at most one mailbox message."""
        self.flush_pending_effects()
        woke = self._wake_hint
        self._wake_hint = False
        if self._stop_requested:
            return RunResult(status="stopping", woke_hint=woke)
        # Recover expired claims before peeking so a crashed worker's row is
        # visible as pending again; claim() repeats this atomically.
        self._mailbox.recover_expired(recipient=self.agent_id)
        pending = self._mailbox.list_messages(
            recipient=self.agent_id, status="pending"
        )
        if not pending:
            return RunResult(status="idle", woke_hint=woke)
        self._policy = SafePointPolicy(self._adapter.capabilities())
        safe_point = self._policy.resolve(self._adapter.safe_point())
        if safe_point is None:
            return RunResult(status="deferred_safe_point", woke_hint=woke)
        if not self.breaker.acquire():
            status = (
                "breaker_half_open_busy"
                if self.breaker.state is BreakerState.HALF_OPEN
                else "budget_exhausted"
            )
            return RunResult(status=status, woke_hint=woke)
        try:
            claim = self._mailbox.claim(
                self.agent_id, self.owner, lease_ms=self._lease_ms
            )
            if claim is None:
                self.breaker.report(True)
                return RunResult(status="idle", woke_hint=woke)
            self._on_stage("claimed", claim=claim)
            result = self._process_claim(claim, safe_point, woke=woke)
        except BaseException:
            # Every admitted breaker trial must report exactly once; otherwise
            # a half-open trial stays in flight forever.
            self.breaker.report(False)
            raise
        self.breaker.report(result.status not in _BREAKER_FAILURE_STATUSES)
        return result

    def _validate_turn_output(
        self,
        turn: object,
        envelope: Envelope,
        claim: Claim,
        effect_key: str,
    ) -> _ValidatedOutput:
        if not isinstance(turn, TurnResult):
            raise AdapterOutputError(
                f"adapter returned {type(turn).__name__}, not TurnResult"
            )
        text = turn.text
        if not isinstance(text, str):
            raise AdapterOutputError("'text' must be a string")
        if len(text) > MAX_TEXT_CHARS:
            raise AdapterOutputError(
                f"'text' exceeds {MAX_TEXT_CHARS} characters"
            )
        reply_to = turn.reply_to
        if reply_to is not None and (
            not isinstance(reply_to, str) or not reply_to
        ):
            raise AdapterOutputError("'reply_to' must be a non-empty string or None")
        revises = turn.revises
        if revises is not None and not isinstance(revises, str):
            raise AdapterOutputError("'revises' must be a string or None")
        if not isinstance(turn.retracts, bool):
            raise AdapterOutputError("'retracts' must be a boolean")
        artifact = turn.artifact
        if artifact is not None and not isinstance(artifact, ArtifactPayload):
            raise AdapterOutputError("'artifact' must be an ArtifactPayload or None")
        if artifact is not None and self._cas is None:
            raise AdapterOutputError("adapter returned an artifact without a LocalCas")
        template: Envelope | None = None
        reply_message_id: str | None = None
        if reply_to:
            if envelope.hop + 1 >= MAX_HOP:
                reply_to = None
            else:
                try:
                    template = Envelope(
                        text=text,
                        artifact=None,
                        hop=envelope.hop + 1,
                        revises=revises if revises is not None else claim.message_id,
                        retracts=turn.retracts,
                    )
                except EnvelopeError as exc:
                    raise AdapterOutputError(str(exc)) from exc
                digest = hashlib.sha256(
                    f"{claim.message_id}:{effect_key}:{reply_to}".encode("utf-8")
                ).hexdigest()[:24]
                reply_message_id = f"reply-{digest}"
        return _ValidatedOutput(
            reply_to=reply_to,
            reply_template=template,
            reply_message_id=reply_message_id,
            revises=revises,
            retracts=turn.retracts,
        )

    def _process_claim(
        self, claim: Claim, safe_point: Any, *, woke: bool
    ) -> RunResult:
        try:
            envelope = Envelope.from_body(claim.body)
        except EnvelopeError as exc:
            self._ack_error(claim, "invalid_envelope", str(exc))
            return RunResult(
                status="invalid_envelope",
                message_id=claim.message_id,
                fence=claim.fence,
                revision=claim.revision,
                woke_hint=woke,
                detail=str(exc),
            )
        if envelope.hop >= self._max_hop:
            self._ack_error(claim, "hop_limit", f"hop {envelope.hop}")
            return RunResult(
                status="hop_limit",
                message_id=claim.message_id,
                fence=claim.fence,
                revision=claim.revision,
                woke_hint=woke,
            )
        content_sha256 = _sha256_text(claim.body)
        effect_key = f"{claim.message_id}:{content_sha256}"
        existing = self._journal.get(effect_key)
        if existing is not None and existing["state"] == "stale":
            existing = None
        reused = existing is not None
        validated: _ValidatedOutput | None = None
        turn: TurnResult | None = None
        if not reused:
            if self._stop_requested:
                # Last point before any adapter work: no external effect can
                # exist for this claim. (A journal row in state ``stale`` may
                # exist for an older body; it is left untouched.)
                return self._release_on_stop(claim, woke=woke)
            artifact_content: bytes | None = None
            if envelope.artifact is not None:
                if self._cas is None:
                    self._ack_error(
                        claim, "artifact_error", "no local CAS configured"
                    )
                    return RunResult(
                        status="artifact_error",
                        message_id=claim.message_id,
                        fence=claim.fence,
                        revision=claim.revision,
                        woke_hint=woke,
                        detail="no local CAS configured",
                    )
                try:
                    artifact_content = self._cas.resolve(
                        envelope.artifact, self.agent_id
                    )
                except ArtifactError as exc:
                    self._ack_error(claim, "artifact_error", str(exc))
                    return RunResult(
                        status="artifact_error",
                        message_id=claim.message_id,
                        fence=claim.fence,
                        revision=claim.revision,
                        woke_hint=woke,
                        detail=str(exc),
                    )
            request = TurnRequest(
                message_id=claim.message_id,
                sender=claim.sender,
                recipient=claim.recipient,
                text=envelope.text,
                artifact=envelope.artifact,
                artifact_content=artifact_content,
                hop=envelope.hop,
                revises=envelope.revises,
                retracts=envelope.retracts,
                fence=claim.fence,
                revision=claim.revision,
            )
            self._on_stage("before_invoke", claim=claim, request=request)
            try:
                turn = self._adapter.invoke(request, safe_point)
            except Exception as exc:
                return RunResult(
                    status="runtime_error",
                    message_id=claim.message_id,
                    fence=claim.fence,
                    revision=claim.revision,
                    woke_hint=woke,
                    detail=str(exc),
                )
            self._on_stage("after_invoke", claim=claim, result=turn)
            try:
                validated = self._validate_turn_output(
                    turn, envelope, claim, effect_key
                )
            except AdapterOutputError as exc:
                self._ack_error(claim, "invalid_output", str(exc))
                return RunResult(
                    status="invalid_output",
                    message_id=claim.message_id,
                    fence=claim.fence,
                    revision=claim.revision,
                    woke_hint=woke,
                    detail=str(exc),
                )
        try:
            claim = self._mailbox.renew(claim, lease_ms=self._lease_ms)
        except (StaleFence, RevisionConflict, InvalidTransition, NotFound) as exc:
            return RunResult(
                status="stale",
                message_id=claim.message_id,
                fence=claim.fence,
                revision=claim.revision,
                woke_hint=woke,
                detail=str(exc),
            )
        if not reused:
            assert validated is not None and turn is not None
            ref: ArtifactRef | None = None
            if turn.artifact is not None:
                assert self._cas is not None
                readers = sorted(
                    {
                        reader
                        for reader in (validated.reply_to, claim.sender)
                        if reader and reader != self.agent_id
                    }
                )
                try:
                    ref = self._cas.publish(
                        turn.artifact.content,
                        media_type=turn.artifact.media_type,
                        producer=self.agent_id,
                        task=claim.message_id,
                        base_revision=str(claim.revision),
                        readers=readers,
                    )
                except ArtifactContractError as exc:
                    self._ack_error(claim, "invalid_output", str(exc))
                    return RunResult(
                        status="invalid_output",
                        message_id=claim.message_id,
                        fence=claim.fence,
                        revision=claim.revision,
                        woke_hint=woke,
                        detail=str(exc),
                    )
            reply_body: str | None = None
            if validated.reply_template is not None:
                try:
                    reply_body = replace(
                        validated.reply_template, artifact=ref
                    ).to_body()
                except EnvelopeError as exc:
                    self._ack_error(claim, "invalid_output", str(exc))
                    return RunResult(
                        status="invalid_output",
                        message_id=claim.message_id,
                        fence=claim.fence,
                        revision=claim.revision,
                        woke_hint=woke,
                        detail=str(exc),
                    )
            effect_payload = {
                "text": turn.text,
                "artifact": ref.to_dict() if ref is not None else None,
                "reply_to": validated.reply_to,
                "revises": validated.revises,
                "retracts": validated.retracts,
            }
            result_json = json.dumps(
                effect_payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )
            reply_to = validated.reply_to
            reply_message_id = validated.reply_message_id
            try:
                self._journal.save_result(
                    mailbox=self._mailbox,
                    claim=claim,
                    effect_key=effect_key,
                    content_sha256=content_sha256,
                    result_json=result_json,
                    reply_to=reply_to,
                    reply_message_id=reply_message_id,
                    reply_body=reply_body,
                )
            except (StaleFence, RevisionConflict, InvalidTransition, NotFound) as exc:
                return RunResult(
                    status="stale",
                    message_id=claim.message_id,
                    fence=claim.fence,
                    revision=claim.revision,
                    woke_hint=woke,
                    detail=str(exc),
                )
            effect_row_reply_body = reply_body
        else:
            assert existing is not None
            result_json = existing["result_json"]
            reply_to = existing["reply_to"]
            reply_message_id = existing["reply_message_id"]
            effect_row_reply_body = existing["reply_body"]
            try:
                self._journal.save_result(
                    mailbox=self._mailbox,
                    claim=claim,
                    effect_key=effect_key,
                    content_sha256=content_sha256,
                    result_json=result_json,
                    reply_to=reply_to,
                    reply_message_id=reply_message_id,
                    reply_body=effect_row_reply_body,
                )
            except (StaleFence, RevisionConflict, InvalidTransition, NotFound) as exc:
                return RunResult(
                    status="stale",
                    message_id=claim.message_id,
                    fence=claim.fence,
                    revision=claim.revision,
                    woke_hint=woke,
                    detail=str(exc),
                )
        self._on_stage("after_effect_commit", effect_key=effect_key, claim=claim)
        try:
            self._mailbox.ack(claim, result=result_json)
        except (StaleFence, RevisionConflict, InvalidTransition, NotFound) as exc:
            return RunResult(
                status="stale",
                message_id=claim.message_id,
                fence=claim.fence,
                revision=claim.revision,
                woke_hint=woke,
                detail=str(exc),
            )
        self._on_stage("after_ack", effect_key=effect_key, claim=claim)
        self._journal.set_state(effect_key, "acked")
        effect_row = self._journal.get(effect_key)
        assert effect_row is not None
        self._deliver_reply(effect_row)
        self._on_stage("after_reply", effect_key=effect_key, claim=claim)
        self._journal.set_state(effect_key, "done")
        return RunResult(
            status="acked",
            message_id=claim.message_id,
            fence=claim.fence,
            revision=claim.revision,
            reply_to=reply_to,
            reply_message_id=reply_message_id,
            reused_effect=reused,
            woke_hint=woke,
        )

    def _release_on_stop(self, claim: Claim, *, woke: bool) -> RunResult:
        """Fenced release of this worker's own live claim; never raises on races.

        ``Mailbox.release`` requires the exact owner, fence, revision and an
        unexpired lease, and advances fence and revision. A committed ACK, an
        expiry reclaim or an earlier release makes it fail, which is reported
        as ``release_stale`` and changes nothing.
        """
        try:
            self._mailbox.release(claim)
        except (StaleFence, RevisionConflict, InvalidTransition, NotFound) as exc:
            return RunResult(
                status="release_stale",
                message_id=claim.message_id,
                fence=claim.fence,
                revision=claim.revision,
                woke_hint=woke,
                detail=str(exc),
            )
        return RunResult(
            status="released",
            message_id=claim.message_id,
            fence=claim.fence,
            revision=claim.revision,
            woke_hint=woke,
        )

    def _ack_error(self, claim: Claim, code: str, detail: str) -> None:
        result = json.dumps(
            {"error": code, "detail": detail},
            sort_keys=True,
            separators=(",", ":"),
        )
        try:
            self._mailbox.ack(claim, result=result)
        except (StaleFence, RevisionConflict, InvalidTransition):
            pass


__all__ = [
    "RUNTIME_DB_SCHEMA_VERSION",
    "AdapterOutputError",
    "AgentWorker",
    "RunResult",
    "RuntimeSchemaError",
    "RuntimeSchemaMismatch",
    "RuntimeSchemaVersionError",
    "WorkerError",
]
