"""Additive L1 contract parity: atomic ack_with_messages, release, fenced transaction."""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

import pytest

from research.backend_contract.contract_core import (
    ContractConflict,
    ContractInvalid,
    ContractStale,
    OutgoingMessage,
)
from research.backend_contract.sqlite_backend import SqliteReferenceBackend

try:
    from research.backend_contract.pg_backend import PgBackend
except Exception:  # pragma: no cover - optional dependency
    PgBackend = None  # type: ignore[assignment]


def _uid(prefix: str) -> str:
    return f"add-{prefix}-" + uuid.uuid4().hex[:12]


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
        db_path = str(tmp_path / "additive.sqlite")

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


def _setup_sql(backend, sql: str) -> None:
    if hasattr(backend, "conn"):
        with backend.conn.transaction():
            backend.conn.execute(sql)
    else:
        with backend.mb._conn:
            backend.mb._conn.execute(sql)


def _query(backend, sql: str) -> list[tuple]:
    if hasattr(backend, "conn"):
        with backend.conn.transaction():
            return [tuple(row) for row in backend.conn.execute(sql).fetchall()]
    return [tuple(row) for row in backend.mb._conn.execute(sql).fetchall()]


def test_ack_with_messages_atomic_and_replay(make_backend) -> None:
    b = make_backend()
    trigger, succ, recipient = _uid("trig"), _uid("succ"), _uid("work")
    b.enqueue(trigger, recipient, "trigger")
    claim = b.claim(recipient, "w1", lease_ms=2000)
    assert claim is not None
    draft = OutgoingMessage(
        recipient=recipient,
        body="successor",
        message_id=succ,
        sender="dispatcher",
    )
    b.ack_with_messages(claim, result="done", next_messages=[draft])
    row = b.get(trigger)
    assert row is not None
    assert (row["status"], row["result"], row["revision"]) == ("acked", "done", 3)
    successor = b.get(succ)
    assert successor is not None
    assert (
        successor["recipient"],
        successor["status"],
        successor["fence"],
        successor["attempt"],
    ) == (recipient, "pending", 0, 0)

    # Same committed ACK/successor replay is idempotent.
    b.ack_with_messages(claim, result="done", next_messages=[draft])
    assert b.get(trigger)["result"] == "done"
    assert b.get(succ)["status"] == "pending"

    # Conflicting and missing successor replays are rejected.
    conflicting = OutgoingMessage(
        recipient=recipient, body="different", message_id=succ, sender="dispatcher"
    )
    with pytest.raises(ContractConflict):
        b.ack_with_messages(claim, result="done", next_messages=[conflicting])
    missing = OutgoingMessage(
        recipient=recipient, body="missing", message_id=_uid("missing"), sender=""
    )
    with pytest.raises(ContractInvalid):
        b.ack_with_messages(claim, result="done", next_messages=[missing])


def test_ack_with_messages_conflict_rolls_back_entire_transaction(make_backend) -> None:
    b = make_backend()
    trigger, existing_id = _uid("trig"), _uid("existing")
    recipient = _uid("work")
    b.enqueue(trigger, recipient, "trigger")
    b.enqueue(existing_id, recipient, "existing")
    claim = b.claim(recipient, "w1", lease_ms=2000)
    assert claim is not None
    first = OutgoingMessage(recipient=recipient, body="ok", message_id=_uid("first"))
    conflicting = OutgoingMessage(
        recipient=recipient, body="different", message_id=existing_id
    )
    with pytest.raises(ContractConflict):
        b.ack_with_messages(claim, result="done", next_messages=[first, conflicting])
    row = b.get(trigger)
    assert row is not None and row["status"] == "claimed"
    assert row["result"] is None
    assert b.get(first.message_id) is None
    existing = b.get(existing_id)
    assert existing is not None and existing["status"] == "pending"


def test_ack_with_messages_stale_fence_inserts_no_successor(make_backend) -> None:
    b1 = make_backend()
    b2 = make_backend()
    trigger, succ, recipient = _uid("trig"), _uid("succ"), _uid("work")
    b1.enqueue(trigger, recipient, "trigger")
    claim = b1.claim(recipient, "same-agent", lease_ms=120)
    assert claim is not None
    draft = OutgoingMessage(recipient=recipient, body="next", message_id=succ)
    time.sleep(0.22)
    with pytest.raises(ContractStale):
        b1.ack_with_messages(claim, result="late", next_messages=[draft])
    assert b2.get(succ) is None
    assert b2.status(trigger) == "claimed"
    reclaim = b2.claim(recipient, "same-agent", lease_ms=2000)
    assert reclaim is not None and reclaim.fence > claim.fence
    with pytest.raises(ContractStale):
        b1.ack_with_messages(claim, result="stale", next_messages=[draft])
    assert b2.get(succ) is None
    b2.ack_with_messages(reclaim, result="live", next_messages=[draft])
    assert b2.status(trigger) == "acked"
    assert b2.status(succ) == "pending"


