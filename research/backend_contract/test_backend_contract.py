"""Same storage contract exercised on SQLite WAL reference and PostgreSQL.

SQLite always runs. PostgreSQL runs when MANSIO_PG_DSN points at a reachable
test server (the study runner starts a local loopback ephemeral container).
Tests use unique message ids; no shared fixture state between runs.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path

import pytest

from research.backend_contract.contract_core import ContractConflict, ContractStale
from research.backend_contract.sqlite_backend import SqliteReferenceBackend

try:
    from research.backend_contract.pg_backend import PgBackend
except Exception:  # pragma: no cover - optional dependency
    PgBackend = None  # type: ignore[assignment]


def _uid() -> str:
    return "m-" + uuid.uuid4().hex[:12]


@pytest.fixture(params=["sqlite", "postgres"])
def make_backend(request, tmp_path):
    created = []
    if request.param == "postgres":
        dsn = os.environ.get("MANSIO_PG_DSN", "")
        if not dsn or PgBackend is None:
            pytest.skip("MANSIO_PG_DSN unset or psycopg unavailable")
        def make():
            b = PgBackend(dsn)
            created.append(b)
            return b
    else:
        db_path = str(tmp_path / "contract.sqlite")
        def make():
            b = SqliteReferenceBackend(db_path)
            created.append(b)
            return b
    try:
        yield make
    finally:
        for b in created:
            try:
                b.close()
            except Exception:
                pass


def test_enqueue_idempotent_replay_and_conflict(make_backend):
    b = make_backend()
    mid, r = _uid(), _uid()
    b.enqueue(mid, r, "body-1", sender="s")
    b.enqueue(mid, r, "body-1", sender="s")  # idempotent replay
    assert b.status(mid) == "pending"
    with pytest.raises(ContractConflict):
        b.enqueue(mid, r, "body-2", sender="s")


def test_concurrent_claim_has_one_winner(make_backend):
    b0 = make_backend()
    mid, r = _uid(), _uid()
    b0.enqueue(mid, r, "one")
    n = 8
    barrier = threading.Barrier(n)
    results = []
    lock = threading.Lock()
    errors = []

    def run(i: int) -> None:
        try:
            b = make_backend()
            barrier.wait(timeout=10)
            c = b.claim(r, f"w{i}", lease_ms=2000)
            with lock:
                results.append(c)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors, errors
    winners = [c for c in results if c is not None]
    assert len(winners) == 1
    assert winners[0].message_id == mid and winners[0].fence == 1
    assert b0.status(mid) == "claimed"


def test_stale_same_agent_fencing_on_ack_and_release(make_backend):
    b1 = make_backend()
    b2 = make_backend()
    mid, r = _uid(), _uid()
    b1.enqueue(mid, r, "one")
    c1 = b1.claim(r, "same-agent", lease_ms=80)
    assert c1 is not None and c1.fence == 1
    time.sleep(0.13)
    # Lease expired before any reclaim: stale release must be rejected.
    with pytest.raises(ContractStale):
        b2.release(c1)
    c2 = b2.claim(r, "same-agent", lease_ms=2000)  # same owner id
    assert c2 is not None and c2.owner == c1.owner and c2.fence > c1.fence
    with pytest.raises(ContractStale):
        b1.ack(c1, result="stale")
    with pytest.raises(ContractStale):
        b1.release(c1)
    b2.ack(c2, result="ok")
    assert b2.status(mid) == "acked"
    b2.ack(c2, result="replay")  # idempotent replay, stored result unchanged
    assert b2.get(mid)["result"] == "ok"


def test_live_release_then_reclaim_and_fence(make_backend):
    b1 = make_backend()
    b2 = make_backend()
    mid, r = _uid(), _uid()
    b1.enqueue(mid, r, "one")
    c1 = b1.claim(r, "a", lease_ms=2000)
    assert c1 is not None
    b1.release(c1)
    assert b1.status(mid) == "pending"
    c2 = b2.claim(r, "b", lease_ms=2000)
    assert c2 is not None and c2.fence > c1.fence
    with pytest.raises(ContractStale):
        b1.ack(c1, result="stale")
    b2.ack(c2, result="ok")
    assert b2.status(mid) == "acked"


def test_recipient_isolation(make_backend):
    b = make_backend()
    b2 = make_backend()
    a, c = _uid(), _uid()
    ra, rc = _uid(), _uid()
    b.enqueue(a, ra, "a")
    b.enqueue(c, rc, "c")
    ca = b.claim(ra, "wa", lease_ms=2000)
    assert ca is not None and ca.message_id == a
    assert b2.claim(ra, "wb", lease_ms=2000) is None
    cc = b2.claim(rc, "wc", lease_ms=2000)
    assert cc is not None and cc.message_id == c
    b.ack(ca, result="ok-a")
    b2.ack(cc, result="ok-c")
    assert b.status(a) == "acked" and b2.status(c) == "acked"


def test_expired_claims_dead_after_max_attempts(make_backend):
    b = make_backend()
    mid, r = _uid(), _uid()
    b.enqueue(mid, r, "one")
    for _ in range(3):
        c = b.claim(r, "w", lease_ms=30)
        assert c is not None
        time.sleep(0.06)
    assert b.claim(r, "w", lease_ms=100) is None
    assert b.status(mid) == "dead"
