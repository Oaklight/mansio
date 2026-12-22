"""Lease-maintenance and supersession contract parity: SQLite reference + PostgreSQL."""

from __future__ import annotations

import os
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

from research.backend_contract.contract_core import (
    ContractInvalid,
    ContractNotFound,
    ContractStale,
    OutgoingMessage,
)
from research.backend_contract.sqlite_backend import SqliteReferenceBackend

try:
    from research.backend_contract.pg_backend import PgBackend
except Exception:  # pragma: no cover - optional dependency
    PgBackend = None  # type: ignore[assignment]


def _uid(prefix: str) -> str:
    return f"lease-{prefix}-" + uuid.uuid4().hex[:12]


# Keep the pre-expiry takeover assertion robust to slow CI round-trips.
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
        db_path = str(tmp_path / "lease_revision.sqlite")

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


def test_claim_specific_selects_named_row_without_touching_fifo_head(make_backend) -> None:
    b = make_backend()
    recipient = _uid("work")
    first, named = _uid("first"), _uid("named")
    b.enqueue(first, recipient, "first", sender="s")
    b.enqueue(named, recipient, "named", sender="s")

    claim = b.claim_specific(named, recipient, "w1", lease_ms=2000)
    assert claim is not None
    assert (
        claim.message_id,
        claim.owner,
        claim.fence,
        claim.attempt,
        claim.revision,
    ) == (named, "w1", 1, 1, 2)
    first_row = b.get(first)
    assert first_row is not None
    assert (
        first_row["status"],
        first_row["fence"],
        first_row["attempt"],
        first_row["revision"],
    ) == ("pending", 0, 0, 1)
    named_row = b.get(named)
    assert named_row is not None
    assert (named_row["status"], named_row["claim_owner"], named_row["body"]) == (
        "claimed",
        "w1",
        "named",
    )

    # Another worker still gets the oldest pending row first.
    fifo = b.claim(recipient, "w2", lease_ms=2000)
    assert fifo is not None and fifo.message_id == first


def test_claim_specific_rejects_wrong_recipient_and_recovers_expired(make_backend) -> None:
    b1 = make_backend()
    b2 = make_backend()
    recipient = _uid("work")
    other = _uid("other")
    msg = _uid("msg")
    b1.enqueue(msg, recipient, "payload", sender="s")

    assert b1.claim_specific(_uid("missing"), recipient, "w", lease_ms=500) is None
    assert b1.claim_specific(msg, other, "w", lease_ms=500) is None
    untouched = b2.get(msg)
    assert untouched is not None
    assert (
        untouched["status"],
        untouched["fence"],
        untouched["attempt"],
        untouched["revision"],
    ) == ("pending", 0, 0, 1)

    first = b1.claim_specific(msg, recipient, "w1", lease_ms=_PRE_EXPIRY_LEASE_MS)
    assert first is not None
    assert b2.claim_specific(msg, recipient, "w2", lease_ms=2000) is None
    _sleep_past_lease(_PRE_EXPIRY_LEASE_MS)

    second = b2.claim_specific(msg, recipient, "w2", lease_ms=2000)
    assert second is not None
    assert (
        second.owner,
        second.fence,
        second.attempt,
        second.revision,
    ) == ("w2", 2, 2, 4)
    row = b1.get(msg)
    assert row is not None
    assert (row["status"], row["claim_owner"], row["fence"], row["attempt"]) == (
        "claimed",
        "w2",
        2,
        2,
    )


def test_claim_specific_race_has_one_winner(make_backend) -> None:
    setup = make_backend()
    recipient = _uid("race")
    msg = _uid("msg")
    setup.enqueue(msg, recipient, "payload", sender="s")
    n = 8
    barrier = threading.Barrier(n)
    results: list[object] = []
    errors: list[str] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        try:
            backend = make_backend()
            barrier.wait(timeout=10)
            claim = backend.claim_specific(msg, recipient, f"w{i}", lease_ms=2000)
            with lock:
                results.append(claim)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors, errors
    winners = [result for result in results if result is not None]
    assert len(winners) == 1
    winner = winners[0]
    assert (winner.fence, winner.attempt, winner.revision) == (1, 1, 2)
    row = setup.get(msg)
    assert row is not None
    assert (
        row["status"],
        row["claim_owner"],
        row["fence"],
        row["attempt"],
        row["revision"],
    ) == ("claimed", winner.owner, 1, 1, 2)


