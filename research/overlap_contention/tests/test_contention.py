from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from research.model_overlap.run_overlap_model import _balanced_protocol_order, _run_trial
from research.overlap_contention.analyze_contention import analyze, derive_trial_metrics
from research.overlap_contention.run_contention import _planned_bounds, main
from research.overlap_contention.shapes import SHAPES, get_shape, shape_payload, validate_shape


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


def _trial_config(shape) -> dict:
    return {
        "shape": shape.name,
        "label": shape.label,
        "projects": shape.projects,
        "agents": shape.agents,
        "chains": shape.chains,
        "stages": shape.stages,
        "lease_ms": 5000,
        "max_attempts": 3,
        "timeout_s": 10.0,
        "drain_idle_s": 0.05,
    }


def test_shapes_cover_scale_depth_and_overlap_requirements() -> None:
    assert set(SHAPES) == {"small", "medium", "wide", "large"}
    expected = {
        "small": (4, 2, 2, 2, 8),
        "medium": (8, 3, 4, 2, 24),
        "wide": (8, 3, 8, 2, 48),
        "large": (12, 4, 4, 2, 32),
    }
    for name, (agents, projects, chains, stages, tasks) in expected.items():
        shape = get_shape(name)
        validate_shape(shape)
        payload = shape_payload(shape)
        assert (shape.agents, shape.projects, shape.chains, shape.stages) == (
            agents,
            projects,
            chains,
            stages,
        )
        assert shape.tasks == tasks
        assert shape.roots >= shape.agents
        assert payload["roots"] == projects * chains
    assert get_shape("wide").roots > get_shape("medium").roots
    assert get_shape("wide").tasks_per_agent > get_shape("medium").tasks_per_agent
    assert get_shape("large").projects > get_shape("medium").projects


def test_validate_shape_rejects_forced_fairness_workload() -> None:
    bad = SHAPES["medium"].__class__(
        name="bad", agents=8, projects=3, chains=2, stages=2, label="bad"
    )
    with pytest.raises(ValueError, match="root chains"):
        validate_shape(bad)
    with pytest.raises(ValueError, match="unknown shape"):
        get_shape("nope")


def test_planned_bounds_and_protocol_order_balance() -> None:
    shapes = [get_shape(name) for name in ("small", "medium", "wide", "large")]
    bounds = _planned_bounds(
        shapes=shapes,
        seeds=[20261221, 20261222, 20261223],
        ratios=[0.25, 1.0],
        protocols=["minimal_queue_app", "mansio"],
        call_multiplier=2,
        tokens_per_task=200,
    )
    assert bounds["planned_trials"] == 48
    assert bounds["planned_tasks"] == 1344
    assert bounds["worst_case_attempts"] == 2688
    assert bounds["worst_case_tokens"] == 268800
    # Every shape has 12 cells (3 seeds x 2 ratios x 2 protocols): alternating order is 6/6.
    for offset in range(0, 48, 12):
        orders = [
            _balanced_protocol_order(["minimal_queue_app", "mansio"], i)
            for i in range(offset, offset + 12)
        ]
        assert sum(o[0] == "minimal_queue_app" for o in orders) == 6
        assert sum(o[0] == "mansio" for o in orders) == 6


@pytest.mark.parametrize("shape_name", ["small", "medium", "wide", "large"])
@pytest.mark.parametrize("protocol", ["minimal_queue_app", "mansio"])
def test_fake_model_exact_oracle_all_shapes(
    shape_name: str, protocol: str, tmp_path: Path
) -> None:
    shape = get_shape(shape_name)
    trial = _run_trial(
        protocol=protocol,
        seed=20261221,
        overlap_ratio=0.25,
        config=_trial_config(shape),
        work_root=tmp_path,
        trial_index=0,
        generate=_correct_generate,
    )
    m = trial["metrics"]
    assert m["tasks_total"] == shape.tasks
    assert m["tasks_verified"] == shape.tasks
    assert m["chains_total"] == shape.roots
    assert m["chains_verified"] == shape.roots
    assert m["model_calls"] == shape.tasks
    assert m["model_failures"] == 0
    assert m["wrong_results"] == []
    assert m["missing_tasks"] == []
    assert m["unknown_completions"] == []
    assert m["duplicate_completions"] == []
    assert m["cross_project_claims"] == 0
    assert m["requested_project_mismatches"] == 0
    assert m["dependency_violations"] == []
    assert m["all_tasks_acked"] is True
    assert all(row["verified"] for row in trial["tasks"])


