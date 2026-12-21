from __future__ import annotations

import time
from pathlib import Path

import pytest

from mansio_v1.scheduler import Task
from research.overlap_fairness.analyze import analyze
from research.overlap_fairness.fair_sqlite import StalePollingCompletion
from research.overlap_fairness.protocols import (
    PROTOCOLS,
    StaleCompletion,
    make_queue,
)
from research.overlap_fairness.run_matrix import _gini, _jain, _run_trial, _snapshot_inner
from research.overlap_fairness.workload import (
    build_workload,
    execute_task,
    membership_matrix,
    serialize_payload,
)


def _task(
    task_id: str,
    project: str,
    *,
    requires: list[str] | None = None,
) -> Task:
    payload = {
        "task": task_id,
        "project": project,
        "stage": 0,
        "seed": 7,
        "a": 1,
        "b": 2,
    }
    return Task(
        id=task_id,
        project_id=project,
        title=task_id,
        payload=payload,
        requires=list(requires or []),
    )


def test_workload_oracle_and_balanced_membership() -> None:
    seed = 20261221
    tasks = build_workload(seed)
    assert len(tasks) == 3 * 8 * 4
    per_project = {
        p: sum(1 for t in tasks if t.project == p) for p in ("p0", "p1", "p2")
    }
    assert per_project == {"p0": 32, "p1": 32, "p2": 32}
    assert sum(1 for t in tasks if not t.deps) == 3 * 8
    assert all(
        execute_task(t.payload, 0) == t.expected for t in tasks[:12]
    )
    assert build_workload(seed) == tasks
    assert build_workload(seed + 1) != tasks

    membership = membership_matrix(seed)
    assert sorted(membership) == [f"a{i}" for i in range(8)]
    assert all(len(v) == 2 and len(set(v)) == 2 for v in membership.values())
    counts = {
        p: sum(1 for projects in membership.values() if p in projects)
        for p in ("p0", "p1", "p2")
    }
    assert sorted(counts.values()) == [5, 5, 6]
    assert membership_matrix(seed) == membership
    assert membership_matrix(seed + 1) != membership


def test_fairness_indices() -> None:
    assert _gini([5] * 8) == pytest.approx(0.0, abs=1e-9)
    assert _jain([5] * 8) == pytest.approx(1.0, abs=1e-9)
    assert _gini([8] + [0] * 7) == pytest.approx(0.875, abs=1e-6)
    assert _jain([8] + [0] * 7) == pytest.approx(0.125, abs=1e-9)
    assert _gini([]) is None
    assert _jain([0] * 8) is None


@pytest.mark.parametrize("protocol", ["minimal_project", "fair_sqlite", "mansio"])
def test_project_isolation_and_dependency_gating(protocol: str, tmp_path: Path) -> None:
    q = make_queue(protocol, str(tmp_path / "queue.db"), lease_ms=5000)
    try:
        p1 = _task("p1-root", "p1")
        p0 = _task("p0-root", "p0")
        child = _task("p0-child", "p0", requires=["p0-root"])
        q.add(p1)
        q.add(p0)
        q.add(child)
        c0 = q.claim("a0", "p0")
        assert c0 is not None and c0.id == "p0-root"
        # The only unclaimed p0 task is blocked; another worker gets nothing.
        assert q.claim("a1", "p0") is None
        q.done("a0", c0.id, "ok", claim=c0.claim)
        c1 = q.claim("a1", "p0")
        assert c1 is not None and c1.id == "p0-child"
        q.done("a1", c1.id, "ok", claim=c1.claim)
        c2 = q.claim("a0", "p1")
        assert c2 is not None and c2.id == "p1-root"
        q.done("a0", c2.id, "ok", claim=c2.claim)
        snap = _snapshot_inner(q, protocol)
        assert snap["status_counts"] == {"acked": 3}
        assert snap["attempt_counts"] == {"1": 3}
        assert snap["dead_letters"] == 0
    finally:
        close = getattr(q, "close", None)
        if callable(close):
            close()


def test_minimal_global_ignores_project_assignment(tmp_path: Path) -> None:
    q = make_queue("minimal_global", str(tmp_path / "queue.db"), lease_ms=5000)
    try:
        p1 = _task("p1-root", "p1")
        p0 = _task("p0-root", "p0")
        q.add(p1)
        q.add(p0)
        claimed = q.claim("a0", "p0")
        assert claimed is not None
        # Documented unisolated comparator: it returns the globally oldest task.
        assert claimed.project_id == "p1"
        assert claimed.id == "p1-root"
    finally:
        q.close()


