from __future__ import annotations

import hashlib
import multiprocessing
from pathlib import Path

import pytest

from mansio_v1.scheduler import Task
from research.overlap_model.guard import (
    ArtifactVerificationError,
    DependencyScopeError,
    DurableOverlapQueue,
    OverlapError,
    ReleaseArtifactError,
    StaleClaim,
)


def _task(task_id: str, project: str = "P1", requires: list[str] | None = None) -> Task:
    return Task(id=task_id, project_id=project, title=task_id, payload={"id": task_id}, requires=requires or [])


def _queue(path: Path, **kwargs):
    return DurableOverlapQueue(path, lease_ms=5000, **kwargs)


def _child_claim(path: str, agent: str, project: str, durable: bool, output) -> None:
    q = DurableOverlapQueue(path, durable_single_flight=durable)
    claimed = q.claim(agent, project)
    output.put(None if claimed is None else claimed.id)
    q.close()


def _cross_process_claim(path: Path, durable: bool) -> str | None:
    q = _queue(path, durable_single_flight=durable)
    q.set_membership({"A": ["P1"]})
    q.add(_task("one"))
    q.add(_task("two"))
    first = q.claim("A", "P1")
    assert first is not None
    q.close()  # close the parent connection before fork; the child opens its own
    context = multiprocessing.get_context("fork")
    output = context.Queue()
    process = context.Process(target=_child_claim, args=(str(path), "A", "P1", durable, output))
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 0
    second = output.get(timeout=2)
    output.close()
    return second


def test_membership_is_durable_and_fail_closed(tmp_path: Path) -> None:
    path = tmp_path / "membership.db"
    q = _queue(path)
    q.set_membership({"member": ["P1"]})
    q.add(_task("secret"))
    assert q.claim("outsider", "P1") is None
    assert q.task_status("secret")["status"] == "pending"
    q.close()

    reopened = _queue(path)
    assert reopened.claim("outsider", "P1") is None
    claimed = reopened.claim("member", "P1")
    assert claimed is not None and claimed.id == "secret"
    reopened.leave("member", "P1")
    reopened.done("member", "secret", "ok", claim=claimed.claim)
    reopened.add(_task("next"))
    assert reopened.claim("member", "P1") is None
    reopened.join("member", "P1")
    assert reopened.claim("member", "P1").id == "next"
    reopened.close()


def test_cross_process_durable_single_flight_and_process_local_control(tmp_path: Path) -> None:
    durable_path = tmp_path / "durable.db"
    assert _cross_process_claim(durable_path, durable=True) is None
    check = _queue(durable_path)
    assert check.snapshot()["active_agent_claims"] == 1
    check.close()

    local_path = tmp_path / "process-local.db"
    assert _cross_process_claim(local_path, durable=False) == "two"


def test_release_fences_and_expiry_recovers_without_stale_ack(tmp_path: Path) -> None:
    path = tmp_path / "lease.db"
    now = [1000]
    q = DurableOverlapQueue(path, lease_ms=100, clock=lambda: now[0])
    q.set_membership({"A": ["P1"], "B": ["P1"]})
    q.add(_task("one"))
    q.add(_task("two"))
    first = q.claim("A", "P1")
    now[0] = 1100
    second_queue = DurableOverlapQueue(path, lease_ms=100, clock=lambda: now[0])
    second = second_queue.claim("B", "P1")
    assert second is not None and second.id == "one"
    with pytest.raises(StaleClaim):
        second_queue.done("A", "one", "stale", claim=first.claim)
    second_queue.done("B", "one", "ok", claim=second.claim)
    assert second_queue.claim("A", "P1").id == "two"
    second_queue.close()
    q.close()


def test_release_requeues_and_stale_receipt_cannot_release_new_claim(tmp_path: Path) -> None:
    q = _queue(tmp_path / "release.db")
    q.set_membership({"A": ["P1"], "B": ["P1"]})
    q.add(_task("one"))
    first = q.claim("A", "P1")
    q.release("A", "one", claim=first.claim)
    second = q.claim("B", "P1")
    with pytest.raises(StaleClaim):
        q.release("A", "one", claim=first.claim)
    q.done("B", "one", "ok", claim=second.claim)
    q.close()


