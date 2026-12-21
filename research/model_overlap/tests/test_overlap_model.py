from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from research.model_overlap.analyze import analyze
from research.model_overlap.run_overlap_model import (
    _balanced_protocol_order,
    _run_trial,
    main,
)
from research.model_overlap.workload import (
    build_prompt,
    build_workload,
    membership_for_overlap,
    parse_exact_integer,
)


def _correct_generate(prompt: str, seed: int) -> dict:
    match = re.search(
        r"Compute \((\d+) \* (\d+) \+ (\d+)\) mod (\d+)\.", prompt
    )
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


def test_model_workload_oracle_and_strict_parser() -> None:
    tasks = build_workload(20261221, projects=3, chains=2, stages=2)
    assert len(tasks) == 12
    by_id = {t.id: t for t in tasks}
    assert all(dep in by_id for t in tasks for dep in t.deps)
    assert len([t for t in tasks if t.stage == 0]) == 6
    assert len([t for t in tasks if t.stage == 1]) == 6
    for t in tasks:
        assert parse_exact_integer(str(t.expected)) == t.expected
        assert parse_exact_integer(f" {t.expected} ") == t.expected
        assert parse_exact_integer(f"The answer is {t.expected}") is None
        assert parse_exact_integer("not-a-number") is None
        if t.stage == 0:
            prompt = build_prompt(t.payload, None)
            assert re.fullmatch(
                r"Compute \(\d+ \* \d+ \+ \d+\) mod \d+\. Reply with only the integer result\.",
                prompt,
            )
        else:
            prev = by_id[t.payload["prev_task"]]
            prompt = build_prompt(t.payload, prev.expected)
            assert f"Compute ({prev.expected} * {t.payload['mul']} + {t.payload['add']}) mod 101." in prompt
    assert build_workload(20261221, projects=3, chains=2, stages=2) == tasks
    assert build_workload(20261222, projects=3, chains=2, stages=2) != tasks


def test_membership_varying_overlap_ratios_balanced() -> None:
    for ratio, expected_multi in ((0.25, 2), (0.5, 4), (1.0, 8)):
        membership, actual = membership_for_overlap(20261221, overlap_ratio=ratio)
        assert actual == pytest.approx(expected_multi / 8)
        counts = [len(v) for v in membership.values()]
        assert counts.count(2) == expected_multi
        assert counts.count(1) == 8 - expected_multi
        project_counts = {
            f"p{p}": sum(1 for v in membership.values() if f"p{p}" in v)
            for p in range(3)
        }
        assert min(project_counts.values()) >= 1
        assert max(project_counts.values()) - min(project_counts.values()) <= 1
        assert sorted(membership) == [f"a{i}" for i in range(8)]
    membership2, actual2 = membership_for_overlap(20261222, overlap_ratio=0.5)
    assert actual2 == 0.5
    assert membership2 != membership_for_overlap(20261221, overlap_ratio=0.5)[0]


@pytest.mark.parametrize("protocol", ["minimal_queue_app", "mansio"])
def test_fake_model_overlap_trial_exact_oracle(protocol: str, tmp_path: Path) -> None:
    config = {
        "projects": 3,
        "agents": 4,
        "chains": 1,
        "stages": 2,
        "lease_ms": 5000,
        "max_attempts": 3,
        "timeout_s": 10.0,
        "drain_idle_s": 0.05,
    }
    trial = _run_trial(
        protocol=protocol,
        seed=20261221,
        overlap_ratio=0.5,
        config=config,
        work_root=tmp_path,
        trial_index=0,
        generate=_correct_generate,
    )
    m = trial["metrics"]
    assert m["tasks_total"] == 6
    assert m["tasks_verified"] == 6
    assert m["chains_total"] == 3
    assert m["chains_verified"] == 3
    assert m["oracle_pass_rate"] == 1.0
    assert m["wrong_results"] == []
    assert m["missing_tasks"] == []
    assert m["duplicate_completions"] == []
    assert m["cross_project_claims"] == 0
    assert m["requested_project_mismatches"] == 0
    assert m["dependency_violations"] == []
    assert m["model_calls"] == 6
    assert m["model_attempts"] == 6
    assert m["model_failures"] == 0
    assert m["invalid_content_tasks"] == 0
    assert m["missing_parent_tasks"] == 0
    assert m["tokens_total"] == 6 * 24
    assert m["tokens_per_verified"] == 24.0
    assert m["cost_usd"] is None
    assert m["all_tasks_acked"] is True
    assert all(
        row["verified"]
        and row["outcome"] == row["expected"]
        and row["model"]["call_ok"]
        for row in trial["tasks"]
    )


def test_invalid_model_output_fails_oracle_and_blocks_dependent(
    tmp_path: Path,
) -> None:
    def bad_generate(prompt: str, seed: int) -> dict:
        result = _correct_generate(prompt, seed)
        result["content"] = "not an integer"
        return result

    config = {
        "projects": 1,
        "agents": 1,
        "chains": 1,
        "stages": 2,
        "lease_ms": 5000,
        "max_attempts": 3,
        "timeout_s": 10.0,
        "drain_idle_s": 0.05,
    }
    trial = _run_trial(
        protocol="minimal_queue_app",
        seed=20261221,
        overlap_ratio=0.0,
        config=config,
        work_root=tmp_path,
        trial_index=0,
        generate=bad_generate,
    )
    m = trial["metrics"]
    assert m["tasks_verified"] == 0
    assert m["invalid_content_tasks"] == 1
    assert m["missing_parent_tasks"] == 1
    assert m["model_calls"] == 1
    assert len(m["wrong_results"]) == 2
    assert len(m["missing_tasks"]) == 0


