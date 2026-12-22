"""Replay, dead-letter, and contention fencing parity: SQLite reference + PostgreSQL."""

from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path

import pytest

from research.backend_contract.contract_core import (
    ContractConflict,
    ContractInvalid,
    ContractStale,
    LeaseClaim,
    OutgoingMessage,
)
from research.backend_contract.sqlite_backend import SqliteReferenceBackend

try:
    from research.backend_contract.pg_backend import PgBackend
except Exception:  # pragma: no cover - optional dependency
    PgBackend = None  # type: ignore[assignment]


def _uid(prefix: str) -> str:
    return f"rep-{prefix}-" + uuid.uuid4().hex[:12]


# Initial operations must complete well inside the lease even on a slow CI
# PostgreSQL round-trip; expiry is then waited out explicitly. This keeps the
# pre-expiry and post-expiry contract assertions distinct and deterministic.
_PRE_EXPIRY_LEASE_MS = 2000


def _sleep_past_lease(lease_ms: int) -> None:
    time.sleep(lease_ms / 1000.0 + 0.25)


@pytest.fixture(params=["sqlite", "postgres"])
def make_backend(request, tmp_path: Path):
    created = []
    if request.param == "postgres":
        dsn = os.environ.get("MANSIO_PG_DSN", "")
        if not dsn or PgBackend is None:
            pytest.skip("MANSIO_PG_DSN unset or psycopg unavailable")

        def make() -> PgBackend:
            backend = PgBackend(dsn)
            created.append(backend)
            return backend

    else:
        db_path = str(tmp_path / "replay_fencing.sqlite")

        def make() -> SqliteReferenceBackend:
            backend = SqliteReferenceBackend(db_path)
            created.append(backend)
            return backend

    try:
        yield make
    finally:
        for backend in created:
            try:
                backend.close()
            except Exception:  # noqa: BLE001
                pass


def _ph(backend) -> str:
    return "%s" if hasattr(backend, "conn") else "?"


def _setup_sql(backend, sql: str) -> None:
    if hasattr(backend, "conn"):
        with backend.conn.transaction():
            backend.conn.execute(sql)
    else:
        backend.mb._conn.execute(sql)
        backend.mb._conn.commit()


def _query(backend, sql: str, params: tuple = ()) -> list[tuple]:
    if hasattr(backend, "conn"):
        with backend.conn.transaction():
            return [tuple(row) for row in backend.conn.execute(sql, params).fetchall()]
    return [tuple(row) for row in backend.mb._conn.execute(sql, params).fetchall()]


def test_ack_replay_after_lease_expiry(make_backend) -> None:
    b1 = make_backend()
    b2 = make_backend()
    recipient, trigger, succ = _uid("rec"), _uid("trig"), _uid("succ")
    b1.enqueue(trigger, recipient, "trigger", sender="s")
    claim = b1.claim(recipient, "w1", lease_ms=_PRE_EXPIRY_LEASE_MS)
    assert claim is not None
    draft = OutgoingMessage(
        recipient=recipient, body="next", message_id=succ, sender="dispatcher"
    )
    b1.ack_with_messages(claim, result="stored", next_messages=[draft])
    _sleep_past_lease(_PRE_EXPIRY_LEASE_MS)

    # Replay after lease expiry is still idempotent and does not change result.
    b2.ack_with_messages(claim, result="changed", next_messages=[draft])
    row = b2.get(trigger)
    assert row is not None
    assert (
        row["status"],
        row["result"],
        row["revision"],
        row["fence"],
        row["attempt"],
    ) == ("acked", "stored", 3, 1, 1)
    b2.ack(claim, result="also-changed")
    assert b2.get(trigger)["result"] == "stored"
    succ_row = b2.get(succ)
    assert succ_row is not None and succ_row["status"] == "pending"

    conflicting = OutgoingMessage(
        recipient=recipient, body="different", message_id=succ, sender="dispatcher"
    )
    with pytest.raises(ContractConflict):
        b2.ack_with_messages(claim, result="stored", next_messages=[conflicting])
    missing_id = _uid("missing")
    missing = OutgoingMessage(recipient=recipient, body="missing", message_id=missing_id)
    with pytest.raises(ContractInvalid):
        b2.ack_with_messages(claim, result="stored", next_messages=[missing])
    assert b2.get(missing_id) is None
    assert b2.get(succ)["body"] == "next"

    with pytest.raises(ContractInvalid):
        b2.release(claim)
    with pytest.raises(ContractInvalid):
        b2.renew(claim, lease_ms=1000)
    assert b2.get(trigger)["status"] == "acked"

    # Plain ACK replay after expiry also remains idempotent.
    rec2, trigger2 = _uid("rec2"), _uid("trig2")
    b1.enqueue(trigger2, rec2, "plain", sender="s")
    claim2 = b1.claim(rec2, "w2", lease_ms=_PRE_EXPIRY_LEASE_MS)
    assert claim2 is not None
    b1.ack(claim2, result="plain-result")
    _sleep_past_lease(_PRE_EXPIRY_LEASE_MS)
    b2.ack(claim2, result="changed")
    row2 = b2.get(trigger2)
    assert row2 is not None
    assert (row2["status"], row2["result"], row2["revision"]) == (
        "acked",
        "plain-result",
        3,
    )
    with pytest.raises(ContractInvalid):
        b2.release(claim2)
    with pytest.raises(ContractInvalid):
        b2.renew(claim2, lease_ms=1000)