@pytest.mark.parametrize("protocol", ["minimal_project", "fair_sqlite"])
def test_stale_same_task_fenced_after_expiry(protocol: str, tmp_path: Path) -> None:
    q = make_queue(protocol, str(tmp_path / "queue.db"), lease_ms=20)
    try:
        q.add(_task("p0-t", "p0"))
        c1 = q.claim("a0", "p0")
        assert c1 is not None
        time.sleep(0.04)
        c2 = q.claim("a1", "p0")
        assert c2 is not None and c2.id == "p0-t"
        with pytest.raises((StaleCompletion, StalePollingCompletion)):
            q.done("a0", "p0-t", "stale", claim=c1.claim)
        q.done("a1", "p0-t", "fresh", claim=c2.claim)
        snap = q.snapshot()
        assert snap["status_counts"] == {"acked": 1}
        assert snap["redelivered_tasks"] == 1
    finally:
        q.close()


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_run_trial_records_correctness_and_metrics(
    protocol: str, tmp_path: Path
) -> None:
    config = {
        "projects": 2,
        "agents": 2,
        "chains": 1,
        "stages": 2,
        "work_ms": 0.0,
        "lease_ms": 5000,
        "max_attempts": 3,
        "timeout_s": 3.0,
        "drain_idle_s": 0.05,
    }
    trial = _run_trial(
        protocol=protocol,
        seed=20261221,
        config=config,
        work_root=tmp_path,
        trial_index=0,
    )
    m = trial["metrics"]
    assert m["tasks_total"] == 4
    assert m["tasks_verified"] == 4
    assert m["wrong_results"] == []
    assert m["missing_tasks"] == []
    assert m["duplicate_completions"] == []
    assert m["dependency_violations"] == []
    assert "dependency_order_overlaps" in m
    assert m["done_errors"] == []
    assert m["worker_startup_ms"] >= 0
    if protocol != "minimal_global":
        assert m["requested_project_mismatches"] == 0
    assert m["all_tasks_acked"] is True
    assert m["snapshot"]["dead_letters"] == 0
    assert m["snapshot"]["redelivered_tasks"] == 0
    assert 0 <= m["jain_completions"] <= 1
    assert 0 <= m["gini_completions"] <= 1
    assert m["wait_p95_ms"] is not None
    assert m["tasks_per_s"] > 0
    assert all(
        row["verified"] and row["outcome"] == row["expected"]
        for row in trial["tasks"]
    )


def test_analyze_pairs_seed_metrics_without_task_pseudoreplication() -> None:
    def trial(protocol: str, seed: int, jain: float, wait_p95: float) -> dict:
        return {
            "protocol": protocol,
            "seed": seed,
            "metrics": {
                "tasks_total": 4,
                "tasks_completed": 4,
                "tasks_verified": 4,
                "missing_tasks": [],
                "wrong_results": [],
                "unknown_completions": [],
                "duplicate_completions": [],
                "cross_project_completions": 0,
                "cross_project_claims": 0,
                "dependency_violations": [],
                "duplicate_claim_events": [],
                "duplicate_done_events": [],
                "done_errors": [],
                "jain_completions": jain,
                "gini_completions": 1.0 - jain,
                "wait_p95_ms": wait_p95,
                "tasks_per_s": 100.0,
                "wall_ms": 40.0,
                "cpu_ms": 30.0,
                "zero_work_agents": 0,
                "min_completions": 2,
                "max_completions": 2,
                "wait_p50_ms": 1.0,
                "wait_max_ms": 2.0,
                "starvation_gap_max_ms": 10.0,
                "starvation_gap_mean_ms": 5.0,
                "poll_calls_total": 10,
                "snapshot": {"dead_letters": 0, "redelivered_tasks": 0},
                "all_tasks_acked": True,
            },
        }

    raw = {
        "provenance": {"source_commit": "abc", "source_dirty": False},
        "host": {"hostname": "test"},
        "config": {"agents": 8},
        "seeds": [1, 2],
        "protocols": ["baseline", "mansio"],
        "trials": [
            trial("baseline", 1, 0.80, 20.0),
            trial("mansio", 1, 0.95, 12.0),
            trial("baseline", 2, 0.90, 18.0),
            trial("mansio", 2, 0.96, 14.0),
        ],
    }
    summary = analyze(raw, raw_sha256="deadbeef", boot_samples=100, rng_seed=1)
    paired = summary["paired_vs_mansio"]["baseline"]["metrics"]
    assert paired["jain_completions"]["n_pairs"] == 2
    assert paired["jain_completions"]["median_delta"] == pytest.approx(0.105, abs=1e-6)
    assert paired["jain_completions"]["favors_mansio"] == 2
    assert paired["wait_p95_ms"]["median_delta"] == pytest.approx(-6.0, abs=1e-6)
    assert paired["wait_p95_ms"]["favors_mansio"] == 2
    assert summary["per_protocol"]["mansio"]["totals"]["tasks_verified"] == 8
    assert "minimal_global" in summary["inference_caveats"][6]
    assert serialize_payload({"b": 1, "a": 2}) == '{"a":2,"b":1}'
