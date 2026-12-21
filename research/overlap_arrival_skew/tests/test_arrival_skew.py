from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from research.model_overlap.workload import build_workload, membership_for_overlap
from research.overlap_arrival_skew import conditions
from research.overlap_arrival_skew.analyze_arrival import analyze, derive_trial_metrics
from research.overlap_arrival_skew.conditions import (
    arrival_plan,
    service_hold_ms,
    task_arrival_offsets,
)
from research.overlap_arrival_skew.outlier_sensitivity import compute_sensitivity
from research.overlap_arrival_skew.outlier_sensitivity import main as sensitivity_main
from research.overlap_arrival_skew.run_arrival import (
    _balanced_protocol_order,
    _planned_bounds,
    _run_trial,
    main,
)


def _correct_generate(prompt: str, seed: int) -> dict:
    match = re.search(r"Compute \((\d+) \* (\d+) \+ (\d+)\) mod (\d+)\.", prompt)
    assert match, prompt
    base, mul, add, mod = (int(x) for x in match.groups())
    answer = str((base * mul + add) % mod)
    return {
        "ok": True,
        "content": answer,
        "finish_reason": "stop",
        "response_model": "fake-model",
        "usage": {
            "prompt_tokens": 20,
            "completion_tokens": 4,
            "reasoning_tokens": 2,
            "total_tokens": 24,
        },
        "attempts": [
            {
                "attempt": 1,
                "ok": True,
                "http_status": 200,
                "latency_ms": 1.25,
                "queue_wait_ms": 0.5,
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 4,
                    "reasoning_tokens": 2,
                    "total_tokens": 24,
                },
            }
        ],
        "retries": 0,
    }


def _trial_config(timeout_s: float = 10.0) -> dict:
    return {
        "agents": 8,
        "projects": 3,
        "chains": 4,
        "stages": 2,
        "lease_ms": 5000,
        "max_attempts": 3,
        "timeout_s": timeout_s,
    }


@pytest.fixture
def fast_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(conditions, "WAVE_BASE_MS", (0, 80, 160))
    monkeypatch.setattr(conditions, "WAVE_JITTER_MS", 10)
    monkeypatch.setattr(conditions, "HOLD_BUCKETS_MS", (0, 30, 70))
    monkeypatch.setattr(conditions, "HOLD_BUCKETS_PCT", (70, 20, 10))


def test_declared_factor_schedules_deterministic_and_matched() -> None:
    tasks = build_workload(20261221, projects=3, chains=4, stages=2)
    burst = task_arrival_offsets(20261221, tasks, arrival_mode="burst")
    staggered = task_arrival_offsets(20261221, tasks, arrival_mode="staggered")
    assert set(burst.values()) == {0}
    assert 0 in set(staggered.values())
    assert any(1700 <= v <= 2300 for v in staggered.values())
    assert any(3700 <= v <= 4300 for v in staggered.values())
    for p in range(3):
        roots = [f"p{p}-c{c}-s0" for c in range(4)]
        offsets = [staggered[r] for r in roots]
        assert sum(v == 0 for v in offsets) == 2
        assert sum(1700 <= v <= 2300 for v in offsets) == 1
        assert sum(3700 <= v <= 4300 for v in offsets) == 1
    for task in tasks:
        root = f"{task.project}-c{task.chain}-s0"
        assert staggered[task.id] == staggered[root]
    assert staggered == task_arrival_offsets(20261221, tasks, arrival_mode="staggered")
    assert staggered != task_arrival_offsets(20261222, tasks, arrival_mode="staggered")
    assert arrival_plan(20261221, arrival_mode="burst")["p0-c0-s0"] == 0

    for task in tasks:
        assert service_hold_ms(20261221, task.id, "uniform") == 0
        h1 = service_hold_ms(20261221, task.id, "skewed")
        h2 = service_hold_ms(20261221, task.id, "skewed")
        assert h1 == h2
        assert h1 in (0, 750, 2500)
    assert {service_hold_ms(20261221, t.id, "skewed") for t in tasks} != {0}

    for ratio in (0.25, 1.0):
        membership, actual = membership_for_overlap(
            20261221, agents=8, projects=3, overlap_ratio=ratio
        )
        assert actual == ratio
        assert len(membership) == 8
        assert all(projects for projects in membership.values())


def test_planned_bounds_for_full_factorial() -> None:
    bounds = _planned_bounds(
        arrival_modes=["burst", "staggered"],
        service_modes=["uniform", "skewed"],
        ratios=[0.25, 1.0],
        seeds=[20261221, 20261222, 20261223],
        protocols=["minimal_queue_app", "mansio"],
    )
    assert bounds["paired_cells"] == 24
    assert bounds["planned_trials"] == 48
    assert bounds["planned_tasks"] == 48 * 24
    assert bounds["worst_case_attempts"] == 48 * 24 * 2
    assert bounds["worst_case_tokens"] == 48 * 24 * 200