def test_claim_specific_dead_after_max_attempts(make_backend) -> None:
    b1 = make_backend()
    b2 = make_backend()
    recipient, msg = _uid("dead-rec"), _uid("dead-msg")
    b1.enqueue(msg, recipient, "payload", sender="s")
    assert b1.claim_specific(_uid("missing"), recipient, "w", lease_ms=100) is None
    for attempt in range(1, 4):
        claim = b1.claim_specific(msg, recipient, f"w{attempt}", lease_ms=80)
        assert claim is not None
        assert claim.attempt == attempt
        time.sleep(0.15)
    assert b1.claim_specific(msg, recipient, "w4", lease_ms=100) is None
    row = b2.get(msg)
    assert row is not None
    assert (
        row["status"],
        row["fence"],
        row["attempt"],
        row["revision"],
        row["claim_owner"],
        row["lease_until_ms"],
    ) == ("dead", 3, 3, 7, None, None)
    # Rejected wrong-recipient claim never mutates the dead row.
    assert b2.claim_specific(msg, _uid("other"), "w5", lease_ms=100) is None
    assert b2.get(msg)["status"] == "dead"


def test_renew_vs_ack_with_messages_race_has_one_winner(make_backend) -> None:
    setup = make_backend()
    for iteration in range(3):
        recipient = _uid(f"race-rec-{iteration}")
        trigger, succ = _uid("race-trig"), _uid("race-succ")
        setup.enqueue(trigger, recipient, "trigger", sender="s")
        claim = setup.claim(recipient, "race-owner", lease_ms=3000)
        assert claim is not None
        barrier = threading.Barrier(2)
        outcomes: list[tuple[str, bool, str | None, object]] = []
        errors: list[str] = []
        lock = threading.Lock()

        def run(op: str) -> None:
            try:
                backend = make_backend()
                barrier.wait(timeout=10)
                if op == "renew":
                    try:
                        renewed = backend.renew(claim, lease_ms=5000)
                        outcome = (op, True, None, renewed)
                    except ContractStale:
                        outcome = (op, False, "ContractStale", None)
                    except ContractInvalid:
                        outcome = (op, False, "ContractInvalid", None)
                else:
                    try:
                        backend.ack_with_messages(
                            claim,
                            result=f"race-result-{iteration}",
                            next_messages=[
                                OutgoingMessage(
                                    recipient=recipient,
                                    body="successor",
                                    message_id=succ,
                                )
                            ],
                        )
                        outcome = (op, True, None, None)
                    except ContractStale:
                        outcome = (op, False, "ContractStale", None)
                    except ContractInvalid:
                        outcome = (op, False, "ContractInvalid", None)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(f"{op}: {type(exc).__name__}: {exc}")
                return
            with lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=run, args=(op,)) for op in ("renew", "ack")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert not errors, errors
        assert len(outcomes) == 2, outcomes
        winners = [item for item in outcomes if item[1]]
        losers = {item[0]: item[2] for item in outcomes if not item[1]}
        assert len(winners) == 1, outcomes
        winner_op = winners[0][0]
        row = setup.get(trigger)
        assert row is not None
        if winner_op == "renew":
            assert losers == {"ack": "ContractStale"}, outcomes
            renewed = winners[0][3]
            assert isinstance(renewed, LeaseClaim)
            assert (
                row["status"],
                row["fence"],
                row["attempt"],
                row["revision"],
                row["claim_owner"],
                row["lease_until_ms"],
            ) == (
                "claimed",
                1,
                1,
                3,
                "race-owner",
                renewed.lease_until_ms,
            )
            assert setup.get(succ) is None
            with pytest.raises(ContractStale):
                setup.ack_with_messages(
                    claim,
                    result="stale",
                    next_messages=[
                        OutgoingMessage(
                            recipient=recipient, body="successor", message_id=succ
                        )
                    ],
                )
            recovered = LeaseClaim(
                message_id=claim.message_id,
                recipient=recipient,
                owner=row["claim_owner"],
                fence=row["fence"],
                revision=row["revision"],
                attempt=row["attempt"],
                lease_until_ms=row["lease_until_ms"],
                raw=None,
            )
            setup.ack_with_messages(
                recovered,
                result=f"race-result-{iteration}",
                next_messages=[
                    OutgoingMessage(
                        recipient=recipient, body="successor", message_id=succ
                    )
                ],
            )
            final = setup.get(trigger)
            assert final is not None
            assert (final["status"], final["revision"], final["fence"]) == (
                "acked",
                4,
                1,
            )
            assert setup.status(succ) == "pending"
        else:
            assert losers == {"renew": "ContractInvalid"}, outcomes
            assert (
                row["status"],
                row["result"],
                row["fence"],
                row["attempt"],
                row["revision"],
            ) == ("acked", f"race-result-{iteration}", 1, 1, 3)
            succ_row = setup.get(succ)
            assert succ_row is not None and succ_row["status"] == "pending"


