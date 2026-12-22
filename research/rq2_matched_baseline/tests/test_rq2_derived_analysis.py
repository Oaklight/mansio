from __future__ import annotations

import json
from pathlib import Path

import pytest

from research.rq2_matched_baseline.analyze import analyze_host, derive_ready_work_metrics

ROOT = Path(__file__).resolve().parents[3]
SUPPLEMENT = ROOT / "research" / "rq2_matched_baseline" / "results_supplement" / "buttercup-raw.json"


def test_ready_work_metrics_preserve_raw_and_correct_bursty_denominators() -> None:
    assert SUPPLEMENT.is_file()
    raw = json.loads(SUPPLEMENT.read_text(encoding="utf-8"))
    bursty = next(t for t in raw["trials"] if t["profile"] == "supplement_bursty")
    raw_wait = bursty["metrics"]["wait_p95_ms"]
    raw_tps = bursty["metrics"]["tasks_per_s"]
    derived = derive_ready_work_metrics(bursty)
    assert derived["ready_work_gap_max_ms"] > 100.0
    assert derived["backlog_episode_max_ms"] > 0.0
    assert derived["conditional_starvation_max_ms"] < 100.0
    assert derived["wait_p95_ms"] is not None
    assert derived["wait_p95_ms"] < raw_wait
    assert derived["completion_window_ms"] < bursty["metrics"]["wall_ms"]
    assert derived["active_tasks_per_s"] > raw_tps
    roots = [t for t in derived["task_readiness"] if t["arrival_offset_ms"] > 0]
    assert roots
    for row in roots:
        assert row["ready_rel_ms"] >= row["arrival_offset_ms"]
        assert row["adjusted_wait_ms"] >= 0.0


def test_host_analysis_preserves_verdicts_and_derived_sensitivity() -> None:
    raw = json.loads(SUPPLEMENT.read_text(encoding="utf-8"))
    result = analyze_host(raw, SUPPLEMENT)
    assert result["hypotheses"]["H1"]["verdict"] == "supported"
    assert result["hypotheses"]["H2"]["verdict"] == "falsified"
    assert result["hypotheses"]["H2_ready_work_conditional"]["verdict"] == "supported"
    assert result["hypotheses"]["H3"]["verdict"] == "falsified"
    assert result["hypotheses"]["H3_ready_work_conditional"]["verdict"] == "falsified"
    audit = result["metadata_audit"]["derived_from_raw_tasks"]
    assert audit["supplement_unbalanced"]["offered_tasks_per_project"] == {"p0": 24, "p1": 12, "p2": 12}
    assert audit["supplement_bursty"]["offered_tasks_per_project"] == {"p0": 16, "p1": 16, "p2": 16}
    corrected = result["paired_ready_work_vs_minimal_project"]["metrics"]
    assert corrected["conditional_starvation_max_ms"]["median_delta"] == pytest.approx(1.4874)
    assert corrected["corrected_wait_p95_ms"]["median_delta"] == pytest.approx(3.0376)
    assert corrected["active_tasks_per_s"]["median_delta"] == pytest.approx(-3.1627)