@pytest.mark.parametrize("protocol", ["minimal_queue_app", "mansio"])
@pytest.mark.parametrize(
    ("arrival_mode", "service_mode", "overlap_ratio"),
    [
        ("burst", "uniform", 0.25),
        ("burst", "skewed", 1.0),
        ("staggered", "uniform", 1.0),
        ("staggered", "skewed", 0.25),
    ],
)
def test_fake_model_trial_arrival_and_skew(
    protocol: str,
    arrival_mode: str,
    service_mode: str,
    overlap_ratio: float,
    tmp_path: Path,
    fast_schedule: None,
) -> None:
    trial = _run_trial(
        protocol=protocol,
        seed=20261221,
        overlap_ratio=overlap_ratio,
        arrival_mode=arrival_mode,
        service_mode=service_mode,
        config=_trial_config(),
        work_root=tmp_path,
        trial_index=0,
        generate=_correct_generate,
    )
    m = trial["metrics"]
    assert m["tasks_total"] == 24
    assert m["tasks_verified"] == 24
    assert m["chains_total"] == 12
    assert m["chains_verified"] == 12
    assert m["model_calls"] == 24
    assert m["model_failures"] == 0
    assert m["wrong_results"] == []
    assert m["missing_tasks"] == []
    assert m["unknown_completions"] == []
    assert m["duplicate_completions"] == []
    assert m["duplicate_claim_events"] == []
    assert m["duplicate_done_events"] == []
    assert m["cross_project_claims"] == 0
    assert m["requested_project_mismatches"] == 0
    assert m["dependency_violations"] == []
    assert m["all_tasks_acked"] is True
    assert m["arrival_span_ms"] == (0 if arrival_mode == "burst" else m["arrival_span_ms"])
    if arrival_mode == "staggered":
        assert 130 <= m["arrival_span_ms"] <= 170
    if arrival_mode == "staggered":
        assert any(task["added_rel_ms"] > 0 for task in trial["tasks"])
    assert sum(task["service_hold_ms"] for task in trial["tasks"]) == m["service_hold_total_ms"]
    if service_mode == "skewed":
        assert m["service_hold_nonzero_tasks"] > 0
    else:
        assert m["service_hold_nonzero_tasks"] == 0
    assert all(task["verified"] for task in trial["tasks"])


def test_paired_task_properties_match_across_protocols(
    tmp_path: Path, fast_schedule: None
) -> None:
    trials = {}
    for protocol in ("minimal_queue_app", "mansio"):
        trials[protocol] = _run_trial(
            protocol=protocol,
            seed=20261221,
            overlap_ratio=1.0,
            arrival_mode="staggered",
            service_mode="skewed",
            config=_trial_config(),
            work_root=tmp_path,
            trial_index=0,
            generate=_correct_generate,
        )
    props = {}
    for protocol, trial in trials.items():
        props[protocol] = {
            task["id"]: (task["arrival_ms"], task["service_hold_ms"], task["deps"])
            for task in trial["tasks"]
        }
    assert props["minimal_queue_app"] == props["mansio"]
    assert trials["minimal_queue_app"]["membership"] == trials["mansio"]["membership"]


def test_invalid_model_output_blocks_dependent(tmp_path: Path, fast_schedule: None) -> None:
    def bad_generate(prompt: str, seed: int) -> dict:
        result = _correct_generate(prompt, seed)
        result["content"] = "not an integer"
        return result

    trial = _run_trial(
        protocol="mansio",
        seed=20261221,
        overlap_ratio=0.25,
        arrival_mode="burst",
        service_mode="uniform",
        config=_trial_config(),
        work_root=tmp_path,
        trial_index=0,
        generate=bad_generate,
    )
    m = trial["metrics"]
    assert m["tasks_verified"] == 0
    assert m["invalid_content_tasks"] == 12
    assert m["missing_parent_tasks"] == 12
    assert len(m["wrong_results"]) == 24
    assert m["timed_out"] is True