def test_fenced_transaction_replay_idempotence_and_conflict(make_backend) -> None:
    b1 = make_backend()
    b2 = make_backend()
    table = f"replay_journal_{uuid.uuid4().hex[:10]}"
    _setup_sql(b1, f"CREATE TABLE {table} (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    recipient, trigger, succ = _uid("ft-rec"), _uid("ft-trig"), _uid("ft-succ")
    b1.enqueue(trigger, recipient, "trigger", sender="s")
    claim = b1.claim(recipient, "ft-owner", lease_ms=3000)
    assert claim is not None
    key = _uid("key")
    ph = _ph(b1)
    insert_sql = f"INSERT INTO {table} (key, value) VALUES ({ph}, {ph})"
    upsert_sql = insert_sql + " ON CONFLICT (key) DO NOTHING"

    with b1.fenced_transaction(claim) as conn:
        conn.execute(insert_sql, (key, "v1"))
    assert _query(b2, f"SELECT key, value FROM {table} WHERE key = {ph}", (key,)) == [
        (key, "v1")
    ]

    # Application-idempotent replay remains one row.
    with b1.fenced_transaction(claim) as conn:
        conn.execute(upsert_sql, (key, "v1"))
    assert _query(b2, f"SELECT key, value FROM {table} WHERE key = {ph}", (key,)) == [
        (key, "v1")
    ]

    # Plain duplicate-key replay fails and rolls back without overwriting.
    with pytest.raises(Exception) as excinfo:
        with b1.fenced_transaction(claim) as conn:
            conn.execute(insert_sql, (key, "v2"))
    assert excinfo.value.__class__.__name__ in {"IntegrityError", "UniqueViolation"}
    assert _query(b2, f"SELECT key, value FROM {table} WHERE key = {ph}", (key,)) == [
        (key, "v1")
    ]

    draft = OutgoingMessage(recipient=recipient, body="next", message_id=succ)
    b2.ack_with_messages(claim, result="replayed", next_messages=[draft])
    final = b1.get(trigger)
    assert final is not None
    assert (final["status"], final["result"], final["revision"]) == (
        "acked",
        "replayed",
        3,
    )
    assert b1.status(succ) == "pending"
