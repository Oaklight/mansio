from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from research.overlap_model.analyze import analyze
from research.overlap_model.probe import run_probes
from research.overlap_model import runner
from research.overlap_model.runner import run_matrix


def _write(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    return path


def test_offline_study_smoke_and_formal_verdict_gate(tmp_path: Path) -> None:
    raw = run_matrix(
        seeds=[20261221], profiles=["uniform"],
        arms=["enforced", "minimal_global", "skewed", "disjoint_pool"],
        timeout_s=10, drain_idle_s=0.05, work_root=tmp_path / "work",
    )
    by_arm = {trial["arm"]: trial for trial in raw["trials"]}
    assert by_arm["enforced"]["metrics"]["tasks_verified"] == 48
    assert by_arm["enforced"]["metrics"]["isolation_violations_total"] == 0
    assert by_arm["minimal_global"]["metrics"]["isolation_violations_total"] > 0
    assert by_arm["skewed"]["metrics"]["tasks_verified"] == 48
    assert by_arm["skewed"]["membership_graph"]["project_degrees"] == {
        "p0": 4, "p1": 4, "p2": 4
    }
    assert by_arm["disjoint_pool"]["metrics"]["tasks_verified"] == 48
    assert by_arm["disjoint_pool"]["membership_graph"]["project_degrees"] == {
        "p0": 4, "p1": 4, "p2": 4
    }
    raw_path = _write(tmp_path / "raw.json", raw)
    probe_path = _write(tmp_path / "probes.json", run_probes(tmp_path / "probe-work"))
    summary_path = tmp_path / "summary.json"
    summary = analyze(raw=[raw_path], probes=[probe_path], out=summary_path, checksums=True)
    assert all(
        value["verdict"] == "not_run" for value in summary["across_hosts"].values()
    )
    assert summary["historical_results_preserved"]["H3"] == "falsified"
    checksum_lines = (tmp_path / "SHA256SUMS").read_text().splitlines()
    for line in checksum_lines:
        expected, name = line.split("  ", 1)
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == expected


def test_analyzer_without_probes_marks_hypotheses_not_run(tmp_path: Path) -> None:
    raw = run_matrix(
        seeds=[20261221], profiles=["uniform"], arms=["enforced"],
        timeout_s=10, drain_idle_s=0.05, work_root=tmp_path / "work",
    )
    raw_path = _write(tmp_path / "raw.json", raw)
    summary = analyze(raw=[raw_path], out=tmp_path / "summary.json")
    host = next(iter(summary["hosts"].values()))
    assert all(value["verdict"] == "not_run" for value in host["hypotheses"].values())


def test_formal_entry_point_requires_coordinated_window_and_lambda10(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="A7"):
        run_matrix(
            seeds=[1], profiles=["uniform"], arms=["enforced"],
            work_root=tmp_path, execution_mode="formal",
        )
    with pytest.raises(ValueError, match="lambda10"):
        run_matrix(
            seeds=[1], profiles=["uniform"], arms=["enforced"],
            work_root=tmp_path, execution_mode="formal", a7_window="coordinated-test",
        )


def test_analyzer_can_evaluate_explicit_formal_fixture(tmp_path: Path) -> None:
    raw = run_matrix(
        seeds=[20261221], profiles=["uniform"], arms=["enforced", "minimal_global"],
        timeout_s=10, drain_idle_s=0.05, work_root=tmp_path / "work",
    )
    raw["execution_mode"] = "formal"
    raw["a7_window"] = "synthetic-test-window"
    probes = run_probes(tmp_path / "probe-work")
    probes["execution_mode"] = "formal"
    probes["a7_window"] = "synthetic-test-window"
    raw_path = _write(tmp_path / "raw.json", raw)
    probe_path = _write(tmp_path / "probes.json", probes)
    summary = analyze(raw=[raw_path], probes=[probe_path], out=tmp_path / "summary.json")
    host = next(iter(summary["hosts"].values()))
    assert host["hypotheses"]["H_N2.1"]["verdict"] == "supported"
    assert host["hypotheses"]["H_N2.2"]["verdict"] == "supported"
    assert host["hypotheses"]["H_N2.3"]["verdict"] == "supported"
    assert host["hypotheses"]["H_N2.4"]["verdict"] == "supported"



def test_formal_rejects_nonfrozen_cell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner.socket, "gethostname", lambda: "lambda10-test")
    with pytest.raises(ValueError, match="frozen"):
        run_matrix(
            seeds=[20261221], profiles=["uniform"], arms=["enforced"],
            work_root=tmp_path, execution_mode="formal", a7_window="test-window",
        )


def test_formal_stops_on_first_nonclean_compliant_trial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner.socket, "gethostname", lambda: "lambda10-test")

    class NoShuffle:
        def __init__(self, _seed: int) -> None:
            pass

        def shuffle(self, _order: list[str]) -> None:
            pass

    monkeypatch.setattr(runner.random, "Random", NoShuffle)

    def nonclean(*, arm: str, **_kwargs):
        return {
            "arm": arm,
            "metrics": {
                "tasks_verified": 48,
                "tasks_total": 48,
                "isolation_violations_total": 1,
                "correctness_violations_total": 0,
                "all_tasks_acked": True,
                "timed_out": False,
            },
        }

    monkeypatch.setattr(runner, "_run_trial", nonclean)
    payload = run_matrix(
        seeds=[20261221, 20261222], profiles=["uniform", "stage_skew"],
        arms=["enforced", "static", "process_local", "minimal_project", "minimal_global"],
        work_root=tmp_path / "formal-work", execution_mode="formal", a7_window="test-window",
    )
    assert payload["stopped_early"] is True
    assert payload["stop_reason"].startswith("nonclean_compliant_trial:enforced/")
    assert len(payload["trials"]) == 1
    assert payload["trials"][0]["stop_reason"] == payload["stop_reason"]
