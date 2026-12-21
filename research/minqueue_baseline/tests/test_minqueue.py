"""Deterministic tests for minimal reliable queues A/B and Mansio adapter."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
for p in (str(ROOT), str(ROOT / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

import pytest  # noqa: E402

from research.minqueue_baseline.baseline_queue import (  # noqa: E402
    IdempotencyConflict,
    MinimalQueueA,
    MinimalQueueB,
    StaleClaim,
)
from mansio_v1.mailbox import IdConflict, Mailbox  # noqa: E402
from research.minqueue_baseline.protocols import (  # noqa: E402
    WorkerHandle,
    setup_database,
)
from research.minqueue_baseline.workload import (  # noqa: E402
    build_dag,
    execute,
    verify,
    worker_assignments,
)


def test_a_atomic_claim_single_winner(tmp_path):
    db = str(tmp_path / "a.sqlite")
    q = MinimalQueueA(db)
    q.enqueue("t1", "payload", idempotency_key="k1")
    q.close()
    results = []
    lock = threading.Lock()

    def grab():
        conn = MinimalQueueA(db)
        try:
            c = conn.claim("worker", lease_ms=1000)
        finally:
            conn.close()
        with lock:
            results.append(c)

    threads = [threading.Thread(target=grab) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = [c for c in results if c is not None]
    assert len(winners) == 1
    assert winners[0].task_id == "t1"
    assert winners[0].fence == 1


def test_a_idempotency_and_conflict(tmp_path):
    db = str(tmp_path / "a.sqlite")
    q = MinimalQueueA(db)
    q.enqueue("t1", "payload", idempotency_key="k1")
    q.enqueue("t1", "payload", idempotency_key="k1")  # idempotent replay
    assert q.count_status() == {"pending": 1}
    with pytest.raises(IdempotencyConflict):
        q.enqueue("t1", "different", idempotency_key="k1")
    q.close()


def test_a_stale_same_agent_fence_ack_and_release(tmp_path):
    db = str(tmp_path / "a.sqlite")
    q1 = MinimalQueueA(db)
    q2 = MinimalQueueA(db)
    q1.enqueue("t1", "payload", idempotency_key="k1")
    c1 = q1.claim("same-agent", lease_ms=20)
    assert c1.fence == 1
    time.sleep(0.05)
    c2 = q2.claim("same-agent", lease_ms=1000)  # reclaims after expiry, same owner id
    assert c2 is not None and c2.fence == 2 and c2.owner == c1.owner
    with pytest.raises(StaleClaim):
        q1.ack(c1, "stale")
    with pytest.raises(StaleClaim):
        q1.release(c1, "stale")
    assert q2.ack(c2, "ok") is True
    assert q2.ack(c2, "ok") is False  # idempotent replay, no duplicate effect
    assert q2.get("t1")["status"] == "acked"
    with pytest.raises(StaleClaim):
        q2.release(c2, "after-ack")  # an acked task cannot be resurrected
    assert q2.get("t1")["status"] == "acked"


def test_b_blocked_dependency_not_claimed_before_dep_acked(tmp_path):
    db = str(tmp_path / "b.sqlite")
    q = MinimalQueueB(db)
    q.enqueue("t1", "p0", "one", idempotency_key="t1")
    q.enqueue("t2", "p0", "two", idempotency_key="t2", deps=["t1"])
    q.enqueue("t3", "p0", "three", idempotency_key="t3", deps=["t2"])
    c = q.claim("w", lease_ms=1000, projects=["p0"])
    assert c is not None and c.task_id == "t1"
    assert q.claim("w2", lease_ms=1000, projects=["p0"]) is None  # blocked on t1
    q.ack(c, "r1")
    c2 = q.claim("w2", lease_ms=1000, projects=["p0"])
    assert c2 is not None and c2.task_id == "t2"
    assert q.claim("w3", lease_ms=1000, projects=["p0"]) is None  # blocked on t2
    q.ack(c2, "r2")
    c3 = q.claim("w3", lease_ms=1000, projects=["p0"])
    assert c3 is not None and c3.task_id == "t3"
    q.ack(c3, "r3")
    q.enqueue("t4", "p0", "four", idempotency_key="t4", deps=["missing-dep"])
    assert q.claim("w4", lease_ms=1000, projects=["p0"]) is None
    q.close()


def test_b_cross_project_isolation_and_stale_same_agent(tmp_path):
    db = str(tmp_path / "b.sqlite")
    q = MinimalQueueB(db)
    q.enqueue("p0-task", "p0", "a", idempotency_key="p0-task")
    q.enqueue("p1-task", "p1", "b", idempotency_key="p1-task")
    # Worker restricted to p1 must never claim p0.
    c = q.claim("w", lease_ms=20, projects=["p1"])
    assert c is not None and c.task_id == "p1-task"
    time.sleep(0.05)
    # Same owner reclaims after expiry; old fence is rejected.
    c2 = q.claim("w", lease_ms=1000, projects=["p1"])
    assert c2 is not None and c2.fence == c.fence + 1
    with pytest.raises(StaleClaim):
        q.ack(c, "stale")
    with pytest.raises(StaleClaim):
        q.release(c, "stale")
    q.ack(c2, "ok")
    c3 = q.claim("w2", lease_ms=1000, projects=["p0"])
    assert c3 is not None and c3.task_id == "p0-task"
    assert q.claim("w", lease_ms=1000, projects=[]) is None
    q.close()


@pytest.mark.parametrize("protocol", ["A_min_queue", "B_min_dep_project_queue", "mansio_mailbox"])
def test_protocol_stale_same_agent_and_replay(tmp_path, protocol):
    tasks = build_dag(projects=1, chains=1, stages=1, seed=7)
    db = str(tmp_path / f"{protocol}.sqlite")
    setup_database(db, protocol, tasks)
    h1 = WorkerHandle(protocol, db, "same-agent", ["p0"], 20, tasks)
    h2 = WorkerHandle(protocol, db, "same-agent", ["p0"], 1000, tasks)
    try:
        c1 = h1.claim()
        assert c1 is not None
        time.sleep(0.05)
        # Lease expired before any reclaim: stale release must be rejected.
        with pytest.raises(StaleClaim):
            h1.release(c1, "expired-before-reclaim")
        c2 = h2.claim()
        assert c2 is not None and c2.fence > c1.fence and c2.owner == c1.owner
        with pytest.raises(StaleClaim):
            h1.complete(c1, "stale")
        with pytest.raises(StaleClaim):
            h1.release(c1, "stale")
        res = execute(tasks[0].payload, work_ms=0)
        assert h2.complete(c2, res) == "acked"
        assert h2.complete(c2, res) == "replay"
        assert h2._status(tasks[0].id) == "acked"
    finally:
        h1.close()
        h2.close()


@pytest.mark.parametrize("protocol", ["A_min_queue", "B_min_dep_project_queue", "mansio_mailbox"])
def test_dag_end_to_end_all_protocols(tmp_path, protocol):
    tasks = build_dag(projects=1, chains=2, stages=2, seed=11)
    db = str(tmp_path / f"{protocol}-dag.sqlite")
    setup_database(db, protocol, tasks)
    h = WorkerHandle(protocol, db, "w0", ["p0"], 5000, tasks)
    try:
        completed = {}
        for _ in range(200):
            claim = h.claim()
            if claim is None:
                if len(completed) == len(tasks):
                    break
                time.sleep(0.002)
                continue
            task = next(t for t in tasks if t.id == claim.task_id)
            res = execute(task.payload, work_ms=0)
            assert verify(task, res)
            h.complete(claim, res)
            completed[claim.task_id] = res
        assert set(completed) == {t.id for t in tasks}
    finally:
        h.close()


def test_mansio_cross_project_isolation(tmp_path):
    tasks = build_dag(projects=2, chains=1, stages=1, seed=5)
    db = str(tmp_path / "mansio-iso.sqlite")
    setup_database(db, "mansio_mailbox", tasks)
    h = WorkerHandle("mansio_mailbox", db, "w0", ["p1"], 1000, tasks)
    try:
        c = h.claim()
        assert c is not None and c.project == "p1" and c.task_id.startswith("p1-")
        assert h.claim() is None  # p0 task is isolated from this worker
    finally:
        h.close()


def test_worker_assignments_balanced_bipartite():
    a = worker_assignments(8, 3)
    assert len(a) == 8
    assert all(len(x) == 1 for x in a)
    counts = {}
    for x in a:
        counts[x[0]] = counts.get(x[0], 0) + 1
    assert counts == {"p0": 3, "p1": 3, "p2": 2}
    assert worker_assignments(4, 1) == [["p0"]] * 4
    with pytest.raises(ValueError):
        worker_assignments(2, 3)  # cannot leave a project unstaffed
    with pytest.raises(ValueError):
        worker_assignments(0, 1)


@pytest.mark.parametrize("protocol", ["A_min_queue", "B_min_dep_project_queue", "mansio_mailbox"])
def test_successful_release_reclaim_and_release_after_ack(tmp_path, protocol):
    tasks = build_dag(projects=1, chains=1, stages=1, seed=3)
    db = str(tmp_path / f"{protocol}-rel.sqlite")
    setup_database(db, protocol, tasks)
    h1 = WorkerHandle(protocol, db, "w0", ["p0"], 5000, tasks)
    h2 = WorkerHandle(protocol, db, "w0", ["p0"], 5000, tasks)
    try:
        c1 = h1.claim()
        assert c1 is not None
        h1.release(c1, "defer")  # non-stale release reopens the task
        c2 = h2.claim()
        assert c2 is not None and c2.task_id == c1.task_id and c2.fence > c1.fence
        res = execute(tasks[0].payload, work_ms=0)
        assert h2.complete(c2, res) == "acked"
        with pytest.raises(StaleClaim):
            h2.release(c2, "after-ack")
        assert h2._status(tasks[0].id) == "acked"
    finally:
        h1.close()
        h2.close()


def test_b_idempotency_and_conflict(tmp_path):
    db = str(tmp_path / "b-idem.sqlite")
    q = MinimalQueueB(db)
    q.enqueue("t1", "p0", "payload", idempotency_key="k1", deps=())
    q.enqueue("t1", "p0", "payload", idempotency_key="k1", deps=())  # idempotent replay
    assert q.count_status() == {"pending": 1}
    with pytest.raises(IdempotencyConflict):
        q.enqueue("t1", "p0", "different", idempotency_key="k1")
    with pytest.raises(IdempotencyConflict):
        q.enqueue("t1", "p1", "payload", idempotency_key="k1")
    q.close()


def test_mansio_idempotency_and_conflict(tmp_path):
    db = str(tmp_path / "mansio-idem.sqlite")
    m = Mailbox(db)
    m.enqueue("proj:p0", "payload", sender="dispatcher", message_id="t1")
    m.enqueue("proj:p0", "payload", sender="dispatcher", message_id="t1")  # idempotent
    assert len(m.list_messages()) == 1
    with pytest.raises(IdConflict):
        m.enqueue("proj:p0", "different", sender="dispatcher", message_id="t1")
    m.close()
