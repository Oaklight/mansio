#!/usr/bin/env python3
"""Summarize the RQ2 overlap-contention scaling study.

Inference unit: paired ``(shape, seed, overlap_ratio)`` cells for
``mansio - minimal_queue_app``. Bootstrap median CIs resample paired cells only
(no task-level pseudoreplication). Per-trial wait P99 and pooled all-task wait
quantiles are reported descriptively.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from research.overlap_fairness.run_matrix import _pct

PAIRED_METRICS = (
    "tasks_verified",
    "oracle_pass_rate",
    "chains_verified",
    "wall_ms",
    "tasks_per_s",
    "cpu_ms",
    "jain_completions",
    "gini_completions",
    "zero_work_agents",
    "wait_p50_ms",
    "wait_p95_ms",
    "wait_p99_ms",
    "wait_max_ms",
    "starvation_gap_max_ms",
    "starvation_gap_mean_ms",
    "model_admission_wait_p95_ms",
    "model_api_latency_p50_ms",
    "model_api_latency_p95_ms",
    "model_call_wall_p50_ms",
    "model_call_wall_p95_ms",
    "tokens_total",
    "tokens_per_verified",
    "model_calls",
    "model_attempts",
    "model_retries",
    "model_failures",
    "token_budget_utilization",
    "call_budget_utilization",
)

DIRECTION = {
    "tasks_verified": "higher",
    "oracle_pass_rate": "higher",
    "chains_verified": "higher",
    "tasks_per_s": "higher",
    "jain_completions": "higher",
    "wall_ms": "lower",
    "cpu_ms": "lower",
    "gini_completions": "lower",
    "zero_work_agents": "lower",
    "wait_p50_ms": "lower",
    "wait_p95_ms": "lower",
    "wait_p99_ms": "lower",
    "wait_max_ms": "lower",
    "starvation_gap_max_ms": "lower",
    "starvation_gap_mean_ms": "lower",
    "model_admission_wait_p95_ms": "lower",
    "model_api_latency_p50_ms": "lower",
    "model_api_latency_p95_ms": "lower",
    "model_call_wall_p50_ms": "lower",
    "model_call_wall_p95_ms": "lower",
    "tokens_total": "lower",
    "tokens_per_verified": "lower",
    "model_calls": "lower",
    "model_attempts": "lower",
    "model_retries": "lower",
    "model_failures": "lower",
    "token_budget_utilization": "lower",
    "call_budget_utilization": "lower",
}

COUNT_FIELDS = (
    "tasks_total",
    "tasks_verified",
    "chains_total",
    "chains_verified",
    "model_calls",
    "model_attempts",
    "tokens_total",
    "model_failures",
    "model_retries",
    "invalid_content_tasks",
    "missing_parent_tasks",
    "cross_project_claims",
    "requested_project_mismatches",
)

LIST_FAILURE_FIELDS = (
    "wrong_results",
    "missing_tasks",
    "unknown_completions",
    "duplicate_completions",
    "duplicate_claim_events",
    "duplicate_done_events",
    "done_errors",
    "dependency_violations",
    "dependency_order_overlaps",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _stats(values: Sequence[float]) -> dict[str, Any]:
    nums = [float(v) for v in values if v is not None]
    if not nums:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None}
    return {
        "n": len(nums),
        "mean": round(statistics.fmean(nums), 4),
        "median": round(float(statistics.median(nums)), 4),
        "min": round(min(nums), 4),
        "max": round(max(nums), 4),
    }


def _bootstrap_median_ci(
    values: Sequence[float], *, rng_seed: int, samples: int
) -> dict[str, Any]:
    n = len(values)
    if n == 0:
        return {"samples": samples, "low": None, "high": None}
    if n == 1:
        return {
            "samples": samples,
            "low": round(values[0], 6),
            "high": round(values[0], 6),
        }
    rng = random.Random(rng_seed)
    medians = []
    for _ in range(samples):
        draw = [values[rng.randrange(n)] for _ in range(n)]
        medians.append(float(statistics.median(draw)))
    medians.sort()
    lo = medians[max(0, int(0.025 * len(medians)) - 1)]
    hi = medians[min(len(medians) - 1, int(0.975 * len(medians)))]
    return {"samples": samples, "low": round(lo, 6), "high": round(hi, 6)}


def _metric_value(metrics: dict[str, Any], key: str) -> float | None:
    value = metrics.get(key)
    if isinstance(value, list):
        return float(len(value))
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def derive_trial_metrics(trial: dict[str, Any]) -> tuple[dict[str, Any], list[float]]:
    metrics = dict(trial["metrics"])
    waits = [
        float(task["wait_ms"])
        for task in trial.get("tasks", [])
        if task.get("wait_ms") is not None
    ]
    metrics["wait_p99_ms"] = _pct(waits, 99)
    metrics["wait_max_ms"] = round(max(waits), 4) if waits else None
    budget = trial.get("trial_budget", {})
    calls_limit = int(budget.get("calls_limit", 0) or 0)
    tokens_limit = int(budget.get("tokens_limit", 0) or 0)
    metrics["trial_call_limit"] = calls_limit
    metrics["trial_token_limit"] = tokens_limit
    metrics["call_budget_utilization"] = (
        round(metrics["model_attempts"] / calls_limit, 6) if calls_limit else None
    )
    metrics["token_budget_utilization"] = (
        round(metrics["tokens_total"] / tokens_limit, 6) if tokens_limit else None
    )
    metrics["within_trial_budget"] = bool(
        calls_limit
        and tokens_limit
        and metrics["model_attempts"] <= calls_limit
        and metrics["tokens_total"] <= tokens_limit
    )
    return metrics, waits


def _summarize_trials(
    trials: Sequence[tuple[dict[str, Any], dict[str, Any]]],
) -> dict[str, Any]:
    totals: dict[str, Any] = {field: 0 for field in COUNT_FIELDS}
    for field in LIST_FAILURE_FIELDS:
        totals[field] = 0
    totals["dependency_order_overlaps"] = 0
    totals["trials"] = len(trials)
    totals["trials_all_verified"] = 0
    totals["trials_within_budget"] = 0
    for _, metrics in trials:
        for field in COUNT_FIELDS:
            totals[field] += int(metrics.get(field, 0) or 0)
        for field in LIST_FAILURE_FIELDS:
            value = metrics.get(field, [])
            totals[field] += len(value) if isinstance(value, list) else int(value or 0)
        totals["trials_all_verified"] += int(
            metrics.get("tasks_verified") == metrics.get("tasks_total")
            and metrics.get("chains_verified") == metrics.get("chains_total")
        )
        totals["trials_within_budget"] += int(bool(metrics.get("within_trial_budget")))
    metric_stats = {}
    for key in PAIRED_METRICS:
        values = [
            _metric_value(metrics, key)
            for _, metrics in trials
            if _metric_value(metrics, key) is not None
        ]
        metric_stats[key] = _stats(values)
    return {"trials": len(trials), "totals": totals, "metrics": metric_stats}


def _pooled_waits(trials: Sequence[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    waits: list[float] = []
    for trial, _ in trials:
        for task in trial.get("tasks", []):
            if task.get("wait_ms") is not None:
                waits.append(float(task["wait_ms"]))
    return {
        "count": len(waits),
        "p50_ms": _pct(waits, 50),
        "p95_ms": _pct(waits, 95),
        "p99_ms": _pct(waits, 99),
        "max_ms": round(max(waits), 4) if waits else None,
    }


def _paired_stats(
    pairs: Sequence[tuple[dict[str, Any], dict[str, Any]]],
    *,
    boot_samples: int,
    rng_seed: int,
) -> dict[str, Any]:
    per_metric: dict[str, Any] = {}
    for key in PAIRED_METRICS:
        deltas: list[float] = []
        for baseline, mansio in pairs:
            b = _metric_value(baseline, key)
            m = _metric_value(mansio, key)
            if b is not None and m is not None:
                deltas.append(m - b)
        if not deltas:
            per_metric[key] = {
                "n": 0,
                "mean_delta": None,
                "median_delta": None,
                "min_delta": None,
                "max_delta": None,
                "bootstrap_95_ci_median": {"samples": boot_samples, "low": None, "high": None},
                "favors_mansio": 0,
                "favors_baseline": 0,
                "ties": 0,
            }
            continue
        median_delta = float(statistics.median(deltas))
        direction = DIRECTION[key]
        favors_mansio = 0
        favors_baseline = 0
        ties = 0
        for delta in deltas:
            if delta == 0:
                ties += 1
            elif (direction == "higher" and delta > 0) or (
                direction == "lower" and delta < 0
            ):
                favors_mansio += 1
            else:
                favors_baseline += 1
        per_metric[key] = {
            "n": len(deltas),
            "mean_delta": round(statistics.fmean(deltas), 4),
            "median_delta": round(median_delta, 4),
            "min_delta": round(min(deltas), 4),
            "max_delta": round(max(deltas), 4),
            "bootstrap_95_ci_median": _bootstrap_median_ci(
                deltas, rng_seed=rng_seed, samples=boot_samples
            ),
            "favors_mansio": favors_mansio,
            "favors_baseline": favors_baseline,
            "ties": ties,
        }
    return {"n_pairs": len(pairs), "metrics": per_metric}


def analyze(
    raw: dict[str, Any],
    *,
    raw_sha256: str,
    boot_samples: int = 5000,
    rng_seed: int = 20261221,
) -> dict[str, Any]:
    protocols = list(raw["config"]["protocols"])
    shape_names = [shape["name"] for shape in raw["config"]["shapes"]]
    ratios = [float(r) for r in raw["config"]["overlap_ratios"]]

    enriched: list[tuple[dict[str, Any], dict[str, Any], list[float]]] = []
    by_protocol_trials: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {
        p: [] for p in protocols
    }
    cells: dict[tuple[str, int, float], dict[str, dict[str, Any]]] = {}
    for trial in raw.get("trials", []):
        metrics, waits = derive_trial_metrics(trial)
        protocol = str(trial["protocol"])
        shape = str(trial["shape"])
        seed = int(trial["seed"])
        ratio = float(trial["overlap_ratio_requested"])
        enriched.append((trial, metrics, waits))
        by_protocol_trials.setdefault(protocol, []).append((trial, metrics))
        cells.setdefault((shape, seed, ratio), {})[protocol] = metrics

    per_protocol: dict[str, Any] = {}
    pooled_wait: dict[str, Any] = {}
    for protocol in protocols:
        p_trials = by_protocol_trials.get(protocol, [])
        entry: dict[str, Any] = _summarize_trials(p_trials)
        by_shape: dict[str, Any] = {}
        pooled_protocol: dict[str, Any] = {}
        for shape in shape_names:
            s_trials = [pair for pair in p_trials if str(pair[0]["shape"]) == shape]
            if not s_trials:
                continue
            s_entry: dict[str, Any] = _summarize_trials(s_trials)
            s_ratios: dict[str, Any] = {}
            s_pooled: dict[str, Any] = {"by_ratio": {}}
            for ratio in ratios:
                r_trials = [
                    pair
                    for pair in s_trials
                    if float(pair[0]["overlap_ratio_requested"]) == ratio
                ]
                if not r_trials:
                    continue
                rkey = f"{ratio:g}"
                s_ratios[rkey] = _summarize_trials(r_trials)
                s_pooled["by_ratio"][rkey] = _pooled_waits(r_trials)
            s_entry["by_ratio"] = s_ratios
            s_pooled["all"] = _pooled_waits(s_trials)
            s_entry["pooled_wait_ms"] = s_pooled
            by_shape[shape] = s_entry
        entry["by_shape"] = by_shape
        pooled_protocol["by_shape"] = {
            shape: by_shape[shape]["pooled_wait_ms"] for shape in by_shape
        }
        pooled_protocol["all"] = _pooled_waits(p_trials)
        per_protocol[protocol] = entry
        pooled_wait[protocol] = pooled_protocol

    baseline_name = "minimal_queue_app"
    mansio_name = "mansio"
    paired_out: dict[str, Any] = {}
    if baseline_name in protocols and mansio_name in protocols:
        all_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        pair_rows: list[tuple[str, int, float, dict[str, Any], dict[str, Any]]] = []
        for (shape, seed, ratio), cell in sorted(cells.items()):
            if baseline_name in cell and mansio_name in cell:
                b = cell[baseline_name]
                m = cell[mansio_name]
                all_pairs.append((b, m))
                pair_rows.append((shape, seed, ratio, b, m))
        paired_out = {
            "definition": "mansio - minimal_queue_app; paired (shape, seed, overlap_ratio) cells",
            "metrics": _paired_stats(
                all_pairs, boot_samples=boot_samples, rng_seed=rng_seed
            )["metrics"],
            "n_pairs": len(all_pairs),
            "by_shape": {},
            "by_ratio": {},
            "by_shape_ratio": {},
        }
        for shape in shape_names:
            pairs = [(b, m) for s, _, _, b, m in pair_rows if s == shape]
            if pairs:
                paired_out["by_shape"][shape] = _paired_stats(
                    pairs,
                    boot_samples=boot_samples,
                    rng_seed=rng_seed + len(paired_out["by_shape"]) + 1,
                )
        for ratio in ratios:
            pairs = [(b, m) for _, _, r, b, m in pair_rows if r == ratio]
            if pairs:
                paired_out["by_ratio"][f"{ratio:g}"] = _paired_stats(
                    pairs,
                    boot_samples=boot_samples,
                    rng_seed=rng_seed + int(ratio * 1000) + 17,
                )
        for shape in shape_names:
            for ratio in ratios:
                pairs = [
                    (b, m)
                    for s, _, r, b, m in pair_rows
                    if s == shape and r == ratio
                ]
                if pairs:
                    paired_out["by_shape_ratio"][f"{shape}:{ratio:g}"] = _paired_stats(
                        pairs,
                        boot_samples=boot_samples,
                        rng_seed=rng_seed + len(paired_out["by_shape_ratio"]) + 101,
                    )

    correctness = {
        "trials_total": len(enriched),
        "trials_all_verified": sum(
            1
            for _, m, _ in enriched
            if m.get("tasks_verified") == m.get("tasks_total")
            and m.get("chains_verified") == m.get("chains_total")
        ),
        "tasks_verified_total": sum(int(m.get("tasks_verified", 0)) for _, m, _ in enriched),
        "tasks_total": sum(int(m.get("tasks_total", 0)) for _, m, _ in enriched),
        "chains_verified_total": sum(
            int(m.get("chains_verified", 0)) for _, m, _ in enriched
        ),
        "chains_total": sum(int(m.get("chains_total", 0)) for _, m, _ in enriched),
        "model_failures_total": sum(int(m.get("model_failures", 0)) for _, m, _ in enriched),
        "model_retries_total": sum(int(m.get("model_retries", 0)) for _, m, _ in enriched),
        "invalid_content_tasks_total": sum(
            int(m.get("invalid_content_tasks", 0)) for _, m, _ in enriched
        ),
        "missing_parent_tasks_total": sum(
            int(m.get("missing_parent_tasks", 0)) for _, m, _ in enriched
        ),
        "cross_project_claims_total": sum(
            int(m.get("cross_project_claims", 0)) for _, m, _ in enriched
        ),
        "requested_project_mismatches_total": sum(
            int(m.get("requested_project_mismatches", 0)) for _, m, _ in enriched
        ),
        "wrong_results_total": sum(
            len(m.get("wrong_results", [])) for _, m, _ in enriched
        ),
        "missing_tasks_total": sum(
            len(m.get("missing_tasks", [])) for _, m, _ in enriched
        ),
        "unknown_completions_total": sum(
            len(m.get("unknown_completions", [])) for _, m, _ in enriched
        ),
        "duplicate_completions_total": sum(
            len(m.get("duplicate_completions", [])) for _, m, _ in enriched
        ),
        "duplicate_claim_events_total": sum(
            len(m.get("duplicate_claim_events", [])) for _, m, _ in enriched
        ),
        "duplicate_done_events_total": sum(
            len(m.get("duplicate_done_events", [])) for _, m, _ in enriched
        ),
        "done_errors_total": sum(len(m.get("done_errors", [])) for _, m, _ in enriched),
        "dependency_violations_total": sum(
            len(m.get("dependency_violations", [])) for _, m, _ in enriched
        ),
        "dependency_order_overlaps_total": sum(
            len(m.get("dependency_order_overlaps", [])) for _, m, _ in enriched
        ),
        "trials_within_budget": sum(
            1 for _, m, _ in enriched if m.get("within_trial_budget")
        ),
        "cost_usd": None,
    }
    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "raw_artifact_sha256": raw_sha256,
        "provenance": raw.get("provenance", {}),
        "config": raw.get("config", {}),
        "global_totals": raw.get("global_totals", {}),
        "correctness": correctness,
        "per_protocol": per_protocol,
        "pooled_wait_ms": pooled_wait,
        "paired_vs_baseline": paired_out,
        "inference_caveats": [
            "Paired cells are (shape, seed, overlap_ratio); task-level values are not treated as independent.",
            "Bootstrap median CIs resample paired cells with 5,000 draws and are descriptive.",
            "Three seeds per shape x ratio; few paired cells per stratum; shared provider/gateway variance.",
            "Two-stage arithmetic oracle is not SWE agent quality; local SQLite WAL reference backend only.",
            "No dollar price exposed by gateway; cost_usd is null and tokens/calls are cost proxies.",
            "Task wait P95/P99 per trial has 8-48 task observations depending on shape; pooled all-task quantiles are also reported descriptively.",
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--in",
        dest="raw_in",
        type=Path,
        default=Path("research/overlap_contention/results/contention.json"),
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("research/overlap_contention/results/contention_summary.json"),
    )
    parser.add_argument("--boot-samples", type=int, default=5000)
    parser.add_argument("--rng-seed", type=int, default=20261221)
    args = parser.parse_args(argv)
    raw = json.loads(args.raw_in.read_text(encoding="utf-8"))
    raw_sha = _sha256_file(args.raw_in)
    summary = analyze(
        raw,
        raw_sha256=raw_sha,
        boot_samples=args.boot_samples,
        rng_seed=args.rng_seed,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {args.out} raw_sha256={raw_sha}")
    for proto, pdata in summary["per_protocol"].items():
        for shape, sdata in pdata["by_shape"].items():
            for ratio, rdata in sdata["by_ratio"].items():
                m = rdata["metrics"]
                print(
                    f"{proto:18s} {shape:6s} ratio={ratio:>4s} trials={rdata['trials']:2d} "
                    f"jain={m['jain_completions']['median']} gini={m['gini_completions']['median']} "
                    f"wait95={m['wait_p95_ms']['median']} wait99={m['wait_p99_ms']['median']} "
                    f"starve={m['starvation_gap_max_ms']['median']} cpu={m['cpu_ms']['median']} "
                    f"tasks/s={m['tasks_per_s']['median']} tokens={m['tokens_total']['median']}"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