def test_renew_extends_lease_and_fences_old_receipt(make_backend) -> None:
    b1 = make_backend()
    b2 = make_backend()
    recipient = _uid("work")
    msg = _uid("msg")
    succ = _uid("succ")
    b1.enqueue(msg, recipient, "payload", sender="s")
    claim = b1.claim(recipient, "w1", lease_ms=4000)
    assert claim is not None

    # Reconstructed field-only receipts must work on both adapters.
    renewed = b2.renew(replace(claim, raw=None), lease_ms=8000)
    assert renewed.revision == claim.revision + 1
    assert renewed.fence == claim.fence
    assert renewed.attempt == claim.attempt
    assert renewed.owner == claim.owner
    assert renewed.lease_until_ms > claim.lease_until_ms
    row = b1.get(msg)
    assert row is not None
    assert (
        row["status"],
        row["fence"],
        row["attempt"],
        row["revision"],
        row["claim_owner"],
        row["lease_until_ms"],
    ) == (
        "claimed",
        claim.fence,
        claim.attempt,
        renewed.revision,
        claim.owner,
        renewed.lease_until_ms,
    )

    draft = OutgoingMessage(recipient=recipient, body="next", message_id=succ)
    for operation in (
        lambda: b1.renew(claim, lease_ms=2000),
        lambda: b1.ack(claim, result="stale"),
        lambda: b1.release(claim),
        lambda: b1.ack_with_messages(claim, result="stale", next_messages=[draft]),
    ):
        with pytest.raises(ContractStale):
            operation()
    assert b2.get(succ) is None
    unchanged = b2.get(msg)
    assert unchanged is not None and unchanged["status"] == "claimed"
    assert unchanged["revision"] == renewed.revision

    b1.ack_with_messages(renewed, result="renewed-ok", next_messages=[draft])
    assert b2.status(msg) == "acked"
    final = b2.get(msg)
    assert final is not None and final["result"] == "renewed-ok"
    assert final["revision"] == renewed.revision + 1
    assert b2.status(succ) == "pending"


def test_renew_expiry_and_takeover_fence_same_owner_receipt(make_backend) -> None:
    b1 = make_backend()
    b2 = make_backend()
    recipient = _uid("work")
    msg = _uid("msg")
    succ = _uid("succ")
    b1.enqueue(msg, recipient, "payload", sender="s")
    claim = b1.claim(recipient, "same-agent", lease_ms=150)
    assert claim is not None
    time.sleep(0.25)

    with pytest.raises(ContractStale):
        b1.renew(claim, lease_ms=2000)
    reclaimed = b2.claim(recipient, "same-agent", lease_ms=2000)
    assert reclaimed is not None
    assert (
        reclaimed.owner,
        reclaimed.fence,
        reclaimed.attempt,
        reclaimed.revision,
    ) == ("same-agent", 2, 2, 4)
    draft = OutgoingMessage(recipient=recipient, body="next", message_id=succ)
    for operation in (
        lambda: b1.renew(claim, lease_ms=2000),
        lambda: b1.ack(claim, result="stale"),
        lambda: b1.release(claim),
        lambda: b1.ack_with_messages(claim, result="stale", next_messages=[draft]),
    ):
        with pytest.raises(ContractStale):
            operation()
    assert b2.get(succ) is None

    renewed = b1.renew(reclaimed, lease_ms=2000)
    assert (
        renewed.owner,
        renewed.fence,
        renewed.attempt,
        renewed.revision,
    ) == ("same-agent", 2, 2, 5)
    row = b2.get(msg)
    assert row is not None
    assert row["status"] == "claimed" and row["revision"] == 5
    assert row["lease_until_ms"] == renewed.lease_until_ms
    b2.ack(renewed, result="takeover-ok")
    assert b1.status(msg) == "acked"
    assert b1.get(msg)["result"] == "takeover-ok"

    # A blocked writer must read the server clock after acquiring the row lock:
    # an expired lease cannot be renewed or ACKed after another transaction
    # held that row across the expiry boundary and rolled back.
    for operation_name in ("renew", "ack"):
        lock_msg = _uid(f"lock-{operation_name}")
        lock_rec = _uid(f"lock-rec-{operation_name}")
        b1.enqueue(lock_msg, lock_rec, "payload", sender="s")
        lock_claim = b1.claim_specific(lock_msg, lock_rec, "lock-owner", lease_ms=1000)
        assert lock_claim is not None
        holding = threading.Event()
        ready = threading.Event()
        go = threading.Event()
        holder_errors: list[str] = []
        blocked_errors: list[str] = []

        def hold_row() -> None:
            try:
                holder_backend = make_backend()
                with holder_backend.fenced_transaction(lock_claim):
                    holding.set()
                    time.sleep(1.3)
            except ContractStale:
                holder_errors.append("ContractStale")
            except Exception as exc:  # noqa: BLE001
                holder_errors.append(f"{type(exc).__name__}: {exc}")

        def blocked_write() -> None:
            try:
                blocked_backend = make_backend()
                ready.set()
                go.wait(timeout=5)
                if operation_name == "renew":
                    blocked_backend.renew(lock_claim, lease_ms=4000)
                else:
                    blocked_backend.ack(lock_claim, result="late")
                blocked_errors.append("accepted")
            except ContractStale:
                blocked_errors.append("ContractStale")
            except Exception as exc:  # noqa: BLE001
                blocked_errors.append(f"{type(exc).__name__}: {exc}")

        holder_thread = threading.Thread(target=hold_row)
        blocked_thread = threading.Thread(target=blocked_write)
        holder_thread.start()
        blocked_thread.start()
        assert holding.wait(timeout=3), "holder did not acquire row lock"
        assert ready.wait(timeout=3), "blocked writer did not initialize backend"
        time.sleep(0.2)
        go.set()
        holder_thread.join(timeout=10)
        blocked_thread.join(timeout=10)
        assert holder_errors == ["ContractStale"], holder_errors
        assert blocked_errors == ["ContractStale"], blocked_errors
        row = b1.get(lock_msg)
        assert row is not None
        assert (row["status"], row["fence"], row["attempt"], row["revision"]) == (
            "claimed",
            1,
            1,
            2,
        )


