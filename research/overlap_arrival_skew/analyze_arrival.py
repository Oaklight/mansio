#!/usr/bin/env python3
"""Summarize the RQ2 arrival/skew/overlap discrimination experiment.

Paired unit: (arrival_mode, service_mode, overlap_ratio, seed) cell for
mansio - minimal_queue_app. Interaction contrasts compare paired deltas across
factor levels (skewed - uniform, staggered - burst, overlap 1.0 - 0.25) using
descriptive bootstrap median CIs over paired contrast draws.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from research.model_overlap.analyze import (
    _bootstrap_median_ci,
    _metric_value,
    _sha256_file,
    _stats,
)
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
    "model_service_wall_p50_ms",
    "model_service_wall_p95_ms",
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
    "model_service_wall_p50_ms": "lower",
    "model_service_wall_p95_ms": "lower",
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


def _paired_metric_stats(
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


def _contrast_stats(
    contrasts: dict[str, list[float]],
    *,
    boot_samples: int,
    rng_seed: int,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for idx, (key, values) in enumerate(sorted(contrasts.items())):
        if not values:
            out[key] = {
                "n": 0,
                "mean": None,
                "median": None,
                "bootstrap_95_ci_median": {"samples": boot_samples, "low": None, "high": None},
                "favors_mansio": 0,
                "favors_baseline": 0,
                "ties": 0,
            }
            continue
        direction = DIRECTION[key]
        favors_m = sum(
            1
            for v in values
            if (direction == "higher" and v > 0) or (direction == "lower" and v < 0)
        )
        favors_b = sum(
            1
            for v in values
            if (direction == "higher" and v < 0) or (direction == "lower" and v > 0)
        )
        ties = len(values) - favors_m - favors_b
        out[key] = {
            "n": len(values),
            "mean": round(statistics.fmean(values), 4),
            "median": round(float(statistics.median(values)), 4),
            "min": round(min(values), 4),
            "max": round(max(values), 4),
            "bootstrap_95_ci_median": _bootstrap_median_ci(
                values, rng_seed=rng_seed + idx + 1, samples=boot_samples
            ),
            "favors_mansio": favors_m,
            "favors_baseline": favors_b,
            "ties": ties,
        }
    return out


def analyze(
    raw: dict[str, Any],
    *,
    raw_sha256: str,
    boot_samples: int = 5000,
    rng_seed: int = 20261221,
) -> dict[str, Any]:
    cfg = raw["config"]
    protocols = list(cfg["protocols"])
    arrivals = list(cfg["arrival_modes"])
    services = list(cfg["service_modes"])
    ratios = [float(r) for r in cfg["overlap_ratios"]]
    seeds = [int(s) for s in cfg["seeds"]]

    enriched: list[tuple[dict[str, Any], dict[str, Any], list[float]]] = []
    by_protocol_trials: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {
        p: [] for p in protocols
    }
    cells: dict[tuple[str, str, float, int], dict[str, dict[str, Any]]] = {}
    for trial in raw.get("trials", []):
        metrics, waits = derive_trial_metrics(trial)
        protocol = str(trial["protocol"])
        arrival = str(trial["arrival_mode"])
        service = str(trial["service_mode"])
        ratio = float(trial["overlap_ratio_requested"])
        seed = int(trial["seed"])
        enriched.append((trial, metrics, waits))
        by_protocol_trials.setdefault(protocol, []).append((trial, metrics))
        cells.setdefault((arrival, service, ratio, seed), {})[protocol] = metrics

    def summarize_slice(
        trials: Sequence[tuple[dict[str, Any], dict[str, Any]]],
        predicate: Any,
    ) -> dict[str, Any]:
        sub = [pair for pair in trials if predicate(pair[0])]
        blk = _summarize_trials(sub)
        blk["pooled_wait_ms"] = _pooled_waits(sub)
        return blk

    def cond_key(arrival: str, service: str, ratio: float) -> str:
        return f"{arrival}:{service}:{ratio:g}"

    per_protocol: dict[str, Any] = {}
    pooled_wait: dict[str, Any] = {}
    for protocol in protocols:
        p_trials = by_protocol_trials.get(protocol, [])
        entry = _summarize_trials(p_trials)
        entry["by_arrival"] = {
            a: summarize_slice(p_trials, lambda t, a=a: str(t["arrival_mode"]) == a)
            for a in arrivals
        }
        entry["by_service"] = {
            s: summarize_slice(p_trials, lambda t, s=s: str(t["service_mode"]) == s)
            for s in services
        }
        entry["by_ratio"] = {
            f"{r:g}": summarize_slice(
                p_trials,
                lambda t, r=r: float(t["overlap_ratio_requested"]) == r,
            )
            for r in ratios
        }
        entry["by_condition"] = {
            cond_key(a, s, r): summarize_slice(
                p_trials,
                lambda t, a=a, s=s, r=r: str(t["arrival_mode"]) == a
                and str(t["service_mode"]) == s
                and float(t["overlap_ratio_requested"]) == r,
            )
            for a in arrivals
            for s in services
            for r in ratios
        }
        per_protocol[protocol] = entry
        pooled_wait[protocol] = {
            "all": _pooled_waits(p_trials),
            "by_condition": {
                cond_key(a, s, r): _pooled_waits(
                    [
                        pair
                        for pair in p_trials
                        if str(pair[0]["arrival_mode"]) == a
                        and str(pair[0]["service_mode"]) == s
                        and float(pair[0]["overlap_ratio_requested"]) == r
                    ]
                )
                for a in arrivals
                for s in services
                for r in ratios
            },
        }

    baseline_name = "minimal_queue_app"
    mansio_name = "mansio"
    paired_out: dict[str, Any] = {}
    interactions_out: dict[str, Any] = {}
    if baseline_name in protocols and mansio_name in protocols:
        cell_deltas: dict[tuple[str, str, float, int], dict[str, float]] = {}
        pair_rows: list[tuple[str, str, float, int, dict[str, Any], dict[str, Any]]] = []
        all_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for key in sorted(cells):
            arrival, service, ratio, seed = key
            cell = cells[key]
            if baseline_name not in cell or mansio_name not in cell:
                continue
            b = cell[baseline_name]
            m = cell[mansio_name]
            pair_rows.append((arrival, service, ratio, seed, b, m))
            all_pairs.append((b, m))
            cell_deltas[key] = {}
            for metric in PAIRED_METRICS:
                bv = _metric_value(b, metric)
                mv = _metric_value(m, metric)
                if bv is not None and mv is not None:
                    cell_deltas[key][metric] = mv - bv

        paired_out = {
            "definition": "mansio - minimal_queue_app; paired (arrival, service, ratio, seed) cells",
            "n_pairs": len(all_pairs),
            "metrics": _paired_metric_stats(
                all_pairs, boot_samples=boot_samples, rng_seed=rng_seed
            )["metrics"],
            "by_arrival": {
                a: _paired_metric_stats(
                    [(b, m) for av, s, r, sd, b, m in pair_rows if av == a],
                    boot_samples=boot_samples,
                    rng_seed=rng_seed + 10 + idx,
                )
                for idx, a in enumerate(arrivals)
            },
            "by_service": {
                s: _paired_metric_stats(
                    [(b, m) for av, sv, r, sd, b, m in pair_rows if sv == s],
                    boot_samples=boot_samples,
                    rng_seed=rng_seed + 20 + idx,
                )
                for idx, s in enumerate(services)
            },
            "by_ratio": {
                f"{r:g}": _paired_metric_stats(
                    [(b, m) for av, sv, rr, sd, b, m in pair_rows if rr == r],
                    boot_samples=boot_samples,
                    rng_seed=rng_seed + 30 + idx,
                )
                for idx, r in enumerate(ratios)
            },
            "by_condition": {},
        }
        for idx, (arrival, service, ratio) in enumerate(
            (a, s, r) for a in arrivals for s in services for r in ratios
        ):
            pairs = [
                (b, m)
                for av, sv, rr, sd, b, m in pair_rows
                if av == arrival and sv == service and rr == ratio
            ]
            if pairs:
                paired_out["by_condition"][cond_key(arrival, service, ratio)] = (
                    _paired_metric_stats(
                        pairs,
                        boot_samples=boot_samples,
                        rng_seed=rng_seed + 100 + idx,
                    )
                )

        def build_contrast(
            active_levels: set[str],
            factor_key: str,
            contrast_name: str,
        ) -> dict[str, Any]:
            contrasts: dict[str, list[float]] = {m: [] for m in PAIRED_METRICS}
            if factor_key == "service":
                combos = [
                    (a, r, sd)
                    for a in arrivals
                    for r in ratios
                    for sd in seeds
                ]
                for a, r, sd in combos:
                    active_key = (a, "skewed", r, sd)
                    control_key = (a, "uniform", r, sd)
                    if active_key not in cell_deltas or control_key not in cell_deltas:
                        continue
                    for metric in PAIRED_METRICS:
                        if metric in cell_deltas[active_key] and metric in cell_deltas[control_key]:
                            contrasts[metric].append(
                                cell_deltas[active_key][metric]
                                - cell_deltas[control_key][metric]
                            )
            elif factor_key == "arrival":
                for s in services:
                    for r in ratios:
                        for sd in seeds:
                            active_key = ("staggered", s, r, sd)
                            control_key = ("burst", s, r, sd)
                            if active_key not in cell_deltas or control_key not in cell_deltas:
                                continue
                            for metric in PAIRED_METRICS:
                                if metric in cell_deltas[active_key] and metric in cell_deltas[control_key]:
                                    contrasts[metric].append(
                                        cell_deltas[active_key][metric]
                                        - cell_deltas[control_key][metric]
                                    )
            elif factor_key == "overlap":
                for a in arrivals:
                    for s in services:
                        for sd in seeds:
                            active_key = (a, s, 1.0, sd)
                            control_key = (a, s, 0.25, sd)
                            if active_key not in cell_deltas or control_key not in cell_deltas:
                                continue
                            for metric in PAIRED_METRICS:
                                if metric in cell_deltas[active_key] and metric in cell_deltas[control_key]:
                                    contrasts[metric].append(
                                        cell_deltas[active_key][metric]
                                        - cell_deltas[control_key][metric]
                                    )
            return _contrast_stats(
                contrasts, boot_samples=boot_samples, rng_seed=rng_seed + 200
            )

        interactions_out = {
            "definition": "difference of paired Mansio-baseline deltas (active - control); positive/negative interpretation follows metric direction",
            "skewed_minus_uniform": build_contrast({"skewed"}, "service", "skewed_minus_uniform"),
            "staggered_minus_burst": build_contrast({"staggered"}, "arrival", "staggered_minus_burst"),
            "overlap1_minus_025": build_contrast({"1.0"}, "overlap", "overlap1_minus_025"),
        }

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
        "zero_work_trials": sum(
            1 for _, m, _ in enriched if int(m.get("zero_work_agents", 0)) == 0
        ),
        "cost_usd": None,
    }
    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "raw_artifact_sha256": raw_sha256,
        "provenance": raw.get("provenance", {}),
        "config": cfg,
        "global_totals": raw.get("global_totals", {}),
        "correctness": correctness,
        "per_protocol": per_protocol,
        "pooled_wait_ms": pooled_wait,
        "paired_vs_baseline": paired_out,
        "interaction_contrasts": interactions_out,
        "inference_caveats": [
            "Paired cells are (arrival_mode, service_mode, overlap_ratio, seed); tasks are not independent replicates.",
            "Bootstrap median CIs resample paired cells/contrasts with 5,000 draws and are descriptive.",
            "Three seeds per condition; condition n=3 paired cells, factor strata n=12; shared gateway variance.",
            "Service holds are deterministic controlled task properties matched across protocols, not measured model reasoning time; model latency is reported separately.",
            "Two-stage arithmetic exact oracle is not SWE agent quality; local SQLite WAL reference backend only.",
            "No dollar price exposed by gateway; cost_usd is null and tokens/calls are cost proxies.",
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--in",
        dest="raw_in",
        type=Path,
        default=Path("research/overlap_arrival_skew/results/arrival_skew.json"),
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("research/overlap_arrival_skew/results/arrival_skew_summary.json"),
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
        for cond, cdata in pdata["by_condition"].items():
            m = cdata["metrics"]
            print(
                f"{proto:18s} {cond:24s} trials={cdata['trials']:2d} "
                f"jain={m['jain_completions']['median']} gini={m['gini_completions']['median']} "
                f"wait95={m['wait_p95_ms']['median']} wait99={m['wait_p99_ms']['median']} "
                f"starve={m['starvation_gap_max_ms']['median']} cpu={m['cpu_ms']['median']} "
                f"tasks/s={m['tasks_per_s']['median']} tokens={m['tokens_total']['median']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