def test_same_project_dag_and_head_of_line_bypass(tmp_path: Path) -> None:
    q = _queue(tmp_path / "dag.db")
    q.set_membership({"A": ["P1"]})
    q.add(_task("blocked", requires=["missing"]))
    q.add(_task("root"))
    q.add(_task("child", requires=["root"]))
    root = q.claim("A", "P1")
    assert root.id == "root"
    assert q.claim("A", "P1") is None
    q.done("A", "root", "ok", claim=root.claim)
    child = q.claim("A", "P1")
    assert child.id == "child"
    q.done("A", "child", "ok", claim=child.claim)
    assert q.task_status("blocked")["status"] == "pending"
    q.close()


def test_undeclared_cross_project_dependency_never_becomes_runnable(tmp_path: Path) -> None:
    q = _queue(tmp_path / "scope.db")
    q.set_membership({"A": ["P1"], "B": ["P2"]})
    q.add(_task("producer", "P1"))
    q.add(_task("consumer", "P2", ["producer"]))
    producer = q.claim("A", "P1")
    q.done("A", "producer", "ok", claim=producer.claim)
    assert q.claim("B", "P2") is None
    # Declaring an edge after the producer was acked does not invent an artifact.
    q.add_release_edge("producer", "consumer", "pkg")
    assert q.claim("B", "P2") is None
    with pytest.raises(DependencyScopeError):
        q.add_release_edge("producer", "producer", "bad")
    q.close()


def test_declared_release_edge_requires_and_verifies_artifact(tmp_path: Path) -> None:
    q = _queue(tmp_path / "artifact.db")
    q.set_membership({"A": ["P1"], "B": ["P2"]})
    q.add(_task("producer", "P1"))
    q.add(_task("consumer", "P2", ["producer"],))
    body = b"verified-release-payload"
    digest = hashlib.sha256(body).hexdigest()
    q.add_release_edge("producer", "consumer", "pkg", expected_sha256=digest)
    producer = q.claim("A", "P1")
    with pytest.raises(ReleaseArtifactError):
        q.done("A", "producer", "ok", claim=producer.claim)
    with pytest.raises(ArtifactVerificationError):
        q.done("A", "producer", "ok", claim=producer.claim, artifacts={"pkg": b"wrong"})
    assert q.claim("B", "P2") is None
    q.done("A", "producer", "ok", claim=producer.claim, artifacts={"pkg": body})
    consumer = q.claim("B", "P2")
    assert consumer is not None and consumer.id == "consumer"
    assert "body" not in consumer.payload and "pkg" not in consumer.payload
    assert q.read_release_artifact("B", "consumer", "pkg") == body
    with pytest.raises(PermissionError):
        q.read_release_artifact("A", "consumer", "pkg")
    q.done("B", "consumer", "ok", claim=consumer.claim)
    q.close()


def test_project_and_named_resource_capacities_are_conserved(tmp_path: Path) -> None:
    q = _queue(tmp_path / "capacity.db", project_capacity=1, resource_capacities={"oracle": 1})
    q.set_membership({"A": ["P1"], "B": ["P1"], "C": ["P2"]})
    q.add(_task("one", "P1"), resource="oracle")
    q.add(_task("two", "P1"), resource="oracle")
    q.add(_task("three", "P2"), resource="oracle")
    first = q.claim("A", "P1")
    assert first is not None
    assert q.claim("B", "P1") is None  # project slot
    assert q.claim("C", "P2") is None  # named oracle slot
    q.done("A", "one", "ok", claim=first.claim)
    second = q.claim("B", "P1")
    assert second is not None
    q.done("B", "two", "ok", claim=second.claim)
    third = q.claim("C", "P2")
    assert third is not None
    q.done("C", "three", "ok", claim=third.claim)
    assert q.snapshot()["status_counts"]["acked"] == 3
    q.close()


def test_unversioned_or_incompatible_schema_is_not_adopted(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "bad.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE overlap_tasks (id TEXT)")
    conn.close()
    with pytest.raises(OverlapError):
        _queue(path)
