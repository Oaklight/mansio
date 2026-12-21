"""Portable coordination-contract tests: SQLite WAL reference + memory backend.

Both backends must satisfy the same claim/lease/fence/ACK/recovery semantics.
The memory backend is explicitly non-durable and process-local; this study
proves semantic portability, not multi-host deployment or crash durability.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mansio_v1.mailbox import (  # noqa: E402
    IdConflict,
    Mailbox,
    StaleFence,
)
from research.storage_contract.memory_backend import MemoryMailbox  # noqa: E402


class Clock:
    def __init__(self, now_ms: int = 1000) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, ms: int) -> None:
        self.now_ms += ms


@pytest.fixture(params=["sqlite_wal", "memory"])
def backend(request: pytest.FixtureRequest, tmp_path: Path):
    clock = Clock()
    if request.param == "sqlite_wal":
        def make():
            return Mailbox(tmp_path / "mbox.db", clock=clock, max_attempts=3)
    else:
        shared = MemoryMailbox(clock=clock, max_attempts=3)
        def make():
            return shared
    return request.param, make, clock


def _enqueue(q, recipient="p1", body="task", sender="p1", message_id="m1"):
    return q.enqueue(recipient, body, sender=sender, message_id=message_id)


def test_enqueue_idempotency_and_conflict(backend) -> None:
    _, make, clock = backend
    q = make()
    m = _enqueue(q, message_id="m1")
    assert m.status == "pending" and m.attempt == 0 and m.fence == 0
    same = _enqueue(q, message_id="m1")
    assert same.revision == m.revision
    with pytest.raises(IdConflict):
        _enqueue(q, body="different", message_id="m1")
    assert q.get("m1").body == "task"
    assert q.get("missing") is None


def test_claim_fifo_ack_and_replay(backend) -> None:
    _, make, clock = backend
    q = make()
    _enqueue(q, message_id="m1")
    _enqueue(q, recipient="p2", message_id="m2", sender="p2")
    c1 = q.claim("p1", "alice", lease_ms=100)
    assert c1 is not None and c1.message_id == "m1"
    assert c1.attempt == 1 and c1.fence == 1
    acked = q.ack(c1, result="ok")
    assert acked.status == "acked" and acked.result == "ok"
    replay = q.ack(c1, result="ok")
    assert replay.status == "acked" and replay.revision == acked.revision
    assert q.claim("p1", "bob", lease_ms=100) is None
    assert [m.id for m in q.list_messages(status="acked")] == ["m1"]
    assert [m.id for m in q.list_messages(recipient="p2", status="pending")] == ["m2"]


def test_lease_expiry_fences_stale_ack_and_recovery(backend) -> None:
    _, make, clock = backend
    q = make()
    _enqueue(q, message_id="m1")
    c1 = q.claim("p1", "alice", lease_ms=100)
    assert c1 is not None
    clock.advance(101)
    c2 = q.claim("p1", "bob", lease_ms=100)
    assert c2 is not None and c2.fence == c1.fence + 1
    assert c2.attempt == 2
    with pytest.raises(StaleFence):
        q.ack(c1, result="stale")
    msg = q.ack(c2, result="fresh")
    assert msg.status == "acked" and msg.result == "fresh"
    assert msg.claim_owner == "bob"


def test_release_requeues_and_old_receipt_fenced(backend) -> None:
    _, make, clock = backend
    q = make()
    _enqueue(q, message_id="m1")
    c1 = q.claim("p1", "alice", lease_ms=100)
    assert c1 is not None
    released = q.release(c1)
    assert released.status == "pending" and released.claim_owner is None
    assert released.fence == c1.fence + 1
    with pytest.raises(StaleFence):
        q.ack(c1, result="stale")
    c2 = q.claim("p1", "bob", lease_ms=100)
    assert c2 is not None and c2.fence == c1.fence + 2


def test_claim_specific_named_row_no_attempt_inflation(backend) -> None:
    _, make, clock = backend
    q = make()
    _enqueue(q, message_id="blocked")
    _enqueue(q, message_id="ready")
    assert q.claim_specific("blocked", "p1", "alice", lease_ms=100) is not None
    # Non-pending/missing/wrong-recipient claims are no-ops and never inflate attempts.
    assert q.claim_specific("blocked", "p1", "bob", lease_ms=100) is None
    assert q.claim_specific("missing", "p1", "bob", lease_ms=100) is None
    assert q.claim_specific("ready", "p2", "bob", lease_ms=100) is None
    row = q.get("blocked")
    assert row is not None and row.attempt == 1 and row.fence == 1
    row_ready = q.get("ready")
    assert row_ready is not None and row_ready.status == "pending"
    assert row_ready.attempt == 0 and row_ready.fence == 0


def test_recover_expired_dead_letter_threshold(backend) -> None:
    _, make, clock = backend
    q = make()
    _enqueue(q, message_id="m1")
    for attempt in range(1, 4):
        c = q.claim("p1", "wc", lease_ms=100)
        assert c is not None and c.attempt == attempt
        clock.advance(101)
        q.recover_expired(recipient="p1")
    row = q.get("m1")
    assert row is not None and row.status == "dead"


def test_wrong_owner_release_rejected(backend) -> None:
    _, make, clock = backend
    q = make()
    _enqueue(q, message_id="m1")
    c = q.claim("p1", "alice", lease_ms=100)
    assert c is not None
    bad = type(c)(
        message_id=c.message_id,
        recipient=c.recipient,
        sender=c.sender,
        body=c.body,
        owner="mallory",
        fence=c.fence,
        revision=c.revision,
        attempt=c.attempt,
        claimed_at_ms=c.claimed_at_ms,
        lease_until_ms=c.lease_until_ms,
    )
    with pytest.raises(StaleFence):
        q.release(bad)
    row = q.get("m1")
    assert row is not None and row.status == "claimed" and row.claim_owner == "alice"


def test_concurrent_claim_single_winner(backend) -> None:
    _, make, clock = backend
    seed = make()
    _enqueue(seed, message_id="m1")
    if hasattr(seed, "close") and backend[0] == "sqlite_wal":
        seed.close()
    barrier = threading.Barrier(2)
    results: list[object] = []
    lock = threading.Lock()

    def worker(owner: str) -> None:
        q = make()
        barrier.wait()
        c = q.claim("p1", owner, lease_ms=1000)
        with lock:
            results.append(c)
        if backend[0] == "sqlite_wal":
            q.close()

    threads = [
        threading.Thread(target=worker, args=("alice",)),
        threading.Thread(target=worker, args=("bob",)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    check = make()
    assert check.get("m1").status == "claimed"
    if backend[0] == "sqlite_wal":
        check.close()