def test_analyze_pairs_cells_without_task_pseudoreplication() -> None:
    def trial(protocol: str, seed: int, ratio: float, verified: int, jain: float) -> dict:
        metrics = {
            "tasks_total": 6,
            "tasks_completed": 6,
            "tasks_verified": verified,
            "oracle_pass_rate": verified / 6,
            "chains_total": 3,
            "chains_verified": 3 if verified == 6 else 0,
            "wrong_results": [],
            "missing_tasks": [],
            "unknown_completions": [],
            "duplicate_completions": [],
            "duplicate_claim_events": [],
            "duplicate_done_events": [],
            "cross_project_claims": 0,
            "requested_project_mismatches": 0,
            "dependency_violations": [],
            "dependency_order_overlaps": [],
            "done_errors": [],
            "wall_ms": 100.0,
            "setup_ms": 1.0,
            "worker_startup_ms": 1.0,
            "cpu_ms": 20.0,
            "tasks_per_s": 60.0,
            "jain_completions": jain,
            "gini_completions": 1.0 - jain,
            "zero_work_agents": 0,
            "min_completions": 1,
            "max_completions": 2,
            "wait_count": 6,
            "wait_p50_ms": 1.0,
            "wait_p95_ms": 2.0,
            "wait_max_ms": 3.0,
            "starvation_gap_max_ms": 10.0,
            "starvation_gap_mean_ms": 5.0,
            "model_calls": 6,
            "model_attempts": 6,
            "model_retries": 0,
            "model_failures": 0,
            "invalid_content_tasks": 0,
            "missing_parent_tasks": 0,
            "model_http_status_counts": {"200": 6},
            "model_error_type_counts": {},
            "model_api_latency_count": 6,
            "model_api_latency_p50_ms": 10.0,
            "model_api_latency_p95_ms": 15.0,
            "model_call_wall_p50_ms": 10.5,
            "model_call_wall_p95_ms": 16.0,
            "model_admission_wait_p95_ms": 0.5,
            "tokens_prompt": 60,
            "tokens_completion": 60,
            "tokens_reasoning": 24,
            "tokens_total": 120,
            "tokens_per_verified": 20.0,
            "calls_per_verified": 1.0,
            "cost_usd": None,
            "cost_note": "unavailable",
            "snapshot": {"dead_letters": 0, "redelivered_tasks": 0},
            "all_tasks_acked": True,
            "timed_out": verified < 6,
        }
        return {
            "trial_index": 0,
            "protocol": protocol,
            "seed": seed,
            "overlap_ratio_requested": ratio,
            "overlap_ratio_actual": ratio,
            "metrics": metrics,
        }

    raw = {
        "provenance": {"source_commit": "abc", "source_dirty": False},
        "host": {"hostname": "test"},
        "gateway": {},
        "preflight": {"ok": True},
        "config": {"protocols": ["minimal_queue_app", "mansio"], "seeds": [1, 2]},
        "global_totals": {},
        "trials": [
            trial("minimal_queue_app", 1, 0.5, 6, 0.80),
            trial("mansio", 1, 0.5, 6, 0.95),
            trial("minimal_queue_app", 2, 1.0, 6, 0.85),
            trial("mansio", 2, 1.0, 6, 0.97),
        ],
    }
    summary = analyze(raw, raw_sha256="deadbeef", boot_samples=100, rng_seed=1)
    paired = summary["paired_vs_mansio"]["minimal_queue_app"]["metrics"]
    assert paired["jain_completions"]["n_pairs"] == 2
    assert paired["jain_completions"]["median_delta"] == pytest.approx(0.135, abs=1e-6)
    assert paired["jain_completions"]["favors_mansio"] == 2
    assert summary["per_protocol"]["mansio"]["totals"]["tasks_verified"] == 12
    assert summary["per_overlap_ratio"]["0.5"]["mansio"]["tasks_verified_total"] == 6
    assert "cost_usd" in summary["per_protocol"]["mansio"]["totals"]
    assert json.dumps(summary).find("api_key") == -1


def test_balanced_protocol_order_covers_cells() -> None:
    orders = [
        _balanced_protocol_order(["minimal_queue_app", "mansio"], i)
        for i in range(9)
    ]
    assert sum(order[0] == "minimal_queue_app" for order in orders) == 5
    assert sum(order[0] == "mansio" for order in orders) == 4
    assert all(sorted(order) == ["mansio", "minimal_queue_app"] for order in orders)


def test_main_rejects_workload_with_fewer_roots_than_agents(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="projects \\* chains must be >= agents"):
        main([
            "--out", str(tmp_path / "unused.json"),
            "--agents", "8",
            "--projects", "3",
            "--chains", "2",
        ])
