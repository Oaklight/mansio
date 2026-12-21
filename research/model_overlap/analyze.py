#!/usr/bin/env python3
"""Summarize the bounded real-model RQ2 overlap competition without
pseudoreplication: the (seed, overlap_ratio) trial pair is the paired unit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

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
    "model_admission_wait_p95_ms",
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
    "model_retries",
    "model_failures",
    "invalid_content_tasks",
    "missing_parent_tasks",
    "cross_project_claims",
    "requested_project_mismatches",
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
    "model_retries": "lower",
    "model_failures": "lower",
    "invalid_content_tasks": "lower",
    "missing_parent_tasks": "lower",
    "cross_project_claims": "lower",
    "requested_project_mismatches": "lower",
}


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
        return {"samples": samples, "low": round(values[0], 6), "high": round(values[0], 6)}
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


def analyze(
    raw: dict[str, Any], *, raw_sha256: str, boot_samples: int, rng_seed: int
) -> dict[str, Any]:
    trials = raw.get("trials", [])
    by_protocol: dict[str, list[dict[str, Any]]] = {}
    by_cell: dict[tuple[str, int, float], dict[str, Any]] = {}
    for trial in trials:
        protocol = str(trial["protocol"])
        seed = int(trial["seed"])
        ratio = float(trial["overlap_ratio_requested"])
        by_protocol.setdefault(protocol, []).append(trial)
        by_cell[(protocol, seed, ratio)] = trial
    protocols = list(raw.get("config", {}).get("protocols", sorted(by_protocol)))

    correctness_keys = (
        "tasks_total",
        "tasks_completed",
        "tasks_verified",
        "chains_total",
        "chains_verified",
        "model_calls",
        "model_attempts",
        "model_retries",
        "model_failures",
        "invalid_content_tasks",
        "missing_parent_tasks",
        "cross_project_claims",
        "requested_project_mismatches",
        "tokens_prompt",
        "tokens_completion",
        "tokens_reasoning",
        "tokens_total",
    )
    list_keys = (
        "wrong_results",
        "missing_tasks",
        "unknown_completions",
        "duplicate_completions",
        "duplicate_claim_events",
        "duplicate_done_events",
        "dependency_violations",
        "dependency_order_overlaps",
        "done_errors",
    )
    per_protocol: dict[str, Any] = {}
    for protocol in protocols:
        rows = by_protocol.get(protocol, [])
        if not rows:
            continue
        totals = {
            key: int(sum(int(r["metrics"].get(key, 0) or 0) for r in rows))
            for key in correctness_keys
        }
        totals["rows"] = len(rows)
        for key in list_keys:
            totals[key] = int(sum(len(r["metrics"].get(key, []) or []) for r in rows))
        status_totals: dict[str, int] = {}
        error_type_totals: dict[str, int] = {}
        for row in rows:
            for k, v in row["metrics"].get("model_http_status_counts", {}).items():
                status_totals[k] = status_totals.get(k, 0) + int(v)
            for k, v in row["metrics"].get("model_error_type_counts", {}).items():
                error_type_totals[k] = error_type_totals.get(k, 0) + int(v)
        totals["model_http_status_counts"] = dict(sorted(status_totals.items()))
        totals["model_error_type_counts"] = dict(sorted(error_type_totals.items()))
        totals["cost_usd"] = None
        totals["cost_note"] = "Rosetta exposes no pricing field; tokens are the cost proxy."
        metrics_summary = {}
        for key in PAIRED_METRICS:
            metrics_summary[key] = _stats(
                [
                    v
                    for v in (_metric_value(r["metrics"], key) for r in rows)
                    if v is not None
                ]
            )
        per_protocol[protocol] = {
            "trials": len(rows),
            "totals": totals,
            "trials_all_verified": sum(
                1
                for r in rows
                if int(r["metrics"].get("tasks_verified", 0))
                == int(r["metrics"].get("tasks_total", -1))
            ),
            "trials_all_acked": sum(
                1 for r in rows if bool(r["metrics"].get("all_tasks_acked", False))
            ),
            "metrics": metrics_summary,
        }

    ratios = sorted({float(t["overlap_ratio_requested"]) for t in trials})
    per_ratio: dict[str, Any] = {}
    for ratio in ratios:
        ratio_key = f"{ratio:g}"
        per_ratio[ratio_key] = {}
        for protocol in protocols:
            rows = [
                t for t in by_protocol.get(protocol, [])
                if float(t["overlap_ratio_requested"]) == ratio
            ]
            if not rows:
                continue
            vals = {
                key: _stats(
                    [
                        v for v in (_metric_value(r["metrics"], key) for r in rows)
                        if v is not None
                    ]
                )
                for key in (
                    "tasks_verified",
                    "oracle_pass_rate",
                    "chains_verified",
                    "wall_ms",
                    "tasks_per_s",
                    "jain_completions",
                    "gini_completions",
                    "zero_work_agents",
                    "wait_p95_ms",
                    "starvation_gap_max_ms",
                    "model_api_latency_p95_ms",
                    "model_call_wall_p95_ms",
                    "tokens_total",
                    "tokens_per_verified",
                    "model_calls",
                    "model_failures",
                )
            }
            per_ratio[ratio_key][protocol] = {
                "trials": len(rows),
                "tasks_verified_total": int(
                    sum(int(r["metrics"]["tasks_verified"]) for r in rows)
                ),
                "tasks_total": int(sum(int(r["metrics"]["tasks_total"]) for r in rows)),
                "chains_verified_total": int(
                    sum(int(r["metrics"]["chains_verified"]) for r in rows)
                ),
                "chains_total": int(sum(int(r["metrics"]["chains_total"]) for r in rows)),
                "metrics": vals,
            }

    paired: dict[str, Any] = {}
    mansio = "mansio"
    for baseline in protocols:
        if baseline == mansio:
            continue
        cells = sorted(
            (seed, ratio)
            for (protocol, seed, ratio) in by_cell
            if protocol == mansio and (baseline, seed, ratio) in by_cell
        )
        if not cells:
            continue
        entry: dict[str, Any] = {
            "baseline": baseline,
            "paired_cells": len(cells),
            "pair_definition": "(seed, overlap_ratio_requested) matched cells",
            "delta_definition": "mansio - baseline",
            "unit": "seed x overlap_ratio trial pair",
            "bootstrap": "resample paired cell deltas with replacement; median CI",
            "metrics": {},
        }
        for key in PAIRED_METRICS:
            deltas = []
            favors_m = 0
            favors_b = 0
            ties = 0
            for seed, ratio in cells:
                m = _metric_value(by_cell[(mansio, seed, ratio)]["metrics"], key)
                b = _metric_value(by_cell[(baseline, seed, ratio)]["metrics"], key)
                if m is None or b is None:
                    continue
                delta = m - b
                deltas.append(delta)
                if delta == 0:
                    ties += 1
                elif (DIRECTION[key] == "higher" and delta > 0) or (
                    DIRECTION[key] == "lower" and delta < 0
                ):
                    favors_m += 1
                else:
                    favors_b += 1
            if not deltas:
                continue
            entry["metrics"][key] = {
                "direction": DIRECTION[key],
                "n_pairs": len(deltas),
                "median_delta": round(float(statistics.median(deltas)), 6),
                "mean_delta": round(float(statistics.fmean(deltas)), 6),
                "min_delta": round(min(deltas), 6),
                "max_delta": round(max(deltas), 6),
                "bootstrap_95_ci_median": _bootstrap_median_ci(
                    deltas, rng_seed=rng_seed, samples=boot_samples
                ),
                "favors_mansio": favors_m,
                "favors_baseline": favors_b,
                "ties": ties,
            }
        paired[baseline] = entry

    per_seed = []
    for protocol in protocols:
        for trial in sorted(
            by_protocol.get(protocol, []),
            key=lambda t: (int(t["seed"]), float(t["overlap_ratio_requested"])),
        ):
            m = trial["metrics"]
            per_seed.append(
                {
                    "protocol": protocol,
                    "seed": int(trial["seed"]),
                    "overlap_ratio_requested": trial["overlap_ratio_requested"],
                    "overlap_ratio_actual": trial.get("overlap_ratio_actual"),
                    "tasks_verified": m.get("tasks_verified"),
                    "tasks_total": m.get("tasks_total"),
                    "chains_verified": m.get("chains_verified"),
                    "chains_total": m.get("chains_total"),
                    "wall_ms": m.get("wall_ms"),
                    "jain_completions": m.get("jain_completions"),
                    "gini_completions": m.get("gini_completions"),
                    "zero_work_agents": m.get("zero_work_agents"),
                    "starvation_gap_max_ms": m.get("starvation_gap_max_ms"),
                    "wait_p95_ms": m.get("wait_p95_ms"),
                    "model_api_latency_p95_ms": m.get("model_api_latency_p95_ms"),
                    "model_failures": m.get("model_failures"),
                    "invalid_content_tasks": m.get("invalid_content_tasks"),
                    "missing_parent_tasks": m.get("missing_parent_tasks"),
                    "tokens_total": m.get("tokens_total"),
                    "tokens_per_verified": m.get("tokens_per_verified"),
                }
            )

    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "raw_artifact_sha256": raw_sha256,
        "provenance": raw.get("provenance", {}),
        "host": raw.get("host", {}),
        "gateway": raw.get("gateway", {}),
        "preflight": {
            k: raw.get("preflight", {}).get(k)
            for k in ("ok", "finish_reason", "response_model", "usage", "retries", "error")
        },
        "config": raw.get("config", {}),
        "global_totals": raw.get("global_totals", {}),
        "inference_caveats": [
            "Real model calls through a shared gateway; provider latency, token counts, and answers vary by call; 3 seeds x 3 overlap ratios = 9 paired cells on primary run and 6 on monolith subset.",
            "Seed x overlap_ratio paired cells are the inferential unit; task-level waits/tokens are not treated as independent replicates.",
            "Bootstrap median intervals resample seed-level paired cell deltas; n=9 or n=6 intervals are descriptive, not significance tests.",
            "Oracle is exact integer arithmetic on two-stage chains; invalid/non-integer answers are failures and are never semantically retried. Transport/5xx/429/timeout retries are bounded by the model client.",
            "Jain/Gini are over 8 agents' verified completions; zero-work agents and longest completion-gap starvation proxy are reported separately.",
            "Task waiting = claim-return minus dependency ACK-return (roots ready at post-warmup timed start); model latency excludes queue-rate waits and retry sleeps unless call_wall metric is used.",
            "cost_usd is null because Rosetta publishes no price; tokens and calls are the cost proxy. No multi-host claim from separate host runs; local SQLite WAL reference only.",
        ],
        "per_protocol": per_protocol,
        "per_overlap_ratio": per_ratio,
        "paired_vs_mansio": paired,
        "per_seed": per_seed,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--in",
        dest="input",
        type=Path,
        default=Path("research/model_overlap/results/model_overlap.json"),
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("research/model_overlap/results/model_overlap_summary.json"),
    )
    parser.add_argument("--boot", type=int, default=5000)
    parser.add_argument("--rng-seed", type=int, default=20261221)
    args = parser.parse_args(argv)
    with open(args.input, "r", encoding="utf-8") as handle:
        raw = json.load(handle)
    summary = analyze(
        raw,
        raw_sha256=_sha256_file(args.input),
        boot_samples=args.boot,
        rng_seed=args.rng_seed,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(summary, handle, indent=2, sort_keys=True)
        handle.write("\n")
    tmp.replace(args.out)
    print(f"wrote {args.out} raw_sha256={summary['raw_artifact_sha256']}")
    for protocol, data in summary["per_protocol"].items():
        m = data["metrics"]
        print(
            f"{protocol:20} trials={data['trials']:2d} "
            f"verified={data['totals']['tasks_verified']}/{data['totals']['tasks_total']} "
            f"jain_med={m['jain_completions']['median']} "
            f"gini_med={m['gini_completions']['median']} "
            f"wait95_med={m['wait_p95_ms']['median']} "
            f"starve_med={m['starvation_gap_max_ms']['median']} "
            f"tokens={data['totals']['tokens_total']} "
            f"tok/ver={m['tokens_per_verified']['median']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
