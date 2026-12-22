from __future__ import annotations

import json
from pathlib import Path

import pytest

from research.rq2_matched_baseline.analyze import (
    STARVATION_THRESHOLD_MS,
    analyze_host,
    analyze,
)
from research.rq2_matched_baseline.runner import _run_trial, run_matrix
from research.rq2_matched_baseline.workload import (
    AGENTS,
    PROJECTS,
    TASK_COUNT,
    build_workload,
    execute_task,
    membership_graph_summary,
    membership_matrix,
)


def test_regular_membership_graph_and_determinism() -> None:
    for seed in (20261221, 20261222, 20261223):
        graph = membership_matrix(seed)
        assert len(graph) == AGENTS
        summary = membership_graph_summary(graph)
        assert summary["regular"] is True
        assert summary["agent_degrees"] == {f"a{i}": 2 for i in range(AGENTS)}
        assert summary["project_degrees"] == {f"p{p}": 4 for p in range(PROJECTS)}
        assert summary["pair_counts"] == {"p0,p1": 2, "p1,p2": 2, "p0,p2": 2}
    assert membership_matrix(20261221) == membership_matrix(20261221)
    assert membership_matrix(20261221) != membership_matrix(20261222)


def test_workloads_equal_project_work_and_oracle() -> None:
    for profile in ("uniform","stage_skew"):
        tasks = build_workload(20261221, profile)
        assert len(tasks) == TASK_COUNT == 48
        counts = {f"p{p}": sum(1 for t in tasks if t.project == f"p{p}") for p in range(PROJECTS)}
        assert counts == {"p0": 16, "p1": 16, "p2": 16}
        work = {f"p{p}": sum(float(t.payload["work_ms"]) for t in tasks if t.project == f"p{p}") for p in range(PROJECTS)}
        assert work == {"p0": 160.0, "p1": 160.0, "p2": 160.0}
        assert sum(1 for t in tasks if not t.deps) == 3 * 4
        assert all(t.expected == execute_task(t.payload) for t in tasks[:8])
        assert build_workload(20261221, profile) == tasks
        assert build_workload(20261222, profile) != tasks


@pytest.mark.parametrize("protocol", ["minimal_project", "fair_sqlite", "mansio", "minimal_global"])
def test_run_trial_records_balanced_metrics(protocol: str, tmp_path: Path) -> None:
    config = {
        "projects": 3,
        "agents": 6,
        "chains_per_project": 4,
        "stages": 4,
        "lease_ms": 5000,
        "max_attempts": 3,
        "timeout_s": 10.0,
        "drain_idle_s": 0.05,
    }
    trial = _run_trial(
        protocol=protocol,
        seed=20261221,
        profile="uniform",
        config=config,
        work_root=tmp_path,
        trial_index=0,
    )
    m = trial["metrics"]
    assert trial["membership_graph"]["regular"] is True
    assert m["tasks_total"] == m["tasks_verified"] == 48
    assert m["correctness_violations_total"] == 0
    assert m["missing_tasks"] == [] and m["wrong_results"] == []
    assert set(m["per_project"]) == {"p0", "p1", "p2"}
    assert all(v["service_completions"] == 16 for v in m["per_project"].values())
    assert all(abs(v["service_share"] - 1 / 3) < 1e-6 for v in m["per_project"].values())
    assert m["max_project_starvation_gap_ms"] >= m["min_project_starvation_gap_ms"] >= 0
    assert m["tasks_per_s"] > 0 and m["wait_p95_ms"] is not None
    if protocol == "minimal_global":
        assert m["cross_project_claims"] > 0
        assert m["requested_project_mismatches"] > 0
        assert m["isolation_violations_total"] > 0
    else:
        assert m["cross_project_claims"] == 0
        assert m["requested_project_mismatches"] == 0
        assert m["dependency_violations"] == []
        assert m["isolation_violations_total"] == 0


def test_analysis_hypotheses_and_deltas(tmp_path: Path) -> None:
    raw = run_matrix(
        seeds=[20261221],
        profiles=["uniform"],
        protocols=["minimal_project", "fair_sqlite", "mansio", "minimal_global"],
        lease_ms=5000,
        max_attempts=3,
        timeout_s=10.0,
        drain_idle_s=0.05,
        work_root=tmp_path,
    )
    raw_path = tmp_path / "raw.json"
    raw_path.write_text(json.dumps(raw), encoding="utf-8")
    result = analyze_host(raw, raw_path)
    assert result["hypotheses"]["H1"]["verdict"] == "supported"
    assert result["hypotheses"]["H1"]["control_membership_violation_trials"] == 1
    for hkey in ("H2", "H3"):
        assert result["hypotheses"][hkey]["verdict"] in ("supported", "falsified")
    assert result["paired_vs_minimal_project"]["n_pairs"] == 1
    assert result["paired_vs_fair_sqlite"]["n_pairs"] == 1
    assert STARVATION_THRESHOLD_MS == {
        "uniform": 100.0,
        "stage_skew": 120.0,
        "supplement_unbalanced": 100.0,
        "supplement_bursty": 100.0,
    }
    summary = analyze(
        raw=[raw_path],
        out=tmp_path / "summary.json",
        preregistration_commit="test",
    )
    assert summary["H3_across_hosts"]["per_host"]


def test_analysis_requires_balanced_share_for_h2(tmp_path: Path) -> None:
    raw = run_matrix(
        seeds=[20261221],
        profiles=["uniform"],
        protocols=["minimal_project"],
        lease_ms=5000,
        max_attempts=3,
        timeout_s=10.0,
        drain_idle_s=0.05,
        work_root=tmp_path,
    )
    # Remove one verified completion from p0 in a copied raw dict; H1 should fail.
    trial = raw["trials"][0]
    trial["metrics"]["tasks_verified"] = 47
    trial["metrics"]["per_project"]["p0"]["service_completions"] = 15
    raw_path = tmp_path / "raw_bad.json"
    raw_path.write_text(json.dumps(raw), encoding="utf-8")
    result = analyze_host(raw, raw_path)
    assert result["hypotheses"]["H1"]["verdict"] == "falsified"
    assert result["hypotheses"]["H2"]["verdict"] == "falsified"