def test_release_fences_old_receipt_and_successor(make_backend) -> None:
    b1 = make_backend()
    b2 = make_backend()
    trigger, succ, recipient = _uid("trig"), _uid("succ"), _uid("work")
    b1.enqueue(trigger, recipient, "trigger")
    claim = b1.claim(recipient, "w1", lease_ms=2000)
    assert claim is not None
    b1.release(claim)
    row = b2.get(trigger)
    assert row is not None
    assert (row["status"], row["fence"], row["revision"]) == ("pending", 2, 3)
    draft = OutgoingMessage(recipient=recipient, body="next", message_id=succ)
    with pytest.raises(ContractStale):
        b1.ack_with_messages(claim, next_messages=[draft])
    with pytest.raises(ContractStale):
        b1.release(claim)
    assert b2.get(succ) is None
    second = b2.claim(recipient, "w2", lease_ms=2000)
    assert second is not None
    assert (second.owner, second.fence, second.attempt, second.revision) == (
        "w2",
        3,
        2,
        4,
    )
    b2.ack_with_messages(second, result="done", next_messages=[draft])
    assert b2.status(trigger) == "acked" and b2.status(succ) == "pending"


def test_fenced_transaction_commit_rollback_and_expiry_recheck(make_backend) -> None:
    b1 = make_backend()
    b2 = make_backend()
    token = uuid.uuid4().hex[:10]
    _setup_sql(b1, "CREATE TABLE IF NOT EXISTS caller_journal (value TEXT NOT NULL)")

    def journal(backend) -> list[tuple]:
        return _query(
            backend,
            "SELECT value FROM caller_journal "
            f"WHERE value LIKE '{token}-%' ORDER BY value",
        )

    trigger, recipient = _uid("ft"), _uid("work")
    b1.enqueue(trigger, recipient, "trigger")
    claim = b1.claim(recipient, "w1", lease_ms=1000)
    assert claim is not None
    with b1.fenced_transaction(claim) as conn:
        conn.execute(
            "INSERT INTO caller_journal (value) VALUES (%s)" if hasattr(b1, "conn") else
            "INSERT INTO caller_journal (value) VALUES (?)",
            (f"{token}-committed",),
        )
    assert journal(b2) == [(f"{token}-committed",)]
    assert b2.status(trigger) == "claimed"

    with pytest.raises(RuntimeError), b1.fenced_transaction(claim) as conn:
        conn.execute(
            "INSERT INTO caller_journal (value) VALUES (%s)" if hasattr(b1, "conn") else
            "INSERT INTO caller_journal (value) VALUES (?)",
            (f"{token}-rolled-back",),
        )
        raise RuntimeError("boom")
    assert journal(b2) == [(f"{token}-committed",)]

    with pytest.raises(ContractStale), b1.fenced_transaction(claim) as conn:
        conn.execute(
            "INSERT INTO caller_journal (value) VALUES (%s)" if hasattr(b1, "conn") else
            "INSERT INTO caller_journal (value) VALUES (?)",
            (f"{token}-late",),
        )
        time.sleep(1.25)
    assert journal(b2) == [(f"{token}-committed",)]

    reclaim = b2.claim(recipient, "w2", lease_ms=2000)
    assert reclaim is not None and reclaim.fence > claim.fence
    with pytest.raises(ContractStale):
        with b1.fenced_transaction(claim):
            pass
    with b2.fenced_transaction(reclaim) as conn:
        conn.execute(
            "INSERT INTO caller_journal (value) VALUES (%s)" if hasattr(b2, "conn") else
            "INSERT INTO caller_journal (value) VALUES (?)",
            (f"{token}-reclaimed-live",),
        )
    assert journal(b1) == [
        (f"{token}-committed",),
        (f"{token}-reclaimed-live",),
    ]
    b2.ack(reclaim, result="ok")
    assert b2.status(trigger) == "acked"


def test_outgoing_message_is_frozen_and_validated(make_backend) -> None:
    draft = OutgoingMessage(recipient="work", body="x", message_id="m2")
    assert draft.sender == ""
    with pytest.raises(Exception):
        draft.body = "changed"  # type: ignore[misc]
    b = make_backend()
    trigger, recipient = _uid("trig"), _uid("work")
    b.enqueue(trigger, recipient, "trigger")
    claim = b.claim(recipient, "w", lease_ms=2000)
    assert claim is not None
    with pytest.raises(TypeError):
        b.ack_with_messages(claim, next_messages=[object()])  # type: ignore[list-item]
    with pytest.raises(ValueError):
        b.ack_with_messages(
            claim,
            next_messages=[OutgoingMessage(recipient="", body="x", message_id=_uid("s"))],
        )
    with pytest.raises(ContractConflict):
        b.ack_with_messages(
            claim,
            next_messages=[
                OutgoingMessage(recipient=recipient, body="self", message_id=trigger)
            ],
        )
    assert b.status(trigger) == "claimed"