def test_analyzer_p99_pooled_waits_budget_and_pairs(tmp_path: Path) -> None:
    shape = get_shape("small")
    config = _trial_config(shape)
    trials = []
    for seed in (20261221, 20261222):
        for protocol in ("minimal_queue_app", "mansio"):
            trial = _run_trial(
                protocol=protocol,
                seed=seed,
                overlap_ratio=0.25,
                config=config,
                work_root=tmp_path,
                trial_index=len(trials),
                generate=_correct_generate,
            )
            trial["shape"] = "small"
            trial["trial_budget"] = {"calls_limit": shape.tasks * 2, "tokens_limit": shape.tasks * 200}
            trials.append(trial)
    raw = {
        "config": {
            "protocols": ["minimal_queue_app", "mansio"],
            "overlap_ratios": [0.25],
            "shapes": [shape_payload(shape)],
            "seeds": [20261221, 20261222],
        },
        "provenance": {"source_commit": "test", "source_dirty": False},
        "global_totals": {"trials_completed": 4, "model_attempts": 32, "tokens_total": 768},
        "trials": trials,
    }
    metrics, waits = derive_trial_metrics(trials[0])
    assert len(waits) == shape.tasks
    assert metrics["wait_p99_ms"] is not None
    assert metrics["within_trial_budget"] is True
    summary = analyze(raw, raw_sha256="abc", boot_samples=50, rng_seed=1)
    assert summary["correctness"]["trials_all_verified"] == 4
    assert summary["correctness"]["tasks_verified_total"] == 32
    assert summary["paired_vs_baseline"]["n_pairs"] == 2
    assert summary["pooled_wait_ms"]["mansio"]["all"]["count"] == 16
    assert summary["pooled_wait_ms"]["mansio"]["by_shape"]["small"]["all"]["p99_ms"] is not None
    assert summary["per_protocol"]["mansio"]["by_shape"]["small"]["by_ratio"]["0.25"]["metrics"]["wait_p99_ms"]["median"] is not None
    assert summary["paired_vs_baseline"]["by_shape_ratio"]["small:0.25"]["n_pairs"] == 2
    assert summary["paired_vs_baseline"]["by_shape"]["small"]["n_pairs"] == 2
    assert summary["paired_vs_baseline"]["by_ratio"]["0.25"]["n_pairs"] == 2
    assert summary["correctness"]["trials_within_budget"] == 4


def test_main_rejects_planned_budget_exceeded_without_network(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("dummy", encoding="utf-8")
    with pytest.raises(SystemExit, match="global_max_calls"):
        main([
            "--out", str(tmp_path / "out.json"),
            "--shapes", "small",
            "--seeds", "20261221",
            "--overlap-ratios", "0.25",
            "--protocols", "mansio",
            "--api-key-file", str(key),
            "--global-max-calls", "1",
            "--global-max-tokens", "100000",
        ])


def test_membership_has_no_zero_work_agents_for_all_shapes_ratios() -> None:
    from research.model_overlap.workload import membership_for_overlap

    for shape in SHAPES.values():
        for ratio in (0.25, 1.0):
            membership, actual = membership_for_overlap(
                20261221,
                agents=shape.agents,
                projects=shape.projects,
                overlap_ratio=ratio,
            )
            assert len(membership) == shape.agents
            assert actual == ratio
            assert all(projects for projects in membership.values())
            project_roots = {f"p{p}": shape.chains for p in range(shape.projects)}
            assert shape.projects * shape.chains >= len(membership)
            assert len(project_roots) == shape.projects


def test_zero_work_absent_with_simulated_model_latency(tmp_path: Path) -> None:
    def slow_generate(prompt: str, seed: int) -> dict:
        # Keep work long enough that all worker threads start before the
        # queue drains on loaded CI runners.
        time.sleep(0.1)
        return _correct_generate(prompt, seed)

    for shape in SHAPES.values():
        config = _trial_config(shape)
        for ratio in (0.25, 1.0):
            for protocol in ("minimal_queue_app", "mansio"):
                trial = _run_trial(
                    protocol=protocol,
                    seed=20261221,
                    overlap_ratio=ratio,
                    config=config,
                    work_root=tmp_path,
                    trial_index=0,
                    generate=slow_generate,
                )
                m = trial["metrics"]
                assert m["tasks_verified"] == shape.tasks
                assert m["zero_work_agents"] == 0