def test_analyzer_factor_strata_and_interactions(
    tmp_path: Path, fast_schedule: None
) -> None:
    trials = []
    for arrival in ("burst", "staggered"):
        for service in ("uniform", "skewed"):
            for ratio in (0.25, 1.0):
                for protocol in ("minimal_queue_app", "mansio"):
                    trial = _run_trial(
                        protocol=protocol,
                        seed=20261221,
                        overlap_ratio=ratio,
                        arrival_mode=arrival,
                        service_mode=service,
                        config=_trial_config(),
                        work_root=tmp_path,
                        trial_index=len(trials),
                        generate=_correct_generate,
                    )
                    trial["trial_budget"] = {
                        "calls_limit": 48,
                        "tokens_limit": 4800,
                    }
                    trials.append(trial)
    raw = {
        "config": {
            "protocols": ["minimal_queue_app", "mansio"],
            "arrival_modes": ["burst", "staggered"],
            "service_modes": ["uniform", "skewed"],
            "overlap_ratios": [0.25, 1.0],
            "seeds": [20261221],
        },
        "provenance": {"source_commit": "test", "source_dirty": False},
        "global_totals": {"trials_completed": len(trials)},
        "trials": trials,
    }
    metrics, _ = derive_trial_metrics(trials[0])
    assert metrics["wait_p99_ms"] is not None
    assert metrics["within_trial_budget"] is True
    summary = analyze(raw, raw_sha256="abc", boot_samples=50, rng_seed=1)
    assert summary["correctness"]["trials_total"] == 16
    assert summary["correctness"]["trials_all_verified"] == 16
    assert summary["paired_vs_baseline"]["n_pairs"] == 8
    cond = summary["paired_vs_baseline"]["by_condition"]["staggered:skewed:1"]
    assert cond["n_pairs"] == 1
    for interaction in (
        "skewed_minus_uniform",
        "staggered_minus_burst",
        "overlap1_minus_025",
    ):
        assert summary["interaction_contrasts"][interaction]["wait_p99_ms"]["n"] == 4
        assert summary["interaction_contrasts"][interaction]["jain_completions"]["n"] == 4
    assert summary["pooled_wait_ms"]["mansio"]["by_condition"]["burst:uniform:0.25"]["count"] == 24


def test_main_rejects_planned_bounds_before_network(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("dummy", encoding="utf-8")
    with pytest.raises(SystemExit, match="global_max_calls"):
        main([
            "--out", str(tmp_path / "out.json"),
            "--seeds", "20261221",
            "--arrival-modes", "burst",
            "--service-modes", "uniform",
            "--overlap-ratios", "0.25",
            "--protocols", "mansio",
            "--api-key-file", str(key),
            "--global-max-calls", "1",
            "--global-max-tokens", "100000",
        ])


def test_balanced_order_and_outlier_sensitivity_provenance(tmp_path: Path) -> None:
    orders = [
        _balanced_protocol_order(["minimal_queue_app", "mansio"], i)
        for i in range(24)
    ]
    assert sum(o[0] == "minimal_queue_app" for o in orders) == 12
    assert sum(o[0] == "mansio" for o in orders) == 12

    def make_raw(api_p95: float) -> dict:
        trials = []
        for arrival in ("burst", "staggered"):
            for service in ("uniform", "skewed"):
                for ratio in (0.25, 1.0):
                    for protocol in ("minimal_queue_app", "mansio"):
                        for seed in (1, 2):
                            trials.append(
                                {
                                    "arrival_mode": arrival,
                                    "service_mode": service,
                                    "overlap_ratio_requested": ratio,
                                    "seed": seed,
                                    "protocol": protocol,
                                    "metrics": {
                                        "jain_completions": 0.9,
                                        "gini_completions": 0.1,
                                        "wait_p95_ms": 5.0,
                                        "starvation_gap_max_ms": 10.0,
                                        "starvation_gap_mean_ms": 7.0,
                                        "tasks_per_s": 4.0,
                                        "cpu_ms": 50.0,
                                        "tokens_total": 100.0,
                                        "model_api_latency_p95_ms": api_p95,
                                    },
                                    "tasks": [{"wait_ms": 1.0}, {"wait_ms": 2.0}],
                                }
                            )
        return {
            "config": {
                "arrival_modes": ["burst", "staggered"],
                "service_modes": ["uniform", "skewed"],
                "overlap_ratios": [0.25, 1.0],
                "seeds": [1, 2],
            },
            "trials": trials,
        }

    raw = make_raw(1000.0)
    clean = compute_sensitivity(raw, 5000.0, boot_samples=20)
    assert clean["kept_pairs"] == 16
    assert clean["dropped_pairs"] == 0
    assert clean["interaction_contrasts"]["skewed_minus_uniform"]["n_contrast_pairs"] == 8
    assert "wait_p99_ms" in clean["interaction_contrasts"]["staggered_minus_burst"]["metrics"]
    high = make_raw(9000.0)
    dropped = compute_sensitivity(high, 5000.0, boot_samples=20)
    assert dropped["kept_pairs"] == 0
    assert dropped["dropped_pairs"] == 16
    assert dropped["interaction_contrasts"]["skewed_minus_uniform"]["metrics"]["wait_p95_ms"]["n"] == 0
    high_path = tmp_path / "high.json"
    high_path.write_text(json.dumps(high), encoding="utf-8")
    out = tmp_path / "sensitivity.json"
    sensitivity_main([
        "--buttercup", str(high_path),
        "--monolith", str(high_path),
        "--out", str(out),
        "--thresholds-ms", "5000",
    ])
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert len(payload["script_sha256"]) == 64
    assert len(payload["inputs"]["buttercup"]["raw_sha256"]) == 64
    assert payload["hosts"]["buttercup"]["sensitivity"]["5000"]["dropped_pairs"] == 16
