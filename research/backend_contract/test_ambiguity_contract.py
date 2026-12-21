"""Ambiguous-commit and contention contract tests for release and ack_with_messages."""

from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path

import pytest

from research.backend_contract.contract_core import (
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
    return f"amb-{prefix}-" + uuid.uuid4().hex[:12]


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
        db_path = str(tmp_path / "ambiguity.sqlite")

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


def test_ack_with_messages_with_reconstructed_receipt(make_backend) -> None:
    b = make_backend()
    recipient, trigger, succ = _uid("rec"), _uid("trig"), _uid("succ")
    b.enqueue(trigger, recipient, "trigger", sender="s")
    claim = b.claim(recipient, "w1", lease_ms=2000)
    assert claim is not None
    reconstructed = LeaseClaim(
        message_id=claim.message_id,
        recipient=claim.recipient,
        owner=claim.owner,
        fence=claim.fence,
        revision=claim.revision,
        attempt=claim.attempt,
        lease_until_ms=claim.lease_until_ms,
        raw=None,
    )
    draft = OutgoingMessage(recipient=recipient, body="successor", message_id=succ)
    b.ack_with_messages(reconstructed, result="recovered", next_messages=[draft])
    row = b.get(trigger)
    assert row is not None
    assert (row["status"], row["result"], row["revision"]) == ("acked", "recovered", 3)
    succ_row = b.get(succ)
    assert succ_row is not None and succ_row["status"] == "pending"
    b.ack_with_messages(reconstructed, result="recovered", next_messages=[draft])
    assert b.status(trigger) == "acked" and b.status(succ) == "pending"


def test_release_vs_ack_with_messages_race_has_one_winner(make_backend) -> None:
    setup = make_backend()
    for iteration in range(3):
        recipient = _uid(f"race-rec-{iteration}")
        trigger, succ = _uid("race-trig"), _uid("race-succ")
        setup.enqueue(trigger, recipient, "trigger", sender="s")
        claim = setup.claim(recipient, "w1", lease_ms=3000)
        assert claim is not None
        barrier = threading.Barrier(2)
        outcomes: list[tuple[str, bool, str | None]] = []
        errors: list[str] = []
        lock = threading.Lock()

        def run(op: str) -> None:
            try:
                backend = make_backend()
                barrier.wait(timeout=10)
                if op == "release":
                    backend.release(claim)
                    outcome = (op, True, None)
                else:
                    backend.ack_with_messages(
                        claim,
                        result=f"race-ok-{iteration}",
                        next_messages=[
                            OutgoingMessage(
                                recipient=recipient,
                                body="successor",
                                message_id=succ,
                            )
                        ],
                    )
                    outcome = (op, True, None)
            except ContractStale:
                outcome = (op, False, "ContractStale")
            except ContractInvalid:
                outcome = (op, False, "ContractInvalid")
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(f"{op}: {type(exc).__name__}: {exc}")
                return
            with lock:
                outcomes.append(outcome)

        threads = [
            threading.Thread(target=run, args=(op,)) for op in ("release", "ack")
        ]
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
        if winner_op == "release":
            assert losers == {"ack": "ContractStale"}, outcomes
            assert (
                row["status"],
                row["fence"],
                row["attempt"],
                row["revision"],
                row["claim_owner"],
                row["lease_until_ms"],
            ) == ("pending", 2, 1, 3, None, None)
            assert setup.get(succ) is None
        else:
            assert losers == {"release": "ContractInvalid"}, outcomes
            assert (
                row["status"],
                row["result"],
                row["fence"],
                row["attempt"],
                row["revision"],
            ) == ("acked", f"race-ok-{iteration}", 1, 1, 3)
            succ_row = setup.get(succ)
            assert succ_row is not None and succ_row["status"] == "pending"


def test_blocked_release_and_ack_with_messages_reject_after_expiry(make_backend) -> None:
    setup = make_backend()
    for operation_name in ("release", "ack_with_messages"):
        recipient = _uid(f"lock-rec-{operation_name}")
        trigger, succ = _uid("lock-trig"), _uid("lock-succ")
        setup.enqueue(trigger, recipient, "payload", sender="s")
        claim = setup.claim_specific(trigger, recipient, "lock-owner", lease_ms=1000)
        assert claim is not None
        holding = threading.Event()
        ready = threading.Event()
        go = threading.Event()
        holder_errors: list[str] = []
        blocked_errors: list[str] = []

        def hold_row() -> None:
            try:
                holder_backend = make_backend()
                with holder_backend.fenced_transaction(claim):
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
                if operation_name == "release":
                    blocked_backend.release(claim)
                else:
                    blocked_backend.ack_with_messages(
                        claim,
                        result="late",
                        next_messages=[
                            OutgoingMessage(
                                recipient=recipient, body="late", message_id=succ
                            )
                        ],
                    )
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
        row = setup.get(trigger)
        assert row is not None
        assert (row["status"], row["fence"], row["attempt"], row["revision"]) == (
            "claimed",
            1,
            1,
            2,
        )
        assert setup.get(succ) is None


def test_ack_with_messages_revalidates_after_successor_advisory_lock(make_backend) -> None:
    b = make_backend()
    if not hasattr(b, "conn"):
        pytest.skip("PostgreSQL advisory-lock contention test")
    recipient, trigger, succ = _uid("adv-rec"), _uid("adv-trig"), _uid("adv-succ")
    b.enqueue(trigger, recipient, "trigger", sender="s")
    claim = b.claim(recipient, "adv-owner", lease_ms=1000)
    assert claim is not None
    locked = threading.Event()
    holder_errors: list[str] = []

    def hold_successor_lock() -> None:
        try:
            holder = make_backend()
            with holder.conn.transaction():
                holder.conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)",
                    (f"msg:{succ}",),
                )
                locked.set()
                time.sleep(1.3)
        except Exception as exc:  # noqa: BLE001
            holder_errors.append(f"{type(exc).__name__}: {exc}")

    holder_thread = threading.Thread(target=hold_successor_lock)
    holder_thread.start()
    assert locked.wait(timeout=3), "holder did not acquire successor advisory lock"
    draft = OutgoingMessage(recipient=recipient, body="blocked", message_id=succ)
    with pytest.raises(ContractStale):
        b.ack_with_messages(claim, result="late", next_messages=[draft])
    holder_thread.join(timeout=10)
    assert not holder_errors, holder_errors
    row = b.get(trigger)
    assert row is not None
    assert (row["status"], row["fence"], row["attempt"], row["revision"]) == (
        "claimed",
        1,
        1,
        2,
    )
    assert b.get(succ) is None