def test_supersede_updates_body_reopens_and_fences_holder(make_backend) -> None:
    b1 = make_backend()
    b2 = make_backend()
    recipient = _uid("work")
    msg = _uid("msg")
    succ = _uid("succ")
    b1.enqueue(msg, recipient, "v1", sender="s")
    claim = b1.claim(recipient, "w1", lease_ms=5000)
    assert claim is not None

    with pytest.raises(ContractStale):
        b2.supersede(msg, "bad", expected_revision=1)
    unchanged = b1.get(msg)
    assert unchanged is not None
    assert (
        unchanged["body"],
        unchanged["status"],
        unchanged["fence"],
        unchanged["attempt"],
        unchanged["revision"],
        unchanged["claim_owner"],
    ) == ("v1", "claimed", 1, 1, 2, "w1")

    b2.supersede(msg, "v2", expected_revision=2)
    reopened = b1.get(msg)
    assert reopened is not None
    assert reopened["body"] == "v2"
    assert reopened["status"] == "pending"
    assert reopened["fence"] == 2
    assert reopened["attempt"] == 0
    assert reopened["revision"] == 3
    assert reopened["claim_owner"] is None
    assert reopened["lease_until_ms"] is None

    draft = OutgoingMessage(recipient=recipient, body="next", message_id=succ)
    for operation in (
        lambda: b1.renew(claim, lease_ms=2000),
        lambda: b1.ack(claim, result="stale"),
        lambda: b1.release(claim),
        lambda: b1.ack_with_messages(claim, result="stale", next_messages=[draft]),
    ):
        with pytest.raises(ContractStale):
            operation()
    assert b2.get(succ) is None

    second = b2.claim_specific(msg, recipient, "w2", lease_ms=5000)
    assert second is not None
    assert (second.fence, second.attempt, second.revision) == (3, 1, 4)
    assert b2.get(msg)["body"] == "v2"
    b2.ack(second, result="supersede-ok")
    final = b1.get(msg)
    assert final is not None
    assert (
        final["status"],
        final["result"],
        final["revision"],
    ) == ("acked", "supersede-ok", 5)

    with pytest.raises(ContractStale):
        b1.supersede(msg, "late", expected_revision=4)
    with pytest.raises(ContractInvalid):
        b1.supersede(msg, "late", expected_revision=5)
    with pytest.raises(ContractNotFound):
        b1.supersede(_uid("missing"), "late", expected_revision=1)

    pending = _uid("pending")
    b1.enqueue(pending, recipient, "p1", sender="s")
    b1.supersede(pending, "p2", expected_revision=1)
    row = b2.get(pending)
    assert row is not None
    assert (
        row["body"],
        row["status"],
        row["fence"],
        row["attempt"],
        row["revision"],
    ) == ("p2", "pending", 1, 0, 2)

    # Dead-lettered rows are terminal for supersede and wrong revision is
    # still checked first (matching the SQLite reference ordering).
    dead_msg = _uid("dead")
    b1.enqueue(dead_msg, recipient, "d", sender="s")
    for _ in range(3):
        dead_claim = b1.claim_specific(dead_msg, recipient, "dw", lease_ms=80)
        assert dead_claim is not None
        time.sleep(0.15)
    assert b1.claim_specific(dead_msg, recipient, "dw", lease_ms=100) is None
    dead_row = b2.get(dead_msg)
    assert dead_row is not None and dead_row["status"] == "dead"
    with pytest.raises(ContractInvalid):
        b1.supersede(dead_msg, "no", expected_revision=dead_row["revision"])
    with pytest.raises(ContractStale):
        b1.supersede(dead_msg, "no", expected_revision=dead_row["revision"] - 1)

    # Basic input validation parity for the new mutating methods.
    with pytest.raises(TypeError):
        b1.claim_specific(123, recipient, "w", lease_ms=100)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        b1.claim_specific(dead_msg, 123, "w", lease_ms=100)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        b1.claim_specific(dead_msg, recipient, 123, lease_ms=100)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        b1.claim_specific("", recipient, "w", lease_ms=100)
    with pytest.raises(TypeError):
        b1.supersede(123, "x", expected_revision=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        b1.supersede(dead_msg, 123, expected_revision=1)  # type: ignore[arg-type]
